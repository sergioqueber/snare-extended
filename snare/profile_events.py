"""Sensor-local visitor identities and durable delivery of passive profile events."""
import asyncio
import json
import logging
import sqlite3
import time
from uuid import uuid4

import aiohttp


class ProfileEvents:
    IDLE_SECONDS = 75

    def __init__(self, path, submit, session_start="first-request"):
        self.session_start = session_start
        self.db = sqlite3.connect(path)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("CREATE TABLE IF NOT EXISTS visitors "
                            "(token TEXT PRIMARY KEY, expires REAL, saved_edition INTEGER)")
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(visitors)")}
            if "saved_edition" not in columns:
                # Earlier tokens referred to reading lists held only in TANNER memory.
                self.db.execute("ALTER TABLE visitors ADD COLUMN saved_edition INTEGER")
                self.db.execute("DELETE FROM visitors")
        self.db.execute("CREATE INDEX IF NOT EXISTS visitor_expiry ON visitors(expires)")
        self.db.execute("CREATE TABLE IF NOT EXISTS pending (sequence INTEGER PRIMARY KEY, payload TEXT)")
        self.submit = submit
        self.ready = asyncio.Event()
        self.worker = asyncio.ensure_future(self.deliver())

    def record(self, cookie, data, action=None):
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
            elif action is not None or self.session_start == "first-request":
                visitor = str(uuid4())
                self.db.execute("INSERT INTO visitors(token, expires) VALUES (?, ?)", (visitor, expires))

            saved = None
            event = dict(data, profile_visitor=visitor, session_authority="snare",
                         observed_at=now, event_id=str(uuid4()))
            if visitor is None:
                event["anonymous"] = True
            if action == "saved-edition":
                method = data["method"]
                if method in ("POST", "DELETE"):
                    value = data["publication_edition"] if method == "POST" else None
                    self.db.execute("UPDATE visitors SET saved_edition=? WHERE token=?", (value, visitor))
                saved = self.db.execute("SELECT saved_edition FROM visitors WHERE token=?", (visitor,)).fetchone()[0]
                event.update(observed_action=action, saved_edition=saved)
            elif visitor is not None and "selected_emulator" in data:
                saved = self.db.execute("SELECT saved_edition FROM visitors WHERE token=?", (visitor,)).fetchone()[0]
                event.update(saved_edition=saved)
            elif action is not None:
                raise ValueError("Unsupported profile action")
            self.db.execute("INSERT INTO pending(payload) VALUES (?)", (json.dumps(event),))
        self.ready.set()
        return visitor, saved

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
