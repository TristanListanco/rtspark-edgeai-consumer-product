#!/usr/bin/env python3
"""Firmware architecture diagram (as built, M6/M7): FreeRTOS tasks, the objects they
communicate through, and the peripherals they drive. Writes architecture.svg and
architecture.png next to this file.

Usage: .venv/bin/python docs/diagrams/architecture.py
Sources: src/app/*.c task creation and header comments; PLAN.md M6 task table.
"""
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HW, TASK, IPC, NOTE = "#e8eef7", "#fff4d6", "#e6f4ea", "#f2f2f2"
EDGE = {"hw": "#5b7aa8", "task": "#c9962b", "ipc": "#4d9a62"}

fig, ax = plt.subplots(figsize=(15.4, 9.6))
ax.set_xlim(0, 154)
ax.set_ylim(-5, 95)
ax.axis("off")
plt.rcParams["svg.fonttype"] = "none"
plt.rcParams["svg.hashsalt"] = "keepsafe"  # stable element ids: re-rendering gives the same file
boxes = {}


def box(key, x, y, w, h, text, kind, size=8.5, bold_first=True):
    fill = {"hw": HW, "task": TASK, "ipc": IPC}[kind]
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.4,rounding_size=1.2", fc=fill,
                                ec=EDGE[kind], lw=1.3))
    lines = text.split("\n")
    if bold_first:
        ax.text(x + w / 2, y + h / 2 + (len(lines) - 1) * 1.15, lines[0], ha="center", va="center", fontsize=size,
                fontweight="bold")
        for i, ln in enumerate(lines[1:], 1):
            ax.text(x + w / 2, y + h / 2 + (len(lines) - 1) * 1.15 - i * 2.4, ln, ha="center", va="center",
                    fontsize=size - 1)
    else:
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=size)
    boxes[key] = (x, y, w, h)


def side(key, where):
    x, y, w, h = boxes[key]
    return {"l": (x - 0.4, y + h / 2), "r": (x + w + 0.4, y + h / 2), "t": (x + w / 2, y + h + 0.4),
            "b": (x + w / 2, y - 0.4)}[where]


def arrow(a, b, label=None, color="#444", style="-|>", rad=0.0, lx=0, ly=0, both=False):
    ax.annotate("", xy=b, xytext=a, arrowprops=dict(arrowstyle="<|-|>" if both else style, color=color, lw=1.2,
                                                    shrinkA=0, shrinkB=0, connectionstyle=f"arc3,rad={rad}"))
    if label:
        ax.text((a[0] + b[0]) / 2 + lx, (a[1] + b[1]) / 2 + ly, label, fontsize=7, ha="center", va="center",
                color="#333", bbox=dict(fc="white", ec="none", pad=0.6))


ax.text(75, 93, "KeepSafe Box firmware architecture (as built): FreeRTOS tasks, communication, peripherals",
        ha="center", fontsize=13, fontweight="bold")
for x, t in ((12, "Inputs"), (40, "Tasks (priority)"), (70, "Shared objects"), (102, "Tasks (priority)"),
             (135, "Outputs")):
    ax.text(x, 88.5, t, ha="center", fontsize=10, color="#555", fontweight="bold")

# inputs
box("imu", 1, 74, 22, 6.5, "ICM-20608 IMU\nI2C2, 100 Hz, ±8 g / ±1000 °/s", "hw")
box("als", 1, 64.5, 22, 6.5, "AP3216C light / proximity\nI2C2, 10 Hz", "hw")
box("aht", 1, 53, 22, 6.5, "AHT20 temperature / RH\nbit-banged I2C, every 5 s", "hw")
box("keys_hw", 1, 42, 22, 6.5, "4 keys\nEXTI, both edges", "hw")
box("uart", 1, 20, 22, 9, "USART1 console\nST-LINK VCP, 115200\nTX DMA, RX interrupt", "hw")

# input-side tasks
box("sensor", 30, 67, 20, 10, "sensor (4)\nxTaskDelayUntil 10 ms\nhealth, stuck, saturation\nfault injection (T6)", "task")
box("env", 30, 53, 20, 6.5, "env (2)\nevery 5 s", "task")
box("keys", 30, 42, 20, 6.5, "keys (3)\n20 ms debounce, 1.5 s long", "task")
box("cli", 30, 21, 20, 10, "cli (1)\nservice console, diag,\nreplay, trial, fault", "task")
box("monitor", 30, 6, 20, 7.5, "monitor (1)\nlive readings, stats", "task")

# shared objects
box("window", 59, 70, 22, 7.5, "sample window\nmutex; notify every\n100 samples (1 s hop)", "ipc")
box("snap", 59, 56, 22, 6.5, "sensor snapshot\nmutex", "ipc")
box("keyq", 59, 44, 22, 5, "key_q", "ipc", bold_first=False)
box("cmdq", 59, 30, 22, 5, "cmd_q", "ipc", bold_first=False)
box("logq", 59, 12, 22, 5, "log_q", "ipc", bold_first=False)

# processing tasks
box("infer", 90, 67, 23, 10.5, "inference (3)\nvalidate → 26 int16 features\n→ model → 60 % → 2 of 3\nDWT timing", "task")
box("ui", 90, 33, 23, 19, "ui (2)\nqueue set: key_q, result_q,\ncmd_q; 100 ms tick\ndecision logic (product.c)\nLCD screens, LED patterns,\nsounds; response timing", "task")
box("logger", 90, 10, 23, 8, "logger (1)\nRTC stamp, CRC-16,\nevents + settings", "task")
box("resultq", 95, 57, 13, 4.5, "result_q", "ipc", bold_first=False)
box("status", 119, 60, 15, 5, "ks_status\nevent group", "ipc", size=8)
box("heart", 119, 75, 15, 6.5, "heartbeat (1)\n250 ms", "task")
box("buzq", 119, 31.5, 15, 4.5, "buzzer_q", "ipc", bold_first=False)
box("buzzer_t", 119, 22, 15, 6.5, "buzzer (2)\npatterns", "task")
box("rtc", 119, 0, 15, 6.5, "RTC + LSE\n32.768 kHz", "hw")

# outputs
box("leds", 139, 75, 13, 6.5, "LED_R / LED_G\nGPIO", "hw", size=8)
box("lcd", 139, 47, 13, 7, "LCD ST7789\nFSMC 8-bit", "hw", size=8)
box("ws", 139, 38, 13, 7, "19 × WS2812\nTIM3 + DMA", "hw", size=8)
box("buz", 139, 22, 13, 6.5, "Buzzer\nTIM8 PWM", "hw", size=8)
box("flash", 139, 9, 13, 9, "W25Q64\nSPI2 (mutex)\nevent ring,\nsettings", "hw", size=8)

# flows
arrow(side("imu", "r"), (29.6, 74.5))
arrow(side("als", "r"), (29.6, 69.5))
arrow(side("aht", "r"), side("env", "l"))
arrow(side("keys_hw", "r"), side("keys", "l"), "notify", ly=1.8)
arrow(side("uart", "r"), side("cli", "l"), "stream buffers", both=True, ly=2.2)
arrow(side("monitor", "l"), (12, 19.6), "console", rad=-0.3, lx=-2)
arrow(side("sensor", "r"), side("window", "l"), "push", ly=1.5)
arrow((50.4, 68.5), (58.6, 60.5), "snapshot", lx=-1)
arrow(side("env", "r"), side("snap", "l"))
arrow(side("keys", "r"), side("keyq", "l"))
arrow(side("cli", "r"), side("cmdq", "l"), "prod / storage", lx=-1, ly=2)
arrow(side("window", "r"), side("infer", "l"), "notification", ly=1.6)
arrow(side("infer", "b"), side("resultq", "t"))
arrow(side("resultq", "b"), (101.5, 52.4))
arrow(side("keyq", "r"), (89.6, 46.5))
arrow(side("cmdq", "r"), (89.6, 34.5))
arrow(side("snap", "r"), (89.6, 49.5), "readings", lx=2, ly=1.5)
arrow((96, 32.6), (81.4, 15.5), "events", lx=2)
arrow(side("logq", "r"), side("logger", "l"))
arrow(side("logger", "r"), side("flash", "l"))
arrow(side("rtc", "l"), (113.4, 12), "time", lx=1.5, ly=-1.8)
arrow((113.4, 49.5), side("lcd", "l"))
arrow((113.4, 41.5), side("ws", "l"))
arrow((113.4, 34), side("buzq", "l"))
arrow(side("buzq", "b"), side("buzzer_t", "t"))
arrow(side("buzzer_t", "r"), side("buz", "l"))
arrow((113.4, 69.5), (123, 65.4), "fault bits", lx=-1.5, ly=1.5)
arrow((113.4, 51), (126.5, 59.6), "mode bits", lx=3)
arrow(side("status", "t"), side("heart", "b"))
arrow(side("heart", "r"), side("leds", "l"))

ax.text(55, -3.5, "Diagnostics only (reached from the CLI and the DOWN long press): RW007 Wi-Fi (probed at boot, then "
        "held in reset: no network),\nmicroSD (detect + block-0 read), CAN, RS485, ES8388 audio codec. "
        "capture (2) streams labelled data in M4 and is idle in the product.", ha="center", fontsize=8,
        color="#333", bbox=dict(fc=NOTE, ec="#bbb", pad=4))

fig.savefig(os.path.join(HERE, "architecture.svg"), bbox_inches="tight", metadata={"Date": None})
fig.savefig(os.path.join(HERE, "architecture.png"), dpi=150, bbox_inches="tight", metadata={"Software": None})
print("wrote architecture.svg and architecture.png")
