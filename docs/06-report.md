# KeepSafe Box: Laboratory Report

BCA182 Embedded Systems Programming, Laboratory Activity No. 4: an edge AI consumer product on the RT-Thread RT-Spark (STM32F407ZGT6).

**Status of this report (2026-12-20):** sections 1–4 describe the finished design, hardware and firmware. **The dataset has not been recorded yet**, so sections 5–7 describe the procedures fixed in advance and the checks done so far, and mark every dataset, model and system-test result as **pending**. Those results are never typed in by hand: `ml/train.py` writes `docs/evidence/m5/report.md`, and `ml/analyze_tests.py` writes `docs/evidence/m7/results.md`, both from saved logs. This report then quotes them.

Every number below links to the saved log or file it comes from. A number with no log is labelled as computed or as a design target.

---

## 1. Problem and design

### 1.1 Problem and users

People keep important or sensitive things in a box at home. Examples are a student in a shared boarding house, or a household storing medicines, IDs, land titles, photos or small electronics. They have two problems:

1. They cannot tell whether someone **opened or moved** the box while they were away, or **handled it roughly**.
2. In a humid tropical climate like Iligan's, stored items degrade when the air inside the closed box stays **damp or warm** for hours.

KeepSafe Box answers both on the box itself. It has no camera, no cloud and no phone app. The owner sees what happened at the next check, for example "opened 1×, carried 0×, rough 0×, humidity high 2 h". Full concept, alternatives and risks: [01-concept.md](01-concept.md).

### 1.2 Physical design

- **Box:** a hinged-lid plastic box, about 30 × 20 × 12 cm.
- **Board placement:** the board is fixed inside the lid, components facing into the box. Opening the lid does two things at once:
  - it **rotates the board** by about 90°, which the IMU sees as a change in the gravity direction;
  - it **lets light in**, which the AP3216C sees.

  This gives two independent cues for the same decision.
- **Humidity:** the AHT20 measures the air inside the box.
- **Power:** a USB power bank in use; the USB cable only during development and data capture.

### 1.3 Classes (one prediction per 2 s window, hop 1 s)

| Class | Definition (concept 4.1) |
|---|---|
| IDLE | Box closed and resting, including normal room activity nearby |
| CARRIED | Box closed, lifted and walked with, put down gently |
| OPENED | Lid opened while the box stays on a surface |
| ROUGH | Shaking, knocking, tipping over, or a drop of 20 cm or less onto a soft surface |

Two more outputs are not classes:

- **UNCERTAIN:** confidence below 60 %. It never raises an alert.
- **SENSOR FAULT:** the window failed validation, so no prediction is made from it.

The storage warning is a **rule**, not a class: RH ≥ 70 % or T ≥ 30 °C sustained for 10 min, both configurable.

**Why a trained model:** a threshold rule fails in known cases. The light barely rises when the lid is opened in a dark room. A firm put-down looks like an impact. A box carried at an angle looks like an open lid. Sunlight leaks through the lid seam. The model combines tilt, motion rhythm and light. The baseline rule is measured on the same held-out sessions (section 6).

### 1.4 Product behaviour

| Decided state | DISARMED (owner present) | ARMED (owner away) |
|---|---|---|
| IDLE | status screen | nothing |
| CARRIED | event logged | removal alert, beeps every 2 s, logged |
| OPENED | logged, summary shown | 15 s grace for the 4-key code, then **alarm** (sound limited to 30 s), logged |
| ROUGH | "handle with care" chirp, logged | same |
| UNCERTAIN | keep the previous state | same |
| SENSOR FAULT | "SENSOR FAULT: <sensor>" on the LCD, no prediction | same, plus a fault chirp |

**Post-processing:**

- A window below 60 % confidence counts as UNCERTAIN.
- The decided state changes only when 2 of the last 3 windows agree.

**Status light:** the 19-LED matrix shows one indicator at a time. The colour says what it is about (green disarmed, yellow storage, blue armed, red intrusion, purple sensor fault), and the rhythm says how urgent it is (steady; slow blink = waiting for the owner; fast flash = act now). It follows the product mode, not each classifier window. The full legend is in the README.

**Every alert says why:** the LCD shows the state, the confidence and the sensed values behind it (lid tilt, light, motion, peak g). Every alert is also audible and visible, with the state in words (accessibility, AC12).

### 1.5 Acceptance criteria (design targets, fixed in M1)

| ID | Requirement | Target |
|---|---|---|
| AC1 | Held-out classification | macro-F1 ≥ 0.85; recall of OPENED and ROUGH ≥ 0.90 |
| AC2 | ML adds value | model macro-F1 > baseline macro-F1, same held-out sessions |
| AC3 | Product trials | ≥ 20 new trials per class; ≥ 17/20 correct (≥ 18/20 for OPENED, ROUGH) |
| AC4 | Responsiveness | event → buzzer/LCD ≤ 3 s; inference p95 ≤ 20 ms over ≥ 50 runs |
| AC5 | False alerts | ≤ 1 false OPENED/ROUGH alert in a 15 min IDLE soak |
| AC6 | Reliability | 15 min: 0 crashes or hangs, key response < 200 ms, missed IMU samples < 0.1 % |
| AC7 | Offline | ≥ 5 min with no network: classification and feedback unchanged |
| AC8 | Fault handling | invalid sensor read → SENSOR FAULT within 2 s, no prediction; no SD card does not stop the product |
| AC9 | Storage warning | raised ≤ 1 min after the condition has held for N min |
| AC10 | Explainability | every alert shows the state and the values behind it |
| AC11 | Resources | min-ever free heap ≥ 4 KB; every stack ≥ 20 % free; model fits with a wide margin |
| AC12 | Accessibility | every alert audible and visual; nothing by colour alone |

---

## 2. Verified hardware inventory

Verified on the board on 2026-11-01 by the same FreeRTOS firmware that became the product. Full table, pins and evidence: [02-hardware-inventory.md](02-hardware-inventory.md).

**Integrated self-test:** 19 checks, **17 PASS, 0 FAIL, 2 ABSENT** ([serial-m3-final.log](evidence/m3/serial-m3-final.log)). The two ABSENT items were the microSD (no card in the kit at the time) and the EEPROM (not fitted). A card was later inserted for M7: 20 re-detects in a row each read block 0 over the 4-bit bus ([sd-redetect-after-fix.log](evidence/m7/defects/sd-redetect-after-fix.log)).

| Component | Interface | Verified by | Role |
|---|---|---|---|
| ICM-20608-G IMU | I2C2, 0x68 | WHO_AM_I 0xAF; 100 samples/s, 0 errors | **Primary:** motion, impacts, lid tilt |
| AP3216C light/proximity/IR | I2C2, 0x1E | mode register read back; live readings | **Primary:** lid opening (light). **Context:** proximity |
| AHT20/AHT21 temperature/RH | bit-banged I2C PE0/PE1, 0x38 | AHT2x init 0xBE accepted, CRC-8 passes | **Context:** storage rule |
| ST7789V3 LCD 240×240 | FSMC 8-bit | RDDID 81 81 B3; by eye | **UI:** state, reason, values, diagnostics |
| 19 × WS2812 LED matrix | TIM3_CH2 PWM + DMA | DMA frames complete; by eye | **UI:** status light (colour = situation, rhythm = urgency) |
| Buzzer | TIM8_CH2N, 2.7 kHz | by ear | **UI:** alert patterns |
| 4 keys | EXTI, active-low | 253 presses + 4 long presses logged | **UI:** acknowledge, arm, code, screens, diagnostics |
| LED_R / LED_G | GPIO, active-low | by eye | **UI:** heartbeat, fault/alarm |
| RTC + 32.768 kHz LSE | on-chip | time kept across reset | **Logging:** event timestamps |
| W25Q64 SPI NOR, 8 MB | SPI2 | JEDEC EF 40 17; write test PASS | **Logging:** event ring + settings |
| microSD | SDIO 4-bit + DMA | block 0 read (M7) | **Logging:** dataset capture; the product runs without it |
| RW007 Wi-Fi | SPI2 | protocol magic reply | **Diagnostic only:** presence, then held in reset |
| CAN, RS485 transceivers | CAN1 / USART6 | electrical probes | **Diagnostic only:** presence |
| ES8388 audio codec | I2C2, 0x10 | ACK | **Diagnostic only:** presence |
| USART1 console | ST-LINK VCP, 115200 | every log | **Diagnostic:** service CLI |

The handout requires two distinct sensing modalities for the primary function. KeepSafe Box uses two, **inertial and optical**, plus environmental sensing as a third.

**Corrections to the handout and BSP found on the hardware:**

- The temperature/humidity sensor is an **AHT20/21**, not an AHT10.
- The SPI flash is a **W25Q64 (8 MB)**, not a W25Q128.
- **No EEPROM is fitted.** Its BSP pins are wired to the CAN transceiver.
- The BSP's "LED_B" is **green**.

**Proposed exception list** (to be confirmed by the instructor; inventory section 5):

| Component | Proposed status |
|---|---|
| EEPROM | absent |
| IR | not found |
| Wi-Fi | present, presence check only: the RW007 network protocol is RT-Thread-specific, and the product is offline by design |
| CAN, RS485, ES8388 | present, presence check only |
| USB OTG | not used |

**Measured sampling** (inventory section 2):

- IMU loop: 100 samples/s, period 9,998–10,001 µs, 0 overruns.
- AP3216C: 10 samples/s.
- AHT20: every 5 s.

**Self-heating:** the AHT20 inside the box rose from 30.0 to 37.0 °C and its RH fell from 76.0 to 57.5 % within about 10 min of power-on ([serial-ui.log](evidence/m3/serial-ui.log)). Self-heating makes the RH read low, which is the wrong direction for a "too humid" warning (section 8).

---

## 3. Architecture

### 3.1 System block diagram (M1)

![KeepSafe Box system block diagram](diagrams/block-diagram.svg)

### 3.2 Firmware as built (M6/M7)

![Firmware architecture: FreeRTOS tasks, shared objects, peripherals](diagrams/architecture.svg)

The diagram is drawn by [`diagrams/architecture.py`](diagrams/architecture.py) from the task creation code in `src/app/`.

**Data path:**

1. The `sensor` task reads the IMU every 10 ms and the light sensor every 100 ms.
2. It pushes each sample into a mutex-protected 200-sample window and notifies `inference` every 100 samples (1 s hop).
3. `inference` validates the window, computes 26 int16 features, runs the emlearn model, then applies the 60 % threshold and the 2-of-3 vote.
4. The result goes through `result_q` to `ui`.
5. `ui` waits on a queue set (`key_q`, `result_q`, `cmd_q`) and runs the decision logic (`src/app/product.c`, plain C with no RTOS or HAL calls, unit-tested on the host).
6. `ui` drives the LCD, the LEDs and the buzzer, and posts events to `logger`.
7. `logger` stamps each event with the RTC time, adds a CRC-16 and writes it to the SPI flash.

### 3.3 Build and configuration

| Item | Setting | File |
|---|---|---|
| Build | PlatformIO `ststm32@20.0.0`, framework `stm32cube` (STM32CubeF4 1.28.3, HAL v1.8.5), GCC 14.2.1 pinned | `platformio.ini` |
| Board | custom manifest: STM32F407ZGT6 at 168 MHz, 1 MB flash, 128 KB RAM, ST-LINK upload/debug. The 8 MHz HSE is set in the HAL config | `boards/rt_spark.json`, `include/stm32f4xx_hal_conf.h` |
| Clock | HSE 8 MHz → PLL → 168 MHz; APB1 42 MHz, APB2 84 MHz | `src/system/clock.c` |
| RTOS | FreeRTOS V11.3.2, ARM_CM4F port, heap_4 with 64 KB, 1 kHz tick, preemption + time slicing, 7 priorities | `include/FreeRTOSConfig.h`, `lib/FreeRTOS/` |
| HAL timebase | TIM6 (SysTick belongs to FreeRTOS) | `src/system/hal_timebase_tim6.c` |
| Fault hooks | stack overflow check method 2, malloc-failed hook and `configASSERT` print a message and halt; the HardFault handler prints PC, LR, PSR and the fault status registers | `src/system/` |
| Float | hard-float ABI for compile and link | `scripts/fpu.py` |
| Version | `git describe --dirty` compiled in, printed at boot and by `version` | `scripts/version.py` |

**Start-up rule found on the hardware:** from the first FreeRTOS API call until `vTaskStartScheduler()`, the port masks every interrupt that may call FreeRTOS. That includes the TIM6 HAL tick, so any HAL timeout before the scheduler starts hangs forever. All hardware initialisation therefore runs in an `init` task, which deletes itself afterwards ([02-hardware-inventory.md](02-hardware-inventory.md) section 4).

### 3.4 Interrupts

`configMAX_SYSCALL_INTERRUPT_PRIORITY` is 5. Lower numbers are more urgent.

| IRQ | Priority | Calls FreeRTOS |
|---|---|---|
| TIM5 (run-time stats counter overflow) | 4 | no (never masked) |
| EXTI keys, USART1 RX, DMA2 Stream7 (console TX), DMA1 Stream5 (WS2812), SDIO, DMA2 Stream3/6 (SD) | 6 | yes, `…FromISR` |
| TIM6 (HAL tick), SysTick, PendSV | 15 | kernel only |

---

## 4. FreeRTOS task table

Measured with `stats` on firmware `m4-capture-tools-3-g483f0e6` (clean build, placeholder model; [integration-check.log](evidence/m6/integration-check.log)). The current firmware adds only test hooks (the `trial` command, trace fields) and the SD fix. M7 test T3 measures the final build again.

| Task | Function | Prio | Stack peak / allocated (B) | Period / trigger | Communication |
|---|---|---|---|---|---|
| `sensor` | IMU 100 Hz + light 10 Hz, health, window fill | 4 | 404 / 2,044 | 10 ms, `xTaskDelayUntil` | snapshot mutex; window mutex + notification; capture stream |
| `inference` | validate, features, model, threshold, vote | 3 | 1,284 / 3,068 | notification every 100 samples; 1.5 s timeout = no data | `result_q`; `ks_status` fault bits |
| `keys` | debounce, press / long press / release | 3 | 204 / 1,020 | EXTI → notification; 20 ms debounce | `key_q` |
| `ui` | decision logic, LCD, LEDs, buzzer | 2 | 1,396 / 4,092 | queue set or 100 ms | `log_q`; `ks_status` mode bits |
| `env` | AHT20 temperature/RH | 2 | 220 / 1,532 | 5 s | snapshot mutex |
| `buzzer` | tone patterns | 2 | 152 / 636 | `buzzer_q` | — |
| `capture` | dataset streaming (M4) | 2 | 280 / 2,044 | stream buffer | console |
| `logger` | events + settings → SPI flash | 1 | 884 / 2,044 | `log_q` | SPI2 mutex |
| `cli` | service console, replay | 1 | 988 / 4,092 | console RX | `cmd_q` |
| `monitor` | live readings, stats | 1 | 504 / 2,044 | 1 s | console |
| `heartbeat` | LED_G / LED_R | 1 | 112 / 508 | 250 ms | `ks_status` |

**Resources in that run:**

| Quantity | Value | Limit |
|---|---|---|
| Lowest free stack | **56 %** (`logger`) | ≥ 20 % (AC11) |
| Min-ever free heap | **25,280 of 65,536 B** | ≥ 4 KB (AC11) |
| CPU idle | 88.6 % over 163 s | — |

**Why these priorities:**

- Sampling (4) must never be late, so it runs above everything.
- Inference (3) has a 1 s budget and needs about 0.6 ms.
- The UI tasks (2) react to people.
- Flash writes and the console (1) can wait. Sector erases run in `logger`, so they never delay sampling or inference.

**Fault handling:**

- **Sensor validation:** the M4 data-cleaning rules run on every window. A window is invalid if:
  - more than 15 ms passes between samples;
  - 50 IMU frames in a row are identical (stuck);
  - a light read fails, or the light reading is more than 300 ms old;
  - no IMU sample arrives for 1.5 s.

  An invalid window gives SENSOR FAULT and no prediction.
- **I²C errors:** each failed transfer resets the peripheral and clocks the bus free.
- **SD card:** a missing card is reported as ABSENT, and the product carries on without it.
- **Settings and events:** both are CRC-checked in flash.
- **No watchdog** (section 8).

---

## 5. Dataset collection

**Status: not recorded yet.** The procedure below was fixed before any recording ([data/PROTOCOL.md](../data/PROTOCOL.md)), and the tools are done and checked:

| Tool | Purpose |
|---|---|
| `ml/capture.py` | records one session |
| `ml/check_dataset.py` | runs the cleaning rules |
| `ml/freeze_dataset.py` | freezes the dataset with SHA-256 hashes |

The only capture so far is one bench session (`P00`, 1 trial, 1000 samples, [bench-capture-session.json](evidence/m4/bench-capture-session.json)). It was used for the parity tests and is not part of the dataset.

| Item | Procedure |
|---|---|
| Signals | IMU at 100 Hz (raw int16, ±8 g, ±1000 °/s). AP3216C at 10 Hz, forward-filled onto the IMU rows. Session header: firmware version, RTC, in-box temperature/RH |
| Trials | Board-cued (3 beeps, GO, stop beep). IDLE 10 s, CARRIED 10 s, OPENED 8 s, ROUGH 6 s. 5 variations per class (PROTOCOL section 4), including dark-room openings, tilted carries and room activity while idle |
| Windows | 2 s (200 samples), hop 1 s. The first and last 1 s of each trial are trimmed. A window never spans two trials |
| Split | **By session, fixed before recording.** Train: sessions A (bright), B (dim), C (another participant, daylight), C2 (OPENED in the dark). Test: **session D**, on a different day, with a different participant where possible, in a room or on a surface not used before |
| Minimums | ≥ 30 independent training windows and ≥ 10 independent test windows per class. The plan gives about 60 and 20 |
| Cleaning | Fixed rules, the same for every class: a dropped sample, a read error, a stuck IMU, > 5 % saturated samples, or stale light excludes the window. A trial with < 98 % of its samples is excluded whole. Removals are listed in `data/exclusions.csv` and [data/EXCLUSIONS.md](../data/EXCLUSIONS.md) |
| Freeze | `data/FREEZE.json` holds the hashes, split and rules. Training stops if anything has changed |
| Privacy | Anonymised IDs (P01, P02, …). The name-to-ID list stays on paper. Only motion and light numbers are recorded: no audio, images or names |

**Results (pending, from `ml/check_dataset.py` and `data/FREEZE.json` after the freeze):** sessions per split, independent windows per class and split, excluded windows by rule, participants, rooms and lighting conditions.

---

## 6. Model and baseline

### 6.1 Features

The input is 26 integer features per window ([03-feature-spec.md](03-feature-spec.md)):

- accelerometer magnitude: mean, std, min, max, peak-to-peak, jerk, walking-rhythm crossings;
- per-axis gravity means and std;
- gyroscope magnitude and per-axis std;
- light: mean, min, max, change;
- proximity and IR.

All arithmetic is integer, so Python (`ml/features.py`) and C (`src/model/features.c`) give **bit-identical** results:

- on the host: 801 real windows, 3000 random, 3000 synthetic and 10 edge cases ([clean-clone.log](evidence/m8/clean-clone.log), M5 README section 1);
- on the MCU: the features of a stored real window match Python's.

### 6.2 Baseline and model selection (fixed in `ml/train.py` before any data)

**Baseline:** ROUGH if `acc_mag_max > G`, else OPENED if `als_max > L`, else CARRIED if `acc_mag_std > S`, else IDLE. G, L and S are chosen on the training sessions only, by grid search over each feature's 0th to 100th percentiles in steps of 5, maximising macro-F1.

**Model candidates:** 28, all fixed in advance.

| Kind | Settings |
|---|---|
| Decision trees | depth 4, 6 or 8 × min leaf 2 or 5 × class weight none or balanced |
| Random forests | 10 or 20 trees × depth 6 or 8 × min leaf 2 or 5 × class weight none or balanced |

**Selection:**

- Each candidate is scored by leave-one-plan-session-out cross-validation on the training sessions (pooled out-of-fold macro-F1).
- The best wins. Among candidates within 0.005 of the best, the smallest (fewest nodes) is chosen.

**Held-out test:** the baseline and the model are evaluated **once** on session D, using the **C model's own predictions**. Every look at the test set is appended to `docs/evidence/m5/test-evaluations.log`.

### 6.3 Export and footprint

**Export:** emlearn 0.23.2 tree tables with int16 features, built from scikit-learn (`ml/model_export.py`). emlearn writes a scikit-learn threshold t as int(t), so a value equal to floor(t) took the wrong branch. The exporter writes floor(t) + 1. A seeded check ([check-export.log](evidence/m5/check-export.log)) shows how often the C model's class differs from scikit-learn's:

| Export | Differs from scikit-learn |
|---|---|
| emlearn as is | 1.2–2.7 % of samples |
| Fixed export | **0.0 %** |

`ml/train.py` repeats this agreement check on every window of every training run.

**Footprint and timing** were measured with the largest model the search can select (20 trees × depth 8, grown on random data) ([evidence/m5/README.md](evidence/m5/README.md)):

| Quantity | Worst-case model | Source |
|---|---|---|
| Firmware flash | 103,776 B (9.9 % of 1 MB) | [footprint-worst-case.json](evidence/m5/footprint-worst-case.json) |
| Model tables | 24,840 B (2,503 nodes) | same |
| Features, per window | median 621 µs | [bench-worst-case.log](evidence/m5/bench-worst-case.log) |
| Classifier, per window | median 46 µs | same |
| Window to decision | 668 µs per 1 s hop (0.07 % CPU) | same |

**Computed bound:** fully filled trees would need 61,360 B of tables, about 140 KB of flash in total (13.4 %).

**Golden vectors:** 90 windows streamed to the MCU through `replay` give identical features and 90/90 identical classes, for the placeholder model and for the worst-case forest. The largest probability difference is 4.9 × 10⁻⁷ (float32 rounding) ([replay-bench-worst-case.json](evidence/m6/replay-bench-worst-case.json)).

### 6.4 Results (pending)

Written by `ml/train.py` to `docs/evidence/m5/report.md` after the freeze:

- the selected model and its CV macro-F1;
- the baseline's thresholds and CV macro-F1;
- **held-out macro-F1, per-class recall and precision, and confusion matrices for the baseline and the model** (AC1, AC2);
- misclassified test windows;
- the trained model's real footprint (`ml/footprint.py --tag model`).

The firmware currently holds a **placeholder** model. It gives every class p = 0.25, so every window is UNCERTAIN and the box decides nothing on its own.

---

## 7. Test results

### 7.1 Done before the trained model

| Check | Result | Evidence |
|---|---|---|
| Clean clone of `main` (c60af9e) builds | 0 warnings. Flash **110,892 B (10.6 %)**, static RAM **96,508 B (73.6 %**, including the 64 KB FreeRTOS heap). Version `m4-capture-tools-8-gc60af9e`, not dirty | [clean-clone.log](evidence/m8/clean-clone.log) |
| Decision logic, host unit tests | **56/56 pass** | clean-clone.log |
| Feature parity, Python = C | bit-identical on 6,811 windows | clean-clone.log |
| Scheduler start-up | heap 57,064 B free at scheduler start; all tasks running; Wi-Fi held in reset | [boot-and-stats.log](evidence/m6/boot-and-stats.log) |
| M6 integration check on the board (forced classifier outputs, marked FORCED) | **20/20 checks** | [integration-check.json](evidence/m6/integration-check.json) |
| ↳ Arming with the lid closed | ARMED 30.1 s after ARMING | [integration-check.log](evidence/m6/integration-check.log) |
| ↳ OPENED while armed | ALARM 15.0 s after GRACE | same |
| ↳ CARRIED while armed | ALERT event | same |
| ↳ Service disarm | alarm stopped | same |
| Fault injection (AC8) | IMU read errors → SENSOR FAULT after 1,168 ms; stuck IMU → 1,461 ms; light errors → 282 ms. **0 predictions** from faulty windows; every fault logged and cleared | integration-check.log |
| Inference timing, placeholder (DWT, inference task) | median **608.7 µs**, p95 **613.2 µs** over 96 windows | integration-check.log |
| Pipeline response (newest sample → LED frame and LCD state rows) | median 8.46 ms, p95 8.54 ms, max 10.56 ms over 107 windows | integration-check.log |
| SD re-detect after the fix | 20/20 re-detects; console still answering | [sd-redetect-after-fix.log](evidence/m7/defects/sd-redetect-after-fix.log) |

The pipeline response covers processing only. The full event-to-feedback delay (AC4) also includes the window and the vote, up to about 2–3 s, and M7 T2 measures it with the trained model.

### 7.2 System tests (M7): pending

The plan was written before any test ([05-test-plan.md](05-test-plan.md)). The procedures, definitions and pass criteria are fixed there, and section 9 of the plan lists any deviation. `ml/system_test.py` refuses a `-dirty` or placeholder build, saves each raw console log to `docs/evidence/m7/`, and `ml/analyze_tests.py` computes every number from those logs.

| Test | What | Pass | Result |
|---|---|---|---|
| T1 | 20 board-cued trials per class, after the model is frozen, plus T1b armed (5 OPENED + 5 CARRIED) | AC3 | pending |
| T2 | inference p50/p95 over the T1 windows; GO → first correct decision + feedback time | AC4 | pending |
| T3 | heap and stack high-water marks; trained model's flash/RAM | AC11 | pending |
| T4 | 20 min IDLE soak with room activity, key checks at 5/10/15 min | AC5, AC6 | pending |
| T5 | ≥ 5 min on a power bank, no network; events read back from flash | AC7 | pending |
| T6 | 3 × 3 fault injections; SD card removed and re-inserted; restart | AC8 | pending |
| T7 | privacy, safety, accessibility checklist ([t7-checklist.md](evidence/m7/t7-checklist.md)) | AC10, AC12 | pending |
| Storage | damp sponge in the closed box | AC9 | pending |

### 7.3 Improvements backed by measurements

| # | Change | Before → after | Evidence |
|---|---|---|---|
| 1 | Feature extraction: newlib `sqrtf()` replaced by the FPU's `VSQRT` with an exact integer correction; per-sample helpers inlined | 930.6 µs → **621.4 µs** per window (−33 %), output unchanged | [bench-before-sqrt-fix.log](evidence/m5/bench-before-sqrt-fix.log), [bench-placeholder.log](evidence/m5/bench-placeholder.log) |
| 2 | Model export: integer-exact thresholds | C model ≠ scikit-learn on 1.2–2.7 % of samples → **0.0 %** | [check-export.log](evidence/m5/check-export.log) |
| 3 | `sd` re-detect: SDIO reset before every init; 4-bit switch without the unbounded SCR read in the HAL | console hung on the 2nd re-detect (8/8 halts inside `SD_FindSCR` or the `HAL_GetTick` it calls) → **20/20** re-detects | [sd-redetect-hang.md](evidence/m7/defects/sd-redetect-hang.md), sd-redetect-after-fix.log |

The test plan section 4 adds three improvements, each evaluated from the M7 logs:

- **I1:** the 2-of-3 vote against raw windows.
- **I2:** the confidence threshold.
- **I3:** the storage temperature offset from a reference thermometer.

---

## 8. Limitations

- **No dataset or trained model yet.** Until they exist, sections 5, 6.4 and 7.2 are empty, and the product decides nothing on its own. This is the main gap in this version of the submission.
- **Small, personal dataset.** At most 2–3 participants, a few rooms, and one box and one board. The held-out session tests a new day, person and room, but not a different box, lid or mounting.
- **Out of scope by design:** carrying the box with the lid open; the box in a moving vehicle. These conditions are not in the dataset, and the model's answer to them is undefined.
- **Capture versus use conditions differ.** The dataset is recorded with a USB cable attached. The product runs on a power bank. The cable is taped with slack, but it may still change how the lid moves.
- **Self-heating.**
  - The AHT20 reads 32–37 °C in a normal room, and the RH reads low (section 2), so the default "≥ 30 °C for 10 min" warning fires on a desk.
  - `storage offset` corrects the temperature, but the offset is 0 until it is measured against a reference thermometer.
  - Mitigations planned in M3 and not done: sleeping the CPU in idle (`WFI`), and dew-point–based limits.
- **LED matrix light inside the closed box.** The matrix is on the same board as the light sensor. On a desk it made no measurable difference (12.37–12.84 lx in every matrix state, [matrix-light-desk.log](evidence/m8/matrix-light-desk.log)). Light reflected inside the closed box is checked once before recording (PROTOCOL section 2, step 5).
- **Not a security or medical device.** It provides awareness and a deterrent only.
  - The 4-key code has 256 values. It is stored as a salted hash, but that does not resist guessing.
  - Pulling the power stops the box. The events logged before that stay in flash.
- **No watchdog.** A hang in a task would not reset the board. Stack-overflow and malloc-failed hooks halt with a message instead.
- **Placeholder-based measurements.** The timing in section 7.1 comes from the placeholder model. The worst-case forest adds about 46 µs per window (section 6.3), and T2/T3 re-measure with the trained model.
- **Not used:** Wi-Fi networking (presence only), USB, CAN, RS485 and audio. The product needs none of them, by design.

---

## 9. Technical references

1. PlatformIO, STM32Cube framework. https://docs.platformio.org/en/stable/frameworks/stm32cube.html
2. PlatformIO, ST STM32 platform and custom boards. https://docs.platformio.org/en/latest/platforms/ststm32.html, https://docs.platformio.org/en/latest/platforms/creating_board.html
3. STMicroelectronics. *RM0090: STM32F405/407 reference manual*; *DS8626: STM32F405xx/407xx datasheet*; *PM0214: Cortex-M4 programming manual*; *UM1725: STM32F4 HAL and LL drivers*. https://www.st.com/en/microcontrollers-microprocessors/stm32f407zg.html
4. STMicroelectronics. STM32CubeF4 1.28.3. https://github.com/STMicroelectronics/STM32CubeF4
5. FreeRTOS kernel documentation; Cortex-M interrupt priorities; stack overflow checking. https://www.freertos.org/Documentation/RTOS_book.html, https://www.freertos.org/RTOS-Cortex-M3-M4.html
6. RT-Thread RT-Spark BSP (pin and clock facts only). https://github.com/RT-Thread/rt-thread/tree/master/bsp/stm32/stm32f407-rt-spark
7. RT-Spark schematic (lab kit) and datasheets: TDK InvenSense ICM-20608-G; Dyna Image AP3216C; Aosong AHT20; Winbond W25Q64; Sitronix ST7789V.
8. SD Association. *SD Specifications Part 1: Physical Layer Simplified Specification* (ACMD6 bus width, SCR register).
9. Pedregosa et al. *Scikit-learn: Machine Learning in Python.* JMLR 12, 2011. https://scikit-learn.org/stable/
10. J. Nordby. emlearn: machine learning for microcontrollers. https://github.com/emlearn/emlearn

---

## Appendix A: Evidence index (handout "Documentation and Submission")

| Evidence asked for | Where |
|---|---|
| PlatformIO build and upload | GitHub Actions on every push and pull request ([ci.yml](../.github/workflows/ci.yml): firmware build with no warnings, host unit tests, feature and export checks); [m2/build.log](evidence/m2/build.log), [m2/upload.log](evidence/m2/upload.log), [m6/replay-bench-worst-case-build.log](evidence/m6/replay-bench-worst-case-build.log), [m8/clean-clone.log](evidence/m8/clean-clone.log) |
| FreeRTOS scheduler start-up and task diagnostics | [m2/serial-boot.log](evidence/m2/serial-boot.log), [m6/boot-and-stats.log](evidence/m6/boot-and-stats.log), [m6/integration-check.log](evidence/m6/integration-check.log) |
| Sensor and module tests | [m3/serial-m3-final.log](evidence/m3/serial-m3-final.log), [m3/serial-sensors.log](evidence/m3/serial-sensors.log), [m3/serial-ui-2.log](evidence/m3/serial-ui-2.log), [m3/serial-cli-diag.log](evidence/m3/serial-cli-diag.log) |
| On-device inference | [m5/bench-worst-case.log](evidence/m5/bench-worst-case.log), [m6/replay-bench-worst-case.json](evidence/m6/replay-bench-worst-case.json), trace lines in [m6/integration-check.log](evidence/m6/integration-check.log). With the trained model: pending (`replay --source test`, M7) |
| Model metrics | pending: `docs/evidence/m5/report.md` |
| Firmware memory use | [m5/footprint-*.json](evidence/m5/), [m8/clean-clone.log](evidence/m8/clean-clone.log), `stats` in [m6/integration-check.log](evidence/m6/integration-check.log) |
| Inference latency | [m5/bench-*.log](evidence/m5/), [m6/integration-check.log](evidence/m6/integration-check.log); M7 T2 pending |
| Offline operation | The RW007 is held in reset in every build ([m6/boot-and-stats.log](evidence/m6/boot-and-stats.log)); M7 T5 pending |

## Appendix B: Reproduce

```sh
git clone <repo> && cd <repo>
pio run -t upload                                   # firmware (board on the ST-LINK USB port)
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -r ml/requirements.txt
sh test/host/run.sh                                 # decision logic, 56 checks
.venv/bin/python ml/test_features.py                # Python = C features
.venv/bin/python ml/check_export.py                 # export threshold fix
.venv/bin/python ml/freeze_dataset.py --verify      # after the dataset is recorded and frozen
.venv/bin/python ml/train.py                        # baseline, selection, held-out test, C export
.venv/bin/python ml/replay.py --port <port> --source test
.venv/bin/python ml/analyze_tests.py                # M7 results from the saved logs
```
