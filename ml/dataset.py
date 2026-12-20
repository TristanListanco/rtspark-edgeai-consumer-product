"""Shared definitions for the KeepSafe Box dataset (data/PROTOCOL.md sections 1 and 5).

Every step that turns recorded sessions into windows imports from here: the M4 cleaning
check, the dataset freeze, and M5 feature extraction. That way a "window" means the
same samples in every step, and the on-device ring buffer (M6) uses the same numbers.
"""
import csv
import hashlib
import json
import os

import numpy as np

LABELS = ("IDLE", "CARRIED", "OPENED", "ROUGH")
RATE_HZ = 100
TRIM = 100  # samples dropped at each end of a trial (1 s): start/stop transitions
WIN = 200   # samples per window (2 s)
HOP = 100   # samples between window starts (1 s)

# Session plan (PROTOCOL.md section 5). The split belongs to the plan session and is fixed
# before anything is recorded; capture.py derives it from here.
PLAN_SPLIT = {"A": "train", "B": "train", "C": "train", "C2": "train", "D": "test"}
PLAN_ONLY = {"C2": {"OPENED"}}  # C2 is the extra dark-room OPENED session

IMU_COLS = ("ax", "ay", "az", "gx", "gy", "gz")
LIGHT_COLS = ("als", "ps", "ir", "light_flags")

FREEZE_FILE = "data/FREEZE.json"


def window_starts(n_samples: int) -> list[int]:
    """Start index of every window in a trial of n_samples (after trimming both ends)."""
    last = n_samples - TRIM - WIN
    return list(range(TRIM, last + 1, HOP)) if last >= TRIM else []


def count_independent(usable: list[bool]) -> int:
    """Most non-overlapping windows among the usable ones. With hop = WIN/2, windows
    i and i+1 overlap, so take a window whenever the previous one taken is >= 2 back."""
    taken, last = 0, -2
    for i, ok in enumerate(usable):
        if ok and i - last >= 2:
            taken, last = taken + 1, i
    return taken


def read_manifest(path: str = "data/manifest.csv") -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def read_session_csv(path: str) -> dict[int, dict]:
    """Samples of one session, per trial, in recording order.

    Returns {trial: {"seq", "t_ms": int arrays (n,), "imu": int array (n, 6),
    "light": float array (n, 4) with NaN where no light value had arrived yet,
    "session", "label": set of strings seen in those columns}}.
    """
    trials: dict[int, dict] = {}
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            try:
                trial, seq, t_ms = int(r["trial"]), int(r["seq"]), int(r["t_ms"])
                imu = [int(r[c]) for c in IMU_COLS]
                light = [float(r[c]) if r[c] != "" else np.nan for c in LIGHT_COLS]
            except (TypeError, ValueError, KeyError):
                raise ValueError(f"{path} line {reader.line_num}: malformed row") from None
            t = trials.setdefault(trial, {"seq": [], "t_ms": [], "imu": [], "light": [],
                                          "session": set(), "label": set()})
            t["session"].add(r["session"])
            t["label"].add(r["label"])
            t["seq"].append(seq)
            t["t_ms"].append(t_ms)
            t["imu"].append(imu)
            t["light"].append(light)
    for t in trials.values():
        t["seq"] = np.array(t["seq"], dtype=np.int64)
        t["t_ms"] = np.array(t["t_ms"], dtype=np.int64)
        t["imu"] = np.array(t["imu"], dtype=np.int32).reshape(-1, 6)
        t["light"] = np.array(t["light"], dtype=float).reshape(-1, 4)
    return trials


def read_log_events(path: str) -> dict[int, dict]:
    """Per trial, from the raw board log: timestamps of every light reading and every
    read-error line. The CSV forward-fills light values, so staleness and errors are
    only visible here."""
    trials: dict[int, dict] = {}
    cur = None
    with open(path, errors="replace") as f:
        for line in f:
            p = line.strip().split(",")
            try:
                if p[0] == "T" and len(p) >= 3 and p[2] == "start":
                    cur = trials.setdefault(int(p[1]), {"light_t": [], "errors": []})
                elif p[0] == "T" and len(p) >= 3 and p[2] == "end":
                    cur = None
                elif cur is not None and p[0] == "L" and len(p) == 6:
                    cur["light_t"].append(int(p[1]))
                elif cur is not None and p[0] == "E" and len(p) == 3 and p[2] in ("imu", "light"):
                    cur["errors"].append((int(p[1]), p[2]))
            except ValueError:
                continue  # a line cut in half by a console message
    return trials


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_freeze(freeze_path: str = FREEZE_FILE) -> dict:
    """Check that every frozen file is unchanged. M5 training calls this first and stops
    if anything differs. Returns the freeze record."""
    with open(freeze_path) as f:
        frozen = json.load(f)
    bad = []
    for rel, digest in frozen["files"].items():
        if not os.path.exists(rel):
            bad.append(f"{rel}: missing")
        elif sha256(rel) != digest:
            bad.append(f"{rel}: changed since the freeze")
    if bad:
        raise SystemExit("dataset does not match data/FREEZE.json:\n  " + "\n  ".join(bad))
    return frozen
