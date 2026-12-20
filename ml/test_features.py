#!/usr/bin/env python3
"""Check that ml/features.py and src/model/features.c compute identical features.

Compiles the firmware's features.c with the host C compiler (cc) and compares all 26
features, bit for bit, on:
  1. every 200-sample window of the real bench recording (docs/evidence/m4)
  2. random windows over the full int16 / uint16 range
  3. realistic synthetic motion (gravity, noise, walking rhythm, impacts)
  4. edge cases: extremes, constants, negative means (truncation), short windows

Usage: .venv/bin/python ml/test_features.py     (exit status 0 = all identical)
"""
import ctypes
import os
import subprocess
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import features as F  # noqa: E402
from capture import parse_trial  # noqa: E402

BENCH_LOG = os.path.join(ROOT, "docs/evidence/m4/bench-capture-session.log")
SAMPLE = np.dtype([(k, "<i2") for k in ("ax", "ay", "az", "gx", "gy", "gz")] +
                  [(k, "<u2") for k in ("als", "ps", "ir")])


def build_c() -> ctypes.CDLL:
    out = os.path.join(tempfile.mkdtemp(prefix="ks-features-"), "libksfeatures.so")
    cmd = ["cc", "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
           "-I", os.path.join(ROOT, "include"), os.path.join(ROOT, "src/model/features.c"), "-o", out]
    subprocess.run(cmd, check=True)
    lib = ctypes.CDLL(out)
    lib.ks_features.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p]
    lib.ks_features.restype = ctypes.c_int
    return lib


def c_features(lib, imu: np.ndarray, light: np.ndarray) -> np.ndarray:
    n = len(imu)
    buf = np.zeros(n, dtype=SAMPLE)
    for k, name in enumerate(("ax", "ay", "az", "gx", "gy", "gz")):
        buf[name] = imu[:, k]
    for k, name in enumerate(("als", "ps", "ir")):
        buf[name] = light[:, k]
    out = np.zeros(F.N_FEATURES, dtype=np.int16)
    if lib.ks_features(buf.ctypes.data, n, out.ctypes.data) != 0:
        raise RuntimeError(f"ks_features rejected n={n}")
    return out


def bench_windows():
    lines = open(BENCH_LOG).read().splitlines()
    body = lines[next(i for i, l in enumerate(lines) if l.startswith("T,1,start")) + 1:
                 next(i for i, l in enumerate(lines) if l.startswith("T,1,end"))]
    rows = np.array(parse_trial([l for l in body if l[:2] in ("D,", "L,", "E,")])["rows"], dtype=np.int64)
    imu, light = rows[:, 2:8], rows[:, 8:11]
    for s in range(0, len(rows) - F.N + 1):   # every offset, not just the 1 s hop
        yield imu[s:s + F.N], light[s:s + F.N]


def random_windows(rng, count):
    for _ in range(count):
        n = F.N
        yield (rng.integers(-32768, 32768, size=(n, 6)), rng.integers(0, 65536, size=(n, 3)))


def synthetic_windows(rng, count):
    t = np.arange(F.N) / 100.0
    for _ in range(count):
        g = rng.normal(size=3)
        g = g / np.linalg.norm(g) * 4096
        amp = rng.choice([0, 50, 600, 3000])
        f = rng.uniform(1.2, 2.5)
        acc = g + amp * np.sin(2 * np.pi * f * t)[:, None] * rng.normal(size=3) + rng.normal(0, 40, (F.N, 3))
        if rng.random() < 0.3:
            acc[rng.integers(0, F.N)] += rng.normal(0, 30000, 3)   # impact
        gyr = rng.normal(0, rng.choice([5, 200, 3000]), (F.N, 3))
        light = np.repeat(rng.integers(0, rng.choice([20, 2000, 65536]), size=(F.N // 10 + 1, 3)), 10, axis=0)[:F.N]
        imu = np.clip(np.hstack([acc, gyr]).round(), -32768, 32767).astype(np.int64)
        yield imu, light


def edge_windows():
    n = F.N
    z = np.zeros((n, 6), dtype=np.int64)
    zl = np.zeros((n, 3), dtype=np.int64)
    yield z, zl
    yield z - 32768, zl + 65535
    yield z + 32767, zl
    alt = np.where((np.arange(n) % 2)[:, None] == 0, -32768, 32767) * np.ones((1, 6), dtype=np.int64)
    yield alt, np.where((np.arange(n) % 2)[:, None] == 0, 0, 65535) * np.ones((1, 3), dtype=np.int64)
    neg = z - 1
    neg[0] = 0
    yield neg, zl                      # sum -199: truncates to 0, floor would give -1
    spike = z.copy()
    spike[:, 2] = 4096
    spike[100] = [32767, -32768, 32767, -32768, 32767, -32768]
    yield spike, zl
    ramp = np.linspace(-32768, 32767, n).round().astype(np.int64)[:, None] * np.ones((1, 6), dtype=np.int64)
    yield ramp, np.linspace(65535, 0, n).round().astype(np.int64)[:, None] * np.ones((1, 3), dtype=np.int64)
    for short in (2, 3, 7):
        yield ramp[:short], zl[:short]


def main() -> int:
    lib = build_c()
    rng = np.random.default_rng(20261220)
    suites = {
        "bench (real, every offset)": bench_windows(),
        "random full range": random_windows(rng, 3000),
        "synthetic motion": synthetic_windows(rng, 3000),
        "edge cases": edge_windows(),
    }
    total_bad = 0
    for name, windows in suites.items():
        count = bad = 0
        for imu, light in windows:
            py = F.window_features(imu, light)
            c = c_features(lib, np.asarray(imu), np.asarray(light))
            count += 1
            if not np.array_equal(py, c):
                bad += 1
                if bad <= 3:
                    diff = [(F.FEATURES[k], int(py[k]), int(c[k])) for k in np.nonzero(py != c)[0]]
                    print(f"  MISMATCH in {name}: (feature, python, c) {diff}")
        total_bad += bad
        print(f"{name:28} {count:5} windows  {'all identical' if not bad else f'{bad} DIFFER'}")
    print("PASS: Python and C features are bit-identical" if not total_bad else "FAIL")
    return 1 if total_bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
