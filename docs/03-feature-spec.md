# KeepSafe Box: Feature Specification (M5)

This is the **only** definition of the classifier's input. Two implementations follow it:

- Python: [`ml/features.py`](../ml/features.py), used for training and evaluation
- C: [`src/model/features.c`](../src/model/features.c), running on the STM32F407

All arithmetic is **integer**, so the two produce bit-identical feature vectors with no float rounding to drift apart. `ml/test_features.py` compiles the C file on the host and compares every feature on real bench windows and on thousands of random and edge-case windows. The firmware's `model bench` command repeats the check on the MCU itself.

Spec version: **1** (`KS_FEATURE_SPEC_VERSION` in `include/ks_features.h`, `SPEC_VERSION` in `ml/features.py`). Any change to a formula, order or unit bumps the version and invalidates the trained model.

## 1. Input window

| Item | Value |
|---|---|
| Length | `N = 200` consecutive IMU samples (2 s at 100 Hz). Hop 1 s. Windows never span two trials (`ml/dataset.py`) |
| Per sample | `ax, ay, az, gx, gy, gz`: raw ICM-20608 int16 (accel 4096 LSB/g at ±8 g, gyro 32.8 LSB per °/s at ±1000 °/s) |
| | `als, ps, ir`: raw AP3216C uint16. This is the **most recent light reading completed before** the IMU sample was taken. Light runs at 10 Hz, so each value repeats on about 10 samples |
| Validity | The window has already passed the M4 checks (no gaps, errors, stuck data or stale light). On the MCU, the M6 sensor validation (`src/app/inference.c`) applies the same rules to every window: > 15 ms between samples, 50 identical 6-axis frames, a light read error or no light reading for > 300 ms make the window a SENSOR FAULT with no prediction; no IMU sample for 1.5 s is a fault too. More than 5 % clipped samples gives ROUGH by rule. At boot, samples are queued only once the first light reading exists |

## 2. Helper definitions

| Name | Definition |
|---|---|
| `isqrt(x)` | floor of the square root of an integer `x >= 0` (exact) |
| `tdiv(a, b)` | integer division **truncated toward zero**, for `b > 0` (C's `/`; Python needs `math.trunc`-style division because `//` floors) |
| `sat16(x)` | clamp to `[-32768, 32767]`. Applied **only** when a feature is written out |
| `mean(x)` | `tdiv(Σx, N)` |
| `std(x)` | `isqrt((N·Σx² − (Σx)²) / N²)`. Integer division; the numerator is never negative. Population standard deviation |
| `p2p(x)` | `max(x) − min(x)` |
| `jerk(x)` | `tdiv(Σ_{i=1}^{N−1} abs(x_i − x_{i−1}), N − 1)` |
| `cross(x)` | number of hysteresis crossings of `mean(x)`, with band `h = std(x) / 2` (floor). Starting with state *none*, for each sample: if `x_i > mean + h`, count one if the state was *low*, then set it to *high*. Otherwise, if `x_i < mean − h`, count one if the state was *high*, then set it to *low* |
| `m_i` | accel magnitude `isqrt(ax² + ay² + az²)` (counts; 4096 = 1 g) |
| `w_i` | gyro magnitude `isqrt(gx² + gy² + gz²)` (counts; 32.8 = 1 °/s) |

Intermediate sums use 64-bit integers. The largest value, `N·Σm²`, is below 1.3 × 10¹⁴.

## 3. Feature vector (26 × int16, in this order)

| # | Name | Formula | Unit | Why it is here (docs/01-concept.md §4) |
|---|---|---|---|---|
| 0 | `acc_mag_mean` | `mean(m)` | accel counts | ~4096 at rest; departs during carrying, drops and impacts |
| 1 | `acc_mag_std` | `std(m)` | accel counts | motion energy: IDLE low, CARRIED moderate, ROUGH high |
| 2 | `acc_mag_min` | `min(m)` | accel counts | free fall during a drop or toss goes toward 0 |
| 3 | `acc_mag_max` | `max(m)` | accel counts | impact peak (the baseline's "peak acceleration") |
| 4 | `acc_mag_p2p` | `p2p(m)` | accel counts | impact vs. smooth motion |
| 5 | `acc_mag_jerk` | `jerk(m)` | accel counts per sample | ROUGH has sharp sample-to-sample changes; walking is smooth |
| 6 | `acc_mag_cross` | `cross(m)` | crossings per window | walking rhythm (about 1.5–2 Hz gives about 6–8 crossings in 2 s) |
| 7–9 | `acc_x_mean`, `acc_y_mean`, `acc_z_mean` | `mean` per axis | accel counts | gravity direction: the board is in the lid, so opening it tilts the board 90–110° |
| 10–12 | `acc_x_std`, `acc_y_std`, `acc_z_std` | `std` per axis | accel counts | which direction the motion is in |
| 13 | `gyr_mag_mean` | `mean(w)` | gyro counts | rotation: the lid swinging, the box turning |
| 14 | `gyr_mag_std` | `std(w)` | gyro counts | |
| 15 | `gyr_mag_max` | `max(w)` | gyro counts | tipping over, shaking |
| 16–18 | `gyr_x_std`, `gyr_y_std`, `gyr_z_std` | `std` per axis | gyro counts | hinge rotation shows on one axis |
| 19 | `als_mean` | `mean(als)` | ALS counts (0.0788 lux each) | light enters when the lid opens |
| 20 | `als_min` | `min(als)` | ALS counts | |
| 21 | `als_max` | `max(als)` | ALS counts | |
| 22 | `als_delta` | `als_{N−1} − als_0` | ALS counts | rising or falling light within the window |
| 23 | `ps_mean` | `mean(ps)` | PS counts (10-bit) | a hand or item close to the sensor |
| 24 | `ps_max` | `max(ps)` | PS counts | |
| 25 | `ir_mean` | `mean(ir)` | IR counts (10-bit) | separates daylight from lamps; helps with sunlight leaking through the lid seam |

**Saturation:** every value goes through `sat16`. A magnitude above 32767 counts (8 g, or about 1000 °/s for the gyro) is written as 32767. The model only needs to know that the value is very large, and the MCU sees exactly the same clipped value.

## 4. Model input and output

- The model takes the 26 int16 values directly. With integer features, the scikit-learn split `x <= t` equals `x < floor(t) + 1`. The exporter writes that integer threshold (`ml/model_export.py`), because emlearn would otherwise truncate `t`, and a value equal to `floor(t)` would then take the other branch on the MCU.
- Class order: `0 IDLE, 1 CARRIED, 2 OPENED, 3 ROUGH` (`ml/dataset.py` `LABELS`, `include/model.h`).
