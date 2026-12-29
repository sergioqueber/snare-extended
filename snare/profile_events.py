"""Sensor-local visitor identities and durable delivery of passive profile events."""
import asyncio
import copy
import json
import logging
import sqlite3
import time
from uuid import uuid4

import aiohttp

from snare.profile_schema import initialize


class ProfileEvents:
    IDLE_SECONDS = 75
    MAX_STATE_BYTES = 4096

    def __init__(self, path, submit, session_start="first-request"):
        self.session_start = session_start
        self.db = sqlite3.connect(path)
        initialize(self.db)
        self.submit = submit
        self.ready = asyncio.Event()
        self.worker = asyncio.ensure_future(self.deliver())

    def record(self, cookie, data, operation=None):
        """Renew one visitor and atomically commit the application decision and event."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            now = time.time()
            if self.db.execute("SELECT COUNT(*) FROM pending").fetchone()[0] >= 10000:
                raise BufferError("Profile event backlog is full")
            self.db.execute("DELETE FROM visitors WHERE expires <= ?", (now,))
            expires = now + self.IDLE_SECONDS
            visitor = None
            if cookie and self.db.execute("UPDATE visitors SET expires=? WHERE token=?", (expires, cookie)).rowcount:
                visitor = cookie
            elif self.session_start == "first-request" or (operation and operation.starts_session):
                visitor = str(uuid4())
                self.db.execute("INSERT INTO visitors(token, expires) VALUES (?, ?)", (visitor, expires))

            body = None
            event = dict(data, profile_visitor=visitor, session_authority="snare",
                         observed_at=now, event_id=str(uuid4()))
            if visitor is None:
                event["anonymous"] = True
            if operation is not None:
                state = {}
                if visitor is not None:
                    raw, = self.db.execute("SELECT app_state FROM visitors WHERE token=?", (visitor,)).fetchone()
                    state = json.loads(raw)
                previous = state.get(operation.namespace, {})
                local = copy.deepcopy(previous)
                body = operation.apply(local, event)
                if local != previous:
                    if visitor is None:
                        raise ValueError("Anonymous operations cannot persist visitor state")
                    if local:
                        state[operation.namespace] = local
                    else:
                        state.pop(operation.namespace, None)
                    encoded = json.dumps(state, separators=(",", ":"), allow_nan=False)
                    if len(encoded.encode("utf-8")) > self.MAX_STATE_BYTES:
                        raise BufferError("Visitor state exceeds the size limit")
                    self.db.execute("UPDATE visitors SET app_state=? WHERE token=?", (encoded, visitor))
            self.db.execute("INSERT INTO pending(payload) VALUES (?)", (json.dumps(event),))
        self.ready.set()
        return visitor, body

    async def deliver(self):
        delay = 1
        while True:
            row = self.db.execute("SELECT sequence, payload FROM pending ORDER BY sequence LIMIT 1").fetchone()
            if row is None:
                self.ready.clear()
                await self.ready.wait()
                continue
            try:
                event = json.loads(row[1])
                reply = await self.submit(event, strict=True)
                message = reply["response"]["message"]
                if message["event_id"] != event["event_id"] or message["detection"]["name"] != "snapshot":
                    raise ValueError("Unexpected passive event acknowledgement")
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError) as error:
                logging.getLogger(__name__).warning("Passive event delivery delayed: %s", error)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10)
                continue
            with self.db:
                self.db.execute("DELETE FROM pending WHERE sequence=?", (row[0],))
            delay = 1

    async def close(self):
        self.worker.cancel()
        try:
            await self.worker
        except asyncio.CancelledError:
            pass
        finally:
            self.db.close()
