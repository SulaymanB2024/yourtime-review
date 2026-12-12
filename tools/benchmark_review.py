"""Measure complete review loads in a fresh synthetic home, optionally against prior source."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-10-15"
SAMPLES = 12000
PROJECTS = 120


def populate(home: Path):
    """Use the real schema, without reading or copying any installed data."""
    os.environ.update(HOME=str(home), CFFIXED_USER_HOME=str(home))
    sys.path.insert(0, str(ROOT))
    import secure_store
    if not secure_store.DB_PATH.is_relative_to(home) or secure_store.DB_PATH.exists():
        raise RuntimeError("Fixture requires a fresh independent home")
    start = datetime(2026, 10, 15, 6, tzinfo=timezone.utc)
    with secure_store.connect() as db:
        for number in range(PROJECTS):
            name = f"Field trip {number}"
            db.execute("INSERT INTO activity_review_projects VALUES (?,?,?,?)",
                       (f"id-{number}", name, json.dumps([name]), start.isoformat()))
        for index in range(SAMPLES):
            at = (start + timedelta(milliseconds=5025*index)).isoformat()
            app = "Editor" if index // 30 % 2 else "ChatGPT"
            title = f"Field trip {index // 30 % PROJECTS}"
            payload = json.dumps({"app": app, "title": title})
            db.execute("INSERT INTO events VALUES (?,?,?,?,?,?)",
                       (str(index), at, "mac_window_sample", 5, payload, at))
            if index % 8:
                continue
            path = f"fixture-{index}"
            cue = f"Current task: research paper\nNotes from row {index}"
            db.execute("INSERT INTO screenshots VALUES (?,?,?,?,?,?,?,?)",
                       (path, at, app, title, None, cue, "complete", at))
            db.execute("INSERT INTO capture_provenance VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (path, 1, at, "fixture", at, at, "consistent_before_after", "aligned",
                        str(index), at, 0, "fixture"))


def request(root: Path, home: Path, action: str, **fields):
    cmd = [sys.executable, "-B", str(root / "review_api.py")]
    if sys.platform == "darwin":
        cmd = ["/usr/bin/sandbox-exec", "-f", str(root / "network-off.sb"), *cmd]
    started = time.perf_counter()
    result = subprocess.run(cmd, cwd=home, text=True, timeout=120, capture_output=True, check=True,
                            env={"HOME": str(home), "CFFIXED_USER_HOME": str(home),
                                 "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"},
                            input=json.dumps(dict(action=action, day=DAY, **fields)))
    elapsed = time.perf_counter() - started
    response = json.loads(result.stdout)
    if not response["ok"]:
        raise RuntimeError(f"Fixture {action} failed")
    return elapsed, response["data"]


def validate_edits(home, original):
    row = original["cells"][0]
    _, saved = request(ROOT, home, "correct", cell_id=row["id"], source_revision=row["source_revision"],
                       revision=original["revision"], activity_kind="writing")
    corrected = saved["cells"][0]
    if corrected["activities"] != ["Writing context"] or original["cells"][1:] != saved["cells"][1:]:
        raise RuntimeError("Correction did not stay inside the selected cell")
    _, restored = request(ROOT, home, "clear", cell_id=corrected["id"],
                          source_revision=corrected["source_revision"], revision=saved["revision"])
    if restored["cells"] != original["cells"]:
        raise RuntimeError("Undo failed to restore the original cells")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="Trusted previous source directory")
    parser.add_argument("--iterations", type=int, default=3)
    args = parser.parse_args()
    if args.iterations < 1:
        parser.error("Provide at least one iteration")
    with tempfile.TemporaryDirectory(prefix="review-benchmark-") as folder:
        home = Path(folder).resolve()
        populate(home)
        times = {"current": []}
        sources = {"current": ROOT}
        if args.baseline:
            times["baseline"] = []
            sources["baseline"] = args.baseline.resolve()
        expected = None
        for iteration in range(args.iterations):
            for label in list(sources)[::1 if iteration % 2 == 0 else -1]:
                elapsed, result = request(sources[label], home, "load")
                if expected is None:
                    expected = result
                if result != expected or result["observed_seconds"] != 5 * SAMPLES:
                    raise RuntimeError("Result mismatch or incorrect sample accounting")
                times[label].append(elapsed)
        validate_edits(home, expected)
        print(json.dumps({"samples": SAMPLES, "aligned_cues": SAMPLES // 8, "projects": PROJECTS,
                          "iterations": args.iterations, "cells": len(expected["cells"]),
                          "correct_and_undo": "passed", "matching_responses": True,
                          "median_seconds": {k: round(statistics.median(v), 4)
                                             for k, v in times.items()}}, sort_keys=True))


if __name__ == "__main__":
    main()
