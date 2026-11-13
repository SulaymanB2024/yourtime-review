"""Finite stdio bridge for the local native review app. No network interface."""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import date, datetime, time, timedelta, timezone

import review_store
from activity_attribution import ACTIVITIES, effective_preferences, for_report
from daily_analysis import ZONE, analyze
from life_categories import support_intervals


def cells(report: dict) -> list[dict]:
    """Closed 15-minute review cells; count only exact active collector support."""
    lower = datetime.fromisoformat(report["start_utc"])
    upper = datetime.combine(date.fromisoformat(report["day_local"]) + timedelta(days=1),
                             time.min, ZONE).astimezone(timezone.utc)
    cutoff = datetime.fromisoformat(report["analyzed_through_utc"])
    attributed = for_report(report)["intervals"]
    result = []
    while lower < upper:
        end = min(upper, lower + timedelta(minutes=15))
        if end > cutoff:
            break  # A confirmation must never claim future samples.
        supported = []
        for segment in report["mac"]["segments"]:
            if segment["state"] not in ("active", "unattributed"):
                continue
            for start, stop, weight in support_intervals(segment):
                start, stop = max(lower, start), min(end, stop)
                if stop > start:
                    supported.append([start.isoformat(), stop.isoformat(),
                                      segment.get("app"), segment.get("window"), weight])
        if supported:
            start_string, end_string = lower.isoformat(), end.isoformat()
            identity = hashlib.sha256((start_string + end_string).encode()).hexdigest()[:24]
            fingerprint = hashlib.sha256(json.dumps(supported, sort_keys=True).encode()).hexdigest()
            present = [row for row in attributed if datetime.fromisoformat(row["start_utc"]) < end
                       and datetime.fromisoformat(row["end_utc"]) > lower]
            projects = list(dict.fromkeys(row.get("project") or "Unassigned" for row in present))
            activities = list(dict.fromkeys(row["activity"] for row in present))
            apps = list(dict.fromkeys(app for row in present for app in row.get("apps", [])))
            result.append({"id": identity, "start_utc": start_string, "end_utc": end_string,
                           "source_revision": fingerprint,
                           "time": lower.astimezone(ZONE).strftime("%I:%M %p").lstrip("0") + " – " +
                           end.astimezone(ZONE).strftime("%I:%M %p").lstrip("0"),
                           "observed_seconds": round(sum((datetime.fromisoformat(row[1]) -
                                                          datetime.fromisoformat(row[0])).total_seconds() * row[4]
                                                         for row in supported), 3),
                           "projects": projects, "activities": activities, "apps": apps})
        lower = end
    return result


def load(day: date, report: dict | None = None) -> dict:
    report = report or analyze(day)
    prefs = effective_preferences()
    rows = cells(report)
    return {"day": day.isoformat(), "timezone": str(ZONE),
            "revision": review_store.revision(day), "cells": rows,
            "projects": sorted(prefs["projects"], key=lambda row: row["name"].casefold()),
            "activities": [{"id": key, "name": value} for key, value in ACTIVITIES.items()],
            "observed_seconds": round(sum(row["observed_seconds"] for row in rows), 3),
            **review_store.day_summary(day)}


def handle(request: dict) -> dict:
    if not isinstance(request, dict) or not isinstance(request.get("day"), str):
        raise ValueError("Choose a date")
    day = date.fromisoformat(request["day"])
    if day > datetime.now(ZONE).date() or day < date(2020, 1, 1):
        raise ValueError("Choose a recorded day")
    action = request.get("action")
    if action == "load":
        return load(day)
    if action in ("correct", "clear"):
        report = analyze(day)
        row = next((row for row in cells(report) if row["id"] == request.get("cell_id")), None)
        if row is None or row["source_revision"] != request.get("source_revision"):
            raise ValueError("Recorded context changed. Reload before saving")
        if action == "correct":
            project_mode = request.get("project_mode", "keep")
            if project_mode not in ("keep", "set", "none"):
                raise ValueError("Choose a listed project option")
            project = request.get("project_id") if project_mode == "set" else None
            if project_mode == "set" and not isinstance(project, str):
                raise ValueError("Choose a project")
            review_store.set_correction(day, row["start_utc"], row["end_utc"],
                                        expected_revision=request.get("revision"),
                                        project_set=project_mode != "keep", project_id=project,
                                        activity_kind=request.get("activity_kind"))
        else:
            review_store.clear_correction(day, row["start_utc"], row["end_utc"], request.get("revision"))
    elif action == "project":
        review_store.save_project(request.get("name"), request.get("aliases", []))
    elif action == "outcome":
        review_store.record_outcome(day, request.get("label"), request.get("project_id"))
    elif action == "retract":
        identity = request.get("id")
        if not isinstance(identity, str) or len(identity) > 100:
            raise ValueError("Choose a recorded outcome")
        review_store.retract_outcome(day, identity)
    else:
        raise ValueError("Unknown review action")
    return load(day)


def main() -> None:
    try:
        raw = sys.stdin.buffer.read(32769)
        if len(raw) > 32768:
            raise ValueError("Review request is too large")
        result = {"ok": True, "data": handle(json.loads(raw))}
    except ValueError as exc:
        result = {"ok": False, "error": str(exc)[:220]}
    except Exception:
        # Do not copy private paths, titles, SQL or model context into logs.
        result = {"ok": False, "error": "Local review is unavailable. Reload and try again"}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
