#!/usr/bin/env python3
"""M7 system tests on the board (docs/05-test-plan.md), driven over the serial console.

  trials   T1 product trials, and T1b with --armed. The board cues each trial with its
           own beeps: 3 short beeps, a long GO beep, a double STOP beep
  soak     T4: N minutes with the box untouched, key checks at 1/4, 1/2 and 3/4
  faults   T6: injected sensor faults, microSD card removed, RESET button
  readlog  T5: after the battery run, reads the flash log and takes the times the tester
           wrote down
  storage  AC9: damp-sponge storage test, environment readings once a second

Each run writes <test>-<YYYYmmdd-HHMMSS>.log to docs/evidence/m7/. The .log holds exactly
what the board sent. A .json next to it holds the conditions, the trial list and the
operator's answers. This script computes no results: ml/analyze_tests.py does, from these
files only.

A real run refuses firmware built from uncommitted code, or firmware without a trained model
(test plan P2). --simulate checks the tools before that. Trials then force the trial's
class from GO (the windows are marked forced in the trace), and the output goes to a
scratch folder, never to docs/evidence/m7. analyze_tests.py skips simulated runs.

Usage:
  .venv/bin/python ml/system_test.py --port /dev/cu.usbmodem3103 trials --label OPENED \\
      --participant P02 --location room3 --lighting dark --surface desk
  .venv/bin/python ml/system_test.py --port /dev/cu.usbmodem3103 soak --minutes 20
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EVIDENCE = os.path.join(ROOT, "docs", "evidence", "m7")
TS = re.compile(r"\[\s*(\d+)\.(\d{3})\] (.*)")
CLASSES = ("IDLE", "CARRIED", "OPENED", "ROUGH")
TRIAL_S = {"IDLE": 10, "CARRIED": 10, "OPENED": 8, "ROUGH": 6}  # as in the dataset capture
POST_S = 3.0      # the trial window ends 3 s after STOP (test plan section 2)
ARMED_ALARM_WAIT_S = 30  # armed OPENED: GRACE 15 s after the decision, then ALARM

# data/PROTOCOL.md section 4: what to do, five variations per class, used in turn
START = {
    "IDLE": "Box closed on the surface. Nobody touches it from GO to STOP.",
    "CARRIED": "Box closed, in your hands just above the surface. From GO: lift and walk until STOP, "
               "then set it down gently.",
    "OPENED": "Box closed on the surface, hand on the lid. From GO: open the lid, look inside, take out or "
              "put back items until STOP. Then close it.",
    "ROUGH": "Over a mattress or pillow, board secured, nothing fragile inside. From GO: keep doing the "
             "rough action (about once a second) until STOP.",
}
VARIATIONS = {
    "IDLE": ["nothing", "typing on the same desk", "walking past", "putting a book or cup down next to the box",
             "a door closing in the room"],
    "CARRIED": ["two hands in front", "under one arm", "one hand by your side", "faster walk",
                "turning around / up a few stairs (carefully)"],
    "OPENED": ["take an item", "put an item back", "rummage", "one hand only", "lid opened less wide"],
    "ROUGH": ["vigorous shaking", "knocking on the lid with a fist",
              "drop <= 20 cm onto a pillow/mattress, pick up, repeat", "tip it over onto the bed and back",
              "bump it against a cushion"],
}
T5_STEPS = [  # (id, instruction, class the flash log should show)
    ("open", "open the lid, look inside, close it", "OPENED"),
    ("carry", "carry the box for about 10 s and put it down", "CARRIED"),
    ("knock", "knock on the lid 3 times", "ROUGH"),
    ("diag", "hold DOWN for the diagnostics page", None),
]


class Board:
    """Serial console. A reader thread drains the port all the time, so nothing is lost
    while the tool waits at an operator prompt."""

    def __init__(self, port, log_path):
        import serial
        self.ser = serial.Serial(port, 115200, timeout=0.1)
        self.log = open(log_path, "w", buffering=1)
        self.lock = threading.Lock()
        self.lines = []        # (segment, board_ms, text); segment = boots seen so far
        self.boots = 0
        self.t_last = 0
        self.state = None      # decided state from the newest I, line
        self.running = True
        self.thread = threading.Thread(target=self._reader, daemon=True)
        self.thread.start()

    def _reader(self):
        partial = ""
        while self.running:
            try:
                data = self.ser.read(4096).decode(errors="replace")
            except Exception as e:  # port gone (USB unplugged)
                print(f"\nserial error: {e}", file=sys.stderr)
                self.running = False
                return
            if not data:
                continue
            with self.lock:
                self.log.write(data)
                partial += data.replace("\r", "")
                *done, partial = partial.split("\n")
                for ln in done:
                    m = TS.search(ln)
                    if not m:
                        continue
                    t, text = int(m.group(1)) * 1000 + int(m.group(2)), m.group(3)
                    if text.startswith("==== KeepSafe Box"):
                        self.boots += 1
                        self.state = None
                    self.lines.append((self.boots, t, text))
                    self.t_last = t
                    if text.startswith("I,"):
                        f = text.split(",")
                        if len(f) > 4:
                            self.state = f[4]

    def close(self):
        time.sleep(0.3)
        self.running = False
        self.thread.join(timeout=1)
        self.ser.close()
        self.log.close()

    def cmd(self, text, settle=0.5):
        for ch in (text + "\r").encode():
            self.ser.write(bytes([ch]))
            time.sleep(0.003)
        time.sleep(settle)

    def mark(self):
        with self.lock:
            return len(self.lines)

    def find(self, pattern, since=0):
        rx = re.compile(pattern)
        with self.lock:
            for seg, t, ln in self.lines[since:]:
                m = rx.search(ln)
                if m:
                    return t, m
        return None, None

    def wait(self, pattern, since, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            t, m = self.find(pattern, since)
            if m:
                return t, m
            time.sleep(0.05)
        return None, None

    def wait_state(self, want, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.state == want:
                return True
            time.sleep(0.1)
        return self.state == want

    def where(self):
        """Board time of the newest line, and which boot it belongs to."""
        with self.lock:
            return {"segment": self.boots, "t": self.t_last}


class Refused(Exception):
    """The run did not start: its files are removed, it is not a test run."""


def save(path, meta):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(meta, f, indent=2)
    os.replace(tmp, path)


def ask(prompt):
    try:
        return input(prompt)
    except EOFError:
        return "q"


def header(b, args, meta):
    b.cmd("", 0.3)
    b.cmd("infer trace off", 0.3)
    if args.set_rtc:
        now = dt.datetime.now()
        b.cmd(f"rtc set {now:%Y-%m-%d %H:%M:%S}", 0.5)
        meta["rtc_set_from_computer"] = now.isoformat(timespec="seconds")
    m0 = b.mark()
    b.cmd("version", 0.5)
    _, m = b.find(r"^version: firmware (\S+), model (\S+) \((.*)\), feature spec (\d+)", m0)
    if not m:
        raise Refused("no answer to `version`: is the board running the M7 firmware?")
    meta.update(firmware=m.group(1), model=m.group(2), model_description=m.group(3),
                feature_spec=int(m.group(4)))
    problems = []
    if m.group(1).endswith("-dirty"):
        problems.append("firmware built from uncommitted code (-dirty)")
    if m.group(2) != "trained":
        problems.append("no trained model (placeholder)")
    if problems and not args.simulate:
        raise Refused("refused (test plan P2): " + "; ".join(problems) +
                      ". Use --simulate to check the tools; simulated runs are not results.")
    for c, s in (("rtc", 0.4), ("prod", 0.4), ("storage", 0.4), ("stats", 1.2)):
        b.cmd(c, s)
    b.cmd("infer trace on", 0.5)


# ---- T1 / T1b ----------------------------------------------------------------------------

def run_trials(b, args, meta, path):
    label, secs = args.label, TRIAL_S[args.label]
    if args.armed and label not in ("OPENED", "CARRIED"):
        raise SystemExit("--armed trials are OPENED or CARRIED (test plan T1b)")
    meta["trials"] = []
    print(f"\n{label} trials {args.start}..{args.trials}{' (ARMED)' if args.armed else ''}, {secs} s each.")
    print("Cues: 3 short beeps, long beep = GO, double beep = STOP.")
    k = args.start
    while k <= args.trials:
        tid = f"{'A' if args.armed else ''}{label[0]}{k:02d}"
        v = (k - 1) % 5
        attempt = 1 + sum(1 for r in meta["trials"] if r["id"] == tid)
        print(f"\nTrial {tid} ({k}/{args.trials}), variation {v + 1}: {VARIATIONS[label][v]}")
        print(f"  {START[label]}")
        if ask("  Enter = start, q = stop here: ").strip().lower() == "q":
            break
        rec = {"id": tid, "label": label, "variation": v + 1, "attempt": attempt, "armed": args.armed}
        if args.simulate:
            b.cmd("infer force IDLE 3", 0.2)
        # the box at rest first: arming refuses an open lid, and a trial starts from IDLE
        rec["idle_at_start"] = b.wait_state("IDLE", 15)
        if args.armed:
            m0 = b.mark()
            b.cmd("prod arm", 0.2)
            print("  arming: 30 s exit delay, box closed and untouched...")
            t, _ = b.wait(r"event: ARMED ", m0, 40)
            rec["armed_ok"] = t is not None
            if t is None:
                print("  did not arm (see the log): recorded, trial not run")
                rec["status"] = "not-armed"
                meta["trials"].append(rec)
                save(path, meta)
                b.cmd("prod disarm", 1.0)
                continue
        if args.armed:
            if args.simulate:
                b.cmd("infer force IDLE 3", 0.2)
            rec["idle_at_start"] = b.wait_state("IDLE", 15)
        if not rec["idle_at_start"]:
            print("  note: the decided state was not IDLE before the trial (recorded)")
        m0 = b.mark()
        rec["start"] = b.where()
        b.cmd(f"trial {tid} {label} {secs}" + (" sim" if args.simulate else ""), 0.1)
        t_go, _ = b.wait(rf"^trial: {tid} {label} GO t=(\d+)", m0, 8)
        t_stop, _ = b.wait(rf"^trial: {tid} {label} STOP t=(\d+)", m0, secs + 10)
        if t_go is None or t_stop is None:
            print("  no GO/STOP from the board: is it the M7 firmware? (recorded as failed)")
            rec["status"] = "no-cue"
            meta["trials"].append(rec)
            save(path, meta)
            continue
        if args.armed and label == "OPENED":
            # GRACE 15 s, then ALARM; keep going 35 s more so the log shows the alarm
            # sound stopping by itself after 30 s (test plan T7)
            t_alarm, _ = b.wait(r"event: ALARM ", m0, ARMED_ALARM_WAIT_S)
            time.sleep(35 if t_alarm is not None else 0)
        else:
            time.sleep(POST_S)
        # Asked before anything about the outcome is shown (test plan T1: redo only for
        # a procedural error, decided blind)
        a = ask("  Was the action done as instructed? Enter = yes, r = redo (participant error): ")
        if a.strip().lower() == "r":
            rec["status"] = "redone"
            rec["reason"] = ask("  what went wrong: ").strip()
        else:
            rec["status"] = "kept"
        rec["end"] = b.where()
        meta["trials"].append(rec)
        save(path, meta)
        with b.lock:
            states = [ln.split(",")[4] for seg, t, ln in b.lines[m0:] if ln.startswith("I,")
                      and len(ln.split(",")) > 4]
        seen = []
        for s in states:
            if not seen or seen[-1] != s:
                seen.append(s)
        print(f"  {rec['status']}; decided states during the trial: {' -> '.join(seen) or '-'}")
        if args.armed:
            b.cmd("prod disarm", 1.0)
        if rec["status"] == "kept":
            k += 1
    kept = sum(1 for r in meta["trials"] if r.get("status") == "kept")
    print(f"\n{kept} trials kept, {sum(1 for r in meta['trials'] if r.get('status') == 'redone')} redone.")


# ---- T4 ------------------------------------------------------------------------------------

def run_soak(b, args, meta, path):
    total = args.minutes * 60
    marks = [total / 4, total / 2, 3 * total / 4]
    meta["minutes"] = args.minutes
    meta["key_checks"] = []
    print(f"\nSoak: {args.minutes:g} min, box closed and untouched; normal room activity around it.")
    print("At each KEY CHECK press UP, then LEFT, then RIGHT once each (the screen comes back to STATUS).")
    t0, nxt, last = time.monotonic(), 0, 0.0
    m0 = b.mark()
    while True:
        el = time.monotonic() - t0
        if el >= total or not b.running:
            break
        if nxt < len(marks) and el >= marks[nxt]:
            print(f"\a\n>>> KEY CHECK {nxt + 1}/3: press UP, then LEFT, then RIGHT now")
            meta["key_checks"].append({**b.where(), "keys": ["UP", "LEFT", "RIGHT"]})
            save(path, meta)
            nxt += 1
        if el - last >= 60:
            last = el
            with b.lock:
                rows = [ln.split(",") for seg, t, ln in b.lines[m0:] if ln.startswith("I,")]
            states = {}
            for f in rows:
                if len(f) > 4:
                    states[f[4]] = states.get(f[4], 0) + 1
            print(f"  {el / 60:4.1f} min: {len(rows)} windows, decided {states}, boots {b.boots}")
        time.sleep(0.5)
    meta["end"] = b.where()
    b.cmd("stats", 1.5)
    b.cmd("log 60", 2.0)
    b.cmd("prod", 0.5)


# ---- T6 ------------------------------------------------------------------------------------

def run_faults(b, args, meta, path):
    meta["injections"] = []
    print("\n(a) injected sensor faults: imu, stuck, light; 3 s each, three times each")
    for kind in ("imu", "stuck", "light"):
        for rep in range(3):
            rec = {"kind": kind, "rep": rep + 1, "ms": 3000, "start": b.where(), "key_asked": rep == 0}
            b.cmd(f"fault {kind} 3000", 0.1)
            if rep == 0:
                print(f"\a>>> {kind}: press UP once now, while SENSOR FAULT shows")
            time.sleep(7)
            meta["injections"].append(rec)
            save(path, meta)
            print(f"  {kind} #{rep + 1} done")
    print("\n(b) microSD card removed while the product runs")
    ask(">>> Remove the microSD card from the board, then press Enter: ")
    sd = {"removed": b.where()}
    b.cmd("sd", 1.5)
    time.sleep(8)
    print("\a>>> press UP once now")
    sd["key_asked"] = b.where()
    time.sleep(22)
    sd["end"] = b.where()
    ask(">>> Put the card back, then press Enter: ")
    b.cmd("sd", 1.5)
    meta["sd"] = sd
    save(path, meta)
    print("\n(c) restart with the RESET button")
    m0 = b.mark()
    b.cmd("log 1", 1.0)
    boots = b.boots
    meta["reset"] = {"before": b.where()}
    how = ask("\a>>> Press Enter, then the RESET button on the board within 30 s "
              "(or type s + Enter for a software reset): ").strip().lower()
    meta["reset"]["method"] = "software (reboot command)" if how == "s" else "RESET button"
    if how == "s":
        b.cmd("reboot", 0.1)
    end = time.monotonic() + 60
    while b.boots == boots and time.monotonic() < end:
        time.sleep(0.2)
    meta["reset"]["rebooted"] = b.boots > boots
    if b.boots > boots:
        time.sleep(10)  # boot, splash, self-test page
        b.cmd("", 0.3)
        b.cmd("version", 0.5)
        b.cmd("log 5", 1.0)
        b.cmd("prod", 0.5)
        b.cmd("infer trace on", 0.5)
        print(">>> press UP once now")
        meta["reset"]["key_asked"] = b.where()
        time.sleep(10)
    else:
        print("  no reboot seen")
    meta["reset"]["end"] = b.where()


# ---- T5 ------------------------------------------------------------------------------------

def hhmmss(prompt):
    while True:
        s = ask(prompt).strip()
        if not s:
            return None
        if re.fullmatch(r"\d{1,2}:\d{2}:\d{2}", s):
            return s.zfill(8)
        print("  as HH:MM:SS, or blank")


def run_readlog(b, args, meta, path):
    print("\nT5 offline run: type in what you wrote down (24 h clock, the same clock for every entry).")
    meta["unplugged"] = hhmmss("  time the USB cable was unplugged (power bank only): ")
    meta["plugged"] = hhmmss("  time the USB cable was plugged back in: ")
    meta["steps"] = []
    for sid, what, cls in T5_STEPS:
        t = hhmmss(f"  time of step '{what}' (blank if not done): ")
        obs = ask("    heard the sound and saw the LCD text you expected? y/n: ").strip().lower() == "y"
        note = ask("    note (optional): ").strip()
        meta["steps"].append({"id": sid, "what": what, "expected_class": cls, "time": t, "observed": obs,
                              "note": note})
    save(path, meta)
    b.cmd("log 60", 2.0)
    b.cmd("stats", 1.5)


# ---- AC9 -----------------------------------------------------------------------------------

def run_storage(b, args, meta, path):
    meta["minutes"] = args.minutes
    meta["reference"] = []
    if args.t_limit is not None:
        # Only humidity may trigger: the board's self-heating would trip the temperature limit
        b.cmd(f"storage limits 70 {args.t_limit:g} 10", 0.5)
        meta["t_limit_for_test"] = args.t_limit
    # the rule's timer must start during the run: wait for 'ok' (RH under the hysteresis band)
    status, end = None, time.monotonic() + 30
    while time.monotonic() < end:
        m0 = b.mark()
        b.cmd("storage", 0.5)
        _, m = b.find(r"^storage: ([^;]+);", m0)
        status = m.group(1) if m else None
        if status == "ok":
            break
        time.sleep(4.5)  # a new reading every 5 s
    meta["status_at_start"] = status
    if status != "ok":
        print(f"  the storage rule is at '{status}', not 'ok': the box is still damp or warm, so the run would be "
              "invalid (test plan AC9)")
        if ask("  continue anyway? y/N: ").strip().lower() != "y":
            if args.t_limit is not None:
                b.cmd("storage limits 70 30 10", 0.5)
            return
    b.cmd("live on", 0.5)
    print(f"\nStorage test: {args.minutes:g} min. Put the damp sponge in the box and close it now.")
    t0, nxt = time.monotonic(), 0
    while time.monotonic() - t0 < args.minutes * 60 and b.running:
        if args.reference and time.monotonic() - t0 >= nxt * 300:
            s = ask(f"  reference reading at {nxt * 5} min: 'RH T' (e.g. 72 31.5), blank to skip: ").split()
            if len(s) == 2:
                meta["reference"].append({**b.where(), "rh": float(s[0]), "t_c": float(s[1])})
                save(path, meta)
            nxt += 1
        time.sleep(0.5)
    b.cmd("live off", 1.5)
    b.cmd("storage", 0.5)
    b.cmd("log 20", 1.0)
    if args.t_limit is not None:
        b.cmd("storage limits 70 30 10", 0.5)  # back to the defaults
        b.cmd("storage", 0.5)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", required=True)
    ap.add_argument("--simulate", action="store_true", help="tool check only: never written as evidence")
    ap.add_argument("--out", help="output folder (default docs/evidence/m7; scratch with --simulate)")
    ap.add_argument("--set-rtc", action="store_true", help="set the board's RTC from this computer first")
    sub = ap.add_subparsers(dest="test", required=True)
    t = sub.add_parser("trials")
    t.add_argument("--label", required=True, choices=CLASSES)
    t.add_argument("--trials", type=int, default=20)
    t.add_argument("--start", type=int, default=1, help="continue an interrupted series from this trial")
    t.add_argument("--armed", action="store_true", help="T1b: arm before each trial")
    t.add_argument("--participant", required=True, help="anonymised ID only (P01, P02, ...)")
    t.add_argument("--location", required=True)
    t.add_argument("--lighting", required=True)
    t.add_argument("--surface", required=True)
    s = sub.add_parser("soak")
    s.add_argument("--minutes", type=float, default=20)
    sub.add_parser("faults")
    sub.add_parser("readlog")
    st = sub.add_parser("storage")
    st.add_argument("--minutes", type=float, default=30)
    st.add_argument("--reference", action="store_true", help="ask for a reference hygrometer reading every 5 min")
    st.add_argument("--t-limit", type=float, help="temperature limit for this test only (restored to 30 after)")
    args = ap.parse_args()

    if args.test == "trials" and not re.fullmatch(r"P\d{2}", args.participant):
        raise SystemExit("--participant takes an anonymised ID such as P02, never a name")
    out = os.path.abspath(args.out or (os.path.join(tempfile.gettempdir(), "keepsafe-m7-sim")
                                       if args.simulate else EVIDENCE))
    if args.simulate and out.startswith(os.path.join(ROOT, "docs")):
        raise SystemExit("--simulate never writes into docs/: pick a scratch --out")
    os.makedirs(out, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"{args.test}{'-armed' if getattr(args, 'armed', False) else ''}"
    if args.test == "trials":
        name += f"-{args.label}"
    base = os.path.join(out, f"{name}-{stamp}")
    meta = {"test": args.test, "tool": "ml/system_test.py", "started": dt.datetime.now().isoformat(timespec="seconds"),
            "simulated": args.simulate,
            "args": {k: v for k, v in vars(args).items() if k not in ("port", "out")}}
    b = Board(args.port, base + ".log")
    try:
        header(b, args, meta)
    except Refused as e:
        b.close()
        for ext in (".log", ".json"):
            if os.path.exists(base + ext):
                os.remove(base + ext)
        raise SystemExit(str(e))
    try:
        save(base + ".json", meta)
        {"trials": run_trials, "soak": run_soak, "faults": run_faults, "readlog": run_readlog,
         "storage": run_storage}[args.test](b, args, meta, base + ".json")
        b.cmd("infer trace off", 0.5)
    except KeyboardInterrupt:
        meta["interrupted"] = True
        print("\ninterrupted: what was recorded so far is kept")
    finally:
        meta["boots_during_run"] = b.boots
        meta["finished"] = dt.datetime.now().isoformat(timespec="seconds")
        save(base + ".json", meta)
        b.close()
    print(f"\nwrote {os.path.relpath(base, ROOT) if base.startswith(ROOT) else base}.log/.json"
          f"{'  (SIMULATED: tool check, not a result)' if args.simulate else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
