"""Create explicit synthetic native-review state in a new task-owned directory."""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    args = parser.parse_args()
    if args.home.exists():
        raise ValueError("Use a new synthetic home, preserving existing state")
    args.home.mkdir(mode=0o700, parents=True)
    os.environ["HOME"] = str(args.home)
    os.environ["CFFIXED_USER_HOME"] = str(args.home)
    import review_store
    import secure_store

    review_store.save_project("Demonstration project", ["demo-review-project"], "demo-project")
    start = datetime(2026, 10, 15, 14, 0, tzinfo=timezone.utc)
    rows = []
    for index in range(360):
        if 120 <= index < 180:
            continue  # A real five-minute gap must stay absent.
        rows.append({"timestamp_utc": (start + timedelta(seconds=5*index)).isoformat(),
                     "source": "mac_window_sample", "duration_seconds": 5,
                     "data": {"app": "Editor" if index < 180 else "ChatGPT",
                              "title": "draft.py — demo-review-project" if index < 180 else None}})
    secure_store.insert_events(rows)
    print(args.home)


if __name__ == "__main__":
    main()
