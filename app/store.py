"""SQLite storage.

Raw rows, changes and decisions can only be added, never edited or deleted. The
database itself enforces that with triggers. Final records are rebuilt from them.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from .cleaning import CleanRow, clean_file
from .csv_reader import read_csv
from .merging import Result, build
from .summary import rejected_percent, summarize

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    filename TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('staged', 'held', 'published', 'rolled_back', 'discarded')),
    hold_reason TEXT,
    missing_columns TEXT NOT NULL,   -- JSON list. If not empty, the batch can never be published.
    columns TEXT NOT NULL,           -- JSON: our field name -> the file's header
    ignored TEXT NOT NULL,           -- JSON list of unused headers
    sequence INTEGER,                -- publishing order; a higher number is newer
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
    id INTEGER PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES batches (id),
    at TEXT NOT NULL, person TEXT NOT NULL, action TEXT NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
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
    id INTEGER PRIMARY KEY,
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
APPEND_ONLY = ("raw_rows", "changes", "decisions", "batch_events")
AUTOMATIC = "Automatic rule"


class StoreError(Exception):
    """A request we refuse, with a message fit to show the user."""


class DuplicateFile(StoreError):
    def __init__(self, batch_id: int, status: str):
        super().__init__(f"This file was already uploaded as import {batch_id} ({status}). Nothing was added.")
        self.batch_id = batch_id


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for table in APPEND_ONLY:
        for verb in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{verb.lower()} BEFORE {verb} ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} can only be added to'); END"
            )


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """All or nothing: if anything fails, the database is left as it was."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---- Reading ----------------------------------------------------------------

def get_batch(conn, batch_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
    if not row:
        return None
    batch = dict(row)
    for name in ("missing_columns", "columns", "ignored", "summary"):
        batch[name] = json.loads(batch[name]) if batch[name] else None
    batch["events"] = [dict(e) for e in conn.execute(
        "SELECT * FROM batch_events WHERE batch_id = ? ORDER BY id", (batch_id,))]
    return batch


def list_batches(conn) -> list[dict]:
    ids = conn.execute("SELECT id FROM batches ORDER BY id DESC").fetchall()
    return [get_batch(conn, row["id"]) for row in ids]


def load_rows(conn, batch_id: int | None = None) -> list[CleanRow]:
    """Cleaned rows of one batch, or of every published batch."""
    where, args = ("b.id = ?", (batch_id,)) if batch_id else ("b.status = 'published'", ())
    found = conn.execute(
        "SELECT c.raw_row_id, c.batch_id, c.data, b.sequence FROM clean_rows c JOIN batches b ON b.id = c.batch_id "
        f"WHERE {where} ORDER BY c.raw_row_id", args)
    unpublished = _next_sequence(conn)  # a staged batch is previewed as the newest
    rows = []
    for item in found:
        row = CleanRow.from_dict(json.loads(item["data"]))
        row.id, row.batch_id = item["raw_row_id"], item["batch_id"]
        row.sequence = item["sequence"] or unpublished
        rows.append(row)
    return rows


def load_decisions(conn) -> list[dict]:
    decisions = [dict(row) for row in conn.execute("SELECT * FROM decisions ORDER BY id")]
    for decision in decisions:
        for name in ("keys", "other_keys", "value", "evidence"):
            decision[name] = json.loads(decision[name])
    return decisions


def current_result(conn, rules: dict) -> Result:
    return build(load_rows(conn), load_decisions(conn), rules)


def raw_rows(conn, ids: list[int]) -> list[dict]:
    marks = ",".join("?" * len(ids))
    found = conn.execute(
        f"SELECT r.*, b.filename FROM raw_rows r JOIN batches b ON b.id = r.batch_id WHERE r.id IN ({marks}) ORDER BY r.id", ids)
    return [{**dict(row), "data": json.loads(row["data"])} for row in found]


def record_ids(conn, result: Result) -> dict[int, int]:
    """Python id() of each record -> its permanent number (the oldest of its homes' numbers)."""
    numbers = {row["home_key"]: row["id"] for row in conn.execute("SELECT * FROM home_ids")}
    return {id(record): min(numbers[key] for key in record.keys) for record in result.records}


def history(conn, record, record_id: int) -> list[dict]:
    """Every change to this home or to any row behind it, oldest first."""
    marks = ",".join("?" * len(record.rows))
    keys = ",".join("?" * len(record.keys))
    return [dict(row) for row in conn.execute(
        f"SELECT * FROM changes WHERE record_id = ? OR raw_row_id IN ({marks}) "
        f"OR record_id IN (SELECT id FROM home_ids WHERE home_key IN ({keys})) ORDER BY id",
        (record_id, *(row.id for row in record.rows), *sorted(record.keys)))]


def batch_preview(conn, batch_id: int, rules: dict) -> tuple[dict, Result]:
    """What this batch looks like alongside everything already published. Saves nothing."""
    own = load_rows(conn, batch_id)
    others = [row for row in load_rows(conn) if row.batch_id != batch_id]
    automatic = build(others + own, [], rules)
    actual = build(others + own, load_decisions(conn), rules)
    return summarize(own, automatic, actual), actual


def previous_quality(conn, batch: dict) -> dict[str, dict]:
    """For each source, its quality the last time it was in a published import."""
    before = batch["sequence"] or _next_sequence(conn)
    found = conn.execute(
        "SELECT summary FROM batches WHERE status = 'published' AND sequence < ? ORDER BY sequence", (before,))
    latest = {}
    for row in found:
        latest.update(json.loads(row["summary"])["sources"])
    return latest


# ---- Writing ----------------------------------------------------------------

def stage(conn, filename: str, content: bytes, person: str, rules: dict, today: date) -> int:
    """Store the raw rows and clean a copy. Nothing reaches the final records yet."""
    file = read_csv(content, rules)
    with transaction(conn):
        existing = conn.execute(
            "SELECT id, status FROM batches WHERE content_hash = ? AND status IN ('staged', 'held', 'published')",
            (file.content_hash,)).fetchone()
        if existing:
            raise DuplicateFile(existing["id"], existing["status"])
        batch_id = conn.execute(
            "INSERT INTO batches (filename, content_hash, status, missing_columns, columns, ignored) VALUES (?, ?, 'staged', ?, ?, ?)",
            (filename, file.content_hash, *map(json.dumps, (file.missing, file.columns, file.ignored)))).lastrowid
        raw_ids = [
            conn.execute("INSERT INTO raw_rows (batch_id, line, data) VALUES (?, ?, ?)",
                         (batch_id, row["line"], json.dumps(row["values"]))).lastrowid
            for row in file.rows
        ]
        _log_event(conn, batch_id, person, "uploaded")
        if file.missing:
            reason = f"Missing required columns: {', '.join(file.missing)}."
        else:
            _save_clean_rows(conn, batch_id, raw_ids, clean_file(file, rules, today))
            reason = _too_many_rejected(conn, batch_id, rules)
        if reason:
            conn.execute("UPDATE batches SET status = 'held', hold_reason = ? WHERE id = ?", (reason, batch_id))
            _log_event(conn, batch_id, AUTOMATIC, "held", reason)
    return batch_id


def publish(conn, batch_id: int, person: str, rules: dict, note: str = "") -> None:
    """Make a staged batch count. A held batch needs a written reason, and complete columns."""
    with transaction(conn):
        batch = _require(conn, batch_id, "staged", "held")
        if batch["missing_columns"]:
            raise StoreError("This file is missing required columns, so it can't be published. Fix the file and upload it again.")
        # Other imports may have been published or rolled back since the upload, so check again.
        reason = _too_many_rejected(conn, batch_id, rules)
        if (reason or batch["status"] == "held") and not note.strip():
            raise StoreError(f"This import is on hold. {reason or batch['hold_reason']} To publish it anyway, say why.")
        summary, _ = batch_preview(conn, batch_id, rules)
        conn.execute("UPDATE batches SET status = 'published', sequence = ?, summary = ? WHERE id = ?",
                     (_next_sequence(conn), json.dumps(summary), batch_id))
        _log_event(conn, batch_id, person, "published", note)
        _refresh(conn, rules, f"Import {batch_id} was published by {person}.")


def discard(conn, batch_id: int, person: str) -> None:
    with transaction(conn):
        _require(conn, batch_id, "staged", "held")
        conn.execute("UPDATE batches SET status = 'discarded' WHERE id = ?", (batch_id,))
        _log_event(conn, batch_id, person, "discarded")


def roll_back(conn, batch_id: int, person: str, rules: dict) -> None:
    """Take a published batch out. Its raw rows and any human decisions are kept."""
    with transaction(conn):
        _require(conn, batch_id, "published")
        conn.execute("UPDATE batches SET status = 'rolled_back' WHERE id = ?", (batch_id,))
        _log_event(conn, batch_id, person, "rolled back")
        _refresh(conn, rules, f"Import {batch_id} was rolled back by {person}.")


def save_decision(conn, rules: dict, person: str, action: str, keys, other_keys=(), field=None, value=None,
                  evidence=(), note: str = "") -> None:
    """Call inside a transaction, so the check that led here and the save can't be split."""
    conn.execute(
        "INSERT INTO decisions (at, person, action, keys, other_keys, field, value, evidence, note) VALUES (?,?,?,?,?,?,?,?,?)",
        (now(), person, action, json.dumps(sorted(keys)), json.dumps(sorted(other_keys)), field,
         json.dumps(value), json.dumps(list(evidence)), note))
    _refresh(conn, rules, f"{person} made a decision.", person)


def refresh_after_rule_change(conn, rules: dict) -> None:
    """Run at startup: if rules.yaml changed how sources rank, log what that changed."""
    with transaction(conn):
        _refresh(conn, rules, "rules.yaml or the app changed.")


def _require(conn, batch_id: int, *statuses: str) -> dict:
    batch = get_batch(conn, batch_id)
    if not batch:
        raise StoreError("That import doesn't exist.")
    if batch["status"] not in statuses:
        raise StoreError(f"Import {batch_id} is {batch['status'].replace('_', ' ')}, so that can't be done now.")
    return batch


def _next_sequence(conn) -> int:
    return conn.execute("SELECT COALESCE(MAX(sequence), 0) + 1 FROM batches").fetchone()[0]


def _too_many_rejected(conn, batch_id: int, rules: dict) -> str | None:
    own = load_rows(conn, batch_id)
    others = [row for row in load_rows(conn) if row.batch_id != batch_id]
    share = rejected_percent(own, build(others + own, [], rules))
    limit = rules["imports"]["max_rejected_percent"]
    return f"{share:.0f}% of the rows were rejected. The limit is {limit}%." if share > limit else None


def _log_event(conn, batch_id: int, person: str, action: str, note: str = "") -> None:
    conn.execute("INSERT INTO batch_events (batch_id, at, person, action, note) VALUES (?, ?, ?, ?, ?)",
                 (batch_id, now(), person, action, note))


def _log_change(conn, at, person, field, old, new, rule, reason, raw_row_id=None, record_id=None) -> None:
    conn.execute(
        "INSERT INTO changes (at, person, raw_row_id, record_id, field, old_value, new_value, rule, reason) VALUES (?,?,?,?,?,?,?,?,?)",
        (at, person, raw_row_id, record_id, field, _text(old), _text(new), rule, reason))


def _text(value) -> str:
    return "" if value is None else str(value)


def _save_clean_rows(conn, batch_id: int, raw_ids: list[int], rows: list[CleanRow]) -> None:
    at = now()
    for raw_id, row in zip(raw_ids, rows, strict=True):
        conn.execute("INSERT INTO clean_rows VALUES (?, ?, ?)", (raw_id, batch_id, json.dumps(row.to_dict())))
        for change in row.changes:
            _log_change(conn, at, AUTOMATIC, change["field"], change["old"], change["new"], change["rule"],
                        change["reason"], raw_row_id=raw_id)
        if row.reject_reason:
            _log_change(conn, at, AUTOMATIC, "row", "arrived", "rejected", "row.rejected", row.reject_reason, raw_row_id=raw_id)


def _refresh(conn, rules: dict, cause: str, person: str = AUTOMATIC) -> None:
    """Rebuild the final records and log every difference from the last snapshot."""
    result = current_result(conn, rules)
    conn.executemany("INSERT OR IGNORE INTO home_ids (home_key) VALUES (?)",
                     [(row.key,) for record in result.records for row in record.rows])
    numbers = record_ids(conn, result)
    old = {row["record_id"]: json.loads(row["data"]) for row in conn.execute("SELECT * FROM snapshots")}
    at = now()

    for record in result.records:
        number = numbers[id(record)]
        before = old.pop(number, None)
        after = {
            "title": record.title, "status": record.status, "row_ids": [row.id for row in record.rows],
            "values": {name: final.value for name, final in record.fields.items()},
        }
        if before == after:
            continue

        def log(field, old_value, new_value, rule, reason, who=AUTOMATIC, raw_row_id=None):
            _log_change(conn, at, who, field, old_value, new_value, rule, reason, raw_row_id, number)

        if before is None:
            log("record", "", record.title, "record.created", cause)
        elif before["title"] != record.title:
            log("record", before["title"], record.title, "record.renamed", cause, person)
        known_rows = set(before["row_ids"]) if before else set()
        for row in record.rows:
            if row.id not in known_rows:
                for name, final in record.fields.items():
                    if final.value is not None and row.cells[name].value != final.value:
                        log(name, row.cells[name].value, final.value, final.rule, final.reason,
                            final.sources[0] if final.rule == "human" else AUTOMATIC, row.id)
        if before:
            for name, final in record.fields.items():
                if before["values"][name] != final.value:
                    log(name, before["values"][name], final.value, final.rule, f"{final.reason} {cause}",
                        final.sources[0] if final.rule == "human" else AUTOMATIC)
        if before is None or before["status"] != record.status:
            log("status", before["status"] if before else "", record.status, f"status.{record.status}",
                _why(record), person if before else AUTOMATIC)
        conn.execute("INSERT OR REPLACE INTO snapshots VALUES (?, ?)", (number, json.dumps(after)))

    for number, before in old.items():
        _log_change(conn, at, person, "record", before["title"], "", "record.removed",
                    f"{cause} Its rows are gone or belong to another record now.", record_id=number)
        conn.execute("DELETE FROM snapshots WHERE record_id = ?", (number,))


def _why(record) -> str:
    if record.reject_reason:
        return record.reject_reason
    reasons = [issue.message for issue in record.issues] + [match.reason for match in record.near]
    return " ".join(reasons) or "Nothing left to decide."


