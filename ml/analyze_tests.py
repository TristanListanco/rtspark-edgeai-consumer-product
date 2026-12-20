#!/usr/bin/env python3
"""M7 results: every number in the system-test report, computed from the raw logs.

Reads each <run>.json in docs/evidence/m7/ and the <run>.log next to it (both written by
ml/system_test.py), then writes results.md and results.json to the same folder. The
definitions are those of docs/05-test-plan.md section 2, and the pass criteria those of
section 3. Nothing is typed in by hand: change a run's files and the results change.

Simulated runs (--simulate, tool checks) are skipped unless --include-simulated is
given. Then every output is headed SIMULATED, and the outputs only belong in a scratch
folder.

Usage: .venv/bin/python ml/analyze_tests.py [--dir docs/evidence/m7] [--include-simulated]
"""
import argparse
import datetime as dt
import glob
import json
import math
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CLASSES = ("IDLE", "CARRIED", "OPENED", "ROUGH")
CPU_HZ = 168_000_000          # SYSCLK (src/system/clock.c); DWT counts core cycles
POST_MS = 3000                # trial window ends 3 s after STOP
ALARM_PATTERN_MS = 1300       # ui.c ALARM_PATTERN_MS: 4 x 250 ms beeps, 100 ms gaps
NEED_CORRECT = {"IDLE": 17, "CARRIED": 17, "OPENED": 18, "ROUGH": 18}  # of 20 (AC3)
TS = re.compile(r"\[\s*(\d+)\.(\d{3})\] (.*)")
EVENT = re.compile(r"^event: (\w+) #(\d+) (\S+) (\S+) (.*?) \| (\w+) (\S+) conf (\d+)")
LOGROW = re.compile(r"^\s+#(\d+) (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) (.*?) \| (\w+) (\S+) conf (\d+)")
KEY = re.compile(r"^key (\w+) press \(event t=(\d+)\.(\d{3}) s")


# ---- reading -------------------------------------------------------------------------------

def read_log(path):
    """Lines with a board timestamp, split into boot segments (a new one at each banner)."""
    with open(path, newline="", errors="replace") as f:
        raw = f.read().replace("\r", "").split("\n")
    segs = [[]]
    for ln in raw:
        m = TS.search(ln)
        if not m:
            continue
        t, text = int(m.group(1)) * 1000 + int(m.group(2)), m.group(3)
        if text.startswith("==== KeepSafe Box"):
            segs.append([])
        segs[-1].append((t, text))
    return segs


def parse_i(t, text):
    f = text.split(",")
    if len(f) < 17 or f[0] != "I":
        return None
    try:
        return {"t": t, "n": int(f[1]), "end": int(f[2]), "raw": f[3], "state": f[4], "votes": int(f[5]),
                "conf": int(f[6]), "p": [int(x) for x in f[7:11]], "fault": int(f[11], 16), "cycles": int(f[12]),
                "gap": int(f[13]), "stuck": int(f[14]), "sat": int(f[15]), "model": f[16],
                "rule": "rule" in f[17:], "forced": "forced" in f[17:]}
    except ValueError:
        return None


class Run:
    def __init__(self, jpath):
        with open(jpath) as f:
            self.meta = json.load(f)
        self.name = os.path.basename(jpath)[:-5]
        self.test = self.meta.get("test")
        lp = jpath[:-5] + ".log"
        self.segs = read_log(lp) if os.path.exists(lp) else [[]]
        self.windows = [[w for t, x in seg if x.startswith("I,") for w in [parse_i(t, x)] if w] for seg in self.segs]
        self.resp = [{int(f[1]): int(f[2]) for t, x in seg if x.startswith("A,") for f in [x.split(",")]
                      if len(f) >= 4 and f[3] == "STATUS"} for seg in self.segs]

    def lines(self, seg, lo=-math.inf, hi=math.inf):
        return [(t, x) for t, x in self.segs[seg] if lo <= t <= hi]


# ---- statistics ----------------------------------------------------------------------------

def pct(values, p):
    """Nearest rank: the ceil(p/100 * n)-th smallest, the firmware's rule (stats)."""
    v = sorted(values)
    if not v:
        return None
    return v[max(0, math.ceil(p / 100 * len(v)) - 1)]


def dist(values, unit=""):
    if not values:
        return {"n": 0}
    return {"n": len(values), "median": pct(values, 50), "p95": pct(values, 95), "max": max(values),
            "min": min(values), "unit": unit}


def fmt_dist(d, digits=1):
    if not d or not d.get("n"):
        return "no data"
    u = d.get("unit", "")
    return (f"median {d['median']:.{digits}f} {u}, p95 {d['p95']:.{digits}f} {u}, max {d['max']:.{digits}f} {u} "
            f"(n = {d['n']})")


# ---- decisions -----------------------------------------------------------------------------

def replay_states(windows, threshold=True, vote=True):
    """Decided state per window, recomputed from the logged per-window outputs.
    threshold=False takes the model's own top class (no UNCERTAIN); vote=False acts on
    every window. With both True this is the firmware's own rule (inference.c vote())."""
    out, hist, state = [], [], None
    for w in windows:
        if state is None:
            state = w["state"]  # start from what the board had decided
        if w["raw"] == "FAULT":
            r = "FAULT"
        elif w["forced"] or w["rule"] or threshold:
            r = w["raw"]
        else:
            r = w["model"] if w["model"] in CLASSES else "UNCERTAIN"
        if r == "FAULT":
            hist, state = [], "FAULT"
        else:
            hist = [r] + hist[:2]
            if state == "FAULT":
                state = "STARTING"
            if r in CLASSES and (not vote or hist.count(r) >= 2):
                state = r
        out.append(state)
    return out


def outcome(label, states):
    """Test plan section 2: the trial's class if it was decided at any time in the trial
    window (IDLE: only if nothing else was); else the non-IDLE state decided longest."""
    if "FAULT" in states:
        return "FAULT"
    decided = [s for s in states if s in CLASSES]
    others = [s for s in decided if s != "IDLE"]
    if label == "IDLE":
        if not others:
            return "IDLE"
    elif label in decided:
        return label
    if others:
        return max(set(others), key=lambda s: (others.count(s), -others.index(s)))
    return "IDLE"


# ---- T1 ------------------------------------------------------------------------------------

def find_trial(run, rec):
    """GO and STOP of one attempt: the cue lines of this trial id between the tool's
    start and end marks for it."""
    seg = rec["start"]["segment"]
    if rec.get("end", {}).get("segment", seg) != seg:
        return None
    lo, hi = rec["start"]["t"], rec.get("end", {}).get("t", math.inf)
    go = stop = None
    for t, x in run.lines(seg, lo, hi + 1000):
        m = re.match(rf"trial: {re.escape(rec['id'])} (\w+) (GO|STOP) t=(\d+)", x)
        if m and m.group(2) == "GO" and go is None:
            go = int(m.group(3))
        elif m and m.group(2) == "STOP" and go is not None and stop is None:
            stop = int(m.group(3))
    return (seg, go, stop) if go is not None and stop is not None else None


def observed(run, seg, lo, hi):
    ev = [(t, m.group(1), m.group(5)) for t, x in run.lines(seg, lo, hi) for m in [EVENT.match(x)] if m]
    snd = [(t, x.split(",", 2)[2]) for t, x in run.lines(seg, lo, hi) if x.startswith("U,sound,")]
    summ = any(x == "U,summary" for t, x in run.lines(seg, lo, hi))
    return ev, snd, summ


def expected_ok(label, armed, ev, snd, summ):
    states = [w.split()[0] for t, k, w in ev if k == "STATE"]
    sounds = [s for t, s in snd]
    if armed and label == "OPENED":
        g = [t for t, k, w in ev if k == "GRACE"]
        a = [t for t, k, w in ev if k == "ALARM"]
        return bool(g and a and 14000 <= a[0] - g[0] <= 16500 and "ALARM" in sounds)
    if armed and label == "CARRIED":
        return any(k == "ALERT" for t, k, w in ev) and "ALERT" in sounds
    if label == "IDLE":
        return not [s for s in states if s != "IDLE"] and not sounds
    ok = label in states
    if label == "OPENED":
        ok = ok and summ
    if label == "ROUGH":
        ok = ok and "CARE" in sounds
    return ok


EXPECTED_TEXT = {
    (False, "IDLE"): "nothing logged, no sound",
    (False, "CARRIED"): "STATE CARRIED logged",
    (False, "OPENED"): "STATE OPENED logged, summary shown",
    (False, "ROUGH"): "STATE ROUGH logged, care chirp",
    (True, "OPENED"): "GRACE, then ALARM 15 s later with the alarm sound",
    (True, "CARRIED"): "removal ALERT with the alert sound",
}


def trial_rows(runs, variant=None):
    """One row per kept trial. variant = (threshold, vote) recomputes the decided states."""
    rows = []
    for run in runs:
        if run.test != "trials":
            continue
        states_by_seg = None
        if variant:
            states_by_seg = [replay_states(ws, *variant) for ws in run.windows]
        for rec in run.meta.get("trials", []):
            if rec.get("status") != "kept":
                continue
            found = find_trial(run, rec)
            label, armed = rec["label"], bool(rec.get("armed"))
            row = {"run": run.name, "id": rec["id"], "label": label, "variation": rec["variation"], "armed": armed,
                   "idle_at_start": rec.get("idle_at_start")}
            if not found:
                row.update(outcome="NO CUE", correct=False)
                rows.append(row)
                continue
            seg, go, stop = found
            ws = run.windows[seg]
            states = states_by_seg[seg] if variant else [w["state"] for w in ws]
            inw = [(w, s) for w, s in zip(ws, states) if go <= w["end"] <= stop + POST_MS]
            oc = outcome(label, [s for w, s in inw])
            row.update(go=go, stop=stop, windows=len(inw), outcome=oc, correct=oc == label,
                       other_states=sorted({s for w, s in inw if s in CLASSES and s not in ("IDLE", label)}),
                       forced=any(w["forced"] for w, s in inw))
            first = next((w for w, s in inw if s == label), None)
            if first is not None and label != "IDLE":
                us = run.resp[seg].get(first["n"])
                row["response_ms"] = first["end"] - go + (us / 1000 if us is not None else 0)
            if not variant:
                # armed: until the tool stopped watching (it disarms after that)
                hi = rec.get("end", {}).get("t", stop + POST_MS) if armed else stop + POST_MS
                ev, snd, summ = observed(run, seg, go, hi)
                alarm = [t for t, sname in snd if sname == "ALARM"]
                if alarm:
                    row["alarm_sound_s"] = (alarm[-1] - alarm[0] + ALARM_PATTERN_MS) / 1000
                row["observed"] = "; ".join([f"{k} {w}".strip() for t, k, w in ev] +
                                            [f"sound {s}" for t, s in snd] + (["summary"] if summ else [])) or "-"
                row["expected"] = EXPECTED_TEXT.get((armed, label), "?")
                row["response_ok"] = expected_ok(label, armed, ev, snd, summ)
            rows.append(row)
    return rows


def t1_summary(rows):
    out = {}
    disarmed = [r for r in rows if not r["armed"]]
    cols = list(CLASSES) + ["FAULT", "NO CUE"]
    out["confusion"] = {lab: {c: sum(1 for r in disarmed if r["label"] == lab and r["outcome"] == c) for c in cols}
                        for lab in CLASSES}
    out["per_class"] = {}
    for lab in CLASSES:
        rs = [r for r in disarmed if r["label"] == lab]
        n, ok = len(rs), sum(r["correct"] for r in rs)
        need = NEED_CORRECT[lab]
        out["per_class"][lab] = {
            "trials": n, "correct": ok, "needed_of_20": need,
            "pass": n >= 20 and ok / n >= need / 20 if n else None,
            "by_variation": {v: [sum(r["correct"] for r in rs if r["variation"] == v),
                                 sum(1 for r in rs if r["variation"] == v)] for v in range(1, 6)},
            "response_as_expected": sum(1 for r in rs if r.get("response_ok")),
            "with_other_state": sum(1 for r in rs if r.get("other_states")),
            "not_idle_at_start": sum(1 for r in rs if r.get("idle_at_start") is False),
        }
    armed = [r for r in rows if r["armed"]]
    alarm_s = [r["alarm_sound_s"] for r in armed if "alarm_sound_s" in r]
    out["armed"] = {"trials": len(armed), "as_expected": sum(1 for r in armed if r.get("response_ok")),
                    "pass": (len(armed) >= 10 and all(r.get("response_ok") for r in armed)) if armed else None,
                    "alarm_sound_s": alarm_s,
                    "alarm_limit_pass": all(x <= 30.05 for x in alarm_s) if alarm_s else None}
    resp = {lab: [r["response_ms"] for r in disarmed if r["label"] == lab and r["correct"] and "response_ms" in r]
            for lab in CLASSES if lab != "IDLE"}
    out["event_to_feedback"] = {lab: dist(v, "ms") for lab, v in resp.items()}
    allr = [x for v in resp.values() for x in v]
    out["within_3s"] = [sum(1 for x in allr if x <= 3000), len(allr)]
    return out


# ---- T2 / T3 / T4 --------------------------------------------------------------------------

def t2(runs):
    cyc, resp = [], []
    for run in runs:
        if run.test not in ("trials", "soak"):
            continue
        for seg, ws in enumerate(run.windows):
            cyc += [w["cycles"] / (CPU_HZ / 1e6) for w in ws if w["raw"] != "FAULT" and not w["forced"]]
            resp += [us / 1000 for us in run.resp[seg].values()]
    return {"inference_us": dist(cyc, "us"), "response_ms": dist(resp, "ms"),
            "pass": (pct(cyc, 95) <= 20000) if cyc else None}


def stats_block(run, seg):
    """The last `stats` output in a segment: heap and per-task stack rows."""
    heap, tasks = None, {}
    for t, x in run.segs[seg]:
        m = re.search(r"heap: free (\d+) B, min-ever free (\d+) B, total (\d+) B; uptime (\d+) s", x)
        if m:
            heap, tasks = {"free": int(m.group(1)), "min_ever_free": int(m.group(2)), "total": int(m.group(3)),
                           "uptime_s": int(m.group(4))}, {}
        m = re.match(r"^\s+(\S+)\s+[A-Z]\s+(\d+)\s+(\d+) / (\d+)\s+(\d+) %", x)
        if m and heap is not None:
            tasks[m.group(1)] = {"prio": int(m.group(2)), "peak": int(m.group(3)), "alloc": int(m.group(4)),
                                 "free_pct": int(m.group(5))}
    return heap, tasks


def t3(runs):
    out = {}
    soaks = [r for r in runs if r.test == "soak"]
    if soaks:
        run = soaks[-1]
        heap, tasks = stats_block(run, len(run.segs) - 1)
        out.update(source=run.name, heap=heap, tasks=tasks)
        if heap and tasks:
            low = min(tasks.items(), key=lambda kv: kv[1]["free_pct"])
            out["lowest_stack"] = {"task": low[0], **low[1]}
            out["pass"] = heap["min_ever_free"] >= 4096 and low[1]["free_pct"] >= 20
    fp = os.path.join(ROOT, "docs/evidence/m5/footprint-model.json")
    if os.path.exists(fp):
        with open(fp) as f:
            d = json.load(f)
        b = d.get("build", {})
        out["footprint"] = {"source": "docs/evidence/m5/footprint-model.json", "flash_used": b.get("flash_used"),
                            "flash_total": b.get("flash_total"), "ram_used_static": b.get("ram_used_static"),
                            "ram_total": b.get("ram_total"), "model": d.get("model")}
    return out


def transitions(states, into=("OPENED", "ROUGH")):
    n, prev = 0, None
    for s in states:
        if s != prev and s in into and prev is not None:
            n += 1
        prev = s
    return n


def key_checks(run, checks, window_ms=60000):
    rows = []
    for c in checks:
        seg, t0 = c["segment"], c["t"]
        presses = [(t, m.group(1), int(m.group(2)) * 1000 + int(m.group(3)))
                   for t, x in run.lines(seg, t0, t0 + window_ms) for m in [KEY.match(x)] if m]
        for k in c["keys"]:
            hit = next(((t, ev) for t, name, ev in presses if name == k), None)
            rows.append({"key": k, "asked_t": t0, "answered": hit is not None,
                         "handling_ms": (hit[0] - hit[1]) if hit else None})
    return rows


def t4(runs):
    out = []
    for run in runs:
        if run.test != "soak":
            continue
        seg0 = run.segs[0]
        ws = [w for seg in run.windows for w in seg]
        first_i = next((t for t, x in seg0 if x.startswith("I,")), None)
        last_i = next((t for t, x in reversed(seg0) if x.startswith("I,")), None)
        gaps = [b["t"] - a["t"] for a, b in zip(run.windows[0], run.windows[0][1:])]
        sens = [(int(m.group(1)), int(m.group(2))) for seg in run.segs for t, x in seg
                for m in [re.search(r"sensors: imu (\d+) samples in (\d+) periods", x)] if m]
        missed = None
        if len(sens) >= 2 and len(run.segs) == 1:
            ds, dp = sens[-1][0] - sens[0][0], sens[-1][1] - sens[0][1]
            missed = {"samples": ds, "periods": dp, "missed": dp - ds, "pct": 100 * (dp - ds) / dp if dp else None}
        faults = {"gap": 0, "stuck": 0, "light": 0, "nodata": 0}
        for w in ws:
            for bit, name in ((1, "gap"), (2, "stuck"), (4, "light"), (8, "nodata")):
                if w["raw"] == "FAULT" and w["fault"] & bit:
                    faults[name] += 1
        states = [w["state"] for w in ws]
        evs = [m.group(1) for seg in run.segs for t, x in seg for m in [EVENT.match(x)] if m]
        keys = key_checks(run, run.meta.get("key_checks", []))
        dur = (last_i - first_i) / 60000 if first_i is not None and last_i is not None else 0
        r = {"run": run.name, "minutes": dur, "crashes": len(run.segs) - 1,
             "max_window_gap_ms": max(gaps) if gaps else None, "windows": len(ws), "invalid_windows": faults,
             "imu": missed, "false_alerts": transitions(states),
             "state_counts": {s: states.count(s) for s in sorted(set(states))},
             "storage_warnings": evs.count("STORAGE_WARN"), "keys": keys,
             "forced": any(w["forced"] for w in ws)}
        r["pass"] = {
            "AC6_no_crash_or_hang": r["crashes"] == 0 and (r["max_window_gap_ms"] or 1e9) <= 2500 and dur >= 15,
            "AC6_missed_imu": missed is not None and missed["pct"] is not None and missed["pct"] < 0.1,
            "AC6_keys": len(keys) == 9 and all(k["answered"] and k["handling_ms"] < 200 for k in keys),
            "AC5_false_alerts": r["false_alerts"] <= 1,
        }
        out.append(r)
    return out


# ---- T5 / T6 / AC9 -------------------------------------------------------------------------

def secs_of_day(hms):
    h, m, s = (int(x) for x in hms.split(":"))
    return h * 3600 + m * 60 + s


def t5(runs):
    out = []
    for run in runs:
        if run.test != "readlog":
            continue
        meta = run.meta
        rows = [(int(m.group(1)), m.group(3), m.group(4)) for seg in run.segs for t, x in seg
                for m in [LOGROW.match(x)] if m]
        state_rows = [(seq, hms, w.split()[0]) for seq, hms, w in rows
                      if re.fullmatch(r"(IDLE|CARRIED|OPENED|ROUGH) \w+", w)]
        lo = secs_of_day(meta["unplugged"]) if meta.get("unplugged") else None
        hi = secs_of_day(meta["plugged"]) if meta.get("plugged") else None
        steps = []
        for st in meta.get("steps", []):
            r = {"step": st["id"], "time": st["time"], "observed": st["observed"], "expected_class": st["expected_class"]}
            if st["expected_class"] and st["time"]:
                ts = secs_of_day(st["time"])
                hit = [(seq, hms) for seq, hms, c in state_rows
                       if c == st["expected_class"] and abs(secs_of_day(hms) - ts) <= 10]
                r["logged"] = [f"#{seq} {hms}" for seq, hms in hit]
                r["other_classes_near"] = sorted({c for seq, hms, c in state_rows
                                                  if abs(secs_of_day(hms) - ts) <= 10 and c not in ("IDLE",
                                                                                                    st["expected_class"])})
            steps.append(r)
        inside = [(seq, hms, w) for seq, hms, w in rows if lo is not None and hi is not None
                  and lo <= secs_of_day(hms) <= hi]
        r = {"run": run.name, "minutes_offline": (hi - lo) / 60 if lo is not None and hi is not None else None,
             "steps": steps, "events_offline": len(inside),
             "faults_offline": sum(1 for s, h, w in inside if w.startswith("SENSOR FAULT")),
             "boots_offline": sum(1 for s, h, w in inside if w.startswith("BOOT"))}
        need = [s for s in steps if s["expected_class"]]
        r["pass"] = (r["minutes_offline"] or 0) >= 5 and all(s["observed"] for s in steps) and \
            all(s.get("logged") for s in need) and r["faults_offline"] == 0
        out.append(r)
    return out


def t6(runs):
    out = []
    for run in runs:
        if run.test != "faults":
            continue
        meta, inj_rows = run.meta, []
        for rec in meta.get("injections", []):
            seg, t0 = rec["start"]["segment"], rec["start"]["t"]
            lines = run.lines(seg, t0, t0 + 12000)
            mi = next((m for t, x in lines for m in [re.search(r"fault injection: (\w+) for (\d+) ms \(t=(\d+) ms\)", x)]
                       if m), None)
            if not mi:
                inj_rows.append({"kind": rec["kind"], "rep": rec["rep"], "injected": False})
                continue
            inj, ms = int(mi.group(3)), int(mi.group(2))
            ws = [w for w in run.windows[seg] if inj <= w["t"] <= inj + ms + 5000]
            t_fault = next((w["t"] for w in ws if w["raw"] == "FAULT"), None)
            during = [w for w in ws if t_fault is not None and t_fault <= w["t"] <= inj + ms]
            evs = [(t, m.group(1)) for t, x in run.lines(seg, inj, inj + ms + 6000) for m in [EVENT.match(x)] if m]
            keys = key_checks(run, [{"segment": seg, "t": inj, "keys": ["UP"]}], ms + 4000) if rec["key_asked"] else []
            inj_rows.append({"kind": rec["kind"], "rep": rec["rep"], "injected": True,
                             "latency_ms": t_fault - inj if t_fault is not None else None,
                             "windows_during": len(during),
                             "predictions_during": sum(1 for w in during if w["raw"] != "FAULT"),
                             "logged": any(k == "FAULT" for t, k in evs),
                             "cleared": any(k == "FAULT_CLEAR" for t, k in evs),
                             "key": keys[0] if keys else None})
        sd = meta.get("sd")
        sd_r = None
        if sd:
            seg = sd["removed"]["segment"]
            lines = run.lines(seg, sd["removed"]["t"], sd["end"]["t"])
            ws = [w for w in run.windows[seg] if sd["removed"]["t"] <= w["t"] <= sd["end"]["t"]]
            reply = next((x for t, x in lines if x.startswith("sd:")), None)
            k = key_checks(run, [{"segment": seg, "t": sd["key_asked"]["t"], "keys": ["UP"]}], 25000)
            sd_r = {"sd_reply": reply, "windows": len(ws), "faulty_windows": sum(1 for w in ws if w["raw"] == "FAULT"),
                    "reboots": sd["end"]["segment"] - seg, "key": k[0] if k else None,
                    "pass": bool(ws) and not any(w["raw"] == "FAULT" for w in ws) and sd["end"]["segment"] == seg}
        rs = meta.get("reset")
        rs_r = None
        if rs:
            before = rs["before"]["segment"]
            seqs = [int(m.group(2)) for t, x in run.segs[before] for m in [EVENT.match(x)] if m] + \
                   [int(m.group(1)) for t, x in run.segs[before] for m in [LOGROW.match(x)] if m]
            after = before + 1 if len(run.segs) > before + 1 else None
            newest = cause = None
            if after is not None:
                newest = next((int(m.group(1)) for t, x in run.segs[after]
                               for m in [re.search(r"event log: .*newest #(\d+)", x)] if m), None)
                cause = next((x for t, x in run.segs[after] if x.startswith("reset cause")), None)
            k = key_checks(run, [{"segment": rs["key_asked"]["segment"], "t": rs["key_asked"]["t"], "keys": ["UP"]}],
                           10000) if rs.get("key_asked") else []
            rs_r = {"rebooted": rs.get("rebooted"), "reset_cause": cause, "newest_before": max(seqs) if seqs else None,
                    "newest_after_boot": newest, "key": k[0] if k else None}
            rs_r["pass"] = bool(rs.get("rebooted")) and newest is not None and seqs and newest >= max(seqs) and \
                bool(k and k[0]["answered"])
        ok_inj = [r for r in inj_rows if r.get("injected")]
        out.append({"run": run.name, "injections": inj_rows, "sd": sd_r, "reset": rs_r,
                    "pass_injections": len(ok_inj) == 9 and all(
                        r["latency_ms"] is not None and 0 <= r["latency_ms"] <= 2000 and r["predictions_during"] == 0
                        and r["logged"] and r["cleared"] for r in ok_inj)})
    return out


def storage(runs):
    out = []
    for run in runs:
        if run.test != "storage":
            continue
        seg = 0
        limits, offset, status = None, 0.0, None
        for t, x in run.segs[seg]:  # the settings and rule state when the readings start
            if re.match(r"^env\s", x):
                break
            m = re.search(r"^storage: ([^;]+);.*\(offset (-?\d+)\).*limits RH >= ([\d.]+) % or T >= ([\d.]+) C "
                          r"for (\d+) s", x)
            if m:
                status = m.group(1)
                offset = int(m.group(2)) / 100  # printed in hundredths of a degree
                limits = (float(m.group(3)), float(m.group(4)), int(m.group(5)))
        # live prints the newest reading once a second: time it by when it was taken
        # (line time - age) and count each sample (n) once
        env, seen = [], set()
        for t, x in run.segs[seg]:
            m = re.match(r"^env\s+(\w+)\s+([+-]?[\d.]+) C\s+([+-]?[\d.]+) %RH.*?age (\d+) ms, n (\d+)", x)
            if m and m.group(1) == "ok" and m.group(5) not in seen:
                seen.add(m.group(5))
                env.append((t - int(m.group(4)), float(m.group(2)), float(m.group(3))))
        warn = next(((t, m.group(5)) for t, x in run.segs[seg] for m in [EVENT.match(x)]
                     if m and m.group(1) == "STORAGE_WARN"), None)
        r = {"run": run.name, "limits": limits, "readings": len(env), "warning": warn, "reference": run.meta.get(
            "reference"), "t_limit_for_test": run.meta.get("t_limit_for_test"), "status_at_start": status}
        if status != "ok":
            # the rule's timer must start during the run (test plan AC9 condition)
            r["invalid"] = f"rule state at the start was '{status}', not 'ok'"
        elif limits and env:
            # the product's rule (product.c product_on_env): over from the first reading at or
            # above a limit; reset only below both limits minus the hysteresis (2 %RH, 0.5 C)
            lrh, lt, _ = limits
            t_hi = None
            for t, tc, rh in env:
                if warn and t > warn[0]:
                    break
                tc += offset
                if (rh >= lrh or tc >= lt) and t_hi is None:
                    t_hi = t
                elif rh < lrh - 2 and tc < lt - 0.5:
                    t_hi = None
            r["condition_from_ms"] = t_hi
            r["t_offset_c"] = offset
            if not warn:
                held = (env[-1][0] - t_hi) / 1000 if t_hi is not None else 0
                r["condition_held_s"] = held
                # no warning: a failure only if the condition held a minute past the sustain time
                r["pass"] = False if held >= limits[2] + 60 else None
            elif t_hi is not None:
                # the product sees a reading within ~0.1 s of it being taken: allow 2 s early
                r["delay_after_sustain_s"] = (warn[0] - t_hi - limits[2] * 1000) / 1000
                r["pass"] = warn[1].startswith("STORAGE RH") and -2 <= r["delay_after_sustain_s"] <= 60
        out.append(r)
    return out


# ---- improvements --------------------------------------------------------------------------

VARIANTS = {"as built (60 %, 2 of 3)": (True, True), "no vote (60 %)": (True, False),
            "no threshold (2 of 3)": (False, True), "neither": (False, False)}


def improvements(runs):
    out = {}
    for name, v in VARIANTS.items():
        rows = [r for r in trial_rows(runs, v) if not r["armed"]]
        correct = {lab: [sum(r["correct"] for r in rows if r["label"] == lab),
                         sum(1 for r in rows if r["label"] == lab)] for lab in CLASSES}
        false_idle = sum(1 for r in rows if r["label"] == "IDLE" and r["outcome"] in ("OPENED", "ROUGH"))
        soak_false = sum(transitions([s for ws in run.windows for s in replay_states(ws, *v)])
                         for run in runs if run.test == "soak")
        resp = [r["response_ms"] for r in rows if r["correct"] and "response_ms" in r]
        out[name] = {"correct": correct, "false_alerts_idle_trials": false_idle, "false_alerts_soak": soak_false,
                     "response_ms": dist(resp, "ms")}
    # check: the as-built replay must reproduce the board's decisions
    mism = total = 0
    for run in runs:
        for ws in run.windows:
            rep = replay_states(ws, True, True)
            for i, (w, s) in enumerate(zip(ws, rep)):
                if i >= 3:
                    total += 1
                    mism += w["state"] != s
    out["replay_check"] = {"windows": total, "mismatches": mism}
    return out


# ---- preconditions -------------------------------------------------------------------------

def preconditions(runs):
    fw = sorted({r.meta.get("firmware") for r in runs})
    models = sorted({r.meta.get("model") for r in runs})
    p = {"firmware": fw, "model": models,
         "P2_same_clean_build": len(fw) == 1 and not any(str(f).endswith("-dirty") for f in fw) and models == ["trained"]}
    fz = subprocess.run([sys.executable, os.path.join(HERE, "freeze_dataset.py"), "--verify"], cwd=ROOT,
                        capture_output=True, text=True)
    p["P1_dataset_frozen"] = fz.returncode == 0
    p["P1_detail"] = (fz.stdout + fz.stderr).strip().splitlines()[-1:] or [""]
    rp = os.path.join(ROOT, "docs/evidence/m6/replay-test.json")
    if os.path.exists(rp):
        with open(rp) as f:
            d = json.load(f)
        p["P3_golden_vectors"] = bool(d["windows"] and d["features_identical"] == d["windows"]
                                      and d["class_agreement_pct"] >= 99 and d["model_on_mcu"] != "PLACEHOLDER")
        p["P3_detail"] = f"{d['features_identical']}/{d['windows']} features, {d['class_agreement_pct']} % classes"
    else:
        p["P3_golden_vectors"] = False
        p["P3_detail"] = "docs/evidence/m6/replay-test.json not found"
    return p


# ---- report --------------------------------------------------------------------------------

def yn(v):
    return "not run" if v is None else ("PASS" if v else "FAIL")


def report(res, simulated):
    L = []
    w = L.append
    if simulated:
        w("# SIMULATED: tool check only, not test results\n")
        w("These numbers come from runs made with `--simulate` (forced classifier outputs). They show "
          "that the tools work and must not be reported.\n")
    else:
        w("# M7 system test results\n")
    w(f"Generated {res['generated']} by `ml/analyze_tests.py` from {len(res['runs'])} runs in "
      f"`{res['dir']}`. Do not edit by hand: change the logs or the script and run it again. Test plan: "
      "`docs/05-test-plan.md`.\n")
    p = res["preconditions"]
    w("## Preconditions\n")
    w(f"- P1 dataset frozen: **{yn(p['P1_dataset_frozen'])}** ({' '.join(p['P1_detail'])})")
    w(f"- P2 one clean build with the trained model: **{yn(p['P2_same_clean_build'])}** "
      f"(firmware {', '.join(map(str, p['firmware']))}; model {', '.join(map(str, p['model']))})")
    w(f"- P3 golden vectors: **{yn(p['P3_golden_vectors'])}** ({p['P3_detail']})\n")

    t1 = res["T1"]
    w("## T1: product trials (AC3)\n")
    w("Rows: trial class. Columns: outcome (test plan section 2).\n")
    cols = list(CLASSES) + ["FAULT", "NO CUE"]
    w("| class | " + " | ".join(cols) + " | correct | needed | result |")
    w("|---|" + "---|" * (len(cols) + 3))
    for lab in CLASSES:
        pc = t1["per_class"][lab]
        w(f"| {lab} | " + " | ".join(str(t1["confusion"][lab][c]) for c in cols) +
          f" | {pc['correct']}/{pc['trials']} | {pc['needed_of_20']}/20 | {yn(pc['pass'])} |")
    w("")
    w("| class | correct by variation 1–5 | response as expected | trials with another non-IDLE state too | "
      "not IDLE before GO |")
    w("|---|---|---|---|---|")
    for lab in CLASSES:
        pc = t1["per_class"][lab]
        bv = ", ".join(f"{a}/{b}" for a, b in pc["by_variation"].values())
        w(f"| {lab} | {bv} | {pc['response_as_expected']}/{pc['trials']} | {pc['with_other_state']} | "
          f"{pc['not_idle_at_start']} |")
    a = t1["armed"]
    w(f"\nT1b armed responses: {a['as_expected']}/{a['trials']} as expected: **{yn(a['pass'])}**")
    w(f"\nAlarm sound duration (T7 safety, limit 30 s): "
      f"{', '.join(f'{x:.1f} s' for x in a['alarm_sound_s']) or 'no alarm logged'}: "
      f"**{yn(a['alarm_limit_pass'])}**\n")

    w("## T2: latency (AC4)\n")
    t2r = res["T2"]
    w(f"- Inference (features + model, DWT at {CPU_HZ // 1_000_000} MHz): {fmt_dist(t2r['inference_us'])}: "
      f"**{yn(t2r['pass'])}** (p95 ≤ 20 ms)")
    w(f"- Sampling-to-response (newest sample → LED frame + LCD state rows, STATUS screen): "
      f"{fmt_dist(t2r['response_ms'], 2)}")
    for lab, d in t1["event_to_feedback"].items():
        w(f"- GO → {lab} decided and shown (upper bound on event-to-feedback): {fmt_dist(d, 0)}")
    a, b = t1["within_3s"]
    w(f"- Correct non-IDLE trials shown within 3 s of GO: {a}/{b}: "
      f"**{yn(b and a / b >= 0.9) if b else 'not run'}** (≥ 90 %)\n")

    t3r = res["T3"]
    w("## T3: memory (AC11)\n")
    if t3r.get("heap"):
        w(f"From the final `stats` of `{t3r['source']}`: min-ever free heap {t3r['heap']['min_ever_free']} B of "
          f"{t3r['heap']['total']} B; lowest stack margin {t3r['lowest_stack']['task']} "
          f"{t3r['lowest_stack']['free_pct']} % free: **{yn(t3r.get('pass'))}**\n")
        w("| task | prio | stack peak / allocated (B) | free |")
        w("|---|---|---|---|")
        for k, v in sorted(t3r["tasks"].items(), key=lambda kv: kv[1]["free_pct"]):
            w(f"| {k} | {v['prio']} | {v['peak']} / {v['alloc']} | {v['free_pct']} % |")
    else:
        w("No soak `stats` yet.")
    fp = t3r.get("footprint")
    if fp:
        w(f"\nBuild (`{fp['source']}`): flash {fp['flash_used']} / {fp['flash_total']} B, static RAM "
          f"{fp['ram_used_static']} / {fp['ram_total']} B; model {fp['model']}")
    w("")

    w("## T4: soak (AC5, AC6)\n")
    for r in res["T4"] or [None]:
        if r is None:
            w("Not run.\n")
            break
        imu = r["imu"]
        w(f"`{r['run']}`: {r['minutes']:.1f} min, {r['windows']} windows, crashes {r['crashes']}, largest gap "
          f"between windows {r['max_window_gap_ms']} ms; IMU "
          + (f"{imu['missed']} missed of {imu['periods']} periods ({imu['pct']:.3f} %)" if imu else "counters missing")
          + f"; invalid windows {r['invalid_windows']}; false OPENED/ROUGH alerts {r['false_alerts']}; "
          f"storage warnings {r['storage_warnings']}; decided {r['state_counts']}")
        ks = r["keys"]
        hm = [k["handling_ms"] for k in ks if k["answered"]]
        w(f"- keys: {sum(k['answered'] for k in ks)}/{len(ks)} answered, handling max "
          f"{max(hm) if hm else '-'} ms")
        for k, v in r["pass"].items():
            w(f"- {k}: **{yn(v)}**")
        w("")

    w("## T5: offline on battery (AC7)\n")
    for r in res["T5"] or [None]:
        if r is None:
            w("Not run.\n")
            break
        w(f"`{r['run']}`: {r['minutes_offline']} min offline; {r['events_offline']} events logged, "
          f"{r['faults_offline']} sensor faults, {r['boots_offline']} boots: **{yn(r['pass'])}**\n")
        w("| step | time written | logged | other classes ±10 s | observed by tester |")
        w("|---|---|---|---|---|")
        for s in r["steps"]:
            w(f"| {s['step']} | {s['time'] or '-'} | {', '.join(s.get('logged', [])) or '-'} | "
              f"{', '.join(s.get('other_classes_near', [])) or '-'} | {'yes' if s['observed'] else 'no'} |")
        w("")

    w("## T6: controlled failures (AC8)\n")
    for r in res["T6"] or [None]:
        if r is None:
            w("Not run.\n")
            break
        w(f"`{r['run']}`: injected faults **{yn(r['pass_injections'])}**\n")
        w("| fault | # | SENSOR FAULT after | windows during | predictions during | logged | cleared | key |")
        w("|---|---|---|---|---|---|---|---|")
        for i in r["injections"]:
            if not i.get("injected"):
                w(f"| {i['kind']} | {i['rep']} | not injected | | | | | |")
                continue
            k = i["key"]
            ks = "-" if k is None else (f"{k['handling_ms']} ms" if k["answered"] else "no answer")
            w(f"| {i['kind']} | {i['rep']} | {i['latency_ms']} ms | {i['windows_during']} | "
              f"{i['predictions_during']} | {i['logged']} | {i['cleared']} | {ks} |")
        if r["sd"]:
            s = r["sd"]
            w(f"\nmicroSD removed: `{s['sd_reply']}`; {s['windows']} windows, {s['faulty_windows']} faulty, "
              f"{s['reboots']} reboots; key {'answered' if s['key'] and s['key']['answered'] else 'not answered'}: "
              f"**{yn(s['pass'])}**")
        if r["reset"]:
            s = r["reset"]
            w(f"\nRESET: rebooted {s['rebooted']} ({s['reset_cause']}); newest event before #{s['newest_before']}, "
              f"after boot #{s['newest_after_boot']}; key "
              f"{'answered' if s['key'] and s['key']['answered'] else 'not answered'}: **{yn(s['pass'])}**")
        w("")

    w("## Storage warning (AC9)\n")
    for r in res["storage"] or [None]:
        if r is None:
            w("Not run.\n")
            break
        verdict = (f"INVALID ({r['invalid']})" if r.get("invalid") else yn(r["pass"]) if r.get("pass") is not None
                   else "INCONCLUSIVE (condition not held long enough)")
        w(f"`{r['run']}`: limits RH {r['limits'][0] if r['limits'] else '?'} %, T {r['limits'][1] if r['limits'] else '?'} C "
          f"for {r['limits'][2] if r['limits'] else '?'} s (T offset {r.get('t_offset_c')}); {r['readings']} readings; "
          f"warning {r['warning']}; delay after the sustain time {r.get('delay_after_sustain_s')} s: **{verdict}**; "
          f"reference readings {len(r['reference'] or [])}\n")

    w("## Improvements: vote and confidence threshold (I1, I2)\n")
    w("The same logged per-window outputs, with the decisions recomputed under each rule.\n")
    w("| rule | IDLE | CARRIED | OPENED | ROUGH | false OPENED/ROUGH (IDLE trials) | false alerts (soak) | "
      "response median |")
    w("|---|---|---|---|---|---|---|---|")
    imp = res["improvements"]
    for name in VARIANTS:
        v = imp[name]
        c = v["correct"]
        med = v["response_ms"].get("median")
        w(f"| {name} | " + " | ".join(f"{c[lab][0]}/{c[lab][1]}" for lab in CLASSES) +
          f" | {v['false_alerts_idle_trials']} | {v['false_alerts_soak']} | "
          f"{'-' if med is None else f'{med:.0f} ms'} |")
    rc = imp["replay_check"]
    w(f"\nCheck: the as-built replay reproduces the board's decision in {rc['windows'] - rc['mismatches']}/"
      f"{rc['windows']} windows.\n")

    w("## Runs\n")
    for r in res["runs"]:
        w(f"- `{r['name']}`: {r['test']}{', SIMULATED' if r['simulated'] else ''}"
          f"{', interrupted' if r['interrupted'] else ''}; firmware {r['firmware']}, model {r['model']}")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", default=os.path.join(ROOT, "docs/evidence/m7"))
    ap.add_argument("--include-simulated", action="store_true", help="tool check: include --simulate runs")
    args = ap.parse_args()
    paths = sorted(p for p in glob.glob(os.path.join(args.dir, "*.json")) if not p.endswith("results.json"))
    runs = [Run(p) for p in paths]
    runs = [r for r in runs if r.test and (args.include_simulated or not r.meta.get("simulated"))]
    simulated = any(r.meta.get("simulated") for r in runs)
    if simulated and os.path.abspath(args.dir).startswith(os.path.join(ROOT, "docs")):
        raise SystemExit("simulated runs found inside docs/: they never go into the evidence")
    if not runs:
        raise SystemExit(f"no test runs in {args.dir}")
    rows = trial_rows(runs)
    res = {"generated": dt.datetime.now().isoformat(timespec="seconds"), "simulated": simulated,
           "dir": os.path.relpath(args.dir, ROOT) if os.path.abspath(args.dir).startswith(ROOT) else "(scratch)",
           "runs": [{"name": r.name, "test": r.test, "simulated": bool(r.meta.get("simulated")),
                     "interrupted": bool(r.meta.get("interrupted")), "firmware": r.meta.get("firmware"),
                     "model": r.meta.get("model")} for r in runs],
           "preconditions": preconditions(runs), "T1": t1_summary(rows), "T1_trials": rows, "T2": t2(runs),
           "T3": t3(runs), "T4": t4(runs), "T5": t5(runs), "T6": t6(runs), "storage": storage(runs),
           "improvements": improvements(runs)}
    with open(os.path.join(args.dir, "results.json"), "w") as f:
        json.dump(res, f, indent=2, default=str)
    md = report(res, simulated)
    with open(os.path.join(args.dir, "results.md"), "w") as f:
        f.write(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
