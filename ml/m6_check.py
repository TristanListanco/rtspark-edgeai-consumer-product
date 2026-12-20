#!/usr/bin/env python3
"""M6 integration check on the board, over the serial console.

Drives the product through the concept's decision table (docs/01-concept.md 5.1) and
the sensor-fault path, and checks what the firmware does against what it should do:

  1. decision logic   classifier outputs are forced with `infer force` (logged as
                      FORCED: this tests the logic, not the model), modes set with the
                      service console (`prod arm|disarm`); the expected events must
                      appear in order, with the concept's timings (30 s exit delay,
                      15 s grace)
  2. sensor faults    `fault imu|stuck|light`: SENSOR FAULT must appear within 2 s
                      (AC8), with no prediction from the faulty windows, and clear after
  3. records          `log`, `stats`: the events are in SPI flash, plus RTOS numbers

The keys and the real classifier are not exercised here (the model is the placeholder
until training): the keys are covered by test/host/test_product.c and by hand, the model by
ml/replay.py. Writes docs/evidence/m6/integration-check.log and .json.

Usage: .venv/bin/python ml/m6_check.py --port /dev/cu.usbmodem3103
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from footprint import clean  # noqa: E402

OUT = os.path.join(ROOT, "docs/evidence/m6")
TS = re.compile(r"\[\s*(\d+)\.(\d{3})\] (.*)")


class Board:
    def __init__(self, port, log):
        import serial
        self.ser = serial.Serial(port, 115200, timeout=0.05)
        self.log = log
        self.partial = ""
        self.lines = []      # (board_ms, text)

    def pump(self, seconds=0.0):
        end = time.monotonic() + seconds
        while True:
            data = self.ser.read(4096).decode(errors="replace")
            if data:
                self.log.write(data)
                self.partial += data.replace("\r", "")
                *done, self.partial = self.partial.split("\n")
                for ln in done:
                    m = TS.search(ln)
                    if m:
                        self.lines.append((int(m.group(1)) * 1000 + int(m.group(2)), m.group(3)))
            if time.monotonic() >= end:
                return

    def cmd(self, text, settle=0.5):
        for ch in (text + "\r").encode():
            self.ser.write(bytes([ch]))
            time.sleep(0.003)
        self.pump(settle)

    def mark(self):
        return len(self.lines)

    def find(self, pattern, since=0):
        rx = re.compile(pattern)
        for t, ln in self.lines[since:]:
            m = rx.search(ln)
            if m:
                return t, m
        return None, None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", required=True)
    args = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    log_path = os.path.join(OUT, "integration-check.log")
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})
        print(f"  {'PASS' if ok else 'FAIL'}  {name}{'  (' + detail + ')' if detail else ''}")

    with open(log_path, "w") as raw:
        b = Board(args.port, raw)
        b.cmd("")
        b.cmd("prod disarm")
        b.cmd("infer force IDLE 4")
        b.pump(5)
        b.cmd("stats reset")
        b.cmd("infer trace on")
        b.cmd("model")
        b.cmd("prod")

        print("1. decision logic (forced classifier outputs)")
        # DISARMED: CARRIED logged; ROUGH chirp + log; OPENED logged + summary
        for cls in ("CARRIED", "ROUGH", "OPENED"):
            m0 = b.mark()
            b.cmd(f"infer force {cls} 3")
            b.pump(3.5)
            t, m = b.find(rf"event: STATE .* {cls} +DISARMED", m0)
            check(f"disarmed {cls}: event logged", t is not None)
        b.cmd("infer force IDLE 40")
        b.pump(3)
        # arm: 30 s exit delay with the lid closed
        m0 = b.mark()
        b.cmd("prod arm")
        b.pump(33)
        t_arming, _ = b.find(r"event: ARMING", m0)
        t_armed, _ = b.find(r"event: ARMED ", m0)
        ok = t_arming is not None and t_armed is not None
        check("arming then armed after the 30 s exit delay", ok and 29500 <= t_armed - t_arming <= 31500,
              f"{(t_armed - t_arming) / 1000:.1f} s" if ok else "missing events")
        # ARMED + CARRIED: removal alert
        m0 = b.mark()
        b.cmd("infer force CARRIED 3")
        b.pump(3.5)
        check("armed CARRIED: removal alert", b.find(r"event: ALERT", m0)[0] is not None)
        b.cmd("infer force IDLE 3")
        b.pump(3.5)
        # ARMED + OPENED: grace 15 s, then alarm
        m0 = b.mark()
        b.cmd("infer force OPENED 3")
        b.pump(18.5)
        t_grace, _ = b.find(r"event: GRACE", m0)
        t_alarm, _ = b.find(r"event: ALARM", m0)
        ok = t_grace is not None and t_alarm is not None
        check("armed OPENED: grace period, alarm 15 s later", ok and 14500 <= t_alarm - t_grace <= 15600,
              f"{(t_alarm - t_grace) / 1000:.1f} s" if ok else "missing events")
        m0 = b.mark()
        b.cmd("prod disarm")
        b.pump(1)
        check("service disarm stops the alarm", b.find(r"event: DISARMED", m0)[0] is not None)
        b.cmd("infer force IDLE 4")
        b.pump(4.5)

        print("2. sensor faults (AC8: SENSOR FAULT within 2 s, no prediction)")
        faults = {}
        for kind, ms in (("imu", 3000), ("stuck", 3000), ("light", 3000)):
            m0 = b.mark()
            b.cmd(f"fault {kind} {ms}", settle=0.1)
            b.pump(ms / 1000 + 4)
            t_inj, mi = b.find(r"fault injection: \w+ for \d+ ms \(t=(\d+) ms\)", m0)
            t_fault, mf = b.find(r"^I,\d+,\d+,FAULT,FAULT", m0)
            t_ev, _ = b.find(r"event: FAULT ", m0)
            t_clear, _ = b.find(r"event: FAULT_CLEAR", m0)
            if t_inj is None or t_fault is None:
                check(f"fault {kind}: SENSOR FAULT", False, "no fault seen")
                continue
            inj = int(mi.group(1))
            lat = t_fault - inj
            during = [ln for t, ln in b.lines[m0:] if ln.startswith("I,") and t_fault <= t <= inj + ms]
            predicted = [ln for ln in during if ln.split(",")[3] != "FAULT"]
            faults[kind] = {"injected_ms": inj, "fault_shown_ms": t_fault, "latency_ms": lat,
                            "event_logged_ms": t_ev, "cleared_ms": t_clear, "windows_during": len(during),
                            "predictions_during": len(predicted)}
            check(f"fault {kind}: SENSOR FAULT within 2 s", 0 <= lat <= 2000, f"{lat} ms")
            check(f"fault {kind}: no prediction while the fault lasts", during and not predicted,
                  f"{len(during)} windows, {len(predicted)} predicted")
            check(f"fault {kind}: logged, and cleared afterwards", t_ev is not None and t_clear is not None)
        print("3. records")
        m0 = b.mark()
        b.cmd("infer trace off")
        b.cmd("log 30", settle=1.5)
        b.cmd("stats", settle=1.5)
        t, m = b.find(r"event log: (\d+) shown", m0)
        check("events read back from SPI flash", m is not None and int(m.group(1)) > 0,
              f"{m.group(1)} shown" if m else "")
        t, m = b.find(r"heap: free (\d+) B, min-ever free (\d+) B", m0)
        check("min-ever free heap >= 4 KB (AC11)", m is not None and int(m.group(2)) >= 4096,
              f"{m.group(2)} B" if m else "")
        lows = [int(x.group(1)) for _, ln in b.lines[m0:] for x in [re.search(r"/ \d+\s+(\d+) %", ln)] if x]
        check("every task keeps >= 20 % stack free (AC11)", lows and min(lows) >= 20, f"lowest {min(lows)} %")
        t, m = b.find(r"infer\s+last (\d+): median ([\d.]+) us, p95 ([\d.]+) us", m0)
        if m:
            check("inference p95 <= 20 ms (AC4)", float(m.group(3)) <= 20000, f"median {m.group(2)} us, "
                  f"p95 {m.group(3)} us over {m.group(1)}")

    with open(log_path) as f:
        text = clean(f.read())
    with open(log_path, "w") as f:
        f.write(text)
    passed = sum(c["pass"] for c in checks)
    summary = {"generated": dt.datetime.now().isoformat(timespec="seconds"), "checks": checks,
               "passed": passed, "total": len(checks), "faults": faults}
    with open(os.path.join(OUT, "integration-check.json"), "w") as f:
        json.dump(summary, f, indent=2)
    print(f"{passed}/{len(checks)} checks passed; log in {os.path.relpath(log_path, ROOT)}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
