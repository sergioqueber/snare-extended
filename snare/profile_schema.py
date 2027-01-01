"""Initialize sensor state and migrate the original publication visitor table."""
import json


def initialize(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(visitors)")}
        if columns and "app_state" not in columns:
            db.execute("ALTER TABLE visitors RENAME TO previous_visitors")
        db.execute("CREATE TABLE IF NOT EXISTS visitors "
                   "(token TEXT PRIMARY KEY, expires REAL, app_state TEXT NOT NULL DEFAULT '{}')")
        if columns and "app_state" not in columns:
            db.execute("INSERT INTO visitors(token, expires) SELECT token, expires FROM previous_visitors")
            if "saved_edition" in columns:
                for token, edition in db.execute("SELECT token, saved_edition FROM previous_visitors "
                                                 "WHERE saved_edition IS NOT NULL"):
                    state = {"reading-list": {"saved_edition": edition}}
                    db.execute("UPDATE visitors SET app_state=? WHERE token=?", (json.dumps(state), token))
            db.execute("DROP TABLE previous_visitors")
        db.execute("CREATE INDEX IF NOT EXISTS visitor_expiry ON visitors(expires)")
        db.execute("CREATE TABLE IF NOT EXISTS pending (sequence INTEGER PRIMARY KEY, payload TEXT)")
