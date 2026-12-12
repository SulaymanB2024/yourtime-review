"""Local, bounded project/activity attribution with explicit uncertainty.

Titles support their own collector intervals. Aligned OCR supports only +/-30s
inside the same observed context. Background file writes and commits never assign
foreground time. User corrections override only their explicit time range.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

from context_patterns import EMAIL_RE, SENSITIVE_RE, URL_RE
from life_categories import support_intervals
from private_io import read_private_json, write_json
from secure_store import DB_PATH, STATE_DIR, read_only

VERSION = "observed_attribution_v3"
PREFERENCES = STATE_DIR / "activity-attribution-preferences.json"
ANCHOR_SECONDS = 30
ACTIVITIES = {
    "code_review": "Code review context", "debugging": "Debugging context",
    "coding": "Code file context", "writing": "Writing context",
    "planning": "Planning context", "research": "Research context",
    "learning": "Study / learning context", "spreadsheet": "Spreadsheet context",
    "document": "Document context", "communication": "Communication context",
    "meeting": "Meeting context", "feed_browsing": "Social feed context",
    "social_context": "Social app (purpose unknown)", "media": "Video / media",
    "music": "Music", "gaming": "Game / chess context",
    "administration": "Administrative context", "reference": "Reference / topic context",
    "ai_assistance": "AI assistant (task unknown)",
    "unclear": "Activity unknown",
}
GENERIC_ALIASES = {"work", "coding", "research", "project", "website", "site",
                   "chatgpt", "codex", "chrome", "main", "repo", "personal", "notes",
                   "token", "test", "tests", "tools", "design", "calendar", "coverage",
                   "archive", "demo", "model", "models", "analysis", "content", "data"}
GENERIC_ALIASES |= {"debugging", "writing", "planning", "documentation", "overview", "home",
                    "settings", "file", "files", "source", "draft", "drafts", "reading",
                    "review", "reviews", "workspace", "editor", "app", "admin", "chat",
                    "report", "reports", "learning", "study", "dashboard", "search", "history",
                    "music", "video", "projects", "untitled", "menu", "localhost"}
SIDEBAR_LINE = re.compile(r"^(?:recent(?: chats| projects)?|recents|chat history|history|sidebar|"
                          r"navigation|favorites|favourites|your chats|all chats|search chats|projects)\s*(?::.*)?$", re.IGNORECASE)
FOCUSED_LINE = re.compile(r"^(?:(?:current|active|focused)\s+)?(?:project|workspace|repository|repo|"
                          r"task|document|file|conversation|chat)\s*[:=—–-]\s*(.+)$|"
                          r"^main content\s*[:=—–-]\s*(.+)$|"
                          r"^(?:working on|reviewing|editing|drafting|debugging)\s+(.+)$", re.IGNORECASE)
ACTIVITY_PATTERNS = (
    ("feed_browsing", r"\b(for you|reels|news feed|timeline)\b.*\b(twitter|instagram|reddit|x)\b|\b(twitter|instagram|reddit|x)\b.*\b(for you|reels|news feed|timeline)\b"),
    ("music", r"\b(youtube music|spotify|apple music)\b"),
    ("gaming", r"\b(chess|bluestacks|netflix games|terraria|minecraft|video game)\b"),
    ("media", r"\b(youtube|netflix|vimeo|watch video)\b"),
    ("meeting", r"\b(zoom meeting|google meet|microsoft teams meeting|meeting with)\b"),
    ("communication", r"\b(gmail|outlook|messages|whatsapp|slack|inbox|compose mail)\b"),
    ("code_review", r"\b(code review|review (?:the )?(?:code|patch|pull request)|pull request|review diff)\b"),
    ("debugging", r"\b(debugging|debugger|traceback|fix (?:the )?(?:bug|build|test)|test failure)\b"),
    ("learning", r"\b(coursework|lecture|homework|exam prep(?:aration)?|problem set|canvas|instructure|lesson|masterclass)\b"),
    ("spreadsheet", r"\b(google sheets|spreadsheet|microsoft excel)\b"),
    ("document", r"\b(google docs|microsoft word|document editor)\b|\.(?:docx|odt)\b"),
    ("writing", r"\b(writing|drafting|edit (?:the )?(?:article|script)|article draft|script draft)\b"),
    ("planning", r"\b(project planning|roadmap|task brief|project spec|plan (?:the )?project)\b"),
    ("administration", r"\b(calendar|flight|registration|appointment|resume|résumé|job application)\b"),
    ("research", r"\b(literature review|research (?:paper|study|report)|market research)\b"),
    ("social_context", r"\b(instagram|twitter|reddit|linkedin)\b|^\(?\d*\)?\s*(?:home|for you)\s*[/—–-]\s*x\b"),
)


def normal(value: str) -> str:
    return " ".join(re.findall(r"[\w]+", value.casefold().replace("_", " ")))


def safe_label(value: str, maximum=120) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or SENSITIVE_RE.search(value) or EMAIL_RE.search(value) or URL_RE.search(value)):
        raise ValueError("Use a short, non-sensitive label")
    return " ".join(value.split())


def read_preferences(path: Path = PREFERENCES) -> dict:
    return read_private_json(path)


def valid_projects(items) -> list[dict]:
    if not isinstance(items, (list, tuple)):
        return []
    return [p for p in items if isinstance(p, dict) and isinstance(p.get("id"), str) and p["id"]
            and isinstance(p.get("name"), str) and p["name"].strip()
            and not SENSITIVE_RE.search(p["name"])]


def screen_context(text: str) -> str:
    """Keep focus cues, not arbitrary body references or recent-chat lists.

    OCR has no pane geometry. An explicit current-project/task line is useful
    evidence; an alias anywhere in a sidebar or discussion is not. Short single
    headings remain usable when no navigation/list context is present.
    """
    if not isinstance(text, str) or SENSITIVE_RE.search(text):
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    has_sidebar = any(SIDEBAR_LINE.match(line) for line in lines)
    explicit = []
    for line in lines:
        if has_sidebar and not re.match(r"^(?:(?:current|active|focused)\s+(?:project|workspace|repository|repo|task|document|file|conversation|chat)|main content)\s*[:=—–-]", line, re.IGNORECASE):
            continue
        match = FOCUSED_LINE.match(line)
        if match:
            explicit.append(line)
    if explicit:
        return "\n".join(explicit)
    if any(SIDEBAR_LINE.match(line) for line in lines):
        return ""
    # Do not promote a paragraph mentioning a project into a focused pane.
    if len(lines) == 1 and len(lines[0]) <= 160:
        return lines[0]
    return ""


def host_alias_matches(host: str, alias: str) -> bool:
    host, alias = host.casefold().strip("."), alias.casefold().strip(".")
    if not re.fullmatch(r"[a-z0-9.-]+", host):
        return False
    if "." in alias and re.fullmatch(r"[a-z0-9.-]+", alias):
        return host == alias or host.endswith("." + alias)
    labels = host.split(".")
    label = labels[1] if labels[0] == "www" and len(labels) > 1 else labels[0]
    return normal(label) == normal(alias)


def _project_aliases(projects: list[dict]):
    """Normalize and screen aliases once per attribution, preserving registry order."""
    for project in projects:
        if not isinstance(project, dict) or not isinstance(project.get("id"), str):
            continue
        name = project.get("name")
        if not isinstance(name, str) or SENSITIVE_RE.search(name):
            continue
        aliases = project.get("aliases", [])
        for alias in aliases if isinstance(aliases, (list, tuple)) else []:
            raw_alias = alias if isinstance(alias, str) else ""
            alias = normal(raw_alias)
            if len(alias) < 4 or alias in GENERIC_ALIASES:
                continue
            yield project["id"], name, alias, raw_alias


def project_matches(text: str, projects: list[dict], *, source="title") -> dict[str, str]:
    return _match_aliases(text, _project_aliases(projects), source, screen_context)


def _match_aliases(text, aliases, source, context):
    if not isinstance(text, str) or SENSITIVE_RE.search(text) or EMAIL_RE.search(text):
        return {}
    screen = source == "screen"
    explicit_screen = screen and any(FOCUSED_LINE.match(line.strip()) for line in text.splitlines())
    if screen:
        text = context(text)
    normalized_text = normal(text)
    normalized = " " + normalized_text + " "
    matches = {}
    if not normalized_text:
        return {}
    for project_id, name, alias, raw_alias in aliases:
        if source != "host" and " " + alias + " " not in normalized:
            continue
        # VOID is both a configured brand and a common code/documentation word.
        # Keep explicit brand headers, hosts and focus cues without matching prose.
        if (alias == "void" and source != "host" and not explicit_screen
                and not re.match(r"^\s*" + re.escape(raw_alias) + r"\s*(?:[|—–:-]|$)", text, re.IGNORECASE)):
            continue
        if source == "host" and not host_alias_matches(text, raw_alias):
            continue
        short_heading = False
        if screen and not explicit_screen:
            tail = normalized_text[len(alias):].strip() if normalized.startswith(" " + alias + " ") else ""
            short_heading = (normalized == " " + alias + " " or
                             bool(tail) and activity(tail)[0] not in {"unclear", "ai_assistance"}
                             and not re.search(r"\b(?:mentioned|previous|previously|related|sidebar|history|compare)\b", text, re.IGNORECASE))
        if not screen or explicit_screen or short_heading:
            matches[project_id] = name
    return matches


def platform_context(kind: str, text: str, app: str) -> bool:
    """A platform name in a task subject is not evidence of using that platform."""
    title = re.sub(r"\s*[-—–]\s*(?:Google Chrome|Microsoft Edge|Mozilla Firefox).*$", "", text, flags=re.IGNORECASE).strip()
    labels = {
        "music": r"youtube music|spotify|apple music",
        "media": r"youtube|netflix|vimeo",
        "gaming": r"chess|chess\.com|bluestacks|terraria|minecraft|netflix games",
        "meeting": r"google meet|zoom meeting|microsoft teams meeting",
        "communication": r"gmail|outlook|messages|whatsapp|slack",
        "social_context": r"instagram|twitter|reddit|linkedin|x",
        "feed_browsing": r"instagram|twitter|reddit|x",
    }
    if re.search(r"(?:^|[|/•—–-]\s*)(?:" + labels[kind] + r")\s*$", title, re.IGNORECASE):
        return True
    if kind == "communication" and re.match(r"^(?:inbox|sent|drafts)(?:\s*\(\d+\))?(?:\s*[-—–|:]|$)", title, re.IGNORECASE):
        return True
    if kind == "meeting" and re.match(r"^Meet\s*[-—–]", title, re.IGNORECASE):
        return True
    app_names = {
        "music": r"spotify|youtubemusic|apple\.music",
        "media": r"youtube|netflix|vimeo",
        "gaming": r"chess|bluestacks|terraria|minecraft",
        "meeting": r"zoom|msteams|facetime",
        "communication": r"mobilesms|messages|whatsapp|slack|outlook|(?:^|\.)mail$",
        "social_context": r"instagram|twitter|reddit|linkedin",
        "feed_browsing": r"instagram|twitter|reddit",
    }
    return bool(re.search(app_names[kind], app, re.IGNORECASE))


@lru_cache(maxsize=4096)
def activity(text: str, app: str = "") -> tuple[str, str]:
    if SENSITIVE_RE.search(text):
        return "unclear", "sensitive_context"
    # A guide/article about an action does not establish that action. Keep the
    # useful topic/view context without claiming code review, debugging or study.
    if (re.search(r"\b(?:guide|tutorial|documentation|reference|how to|best practices)\b", text, re.IGNORECASE)
            and not re.search(r"\b(?:youtube|netflix|vimeo)\b", text, re.IGNORECASE)
            and not re.search(r"\b(?:vscode|visual studio code|xcode|pycharm)\b", app, re.IGNORECASE)):
        return "reference", "observed_title"
    for kind, pattern in ACTIVITY_PATTERNS:
        if (re.search(pattern, text, re.IGNORECASE)
                and (kind not in {"music", "media", "gaming", "meeting", "communication", "social_context", "feed_browsing"}
                     or platform_context(kind, text, app))):
            return kind, "observed_title"
    # A code filename in an editor supports a code view, not completed coding.
    if (re.search(r"\b(vscode|visual studio code|xcode|pycharm)\b", app, re.IGNORECASE)
            and re.search(r"\.(py|tsx?|jsx?|rs|swift|go|cpp|java)\b", text, re.IGNORECASE)):
        return "coding", "observed_title"
    if re.search(r"codex|chatgpt|claude", app + " " + text, re.IGNORECASE):
        return "ai_assistance", "app_context_only"
    if re.search(r"messages|whatsapp|slack|mail", app, re.IGNORECASE):
        return "communication", "app_context_only"
    for kind in ("music", "media", "gaming", "meeting", "communication", "social_context"):
        if platform_context(kind, text, app):
            return kind, "observed_title" if platform_context(kind, text, "") else "app_context_only"
    return "unclear", "insufficient_context"


def read_anchors(start: str, end: str, *, db_path=None) -> list[dict]:
    """Only aligned, identity-verified captures may assign timed context."""
    db_path = DB_PATH if db_path is None else Path(db_path)
    if not db_path.is_file():
        return []
    try:
        with read_only(db_path) as db:
            rows = db.execute(
                "SELECT s.path,s.timestamp_utc,s.active_app,s.active_window,substr(s.ocr_text,1,3000) "
                "FROM screenshots s JOIN capture_provenance p ON p.path=s.path "
                "WHERE s.timestamp_utc>=? AND s.timestamp_utc<? AND s.ocr_status='complete' "
                "AND p.sampler_alignment_status='aligned' "
                "AND p.identity_verification_status='consistent_before_after' ORDER BY s.timestamp_utc",
                (start, end)).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return []  # Earlier ledgers do not always have aligned captures.
        raise
    return [{"id": hashlib.sha256(path.encode()).hexdigest()[:20], "timestamp_utc": at,
             "app": app, "window": title, "text": text}
            for path, at, app, title, text in rows if text and not SENSITIVE_RE.search(text)]


def attribute(segments: list[dict], *, preferences=None, anchors=()) -> dict:
    preferences = preferences if isinstance(preferences, dict) else {}
    projects = valid_projects(preferences.get("projects", []))
    known_projects = {p["id"]: p["name"] for p in projects}
    overrides = []
    override_items = preferences.get("overrides", [])
    for item in override_items if isinstance(override_items, (list, tuple)) else []:
        try:
            lower, upper = (datetime.fromisoformat(item[k]) for k in ("start_utc", "end_utc"))
            project_valid = ("project_id" not in item or item["project_id"] is None
                             or isinstance(item["project_id"], str) and item["project_id"] in known_projects)
            kind_valid = "activity_kind" not in item or item["activity_kind"] in ACTIVITIES
            if (lower.tzinfo and upper.tzinfo and upper > lower and project_valid and kind_valid
                    and ("project_id" in item or "activity_kind" in item)):
                overrides.append((lower, upper, item))
        except (KeyError, TypeError, ValueError):
            continue
    aliases = tuple(_project_aliases(projects))
    match_cache = {}
    # This cache has request lifetime. No OCR bodies persist between loads.
    context = lru_cache(maxsize=2048)(screen_context)

    def matches_for(text, source="title"):
        key = (text, source)
        if key not in match_cache:
            match_cache[key] = _match_aliases(text, aliases, source, context)
        return match_cache[key]
    by_context = {}
    for item in anchors:
        try:
            at = datetime.fromisoformat(item["timestamp_utc"])
            if not at.tzinfo or SENSITIVE_RE.search(item.get("text", "")):
                continue
            by_context.setdefault((item.get("app"), item.get("window")), []).append((at, item))
        except (KeyError, TypeError, ValueError):
            continue
    for bucket in by_context.values():
        bucket.sort(key=lambda pair: pair[0])
    radius = timedelta(seconds=ANCHOR_SECONDS)
    intervals, project_totals, kinds = [], Counter(), Counter()
    for segment in segments:
        if segment.get("state") not in {"active", "unattributed"}:
            continue
        app, title = segment.get("app") or "", segment.get("window") or ""
        sensitive = bool(SENSITIVE_RE.search(title))
        matches = matches_for(title)
        host_matches = matches_for(segment.get("verified_site_host", ""), "host")
        base_kind, base_basis = activity(title, app)
        supports = support_intervals(segment)
        if not supports:
            continue
        # An anchor must land inside measured support in this exact context.
        # Restrict the search to this segment before testing disjoint runs.
        candidates = by_context.get((app, segment.get("window")), [])
        eligible = []
        for lower, upper, _ in supports:
            first = bisect_left(candidates, lower, key=lambda pair: pair[0])
            last = bisect_left(candidates, upper, lo=first, key=lambda pair: pair[0])
            eligible.extend(candidates[first:last])
        for lower, upper, weight in supports:
            first = bisect_right(eligible, lower - radius, key=lambda pair: pair[0])
            last = bisect_left(eligible, upper + radius, lo=first, key=lambda pair: pair[0])
            nearby = eligible[first:last]
            corrections = [(a, b, item) for a, b, item in overrides if a < upper and b > lower]
            cuts = {lower, upper}
            for at, _ in nearby:
                cuts.update((max(lower, at - radius),
                             min(upper, at + radius)))
            for a, b, _ in corrections:
                cuts.update((max(lower, a), min(upper, b)))
            points = sorted(cuts)
            for a, b in pairwise(points):
                if b <= a:
                    continue
                selected = [(at, item) for at, item in nearby
                            if at - radius <= a
                            and b <= at + radius]
                candidates = dict(matches)
                candidates.update(host_matches)
                anchor_matches = {}
                for _, item in selected:
                    anchor_matches.update(matches_for(item["text"], "screen"))
                # Disagreement is visible, never resolved by arbitrary priority.
                candidates.update(anchor_matches)
                project_id = next(iter(candidates)) if len(candidates) == 1 else None
                project_basis = ("observed_title" if project_id in matches else "verified_browser_host"
                                 if project_id in host_matches else "aligned_screen_30s"
                                 if project_id else "conflicting_projects" if candidates else "unassigned")
                kind, basis = base_kind, base_basis
                proposals = {activity(cue, app)[0] for _, item in selected
                             if (cue := context(item["text"]))}
                proposals -= {"unclear", "ai_assistance"}
                if proposals:
                    if len(proposals) == 1 and (base_kind in {"unclear", "ai_assistance"}
                                               or base_kind in proposals):
                        kind, basis = proposals.pop(), "aligned_screen_30s"
                    else:
                        kind, basis = "unclear", "conflicting_activities"
                corrections_here = [item for x, y, item in corrections if x <= a and b <= y]
                project_choices = {item["project_id"] for item in corrections_here if "project_id" in item}
                kind_choices = {item["activity_kind"] for item in corrections_here if "activity_kind" in item}
                if project_choices:
                    if len(project_choices) == 1:
                        project_id, project_basis = project_choices.pop(), "user_confirmed_interval"
                    else:
                        project_id, project_basis = None, "conflicting_corrections"
                if kind_choices:
                    if len(kind_choices) == 1:
                        kind, basis = kind_choices.pop(), "user_confirmed_interval"
                    else:
                        kind, basis = "unclear", "conflicting_corrections"
                if sensitive:
                    project_id, kind, basis, project_basis = None, "unclear", "sensitive_context", "unassigned"
                seconds = (b - a).total_seconds() * weight
                project_totals[(project_id, known_projects.get(project_id, "Project unassigned"))] += seconds
                kinds[kind] += seconds
                row = {"start_utc": a.isoformat(), "end_utc": b.isoformat(),
                       "sampled_seconds": seconds, "state": segment["state"], "project_id": project_id,
                       "apps": [app] if app else [],
                       "project": known_projects.get(project_id), "project_basis": project_basis,
                       "activity_kind": kind, "activity": ACTIVITIES[kind], "activity_basis": basis,
                       "evidence_ids": [item["id"] for _, item in selected],
                       "support_kind": "exact" if weight == 1 else "legacy_weighted"}
                if intervals and intervals[-1]["end_utc"] == row["start_utc"] and all(
                    intervals[-1][key] == row[key] for key in row if key not in {"start_utc", "end_utc", "sampled_seconds"}
                ):
                    intervals[-1]["end_utc"] = row["end_utc"]
                    intervals[-1]["sampled_seconds"] += seconds
                else:
                    intervals.append(row)
    for row in intervals:
        row["sampled_seconds"] = round(row["sampled_seconds"], 6)
    return {"version": VERSION, "intervals": intervals,
            "projects": [{"project_id": identity, "label": label, "sampled_seconds": round(seconds, 6)}
                         for (identity, label), seconds in project_totals.most_common()],
            "activities": [{"kind": kind, "label": ACTIVITIES[kind], "sampled_seconds": round(seconds, 6)}
                           for kind, seconds in kinds.most_common()],
            "interpretation": "Activity labels describe visible contexts, not proof of performing the task, attention or completed work. Screen context is bounded to 30 seconds each side; unassigned time remains visible."}


def for_report(report: dict) -> dict:
    from review_store import active_overrides, merge_overrides

    start, end = report.get("start_utc"), report.get("analyzed_through_utc")
    anchors = read_anchors(start, end) if start and end else []
    preferences = effective_preferences()
    day_value = report.get("day_local")
    try:
        day = date.fromisoformat(day_value) if isinstance(day_value, str) else None
    except ValueError:
        day = None
    preferences = {**preferences, "overrides": merge_overrides(
        preferences.get("overrides", []), active_overrides(day))}
    return attribute(report["mac"]["segments"], preferences=preferences, anchors=anchors)


@lru_cache(maxsize=1)
def discover_projects(db_path=DB_PATH) -> list[dict]:
    """Use stored repository identities as names only, never as time evidence."""
    with read_only(Path(db_path)) as db:
        rows = db.execute("SELECT DISTINCT repo_common_key,repo_path FROM git_receipts ORDER BY repo_path").fetchall()
    by_id = {}
    for identity, path in rows:
        name = Path(path).name
        if len(normal(name)) < 4 or normal(name) in GENERIC_ALIASES or SENSITIVE_RE.search(name):
            continue
        item = by_id.setdefault("repo-" + identity, {"id": "repo-" + identity, "name": name, "aliases": []})
        if name not in item["aliases"]:
            item["aliases"].append(name)
    return list(by_id.values())


def effective_preferences() -> dict:
    """Pick up newly observed repositories without overwriting chosen aliases."""
    from review_store import saved_projects

    value = read_preferences()
    value = value if isinstance(value, dict) else {}
    projects = valid_projects(value.get("projects", []))
    if value.get("discover_repositories", True) and DB_PATH.is_file():
        try:
            known = {item["id"] for item in projects}
            projects += [item for item in discover_projects() if item["id"] not in known]
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
    saved = valid_projects(saved_projects())
    saved_ids = {item["id"] for item in saved}
    projects = [item for item in projects if item.get("id") not in saved_ids] + saved
    return {**value, "projects": projects}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--discover-projects", action="store_true")
    parser.add_argument("--project-id")
    parser.add_argument("--name")
    parser.add_argument("--alias", action="append", default=[])
    parser.add_argument("--start", type=datetime.fromisoformat)
    parser.add_argument("--end", type=datetime.fromisoformat)
    parser.add_argument("--activity", choices=ACTIVITIES)
    parser.add_argument("--clear-project", action="store_true")
    args = parser.parse_args()
    preferences = read_preferences()
    preferences.setdefault("projects", [])
    preferences.setdefault("overrides", [])
    if args.discover_projects:
        existing = {item["id"] for item in preferences["projects"]}
        preferences["projects"].extend(item for item in discover_projects() if item["id"] not in existing)
    elif args.start or args.end:
        if not (args.start and args.end and args.start.tzinfo and args.end.tzinfo and args.end > args.start):
            parser.error("Corrections require an ordered --start/--end with timezones")
        if args.clear_project and args.project_id:
            parser.error("Choose --project-id or --clear-project")
        if args.project_id is not None and args.project_id not in {p["id"] for p in preferences["projects"]}:
            parser.error("Choose an existing --project-id")
        if args.project_id is None and not args.clear_project and args.activity is None:
            parser.error("Choose a project or activity to correct")
        correction = {"start_utc": args.start.isoformat(), "end_utc": args.end.isoformat()}
        if args.project_id is not None or args.clear_project:
            correction["project_id"] = args.project_id
        if args.activity is not None:
            correction["activity_kind"] = args.activity
        preferences["overrides"].append(correction)
    elif args.project_id and args.name:
        item = {"id": safe_label(args.project_id), "name": safe_label(args.name),
                "aliases": [safe_label(a) for a in (args.alias or [args.name])]}
        preferences["projects"] = [p for p in preferences["projects"] if p["id"] != args.project_id] + [item]
    else:
        print(json.dumps(preferences, ensure_ascii=False, indent=2))
        return
    preferences["version"] = 1
    write_json(PREFERENCES, preferences)
    print(json.dumps({"projects": len(preferences["projects"]), "overrides": len(preferences["overrides"])}))


if __name__ == "__main__":
    main()
