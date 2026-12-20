#!/usr/bin/env python3
"""Freeze the M4 dataset: record a SHA-256 of every file that training may read.

Run this once, after the last session is recorded and BEFORE any training. It refuses
to freeze if ml/check_dataset.py finds an error or if a class is below the lab
minimums (30 train / 10 test independent windows). Then it writes the exclusions and
data/FREEZE.json, which holds the hashes, the split by session, the window settings and
the cleaning rules. Commit data/ and tag m4-dataset.

M5 training calls dataset.verify_freeze() first, so a changed or added session after
the freeze stops training instead of leaking in silently. Check by hand with --verify.

Usage: .venv/bin/python ml/freeze_dataset.py [--verify]
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_dataset as chk  # noqa: E402
import dataset as ds  # noqa: E402


def git_head() -> str:
    try:
        out = subprocess.run(["git", "describe", "--tags", "--always", "--dirty"], capture_output=True,
                             text=True, check=True)
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--verify", action="store_true", help="only check the files against data/FREEZE.json")
    args = ap.parse_args()

    if args.verify:
        frozen = ds.verify_freeze()
        print(f"OK: {len(frozen['files'])} files match the freeze of {frozen['frozen_at']}")
        return 0
    if os.path.exists(ds.FREEZE_FILE):
        sys.exit(f"{ds.FREEZE_FILE} already exists: the dataset is frozen. Delete it only if no "
                 "training has been run yet, and say why in data/EXCLUSIONS.md.")

    res = chk.check("data/manifest.csv", "data/sessions")
    chk.print_report(res)
    if res["errors"]:
        sys.exit("\nnot frozen: fix the errors above first")
    short = chk.minimums_met(res["counts"])
    if short:
        sys.exit("\nnot frozen: below the lab minimums: " + "; ".join(short))
    chk.write_outputs(res)

    files = ["data/manifest.csv", chk.EXCL_CSV]
    for r in res["rows"]:
        files += [f"data/sessions/{r['session']}{ext}" for ext in (".csv", ".json", ".log")]
    record = {
        "frozen_at": dt.datetime.now().isoformat(timespec="seconds"),
        "git": git_head(),
        "window": {"rate_hz": ds.RATE_HZ, "trim": ds.TRIM, "win": ds.WIN, "hop": ds.HOP},
        "rules": {"stuck_frames": chk.STUCK_FRAMES, "max_dt_ms": chk.MAX_DT_MS,
                  "sat_max_fraction": chk.SAT_MAX_FRACTION, "light_stale_ms": chk.LIGHT_STALE_MS,
                  "min_trial_fraction": chk.MIN_TRIAL_FRACTION},
        "split": {r["session"]: {"split": r["split"], "plan_session": r["plan_session"], "label": r["label"]}
                  for r in res["rows"]},
        "counts": {f"{label}/{split}": c for (label, split), c in sorted(res["counts"].items())},
        "excluded_windows": len(res["exclusions"]),
        "files": {f: ds.sha256(f) for f in files},
    }
    with open(ds.FREEZE_FILE, "w") as f:
        json.dump(record, f, indent=2)
    print(f"\nfrozen {len(files)} files into {ds.FREEZE_FILE}. Next: commit data/ and tag m4-dataset.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
