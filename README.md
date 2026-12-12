# YourTime Review

Review how you spent a day on your Mac. The app lists recorded activity in 15-minute blocks and lets you correct the project or activity, undo a correction, and record something you finished. Days can have gaps in recorded activity. Completed outcomes are entered by you and appear separately from time totals.

Your activity stays on your Mac. The app reads a local SQLite ledger and runs its review helper with network access disabled.

## Try it with sample data

You need macOS, Python 3.11 or later, and Xcode Command Line Tools (`xcode-select --install`).

```sh
git clone https://github.com/SulaymanB2024/yourtime-review.git
cd yourtime-review
demo_dir="$(mktemp -d)"
demo_dir="$(cd "$demo_dir" && pwd -P)"
python3 tools/review_fixture.py --home "$demo_dir/sample"
python3 install_review_app.py --destination "$demo_dir/YourTime Review Demo.app" --fixture-home "$demo_dir/sample"
open "$demo_dir/YourTime Review Demo.app"
```

Enter **2026-10-15** and click **Load day**. Select a row, save a project or activity correction, or record a result. The demo saves changes in its temporary sample ledger.

## Review your own activity

If you already have a Your Time activity ledger on this Mac, use the regular build:

```sh
mkdir -p ~/Applications
python3 install_review_app.py --destination "$HOME/Applications/YourTime Review.app" --install
open "$HOME/Applications/YourTime Review.app"
```

The app reads `~/Library/Application Support/personal-activity-ledger/activity-ledger.sqlite3`. Keep this checkout in place after building because the app runs its Python helper from here. The recorder is a separate part of Your Time. This repository contains the reviewer and synthetic demo.

## Correction safeguards · December 11, 2026

If a verified site, project match or activity changes after you load a block, the app asks you to reload before saving or undoing a correction. Choose **Load day**, check the updated block and try again. A block stays editable when a later block simply gains more recorded time.

The helper now groups observations by block in one pass. Run `python3 -m pytest -q` with pytest installed to check synthetic corrections, overlapping samples, gaps and both daylight-saving transitions.

## Faster private loads · December 11, 2026

Review reads Mac events, aligned context, project preferences and your saved decisions. A day can load without a phone sync, screenshot directory or vision index. Only observations inside each block count. An unrecognized database failure stops the review and leaves private error details out of the app.

Run `python3 tools/benchmark_review.py` for a synthetic day with 12,000 observations, 1,500 aligned cues and 120 projects. The test starts fresh helper processes, checks time accounting, saves one correction and verifies undo in a disposable home. To compare a trusted earlier checkout, add `--baseline /path/to/checkout --iterations 5`. The benchmark alternates execution order and requires every field in every response to match.
