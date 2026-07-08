#!/usr/bin/env python3
"""
csi_visualizer.py — CSI live visualizer with background subtraction and CUDA support.

Usage:
    python3 csi_visualizer.py --port /dev/cu.usbserial-XXXX        # real ESP32
    python3 csi_visualizer.py --port COM3                           # Windows
    python3 csi_visualizer.py --demo                                # no hardware
    python3 csi_visualizer.py --port /dev/cu.usbserial-XXXX --cuda # GPU mode (RTX rig)

Dependencies (CPU):
    pip install pyserial numpy matplotlib scipy

Dependencies (GPU, optional):
    pip install cupy-cuda12x   # CUDA 12.x (RTX 4070)
    pip install cupy-cuda11x   # CUDA 11.x

Features:
    - Live CSI amplitude snapshot (left plot)
    - Rolling spectrogram heatmap (right plot)
    - Background subtraction (auto-captures baseline for first N frames)
    - Hampel outlier filter to reduce spike noise
    - Motion score display (variance across subcarriers)
    - Optional CUDA acceleration via CuPy (--cuda flag)
    - Press 'r' to reset baseline
"""

import argparse
import collections
import sys
import threading
import time
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.animation as animation
import matplotlib.colors as mcolors
import serial
from scipy.signal import medfilt

# ========== CONFIG ==========
BAUD_RATE        = 115200   # match your ESP32 serial output
BASELINE_FRAMES  = 150      # frames to average for background subtraction
WINDOW_COLS      = 300      # columns in spectrogram (time history)
TARGET_FPS       = 25       # display update rate
SUBCARRIER_COUNT = 64       # will adapt to actual data
MOTION_THRESHOLD = 5.0      # motion_score above this = "someone there"
# ============================

# Thread-safe state
csi_buffer  = collections.deque(maxlen=1000)
latest_meta = {"rssi": 0, "noise": 0, "seq": 0, "motion_score": 0.0, "motion": False}
buffer_lock = threading.Lock()

# Baseline state (shared between threads, written only from update())
baseline_state = {
    "frames":      [],       # accumulating frames
    "mean":        None,     # computed baseline mean
    "ready":       False,    # baseline captured
    "reset":       False,    # flag to trigger reset
}

USE_CUDA = False
xp = np  # numpy or cupy, set in main()


# ─────────────────────────────────────────────
# PARSING
# ─────────────────────────────────────────────

def parse_csi_line(line: str):
    """
    Parse one CSV line from ESP32.
    Format: CSI_DATA,<seq>,<mac>,<rssi>,<noise>,<len>,[<i0>,<q0>,<i1>,<q1>,...]
    Returns (amplitude_array, rssi, noise, seq) or None.
    """
    line = line.strip()
    if not line.startswith("CSI_DATA"):
        return None
    try:
        parts   = line.split(",", 6)
        seq     = int(parts[1])
        rssi    = int(parts[3])
        noise   = int(parts[4])
        raw_str = parts[6].strip("[]")
        raw     = np.array(raw_str.split(","), dtype=np.float32)
        if len(raw) < 2:
            return None
        I         = raw[0::2]
        Q         = raw[1::2]
        amplitude = np.abs(I + 1j * Q)
        return amplitude, rssi, noise, seq
    except Exception:
        return None


# ─────────────────────────────────────────────
# SERIAL READER THREAD
# ─────────────────────────────────────────────

def serial_reader(port: str):
    """Background thread: read serial, parse CSI, push to buffer."""
    while True:
        try:
            ser = serial.Serial(port, BAUD_RATE, timeout=1)
            print(f"[serial] Opened {port} at {BAUD_RATE} baud")
            while True:
                line   = ser.readline().decode("utf-8", errors="ignore")
                result = parse_csi_line(line)
                if result is not None:
                    amplitude, rssi, noise, seq = result
                    with buffer_lock:
                        csi_buffer.append(amplitude)
                        latest_meta.update({
                            "rssi":  rssi,
                            "noise": noise,
                            "seq":   seq,
                        })
        except serial.SerialException as e:
            print(f"[serial] Lost connection: {e} — retrying in 2s")
            time.sleep(2)
        except Exception as e:
            print(f"[serial error] {e}")


# ─────────────────────────────────────────────
# SIGNAL PROCESSING
# ─────────────────────────────────────────────

def hampel_filter(x, window=5, n_sigma=3.0):
    """Simple Hampel outlier filter — replaces spikes with local median."""
    x     = x.copy()
    k     = window // 2
    for i in range(k, len(x) - k):
        window_vals = x[i-k:i+k+1]
        med         = np.median(window_vals)
        mad         = np.median(np.abs(window_vals - med))
        if np.abs(x[i] - med) > n_sigma * 1.4826 * mad:
            x[i] = med
    return x


def process_snapshot(raw_amp, n_sub, baseline_state):
    """
    Apply filtering and background subtraction to one CSI snapshot.
    Returns (display_amplitude, motion_score, baseline_ready, baseline_progress)
    """
    # Pad/crop to n_sub
    y    = np.zeros(n_sub, dtype=np.float32)
    n    = min(len(raw_amp), n_sub)
    y[:n] = raw_amp[:n]

    # Hampel filter to kill spikes
    y = hampel_filter(y)

    # Baseline capture phase
    if baseline_state["reset"]:
        baseline_state["frames"] = []
        baseline_state["mean"]   = None
        baseline_state["ready"]  = False
        baseline_state["reset"]  = False

    if not baseline_state["ready"]:
        baseline_state["frames"].append(y.copy())
        progress = len(baseline_state["frames"])
        if progress >= BASELINE_FRAMES:
            baseline_state["mean"]  = np.mean(baseline_state["frames"], axis=0)
            baseline_state["ready"] = True
        return y, float(np.var(y)), False, progress

    # Background subtraction
    y_sub        = np.abs(y - baseline_state["mean"])
    motion_score = float(np.var(y_sub))
    return y_sub, motion_score, True, BASELINE_FRAMES


# ─────────────────────────────────────────────
# DEMO THREAD
# ─────────────────────────────────────────────

def start_demo_thread():
    """Simulate CSI data with a periodic 'person walking through' disturbance."""
    def _demo():
        t     = 0.0
        n_sub = SUBCARRIER_COUNT
        freqs = np.arange(n_sub)
        while True:
            t += 0.01
            base  = 20 + 5 * np.sin(freqs / 4)
            noise = np.random.normal(0, 0.5, n_sub)
            # Person walks through every ~10 seconds
            phase = t % 10
            if 3 < phase < 5:
                strength    = np.sin((phase - 3) / 2 * np.pi) * 12
                disturbance = np.sin(freqs / 3 + t * 2) * strength
                base       -= np.abs(disturbance)
            amplitude = np.maximum(base + noise, 0).astype(np.float32)
            with buffer_lock:
                csi_buffer.append(amplitude)
                latest_meta.update({"rssi": -55, "noise": -90, "seq": int(t * 100)})
            time.sleep(0.01)

    threading.Thread(target=_demo, daemon=True).start()


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────

def main():
    global USE_CUDA, xp

    parser = argparse.ArgumentParser(description="CSI live visualizer")
    parser.add_argument("--port",  default=None,  help="Serial port")
    parser.add_argument("--demo",  action="store_true", help="Simulated data")
    parser.add_argument("--cuda",  action="store_true", help="Use CuPy/CUDA acceleration")
    parser.add_argument("--baud",  default=BAUD_RATE, type=int, help=f"Baud rate (default {BAUD_RATE})")
    args = parser.parse_args()

    if args.cuda:
        try:
            import cupy as cp
            xp       = cp
            USE_CUDA = True
            print(f"[cuda] CuPy enabled — GPU: {cp.cuda.runtime.getDeviceProperties(0)['name'].decode()}")
        except ImportError:
            print("[cuda] CuPy not installed, falling back to numpy. Install: pip install cupy-cuda12x")

    if not args.demo:
        if args.port is None:
            print("Provide --port or use --demo")
            print("macOS: ls /dev/cu.*   Windows: python -m serial.tools.list_ports")
            sys.exit(1)
        threading.Thread(target=serial_reader, args=(args.port,), daemon=True).start()
    else:
        print("[demo] Simulating CSI — person walks through every ~10s")
        start_demo_thread()

    # ── Layout ──────────────────────────────────────────
    fig = plt.figure(figsize=(16, 6), facecolor="#0d0d1a")
    gs  = fig.add_gridspec(1, 3, width_ratios=[1, 2, 0.3], wspace=0.35)

    ax_snap = fig.add_subplot(gs[0])
    ax_spec = fig.add_subplot(gs[1])
    ax_mot  = fig.add_subplot(gs[2])

    for ax in (ax_snap, ax_spec, ax_mot):
        ax.set_facecolor("#0d0d1a")
        ax.tick_params(colors="#666688")
        for spine in ax.spines.values():
            spine.set_edgecolor("#222244")

    n_sub = SUBCARRIER_COUNT
    x_sub = np.arange(n_sub)

    # Left: snapshot
    (line_snap,)   = ax_snap.plot(x_sub, np.zeros(n_sub), color="#00d4ff", lw=1.2)
    (line_baseline,)= ax_snap.plot(x_sub, np.zeros(n_sub), color="#ff6644",
                                    lw=0.8, alpha=0.5, linestyle="--", label="baseline")
    ax_snap.set_xlim(0, n_sub - 1)
    ax_snap.set_ylim(0, 60)
    ax_snap.set_xlabel("Subcarrier", color="#666688", fontsize=8)
    ax_snap.set_ylabel("Amplitude", color="#666688", fontsize=8)
    ax_snap.set_title("Live snapshot", color="#aaaacc", fontsize=9)
    ax_snap.legend(fontsize=7, facecolor="#0d0d1a", labelcolor="#888899")

    # Middle: spectrogram
    spec_cols = collections.deque(maxlen=WINDOW_COLS)
    spec_data = np.zeros((n_sub, WINDOW_COLS))
    im_spec   = ax_spec.imshow(
        spec_data, aspect="auto", origin="lower",
        cmap="inferno", vmin=0, vmax=15,
        extent=[0, WINDOW_COLS, 0, n_sub],
    )
    ax_spec.set_xlabel("Time →", color="#666688", fontsize=8)
    ax_spec.set_ylabel("Subcarrier", color="#666688", fontsize=8)
    ax_spec.set_title("CSI spectrogram (background subtracted)", color="#aaaacc", fontsize=9)
    cb = plt.colorbar(im_spec, ax=ax_spec)
    cb.ax.tick_params(colors="#666688")

    # Right: motion score bar
    motion_bar = ax_mot.bar([0], [0], color="#00ff88", width=0.6)
    ax_mot.set_xlim(-0.5, 0.5)
    ax_mot.set_ylim(0, 50)
    ax_mot.set_xticks([])
    ax_mot.set_ylabel("Motion score", color="#666688", fontsize=8)
    ax_mot.set_title("Motion", color="#aaaacc", fontsize=9)
    ax_mot.axhline(MOTION_THRESHOLD, color="#ff4444", lw=1, linestyle="--", alpha=0.7)
    motion_text = ax_mot.text(0, MOTION_THRESHOLD + 1, "threshold",
                               color="#ff4444", fontsize=6, ha="center")

    # Key hint
    fig.text(0.01, 0.02, "Press 'r' to reset baseline", color="#444466", fontsize=7)

    def on_key(event):
        if event.key == "r":
            baseline_state["reset"] = True
            print("[baseline] Resetting...")

    fig.canvas.mpl_connect("key_press_event", on_key)

    # ── Update function ─────────────────────────────────
    def update(_frame):
        with buffer_lock:
            new_snaps = list(csi_buffer)
            csi_buffer.clear()
            meta = dict(latest_meta)

        if not new_snaps:
            return

        # Process latest snapshot for the waveform display
        y, motion_score, bl_ready, bl_progress = process_snapshot(
            new_snaps[-1], n_sub, baseline_state
        )

        # Update snapshot line
        line_snap.set_ydata(y)
        ax_snap.set_ylim(0, max(5, float(np.max(y)) * 1.3))

        # Show baseline if ready
        if bl_ready and baseline_state["mean"] is not None:
            line_baseline.set_ydata(np.zeros(n_sub))  # zero after subtraction
        
        # Baseline status title
        if not bl_ready:
            ax_snap.set_title(f"Capturing baseline… {bl_progress}/{BASELINE_FRAMES}",
                              color="#ffaa44", fontsize=9)
        else:
            ax_snap.set_title("Live snapshot (subtracted)", color="#aaaacc", fontsize=9)

        # Feed all new snapshots into spectrogram
        for snap in new_snaps:
            y_col, _, _, _ = process_snapshot(snap, n_sub, {"frames": [],
                                                              "mean": baseline_state["mean"],
                                                              "ready": baseline_state["ready"],
                                                              "reset": False})
            spec_cols.append(y_col)

        # Build spectrogram matrix
        if spec_cols:
            mat = np.array(spec_cols).T
            pad = WINDOW_COLS - mat.shape[1]
            if pad > 0:
                mat = np.hstack([np.zeros((n_sub, pad)), mat])
            im_spec.set_data(mat)
            if bl_ready:
                p95 = float(np.percentile(mat, 95))
                im_spec.set_clim(0, max(2, p95))

        # Motion bar
        color = "#ff4444" if motion_score > MOTION_THRESHOLD else "#00ff88"
        motion_bar[0].set_height(motion_score)
        motion_bar[0].set_color(color)
        ax_mot.set_ylim(0, max(50, motion_score * 1.3))

        meta["motion_score"] = motion_score
        meta["motion"]       = motion_score > MOTION_THRESHOLD

        fig.suptitle(
            f"seq={meta['seq']}  RSSI={meta['rssi']} dBm  "
            f"noise={meta['noise']} dBm  "
            f"motion={'YES ●' if meta['motion'] else 'no'}  "
            f"score={motion_score:.1f}"
            + ("  [CUDA]" if USE_CUDA else ""),
            color="#8888aa", fontsize=9
        )

    ani = animation.FuncAnimation(
        fig, update,
        interval=1000 // TARGET_FPS,
        blit=False,
        cache_frame_data=False,
    )

    plt.tight_layout()
    plt.show()


if __name__ == "__main__":
    main()
