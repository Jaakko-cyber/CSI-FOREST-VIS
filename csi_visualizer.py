#!/usr/bin/env python3
"""
csi_visualizer.py — Read CSI from ESP32 serial stream, visualize live.

Usage:
    python3 csi_visualizer.py --port /dev/cu.usbserial-XXXX

On macOS, find your port:
    ls /dev/cu.*

Dependencies:
    pip3 install pyserial numpy matplotlib

What you'll see:
    Left:  Live CSI amplitude per subcarrier (one snapshot, updates in real-time)
    Right: Rolling spectrogram — time on X axis, subcarrier on Y, color = amplitude
           This is the "person walking through" heatmap we discussed.

The motion_score (variance across subcarriers) is printed in the title —
watch it spike when you walk between the two ESP32s.
"""

import argparse
import collections
import sys
import threading
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.animation as animation
import serial

# ---- CONFIG ----
BAUD_RATE       = 921600
WINDOW_SECONDS  = 10     # how many seconds of history to show in spectrogram
TARGET_FPS      = 20     # display update rate
SUBCARRIER_COUNT = 64    # expected subcarriers (will adapt to actual data)
# ----------------

# Thread-safe buffer of recent CSI amplitude snapshots
csi_buffer = collections.deque(maxlen=500)
latest_meta = {"rssi": 0, "noise": 0, "seq": 0, "motion_score": 0.0}
buffer_lock = threading.Lock()


def parse_csi_line(line: str):
    """
    Parse one CSV line from ESP32 serial output.

    Format: CSI_DATA,<seq>,<mac>,<rssi>,<noise>,<len>,[<i0>,<q0>,<i1>,<q1>,...]
    Returns (amplitude_array, rssi, noise, seq) or None if parse fails.
    """
    line = line.strip()
    if not line.startswith("CSI_DATA"):
        return None
    try:
        parts = line.split(",", 6)
        seq   = int(parts[1])
        rssi  = int(parts[3])
        noise = int(parts[4])
        # Extract raw I/Q buffer
        raw_str = parts[6].strip("[]")
        raw = np.array(list(map(int, raw_str.split(","))), dtype=np.float32)
        # Unpack interleaved I/Q → complex → amplitude
        if len(raw) < 2:
            return None
        I = raw[0::2]
        Q = raw[1::2]
        amplitude = np.abs(I + 1j * Q)
        return amplitude, rssi, noise, seq
    except Exception:
        return None


def serial_reader(port: str):
    """Background thread: read serial, parse CSI, push to buffer."""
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
                motion_score = float(np.var(amplitude))
                with buffer_lock:
                    csi_buffer.append(amplitude)
                    latest_meta.update({
                        "rssi": rssi,
                        "noise": noise,
                        "seq": seq,
                        "motion_score": motion_score,
                    })
        except Exception as e:
            print(f"[serial error] {e}")


def main():
    parser = argparse.ArgumentParser(description="CSI live visualizer")
    parser.add_argument(
        "--port", default=None,
        help="Serial port e.g. /dev/cu.usbserial-0001 (macOS) or COM3 (Windows)"
    )
    parser.add_argument(
        "--demo", action="store_true",
        help="Run with simulated data (no ESP32 needed, for testing the viz)"
    )
    args = parser.parse_args()

    if not args.demo:
        if args.port is None:
            print("Provide --port or use --demo for simulated data.")
            print("Find your port:  ls /dev/cu.*  (macOS)  or  python -m serial.tools.list_ports")
            sys.exit(1)
        # Start serial reader thread
        t = threading.Thread(target=serial_reader, args=(args.port,), daemon=True)
        t.start()
    else:
        print("[demo] Simulating CSI data (no ESP32 connected)")
        _start_demo_thread()

    # ---- Matplotlib setup ----
    fig, (ax_snap, ax_spec) = plt.subplots(1, 2, figsize=(14, 5))
    fig.patch.set_facecolor("#1a1a2e")
    for ax in (ax_snap, ax_spec):
        ax.set_facecolor("#16213e")
        ax.tick_params(colors="#aaaaaa")
        for spine in ax.spines.values():
            spine.set_edgecolor("#333355")

    # Left: live snapshot
    n_sub = SUBCARRIER_COUNT
    x_sub = np.arange(n_sub)
    (line_snap,) = ax_snap.plot(x_sub, np.zeros(n_sub), color="#00d4ff", lw=1.5)
    ax_snap.set_xlim(0, n_sub - 1)
    ax_snap.set_ylim(0, 60)
    ax_snap.set_xlabel("Subcarrier index", color="#aaaaaa")
    ax_snap.set_ylabel("Amplitude", color="#aaaaaa")
    ax_snap.set_title("Live CSI snapshot", color="#dddddd")

    # Right: rolling spectrogram
    spec_history = np.zeros((n_sub, 200))
    im_spec = ax_spec.imshow(
        spec_history,
        aspect="auto", origin="lower",
        cmap="inferno", vmin=0, vmax=40,
        extent=[0, WINDOW_SECONDS, 0, n_sub],
    )
    ax_spec.set_xlabel("Time (s)", color="#aaaaaa")
    ax_spec.set_ylabel("Subcarrier index", color="#aaaaaa")
    ax_spec.set_title("CSI spectrogram — person walking = dark ripple", color="#dddddd")
    plt.colorbar(im_spec, ax=ax_spec, label="Amplitude").ax.yaxis.label.set_color("#aaaaaa")

    spec_cols = collections.deque(maxlen=200)
    frame_count = [0]

    def update(_frame):
        with buffer_lock:
            new_snapshots = list(csi_buffer)
            csi_buffer.clear()
            meta = dict(latest_meta)

        if not new_snapshots:
            return line_snap, im_spec

        # Update snapshot (latest reading)
        snap = new_snapshots[-1]
        n = min(len(snap), n_sub)
        y = np.zeros(n_sub)
        y[:n] = snap[:n]

# Background subtraction
        if not hasattr(update, 'baseline'):
            update.baseline = []
        if len(update.baseline) < 100:
            update.baseline.append(y.copy())
            line_snap.set_ydata(y)
        else:
            if not hasattr(update, 'baseline_mean'):
                update.baseline_mean = np.mean(update.baseline, axis=0)
            y = np.abs(y - update.baseline_mean)
            line_snap.set_ydata(y)
            ax_snap.set_title("Live CSI snapshot (background subtracted)", color="#dddddd")
        ax_snap.set_ylim(0, max(10, float(np.max(y)) * 1.2))
        # Update spectrogram (append each new snapshot as a column)
        for snap in new_snapshots:
            col = np.zeros(n_sub)
            n = min(len(snap), n_sub)
            col[:n] = snap[:n]
            spec_cols.append(col)

        # Build 2D array: subcarriers × time
        if spec_cols:
            mat = np.array(spec_cols).T  # shape: (n_sub, time_steps)
            # Pad left with zeros if not full yet
            pad = 200 - mat.shape[1]
            if pad > 0:
                mat = np.hstack([np.zeros((n_sub, pad)), mat])
            im_spec.set_data(mat)
            im_spec.set_clim(0, max(10, float(np.percentile(mat, 95))))

        frame_count[0] += 1
        fig.suptitle(
            f"seq={meta['seq']}  RSSI={meta['rssi']} dBm  "
            f"noise={meta['noise']} dBm  motion_score={meta['motion_score']:.1f}",
            color="#cccccc", fontsize=10
        )
        return line_snap, im_spec

    ani = animation.FuncAnimation(
        fig, update,
        interval=1000 // TARGET_FPS,
        blit=False,
        cache_frame_data=False,
    )

    plt.tight_layout()
    plt.show()


def _start_demo_thread():
    """Push synthetic CSI data to the buffer for testing without hardware."""
    import time

    def _demo():
        t = 0.0
        n_sub = SUBCARRIER_COUNT
        freqs = np.arange(n_sub)
        while True:
            t += 0.01
            # Stable room "fingerprint"
            base = 20 + 5 * np.sin(freqs / 4)
            noise = np.random.normal(0, 0.5, n_sub)
            # Simulated person walking through: sinusoidal disturbance
            if 2 < (t % 10) < 4:
                strength = np.sin((t % 10 - 2) / 2 * np.pi) * 10
                disturbance = np.sin(freqs / 3 + t * 2) * strength
                base -= np.abs(disturbance)
            amplitude = np.maximum(base + noise, 0)
            with buffer_lock:
                csi_buffer.append(amplitude.astype(np.float32))
                latest_meta.update({
                    "rssi": -55,
                    "noise": -90,
                    "seq": int(t * 100),
                    "motion_score": float(np.var(amplitude)),
                })
            time.sleep(0.01)

    t = threading.Thread(target=_demo, daemon=True)
    t.start()


if __name__ == "__main__":
    main()
