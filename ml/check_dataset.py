#!/usr/bin/env python3
"""M4 data cleaning: check every recorded session and list the windows to exclude.

The rules are fixed here, before any training, and apply the same way to every class.
A window is excluded if any of these hold inside its 200 samples:

  missing sample   a sequence-number gap (sample dropped on the board), or more than
                   MAX_DT_MS between two samples (an IMU read failed, no sample made)
  read error       an "E,...,imu" or "E,...,light" line from the board in its time span
  stuck IMU        STUCK_FRAMES bit-identical 6-axis frames in a row (same rule as the
                   firmware's SensorTask, so runtime and dataset agree)
  saturated        more than SAT_MAX_FRACTION of its samples clipped at +-8 g / +-1000 dps
                   on any axis (a single clipped peak is kept: the MCU sees it too)
  light stale      more than LIGHT_STALE_MS without a successful AP3216C reading
  no light value   a sample with no light value at all

A whole trial is excluded if it has fewer than MIN_TRIAL_FRACTION of its expected samples.

The script also checks that the files agree with data/manifest.csv and that the split
follows the session plan. It changes nothing unless --write is given; then it rewrites
data/exclusions.csv (read by M5) and the generated block in data/EXCLUSIONS.md.

Usage: .venv/bin/python ml/check_dataset.py [--write]
Exit status: 0 if the dataset is consistent, 1 if a file or manifest check failed.
"""
import argparse
import csv
import os
import sys
from collections import defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dataset as ds  # noqa: E402

STUCK_FRAMES = 50          # 0.5 s, = STUCK_FRAMES in src/app/sensors.c
MAX_DT_MS = 15             # > 1.5 sample periods
SAT_MAX_FRACTION = 0.05    # 10 of 200 samples
LIGHT_STALE_MS = 300       # 3 missed 10 Hz light readings
MIN_TRIAL_FRACTION = 0.98
MIN_TRAIN, MIN_TEST = 30, 10          # independent windows per class (handout)
TARGET_TRAIN, TARGET_TEST = 60, 20    # project targets (PROTOCOL.md section 5)

EXCL_CSV = "data/exclusions.csv"
EXCL_MD = "data/EXCLUSIONS.md"
AUTO_BEGIN = "<!-- check_dataset.py: generated block, do not edit by hand -->"
AUTO_END = "<!-- end of generated block -->"


def longest_identical_run(imu: np.ndarray) -> int:
    if len(imu) == 0:
        return 0
    same = np.all(imu[1:] == imu[:-1], axis=1)
    best = run = 1
    for s in same:
        run = run + 1 if s else 1
        best = max(best, run)
    return best


def light_gap_ms(light_t: list[int], t0: int, t1: int) -> int:
    """Longest time inside [t0, t1] since the last light reading."""
    before = [t for t in light_t if t <= t0]
    if not before:
        return t1 - t0 + LIGHT_STALE_MS + 1  # no value at all at the window start
    pts = [before[-1]] + [t for t in light_t if t0 < t <= t1] + [t1]
    return int(max(np.diff(pts))) if len(pts) > 1 else 0


def window_reasons(tr: dict, events: dict, s: int) -> list[str]:
    seq = tr["seq"][s:s + ds.WIN]
    t = tr["t_ms"][s:s + ds.WIN]
    imu = tr["imu"][s:s + ds.WIN]
    light = tr["light"][s:s + ds.WIN]
    t0, t1 = int(t[0]), int(t[-1])
    why = []
    gaps = int(np.sum(np.diff(seq) - 1))
    if gaps:
        why.append(f"missing sample ({gaps} seq gap)")
    dt = int(np.max(np.diff(t)))
    if dt > MAX_DT_MS:
        why.append(f"missing sample ({dt} ms between samples)")
    errs = [k for (te, k) in events.get("errors", []) if t0 <= te <= t1]
    if errs:
        why.append(f"read error ({', '.join(sorted(set(errs)))})")
    run = longest_identical_run(imu)
    if run >= STUCK_FRAMES:
        why.append(f"stuck IMU ({run} identical frames)")
    sat = int(np.sum(np.any((imu == 32767) | (imu == -32768), axis=1)))
    if sat > SAT_MAX_FRACTION * ds.WIN:
        why.append(f"saturated ({sat}/{ds.WIN} samples)")
    if np.isnan(light).any():
        why.append("no light value")
    gap = light_gap_ms(events.get("light_t", []), t0, t1)
    if gap > LIGHT_STALE_MS:
        why.append(f"light stale ({gap} ms)")
    return why


def check(manifest_path: str, sessions_dir: str) -> dict:
    """Run every check. Returns errors, warnings, exclusions and per-class window counts."""
    errors, warnings, excl = [], [], []
    counts = defaultdict(lambda: {"sessions": 0, "trials": 0, "windows": 0, "usable": 0, "independent": 0})
    try:
        rows = ds.read_manifest(manifest_path)
    except FileNotFoundError:
        return {"errors": [f"{manifest_path} does not exist yet: record a session first"], "warnings": [],
                "exclusions": [], "counts": counts, "rows": [], "notes": []}
    notes = []
    seen = set()
    fw_versions = set()
    for r in rows:
        sid, label, split, plan = r["session"], r["label"], r["split"], r.get("plan_session", "")
        if sid in seen:
            errors.append(f"{sid}: listed twice in the manifest")
            continue
        seen.add(sid)
        if label not in ds.LABELS:
            errors.append(f"{sid}: unknown label {label}")
            continue
        if plan not in ds.PLAN_SPLIT:
            errors.append(f"{sid}: plan session '{plan}' is not one of {sorted(ds.PLAN_SPLIT)}")
        elif ds.PLAN_SPLIT[plan] != split:
            errors.append(f"{sid}: plan session {plan} is {ds.PLAN_SPLIT[plan]} but the manifest says {split}")
        elif plan in ds.PLAN_ONLY and label not in ds.PLAN_ONLY[plan]:
            errors.append(f"{sid}: plan session {plan} is only for {sorted(ds.PLAN_ONLY[plan])}")
        fw_versions.add(r["firmware"])
        if r["firmware"].endswith("-dirty"):
            warnings.append(f"{sid}: firmware {r['firmware']} was built from uncommitted code")

        base = os.path.join(sessions_dir, sid)
        missing = [ext for ext in (".csv", ".json", ".log") if not os.path.exists(base + ext)]
        if missing:
            errors.append(f"{sid}: missing {', '.join(missing)}")
            continue
        try:
            trials = ds.read_session_csv(base + ".csv")
        except ValueError as e:
            errors.append(f"{sid}: {e}")
            continue
        events = ds.read_log_events(base + ".log")
        n_rows = sum(len(t["seq"]) for t in trials.values())
        if n_rows != int(r["imu_samples"]):
            errors.append(f"{sid}: {n_rows} samples in the CSV, manifest says {r['imu_samples']}")
        if len(trials) != int(r["trials_kept"]):
            errors.append(f"{sid}: {len(trials)} trials in the CSV, manifest says {r['trials_kept']}")
        for n, t in trials.items():
            if t["session"] != {sid} or t["label"] != {label}:
                errors.append(f"{sid} trial {n}: CSV session/label columns do not match the manifest")
            if n not in events:
                errors.append(f"{sid} trial {n}: no start/end markers in the raw log")

        c = counts[(label, split)]
        c["sessions"] += 1
        expected = int(r["trial_seconds"]) * ds.RATE_HZ
        for n in sorted(trials):
            tr = trials[n]
            starts = ds.window_starts(len(tr["seq"]))
            c["trials"] += 1
            c["windows"] += len(starts)
            if len(tr["seq"]) < MIN_TRIAL_FRACTION * expected:
                reason = f"short trial ({len(tr['seq'])} of {expected} samples)"
                excl += [{"session": sid, "trial": n, "window": w, "start_seq": int(tr["seq"][s]),
                          "reason": reason} for w, s in enumerate(starts)]
                continue
            usable = []
            for w, s in enumerate(starts):
                why = window_reasons(tr, events.get(n, {}), s)
                usable.append(not why)
                if why:
                    excl.append({"session": sid, "trial": n, "window": w, "start_seq": int(tr["seq"][s]),
                                 "reason": "; ".join(why)})
            c["usable"] += sum(usable)
            c["independent"] += ds.count_independent(usable)
            ir = int(np.sum(np.nan_to_num(tr["light"][:, 3]).astype(int) & 2))
            if ir:
                notes.append(f"{sid} trial {n}: IR overflow flag on {ir // 2} samples (ALS less reliable; kept)")

    # Leakage guard: a test session recorded the same day as a train session of the same class
    by_class = defaultdict(lambda: {"train": set(), "test": set()})
    for r in rows:
        if r["split"] in ("train", "test"):
            by_class[r["label"]][r["split"]].add(r["date"])
    for label, d in by_class.items():
        same = d["train"] & d["test"]
        if same:
            warnings.append(f"{label}: test and train sessions share the date(s) {sorted(same)} "
                            "(PROTOCOL.md: session D on a different day)")
    if len(fw_versions) > 1:
        notes.append(f"firmware versions in the dataset: {sorted(fw_versions)}")
    return {"errors": errors, "warnings": warnings, "exclusions": excl, "counts": counts, "rows": rows,
            "notes": notes}


def minimums_met(counts) -> list[str]:
    short = []
    for label in ds.LABELS:
        for split, minimum in (("train", MIN_TRAIN), ("test", MIN_TEST)):
            got = counts[(label, split)]["independent"] if (label, split) in counts else 0
            if got < minimum:
                short.append(f"{label}/{split}: {got} independent windows, need {minimum}")
    return short


def print_report(res: dict) -> None:
    print(f"{'class':8} {'split':5} {'sess':>4} {'trials':>6} {'windows':>7} {'excluded':>8} "
          f"{'usable':>6} {'indep.':>6}  status")
    for label in ds.LABELS:
        for split, minimum, target in (("train", MIN_TRAIN, TARGET_TRAIN), ("test", MIN_TEST, TARGET_TEST)):
            c = res["counts"].get((label, split), {"sessions": 0, "trials": 0, "windows": 0, "usable": 0,
                                                   "independent": 0})
            ind = c["independent"]
            status = "TARGET MET" if ind >= target else ("min met" if ind >= minimum else "NEED MORE")
            print(f"{label:8} {split:5} {c['sessions']:4} {c['trials']:6} {c['windows']:7} "
                  f"{c['windows'] - c['usable']:8} {c['usable']:6} {ind:6}  {status}")
    reasons = defaultdict(int)
    for e in res["exclusions"]:
        for part in e["reason"].split("; "):
            reasons[part.split(" (")[0]] += 1
    if reasons:
        print("\nexcluded windows by reason: " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items())))
    for title, items in (("notes", res["notes"]), ("WARNINGS", res["warnings"]), ("ERRORS", res["errors"])):
        if items:
            print(f"\n{title}:")
            for i in items:
                print(f"  - {i}")


def write_outputs(res: dict) -> None:
    with open(EXCL_CSV, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["session", "trial", "window", "start_seq", "reason"])
        w.writeheader()
        w.writerows(res["exclusions"])

    groups = defaultdict(list)  # (session, trial, rule names) -> window numbers
    for e in res["exclusions"]:
        rules = ", ".join(sorted({part.split(" (")[0] for part in e["reason"].split("; ")}))
        groups[(e["session"], e["trial"], rules)].append(e["window"])
    lines = [AUTO_BEGIN, "",
             f"Rule-based exclusions from `ml/check_dataset.py` ({len(res['exclusions'])} windows). "
             "The rules are in that script's docstring; every window and its exact measurement is in "
             "`exclusions.csv`.", ""]
    if groups:
        lines += ["| Session | Trial | Windows | Rule |", "|---|---|---|---|"]
        for (sid, trial, rules), wins in sorted(groups.items()):
            lines.append(f"| {sid} | {trial} | {', '.join(str(w) for w in wins)} | {rules} |")
    else:
        lines.append("None: no recorded window breaks a rule.")
    lines += ["", AUTO_END]
    block = "\n".join(lines)

    text = open(EXCL_MD).read()
    if AUTO_BEGIN in text and AUTO_END in text:
        head, rest = text.split(AUTO_BEGIN, 1)
        tail = rest.split(AUTO_END, 1)[1]
        text = head + block + tail
    else:
        text = text.rstrip("\n") + "\n\n## Rule-based exclusions\n\n" + block + "\n"
    with open(EXCL_MD, "w") as f:
        f.write(text)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--manifest", default="data/manifest.csv")
    ap.add_argument("--sessions-dir", default="data/sessions")
    ap.add_argument("--write", action="store_true", help=f"rewrite {EXCL_CSV} and the block in {EXCL_MD}")
    args = ap.parse_args()
    res = check(args.manifest, args.sessions_dir)
    print_report(res)
    short = minimums_met(res["counts"])
    print("\nminimums: " + ("all met" if not short else "not met yet: " + "; ".join(short)))
    if args.write and not res["errors"]:
        write_outputs(res)
        print(f"wrote {EXCL_CSV} and updated {EXCL_MD}")
    elif args.write:
        print("not writing exclusions: fix the errors first")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
