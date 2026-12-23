"""One small interface over two databases.

On your own computer the data is a single SQLite file. Hosted, it is Postgres,
because hosts like Vercel don't keep files. The SQL elsewhere in the app works on
both; everything that differs between them is in this file.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

APPEND_ONLY = ("raw_rows", "changes", "decisions", "batch_events")

# {auto_id} is the only part of the table definitions that differs.
SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id {auto_id},
    filename TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('staged', 'held', 'published', 'rolled_back', 'discarded')),
    hold_reason TEXT,
    missing_columns TEXT NOT NULL,   -- JSON list. If not empty, the batch can never be published.
    columns TEXT NOT NULL,           -- JSON: our field name -> the file's header
    ignored TEXT NOT NULL,           -- JSON list of unused headers
    sequence INTEGER,                -- publishing order, where a higher number is newer
    summary TEXT                     -- JSON, frozen when published
);
-- The same contents can't be active twice, even if two people upload at once.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_copy ON batches (content_hash)
    WHERE status IN ('staged', 'held', 'published');

CREATE TABLE IF NOT EXISTS raw_rows (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches (id),
    line INTEGER NOT NULL,
    data TEXT NOT NULL               -- JSON: header -> the exact text that arrived
);
CREATE TABLE IF NOT EXISTS clean_rows (
    raw_row_id INTEGER PRIMARY KEY REFERENCES raw_rows (id),
    batch_id INTEGER NOT NULL REFERENCES batches (id),
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS clean_rows_batch ON clean_rows (batch_id);
CREATE INDEX IF NOT EXISTS raw_rows_batch ON raw_rows (batch_id);

CREATE TABLE IF NOT EXISTS batch_events (
    id {auto_id}, batch_id INTEGER NOT NULL REFERENCES batches (id),
    at TEXT NOT NULL, person TEXT NOT NULL, action TEXT NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id {auto_id},
    at TEXT NOT NULL,
    person TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('set', 'reject', 'same', 'different', 'undo')),
    keys TEXT NOT NULL,              -- JSON list of home keys, so decisions survive rollback and re-import
    other_keys TEXT NOT NULL,        -- JSON list, for 'same' and 'different'
    field TEXT,
    value TEXT,                      -- JSON
    evidence TEXT NOT NULL,          -- JSON list of the values the person could see
    note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS changes (
    id {auto_id},
    at TEXT NOT NULL,
    person TEXT NOT NULL,            -- who, or 'Automatic rule'
    raw_row_id INTEGER REFERENCES raw_rows (id),
    record_id INTEGER,
    field TEXT NOT NULL,
    old_value TEXT NOT NULL,
    new_value TEXT NOT NULL,
    rule TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS changes_row ON changes (raw_row_id);
CREATE INDEX IF NOT EXISTS changes_record ON changes (record_id);

-- Gives each home a number that never changes.
CREATE TABLE IF NOT EXISTS home_ids (id INTEGER PRIMARY KEY, home_key TEXT NOT NULL UNIQUE);
-- The last known final values, so we can log exactly what a new import or decision changed.
CREATE TABLE IF NOT EXISTS snapshots (record_id INTEGER PRIMARY KEY, data TEXT NOT NULL);
"""


class SQLite:
    def __init__(self, path: Path):
        self.raw = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        self.raw.row_factory = sqlite3.Row
        self.raw.execute("PRAGMA foreign_keys = ON")

    def execute(self, sql: str, args=()):
        return self.raw.execute(sql, args)

    def executemany(self, sql: str, rows: list) -> None:
        self.raw.executemany(sql, rows)

    def close(self) -> None:
        self.raw.close()

    def begin(self) -> None:
        self.raw.execute("BEGIN IMMEDIATE")  # one writer at a time

    def create_tables(self) -> None:
        self.raw.executescript(SCHEMA.format(auto_id="INTEGER PRIMARY KEY"))
        for table in APPEND_ONLY:
            for verb in ("UPDATE", "DELETE"):
                self.raw.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{verb.lower()} BEFORE {verb} ON {table} "
                    f"BEGIN SELECT RAISE(ABORT, '{table} can only be added to'); END"
                )


class Postgres:
    def __init__(self, url: str):
        import psycopg
        from psycopg.rows import dict_row

        # Hosted Postgres shares connections between requests, which rules out prepared statements.
        self.raw = psycopg.connect(url, autocommit=True, row_factory=dict_row, prepare_threshold=None, connect_timeout=15)

    def execute(self, sql: str, args=()):
        return self.raw.execute(sql.replace("?", "%s"), args)

    def executemany(self, sql: str, rows: list) -> None:
        with self.raw.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), rows)

    def close(self) -> None:
        self.raw.close()

    def begin(self) -> None:
        self.raw.execute("BEGIN")
        self.raw.execute("SELECT pg_advisory_xact_lock(20261223)")  # one writer at a time

    def create_tables(self) -> None:
        with transaction(self):
            if self.execute("SELECT to_regclass('snapshots') AS found").fetchone()["found"]:
                return
            self.raw.execute(SCHEMA.format(auto_id="INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY"))
            self.raw.execute(
                "CREATE FUNCTION refuse_edit() RETURNS trigger LANGUAGE plpgsql AS "
                "$$ BEGIN RAISE EXCEPTION '% can only be added to', TG_TABLE_NAME; END $$"
            )
            for table in APPEND_ONLY:
                self.raw.execute(
                    f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON {table} "
                    "FOR EACH STATEMENT EXECUTE FUNCTION refuse_edit()"
                )


def connect(target: Path | str) -> SQLite | Postgres:
    """A path opens a SQLite file. A postgres:// address opens Postgres."""
    return SQLite(target) if isinstance(target, Path) else Postgres(target)


@contextmanager
def transaction(conn) -> Iterator[None]:
    """All or nothing: if anything fails, the database is left as it was."""
    conn.begin()
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
