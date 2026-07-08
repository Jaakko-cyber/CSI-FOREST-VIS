#!/usr/bin/env python3
"""
csi_vis.py — Read CSI from ESP32 serial stream, visualize live.

Usage:
    python3 csi_vis.py --port /dev/cu.usbserial-XXXX
    python3 csi_vis.py --demo          # no hardware, synthetic data

On macOS, find your port:
    ls /dev/cu.*

Dependencies:
    pip3 install pyserial numpy matplotlib

What you'll see:
    Left:  Live CSI amplitude per subcarrier (background-subtracted once a
           baseline is learned). Walk through -> the line jumps.
    Right: Rolling spectrogram — time on X, subcarrier on Y, color = amplitude.

motion_score (mean abs deviation from baseline) is in the title — it spikes
when you walk between the two ESP32s.
"""

import argparse
import collections
import sys
import threading
import time
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.animation as animation

try:
    import serial
except ImportError:
    serial = None

# ---- CONFIG ----
BAUD_RATE        = 115200
WINDOW_SECONDS   = 10
TARGET_FPS       = 15
SUBCARRIER_COUNT = 64    # display width; actual data may be fewer/more
SPEC_COLS        = 300   # spectrogram time columns
BASELINE_FRAMES  = 100   # frames to learn the empty-room fingerprint
# ----------------

csi_buffer  = collections.deque(maxlen=2000)
latest_meta = {"rssi": 0, "noise": 0, "seq": 0, "motion_score": 0.0}
buffer_lock = threading.Lock()


def parse_csi_line(line: str):
    """
    Parse one CSV line from ESP32 serial output.
    Format: CSI_DATA,<seq>,<mac>,<rssi>,<noise>,<len>,[<i0>,<q0>,<i1>,<q1>,...]
    The CSI buffer is interleaved signed bytes: imag, real, imag, real, ...
    (ESP32 stores [imag, real] pairs). Returns (amplitude, rssi, noise, seq).
    """
    line = line.strip()
    # The line must START with CSI_DATA *and* contain a complete [..] block.
    # The ESP-IDF logger sometimes splices "I (754) wifi:" text into the
    # middle of a CSI line; we detect that and reject rather than parse junk.
    idx = line.find("CSI_DATA")
    if idx < 0:
        return None
    line = line[idx:]
    lb = line.find("[")
    rb = line.find("]")
    if lb < 0 or rb < 0 or rb < lb:
        return None
    try:
        header = line[:lb].split(",")
        seq   = int(header[1])
        rssi  = int(header[3])
        noise = int(header[4])
        raw_str = line[lb + 1:rb]
        if not raw_str:
            return None
        # Reject if any token isn't a clean integer — that means a log line
        # got interleaved into the byte array, so the frame is corrupt.
        toks = raw_str.split(",")
        vals = []
        for t in toks:
            t = t.strip()
            if not t:
                continue
            if not (t.lstrip("-").isdigit()):
                return None  # contaminated frame, drop it
            vals.append(int(t))
        raw = np.array(vals, dtype=np.float32)
        if raw.size < 2:
            return None
        # interleaved imag,real -> complex amplitude
        imag = raw[0::2]
        real = raw[1::2]
        n = min(imag.size, real.size)
        amplitude = np.abs(real[:n] + 1j * imag[:n])
        if not np.all(np.isfinite(amplitude)):
            return None
        return amplitude, rssi, noise, seq
    except Exception:
        return None


def serial_reader(port: str):
    if serial is None:
        print("[error] pyserial not installed: pip3 install pyserial")
        sys.exit(1)
    try:
        ser = serial.Serial(port, BAUD_RATE, timeout=1)
        print(f"[serial] Opened {port} at {BAUD_RATE} baud")
    except serial.SerialException as e:
        print(f"[error] Cannot open {port}: {e}")
        sys.exit(1)

    while True:
        try:
            line = ser.readline().decode("utf-8", errors="ignore")
            result = parse_csi_line(line)
            if result is not None:
                amplitude, rssi, noise, seq = result
                with buffer_lock:
                    csi_buffer.append(amplitude)
                    latest_meta.update({"rssi": rssi, "noise": noise, "seq": seq})
        except Exception as e:
            print(f"[serial error] {e}")


def main():
    parser = argparse.ArgumentParser(description="CSI live visualizer")
    parser.add_argument("--port", default=None,
                        help="Serial port e.g. /dev/cu.usbserial-0001")
    parser.add_argument("--demo", action="store_true",
                        help="Run with simulated data (no ESP32 needed)")
    args = parser.parse_args()

    if args.demo:
        print("[demo] Simulating CSI data")
        _start_demo_thread()
    else:
        if args.port is None:
            print("Provide --port or use --demo.")
            print("Find your port:  ls /dev/cu.*   (macOS)")
            sys.exit(1)
        threading.Thread(target=serial_reader, args=(args.port,), daemon=True).start()

    n_sub = SUBCARRIER_COUNT

    fig, (ax_snap, ax_spec) = plt.subplots(1, 2, figsize=(14, 5))
    fig.patch.set_facecolor("#1a1a2e")
    for ax in (ax_snap, ax_spec):
        ax.set_facecolor("#16213e")
        ax.tick_params(colors="#aaaaaa")
        for spine in ax.spines.values():
            spine.set_edgecolor("#333355")

    x_sub = np.arange(n_sub)
    (line_snap,) = ax_snap.plot(x_sub, np.zeros(n_sub), color="#00d4ff", lw=1.5)
    ax_snap.set_xlim(0, n_sub - 1)
    ax_snap.set_ylim(0, 60)
    ax_snap.set_xlabel("Subcarrier index", color="#aaaaaa")
    ax_snap.set_ylabel("Amplitude", color="#aaaaaa")
    ax_snap.set_title("Live CSI snapshot (learning baseline...)", color="#dddddd")

    spec_history = np.zeros((n_sub, SPEC_COLS))
    im_spec = ax_spec.imshow(
        spec_history, aspect="auto", origin="lower",
        cmap="inferno", vmin=0, vmax=40,
        extent=[0, WINDOW_SECONDS, 0, n_sub],
    )
    ax_spec.set_xlabel("Time (s)", color="#aaaaaa")
    ax_spec.set_ylabel("Subcarrier index", color="#aaaaaa")
    ax_spec.set_title("CSI spectrogram — motion = ripple", color="#dddddd")
    cb = plt.colorbar(im_spec, ax=ax_spec, label="Amplitude")
    cb.ax.yaxis.label.set_color("#aaaaaa")
    cb.ax.tick_params(colors="#aaaaaa")

    # Persistent state across frames (avoids the original's attribute hack)
    state = {
        "spec": collections.deque(spec_history.T.tolist(), maxlen=SPEC_COLS),
        "baseline_acc": [],
        "baseline_mean": None,
    }

    def to_fixed(arr):
        """Resize a snapshot to exactly n_sub bins."""
        out = np.zeros(n_sub, dtype=np.float32)
        m = min(len(arr), n_sub)
        out[:m] = arr[:m]
        return out

    def update(_frame):
        with buffer_lock:
            new = list(csi_buffer)
            csi_buffer.clear()
            meta = dict(latest_meta)
        if not new:
            return line_snap, im_spec

        snaps = [to_fixed(s) for s in new]
        latest = snaps[-1]

        # Learn baseline, then subtract it
        if state["baseline_mean"] is None:
            state["baseline_acc"].extend(snaps)
            if len(state["baseline_acc"]) >= BASELINE_FRAMES:
                state["baseline_mean"] = np.mean(
                    state["baseline_acc"][:BASELINE_FRAMES], axis=0)
                ax_snap.set_title("Live CSI snapshot (background subtracted)",
                                  color="#dddddd")
            disp = latest
            motion = float(np.var(latest))
        else:
            disp = np.abs(latest - state["baseline_mean"])
            motion = float(np.mean(disp))

        disp = np.nan_to_num(disp, nan=0.0, posinf=0.0, neginf=0.0)
        line_snap.set_ydata(disp)
        top = float(np.max(disp)) * 1.2
        if not np.isfinite(top):
            top = 10.0
        ax_snap.set_ylim(0, max(10.0, top))

        # Spectrogram: append each new snapshot (subtracted if baseline ready)
        bmean = state["baseline_mean"]
        for s in snaps:
            col = np.abs(s - bmean) if bmean is not None else s
            state["spec"].append(col)
        mat = np.array(state["spec"]).T  # (n_sub, cols)
        if mat.shape[1] < SPEC_COLS:
            mat = np.hstack([np.zeros((n_sub, SPEC_COLS - mat.shape[1])), mat])
        # Guard against NaN/inf from malformed frames — these crash the
        # matplotlib AGG image compositor (the divide-by-alpha traceback).
        mat = np.nan_to_num(mat, nan=0.0, posinf=0.0, neginf=0.0)
        im_spec.set_data(mat)
        hi = float(np.percentile(mat, 95))
        if not np.isfinite(hi) or hi <= 0:
            hi = 8.0
        im_spec.set_clim(0, max(8.0, hi))

        fig.suptitle(
            f"seq={meta['seq']}  RSSI={meta['rssi']} dBm  "
            f"noise={meta['noise']} dBm  motion_score={motion:.2f}",
            color="#cccccc", fontsize=10)
        return line_snap, im_spec

    ani = animation.FuncAnimation(
        fig, update, interval=1000 // TARGET_FPS,
        blit=False, cache_frame_data=False)

    plt.tight_layout()
    plt.show()


def _start_demo_thread():
    def _demo():
        t = 0.0
        n_sub = SUBCARRIER_COUNT
        freqs = np.arange(n_sub)
        while True:
            t += 0.01
            base = 20 + 5 * np.sin(freqs / 4)
            noise = np.random.normal(0, 0.5, n_sub)
            if 2 < (t % 10) < 4:
                strength = np.sin((t % 10 - 2) / 2 * np.pi) * 10
                base -= np.abs(np.sin(freqs / 3 + t * 2) * strength)
            amplitude = np.maximum(base + noise, 0).astype(np.float32)
            with buffer_lock:
                csi_buffer.append(amplitude)
                latest_meta.update({"rssi": -55, "noise": -90,
                                    "seq": int(t * 100)})
            time.sleep(0.01)
    threading.Thread(target=_demo, daemon=True).start()


if __name__ == "__main__":
    main()
