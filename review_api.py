"""Finite stdio bridge for the local native review app. No network interface."""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import date, datetime, time, timedelta, timezone

import review_store
from activity_attribution import ACTIVITIES, effective_preferences, for_report
from daily_analysis import ZONE
from daily_analysis import review_day as analyze
from life_categories import support_intervals


def cells(report: dict) -> list[dict]:
    """Closed 15-minute review cells; count only exact active collector support."""
    start = datetime.fromisoformat(report["start_utc"])
    midnight = datetime.combine(date.fromisoformat(report["day_local"]) + timedelta(days=1),
                                time.min, ZONE).astimezone(timezone.utc)
    cutoff = min(midnight, datetime.fromisoformat(report["analyzed_through_utc"]))
    step = timedelta(minutes=15)
    count = (cutoff - start) // step  # Never offer an open cell for confirmation.

    def slices(at, until):
        """Visit only closed cells touched by this half-open interval."""
        index = max(0, (at - start) // step)
        while index < count:
            lower = start + index * step
            if lower >= until:
                break
            yield index, max(at, lower), min(until, lower + step)
            index += 1

    # Normalize each segment once. Keep private evidence inside the hash input.
    support = [[] for _ in range(count)]
    seconds = [0.0] * count
    for segment in report["mac"]["segments"]:
        if segment["state"] not in ("active", "unattributed"):
            continue
        for at, until, weight in support_intervals(segment):
            for index, a, b in slices(at, until):
                support[index].append((a.isoformat(), b.isoformat(), weight, segment["state"],
                                       segment.get("app"), segment.get("window"),
                                       segment.get("verified_site_host"), segment.get("evidence")))
                seconds[index] += (b - a).total_seconds() * weight

    attributed = [[] for _ in range(count)]
    for row in for_report(report)["intervals"]:
        at, until = (datetime.fromisoformat(row[key]) for key in ("start_utc", "end_utc"))
        # A project or activity can change even when the window title stays put.
        # Exclude time outside this cell, including a merged interval's day total.
        context = {key: value for key, value in row.items()
                   if key not in {"start_utc", "end_utc", "sampled_seconds"}}
        for index, a, b in slices(at, until):
            attributed[index].append({**context, "start_utc": a.isoformat(), "end_utc": b.isoformat()})

    result = []
    for index, supported in enumerate(support):
        if not supported:
            continue
        lower = start + index * step
        end = lower + step
        start_string, end_string = lower.isoformat(), end.isoformat()
        identity = hashlib.sha256((start_string + end_string).encode()).hexdigest()[:24]
        present = attributed[index]
        fingerprint = hashlib.sha256(json.dumps([supported, present], sort_keys=True).encode()).hexdigest()
        projects = list(dict.fromkeys(row.get("project") or "Unassigned" for row in present))
        activities = list(dict.fromkeys(row["activity"] for row in present))
        apps = list(dict.fromkeys(app for row in present for app in row.get("apps", [])))
        result.append({"id": identity, "start_utc": start_string, "end_utc": end_string,
                       "source_revision": fingerprint,
                       "time": lower.astimezone(ZONE).strftime("%I:%M %p").lstrip("0") + " – " +
                       end.astimezone(ZONE).strftime("%I:%M %p").lstrip("0"),
                       "observed_seconds": round(seconds[index], 3),
                       "projects": projects, "activities": activities, "apps": apps})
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
        raise review_store.ReviewInputError("Choose a date")
    try:
        day = date.fromisoformat(request["day"])
    except ValueError:
        raise review_store.ReviewInputError("Choose a date in YYYY-MM-DD format") from None
    if day > datetime.now(ZONE).date() or day < date(2020, 1, 1):
        raise review_store.ReviewInputError("Choose a recorded day")
    action = request.get("action")
    if action == "load":
        return load(day)
    if action in ("correct", "clear"):
        report = analyze(day)
        row = next((row for row in cells(report) if row["id"] == request.get("cell_id")), None)
        if row is None or row["source_revision"] != request.get("source_revision"):
            raise review_store.ReviewInputError("Recorded context changed. Reload before saving")
        if action == "correct":
            project_mode = request.get("project_mode", "keep")
            if project_mode not in ("keep", "set", "none"):
                raise review_store.ReviewInputError("Choose a listed project option")
            project = request.get("project_id") if project_mode == "set" else None
            if project_mode == "set" and not isinstance(project, str):
                raise review_store.ReviewInputError("Choose a project")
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
            raise review_store.ReviewInputError("Choose a recorded outcome")
        review_store.retract_outcome(day, identity)
    else:
        raise review_store.ReviewInputError("Unknown review action")
    return load(day)


def main() -> None:
    try:
        raw = sys.stdin.buffer.read(32769)
        if len(raw) > 32768:
            raise review_store.ReviewInputError("Review request is too large")
        result = {"ok": True, "data": handle(json.loads(raw))}
    except review_store.ReviewInputError as exc:
        result = {"ok": False, "error": str(exc)[:220]}
    except Exception:  # noqa: BLE001 — never propagate unexpected private error details.
        # Do not copy private paths, titles, SQL or model context into logs.
        result = {"ok": False, "error": "Local review is unavailable. Reload and try again"}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
