# Lab 4 Plan: Edge AI Consumer Product on RT-Spark

Source: *BCA182 Laboratory Activity No. 4 – Design and Development of an Edge AI Consumer Product* (100 pts).
**Solo submission.** The deadline comes from the instructor. The schedule below assumes about **5 weeks**, so stretch or compress it to fit.

---

## Hard rules from the handout

These apply to every milestone.

- **Build/upload:** PlatformIO with `platform = ststm32` and `framework = stm32cube`, plus a **custom RT-Spark board manifest**. A generic F407 entry is not trusted for pins, clocks, or memory layout.
- **Software stack:** STM32Cube HAL/LL for peripherals and FreeRTOS for scheduling. FreeRTOS is **not** included automatically, so you add it yourself.
- **Inference runs on the STM32F407.** With no network, prediction and the user response must keep working. A threshold rule can only be a baseline or fallback.
- **One firmware:** every sensor/module that is present must be reachable in it, through the product function or a diagnostic/service mode.
- **Data source:** all data comes from the board's own sensors. A phone may only be used to annotate.
- **Repository:** public GitHub repo with a real commit history and a reproducible build (not just a `.bin`). Never commit secrets or personal data.
- **Honest numbers:** every number in the report must trace back to a saved log. Fabricated figures are an academic-integrity issue.

---

## Timeline at a glance

| #  | Milestone                                        | When     | Rubric weight it feeds     | Gate to pass before moving on |
|----|--------------------------------------------------|----------|----------------------------|-------------------------------|
| M0 | Repo, toolchain, references                      | W1 (d1–2) | Repo/report (5)           | Empty project builds; repo public |
| M1 | Product concept & requirements                   | W1       | Concept & design (10)      | Classes are reproducible ≥60× each |
| M2 | Bring-up: PlatformIO + HAL + FreeRTOS skeleton   | W1–W2    | Architecture (15)          | Scheduler runs ≥2 tasks, logs over serial |
| M3 | All drivers + integrated diagnostic mode         | W2       | Board audit (15)           | Every present component exercised live |
| M4 | Capture firmware + labeled dataset               | W2–W3    | Data & model (15)          | Dataset frozen, session split fixed |
| M5 | Features, baseline, model, footprint check       | W3       | Data & model (15)          | Model beats baseline and fits on the MCU |
| M6 | Integrated product firmware + on-device inference | W3–W4    | On-device inference (20), Architecture (15) | Works end-to-end offline |
| M7 | System testing & evaluation                      | W4–W5    | Testing & evaluation (15)  | All required numbers measured and logged |
| M8 | Report, repo polish, demo video, Q&A prep        | W5       | Report/repo (5), Demo (5)  | Clean-clone build passes; video recorded |

The handout requires this order. Confirm sensors and data are good **before** training, and confirm the model fits on the MCU **before** finishing the UI. M5's footprint spike covers the second check.

---

## Suggested product concept (replace if you have a better one)

The handout requires the problem paragraph, **at least two alternatives**, and a justification. Use this shortlist as a starting point:

| Candidate | Classes | Pros | Cons |
|---|---|---|---|
| **A. Smart keepsafe/storage box (chosen: KeepSafe Box, see `docs/01-concept.md`):** monitors a box holding medicine, documents, or valuables | `IDLE`, `CARRIED`, `OPENED/HANDLED`, `ROUGH` (shake/knock) | IMU and light/proximity both feed the classifier. All classes are safe and quick to reproduce many times. AHT10 adds a "storage humidity" warning. | You must make sure it is not just a copy of a generic "item tracker" |
| B. Laundry/appliance vibration monitor | `IDLE`, `WASH`, `SPIN`, `UNBALANCED` | Good fit for spectral (FFT) features | Needs real machine cycles, so collecting ≥60 instances per class is slow |
| C. Context-aware study desk | `AWAY`, `PRESENT-IDLE`, `WORKING`, `BUMP` | Proximity and light map naturally to presence | The IMU signal on a desk is weak and classes blur together |

**Selection rule:** each class needs about **60+ independent instances**: 30 for training, 10 held out for testing, and 20 fresh system-test trials. Pick classes you can reproduce safely that many times.

---

## M0: Repo, toolchain, references (Week 1, days 1–2) ✅ done 2026-11-01

**Do**
- [x] Create a **public** GitHub repo with README skeleton, LICENSE, and a `.gitignore` that covers `.pio/`, Python venvs, and any raw data containing personal info.
- [x] Install VS Code, PlatformIO, and the `ststm32` platform (`ststm32@20.0.0`, STM32CubeF4 1.28.3). *Correction found in M2: the M0 build actually used the platform's default GCC 7.2.1; GCC 14.2.1 is pinned since M2.* The custom `boards/rt_spark.json` builds a HAL blink smoke test.
- [ ] *(Optional)* Install STM32CubeMX, only to generate or review init code.
- [x] Set up the Python env (Python 3.12 `.venv`, pinned in `ml/requirements.txt`). The sklearn → emlearn → Cortex-M4 C export is smoke-tested.
- [x] List references in `docs/references.md`. RT-Thread BSP facts are captured in `docs/hardware-notes.md` (unverified).
- [ ] **Still to do:** get the RT-Spark **schematic** from the instructor/lab kit and download the sensor datasheet PDFs (keep them local, don't commit).
- [x] Set up the repo layout:

```
platformio.ini
boards/rt_spark.json           # custom board manifest
include/                       # FreeRTOSConfig.h, stm32f4xx_hal_conf.h, app headers
lib/FreeRTOS/                  # kernel + portable/GCC/ARM_CM4F + MemMang/heap_4.c
lib/<drivers>/                 # icm20608, aht10, ap3216c, lcd, w25qxx, ...
src/                           # main.c, tasks/, app/, model/
ml/                            # capture.py, features.py, train.py, export, notebooks
data/                          # manifest.csv, EXCLUSIONS.md, anonymized samples
docs/                          # report, diagrams, test plan, evidence/ (logs, photos)
```

**Done when:** the repo is public, the first commit is pushed, and the project opens and builds in PlatformIO.

---

## M1: Product concept & requirements (Week 1) · 10 pts ✅ done 2026-11-01: KeepSafe Box

**Do**
- [x] Write a one-paragraph problem statement covering target user, problem, operating environment, and product goal.
- [x] Describe at least 2 alternative ideas and why you chose the final one (use the table above).
- [x] Define ≥3 classes with **operational definitions**: what physically happens, how to reproduce it, and how long it lasts. For anomaly detection instead, define *nominal* plus two safely simulated abnormal scenarios, and get instructor approval for anything hazardous.
- [x] Draw the block diagram: Sense → Process (filter/window/features) → Infer locally → Act → Record/transmit.
- [x] Draft the component-to-function matrix (preliminary). Tag every component as *primary sensing / context sensing / user interaction / logging-communication / diagnostic-service*. Finalize it after M3.
- [x] Write acceptance criteria:
  - expected behavior per class
  - which errors matter most (e.g., a missed `ROUGH` is worse than a false one)
  - measurement plan
  - privacy, accessibility, and safety risks
- [x] Check the primary function uses **≥2 distinct sensing modalities**, **≥1 user input**, and **≥1 local output**.

**Evidence:** `docs/01-concept.md` and `docs/diagrams/block-diagram.(png|svg)`. Commit and tag `m1-concept`.

---

## M2: Bring-up with PlatformIO + HAL + FreeRTOS (Weeks 1–2) ✅ done 2026-11-01: see `docs/02-bringup-freertos.md`

**Do**
- [ ] *(Moved to M3, needs you at the board)* **Physical inventory:** record board revision, photos, fitted modules, and which connectors are empty. A connector is not a sensor.
- [x] **Board manifest** `boards/rt_spark.json`: start from a generic F407 manifest, then set the MCU (`stm32f407zgt6`, 168 MHz) and flash (1 MB). Set RAM to the **128 KB main SRAM** and treat the 64 KB **CCM RAM** separately, because DMA cannot reach it. Also set the linker script and upload/debug protocol.
- [x] **Clocks:** `HSE_VALUE` = 8 MHz (BSP, confirmed by a working PLL and UART baud), PLL at 168 MHz. *LSE for the RTC moves to M3 with the RTC driver.*
- [x] **Upload/debug:** check which probe your board actually has (onboard or external ST-LINK via SWD), then set `upload_protocol` and `debug_tool` to match.

  ```ini
  [env:rt_spark]
  platform = ststm32
  framework = stm32cube
  board = rt_spark
  upload_protocol = stlink        ; verify against your probe
  debug_tool = stlink
  monitor_speed = 115200
  board_build.stm32cube.custom_config_header = yes
  ```
- [x] **FreeRTOS integration.** This is the most common place to get stuck.
  - Add a pinned FreeRTOS-Kernel version: core, `portable/GCC/ARM_CM4F`, and `heap_4.c`.
  - Map `vPortSVCHandler` → `SVC_Handler` and `xPortPendSVHandler` → `PendSV_Handler`, and give SysTick to FreeRTOS. Avoid duplicate handlers.
  - Move the **HAL timebase to TIM6/TIM7** (`stm32f4xx_hal_timebase_tim.c`) so HAL and FreeRTOS don't fight over SysTick.
  - Set `NVIC_PRIORITYGROUP_4` and a consistent `configMAX_SYSCALL_INTERRUPT_PRIORITY`. Any ISR that calls `...FromISR` must have a numerically higher (lower urgency) priority than that value.
  - Enable the FPU with hard-float flags that are consistent at compile and link time.
  - Turn on the safety nets: `configASSERT`, `configCHECK_FOR_STACK_OVERFLOW = 2`, `configUSE_MALLOC_FAILED_HOOK = 1`, run-time stats, and trace facility.
- [x] **Console:** UART with `printf` retarget, protected by a mutex so lines from different tasks don't interleave. Timestamp every line.
- [x] **Heartbeat demo:** run 2–3 tasks (LED blink, tick logger) to prove the scheduler starts.

**Evidence:** `platformio.ini`, `pio run` build log, upload log, and the first serial log with scheduler startup. Save them in `docs/evidence/m2/`.
**Done when:** a fresh clone builds and uploads with one command and the serial log shows multiple tasks running. Tag `m2-bringup`.

---

## M3: Drivers + integrated diagnostic mode (Week 2) · 15 pts ✅ done 2026-11-01: see `docs/02-hardware-inventory.md`

**Do**
- [x] Write or port HAL drivers. Each one returns a status code. If init fails, mark the component `FAULT` and let the system keep running.

  | Component | Check |
  |---|---|
  | ICM20608 IMU | WHO_AM_I, accel/gyro in g and °/s, measured bias at rest |
  | AHT10 | °C/%RH, busy/calibration bit. Note board **self-heating** offset |
  | AP3216C | ambient light (lux), proximity counts, IR overflow flags |
  | LCD | init, text/graphics, refresh rate |
  | LEDs / LED matrix | patterns. DMA buffers must be in main SRAM, not CCM |
  | Buzzer | tone/PWM test |
  | Buttons | EXTI + debounce, short/long press |
  | RTC | LSE running, set/read time, survives reset |
  | SPI flash | JEDEC ID, erase/write/read-back test |
  | microSD/TF | detect, mount (FatFs added as middleware), write/read test, "card absent" handling |
  | Wi-Fi module | presence/status at minimum (see risk register) |
  | IR, CAN, RS485, USB, expansion | only if installed or equipped, otherwise document as absent/not equipped |

- [x] If sensors share an I²C bus, guard it with a **bus mutex**.
- [x] **Diagnostic mode,** entered by button long-press or serial command:
  - live timestamped readings with units on LCD and serial
  - self-tests for LED, buzzer, buttons, flash, SD, RTC, and Wi-Fi
  - a per-component PASS/FAIL/ABSENT summary
- [x] Measure **actual sampling intervals and jitter** against target rates. Record calibration offsets and init-failure behavior.
- [ ] Get **instructor-verified exceptions** in writing for any absent or inoperative component. *(List prepared in `02-hardware-inventory.md` §5. **Still to do:** get the instructor to sign it off, and photograph both sides of the board.)*

**Evidence:** `docs/02-hardware-inventory.md` with the inventory table (bus, address, pins, status), the final component-to-function matrix, serial logs, photos, and short video clips of each self-test.
**Done when:** every present component is exercised live from the *same* FreeRTOS firmware. Tag `m3-diagnostics`.

---

## M4: Capture firmware + labeled dataset (Weeks 2–3) · tooling ✅ 2026-11-01 (`m4-capture-tools`); **recording in progress**

**Do**
- [x] Write the **capture protocol** (`data/PROTOCOL.md`):
  - sampling rates (e.g., IMU 100 Hz, light/proximity 10 Hz, AHT10 1 Hz)
  - window length and hop (e.g., 2 s / 1 s)
  - units
  - label definitions
  - variation plan: different people, surfaces, orientations, rooms, times of day
- [x] Add a **capture mode** to the firmware. A button or serial command starts and stops a labeled recording, which streams CSV over UART and/or logs to SD, with session ID, label, timestamp, and sequence counter. A host script `ml/capture.py` saves one file per session. *(Done: serial streaming via DMA console, beep-guided trials, 1000/1000 samples per 10 s trial, 0 drops in bench tests. SD logging not built: no card in the kit.)*
- [ ] **Watch the USB cable.** A taut cable distorts IMU data. Use a power bank with SD logging, or a long slack cable, and keep that setup the same for data capture and real use.
- [ ] **YOU:** record sessions A, B, C (+ C2 dark for OPENED) and D (test) from `data/PROTOCOL.md` §5, with `ml/capture.py --session A|B|C|C2|D` (the split follows from the letter). **Volume:** per class, ≥30 training windows and ≥10 held-out test windows, each from **separate recording sessions**. Aim for about 50 + 15 so exclusions don't drop you below the minimum.
- [ ] Do **not** record the M7 system-test trials yet. They must come after the model is frozen.
- [ ] Clean the data: drop invalid reads (error flags, saturation, stuck values) and record every exclusion in `data/EXCLUSIONS.md`. *(Tooling ready 2026-12-20: `ml/check_dataset.py` applies pre-declared rules and writes `data/exclusions.csv` and the generated block in `EXCLUSIONS.md`; `ml/freeze_dataset.py` hashes everything into `data/FREEZE.json`. See `data/PROTOCOL.md` §7. Also fixed: the capture header line was cut off at 200 bytes, losing humidity and lux, so re-flash before recording.)*
- [x] Write `data/manifest.csv` with columns: file, session, label, anonymized participant ID, date, location, rates, split, notes. *(`ml/capture.py` appends rows automatically; `ml/dataset_status.py` checks the counts.)*

**Done when:** the dataset is frozen and the **session-level train/test split** is decided and committed *before* any training. Tag `m4-dataset`.

---

## M5: Features, baseline, model, footprint check (Week 3) · 15 pts · pipeline + footprint spike ✅ 2026-12-20; **training waits for the M4 dataset**

*Done without data (see `docs/evidence/m5/README.md`): feature spec v1 in Python and integer C, bit-identical on host and MCU; baseline, model selection and export code tested end to end on a synthetic scratch dataset (never committed or reported); emlearn threshold bug found and fixed (13.6 % disagreement before, 0 after); worst-case footprint spike on the board: 9.9 % flash, +828 B RAM, 668 µs window-to-decision. Still to do once the dataset is frozen: run `ml/train.py`, explain the misclassifications, re-measure with `ml/footprint.py --tag model --port ...`.*

**Do**
- [x] **Features/DSP:**
  - per-axis and magnitude statistics: mean, std, min/max, RMS, peak-to-peak, mean-crossings
  - FFT band energies, only if the signal is periodic
  - light/proximity statistics (mean, delta, max)
  - Write **one feature spec** that the Python code and the C code both implement exactly.
  - *(Done: `docs/03-feature-spec.md`, `ml/features.py`, `src/model/features.c`, parity test `ml/test_features.py`. No FFT: CARRIED's walking rhythm is captured by `acc_mag_cross`; revisit only if CV shows CARRIED/ROUGH confusion.)*
- [ ] **Baseline:** a threshold/rule classifier (e.g., accel-magnitude std plus a light threshold), evaluated on the same held-out sessions. *(Code ready: rule from `docs/01-concept.md` §4.3, thresholds grid-searched on train, same rule in C as the M6 fallback.)*
- [ ] **Model:** a small MLP or a decision tree / random forest in scikit-learn, exported to C with `emlearn`. Edge Impulse with the EON compiler is an alternative. Tune with **GroupKFold by session**, and only touch the held-out sessions for the final evaluation. *(Code ready: 28 pre-declared tree/forest candidates, leave-one-plan-session-out CV, test evaluated once and logged.)*
- [ ] **Metrics:**
  - confusion matrix
  - per-class precision, recall, and F1, plus macro-F1
  - baseline vs. model table
  - an explanation of the misclassifications and any class imbalance
- [x] **Footprint spike:** drop the exported model into the M3 firmware right away. Measure the Flash/RAM it adds (from the linker map file) and time one inference. This is the "verify it fits before finishing the UI" check. *(Done with the worst-case model of the search space; repeat with the trained model.)*
- [ ] Record versions: Python, scikit-learn, exporter, `arm-none-eabi-gcc`, FreeRTOS kernel, STM32CubeF4. *(`ml/train.py` writes them into `report.md`.)*

**Evidence:** `ml/train.py` (or a notebook) with a fixed seed, the training config, exported model files, a metrics report, and plots. Store them in `docs/evidence/m5/`.
**Done when:** the model beats the baseline on held-out sessions (or you can explain why it doesn't) and fits with a comfortable memory margin. Tag `m5-model`.

---

## M6: Integrated product firmware with on-device inference (Weeks 3–4) · 20 + 15 pts · firmware ✅ 2026-12-20 with the placeholder model; **battery run and the trained model still to do**

*Done and checked on the board (see `docs/evidence/m6/README.md`): every part of the product runs end to end, but the model is still the M5 placeholder, which answers UNCERTAIN for every window (p = 0.25 per class), so the box decides nothing on its own until `ml/train.py` has run. The decision logic was driven on the board with forced classifier outputs (`infer force`, marked FORCED), and with the keys by hand. Still to do: re-flash with the trained model, run `ml/replay.py --source test` (golden vectors) and `ml/m6_check.py`, and the "on battery, no network" run below. Then tag `m6-integrated`.*

**Do**
- [x] Implement the task architecture (table below). Sampling uses `xTaskDelayUntil`; no busy-waits. Data moves through a mutex-protected sample window with a task notification every 100 samples, a result queue, a queue set in the UI task (keys + results + CLI requests), a log queue, and the `ks_status` event group (fault/alarm/armed bits, read by the heartbeat LED).
- [x] **Sensor validation:** the M4 cleaning rules run on every window on the MCU (gap > 15 ms, 50 identical IMU frames, light error or > 300 ms stale, 1.5 s without IMU data). An invalid window shows `SENSOR FAULT: <sensor>` and gives no prediction. I²C errors were already handled per read since M3. Range checks apply to the environment readings (−40…85 °C, 0…100 %RH) and the replay input. The `fault imu|stuck|light` command injects each fault for test T6. Measured: fault shown 0.3–1.5 s after injection, with no prediction from any faulty window.
- [x] **Inference pipeline:** window → `ks_features` (same spec as Python) → `ks_classify` → 60 % confidence threshold (UNCERTAIN) → 2-of-3 vote → decision logic (`src/app/product.c`, concept 5.1, 56 host unit checks). Clipped windows give ROUGH by rule.
- [x] **User feedback:**
  - the LCD shows the decided state, confidence, votes, what was sensed (tilt, light, motion, peak g), the model probabilities and the action taken; four screens (status, events, storage, sensors)
  - WS2812 status light per mode (revised 2026-12-20: colour = situation, rhythm = urgency; legend in the README and `matrix`), buzzer patterns (care chirp, removal alert, grace ticks, alarm, fault chirp, reminder), and LED_R blinking on fault or alarm
  - keys: acknowledge/mute, arm, disarm code, set code, calibrate (lid tilt), diagnostics (concept 5.2)
- [x] **Logging:** RTC-timestamped events in the W25Q64 (top 1 MB: 30,720-event ring + settings), CRC-checked, read back with `log`. The microSD card is not involved, so the product runs without one.
- [ ] **Optional comms task:** not done. The RW007 stays in reset; the product is offline by design.
- [x] **Golden-vector check:** `replay` mode + `ml/replay.py`. Before training: 90/90 windows with identical features and classes on the placeholder, and on the largest model the search can select (20 trees × depth 8). After training: `--source test` against scikit-learn's predictions (`docs/evidence/m5/golden.csv`).
- [x] **Instrumentation:** `stats` prints stack high-water marks, current and min-ever free heap, run-time stats, inference timing (DWT, median/p95 over the last 256 windows) and response time (newest sample → LCD/LED updated). Stack-overflow and malloc-failed hooks have been active since M2. No watchdog.
- [ ] **Done when:** on battery with no network, the board senses, infers and responds, and diagnostics still reach every component. *Needs the trained model and a battery run by hand.*

### FreeRTOS task table (measured with `stats`, `docs/evidence/m6/integration-check.log`)

| Task | Function | Priority | Stack (B), peak / allocated | Period / trigger | Communication |
|---|---|---|---|---|---|
| `sensor` | IMU 100 Hz + light 10 Hz, health, window fill | 4 | 404 / 2,044 | 10 ms (`xTaskDelayUntil`) | snapshot mutex; window mutex + notification to `inference`; capture stream |
| `inference` | validate, features, model, threshold, vote | 3 | 1,284 / 3,068 | notification every 100 samples (1 s); 1.5 s timeout = no data | window → `result_q`; `ks_status` fault bits |
| `keys` | debounce, press/long/release | 3 | 204 / 1,020 | EXTI → task notification; 20 ms debounce, 50 ms while held | → `key_q` |
| `ui` | decision logic, LCD, LEDs, buzzer | 2 | 1,396 / 4,092 | queue set (`key_q`, `result_q`, `cmd_q`) or 100 ms | → `log_q`; `ks_status` mode bits |
| `env` | AHT20 temperature/humidity | 2 | 220 / 1,532 | 5 s | snapshot mutex |
| `buzzer` | tone patterns | 2 | 152 / 636 | `buzzer_q`, stop notification | — |
| `capture` | dataset streaming (M4) | 2 | 280 / 2,044 | stream buffer | console |
| `logger` | events + settings → SPI flash | 1 | 884 / 2,044 | `log_q` | SPI2 mutex (driver) |
| `cli` | service console, replay | 1 | 988 / 4,092 | console RX | `cmd_q` to `ui` |
| `monitor`, `heartbeat` | live readings; LED_G / LED_R | 1 | 504 / 2,044; 112 / 508 | 1 s; 250 ms | `ks_status` |

Lowest free stack: 56 % (`logger`); min-ever free heap 25,280 of 65,536 B; CPU 88.6 % idle over 163 s. Firmware 109,748 B flash (10.5 %), 96,500 B static RAM (73.6 %, including the 64 KB FreeRTOS heap).

---

## M7: System testing & evaluation (Weeks 4–5) · 15 pts

Write `docs/05-test-plan.md` **before** running any test. For each test, list ID, condition, procedure, expected result, and pass criterion. Save every raw log to `docs/evidence/m7/` and compute statistics with a script (`ml/analyze_tests.py`).

| ID | Test | Requirement |
|---|---|---|
| T1 | Product trials | **≥20 new independent trials per class** that were never used for training or tuning. Report a confusion matrix and expected-vs-observed response. |
| T2 | Inference latency | **≥50 on-board inferences.** Report median and **p95** time from the DWT cycle counter, plus sampling-to-response delay (last sample timestamp to actuator change). |
| T3 | Memory | Firmware Flash/RAM, model footprint (from the map file), FreeRTOS heap (min-ever free), per-task stack high-water marks, and any overflow risks |
| T4 | Soak | **≥15 min continuous run.** Count crashes, hangs, missed sensor reads (gaps in sequence counters), unresponsive controls, and false alerts. |
| T5 | Offline | **≥5 consecutive minutes** with the network disabled. Inference and feedback must continue. |
| T6 | Controlled failure | At least one of: network loss, injected invalid sensor read (debug command), SD card removed, or restart. The scheduler and UI must stay responsive. |
| T7 | Privacy, safety, accessibility | Assess at least one of each, e.g. no raw personal data leaves the device; no hazardous drop tests; both visual and audible cues with high-contrast LCD text. Label the product an *experimental prototype*. |

**Done when:** every number has a log file behind it, and you have **≥2 improvements backed by test results**. Tag `m7-evaluation`.

**Status (2026-12-20)**
- [x] Test plan [docs/05-test-plan.md](docs/05-test-plan.md), written before any test: preconditions, outcome definitions, procedure and pass criterion per test, improvements I1–I3, deviations log
- [x] Firmware support:
  - trace lines for the observed response (`A,` response time, `U,` sounds and summaries) and the model's own class on each `I,` line
  - `trial` cues (the dataset capture's beeps) and `version`
  - missed IMU samples counted against the board clock (`stats`)
  - "experimental prototype" boot screen
  - alarm sound limited to 30 s as concept section 10 says (it was 3 min), with the last repeat also ending within 30 s
- [x] Defect found while checking the tools: a repeated `sd` re-detect could leave the console task spinning forever in the HAL's SCR read. Fixed: SDIO and DMA reset before each re-detect, 4-bit switch without the unbounded loop
- [x] Tools: `ml/system_test.py` (refuses `-dirty` and placeholder builds) and `ml/analyze_tests.py`. Every subcommand and the analysis were checked on the board with `--simulate`, into a scratch folder, not as evidence
- [ ] P1–P3: dataset frozen, model trained, `ml/replay.py --source test` passed on the build under test
- [ ] T6, T3, T1 (20 per class), T1b, T4, T5, storage (AC9), T7 checklist
- [ ] `ml/analyze_tests.py` → `docs/evidence/m7/results.md`; improvements I1 (vote) and I2 (threshold), plus I3 if a reference thermometer is available

---

## M8: Report, repo, demo (Week 5) · 5 + 5 pts · documents ✅ 2026-12-20; **results, video, upload test and tag wait for the dataset and M7**

*Written from the existing evidence: the report (`docs/06-report.md`), the README, the demo script (`docs/07-demo-script.md`) and the Q&A sheet (`docs/08-qa-rehearsal.md`). The report's dataset, model and system-test sections say "pending" and quote no numbers until `ml/train.py` and `ml/analyze_tests.py` have written them. The clean clone of `main` built with 0 warnings and passed the host and parity tests (`docs/evidence/m8/clean-clone.log`). The upload half waits for the board.*

**Do**
- [ ] **Lab report sections** (`docs/06-report.md`: all written; dataset, model metrics and M7 results pending):
  - problem and design
  - verified hardware inventory
  - architecture/block diagram
  - FreeRTOS task table
  - dataset collection
  - model and baseline
  - test results
  - limitations
  - technical references
- [x] **README contents:**
  - overview
  - hardware and exceptions
  - build/flash steps
  - how to enter diagnostics and capture mode
  - how to reproduce training
  - troubleshooting notes
  - license and attribution for FreeRTOS, ST HAL, and any ported drivers
- [ ] **Data and model files:** data manifest, anonymized sample data or the capture procedure, model artifacts, and training config. *Procedure (`data/PROTOCOL.md`) and training config (`ml/train.py`, fixed search space and seed) are in the repo; the manifest, sessions, `FREEZE.json` and the trained model come with the dataset.*
- [ ] **Demo video** (shot list in `docs/07-demo-script.md`; record after M7) showing:
  - boot and scheduler log
  - diagnostics for every verified component
  - each product class in action
  - **operation with the network disabled**
  - one failure case
- [ ] **Clean-clone test:** clone the repo into a fresh folder, then `pio run -t upload`. *Build and host tests done from a fresh clone of `main` (`docs/evidence/m8/clean-clone.log`); upload not done (board not connected). Repeat on the final commit before tagging.*
- [ ] **Q&A rehearsal:** be ready to explain the firmware, model, hardware roles, and test results. *Sheet: `docs/08-qa-rehearsal.md`; fill in the result answers after M7.*
- [ ] Tag `v1.0-submission` (only after the results are in).

---

## Risk register

| Risk | Impact | Mitigation |
|---|---|---|
| HAL tick and FreeRTOS SysTick conflict, duplicate handlers, or wrong IRQ priorities | Hard faults, firmware never starts | HAL timebase on TIM6/7, handler mapping, priority group 4, `configASSERT`. Do this in M2 before writing any drivers. |
| No HAL driver for the onboard Wi-Fi module (often an SPI RW007 whose driver is RT-Thread-specific; confirm yours) | Lose Wi-Fi integration time | Timebox to about 1 day. Fall back to presence/status in diagnostics, and get an instructor exception if it can't be driven. Wi-Fi is optional for the product decision. |
| DMA buffers placed in CCM RAM | Silent DMA failures (LCD, LED matrix, SD) | Use section attributes to keep DMA buffers in main SRAM. CCM is fine for stacks and model buffers. |
| Feature mismatch between Python and C | Good offline accuracy, wrong on-device predictions | One feature spec and the golden-vector replay test in M6 |
| Train/test leakage | Inflated accuracy, lost points | Split by session, keep held-out sessions untouched, and record system-test trials only after the model is frozen |
| USB cable constraining motion | Data unlike real use | Power bank with SD logging, used the same way for capture and use |
| Not enough time to collect about 60 instances per class | Missing required evidence | Script the capture, start M4 early, and ask a few volunteers to join sessions so the data covers more than one participant |
| AHT10 self-heating from the board | Temperature reads high | Calibrate against a reference thermometer and use AHT10 for context only |
| Missing middleware (FatFs, CMSIS-DSP) | Build failures late in the project | Add it during M3/M5, not during M6 |

---

## Final submission checklist (quantities from the handout)

- [ ] ≥3 classes (or anomaly detection with ≥20 nominal and ≥20 abnormal test windows across 2 scenarios)
- [ ] ≥30 training and ≥10 held-out test windows per class from separate sessions
- [ ] Baseline vs. trained model comparison, confusion matrix, per-class precision/recall
- [x] ≥3 independently scheduled FreeRTOS tasks with queues/semaphores/mutexes/event groups, plus the task table *(11 tasks; report section 4)*
- [x] Primary function uses ≥2 sensing modalities, ≥1 input, ≥1 local output *(IMU + light; keys; LCD, LEDs, buzzer)*
- [x] Every present component reachable in the product or diagnostic mode, with exceptions documented *(M3 inventory section 5; instructor confirmation pending)*
- [ ] ≥20 independent system trials per class
- [ ] ≥50 inference timings with median and p95, plus sampling-to-response delay
- [ ] Flash, RAM, heap, and stack high-water-mark report, plus model footprint
- [ ] ≥15 min soak test, ≥5 min offline run, and 1 controlled failure case
- [ ] At least one privacy, one safety, and one accessibility assessment; "experimental prototype" wording
- [x] ≥2 improvements backed by tests *(VSQRT features −33 %, export threshold fix, SD re-detect fix: report section 7.3; I1–I3 follow in M7)*
- [ ] Repo contents: source, `platformio.ini`, board manifest, FreeRTOSConfig, drivers, build/flash steps, license/attribution, troubleshooting notes, data manifest, model artifacts
- [ ] Demo video, including network-disabled operation
