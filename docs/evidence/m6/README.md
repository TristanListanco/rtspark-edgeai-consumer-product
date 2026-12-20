# M6 evidence: integrated product firmware

**Status (2026-12-20):** the product firmware runs end to end on the board, **with the M5 placeholder model**. The placeholder gives p = 0.25 to every class, so every window is UNCERTAIN (below the 60 % threshold) and the box never decides a class by itself. Everything around the model was checked: windowing, sensor validation, the decision logic, feedback, the flash log and the replay channel. The trained model, `ml/replay.py --source test` and a run on battery are still to do (see "Not yet shown" below).

Firmware for every log here: `m4-capture-tools-3-g483f0e6` (commit 483f0e6, clean build; version line in `boot-and-stats.log`). The only exception is the worst-case replay, which flashes a temporary model, so that build is `-dirty` by design (`replay-bench-worst-case-build.log`). After that run the original header was restored and the clean build was flashed again.

| File | What it shows |
|---|---|
| `boot-and-stats.log` | Boot with the event log scan, settings, product state and `stats` (RTOS, inference timing, log counters) |
| `integration-check.log` / `.json` | `ml/m6_check.py`: decision table, fault injection, flash read-back, heap/stack/timing limits (20/20 checks) |
| `replay-bench.log` / `.json` | `ml/replay.py --source bench`: golden-vector replay of 90 windows, placeholder model |
| `replay-bench-worst-case.log` / `.json` / `-build.log` | The same 90 windows with the largest model the M5 search may select (20 trees × depth 8, random data) |

## 1. Decision logic

**On the host:** `sh test/host/run.sh` compiles `src/app/product.c` with `-Wall -Wextra -Werror` and runs 56 checks covering concept 5.1/5.2: every class in each mode, UNCERTAIN, arming with the lid open or a fault, exit-delay cancel, grace and alarm, right/wrong/slow codes, new code entered twice, storage rule timing, hysteresis and range checks, and armed-mode silence. Result: **56/56 pass**. Two bugs planted in a copy (UNCERTAIN changing the state; the wrong-code alarm disabled) made 2 checks fail, so the tests do catch faults.

**On the board** (`integration-check.log`): classifier outputs were forced with `infer force` (every such window and event is marked FORCED). Modes were set from the service console.

| Step | Expected (concept 5.1) | Observed |
|---|---|---|
| CARRIED / ROUGH / OPENED while disarmed | logged; ROUGH chirps; OPENED shows the summary | 3 `STATE` events logged |
| `prod arm`, lid closed | ARMING, ARMED after 30 s | ARMED 30.1 s after ARMING |
| CARRIED while armed | removal alert | `ALERT` event |
| OPENED while armed | grace, alarm after 15 s | `ALARM` 15.0 s after `GRACE` |
| service disarm | alarm stops | `DISARMED` (logged with `SERVICE`) |

The keys were not driven by a script. They were tried by hand (`boot-and-stats.log` shows screen paging with RIGHT), and the code paths behind them are the host-tested ones above.

## 2. Sensor validation (AC8: SENSOR FAULT within 2 s, no prediction)

`fault <kind> 3000` injects the fault in the sensor task, so the snapshot, capture stream and window all see it exactly as they would see a real fault. Latency is from the injection timestamp to the first `I,...,FAULT` trace line.

| Injected | Detected by | SENSOR FAULT after | Windows during the fault | Predictions from them | Logged / cleared |
|---|---|---:|---:|---:|---|
| IMU read errors | no sample for 1.5 s | 1,168 ms | 2 | 0 | yes / yes |
| IMU stuck (last frame repeated) | 50 identical frames | 1,461 ms | 2 | 0 | yes / yes |
| light read errors | read-error flag | 282 ms | 3 | 0 | yes / yes |

The worst case by design is about 1.5 s (no-data timeout, or a stuck run that starts just after a window).

## 3. Model on the MCU = model in Python (golden vectors)

`ml/replay.py` streams each 200-sample window over the console. The MCU runs the product's own `ks_features` and `ks_classify` and sends back 26 features, the class and the probabilities. Features are compared with `ml/features.py`. Class and probabilities are compared with the same exported model compiled for the host (`--source bench`), or with scikit-learn's predictions after training (`--source test`).

| Model on the MCU | Windows (bench / synthetic / random / edge) | Features identical | Class agreement | max \|p_MCU − p_ref\| | MCU classes |
|---|---|---:|---:|---:|---|
| Placeholder | 33 / 40 / 10 / 7 | 90/90 | 90/90 (100 %) | 4.1 × 10⁻⁷ | all IDLE |
| 20 trees × depth 8 (worst case) | 33 / 40 / 10 / 7 | 90/90 | 90/90 (100 %) | 4.9 × 10⁻⁷ | IDLE 59, CARRIED 5, OPENED 6, ROUGH 20 |

The worst-case forest is not a classifier: it was fitted on random data. It is used because it really branches and reaches all four classes, which the placeholder cannot show. The probability differences are float32 rounding. The cycle counts in the replay JSON are wall-clock in the low-priority CLI task, which other tasks preempt (one window shows 12.8 ms while the UI redrew the LCD). Use the timing in section 4 instead.

## 4. Timing and resources (`integration-check.log`, `stats`)

| Quantity | Value | Limit |
|---|---|---|
| Inference (features + model, inference task, DWT), placeholder | median 608.7 µs, p95 613.2 µs over 96 windows | AC4: p95 ≤ 20 ms |
| Response: newest sample of the window → LED frame started and LCD state rows redrawn | median 8.46 ms, p95 8.54 ms, max 10.56 ms over 107 windows (STATUS screen) | AC4: event-to-feedback ≤ 3 s |
| Min-ever free heap | 25,280 of 65,536 B | AC11: ≥ 4 KB |
| Lowest free stack | 56 % (`logger`); `inference` 58 %, `ui` 65 % | AC11: ≥ 20 % |
| CPU | 88.6 % idle over 163 s | — |
| Firmware (`pio run`, commit 483f0e6) | flash 109,748 B (10.5 %), static RAM 96,500 B (73.6 %, of which 64 KB is the FreeRTOS heap) | — |

The response time is dominated by drawing the state rows on the LCD. On the other screens (`boot-and-stats.log`, taken while the screens were being paged) only the LED changes at that point, and the median is 1.5 ms. For M7 T2, measure with the STATUS screen shown. The response figure covers the processing pipeline only: event-to-feedback in AC4 also includes the window and the vote (up to about 2–3 s), which M7 measures with the trained model.

## 5. Event log

Events are written as 32-byte records with an RTC timestamp, sequence number and CRC-16 in a 30,720-event ring at 0x700000–0x7EFFFF of the W25Q64. Settings live at 0x7F0000. At boot the ring is scanned (`event log: 1 sectors in use, newest #77`), and `log 30` read 30 events back. The microSD card plays no part in this, so the product keeps running without one. Writes run in the `logger` task (priority 1) so a sector erase never delays sampling or inference.

## Not yet shown

- **The trained model.** Once the dataset is frozen and `ml/train.py` has run (it now also writes `docs/evidence/m5/golden.csv`), re-flash and run `ml/replay.py --source test` and `ml/m6_check.py` again.
- **On battery with no network** (the M6 "done when"): a hand-run test. The RW007 is held in reset in every build, so the product never uses a network.
- **Storage rule on real data.** The board heats itself: it reads 32–37 °C at the AHT20 in a normal room (`docs/02-hardware-inventory.md` section 3), so the default "≥ 30 °C for 10 min" warning fires on a desk. `storage offset <C>` corrects it, but the offset has to come from a reference thermometer. It is 0 until measured.

## Reproduce

```sh
sh test/host/run.sh
pio run -t upload
.venv/bin/python ml/m6_check.py --port /dev/cu.usbmodem3103
.venv/bin/python ml/replay.py --port /dev/cu.usbmodem3103 --source bench
.venv/bin/python ml/replay.py --port /dev/cu.usbmodem3103 --source bench --worst-case
```
