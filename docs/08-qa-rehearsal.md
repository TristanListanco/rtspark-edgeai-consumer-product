# Q&A rehearsal (M8)

The handout says every student must be able to explain the firmware, the model, the hardware roles and the test results. These are the questions to expect, with short answers and where the proof is.

- Say each answer in your own words.
- Open the evidence file when you are asked "how do you know?"
- Answers marked **(after M7)** need the real numbers from `docs/evidence/m5/report.md` and `docs/evidence/m7/results.md`. Read them from those files; never from memory.

## Hardware roles

**Q: Which sensors decide the class, and why two?**
- The IMU sees tilt, motion and impacts. The AP3216C sees light when the lid opens.
- The board sits in the lid, so opening it both rotates the board by about 90° and lets light in. These are two independent cues.
- Either cue alone fails sometimes: light fails in a dark room, and tilt fails on a box carried at an angle.
- Proof: [01-concept.md](01-concept.md) section 4.3.

**Q: What does the humidity sensor do, and can you trust it?**
- The AHT20 feeds the storage rule. It is a rule, not the model.
- It is not trusted as-is. The board heats its own sensor: 30.0 → 37.0 °C and 76.0 → 57.5 %RH within about 10 min of power-on ([evidence/m3/serial-ui.log](evidence/m3/serial-ui.log)). That makes the RH read low.
- `storage offset` corrects the temperature, but it needs a reference thermometer. That is improvement I3.

**Q: What is on the board that you do not use?**
- **Wi-Fi (RW007):** presence check only. Its network protocol is RT-Thread-specific, and the product is offline by design.
- **CAN, RS485, ES8388 audio:** presence checks in diagnostics.
- **EEPROM:** not fitted; its BSP pins go to the CAN transceiver.
- **USB OTG:** not used.
- All of these are in the proposed exception list: [02-hardware-inventory.md](02-hardware-inventory.md) section 5.

**Q: What does the LED matrix tell me?**
- One indicator at a time. The colour says what it is about: green disarmed, yellow storage, blue armed, red someone handling the armed box, purple sensor fault.
- The rhythm says how urgent: steady = settled, slow blink = the box is waiting for you (read and press UP, or close the lid), fast flash = act now (enter the code).
- It follows the product mode, not every classifier window, so it doesn't flicker while you handle the box, and its own light can't feed back into the light sensor.
- `matrix demo` shows all ten patterns; the README has the legend.

**Q: How did you verify the inventory?**
- One integrated self-test (`diag`, or hold DOWN): 19 checks, 17 PASS, 0 FAIL, 2 ABSENT ([evidence/m3/serial-m3-final.log](evidence/m3/serial-m3-final.log)).
- I also found where the handout and BSP are wrong for this board: AHT20 not AHT10, W25Q64 not W25Q128, no EEPROM.

## Firmware and FreeRTOS

**Q: Why FreeRTOS and not a super-loop?**
- The parts have different deadlines:
  - IMU sampling: every 10 ms.
  - Inference: once a second.
  - Keys and UI: a person is waiting.
  - Flash sector erases: tens of milliseconds, and they can wait.
- Separate tasks and priorities stop the slow work (flash, LCD drawing, console) from delaying sampling.

**Q: How do you know sampling really is 100 Hz?**
- The `sensor` task uses `xTaskDelayUntil`, which wakes at absolute times, and has the highest application priority (4).
- Measured period: 9,998–10,001 µs with 0 overruns ([02-hardware-inventory.md](02-hardware-inventory.md) section 2).
- `stats` counts IMU samples against 10 ms slots of the board clock, so a stall shows up as missed samples. M7 T4 checks this.

**Q: How do the tasks communicate? Any shared globals?**

| Mechanism | Used for |
|---|---|
| Mutexes | the sensor snapshot, the sample window, the I²C/SPI buses, the console |
| Task notifications | sensor → inference every 100 samples; key EXTI → keys task |
| Queues | `key_q`, `result_q`, `cmd_q`, `log_q`, `buzzer_q`. The UI waits on all three of its input queues through a **queue set** |
| Event group | `ks_status` (fault, alarm and armed bits), read by the heartbeat LED |
| Stream buffers | the console |

Nothing is shared without one of these. See the diagram: [diagrams/architecture.svg](diagrams/architecture.svg).

**Q: Explain your interrupt priorities.**
- `configMAX_SYSCALL_INTERRUPT_PRIORITY` is 5.
- Interrupts that call FreeRTOS (keys, UART RX, the DMA completions, SDIO) are at 6 and use the `…FromISR` API.
- The run-time stats timer is at 4: it never calls FreeRTOS, so it is never masked.
- The HAL tick runs on TIM6, because FreeRTOS owns SysTick.

**Q: Why does hardware init run in a task?**
- Found on the board. From the first FreeRTOS call until the scheduler starts, the port masks interrupts at priority 5 and below, including the HAL tick, so every HAL timeout hung.
- Proof: the PC was halted in `I2C_WaitOnFlagUntilTimeout`.
- The `init` task does all the init and then deletes itself.

**Q: What happens on a stack overflow, heap exhaustion or hard fault?**
- The stack-overflow hook (check method 2), the malloc-failed hook and `configASSERT` print a message and halt.
- The HardFault handler prints PC, LR, PSR and the fault status registers.
- Measured margins: lowest free stack 56 % (`logger`); min-ever free heap 25,280 of 65,536 B ([evidence/m6/integration-check.log](evidence/m6/integration-check.log)).
- **(after M7)** T3 numbers with the trained model.

**Q: There is no watchdog. Why?**
- It is not implemented, and it is listed as a limitation.
- The way to add one: an IWDG fed by the monitor task only when every task has checked in recently, so a single hung task also resets the board.

**Q: What if a sensor fails?**
- The inference task applies the dataset-cleaning rules to every window: a gap > 15 ms, 50 identical IMU frames, a light error or stale light, or no IMU data for 1.5 s.
- An invalid window gives SENSOR FAULT and **no prediction**.
- Measured with injected faults: SENSOR FAULT after 0.3–1.5 s, 0 predictions from faulty windows ([evidence/m6/README.md](evidence/m6/README.md) section 2).
- I²C errors reset and clock the bus free.

**Q: Tell me about a bug you found.**
- **What happened:** the second `sd` re-detect hung the console.
- **Diagnosis:** I halted the core 8 times with OpenOCD. Every sample was in the HAL's `SD_FindSCR` or the `HAL_GetTick` it calls; that loop has a timeout of 0xFFFFFFFF ms.
- **Fix:** reset SDIO before every init, and switch to the 4-bit bus without the SCR read.
- **Check:** 20/20 re-detects afterwards.
- Proof: [evidence/m7/defects/sd-redetect-hang.md](evidence/m7/defects/sd-redetect-hang.md).

**Q: How are events stored?**
- 32-byte records, each with an RTC timestamp, a sequence number and a CRC-16.
- They go into a ring of 30,720 events in the top of the W25Q64.
- The `logger` task (priority 1) does the writes, so a sector erase never delays sampling.
- The microSD card is not involved, so the product runs without one.

## Model and data

**Q: What are the features, and why integers?**
- 26 features per 2 s window:
  - motion energy, impact peak, jerk and walking-rhythm crossings of the acceleration magnitude;
  - gravity direction per axis (lid tilt);
  - gyro rotation;
  - light level and change;
  - proximity and IR.
- All integer math, so Python and C give **bit-identical** values: tested on 6,811 windows ([evidence/m8/clean-clone.log](evidence/m8/clean-clone.log)).

**Q: Why a decision tree or random forest and not a neural network?**
- The input is 26 tabular features, and there are about 60 training windows per class. A network would overfit, and it would be harder to export exactly.
- Even the largest forest the search allows fits easily: 24,840 B of tables and 46 µs per window ([evidence/m5/README.md](evidence/m5/README.md)).
- Trees can also be explained: you can say which features split.

**Q: How did you avoid data leakage?**
- The split is **by session**, fixed before recording. Test session D is on a different day, with a different participant where possible, in a different room.
- Windows never span two trials.
- Model selection uses leave-one-session-out CV on the training sessions only.
- The test set is evaluated once, and every look is logged in `test-evaluations.log`.
- The model is frozen before the M7 trials, and the M7 trials are never used for training.

**Q: How do you know the MCU runs the same model you trained?**

| Check | Result |
|---|---|
| Feature parity, Python vs C | bit-identical |
| Exported C model vs scikit-learn | agrees on every sample with the threshold fix ([evidence/m5/check-export.log](evidence/m5/check-export.log)) |
| Golden-vector replay on the MCU | 90/90 identical classes; with the trained model, `replay --source test` |

`train.py` reports its test metrics from the **C model's** predictions, not scikit-learn's.

**Q: What is the baseline, and did the model beat it?**
- The baseline: ROUGH if peak acceleration > G, else OPENED if light > L, else CARRIED if motion std > S, else IDLE. G, L and S are tuned on the training sessions.
- **(after M5 training)** Read the baseline and model macro-F1 on the same test session from `docs/evidence/m5/report.md`, and say where the baseline fails (for example dark openings).

**Q: What is "confidence", and why 60 % and a 2-of-3 vote?**
- The confidence is the largest class probability from `predict_proba` of the exported model (for a forest, the average over its trees).
- Below 60 %, the window counts as UNCERTAIN and never alerts.
- The decided state changes only when 2 of the last 3 windows agree. This removes single-window glitches, at the cost of at least one more window (1 s) of delay.
- Both choices were fixed in M6. Improvements I1 and I2 measure them on the M7 logs.

**Q: What are the dataset's weaknesses?**
- Few participants, one box and one board.
- It was recorded with a USB cable attached.
- Carrying with the lid open, and the box in a vehicle, are out of scope.
- **(after recording)** Quote the window counts and exclusions from `ml/check_dataset.py`.

## Test results

**Q: How did you make sure the numbers are honest?**
- The test plan with its pass criteria was written before any test ([05-test-plan.md](05-test-plan.md)).
- `system_test.py` refuses a `-dirty` or placeholder build.
- Every run's raw log is kept, failed runs included.
- `analyze_tests.py` computes every number from those logs, and `results.md` is never edited by hand.

**Q: How fast is it?**
- **Inference:** measured with the DWT cycle counter in the inference task. With the placeholder: median 608.7 µs, p95 613.2 µs ([evidence/m6/integration-check.log](evidence/m6/integration-check.log)).
- **Pipeline response** (newest sample → LCD/LED): median 8.46 ms.
- **Event-to-feedback** also includes the 2 s window and the vote.
- **(after M7)** T2 p95 and the trial response times.

**Q: Per-class trial results? False alerts in the soak? Offline run?**
- **(after M7)** T1 table, T4 false alerts and missed samples, T5 events matched against the phone-clock times. Read them from `results.md`.

**Q: What would you improve next?**
- A watchdog.
- `WFI` in the idle task, to cut self-heating.
- Dew-point–based storage limits with a measured offset.
- More participants, and data recorded on battery.
- Optional Wi-Fi event notices: event type and time only, never raw data.

**Q: Is this a security or medical device?**
- No. It is an experimental prototype for awareness and a deterrent; the boot screen says so.
- The 4-key code has only 256 values, and pulling the power stops it.

## Live demo requests to be ready for

| Request | What to do |
|---|---|
| "Show the model running now" | `infer trace on`: one `I,…` line per second with class, confidence and probabilities |
| "Unplug it from the laptop" | Power bank; do an OPENED and a ROUGH; plug back in and run `log 10` |
| "Break a sensor" | `fault imu 3000` → SENSOR FAULT within 2 s, no prediction, clears afterwards |
| "Show memory use" | `stats` (stacks, heap, CPU, inference p50/p95) |
| "Which firmware is this?" | `version`, then compare with `git describe` |
| "Show every component" | Hold DOWN, or run `diag` |
