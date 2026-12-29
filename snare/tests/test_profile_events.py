import asyncio
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from snare.profile_events import ProfileEvents
from snare.profile_applications import PublicationApplication, SessionOperation
from snare.profile_schema import initialize

SAVE = PublicationApplication.handlers["saved-edition"][1]


class ProfileEventTests(unittest.TestCase):
    def test_migration_preserves_existing_session_and_pending_payload(self):
        db = sqlite3.connect(":memory:")
        try:
            db.executescript("""
                CREATE TABLE visitors(token TEXT PRIMARY KEY, expires REAL, saved_edition INTEGER);
                CREATE INDEX visitor_expiry ON visitors(expires);
                CREATE TABLE pending(sequence INTEGER PRIMARY KEY, payload TEXT);
                INSERT INTO visitors VALUES ('existing', 150, 2);
                INSERT INTO pending VALUES (12, 'original payload');
            """)
            initialize(db)
            initialize(db)
            token, expiry, state = db.execute("SELECT token, expires, app_state FROM visitors").fetchone()
            self.assertEqual((token, expiry), ("existing", 150))
            self.assertEqual(json.loads(state), {"reading-list": {"saved_edition": 2}})
            self.assertEqual(db.execute("SELECT * FROM pending").fetchall(), [(12, "original payload")])
        finally:
            db.close()

    def test_public_reads_remain_anonymous_until_a_session_route(self):
        async def scenario(path):
            async def unavailable(event, strict):
                await asyncio.Future()

            spool = ProfileEvents(path, unavailable, session_start="session-route")
            page = {"method": "GET", "publication_edition": 2}
            try:
                self.assertEqual(spool.record(None, page), (None, None))
                self.assertEqual(spool.record("unknown", page), (None, None))
                self.assertEqual(spool.db.execute("SELECT COUNT(*) FROM visitors").fetchone()[0], 0)
                visitor, saved = spool.record(None, dict(page, method="POST"), SAVE)
                self.assertTrue(visitor)
                self.assertEqual(saved, {"saved_edition": 2})
                self.assertEqual(spool.record(visitor, page)[0], visitor)
                self.assertEqual(spool.record(visitor, page, SAVE), (visitor, {"saved_edition": 2}))
                def oversized(state, event):
                    state["draft"] = "x" * ProfileEvents.MAX_STATE_BYTES
                    return {}

                with self.assertRaises(BufferError):
                    spool.record(visitor, page, SessionOperation("draft", True, oversized))
                raw, = spool.db.execute("SELECT app_state FROM visitors WHERE token=?", (visitor,)).fetchone()
                self.assertEqual(json.loads(raw), {"reading-list": {"saved_edition": 2}})
                events = [json.loads(payload) for payload, in spool.db.execute(
                    "SELECT payload FROM pending ORDER BY sequence")]
                self.assertEqual([e["profile_visitor"] for e in events], [None, None] + [visitor] * 3)
                self.assertTrue(all(e.get("anonymous") for e in events[:2]))
                self.assertEqual(len({e["event_id"] for e in events}), 5)
            finally:
                await spool.close()

        loop = asyncio.new_event_loop()
        try:
            with TemporaryDirectory() as directory:
                loop.run_until_complete(scenario(str(Path(directory) / "events.sqlite")))
        finally:
            loop.close()

    def test_activity_and_expiry_while_reporting_is_offline(self):
        async def scenario(path):
            async def unavailable(event, strict):
                await asyncio.Future()

            page = {"method": "GET", "publication_edition": 2}
            spool = ProfileEvents(path, unavailable)
            with patch("snare.profile_events.time.time", return_value=100):
                visitor, saved = spool.record(None, {"method": "POST", "publication_edition": 1}, SAVE)
                self.assertEqual(saved, {"saved_edition": 1})
            with patch("snare.profile_events.time.time", return_value=160):
                self.assertEqual(spool.record(visitor, page)[0], visitor)
            await spool.close()

            delivered = []
            drained = asyncio.Event()

            async def acknowledge(record, strict):
                self.assertTrue(strict)
                delivered.append(record)
                if len(delivered) == 5:
                    drained.set()
                return {"response": {"message": {"event_id": record["event_id"],
                                                 "detection": {"name": "snapshot"}}}}

            spool = ProfileEvents(path, acknowledge)
            try:
                with patch("snare.profile_events.time.time", return_value=220):
                    self.assertEqual(spool.record(visitor, page, SAVE), (visitor, {"saved_edition": 1}))
                    other, saved = spool.record(None, page, SAVE)
                    self.assertNotEqual(visitor, other)
                    self.assertEqual(saved, {"saved_edition": None})
                with patch("snare.profile_events.time.time", return_value=295):
                    replacement, saved = spool.record(visitor, page, SAVE)
                    self.assertNotEqual(replacement, visitor)
                    self.assertEqual(saved, {"saved_edition": None})
                await asyncio.wait_for(drained.wait(), 1)
                self.assertEqual([r["profile_visitor"] for r in delivered],
                                 [visitor, visitor, visitor, other, replacement])
                self.assertEqual(len({r["event_id"] for r in delivered}), 5)
                self.assertEqual(spool.db.execute("SELECT COUNT(*) FROM pending").fetchone()[0], 0)
            finally:
                await spool.close()

        loop = asyncio.new_event_loop()
        try:
            with TemporaryDirectory() as directory:
                loop.run_until_complete(scenario(str(Path(directory) / "events.sqlite")))
        finally:
            loop.close()
