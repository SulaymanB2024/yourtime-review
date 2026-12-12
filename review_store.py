"""Private user decisions, separate from observed context and agent artifacts."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import date, datetime, timezone
from itertools import pairwise

import secure_store


class ReviewInputError(ValueError):
    """An intentional, content-free instruction safe to show in the review app."""


def _rows(query: str, args: tuple = ()) -> list[tuple]:
    if not secure_store.DB_PATH.exists():
        return []
    with secure_store.read_only(secure_store.DB_PATH) as db:
        try:
            return db.execute(query, args).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return []  # Before the first schema migration only.
            raise


def saved_projects() -> list[dict]:
    return [{"id": row[0], "name": row[1], "aliases": json.loads(row[2])} for row in
            _rows("SELECT id,name,aliases_json FROM activity_review_projects ORDER BY name")]


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ReviewInputError(f"Enter between 1 and {limit} characters")
    value = value.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ReviewInputError("Use one line of plain text")
    return value


def save_project(name: str, aliases: list[str], identity: str | None = None) -> dict:
    from activity_attribution import GENERIC_ALIASES

    name = _text(name, 80)
    if not isinstance(aliases, list) or len(aliases) > 12:
        raise ReviewInputError("Use at most 12 specific project aliases")
    clean = []
    for value in aliases:
        alias = _text(value, 100)
        normalized = re.sub(r"[^a-z0-9]+", " ", alias.casefold()).strip()
        if len(normalized) < 4 or normalized in GENERIC_ALIASES:
            raise ReviewInputError("Use a distinctive project name or domain as the alias")
        if alias not in clean:
            clean.append(alias)
    identity = identity or "user-" + uuid.uuid4().hex[:20]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", identity):
        raise ReviewInputError("Invalid project")
    with secure_store.connect() as db:
        db.execute("INSERT INTO activity_review_projects VALUES (?,?,?,?) "
                   "ON CONFLICT(id) DO UPDATE SET name=excluded.name,aliases_json=excluded.aliases_json",
                   (identity, name, json.dumps(clean), datetime.now(timezone.utc).isoformat()))
    return {"id": identity, "name": name, "aliases": clean}


def active_overrides(day: date | None = None) -> list[dict]:
    query = ("SELECT start_utc,end_utc,project_set,project_id,activity_kind FROM activity_reviews "
             "WHERE active=1")
    rows = _rows(query + (" AND day_local=?" if day else "") + " ORDER BY start_utc,id",
                 (day.isoformat(),) if day else ())
    result = []
    for start, end, project_set, project, activity in rows:
        row = {"start_utc": start, "end_utc": end}
        if project_set:
            row["project_id"] = project
        if activity is not None:
            row["activity_kind"] = activity
        result.append(row)
    return result


def merge_overrides(legacy: list[dict], confirmed: list[dict]) -> list[dict]:
    """Explicit DB decisions supersede the same legacy field only within scope."""
    result = []
    for row in legacy:
        try:
            start, end = (datetime.fromisoformat(row[key]) for key in ("start_utc", "end_utc"))
            boundaries = {start, end}
            overlaps = []
            for current in confirmed:
                lower, upper = (datetime.fromisoformat(current[key]) for key in ("start_utc", "end_utc"))
                if lower < end and upper > start:
                    boundaries.update((max(start, lower), min(end, upper)))
                    overlaps.append((lower, upper, current))
            ordered = sorted(boundaries)
            for lower, upper in pairwise(ordered):
                part = {**row, "start_utc": lower.isoformat(), "end_utc": upper.isoformat()}
                for at, until, current in overlaps:
                    if at < upper and until > lower:
                        for field in ("project_id", "activity_kind"):
                            if field in current:
                                part.pop(field, None)
                if "project_id" in part or "activity_kind" in part:
                    result.append(part)
        except (KeyError, TypeError, ValueError):
            continue
    return result + confirmed


def revision(day: date, db: sqlite3.Connection | None = None) -> str:
    query = ("SELECT id,start_utc,end_utc,project_set,project_id,activity_kind,active,created_at_utc "
             "FROM activity_reviews WHERE day_local=? ORDER BY id")
    rows = db.execute(query, (day.isoformat(),)).fetchall() if db else _rows(query, (day.isoformat(),))
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def set_correction(day: date, start: str, end: str, *, expected_revision: str,
                   project_set: bool = False, project_id: str | None = None,
                   activity_kind: str | None = None) -> str:
    from activity_attribution import ACTIVITIES, effective_preferences
    from daily_analysis import ZONE

    lower, upper = (datetime.fromisoformat(value) for value in (start, end))
    if lower.tzinfo is None or upper.tzinfo is None or not 0 < (upper - lower).total_seconds() <= 900:
        raise ReviewInputError("Choose one observed review interval")
    if lower.astimezone(ZONE).date() != day or upper.astimezone(ZONE).date() not in (day, day.fromordinal(day.toordinal()+1)):
        raise ReviewInputError("Interval is outside this day")
    if not project_set and activity_kind is None:
        raise ReviewInputError("Choose a project or activity to change")
    if project_id is not None and project_id not in {p["id"] for p in effective_preferences()["projects"]}:
        raise ReviewInputError("Project is no longer available")
    if activity_kind is not None and activity_kind not in ACTIVITIES:
        raise ReviewInputError("Choose a listed activity")
    identity = uuid.uuid4().hex
    with secure_store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if revision(day, db) != expected_revision:
            raise ReviewInputError("This day changed in another review. Reload before saving")
        # The review API uses non-overlapping 15-minute cells. A new decision
        # replaces the same cell while omitted fields retain its prior decision.
        prior = db.execute("SELECT id,start_utc,end_utc,project_set,project_id,activity_kind "
                           "FROM activity_reviews WHERE day_local=? AND active=1 "
                           "AND start_utc<? AND end_utc>?", (day.isoformat(), end, start)).fetchall()
        for old_id, old_start, old_end, old_set, old_project, old_activity in prior:
            if old_start != start or old_end != end:
                raise ReviewInputError("Overlapping review interval changed. Reload before saving")
            if not project_set and old_set:
                project_set, project_id = True, old_project
            if activity_kind is None:
                activity_kind = old_activity
            db.execute("UPDATE activity_reviews SET active=0 WHERE id=?", (old_id,))
        db.execute("INSERT INTO activity_reviews VALUES (?,?,?,?,?,?,?,?,?)",
                   (identity, day.isoformat(), start, end, int(project_set), project_id,
                    activity_kind, 1, datetime.now(timezone.utc).isoformat()))
    return identity


def clear_correction(day: date, start: str, end: str, expected_revision: str) -> None:
    with secure_store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if revision(day, db) != expected_revision:
            raise ReviewInputError("This day changed in another review. Reload before saving")
        db.execute("UPDATE activity_reviews SET active=0 WHERE day_local=? AND start_utc=? "
                   "AND end_utc=? AND active=1", (day.isoformat(), start, end))


def day_summary(day: date) -> dict:
    from activity_attribution import effective_preferences

    projects = {row["id"]: row["name"] for row in effective_preferences()["projects"]}
    outcomes = [{"id": row[0], "project_id": row[1], "project": projects.get(row[1]),
                 "label": row[2], "evidence_tier": "user_confirmed_result"} for row in
                _rows("SELECT id,project_id,label FROM confirmed_outcomes WHERE day_local=? "
                      "AND active=1 ORDER BY created_at_utc", (day.isoformat(),))]
    return {"confirmed_outcomes": outcomes}


def record_outcome(day: date, label: str, project_id: str | None = None) -> str:
    from activity_attribution import effective_preferences

    label = _text(label, 180)
    if project_id is not None and project_id not in {p["id"] for p in effective_preferences()["projects"]}:
        raise ReviewInputError("Choose a listed project")
    identity = uuid.uuid4().hex
    with secure_store.connect() as db:
        db.execute("INSERT INTO confirmed_outcomes VALUES (?,?,?,?,?,?)",
                   (identity, day.isoformat(), project_id, label, 1, datetime.now(timezone.utc).isoformat()))
    return identity


def retract_outcome(day: date, identity: str) -> None:
    with secure_store.connect() as db:
        db.execute("UPDATE confirmed_outcomes SET active=0 WHERE id=? AND day_local=?", (identity, day.isoformat()))
