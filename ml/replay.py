#!/usr/bin/env python3
"""M6 golden-vector check: stream windows to the MCU's `replay` mode and compare its
features and predictions with Python's.

For each window the MCU runs the product's own feature code and classifier and sends
back its 26 features, class and probabilities. They are compared with:
  * features: ml/features.py (must be identical, bit for bit)
  * class and probabilities:
      --source test / train  scikit-learn's predictions saved by ml/train.py in
                              docs/evidence/m5/golden.csv (the real check, after training)
      --source bench          the same exported model (src/model/keepsafe_model.h)
                              compiled for the host; windows from the M4 bench recording,
                              synthetic motion and edge cases. Works before any dataset exists.

  --worst-case            with --source bench: export the largest model ml/train.py may
                          select (random forest fitted on random data, as in the M5 footprint
                          spike), flash it, replay, then restore the header and flash again.
                          Tests the class and probability path on a model that really branches.

Writes docs/evidence/m6/replay-<source>[-worst-case].log and .json.

Usage: .venv/bin/python ml/replay.py --port /dev/cu.usbmodem3103 [--source test|train|bench] [--limit N]
"""
import argparse
import csv
import ctypes
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import dataset as ds  # noqa: E402
import features as F  # noqa: E402
import footprint as fp  # noqa: E402
import model_export as mx  # noqa: E402
from footprint import clean  # noqa: E402

GOLDEN = os.path.join(ROOT, "docs/evidence/m5/golden.csv")
OUT = os.path.join(ROOT, "docs/evidence/m6")
ACK_EVERY = 10


class Board:
    def __init__(self, port: str, log):
        import serial
        self.ser = serial.Serial(port, 115200, timeout=0.05)
        self.buf = ""
        self.log = log

    def _read(self):
        data = self.ser.read(4096).decode(errors="replace")
        if data:
            self.buf += data
            self.log.write(data)

    def expect(self, pattern: str, timeout: float = 3.0, boot_ok: bool = False) -> re.Match:
        rx = re.compile(pattern)
        end = time.monotonic() + timeout
        while True:
            m = rx.search(self.buf)
            if m:
                self.buf = self.buf[m.end():]
                return m
            if not boot_ok and "==== KeepSafe Box" in self.buf:
                raise SystemExit("the board rebooted during the replay (reset button? power?): run it again")
            if time.monotonic() > end:
                raise SystemExit(f"timeout waiting for /{pattern}/; last output: {self.buf[-300:]!r}")
            self._read()

    def command(self, text: str):
        for ch in (text + "\r").encode():
            self.ser.write(bytes([ch]))
            time.sleep(0.003)

    def send(self, text: str):
        self.ser.write(text.encode())


def host_model():
    """The exported C model and features, compiled for the host."""
    tmp = tempfile.mkdtemp()
    lib = os.path.join(tmp, "libks.so")
    subprocess.run(["cc", "-shared", "-fPIC", "-O2", "-Iinclude", "-Isrc/model", "-Ilib/emlearn",
                    "src/model/model.c", "src/model/features.c", "-o", lib], cwd=ROOT, check=True)
    so = ctypes.CDLL(lib)
    so.ks_classify.argtypes = [ctypes.POINTER(ctypes.c_int16), ctypes.POINTER(ctypes.c_float)]
    so.ks_classify.restype = ctypes.c_int

    def predict(f: np.ndarray):
        fa = (ctypes.c_int16 * F.N_FEATURES)(*[int(v) for v in f])
        pa = (ctypes.c_float * 4)()
        cls = so.ks_classify(fa, pa)
        return cls, [float(p) for p in pa]
    return predict


def bench_source(limit: int):
    import test_features as tf
    rng = np.random.default_rng(20261220)
    wins = [("bench", w) for i, w in enumerate(tf.bench_windows()) if i % 25 == 0]
    wins += [("synthetic", w) for w in tf.synthetic_windows(rng, 40)]
    wins += [("random", w) for w in tf.random_windows(rng, 10)]
    wins += [("edge", w) for w in tf.edge_windows() if len(w[0]) == F.N]
    predict = host_model()
    for kind, (imu, light) in wins[:limit]:
        f = F.window_features(imu, light)
        cls, p = predict(f)
        yield {"ref": kind, "imu": imu, "light": light, "features": f, "cls": cls, "proba": p,
               "reference": "host-compiled C model"}


def golden_source(split: str, limit: int):
    if not os.path.exists(GOLDEN):
        raise SystemExit(f"{GOLDEN} does not exist: run ml/train.py first (it needs the frozen dataset)")
    ds.verify_freeze()
    rows = [r for r in csv.DictReader(open(GOLDEN)) if r["split"] == split][:limit]
    cache = {}
    for r in rows:
        sid, trial, start = r["session"], int(r["trial"]), int(r["start"])
        if sid not in cache:
            cache = {sid: ds.read_session_csv(os.path.join(ROOT, f"data/sessions/{sid}.csv"))}
        tr = cache[sid][trial]
        imu = tr["imu"][start:start + F.N].astype(np.int64)
        light = tr["light"][start:start + F.N, :3].astype(np.int64)
        yield {"ref": f"{sid}/{trial}/{start}", "imu": imu, "light": light,
               "features": F.window_features(imu, light), "cls": int(r["sklearn_pred"]),
               "proba": [float(r[f"p_{l}"]) for l in ds.LABELS], "reference": "scikit-learn (train.py)"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", required=True)
    ap.add_argument("--source", choices=["test", "train", "bench"], default="test")
    ap.add_argument("--limit", type=int, default=100000)
    ap.add_argument("--worst-case", action="store_true")
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    if args.worst_case and args.source != "bench":
        raise SystemExit("--worst-case only with --source bench (the random model has no golden predictions)")
    if not args.worst_case:
        return replay(args, f"replay-{args.source}")
    header = os.path.join(ROOT, mx.HEADER)
    saved = open(header).read()
    try:
        clf, trees, depth = fp.worst_case_model()
        mx.write_header(clf, header, placeholder=True, description=f"REPLAY TEST: {trees} trees x depth {depth}, "
                        "random data, not a classifier")
        with open(os.path.join(OUT, "replay-bench-worst-case-build.log"), "w") as log:
            fp.run([fp.PIO, "run", "-t", "upload"], log)
        return replay(args, "replay-bench-worst-case", wait_boot=True)
    finally:
        with open(header, "w") as f:
            f.write(saved)
        with open(os.path.join(OUT, "replay-bench-worst-case-build.log"), "a") as log:
            fp.run([fp.PIO, "run", "-t", "upload"], log)
        print(f"restored {mx.HEADER} and flashed it again")


def replay(args, name: str, wait_boot: bool = False) -> int:
    src = bench_source(args.limit) if args.source == "bench" else golden_source(args.source, args.limit)
    log_path = os.path.join(OUT, f"{name}.log")
    with open(log_path, "w") as raw:
        board = Board(args.port, raw)
        if wait_boot:
            board.expect(r"selftest: done", timeout=30, boot_ok=True)
            time.sleep(1.0)
        board.command("")
        board.command("replay")
        ready = board.expect(r"replay: ready, window (\d+) samples, (\d+) features, model (\w+);")
        model_kind = ready.group(3)
        results = []
        t0 = time.monotonic()
        for w in src:
            for i in range(F.N):
                board.send("S," + ",".join(str(int(v)) for v in list(w["imu"][i]) + list(w["light"][i])) + "\n")
                if (i + 1) % ACK_EVERY == 0:
                    board.expect(rf"replay: \+{i + 1}\b")
            board.send("W\n")
            m = board.expect(r"R,(\d+),(-?\d+),(\d+),(\d+),(\d+),(\d+),(\d+),([-\d,]+?)\r?\n")
            parts = m.group(8).split(",")
            if len(parts) != F.N_FEATURES or "" in parts:
                raise SystemExit(f"malformed reply (line cut short?): {m.group(0)!r}")
            vals = [int(v) for v in parts]
            mcu_f, mcu_p = vals[:F.N_FEATURES], [int(m.group(k)) / 1e6 for k in range(3, 7)]
            results.append({
                "ref": w["ref"], "features_identical": mcu_f == w["features"].tolist(),
                "mcu_class": int(m.group(2)), "ref_class": w["cls"], "class_agree": int(m.group(2)) == w["cls"],
                "max_proba_diff": max(abs(a - b) for a, b in zip(mcu_p, w["proba"])), "cycles": int(m.group(7)),
                "reference": w["reference"],
            })
            if not results[-1]["features_identical"]:
                raw.write(f"\n# MISMATCH {w['ref']}: mcu {mcu_f} python {w['features'].tolist()}\n")
        board.send("Q\n")
        board.expect(r"replay: done, (\d+) windows, (\d+) errors")
        elapsed = time.monotonic() - t0
        board.command("model")
        info = board.expect(r"model: I,(.*?)\r?\n")
        time.sleep(0.2)
        board._read()

    n = len(results)
    cyc = np.array([r["cycles"] for r in results]) if n else np.zeros(1)
    summary = {
        "generated": dt.datetime.now().isoformat(timespec="seconds"), "source": args.source,
        "reference": results[0]["reference"] if n else None, "model_on_mcu": model_kind,
        "model_info": info.group(1).strip(), "windows": n,
        "features_identical": sum(r["features_identical"] for r in results),
        "class_agree": sum(r["class_agree"] for r in results),
        "class_agreement_pct": round(100.0 * sum(r["class_agree"] for r in results) / n, 2) if n else None,
        "max_proba_diff": max((r["max_proba_diff"] for r in results), default=None),
        "mcu_cycles": {"median": int(np.median(cyc)), "p95": int(np.percentile(cyc, 95, method="inverted_cdf")),
                       "max": int(cyc.max())},
        "seconds": round(elapsed, 1),
        "by_kind": {k: sum(1 for r in results if r["ref"].split("/")[0] == k)
                    for k in sorted({r["ref"].split("/")[0] for r in results})} if args.source == "bench" else None,
        "disagreements": [r for r in results if not (r["features_identical"] and r["class_agree"])][:50],
    }
    with open(os.path.join(OUT, f"{name}.json"), "w") as f:
        json.dump(summary, f, indent=2)
    with open(log_path) as f:
        text = clean(f.read())
    with open(log_path, "w") as f:
        f.write(text)
    print(f"{n} windows in {elapsed:.0f} s: features identical {summary['features_identical']}/{n}, "
          f"class agreement {summary['class_agree']}/{n} ({summary['class_agreement_pct']} %) vs "
          f"{summary['reference']}, max |p diff| {summary['max_proba_diff']}; MCU {model_kind} model; "
          f"features+model median {summary['mcu_cycles']['median']} cycles")
    return 0 if n and summary["features_identical"] == n and summary["class_agree"] == n else 1


if __name__ == "__main__":
    sys.exit(main())
