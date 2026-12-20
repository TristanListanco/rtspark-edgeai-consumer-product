# M5 evidence

**Status (2026-12-20):** the feature pipeline, the baseline, the training/export pipeline and the on-target footprint spike are done. **Training has not been run**, because no dataset is recorded yet (M4). `report.md`, the metrics and the trained model will appear here after `ml/freeze_dataset.py` and `ml/train.py`. Until then the firmware holds a **placeholder** model that always answers IDLE.

## 1. Feature parity: Python = C

`ml/test_features.py` compiles `src/model/features.c` on the host and compares all 26 features ([spec](../../03-feature-spec.md)) with `ml/features.py`: bit-identical on 801 real bench windows, 3000 random full-range windows, 3000 synthetic motion windows and 10 edge cases. The test is sensitive: a planted bug (floor instead of truncating division) made 6 of the 10 edge cases differ.

The same comparison then ran **on the MCU**: the firmware's `model bench` computes the features of a stored real window (`src/model/ref_window.c`, from the M4 bench capture). They equal Python's in every run below (`"features_identical": true` in the JSON files).

## 2. Footprint spike ("does it fit?")

Built with GCC 14.2.1 `-Os`, measured from the ELF by `ml/footprint.py` (`arm-none-eabi-size -A`, `arm-none-eabi-nm -S`). The same section accounting is used for every row.

| Build | Flash | Static RAM | Evidence |
|---|---|---|---|
| M4 firmware (`394cbdf`, before M5) | 71,820 B | 74,800 B | `footprint-m4-firmware.json/.log` |
| M5 with placeholder model | 78,932 B (7.5 %) | 75,628 B (57.7 %) | `footprint-placeholder.json/.log` |
| M5 with the **worst-case** model | 103,776 B (9.9 %) | 75,628 B (57.7 %) | `footprint-worst-case.json/.log` |

Static RAM includes the 64 KB FreeRTOS heap. M5 adds per component (worst-case build):

| Component | Flash | RAM |
|---|---|---|
| Feature extraction code | 1,382 B | 0 |
| Model runtime (emlearn + wrapper + baseline) | 404 B | 0 |
| Model tables, worst case: 20 trees, 2,503 nodes | 24,840 B | 28 B |
| Bench only (`model bench`, reference window 3.6 KB) | 4,476 B | 800 B |

**Worst case:** the largest model in `ml/train.py`'s search space is a random forest with 20 trees of depth 8. It was grown with `min_samples_leaf=1` on random numbers. scikit-learn did not fill the trees completely (2,503 of the possible 5,100 decision nodes). The tables of fully filled trees can be computed exactly: 5,100 × 8 B nodes + 5,120 × 4 B leaves + 80 B roots = 61,360 B. Firmware flash would then be about 140 KB (13.4 % of 1 MB). Either way the model fits with a wide margin.

**Stack:** after `model bench` (features, classifier, baseline and their printing), the CLI task's peak stack use rose from 612 B to **1,736 B of 4,092 B**, leaving 57 % free (`stack-model-bench.log`: `stats`, then `model bench 100`, then `stats`, after a reboot). The M6 inference task (planned 1024–2048 words) has room for this.

## 3. Timing on the MCU (168 MHz, DWT cycle counter, 100 runs each)

| Step | Worst-case model | Placeholder | Evidence |
|---|---|---|---|
| Features (one 2 s window) | median 104,389 cycles = **621 µs** (max 631 µs) | 621 µs | `bench-*.log` |
| Classifier | median 7,801 cycles = **46 µs** (max 47 µs) | 3 µs | |
| Baseline rule | 0.1 µs | 0.1 µs | |
| Window to decision | **668 µs** per 1 s hop (0.07 % CPU) | 624 µs | |

The scheduler is suspended inside each run, but interrupts still run, so the max includes ISR time. The spike also found and fixed one performance problem: with `-Os`, GCC called newlib's `sqrtf()` for the 400 magnitudes per window, which took median 156,334 cycles = 930.6 µs. Using the FPU's `VSQRT` instruction, with an exact integer correction, and inlining the two per-sample helpers cut that to 104,394 cycles = 621.4 µs (−33 %). The output is unchanged: parity was re-checked on the host and on the MCU. The before-fix variant is `before-sqrt-fix.diff`, measured in `footprint-before-sqrt-fix.json` and `bench-before-sqrt-fix.log`. This is one of the test-backed improvements M7 asks for.

## 4. Export correctness found during M5

emlearn 0.23.2 writes a scikit-learn threshold such as 123.5 as `int(123.5) = 123` and tests `x < 123`, but scikit-learn sends `x = 123` left. In a first test on integer data, the compiled C model disagreed with scikit-learn on 13.6 % of samples; that run was not saved. `ml/model_export.py` writes `floor(t) + 1` instead. `ml/check_export.py` repeats the comparison with a fixed seed and saves it (`check-export.log`): emlearn as is disagrees on 1.2–2.7 % of samples, the fixed export on 0.0 %, for both a tree and a 20-tree forest. `ml/train.py` re-checks the agreement on every training and test window, and reports the test metrics from the C model's own predictions.

## 5. Reproduce

```sh
.venv/bin/python ml/test_features.py                                    # parity, host
.venv/bin/python ml/footprint.py --rev 394cbdf --tag m4-firmware        # before M5
.venv/bin/python ml/footprint.py --worst-case --port /dev/cu.usbmodem3103
.venv/bin/python ml/footprint.py --tag placeholder --port /dev/cu.usbmodem3103
```

After the dataset is frozen: `ml/train.py`, then `ml/footprint.py --tag model --port <port>` for the trained model's real footprint and timing.
