"""KeepSafe Box features, exactly as specified in docs/03-feature-spec.md.

Integer arithmetic only, so the result is bit-identical to src/model/features.c
(checked by ml/test_features.py). Change the spec first, then both implementations,
then bump SPEC_VERSION here and KS_FEATURE_SPEC_VERSION in include/ks_features.h.
"""
import math

import numpy as np

SPEC_VERSION = 1
N = 200
FEATURES = (
    "acc_mag_mean", "acc_mag_std", "acc_mag_min", "acc_mag_max", "acc_mag_p2p", "acc_mag_jerk", "acc_mag_cross",
    "acc_x_mean", "acc_y_mean", "acc_z_mean", "acc_x_std", "acc_y_std", "acc_z_std",
    "gyr_mag_mean", "gyr_mag_std", "gyr_mag_max", "gyr_x_std", "gyr_y_std", "gyr_z_std",
    "als_mean", "als_min", "als_max", "als_delta", "ps_mean", "ps_max", "ir_mean",
)
N_FEATURES = len(FEATURES)


def sat16(v: int) -> int:
    return max(-32768, min(32767, int(v)))


def tdiv(a: int, b: int) -> int:
    """Integer division truncated toward zero (C semantics), b > 0."""
    q = abs(a) // b
    return q if a >= 0 else -q


def isqrt_array(x: np.ndarray) -> np.ndarray:
    """Exact floor(sqrt(x)) for non-negative int64 values below 2**52."""
    r = np.floor(np.sqrt(x.astype(np.float64))).astype(np.int64)
    r -= (r * r > x).astype(np.int64)
    r += ((r + 1) * (r + 1) <= x).astype(np.int64)
    return r


def _stats(x: np.ndarray) -> tuple[int, int]:
    """mean and std of one integer series, per the spec."""
    n = len(x)
    s = int(np.sum(x, dtype=np.int64))
    ss = int(np.sum(x * x, dtype=np.int64))
    return tdiv(s, n), math.isqrt((n * ss - s * s) // (n * n))


def _cross(x: np.ndarray, mean: int, std: int) -> int:
    h = std // 2
    hi, lo = mean + h, mean - h
    state, count = 0, 0
    for v in x.tolist():
        if v > hi:
            if state == -1:
                count += 1
            state = 1
        elif v < lo:
            if state == 1:
                count += 1
            state = -1
    return count


def window_features(imu: np.ndarray, light: np.ndarray) -> np.ndarray:
    """imu: (N, 6) ax, ay, az, gx, gy, gz raw int16. light: (N, 3) als, ps, ir raw uint16.
    Returns the 26 features as int16, in FEATURES order."""
    imu = np.asarray(imu, dtype=np.int64)
    light = np.asarray(light, dtype=np.int64)
    n = imu.shape[0]
    if n < 2 or imu.shape[1] != 6 or light.shape != (n, 3):
        raise ValueError("window needs >= 2 samples of 6 IMU and 3 light values")

    m = isqrt_array(imu[:, 0] ** 2 + imu[:, 1] ** 2 + imu[:, 2] ** 2)
    w = isqrt_array(imu[:, 3] ** 2 + imu[:, 4] ** 2 + imu[:, 5] ** 2)
    m_mean, m_std = _stats(m)
    w_mean, w_std = _stats(w)
    axis = [_stats(imu[:, k]) for k in range(6)]
    als, ps, ir = light[:, 0], light[:, 1], light[:, 2]

    f = [
        m_mean, m_std, int(m.min()), int(m.max()), int(m.max() - m.min()),
        tdiv(int(np.sum(np.abs(np.diff(m)))), n - 1), _cross(m, m_mean, m_std),
        axis[0][0], axis[1][0], axis[2][0], axis[0][1], axis[1][1], axis[2][1],
        w_mean, w_std, int(w.max()), axis[3][1], axis[4][1], axis[5][1],
        _stats(als)[0], int(als.min()), int(als.max()), int(als[-1] - als[0]),
        _stats(ps)[0], int(ps.max()), _stats(ir)[0],
    ]
    return np.array([sat16(v) for v in f], dtype=np.int16)
