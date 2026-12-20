# RT-Spark Edge AI Consumer Product

BCA182 Embedded Systems Programming, Laboratory Activity No. 4 (MSU-IIT).

> **Status:** M0–M3 done. M4 capture, cleaning and freeze tooling done; dataset recording in progress ([data/PROTOCOL.md](data/PROTOCOL.md)). M5 features, baseline, training/export pipeline and on-target footprint spike done ([docs/evidence/m5/](docs/evidence/m5/README.md)); training waits for the frozen dataset. M6 product firmware done and checked on the board with the placeholder model ([docs/evidence/m6/](docs/evidence/m6/README.md)): windowing, sensor validation, inference, decision logic, LCD/LED/buzzer feedback, flash event log, golden-vector replay. M7 test plan written before any test ([docs/05-test-plan.md](docs/05-test-plan.md)), test tools ready and checked on the board in simulation; the tests themselves wait for the trained model. Concept: **KeepSafe Box** ([docs/01-concept.md](docs/01-concept.md)). FreeRTOS bring-up: [docs/02-bringup-freertos.md](docs/02-bringup-freertos.md). Verified hardware + diagnostics: [docs/02-hardware-inventory.md](docs/02-hardware-inventory.md). Features: [docs/03-feature-spec.md](docs/03-feature-spec.md). Next: record the dataset, then train.
> See [PLAN.md](PLAN.md) for milestones.

This is an original consumer product on the RT-Thread **RT-Spark (STM32F407ZGT6)** board. It reads onboard sensors, runs a trained ML model **on the microcontroller**, and responds to the user locally, with no Internet connection required.

**Stack:** PlatformIO (`ststm32@20.0.0`, GCC 14.2.1) · STM32CubeF4 1.28.3 HAL/LL · FreeRTOS V11.3.2 · scikit-learn + emlearn

## Repository layout

```
platformio.ini        PlatformIO project (env: rt_spark)
boards/rt_spark.json  Custom RT-Spark board manifest
include/              stm32f4xx_hal_conf.h, FreeRTOSConfig.h, board/app headers
lib/FreeRTOS/         FreeRTOS-Kernel V11.3.2 (vendored subset: ARM_CM4F port, heap_4)
lib/emlearn/          emlearn 0.23.2 tree runtime (vendored headers)
src/system/           Clock tree, HAL timebase (TIM6), fault handlers, RTOS hooks, syscalls
src/drivers/          I2C buses, ICM20608, AP3216C, AHT2x, ST7789 LCD, WS2812, buzzer, keys,
                      RTC, SPI2 + W25Qxx, SDIO microSD, RW007 probe (headers in include/drivers/)
src/app/              init, sensors, window, inference, product (decision logic), UI, event log,
                      replay, CLI, diagnostics, monitor, I/O probes, capture, model bench
src/model/            features (integer, = ml/features.py), classifier wrapper, generated model
scripts/              fpu.py (hard-float build), serial_capture.py (log capture + scripted CLI),
                      gen_font.py (LCD font from DejaVu Sans Mono)
ml/                   Data capture, feature extraction, training, model export, replay, board checks
test/host/            Host unit tests of hardware-independent firmware logic (sh test/host/run.sh)
data/                 Data manifest, protocol, anonymized samples
docs/                 Report, diagrams, test plan, evidence logs
```

## Build and flash

Prerequisites: VS Code with the PlatformIO IDE extension, or PlatformIO Core. The first build downloads `ststm32@20.0.0` and the toolchain automatically.

```sh
pio run                  # build
pio run -t upload        # flash via ST-LINK (SWD)
pio device monitor       # serial console, 115200 8N1 (USART1, USB-to-serial)
```

## Diagnostics and service CLI

Connect to the ST-LINK virtual COM port (115200 8N1), e.g. `pio device monitor`. On the board, hold **DOWN** for 1.5 s to see the self-test page.

| Command | Purpose |
|---|---|
| `help` | list commands |
| `version` | firmware version and model (trained or PLACEHOLDER) |
| `diag` | live self-test of every component (console + LCD page) |
| `live on` / `live off` | 1 Hz timestamped sensor readings (+ RTOS stats every 30 s) |
| `stats` / `stats reset` | FreeRTOS heap / stack / CPU table, IMU samples vs 10 ms slots (missed samples), inference and response timing (median, p95), event-log counters |
| `rtc set YYYY-MM-DD HH:MM:SS` | set the clock (kept across resets) |
| `flash test` | write/verify/erase test on the blank last flash sector |
| `calib` | IMU offsets and noise at rest |
| `model` / `model bench [n]` | classifier info; time features + classifier + baseline on a stored real window |
| `infer` / `infer trace on\|off` / `infer force <class> [n]` | inference counters; trace: one `I,...` line per window, `A,...` response time, `U,...` sounds and summaries; test hook that makes the next n windows report a class (marked FORCED everywhere) |
| `trial <id> <class> <s> [sim]` | M7 system-test cues (3 beeps, GO, STOP), driven by `ml/system_test.py` |
| `prod` / `prod arm` / `prod disarm` | product mode and state; service-console arm and disarm (logged as SERVICE) |
| `storage` / `storage limits <RH> <T> <min>` / `storage offset <C>` | storage rule state; change the limits (0 min = 10 s test) or the temperature correction; saved in flash |
| `log [n]` / `log info` | newest events read back from the SPI flash log; log counters |
| `fault imu\|stuck\|light [ms]` / `fault off` | inject read errors or a stuck IMU (test T6; refused during a capture) |
| `replay` | golden-vector mode, driven by `ml/replay.py` |
| `i2cscan`, `ioprobe`, `sd`, `beep`, `reboot` | scans, Wi-Fi/CAN/RS485 probes, SD re-detect (SDIO reset first; safe to repeat with or without a card), buzzer, reset |

Scripted evidence capture (types commands for you):

```sh
.venv/bin/python scripts/serial_capture.py --port <VCP port> --seconds 40 --out log.txt --send diag --send stats
```

## Recording the dataset

Follow [data/PROTOCOL.md](data/PROTOCOL.md). One command per session; the board beeps the countdown:

```sh
.venv/bin/python ml/capture.py --port <VCP port> --session A --label OPENED --participant P01 \
    --location bedroom --lighting bright --surface desk --trials 5
.venv/bin/python ml/dataset_status.py     # progress vs. the 30/10-window minimums
.venv/bin/python ml/check_dataset.py      # file checks + rule-based exclusions
.venv/bin/python ml/freeze_dataset.py     # once, after the last session, before training
```

## Training the model (M5)

Only after the dataset is frozen (`ml/freeze_dataset.py`):

```sh
.venv/bin/python ml/test_features.py      # Python and C features are bit-identical
.venv/bin/python ml/train.py              # baseline, model selection, held-out test, C export
pio run -t upload                         # firmware with the trained model
.venv/bin/python ml/footprint.py --tag model --port <VCP port>   # flash/RAM and timing on the MCU
```

`ml/train.py` writes `src/model/keepsafe_model.h` and `docs/evidence/m5/report.md`. It evaluates the held-out test sessions once and logs every evaluation in `docs/evidence/m5/test-evaluations.log`.

## Using the product (M6)

The LCD shows the decided state, its confidence and votes, what was sensed (lid tilt, light, motion, peak g) and why the box acted. LEFT/RIGHT page through STATUS, EVENTS, STORAGE and SENSORS. Keys (docs/01-concept.md 5.2):

| Key | Short press (released before 1.5 s) | Long press (1.5 s) |
|---|---|---|
| UP | acknowledge / mute; clears "unread" | arm: 30 s to close the lid |
| LEFT / RIGHT | previous / next screen | LEFT: calibrate the lid-tilt reference (box closed, at rest). RIGHT: set a new 4-key code (enter it twice) |
| DOWN | — | diagnostics self-test page |
| while armed | every key is a code digit (factory code UP UP DOWN DOWN until you set one) | ignored |

Events (state changes, alarms, faults, storage warnings, acks) go to the SPI flash with RTC timestamps (`log`), whether or not a microSD card is present. Check the board end to end, and the model on the MCU against Python:

```sh
sh test/host/run.sh                                               # decision logic unit tests (host)
.venv/bin/python ml/m6_check.py --port <VCP port>                 # decision table + fault injection on the board
.venv/bin/python ml/replay.py --port <VCP port> --source test     # golden vectors, after training
.venv/bin/python ml/replay.py --port <VCP port> --source bench [--worst-case]   # before training
```

## System tests (M7)

The plan, with procedures and pass criteria fixed before any test, is [docs/05-test-plan.md](docs/05-test-plan.md). The tests run on a committed build with the trained model: `ml/system_test.py` refuses anything else. Each run saves its raw console log and conditions to `docs/evidence/m7/`, and `ml/analyze_tests.py` computes every reported number from those files:

```sh
.venv/bin/python ml/system_test.py --port <VCP port> --set-rtc faults          # T6
.venv/bin/python ml/system_test.py --port <VCP port> trials --label OPENED --participant P02 \
    --location room3 --lighting dark --surface desk                             # T1, per class
.venv/bin/python ml/system_test.py --port <VCP port> trials --armed --label OPENED --trials 5 ...   # T1b
.venv/bin/python ml/system_test.py --port <VCP port> soak --minutes 20         # T4
.venv/bin/python ml/system_test.py --port <VCP port> readlog                   # T5, after the battery run
.venv/bin/python ml/system_test.py --port <VCP port> storage --t-limit 85      # AC9
.venv/bin/python ml/analyze_tests.py                                            # results.md / results.json
```

`--simulate` checks the tools before the model is trained: it forces each trial's class and writes to a scratch folder, never to the evidence.

## ML environment

```sh
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r ml/requirements.txt
```

Without `uv`: `python3.12 -m venv .venv && .venv/bin/pip install -r ml/requirements.txt`.

## Hardware

See [docs/hardware-notes.md](docs/hardware-notes.md). The verified inventory goes in `docs/02-hardware-inventory.md` once M3 is done.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Editor shows `'stm32f4xx_hal.h' file not found` | Run `pio run -t compiledb` (clangd) or let the PlatformIO extension rebuild IntelliSense |
| `ModuleNotFoundError: distutils` when importing emlearn | Install `setuptools` (already pinned in `ml/requirements.txt`) |
| clangd shows `-Wformat` warnings for `%lu` with `uint32_t` | It is analysing for the host. `.clangd` sets `--target=arm-none-eabi`; restart clangd |
| Firmware hangs in a HAL timeout at boot | Don't call HAL_Delay/HAL timeouts between the first FreeRTOS API call and `vTaskStartScheduler()` (interrupts are masked); do hardware init in a task |
| Board prints nothing on the serial port | Use the ST-LINK VCP port (`pio device list`, "STM32 STLink"), 115200 8N1. Press RESET to see the boot banner |
| `This port can only be used when the project options are configured to enable hardware floating point support` | `scripts/fpu.py` is missing from `extra_scripts` |

## License and attribution

- Project code: [MIT](LICENSE)
- STM32CubeF4 HAL/LL and CMSIS: © STMicroelectronics / Arm, under their respective licenses (BSD-3-Clause / Apache-2.0)
- FreeRTOS-Kernel V11.3.2 (`lib/FreeRTOS`, unmodified subset): MIT, © Amazon.com, Inc. See `lib/FreeRTOS/LICENSE.md`
- emlearn 0.23.2 (`lib/emlearn`, unmodified headers; the Python package generates `src/model/keepsafe_model.h`): MIT, © Jon Nordby. See `lib/emlearn/LICENSE.md`
- LCD font (`src/drivers/font8x16.c`): rendered from DejaVu Sans Mono Bold (Bitstream Vera license + public-domain DejaVu changes)
- ST7789V3 init values, FSMC timing, WS2812 timing and RW007 handshake constants follow the RT-Thread RT-Spark BSP and rw007 package (Apache-2.0), re-implemented on STM32 HAL
- Board pin and clock facts are taken from the [RT-Thread RT-Spark BSP](https://github.com/RT-Thread/rt-thread/tree/master/bsp/stm32/stm32f407-rt-spark) (Apache-2.0) for reference only. No RT-Thread code is used.
