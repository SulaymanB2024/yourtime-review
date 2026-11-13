"""Evidence-first life categories and non-additive accounting of a day.

Categories describe recorded context. They do not grade attention, goals or waste.
Remembered rules are explicit preferences; ambiguous overlapping sources abstain.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from private_io import read_private_json
from secure_store import DB_PATH, STATE_DIR
from context_patterns import SENSITIVE_RE

CATEGORIES = {
    "work": "Work", "study": "Study", "leisure": "Leisure",
    "social": "Social", "life_admin": "Life admin", "health": "Health",
    "other": "Other", "unknown": "Unknown",
}
PREFERENCES = STATE_DIR / "life-category-preferences.json"
OFFLINE = STATE_DIR / "offline-activities.json"
PHONE_CONTEXT_NAMES = {
    "com.facebook.hatch": "Muse from Meta",
    "com.burbn.instagram": "Instagram",
    "com.google.ios.youtubemusic": "YouTube Music",
    "com.toyopagroup.picaboo": "Snapchat",
}
PATTERNS = (
    ("study", re.compile(r"\b(homework|lecture|coursework|problem set|exam preparation|canvas|instructure|studying|assignment)\b", re.I)),
    ("health", re.compile(r"\b(workout|exercise|meditation|fitness|running|walking)\b", re.I)),
    ("life_admin", re.compile(r"\b(job application|internship|careers|recruiting|appointment|personal banking|groceries)\b", re.I)),
    ("leisure", re.compile(r"\b(netflix|chess|gaming|video game|spotify|youtube music|instagram|tiktok)\b", re.I)),
    ("work", re.compile(r"\b(software development|project planning|code review)\b", re.I)),
)


def read_preferences(path: Path = PREFERENCES) -> dict:
    return read_private_json(path)


def read_offline(path: Path = OFFLINE) -> list[dict]:
    value = read_preferences(path)
    activities = value.get("activities", [])
    return [item for item in activities if isinstance(item, dict)][:5000] if isinstance(activities, list) else []


def classify_context(app=None, title=None, *, topic=None, ocr=None, rules=()) -> dict:
    text = " ".join(str(x or "") for x in (PHONE_CONTEXT_NAMES.get(app, app), title, topic))[:1000]
    if SENSITIVE_RE.search(text):
        return {"category": "unknown", "basis": "sensitive_context", "task_key": None}
    fields = {"app": str(app or ""), "title": str(title or ""), "topic": str(topic or "")}
    for rule in list(rules or ())[:200]:
        if not isinstance(rule, dict) or rule.get("category") not in CATEGORIES:
            continue
        match = rule.get("match", {})
        if not isinstance(match, dict) or not match or set(match) - fields.keys():
            continue
        if all(isinstance(value, str) and value.strip()
               and value.casefold() in fields[key].casefold() for key, value in match.items()):
            task = str(rule.get("task", ""))[:120].strip() or None
            return {"category": rule["category"], "basis": "remembered_rule", "task_key": task,
                    "goal_id": rule.get("goal_id"), "waste_marked": rule.get("waste") is True,
                    "planned": rule.get("planned") is True}
    found = {category for category, pattern in PATTERNS if pattern.search(text)}
    if len(found) == 1:
        return {"category": found.pop(), "basis": "recorded_context", "task_key": None}
    if not found and ocr and not SENSITIVE_RE.search(ocr[:800]):
        found = {category for category, pattern in PATTERNS if pattern.search(ocr[:800])}
        if len(found) == 1:
            return {"category": found.pop(), "basis": "bounded_ocr_context", "task_key": None}
    return {"category": "unknown", "basis": "ambiguous_context" if found else "insufficient_context",
            "task_key": None}


def support_intervals(segment: dict) -> list[tuple[datetime, datetime, float]]:
    """Exact support where available; legacy weighted envelopes stay explicit."""
    start, end = (datetime.fromisoformat(segment[key]) for key in ("start_utc", "end_utc"))
    if start.tzinfo is None or end.tzinfo is None or end <= start:
        return []
    supports = segment.get("support_runs")
    if supports is not None:
        intervals = []
        for run in supports:
            at = max(start, datetime.fromisoformat(run["start_utc"]))
            until = min(end, datetime.fromisoformat(run["end_utc"]))
            if until > at:
                weight = run.get("weight", 1.0)
                if isinstance(weight, (int, float)) and math.isfinite(weight) and 0 < weight <= 1:
                    intervals.append((at, until, weight))
        # Mixed-weight overlaps also form a union, never additive support.
        events = [(at, 1, index) for index, (at, _, _) in enumerate(intervals)]
        events += [(until, -1, index) for index, (_, until, _) in enumerate(intervals)]
        merged, active, cursor = [], {}, None
        for point, change, index in sorted(events):
            if cursor is not None and point > cursor and active:
                weight = max(active.values())
                if merged and merged[-1][1] == cursor and merged[-1][2] == weight:
                    merged[-1] = (merged[-1][0], point, weight)
                else:
                    merged.append((cursor, point, weight))
            if change == 1:
                active[index] = intervals[index][2]
            else:
                active.pop(index, None)
            cursor = point
        return merged
    seconds = float(segment.get("sampled_seconds", segment.get("seconds", (end - start).total_seconds())))
    if not math.isfinite(seconds) or seconds <= 0:
        return []
    return [(start, end, min(1.0, seconds / (end - start).total_seconds()))]


def ocr_hints(start: datetime, end: datetime, *, db_path: Path = DB_PATH) -> list[dict]:
    """Classify bounded OCR locally; never duplicate OCR bodies into the dashboard."""
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        rows = db.execute("SELECT s.timestamp_utc,s.active_app,s.active_window,substr(s.ocr_text,1,800) "
                          "FROM screenshots s JOIN capture_provenance p ON p.path=s.path "
                          "WHERE s.timestamp_utc>=? AND s.timestamp_utc<? "
                          "AND s.ocr_status='complete' AND p.sampler_alignment_status='aligned' "
                          "AND p.identity_verification_status='consistent_before_after' "
                          "ORDER BY s.timestamp_utc LIMIT 5000",
                          (start.isoformat(), end.isoformat())).fetchall()
    result = []
    for at, app, title, text in rows:
        label = classify_context(app, title, ocr=text)
        if label["basis"] == "bounded_ocr_context":
            result.append({"timestamp_utc": at, "app": app, "window": title, **label})
    return result


def _window(report: dict, preferences: dict) -> tuple[datetime, datetime, str]:
    start = datetime.fromisoformat(report["start_utc"])
    end = datetime.fromisoformat(report["analyzed_through_utc"])
    from daily_analysis import ZONE
    value = preferences.get("waking_window")
    if isinstance(value, dict):
        try:
            clocks = [datetime.strptime(value[key], "%H:%M").time() for key in ("start", "end")]
            day = start.astimezone(ZONE).date()
            lower = datetime.combine(day, clocks[0], tzinfo=ZONE).astimezone(timezone.utc)
            upper = datetime.combine(day, clocks[1], tzinfo=ZONE).astimezone(timezone.utc)
            if upper <= lower:
                raise ValueError("Waking window must be within one local day")
            lower, upper = max(start, lower), min(end, upper)
            if upper > lower:
                return lower, upper, "configured_waking_window"
            point = min(end, lower)
            return point, point, "configured_waking_window"
        except (KeyError, TypeError, ValueError):
            pass
    return start, end, "elapsed_day_waking_window_unknown"


def account_day(report: dict, *, preferences=None, hints=(), offline=()) -> dict:
    preferences = preferences or {}
    start, end, scope = _window(report, preferences)
    events = []
    rows = []
    hint_groups = {}
    for hint in hints:
        key = (hint.get("app"), hint.get("window"))
        hint_groups.setdefault(key, []).append((datetime.fromisoformat(hint["timestamp_utc"]), hint))
    for values in hint_groups.values():
        values.sort(key=lambda pair: pair[0])
    # Index once per context; fragmented days revisit the same anchors often.
    hint_times = {key: [item[0] for item in values] for key, values in hint_groups.items()}
    anchor_radius = timedelta(seconds=30)

    def add(at, until, row, weight=1.0):
        at, until = max(start, at), min(end, until)
        if until <= at:
            return
        index = len(rows)
        rows.append({**row, "weight": weight})
        events.extend(((at, 1, index), (until, -1, index)))

    for source, segments in (("mac", report["mac"]["segments"]), ("iphone", report["iphone"].get("sessions", []))):
        for segment in segments:
            if source == "mac" and segment.get("state") not in {"active", "unattributed"}:
                continue
            app, title = segment.get("app"), segment.get("window")
            label = classify_context(app, title, rules=preferences.get("rules", []))
            base = {**label, "source": source, "app": app,
                    "title": "[Sensitive context]" if label["basis"] == "sensitive_context" else title,
                    "secondary": False, "priority": 1}
            candidates = hint_groups.get((app, title), []) if source == "mac" else []
            for at, until, weight in support_intervals(segment):
                if label["category"] != "unknown" or not candidates:
                    add(at, until, base, weight)
                    continue
                # OCR context contributes only within its real ±30s anchor.
                times = hint_times[(app, title)]
                first = bisect_left(times, at - anchor_radius)
                last = bisect_left(times, until + anchor_radius)
                hint_events = [(at, 0, "unknown"), (until, 0, "unknown")]
                for captured, hint in candidates[first:last]:
                    lower, upper = max(at, captured - anchor_radius), min(until, captured + anchor_radius)
                    if upper <= lower:
                        continue
                    hint_events.extend(((lower, 1, hint["category"]), (upper, -1, hint["category"])))
                cursor, labels = at, Counter()
                for point, change, category in sorted(hint_events):
                    if point > cursor:
                        if len(labels) == 1:
                            row = {**base, "category": next(iter(labels)), "basis": "bounded_ocr_context"}
                        else:
                            row = {**base, "basis": "conflicting_ocr_context"} if labels else base
                        add(cursor, point, row, weight)
                        cursor = point
                    if change:
                        labels[category] += change
                        if labels[category] <= 0:
                            labels.pop(category, None)
    for item in offline:
        if item.get("evidence") not in {"user_confirmed", "device_observed"} or item.get("category") not in CATEGORIES:
            continue  # A calendar plan never becomes an observed activity.
        try:
            at, until = (datetime.fromisoformat(item[key]) for key in ("start_utc", "end_utc"))
            if at.tzinfo is None or until.tzinfo is None:
                continue
            label = str(item.get("label", CATEGORIES[item["category"]]))[:160]
            label = "[Sensitive context]" if SENSITIVE_RE.search(label) else label
            add(at, until, {"category": item["category"], "basis": item["evidence"], "source": "offline",
                            "app": None, "title": label,
                            "secondary": bool(item.get("secondary")),
                            "priority": 2 if item.get("primary") is True else 1, "task_key": None,
                            "planned": item.get("planned") is True,
                            "waste_marked": item.get("evidence") == "user_confirmed" and item.get("waste") is True})
        except (KeyError, TypeError, ValueError):
            continue
    events.extend(((start, 0, -1), (end, 0, -1)))
    active = {}
    cursor = start
    totals, bases = Counter(), Counter()
    slices = []
    overlap_seconds = 0.0
    goal_seconds, marked_waste = 0.0, 0.0
    goals = {item["id"] for item in preferences.get("goals", [])
             if isinstance(item, dict) and isinstance(item.get("id"), str)}
    for at, direction, index in sorted(events):
        if at > cursor:
            current = list(active.values())
            primary = [row for row in current if not row["secondary"]]
            secondary = [row for row in current if row["secondary"]]
            if primary:
                priority = max(row["priority"] for row in primary)
                eligible = [row for row in primary if row["priority"] == priority]
                known = {row["category"] for row in eligible}
                if len(known) == 1:
                    category = next(iter(known))
                    chosen = max(eligible, key=lambda row: row["weight"])
                else:
                    category = "unknown"
                    chosen = {"basis": "conflicting_sources" if len(known) > 1 else "insufficient_context"}
                weight = max(row["weight"] for row in eligible)
            else:
                category, weight, chosen = "unknown", 1.0, {"basis": "no_activity_evidence"}
            elapsed = (at - cursor).total_seconds()
            seconds = elapsed * weight
            totals[category] += seconds
            totals["unknown"] += elapsed - seconds
            bases[chosen["basis"]] += seconds
            if category != "unknown" and primary:
                goal_ids = {row.get("goal_id") for row in eligible if row.get("goal_id") in goals}
                if len(goal_ids) == 1:
                    goal_seconds += elapsed * max(row["weight"] for row in eligible if row.get("goal_id") in goal_ids)
                marked_waste += elapsed * max((row["weight"] for row in eligible if row.get("waste_marked")), default=0)
            if len({row["source"] for row in primary}) > 1:
                overlap_seconds += elapsed
            label = chosen.get("task_key") or chosen.get("title") or chosen.get("app") or CATEGORIES[category]
            slice_row = {"start_utc": cursor.isoformat(), "end_utc": at.isoformat(), "category": category,
                         "seconds": round(seconds, 6), "basis": chosen["basis"], "label": label,
                         "goal_id": chosen.get("goal_id"),
                         "planned": any(row.get("planned") is True for row in primary),
                         "sources": sorted({row["source"] for row in current}),
                         "secondary_activities": sorted({row.get("title") or CATEGORIES[row["category"]] for row in secondary})}
            if slices and all(slices[-1][key] == slice_row[key] for key in
                              ("category", "basis", "label", "sources", "secondary_activities", "goal_id", "planned")):
                slices[-1]["end_utc"] = slice_row["end_utc"]
                slices[-1]["seconds"] += slice_row["seconds"]
            else:
                slices.append(slice_row)
            cursor = at
        if direction == 1:
            active[index] = rows[index]
        elif direction == -1:
            active.pop(index, None)
    duration = (end - start).total_seconds()
    known_seconds = sum(value for key, value in totals.items() if key != "unknown")
    waste = preferences.get("waste", {})
    waste = waste if isinstance(waste, dict) else {}
    waste_seconds, waste_status = None, "definition_not_configured"
    if isinstance(waste, dict) and waste.get("mode") == "marked_context":
        waste_seconds, waste_status = round(marked_waste, 3), "remembered_context_rules"
    elif isinstance(waste, dict) and waste.get("mode") == "unplanned_distraction":
        waste_status = "possible_distractions_need_intent_confirmation"
    elif isinstance(waste, dict) and waste.get("mode") == "category_limit" and waste.get("category") in CATEGORIES:
        limit = waste.get("daily_limit_minutes")
        if isinstance(limit, (int, float)) and not isinstance(limit, bool) and math.isfinite(limit) and limit >= 0:
            waste_seconds = round(max(0, totals[waste["category"]] - limit * 60), 3)
            waste_status = "above_configured_daily_limit"
    distractions = distraction_candidates(slices) if waste.get("mode") == "unplanned_distraction" else []
    return {"schema_version": 1, "scope": scope, "start_utc": start.isoformat(), "end_utc": end.isoformat(),
            "elapsed_seconds": duration, "categorized_seconds": round(known_seconds, 3),
            "unknown_seconds": round(totals["unknown"], 3), "overlap_seconds": round(overlap_seconds, 3),
            "categories": [{"id": key, "label": label, "seconds": round(totals[key], 3)} for key, label in CATEGORIES.items()],
            "evidence_basis_seconds": dict(bases), "slices": slices,
            "accounting_valid": abs(sum(totals.values()) - duration) < .02,
            "productivity_status": "goal_rules_available" if goals else "goal_alignment_not_configured",
            "goal_linked_seconds": round(goal_seconds, 3) if goals else None,
            "waste_status": waste_status, "wasted_seconds": waste_seconds,
            "possible_distraction_seconds": round(sum(row["seconds"] for row in distractions), 3),
            "possible_distractions": distractions,
            "context_categories_are_estimates": True}


def distraction_candidates(slices: list[dict]) -> list[dict]:
    """Short leisure detours bracketed by supported work/study; intent is unknown."""
    chains = []
    for row in slices:
        if row["category"] == "unknown" and row["seconds"] <= 1:
            continue
        if (chains and row["category"] == chains[-1]["category"]
                and row.get("planned", False) == chains[-1].get("planned", False)
                and 0 <= (datetime.fromisoformat(row["start_utc"]) - datetime.fromisoformat(chains[-1]["end_utc"])).total_seconds() <= 1):
            chains[-1]["end_utc"] = row["end_utc"]
            chains[-1]["seconds"] += row["seconds"]
        else:
            chains.append(dict(row))
    result = []
    for index, row in enumerate(chains[1:-1], 1):
        before, after = chains[index - 1], chains[index + 1]
        if row["category"] != "leisure" or row.get("planned") or not 30 <= row["seconds"] <= 15 * 60:
            continue
        if (before["category"] not in {"work", "study"} or after["category"] not in {"work", "study"}
                or min(before["seconds"], after["seconds"]) < 120):
            continue
        if ((datetime.fromisoformat(row["start_utc"]) - datetime.fromisoformat(before["end_utc"])).total_seconds() > 1
                or (datetime.fromisoformat(after["start_utc"]) - datetime.fromisoformat(row["end_utc"])).total_seconds() > 1):
            continue
        result.append({"start_utc": row["start_utc"], "end_utc": row["end_utc"], "seconds": row["seconds"],
                       "status": "possible_distraction", "basis": "leisure_between_work_or_study_contexts",
                       "intent_confirmed": False})
    return result


def context_identity(app: str | None, title: str | None) -> str:
    return hashlib.sha256(json.dumps((app, title), ensure_ascii=False).encode()).hexdigest()[:16]


def aggregate_accounting(days: list[dict]) -> dict:
    reports = [day["life_accounting"] for day in days if day.get("life_accounting")]
    totals = Counter()
    for report in reports:
        for item in report["categories"]:
            totals[item["id"]] += item["seconds"]
    return {"categories": [{"id": key, "label": label, "seconds": round(totals[key], 3)} for key, label in CATEGORIES.items()],
            "elapsed_seconds": sum(row["elapsed_seconds"] for row in reports),
            "categorized_seconds": sum(row["categorized_seconds"] for row in reports),
            "unknown_seconds": sum(row["unknown_seconds"] for row in reports),
            "days_available": len(reports), "days_missing_category_detail": len(days) - len(reports),
            "scope": "recorded_waking_windows" if reports and all(row["scope"] == "configured_waking_window" for row in reports)
                     else "recorded_days_partial_scope",
            "possible_distraction_seconds": sum(row.get("possible_distraction_seconds", 0) for row in reports),
            "context_categories_are_estimates": True}


def pack_accounting(report: dict | None) -> dict | None:
    """Compact presentation evidence without rounding or filling tiny gaps.

    Context dictionaries are reused. UTC epoch microseconds fit exact JS
    integers for this ledger; unsafe date ranges retain the ordinary format.
    The analysis API and private focus reports retain their original records.
    """
    if not report or "slices" not in report:
        return report
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    contexts, indexes, runs = [], {}, []
    for row in report["slices"]:
        times = []
        for key in ("start_utc", "end_utc"):
            delta = datetime.fromisoformat(row[key]) - epoch
            microseconds = ((delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds)
            if abs(microseconds) > 2**53 - 1:
                return report
            times.append(microseconds)
        context = {key: value for key, value in row.items() if key not in {"start_utc", "end_utc", "seconds"}}
        identity = json.dumps(context, sort_keys=True, ensure_ascii=False)
        if identity not in indexes:
            indexes[identity] = len(contexts)
            contexts.append(context)
        runs.append([*times, row["seconds"], indexes[identity]])
    return {**{key: value for key, value in report.items() if key != "slices"},
            "detail_encoding": "utc_microseconds_context_index_v1", "slice_contexts": contexts,
            "slice_runs": runs}
