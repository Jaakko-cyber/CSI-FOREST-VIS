#!/usr/bin/env python3
"""
csi_raw.py — Minimal raw CSI subcarrier viewer.

No baseline, no spectrogram, no motion score. Just the raw per-subcarrier
amplitude of the latest frame, updating live. Use this to sanity-check
what the receiver is actually sending.

Usage:
    python csi_raw.py --port COM4
    python csi_raw.py --port COM4 --print   # also dump raw values to console

Deps:
    pip install pyserial numpy matplotlib
"""

import argparse
import sys
import threading
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.animation as animation

try:
    import serial
except ImportError:
    serial = None

BAUD_RATE = 115200

latest = {"amp": None, "rssi": 0, "noise": 0, "seq": 0}
lock = threading.Lock()


def parse(line: str):
    idx = line.find("CSI_DATA")
    if idx < 0:
        return None
    line = line[idx:]
    lb, rb = line.find("["), line.find("]")
    if lb < 0 or rb < 0 or rb < lb:
        return None
    try:
        hdr = line[:lb].split(",")
        seq, rssi, noise = int(hdr[1]), int(hdr[3]), int(hdr[4])
        vals = []
        for t in line[lb + 1:rb].split(","):
            t = t.strip()
            if not t:
                continue
            if not t.lstrip("-").isdigit():   # log line spliced in -> drop frame
                return None
            vals.append(int(t))
        raw = np.array(vals, dtype=np.float32)
        if raw.size < 2:
            return None
        imag, real = raw[0::2], raw[1::2]
        n = min(imag.size, real.size)
        amp = np.abs(real[:n] + 1j * imag[:n])
        return amp, rssi, noise, seq
    except Exception:
        return None


def reader(port, do_print):
    if serial is None:
        print("pip install pyserial"); sys.exit(1)
    try:
        ser = serial.Serial(port, BAUD_RATE, timeout=1)
        print(f"[serial] {port} @ {BAUD_RATE}")
    except serial.SerialException as e:
        print(f"[error] {e}"); sys.exit(1)
    while True:
        r = parse(ser.readline().decode("utf-8", "ignore"))
        if r:
            amp, rssi, noise, seq = r
            with lock:
                latest.update({"amp": amp, "rssi": rssi, "noise": noise, "seq": seq})
            if do_print:
                print(f"seq={seq} rssi={rssi} n_sub={len(amp)} "
                      f"amp=[{', '.join(f'{a:.0f}' for a in amp)}]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--print", action="store_true", help="dump raw values to console")
    args = ap.parse_args()

    threading.Thread(target=reader, args=(args.port, args.print), daemon=True).start()

    fig, ax = plt.subplots(figsize=(11, 5))
    (ln,) = ax.plot([], [], color="#00d4ff", lw=1.0, marker=".", ms=3)
    ax.set_xlabel("Subcarrier index")
    ax.set_ylabel("Amplitude |I+jQ|")
    ax.set_title("Raw CSI subcarriers")
    ax.grid(alpha=0.2)

    def update(_):
        with lock:
            amp = latest["amp"]
            meta = dict(latest)
        if amp is None:
            return ln,
        x = np.arange(len(amp))
        ln.set_data(x, amp)
        ax.set_xlim(0, len(amp) - 1)
        top = float(np.max(amp)) * 1.2 if amp.size else 10
        ax.set_ylim(0, max(10, top if np.isfinite(top) else 10))
        ax.set_title(f"Raw CSI subcarriers  |  seq={meta['seq']}  "
                     f"rssi={meta['rssi']} dBm  n_sub={len(amp)}")
        return ln,

    ani = animation.FuncAnimation(fig, update, interval=50,
                                  blit=False, cache_frame_data=False)
    plt.tight_layout()
    plt.show()


if __name__ == "__main__":
    main()
