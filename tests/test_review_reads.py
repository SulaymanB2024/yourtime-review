"""Synthetic end-to-end Mac review checks. Never read installed activity."""

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

import activity_attribution
import daily_analysis
import review_api
import secure_store

DAY = date(2026, 10, 15)
START = datetime(2026, 10, 15, 5, tzinfo=timezone.utc)


def sample(seconds, duration=5, source="mac_window_sample", **data):
    return {"timestamp_utc": (START + timedelta(seconds=seconds)).isoformat(),
            "source": source, "duration_seconds": duration, "data": data}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    db = tmp_path.resolve() / "ledger #1.sqlite3"
    for module in (daily_analysis, secure_store, activity_attribution):
        monkeypatch.setattr(module, "DB_PATH", db)
    monkeypatch.setattr(secure_store, "STATE_DIR", db.parent)
    monkeypatch.setattr(activity_attribution, "read_preferences",
                        lambda: {"discover_repositories": False})
    # Only the events table is required. A broken non-Mac payload must not
    # prevent review or require a scan of the screenshot directory.
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE events(timestamp_utc TEXT,source TEXT,duration_seconds REAL,"
                     "data_json TEXT)")
        conn.execute("CREATE INDEX events_time ON events(timestamp_utc)")
        conn.executemany("INSERT INTO events VALUES (?,?,?,?)", [
            ((START - timedelta(seconds=10)).isoformat(), "mac_window_legacy", 30,
             '{"title":"Draft","app":"Editor"}'),
            (START.isoformat(), "iphone_app", 5, "invalid phone JSON"),
            (START.isoformat(), "browser_tab", 5, "invalid browser JSON"),
            ((START + timedelta(seconds=5)).isoformat(), "mac_idle", 5, "not needed"),
            ((START + timedelta(seconds=10)).isoformat(), "mac_locked", 5, "not needed"),
            ((START + timedelta(seconds=16)).isoformat(), "mac_window_sample", 5,
             '{"title":"Private window","app":"Editor"}'),
        ])
    conn.close()
    db.chmod(0o600)
    return db


def test_load_requires_only_mac_rows_and_never_emits_window_text(ledger, monkeypatch):
    for name in ("visual_counts", "phone_analysis", "browser_analysis", "phone_source_quality"):
        monkeypatch.setattr(daily_analysis, name, lambda *args: pytest.fail("unrelated data"))
    result = review_api.handle({"action": "load", "day": DAY.isoformat()})
    row, = result["cells"]
    assert row["observed_seconds"] == 10
    assert row["apps"] == ["Editor"]
    assert "Private window" not in json.dumps(result)
    with secure_store.read_only(ledger) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("events",)]
        with pytest.raises(sqlite3.OperationalError):
            db.execute("CREATE TABLE extra(i)")


def test_review_stream_keeps_distinct_provenance_and_holes(monkeypatch):
    data = {"app": "Browser", "title": "News", "site_host": "news.example"}
    verified = {**data, "site_host_identity": "current_title_matches_reader"}
    rows = [sample(5.25, **data), sample(-3, **data), sample(0, **data),
            sample(10, **verified), sample(11, **verified), sample(16, source="mac_locked"),
            sample(121, duration=90), sample(120, duration=0), sample(125, app="Browser")]
    end = START + timedelta(seconds=128)
    original = daily_analysis.observed_mac_runs(rows, START, end)
    assert all(row["id"].startswith("sample-") for row in original)
    assert len({row["id"] for row in original}) == len(original)
    monkeypatch.setattr(daily_analysis, "observed_mac_runs", lambda *args: pytest.fail("raw projection"))
    report = daily_analysis.review_day(DAY, now=end, rows=rows)
    ordinary, trusted, locked, missing = report["mac"]["segments"]
    assert ordinary["sampled_seconds"] == 9.75 and "verified_site_host" not in ordinary
    assert len(ordinary["support_runs"]) == 2
    assert trusted["sampled_seconds"] == 6 and trusted["verified_site_host"] == "news.example"
    assert trusted["sample_count"] == 2 and len(trusted["support_runs"]) == 1
    assert locked["state"] == "locked" and missing["state"] == "unattributed"
    assert missing["sampled_seconds"] == 3
    assert report["analyzed_through_utc"] == end.isoformat()


@pytest.mark.parametrize("suffix", ["", "-shm", "-wal", "-journal"])
def test_no_review_uses_insecure_or_linked_data(ledger, suffix):
    target = ledger.with_name(ledger.name + suffix)
    if suffix:
        target.touch()
    target.chmod(0o644)
    with pytest.raises(RuntimeError):
        review_api.analyze(DAY)
    assert target.stat().st_mode & 0o077
    target.chmod(0o600)
    linked = target.with_name("original")
    target.rename(linked)
    target.symlink_to(linked)
    with pytest.raises(RuntimeError):
        review_api.analyze(DAY)


def test_no_creation_on_missing_data(ledger, monkeypatch):
    missing = ledger.with_name("missing")
    monkeypatch.setattr(daily_analysis, "DB_PATH", missing)
    with pytest.raises(FileNotFoundError):
        review_api.analyze(DAY)
    assert not missing.exists()


def test_review_requires_an_observed_day():
    with pytest.raises(ValueError, match="future"):
        daily_analysis.review_day(DAY, now=START, rows=[])
    with pytest.raises(ValueError, match="timezone"):
        daily_analysis.review_day(DAY, now=START.replace(tzinfo=None), rows=[])


@pytest.mark.parametrize(("day", "hours"), [
    (date(2026, 3, 8), 23), (date(2026, 11, 1), 25), (DAY, 24),
])
def test_review_follows_local_midnights(day, hours):
    report = daily_analysis.review_day(day, now=datetime(2027, 1, 1, tzinfo=timezone.utc), rows=[])
    begin, end = map(datetime.fromisoformat, (report["start_utc"], report["analyzed_through_utc"]))
    assert end - begin == timedelta(hours=hours)
    assert report["mac"]["segments"] == []


def test_aligned_screen_context_used_once_per_unique_body_with_gap_and_edges(monkeypatch):
    segment = {"state": "active", "window": "Assistant", "app": "ChatGPT",
               "start_utc": START.isoformat(), "end_utc": (START + timedelta(seconds=100)).isoformat(),
               "support_runs": [
                   {"start_utc": (START + timedelta(seconds=s)).isoformat(),
                    "end_utc": (START + timedelta(seconds=e)).isoformat()}
                   for s, e in [(0, 5), (6, 60), (61, 100)]]}
    anchors = [{"id": str(n), "timestamp_utc": (START + timedelta(seconds=n)).isoformat(),
                "app": "ChatGPT", "window": "Assistant", "text": "Current task: research paper"}
               for n in (30, 5, 0, 60, 100)]
    original = activity_attribution.screen_context
    calls = []
    monkeypatch.setattr(activity_attribution, "screen_context",
                        lambda text: calls.append(text) or original(text))
    result = activity_attribution.attribute([segment], anchors=anchors)
    assert len(calls) == 1
    assert {i for row in result["intervals"] for i in row["evidence_ids"]} == {"0", "30"}
    assert result["intervals"][-1]["activity_kind"] == "ai_assistance"
    assert sum(row["sampled_seconds"] for row in result["intervals"]) == 98


@pytest.mark.parametrize(("request_body", "expected"), [
    ({"action": "load", "day": "private malformed date"}, "YYYY-MM-DD"),
    ({"action": "load", "day": DAY.isoformat()}, "unavailable"),
    ({"action": "unknown", "day": DAY.isoformat()}, "Unknown review action"),
])
def test_only_deliberate_feedback_crosses_bridge(request_body, expected, monkeypatch, capsys):
    import sys
    from io import BytesIO
    from types import SimpleNamespace

    def broken(day):
        raise ValueError("private title in a malformed timestamp")

    monkeypatch.setattr(review_api, "analyze", broken)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(json.dumps(request_body).encode())))
    review_api.main()
    captured = capsys.readouterr()
    response = json.loads(captured.out)
    assert not response["ok"] and expected in response["error"]
    assert "private" not in captured.out and not captured.err


def test_anchor_query_errors_cannot_silently_drop_evidence(ledger):
    with sqlite3.connect(ledger) as db:
        db.execute("CREATE TABLE screenshots(wrong_column TEXT)")
        db.execute("CREATE TABLE capture_provenance(wrong_column TEXT)")
    db.close()
    with pytest.raises(sqlite3.OperationalError):
        review_api.handle({"action": "load", "day": DAY.isoformat()})
