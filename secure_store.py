"""Private local SQLite store for activity records; no HTTP listener."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from private_io import open_private_file, prepare_directory, validate_file

STATE_DIR = Path.home() / "Library/Application Support/personal-activity-ledger"
DB_PATH = STATE_DIR / "activity-ledger.sqlite3"

# Revision keys use the literal UTC date except for explicitly local-day tables
# and spanning/global sources. Triggers cover all writers, including imports.
REVISION_SOURCES = {
    "events": "timestamp_utc", "screenshots": "timestamp_utc",
    "capture_provenance": "captured_at_utc", "vision_descriptions": "timestamp_utc",
    "git_receipts": "committed_at_utc", "project_file_events": "timestamp_utc",
    "task_corrections": "day_local", "task_outcomes": "day_local",
    "activity_reviews": "day_local", "confirmed_outcomes": "day_local",
    "activity_review_projects": None, "calendar_items": None,
}


def ensure_source_revisions(connection: sqlite3.Connection) -> None:
    """Cheap exact invalidation, updated in the same transaction as source rows."""
    connection.execute("CREATE TABLE IF NOT EXISTS source_revision_meta ("
                       "id INTEGER PRIMARY KEY CHECK(id=1), schema_version INTEGER NOT NULL, "
                       "initialized_at_utc TEXT NOT NULL)")
    connection.execute("INSERT OR IGNORE INTO source_revision_meta VALUES (1,1,?)",
                       (datetime.now(timezone.utc).isoformat(),))
    connection.execute("CREATE TABLE IF NOT EXISTS source_revisions ("
                       "source TEXT NOT NULL, day_utc TEXT NOT NULL, revision INTEGER NOT NULL, "
                       "PRIMARY KEY(source,day_utc))")
    existing = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    changed = False
    for table, column in REVISION_SOURCES.items():
        if table not in tables:
            continue
        for operation, images in (("INSERT", ("new",)), ("DELETE", ("old",)),
                                  ("UPDATE", ("old", "new"))):
            name = f"revision_{table}_{operation.lower()}"
            if name in existing:
                continue
            statements = []
            for image in images:
                key = f"substr({image}.{column},1,10)" if column else "'*'"
                statements.append(
                    f"INSERT INTO source_revisions VALUES ('{table}',{key},1) "
                    "ON CONFLICT(source,day_utc) DO UPDATE SET revision=revision+1;"
                )
            connection.execute(f"CREATE TRIGGER {name} AFTER {operation} ON {table} "
                               f"BEGIN {' '.join(statements)} END")
            changed = True
    if changed:
        connection.execute("INSERT INTO source_revisions VALUES ('__schema__','*',1) "
                           "ON CONFLICT(source,day_utc) DO UPDATE SET revision=revision+1")


def prepare_private_dir() -> None:
    prepare_directory(STATE_DIR)


@contextmanager
def read_only(path: Path):
    """Validate existing private files without changing their permissions or creating a ledger."""
    parent = path.parent.lstat()
    if (path.parent.resolve(strict=True) != path.parent or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid() or parent.st_mode & 0o077):
        raise RuntimeError("Expected a private ledger directory")
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            info = path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            if suffix:
                continue
            raise
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise RuntimeError("Expected a private ledger file")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        yield db
    finally:
        db.close()


@contextmanager
def connect():
    prepare_private_dir()
    # Create mode 0600 before SQLite opens it. SQLite uses the database mode
    # for its WAL/SHM files; do not mutate the process-wide umask in a context
    # manager that can be used by more than one thread.
    os.close(open_private_file(DB_PATH))
    for suffix in ("-wal", "-shm", "-journal"):
        validate_file(DB_PATH.with_name(DB_PATH.name + suffix))
    connection = None
    try:
        connection = sqlite3.connect(DB_PATH, timeout=10)
        connection.execute("PRAGMA busy_timeout=10000")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
              id TEXT PRIMARY KEY,
              timestamp_utc TEXT NOT NULL,
              source TEXT NOT NULL,
              duration_seconds REAL,
              data_json TEXT NOT NULL,
              inserted_at_utc TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_time ON events(timestamp_utc);
            CREATE TABLE IF NOT EXISTS screenshots (
              path TEXT PRIMARY KEY,
              timestamp_utc TEXT NOT NULL,
              active_app TEXT,
              active_window TEXT,
              url TEXT,
              ocr_text TEXT,
              ocr_status TEXT NOT NULL,
              indexed_at_utc TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS screenshots_time ON screenshots(timestamp_utc);
            CREATE TABLE IF NOT EXISTS capture_provenance (
              path TEXT PRIMARY KEY,version INTEGER NOT NULL,captured_at_utc TEXT NOT NULL,
              identity_source TEXT NOT NULL,before_read_at_utc TEXT NOT NULL,after_read_at_utc TEXT NOT NULL,
              identity_verification_status TEXT NOT NULL,sampler_alignment_status TEXT NOT NULL,
              sample_event_id TEXT,sample_timestamp_utc TEXT,sample_age_seconds REAL,collector_run_id TEXT
            );
            CREATE INDEX IF NOT EXISTS capture_provenance_time ON capture_provenance(captured_at_utc);
            CREATE TABLE IF NOT EXISTS ocr_geometry (
              path TEXT PRIMARY KEY,
              image_width INTEGER NOT NULL,
              image_height INTEGER NOT NULL,
              boxes_json TEXT NOT NULL,
              updated_at_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS screen_features (
              path TEXT PRIMARY KEY,
              screenshot_sha256 TEXT NOT NULL,
              feature_revision INTEGER NOT NULL,
              element_count INTEGER NOT NULL,
              vector BLOB NOT NULL,
              indexed_at_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS vision_descriptions (
              path TEXT NOT NULL,
              model_sha256 TEXT NOT NULL,
              prompt_version TEXT NOT NULL,
              screenshot_sha256 TEXT NOT NULL,
              timestamp_utc TEXT NOT NULL,
              description TEXT,
              status TEXT NOT NULL,
              attempts INTEGER NOT NULL,
              elapsed_seconds REAL,
              updated_at_utc TEXT NOT NULL,
              PRIMARY KEY(path, model_sha256, prompt_version)
            );
            CREATE INDEX IF NOT EXISTS vision_descriptions_time ON vision_descriptions(timestamp_utc);
            CREATE TABLE IF NOT EXISTS git_receipts (
              id TEXT PRIMARY KEY,
              repo_common_key TEXT NOT NULL,
              repo_path TEXT NOT NULL,
              commit_sha TEXT NOT NULL,
              committed_at_utc TEXT NOT NULL,
              observed_at_utc TEXT NOT NULL,
              evidence_tier TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS git_receipts_time ON git_receipts(committed_at_utc);
            CREATE TABLE IF NOT EXISTS project_file_events (
              id TEXT PRIMARY KEY,
              timestamp_utc TEXT NOT NULL,
              project_root TEXT NOT NULL,
              relative_path TEXT NOT NULL,
              event_type TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS project_file_events_time ON project_file_events(timestamp_utc);
            CREATE TABLE IF NOT EXISTS task_corrections (
              id TEXT PRIMARY KEY,
              day_local TEXT NOT NULL,
              start_utc TEXT NOT NULL,
              end_utc TEXT NOT NULL,
              label TEXT NOT NULL,
              created_at_utc TEXT NOT NULL,
              evidence_tier TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS task_corrections_day ON task_corrections(day_local);
            CREATE TABLE IF NOT EXISTS task_outcomes (
              id TEXT PRIMARY KEY,
              day_local TEXT NOT NULL,
              label TEXT NOT NULL,
              source_correction_id TEXT NOT NULL,
              evidence_tier TEXT NOT NULL,
              created_at_utc TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS task_outcomes_day ON task_outcomes(day_local);
            CREATE TABLE IF NOT EXISTS activity_review_projects (
              id TEXT PRIMARY KEY,name TEXT NOT NULL,aliases_json TEXT NOT NULL,
              created_at_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS activity_reviews (
              id TEXT PRIMARY KEY,day_local TEXT NOT NULL,start_utc TEXT NOT NULL,end_utc TEXT NOT NULL,
              project_set INTEGER NOT NULL,project_id TEXT,activity_kind TEXT,
              active INTEGER NOT NULL,created_at_utc TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS activity_reviews_day ON activity_reviews(day_local);
            CREATE TABLE IF NOT EXISTS confirmed_outcomes (
              id TEXT PRIMARY KEY,day_local TEXT NOT NULL,project_id TEXT,label TEXT NOT NULL,
              active INTEGER NOT NULL,created_at_utc TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS confirmed_outcomes_day ON confirmed_outcomes(day_local);
            CREATE TABLE IF NOT EXISTS calendar_items (
              id TEXT PRIMARY KEY,
              source TEXT NOT NULL,
              calendar_id TEXT NOT NULL,
              start_utc TEXT NOT NULL,
              end_utc TEXT,
              title TEXT,
              completed INTEGER,
              observed_at_utc TEXT NOT NULL,
              all_day INTEGER
            );
            CREATE INDEX IF NOT EXISTS calendar_items_time ON calendar_items(start_utc);
            """
        )
        if "all_day" not in {row[1] for row in connection.execute("PRAGMA table_info(calendar_items)")}:
            connection.execute("ALTER TABLE calendar_items ADD COLUMN all_day INTEGER")
        ensure_source_revisions(connection)
        connection.commit()  # Schema installation precedes the caller's transaction.
        yield connection
        connection.commit()
    except BaseException:
        if connection is not None:
            connection.rollback()
        raise
    finally:
        if connection is not None:
            connection.close()


def insert_events(rows: list[dict]) -> int:
    added = 0
    now = datetime.now(timezone.utc).isoformat()
    with connect() as connection:
        for row in rows:
            data_json = json.dumps(row["data"], sort_keys=True, ensure_ascii=False)
            identity = json.dumps(
                [row["source"], row["timestamp_utc"], row.get("duration_seconds"), data_json],
                separators=(",", ":"),
            )
            event_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            cursor = connection.execute(
                "INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    row["timestamp_utc"],
                    row["source"],
                    row.get("duration_seconds"),
                    data_json,
                    now,
                ),
            )
            added += cursor.rowcount
    return added
