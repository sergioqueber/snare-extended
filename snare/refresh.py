"""Poll operator-declared public resources and swap one complete local view."""
import asyncio
import hashlib
import json
import logging
import math
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from multidict import CIMultiDict


class OriginRefresh:
    def __init__(self, config, profile):
        self.origin = config["origin"].rstrip("/")
        url = urlsplit(self.origin)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
            raise ValueError("refresh.origin must be an HTTP origin")
        self.interval = float(config.get("interval_seconds", 60))
        if not math.isfinite(self.interval) or self.interval < 1:
            raise ValueError("Invalid refresh interval")
        self.sources = config["resources"]  # public route -> origin path
        if not self.sources or not all(profile.public_path(p) and profile.public_path(q)
                                       for p, q in self.sources.items()):
            raise ValueError("Invalid refresh resources")
        self.optional = set(config.get("optional_routes", []))
        if not self.optional <= self.sources.keys():
            raise ValueError("Unknown optional refresh route")
        if set(self.sources) & (set(profile.actions) | set(profile.emulated) | set(profile.hidden)):
            raise ValueError("Refresh may only replace public resources")
        self.version_header = config.get("version_header")
        self.base, self.context = profile.application.snapshot()
        self.base = {**profile.clone, **self.base}
        self.budget = profile.max_asset_bytes - profile.asset_bytes
        if self.budget <= 0:
            raise ValueError("No asset budget available for refresh")
        self.identity = json.dumps([config, sorted((k, hashlib.sha256(v[0]).hexdigest())
                                                   for k, v in self.base.items())], sort_keys=True)
        self.view = self.base, self.context
        self.entries = {}
        self.generation = 1
        self.task = None
        self.initialized = False

    def restore(self, directory):
        self.database_path = str(Path(directory) / "refresh.sqlite")
        self.db = sqlite3.connect(self.database_path)
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS snapshot (identity TEXT, generation INTEGER)")
            self.db.execute("CREATE TABLE IF NOT EXISTS resources (path TEXT PRIMARY KEY, body BLOB, "
                            "mime TEXT, etag TEXT, modified TEXT, digest TEXT)")
        saved = self.db.execute("SELECT identity, generation FROM snapshot").fetchone()
        if saved and saved[0] == self.identity:
            entries = {path: (body, mime, etag, modified, digest) for path, body, mime, etag, modified, digest
                       in self.db.execute("SELECT * FROM resources")}
            self.activate(entries, saved[1])
            self.initialized = True

    def start(self, directory):
        self.restore(directory)
        self.task = asyncio.ensure_future(self.run())

    def activate(self, entries, generation):
        routes = self.base.copy()
        for path in self.sources:
            if path in entries:
                body, mime = entries[path][:2]
                routes[path] = body, CIMultiDict({"Content-Type": mime})
            else:
                routes.pop(path, None)
        context = self.context.copy()
        if "publication_edition" in context:
            context["publication_edition"] = generation
        self.view = routes, context
        self.entries, self.generation = entries, generation

    async def poll(self, client):
        candidate = {}
        versions = set()
        remaining = self.budget
        for path, source in self.sources.items():
            previous = self.entries.get(path)
            headers = {}
            if previous and previous[2]:
                headers["If-None-Match"] = previous[2]
            elif previous and previous[3]:
                headers["If-Modified-Since"] = previous[3]
            async with client.get(self.origin + source, headers=headers, allow_redirects=False, timeout=10) as response:
                if self.version_header:
                    version = response.headers.get(self.version_header)
                    if not version:
                        raise ValueError("Missing origin generation header")
                    versions.add(version)
                if response.status == 304 and previous and headers:
                    body, mime, etag, modified, digest = previous
                    entry = (body, response.headers.get("Content-Type", mime),
                             response.headers.get("ETag", etag),
                             response.headers.get("Last-Modified", modified), digest)
                elif response.status == 404 and path in self.optional:
                    continue
                elif response.status == 200:
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        if len(body) + len(chunk) > remaining:
                            raise ValueError("Refresh exceeds asset budget")
                        body.extend(chunk)
                    mime = response.headers.get("Content-Type", "application/octet-stream")
                    entry = (bytes(body), mime, response.headers.get("ETag"), response.headers.get("Last-Modified"),
                             hashlib.sha256(body).hexdigest())
                else:
                    raise ValueError("Unexpected origin status {} on {}".format(response.status, source))
                remaining -= len(entry[0])
                if remaining < 0:
                    raise ValueError("Refresh exceeds asset budget")
                candidate[path] = entry
        if len(versions) > 1:
            raise ValueError("Origin generation changed during refresh")
        if self.entries == candidate and self.initialized:
            return
        current = self.view[0]
        changed = any((p in current) != (p in candidate) or
                      (p in candidate and (current[p][0] != candidate[p][0] or
                       current[p][1].get("Content-Type") != candidate[p][1])) for p in self.sources)
        generation = self.generation + int(changed)
        # Large SQLite writes must not block aiohttp's request loop.
        write = asyncio.get_event_loop().run_in_executor(None, self.persist, candidate, generation)
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise
        self.activate(candidate, generation)
        self.initialized = True

    def persist(self, candidate, generation):
        db = sqlite3.connect(self.database_path)
        try:
            with db:
                db.execute("DELETE FROM resources")
                db.executemany("INSERT INTO resources VALUES (?, ?, ?, ?, ?, ?)",
                               ((p,) + entry for p, entry in candidate.items()))
                db.execute("DELETE FROM snapshot")
                db.execute("INSERT INTO snapshot VALUES (?, ?)", (self.identity, generation))
        finally:
            db.close()

    async def run(self):
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as client:
            while True:
                try:
                    await self.poll(client)
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, sqlite3.Error) as error:
                    logging.getLogger(__name__).warning("Keeping last snapshot: %s", error)
                await asyncio.sleep(self.interval)

    async def close(self):
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass
        finally:
            self.db.close()
