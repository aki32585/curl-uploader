import sqlite3


def initialize(db: sqlite3.Connection) -> None:
    db.execute("PRAGMA journal_mode=WAL")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        db.executescript("""
            BEGIN;
            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                stored_name TEXT NOT NULL UNIQUE,
                size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
                content_type TEXT,
                uploaded_at TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('active', 'deleting'))
            );
            CREATE INDEX IF NOT EXISTS files_by_state_time ON files (state, uploaded_at);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            PRAGMA user_version = 1;
            COMMIT;
        """)
    elif version != 1:
        raise RuntimeError(f"Unsupported database version: {version}")
