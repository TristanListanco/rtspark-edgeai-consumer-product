# Demo video: script and shot list (M8)

**Target:** about 6 minutes of real board operation, with no slides. Record it **after** the trained model is flashed and the M7 tests are done.

The handout asks the video to show:

- boot and scheduler start-up;
- diagnostics for every verified component;
- each product class in action;
- operation with the network disabled;
- one failure case.

Shots 3–8 cover these. The product classes must come from the **trained model**. Never film `infer force` as if it were the model: forced windows are marked FORCED on the LCD, in the trace and in the log.

## Before recording

- [ ] Flash the committed build with the trained model. `version` must show no `-dirty` and not PLACEHOLDER. Note the version string.
- [ ] Set the clock: `rtc set YYYY-MM-DD HH:MM:SS`.
- [ ] Know the disarm code (or use `prod disarm`).
- [ ] Charge the power bank.
- [ ] Insert the microSD card.
- [ ] Put a few light items in the box.
- [ ] Do ROUGH only over a pillow or mattress, with drops of 20 cm or less.
- [ ] Choose a quiet room with steady light. Have a lamp you can switch off for the dark opening.
- [ ] Set up two views:
  - **Camera** on the box and LCD.
  - **Screen recording** of a terminal with `pio device monitor`, at a large font, with `infer trace on`.

  Put the terminal in a corner of the video (picture-in-picture). While the lid is closed, the LCD faces into the box, so the console trace shows the decisions.
- [ ] Turn the laptop's Wi-Fi off too. The board has no network anyway, but this removes any doubt.

## Shot list

| # | Time | Show | Say (short) |
|---|---|---|---|
| 1 | 0:00–0:15 | Title: "KeepSafe Box: on-device edge AI on the RT-Spark", BCA182 Lab 4, your name | One sentence of the problem: who keeps what in the box, and the two risks (opened/moved/handled roughly; damp or hot storage) |
| 2 | 0:15–0:45 | The box open, the board in the lid. Point at the IMU, light sensor, humidity sensor, LCD, LED matrix, buzzer and keys | Which sensor does what: tilt and motion (IMU), light when the lid opens (AP3216C), air inside the box (AHT20). Two modalities for one decision |
| 3 | 0:45–1:15 | Terminal: `pio run -t upload` ending in `Verified OK`. Press **RESET** with the monitor open: boot banner, `starting scheduler`, the self-test colours, the LCD splash "EXPERIMENTAL PROTOTYPE / not a security or medical device" | PlatformIO STM32Cube build, FreeRTOS scheduler start, a self-test at every boot |
| 4 | 1:15–1:45 | `stats`: the task table, stack high-water marks, heap, CPU, inference p50/p95 | 11 tasks; sampling at priority 4; heap and stack margins; inference time on the MCU |
| 5 | 1:45–2:30 | Hold **DOWN** 1.5 s: the diagnostics page (PASS/WARN/FAIL/ABSENT). Console `diag`: all checks. `live on`: cover the light sensor, tilt the board, breathe near the AHT20 and watch the numbers move. `live off`. Then `matrix demo`: the status light steps through its ten patterns, each named on the console | Every component on the board is reached here, including the diagnostics-only ones (Wi-Fi presence, CAN, RS485, audio codec); EEPROM absent |
| 6 | 2:30–4:00 | Disarmed, lid closed, trace visible. **IDLE** (hands off) → **CARRIED** (pick up, walk 5 m, set down) → **OPENED** in room light → **OPENED with the lamp off** → **ROUGH** (shake over the pillow: "handle with care" chirp). After each, open the lid and page to EVENTS, or read the trace line | For each: the class, the confidence, and the values on the LCD (tilt, light, motion, peak g). The dark opening is the case a light threshold misses |
| 7 | 4:00–4:45 | **Armed:** long-press UP, close the lid (cut the 30 s wait). Open the lid: grace ticks and countdown; enter the code: disarmed. Optional: let the alarm sound and show that it stops by itself within 30 s while the LCD stays in ALARM | Decision logic: 15 s grace, then the alarm; the alarm sound limited to 30 s; the code is stored hashed |
| 8 | 4:45–5:30 | **Offline:** unplug the USB, power from the power bank. Show a phone clock. Do one OPENED and one ROUGH (cut the waiting). Plug the USB back in: `log 10` lists those events with RTC times. Console `diag`: "Wi-Fi … (held in reset)" | Inference and feedback run on the STM32 alone; the firmware has no network stack |
| 9 | 5:30–6:00 | **Failure case:** `fault imu 3000`. Within 2 s the LCD shows "SENSOR FAULT" in red with the cause below it, the fault chirp sounds, the trace shows FAULT windows with no prediction, and it clears afterwards. Then pull the microSD card: everything keeps running; `sd` answers "no card / init failed" | Invalid sensor data never becomes a prediction; the product does not need the card |
| 10 | 6:00–6:15 | Close: the M7 numbers from `docs/evidence/m7/results.md` (per-class trials, p95 latency, soak) | Read the numbers exactly as the file gives them |

## After recording

- Check the video shows no personal data: no names on screen, no paths with a username, and no faces of volunteers.
- Keep the raw console of the session if you want it as extra evidence. It is not one of the M7 test runs, so file it under `docs/evidence/m8/`, not `m7/`.
