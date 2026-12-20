# KeepSafe Box: System Test Plan (M7)

Written on 2026-12-20, **before any M7 test was run** and before the dataset was recorded. The procedures, outcome rules and pass criteria below are fixed now. If something has to change later, the change goes in section 9 (deviations) with its date and reason, and the tests it affects are run again from the start. Every number in the report comes from `ml/analyze_tests.py` run on the raw logs in `docs/evidence/m7/`.

Acceptance criteria AC1–AC12 are in [01-concept.md](01-concept.md) section 9. AC1 and AC2 (held-out sessions, model vs baseline) are measured in M5 and are not repeated here.

## 1. Preconditions (all tests)

| # | Condition | How it is checked |
|---|---|---|
| P1 | Dataset frozen; model trained once by `ml/train.py`; M5 report written | `ml/freeze_dataset.py --verify`; `docs/evidence/m5/test-evaluations.log` |
| P2 | Firmware under test = a committed, clean build with the trained model, and the same build for every test | `version` at the start of every log: `ml/system_test.py` will not start on a `-dirty` or placeholder build, and `ml/analyze_tests.py` reports P2 as FAIL if the runs used different builds |
| P3 | Golden-vector check passed on that build: features identical and classes ≥ 99 % equal to scikit-learn on the held-out test windows | `ml/replay.py --source test` |
| P4 | RTC set; storage limits at the defaults (RH ≥ 70 % or T ≥ 30 °C for 10 min) unless the test says otherwise | `rtc`, `storage` in the log header |
| P5 | Nothing is tuned on M7 results: model, confidence threshold (60 %), vote (2 of 3) and decision timings stay as they are | Section 9 stays empty, or lists the change and the re-runs |

**Participants and conditions for T1:** trials are new. They are recorded after the freeze, on a day with no training session, and are never added to `data/`. The participant is P02 or P03 (anonymised IDs; the name list stays on paper) or P01 in a room not used for training. Lighting for OPENED is half bright or dim, half dark. ROUGH follows the M1 safety rules (over a mattress or pillow, drops ≤ 20 cm, board secured, nothing fragile inside).

**Tools:** `ml/system_test.py <test>` runs each test and cues the participant with the board's own beeps: 3 short beeps, a long GO beep, a double STOP beep, as in the dataset capture. It saves the raw console to `docs/evidence/m7/<test>-<date>-<time>.log`, and the conditions and operator answers to a `.json` next to it. The per-window trace (`infer trace on`) is recorded throughout:

- `I,` lines: per-window output, decided state, the model's own top class, DWT cycles
- `A,` lines: response time
- `U,` lines: each sound played and each OPENED summary shown

A run on a `-dirty` build, or on a build without a trained model, is refused (P2). `--simulate` (tool check only) forces the trial's class from GO and writes to a scratch folder. `analyze_tests.py` never reports simulated runs.

## 2. Definitions used by the analysis

- **Decided state:** the `state` column of the `I,` trace line, i.e. after the 60 % confidence threshold and the 2-of-3 vote. UNCERTAIN windows do not change it.
- **Trial window W:** from the GO beep to 3 s after the STOP beep (board clock).
- **Trial outcome:** the trial's class if it was the decided state at any time in W. Otherwise, the non-IDLE state decided for the longest time in W. Otherwise IDLE. For an IDLE trial the outcome is IDLE only if no other state was decided in W. A window that is a SENSOR FAULT makes the outcome FAULT (counted as wrong and listed separately).
- **Response time:** from GO to the first `I,` line in W whose decided state is the trial's class, plus that window's `A,` response time. It includes the participant's own delay after the GO beep, so it is an upper bound on the time from the start of the event.
- **Observed response:** the events (`event:` lines) and `U,` lines between GO and the end of W.
- **False alert:** a change of the decided state to OPENED or ROUGH while the box is not being opened or handled roughly (T4 soak; IDLE trials).
- **Percentiles:** nearest rank (`ceil(p/100 × n)`-th smallest), the same rule as the firmware's `stats`.

## 3. Tests

### T1: Product trials (AC3)

| | |
|---|---|
| Condition | Product DISARMED, trained model, box closed on a surface between trials |
| Procedure | `ml/system_test.py trials --label <L> --trials 20 --participant <P> --location ... --lighting ... --surface ...` for each class. Each trial: the tool waits until the decided state is IDLE (up to 15 s; recorded if not), the board counts down, and the participant performs the action from GO until STOP. The durations are those of the dataset capture: IDLE 10 s, CARRIED 10 s, OPENED 8 s, ROUGH 6 s. The five variations of `data/PROTOCOL.md` section 4 are used four times each, in order. A trial is redone only for a procedural error (late start, wrong action, interruption). The operator decides that before the tool shows anything about the outcome. Redone attempts stay in the log and are counted |
| Expected | Outcome = the trial's class. Disarmed responses (concept 5.1): CARRIED/OPENED/ROUGH logged as a STATE event; ROUGH plays the care chirp; OPENED shows the summary; IDLE: nothing |
| Pass | ≥ 17/20 correct for IDLE and CARRIED, ≥ 18/20 for OPENED and ROUGH (AC3). Reported: confusion matrix (outcomes including FAULT), correct trials per variation, expected vs observed response per trial, trials in which another non-IDLE state was also decided, response times |

**T1b: Armed responses.** `--armed`: before each trial the tool arms the product (`prod arm`) and waits out the 30 s exit delay. 5 OPENED trials are expected to give GRACE, then ALARM 15 s later (no code is entered). 5 CARRIED trials are expected to give a removal ALERT. After each trial the tool disarms from the service console. Pass: 10/10 expected responses. They do not count towards the 20 trials per class in T1.

### T2: Latency (AC4)

| | |
|---|---|
| Condition | All windows logged in T1 and T4 with the trained model (well over 50) |
| Procedure | No extra run: `analyze_tests.py` reads the trace |
| Measured | (a) **Inference**: features + classifier, DWT cycles per window (`I,` lines): median, p95, max over every valid window. (b) **Sampling-to-response**: newest sample of the window → LED frame started and LCD state rows redrawn (`A,` lines, STATUS screen): median, p95, max. (c) **Event-to-feedback**: T1 response times for correctly detected CARRIED/OPENED/ROUGH trials, per class |
| Pass | (a) p95 ≤ 20 ms. (c) ≥ 90 % of correctly detected non-IDLE trials respond within 3 s of GO |

### T3: Memory (AC11)

| | |
|---|---|
| Procedure | `ml/footprint.py --tag model --port ...` (flash/RAM per component from the map file, model size, on-MCU timing) and `stats` at the end of T4 |
| Measured | Firmware flash and RAM; model tables; min-ever free heap; stack high-water mark per task; risks (largest stack use relative to its allocation; heap use by queues) |
| Pass | Min-ever free heap ≥ 4 KB; every task ≥ 20 % stack free |

### T4: Soak (AC5, AC6)

| | |
|---|---|
| Condition | Product DISARMED, box closed on a desk, **20 min** (≥ 15 required), normal room activity next to it (typing, walking past, putting things down), nobody touching the box |
| Procedure | `ml/system_test.py soak --minutes 20`. At minutes 5, 10 and 15 the tool asks the tester to press UP, LEFT and RIGHT once each (9 presses in all). `stats` at the start and the end |
| Measured | Crashes (a boot banner during the run); hangs (largest gap between consecutive `I,` lines); missed IMU samples (`sensors:` line in `stats`: 10 ms periods without a sample, end minus start); invalid windows by cause; false alerts; key presses logged vs asked; key handling time (the time the UI logged the key minus the key event's own time). Storage warnings are counted and reported separately: they are not OPENED/ROUGH alerts |
| Pass | 0 crashes, no gap > 2.5 s; missed IMU samples < 0.1 %; ≤ 1 false OPENED/ROUGH alert (AC5); 9/9 presses answered, each < 200 ms after the key event (AC6; the 20 ms debounce comes before the key event) |

### T5: Offline (AC7)

| | |
|---|---|
| Condition | On a power bank, USB unplugged, so there is no console and no host. The RW007 Wi-Fi module is held in reset in every build, so the product never has a network. This run is also the M6 "on battery, no network" check |
| Procedure | The RTC was set from the computer (`--set-rtc` on an earlier run) and the tester's phone clock agrees with it. Then ≥ 5 min on the power bank. The tester writes down the time, from a phone clock, of: unplugging USB; open the lid and close it; carry 10 s and put it down; knock 3 times; hold DOWN for the diagnostics page; plugging USB back in, with at least 1 min untouched at the start and the end. Then run `ml/system_test.py readlog`: it asks for those times and whether each sound and LCD text was seen, and reads `log 60` and `stats` |
| Expected | The flash log has a STATE event of the expected class within ± 10 s of each written time (writing it down and clock drift), and no SENSOR FAULT while offline. If the board restarted on the switch to the power bank, the BOOT event is reported; the run still counts if the steps came after it |
| Pass | Every step is logged and observed. Classification correctness is T1's job; here a wrong class counts as "feedback continued" but is reported |

### T6: Controlled failures (AC8)

| | |
|---|---|
| Procedure | `ml/system_test.py faults`: (a) `fault imu`, `fault stuck` and `fault light` for 3 s each, three times each; (b) the tool asks for the microSD card to be removed while running, then `sd`, 30 s of trace, card back; (c) the tool asks for the RESET button (or, if typed, a software reset with `reboot`; the method and the reset cause are logged), then waits for the boot and reads `log 5`, `prod`. A key press is asked for during (a) and (b) |
| Expected | (a) SENSOR FAULT on the LCD and in the trace, no prediction from faulty windows, cleared afterwards. (b) No change: the product never uses the card. (c) Boot to a running product; the event log continues from the last sequence number; settings kept |
| Pass | (a) all 9 injections show SENSOR FAULT within 2 s (AC8) with 0 predictions from faulty windows. (b) no faulty windows and no resets while the card is out. (c) event sequence continues. Keys answered throughout |

### T7: Privacy, safety, accessibility (AC10, AC12)

| | |
|---|---|
| Procedure | Checklist `docs/evidence/m7/t7-checklist.md`, filled in by the tester while running T1, T1b and T6. For each alert type (care chirp, removal alert, grace, alarm, sensor fault, storage warning), confirm that it is both audible and visible, and that the LCD names the state in text (not only colour) and shows the sensed values behind it (AC10). Also check: the boot splash says "experimental prototype"; alarm sound stops after 30 s; what the event log stores (`log`); what leaves the device |
| Pass | Every alert type audible + visual + text; values shown for every alert; no personal data in the log; nothing transmitted except the USB console the owner plugs in |

### Storage warning (AC9)

| | |
|---|---|
| Condition | RH ≥ 70 % for 10 min. A damp sponge in the closed box; a reference hygrometer next to the board if one is available. The board's self-heating reads above 30 °C, which would trip the temperature limit instead. Unless the temperature offset has been set from a reference (I3), the run raises the temperature limit for this test only (`--t-limit 85`, restored afterwards and recorded), so that only humidity can raise the warning |
| Procedure | `ml/system_test.py storage --minutes 30 [--t-limit 85] [--reference]` (`live on`: one environment reading per second in the log). The run must start dry: `storage` reports `ok` before the readings start (RH below 68 %, under the hysteresis band), so the rule's timer starts during the run. A run that starts in another state is invalid and is repeated |
| Measured | When the condition started, by the product's own rule (`product_on_env`: over at the first reading at or above a limit, reset only below both limits minus the 2 %RH / 0.5 °C hysteresis), the STORAGE_WARN event time and cause, and the reference readings if present |
| Pass | Warning caused by RH, ≤ 1 min after the condition has held for 10 min and not more than 2 s before (AC9) |

## 4. Improvements (M7 needs at least two, backed by test results)

| ID | Change | Evidence (fixed now) |
|---|---|---|
| I1 | **2-of-3 vote** instead of acting on each window | `analyze_tests.py` replays the decisions from the logged per-window outputs of T1 and T4 with and without the vote: false OPENED/ROUGH alerts (T4, IDLE trials), T1 correct trials, and response time. Same logs, so the difference is due to the vote alone |
| I2 | **60 % confidence threshold** (UNCERTAIN) instead of always taking the top class | Same replay, with the threshold at 0 % vs 60 % |
| I3 | **Temperature correction for self-heating** (the storage rule) | Only if a reference thermometer is available: board vs reference over 30 min before (offset 0) and after `storage offset`; false storage warnings in a T4-length run before and after |

I1 and I2 show what the existing design choices are worth. They are **not** used to retune: if they suggested a different setting, that change would be a deviation (section 9) with all affected tests run again. Any fix made because a test failed is also listed in section 9, with the failing and the passing log.

## 5. Order of work

1. P1–P3 (train, flash, replay).
2. T6 and T3 (short; they confirm the build is sound).
3. T1 (four classes) and T1b.
4. T4 soak, then T5 on battery.
5. Storage test (AC9), and I3 if a reference thermometer is available.
6. `ml/analyze_tests.py` writes `docs/evidence/m7/results.md` and `results.json`; T7 checklist completed.

## 6. Evidence

`docs/evidence/m7/`: one raw log and one `.json` of conditions per run (`<test>-<date>-<time>`), `t7-checklist.md`, and the analysis outputs. Failed and repeated runs stay in the folder and are counted in the results, not deleted.

## 9. Deviations

None so far.
