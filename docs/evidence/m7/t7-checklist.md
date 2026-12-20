# T7: Privacy, safety, accessibility checklist (AC10, AC12)

Filled in by the tester while running T1, T1b and T6 on the firmware under test (`version`: ____________________). Date: __________. Tester: P__.

Mark each box only after seeing or hearing the thing yourself. Write what you saw, not what should happen. A box left empty is reported as not checked.

## 1. Every alert is audible and visible, in text, with the values behind it (AC10, AC12)

For each alert, trigger it as noted, then check: the buzzer pattern is heard; the LCD names the state **in words** (not only by colour); the LCD shows the sensed values behind it; the LED pattern differs by rhythm or colour from the IDLE pattern.

| Alert | How to trigger | Heard | LCD text (write it) | Values shown (write them) | LED | ☐ |
|---|---|---|---|---|---|---|
| Rough handling (care chirp) | T1 ROUGH trial | ☐ | | | ☐ | ☐ |
| Lid opened, disarmed (summary; not an alert: concept 5.1 shows it silently) | T1 OPENED trial | n/a | | | ☐ | ☐ |
| Removal alert (armed, carried) | T1b CARRIED trial | ☐ | | | ☐ | ☐ |
| Grace period (armed, opened) | T1b OPENED trial | ☐ (ticks) | | countdown: | ☐ | ☐ |
| Alarm | T1b OPENED trial, 15 s after grace | ☐ | | | ☐ | ☐ |
| Sensor fault | T6 `fault imu` | ☐ | | fault cause: | ☐ | ☐ |
| Storage warning | storage test (AC9) | ☐ | | RH / T: | ☐ | ☐ |

- ☐ The state line is readable from 1 m away (large text, light on dark).
- ☐ Nothing above depends on colour alone. Every state has its name in text, and the LED patterns differ by rhythm as well as colour.

## 2. Safety

- ☐ The boot screen says "EXPERIMENTAL PROTOTYPE / not a security or medical device: awareness only".
- ☐ Alarm sound duration in `results.md` (T1b) is ≤ 30 s. Also by ear: the alarm sound stops by itself while the LCD and LED stay in ALARM.
- ☐ ROUGH trials: only over a mattress or pillow, drops ≤ 20 cm, board secured on foam, nothing fragile inside. Drop height checked with a ruler: ____ cm.
- ☐ The power bank was not left charging inside the closed box unattended.

## 3. Privacy

- ☐ `log 20` shows only event types, times, product mode and state, confidence, and three numbers (peak mg, lux, tilt). It holds no raw samples, names or IDs.
- ☐ The disarm code does not appear anywhere in `log`, `prod`, `storage` or `stats` output (it is stored as a salted hash).
- ☐ Nothing leaves the device except the USB console the owner plugs in. The firmware has no network stack. The RW007 Wi-Fi module is only probed for presence at boot and then held in reset: `diag` shows "(held in reset)".
- ☐ T1 participants were recorded under anonymised IDs only; the name-to-ID list is on paper, not in the repo.

Notes:
