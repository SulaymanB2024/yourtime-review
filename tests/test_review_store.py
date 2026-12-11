from datetime import date

import pytest

import activity_attribution
import review_api
import review_store
import secure_store


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(secure_store, "STATE_DIR", tmp_path)
    monkeypatch.setattr(secure_store, "DB_PATH", tmp_path / "review.sqlite3")
    # These readers bind paths at import time. Never consult a real home in tests.
    monkeypatch.setattr(activity_attribution, "read_preferences", lambda: {})
    monkeypatch.setattr(activity_attribution, "read_anchors", lambda *args, **kwargs: [])
    monkeypatch.setattr(activity_attribution, "discover_projects", lambda: [])
    monkeypatch.setattr(activity_attribution, "DB_PATH", secure_store.DB_PATH)
    with secure_store.connect():
        pass
    review_store.save_project("Review fixture", ["review-fixture"], "fixture")
    yield date(2026, 10, 15)


def test_correction_preserves_other_field_and_detects_conflicting_writes(state):
    start, end = "2026-10-15T14:00:00+00:00", "2026-10-15T14:15:00+00:00"
    initial = review_store.revision(state)
    review_store.set_correction(state, start, end, expected_revision=initial,
                               project_set=True, project_id="fixture")
    with pytest.raises(ValueError, match="another review"):
        review_store.set_correction(state, start, end, expected_revision=initial, activity_kind="writing")
    review_store.set_correction(state, start, end, expected_revision=review_store.revision(state),
                               activity_kind="writing")
    row, = review_store.active_overrides(state)
    assert row["project_id"] == "fixture" and row["activity_kind"] == "writing"
    review_store.set_correction(state, start, end, expected_revision=review_store.revision(state),
                               project_set=True, project_id=None)
    assert review_store.active_overrides(state)[0]["project_id"] is None
    assert review_store.active_overrides(state)[0]["activity_kind"] == "writing"
    review_store.clear_correction(state, start, end, review_store.revision(state))
    assert review_store.active_overrides(state) == []


def test_legacy_override_is_superseded_only_for_the_same_field_and_scope():
    legacy = [{"start_utc": "2026-10-15T14:00:00+00:00", "end_utc": "2026-10-15T15:00:00+00:00",
               "project_id": "old", "activity_kind": "writing"}]
    confirmed = [{"start_utc": "2026-10-15T14:15:00+00:00", "end_utc": "2026-10-15T14:30:00+00:00",
                  "project_id": None}]
    merged = review_store.merge_overrides(legacy, confirmed)
    assert len(merged) == 4
    assert merged[1] == {"start_utc": confirmed[0]["start_utc"], "end_utc": confirmed[0]["end_utc"],
                         "activity_kind": "writing"}
    assert merged[-1] == confirmed[0]


def test_outcomes_are_independent_and_retractable(state):
    identity = review_store.record_outcome(state, "Finished synthetic draft", "fixture")
    row, = review_store.day_summary(state)["confirmed_outcomes"]
    assert row["id"] == identity and row["project"] == "Review fixture"
    assert row["evidence_tier"] == "user_confirmed_result"
    assert review_store.active_overrides(state) == []
    review_store.retract_outcome(state, identity)
    assert review_store.day_summary(state)["confirmed_outcomes"] == []


def test_projects_reject_generic_aliases_and_multiline_results(state):
    with pytest.raises(ValueError, match="distinctive"):
        review_store.save_project("Generic", ["coding"])
    with pytest.raises(ValueError, match="one line"):
        review_store.record_outcome(state, "line one\nline two")
    with pytest.raises(ValueError, match="Project"):
        review_store.set_correction(state, "2026-10-15T14:00:00+00:00", "2026-10-15T14:15:00+00:00",
                                   expected_revision=review_store.revision(state), project_set=True,
                                   project_id="missing")


def report():
    return {"day_local": "2026-10-15", "start_utc": "2026-10-15T14:00:00+00:00",
            "end_utc": "2026-10-15T14:30:00+00:00", "analyzed_through_utc": "2026-10-15T14:22:00+00:00",
            "mac": {"segments": [{"state": "active", "app": "Editor", "window": "draft.py — Review fixture",
                "start_utc": "2026-10-15T14:00:00+00:00", "end_utc": "2026-10-15T14:15:00+00:00",
                "sampled_seconds": 120, "support_runs": [
                    {"start_utc": "2026-10-15T14:01:00+00:00", "end_utc": "2026-10-15T14:03:00+00:00"}]}]}}


def test_api_reviews_exact_support_and_rejects_stale_sources(state, monkeypatch):
    source = report()
    monkeypatch.setattr(review_api, "analyze", lambda day: source)
    loaded = review_api.handle({"action": "load", "day": state.isoformat()})
    cell, = loaded["cells"]
    assert cell["observed_seconds"] == 120
    request = {"action": "correct", "day": state.isoformat(), "cell_id": cell["id"],
               "source_revision": cell["source_revision"], "revision": loaded["revision"],
               "project_mode": "set", "project_id": "fixture"}
    saved = review_api.handle(request)
    assert saved["cells"][0]["projects"] == ["Review fixture"]
    source["mac"]["segments"][0]["window"] = "different.py"
    request["revision"] = saved["revision"]
    with pytest.raises(ValueError, match="context changed"):
        review_api.handle(request)
    assert len(review_store.active_overrides(state)) == 1


def test_api_rejects_future_days_and_unknown_actions(state):
    with pytest.raises(ValueError, match="recorded day"):
        review_api.handle({"action": "load", "day": "2099-10-15"})
    with pytest.raises(ValueError, match="Unknown"):
        review_api.handle({"action": "shell", "day": state.isoformat()})


def cell_request(loaded, action="correct"):
    cell = loaded["cells"][0]
    return {"action": action, "day": loaded["day"], "cell_id": cell["id"],
            "source_revision": cell["source_revision"], "revision": loaded["revision"],
            "activity_kind": "writing"}


@pytest.mark.parametrize("action", ["correct", "clear"])
def test_rejects_changed_verified_host_even_with_same_display_labels(state, monkeypatch, action):
    source = report()
    segment = source["mac"]["segments"][0]
    segment.update(app="Browser", window="Overview", verified_site_host="first.example")
    monkeypatch.setattr(review_api, "analyze", lambda day: source)
    loaded = review_api.load(state)
    if action == "clear":
        loaded = review_api.handle(cell_request(loaded))
    previous = review_store.active_overrides(state)
    segment["verified_site_host"] = "second.example"
    with pytest.raises(ValueError, match="context changed"):
        review_api.handle(cell_request(loaded, action))
    assert review_store.active_overrides(state) == previous
    refreshed = review_api.load(state)
    assert "second.example" not in str(refreshed)
    review_api.handle(cell_request(refreshed, action))
    assert bool(review_store.active_overrides(state)) == (action == "correct")


def test_rejects_changed_attribution_without_changed_window(state, monkeypatch):
    source = report()
    monkeypatch.setattr(review_api, "analyze", lambda day: source)
    loaded = review_api.load(state)
    assert loaded["cells"][0]["projects"] == ["Review fixture"]
    review_store.save_project("Another project", ["review-fixture"], "another")
    assert review_api.load(state)["cells"][0]["projects"] == ["Unassigned"]
    with pytest.raises(ValueError, match="context changed"):
        review_api.handle(cell_request(loaded))
    assert review_store.active_overrides(state) == []


def test_extended_next_cell_does_not_invalidate_previous_cell(state, monkeypatch):
    source = report()
    source["analyzed_through_utc"] = "2026-10-15T14:30:00+00:00"
    segment = source["mac"]["segments"][0]
    segment["end_utc"] = "2026-10-15T14:30:00+00:00"
    run = segment["support_runs"][0]
    run["start_utc"] = "2026-10-15T14:14:00+00:00"
    run["end_utc"] = "2026-10-15T14:16:00+00:00"
    monkeypatch.setattr(review_api, "analyze", lambda day: source)
    loaded = review_api.load(state)
    run["end_utc"] = "2026-10-15T14:17:00+00:00"
    saved = review_api.handle(cell_request(loaded))
    assert [cell["observed_seconds"] for cell in saved["cells"]] == [60, 120]
    assert saved["cells"][0]["activities"] == ["Writing context"]
    assert "Writing context" not in saved["cells"][1]["activities"]


@pytest.mark.parametrize(("day", "start", "end", "expected"), [
    ("2026-03-08", "2026-03-08T06:00:00+00:00", "2026-03-09T05:00:00+00:00", 92),
    ("2026-11-01", "2026-11-01T05:00:00+00:00", "2026-11-02T06:00:00+00:00", 100),
])
def test_dst_days_have_distinct_closed_cells(state, day, start, end, expected):
    source = {"day_local": day, "start_utc": start, "analyzed_through_utc": end,
              "mac": {"segments": [{"state": "unattributed", "app": "Editor",
                                    "start_utc": start, "end_utc": end,
                                    "support_runs": [{"start_utc": start, "end_utc": end}]}]}}
    rows = review_api.cells(source)
    assert len(rows) == len({row["id"] for row in rows}) == expected
    assert all(row["observed_seconds"] == 900 for row in rows)
    assert rows[0]["start_utc"] == start and rows[-1]["end_utc"] == end


def test_cell_support_is_normalized_once_and_open_cell_excluded(state, monkeypatch):
    source = report()
    segment = source["mac"]["segments"][0]
    segment["end_utc"] = source["analyzed_through_utc"]
    segment["support_runs"] = [
        {"start_utc": "2026-10-15T14:01:00+00:00", "end_utc": "2026-10-15T14:03:00+00:00", "weight": .5},
        {"start_utc": "2026-10-15T14:02:00+00:00", "end_utc": "2026-10-15T14:03:00+00:00"},
        {"start_utc": "2026-10-15T14:14:00+00:00", "end_utc": "2026-10-15T14:22:00+00:00"},
    ]
    calls = []
    normalize = review_api.support_intervals

    def count_calls(row):
        calls.append(row)
        return normalize(row)

    monkeypatch.setattr(review_api, "support_intervals", count_calls)
    cell, = review_api.cells(source)
    assert cell["observed_seconds"] == 150
    assert cell["end_utc"] == "2026-10-15T14:15:00+00:00"
    source["analyzed_through_utc"] = "2026-10-15T14:45:00+00:00"
    calls.clear()
    assert [row["observed_seconds"] for row in review_api.cells(source)] == [150, 420]
    assert calls == [segment]


def test_late_aligned_evidence_invalidates_stale_activity_edit(state, monkeypatch):
    source = report()
    monkeypatch.setattr(review_api, "analyze", lambda day: source)
    loaded = review_api.load(state)
    anchor = {"id": "late", "timestamp_utc": "2026-10-15T14:02:00+00:00",
              "app": "Editor", "window": source["mac"]["segments"][0]["window"],
              "text": "Current task: research paper"}
    monkeypatch.setattr(activity_attribution, "read_anchors", lambda *args: [anchor])
    refreshed = review_api.load(state)
    assert "Research context" in refreshed["cells"][0]["activities"]
    assert anchor["text"] not in str(refreshed)
    with pytest.raises(ValueError, match="context changed"):
        review_api.handle(cell_request(loaded))
    assert review_store.active_overrides(state) == []
