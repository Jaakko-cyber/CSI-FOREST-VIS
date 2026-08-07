#!/usr/bin/env python3
"""
csi_visualizer.py — Live CSI presence visualizer.
Four-panel display: raw RSSI, subcarrier amplitude snapshot,
rolling spectrogram heatmap, and motion score.

Usage:
    python csi_visualizer.py --port COM4
    python csi_visualizer.py --port /dev/ttyUSB0 --baud 921600

Dependencies:
    pip install pyserial matplotlib numpy
"""

import argparse
import sys
import threading
import collections
import time

import numpy as np

try:
    import serial
except ImportError:
    print("pip install pyserial"); sys.exit(1)

try:
    import matplotlib
    matplotlib.use("TkAgg")   # change to "Qt5Agg" if TkAgg unavailable
    import matplotlib.pyplot as plt
    import matplotlib.animation as animation
    from matplotlib.gridspec import GridSpec
except ImportError:
    print("pip install matplotlib"); sys.exit(1)

# ── CONFIG ────────────────────────────────────────────────────────────────
WINDOW_SECS      = 10      # rolling plot width in seconds
SAMPLE_RATE_HZ   = 100     # expected TX packet rate
BASELINE_FRAMES  = 150     # frames for background calibration
MOTION_THRESHOLD = 5.0     # variance threshold for presence flag
PLOT_INTERVAL_MS = 50      # matplotlib redraw rate (20 fps)
HEATMAP_ROWS     = 80      # spectrogram history rows
# ──────────────────────────────────────────────────────────────────────────

WINDOW_SAMPLES = WINDOW_SECS * SAMPLE_RATE_HZ


def parse_line(line: str):
    """
    Parse one CSI_DATA CSV line.
    Returns (seq, rssi, amplitudes_np_array) or None.

    CSV: CSI_DATA,seq,mac,rssi,noise,len,[i0,q0,i1,q1,...]
    """
    line = line.strip()
    if not line.startswith("CSI_DATA"):
        return None
    try:
        # Split off the bracket section
        bracket_start = line.index("[")
        bracket_end   = line.index("]")
        header = line[:bracket_start].rstrip(",").split(",")
        iq_str = line[bracket_start+1:bracket_end]

        seq  = int(header[1])
        rssi = float(header[3])

        if not iq_str.strip():
            return seq, rssi, np.array([])

        raw = np.array([int(x) for x in iq_str.split(",")], dtype=np.float32)

        # Deinterleave I/Q → complex amplitude per subcarrier
        if len(raw) >= 2:
            I = raw[0::2]
            Q = raw[1::2]
            amp = np.sqrt(I**2 + Q**2)
        else:
            amp = np.abs(raw)

        return seq, rssi, amp

    except (ValueError, IndexError):
        return None


class CSIReader:
    """Background thread — reads serial, fills ring buffers."""

    def __init__(self, port: str, baud: int):
        self.port  = port
        self.baud  = baud
        self._stop = threading.Event()

        self.rssi_buf     = collections.deque(maxlen=WINDOW_SAMPLES)
        self.motion_buf   = collections.deque(maxlen=WINDOW_SAMPLES)
        self.last_amp     = np.zeros(64)   # most recent subcarrier snapshot
        # Spectrogram: rows = time (newest at bottom), cols = subcarriers
        self.heatmap      = np.zeros((HEATMAP_ROWS, 64))

        self._baseline_buf  = []
        self._baseline_done = False
        self._baseline_vec  = None      # per-subcarrier baseline amplitude
        self._n_subcarriers = None      # locked on first valid packet

        self.total_rx   = 0
        self.total_drop = 0
        self._prev_seq  = None
        self.lock       = threading.Lock()

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        print(f"[serial] opening {self.port} @ {self.baud}...")
        try:
            ser = serial.Serial(self.port, self.baud, timeout=1)
        except Exception as e:
            print(f"[serial] FAILED: {e}")
            return

        print("[serial] port open.")
        while not self._stop.is_set():
            try:
                raw = ser.readline()
            except Exception:
                break
            if not raw:
                continue

            parsed = parse_line(raw.decode("utf-8", "ignore"))
            if parsed is None:
                continue

            seq, rssi, amp = parsed
            self.total_rx += 1

            if self._prev_seq is not None and seq > self._prev_seq + 1:
                self.total_drop += seq - self._prev_seq - 1
            self._prev_seq = seq

            with self.lock:
                self._ingest(rssi, amp)

    def _ingest(self, rssi: float, amp: np.ndarray):
        n = len(amp)
        if n == 0:
            return

        # Lock subcarrier width on the first packet that arrives.
        # Every subsequent packet is padded or trimmed to this width
        # so the baseline buffer is always homogeneous and np.mean works.
        if self._n_subcarriers is None:
            self._n_subcarriers = n
            self.last_amp = np.zeros(n, dtype=np.float32)
            self.heatmap  = np.zeros((HEATMAP_ROWS, n), dtype=np.float32)
            print(f"[lock] subcarrier width fixed at {n} "
                  f"({n//2} complex pairs)")

        W = self._n_subcarriers
        vec = np.zeros(W, dtype=np.float32)
        vec[:min(n, W)] = amp[:min(n, W)]

        # ── Phase 1: build per-subcarrier baseline ─────────
        if not self._baseline_done:
            self._baseline_buf.append(vec)   # all same length W — safe to stack
            self.rssi_buf.append(rssi)
            if len(self._baseline_buf) >= BASELINE_FRAMES:
                self._baseline_vec  = np.mean(self._baseline_buf, axis=0)
                self._baseline_done = True
                print(f"[baseline] done  subcarriers={W}"
                      f"  mean_amp={self._baseline_vec.mean():.1f}")
            self.motion_buf.append(0.0)
            return

        # ── Phase 2: detrend + motion score ───────────────
        self.rssi_buf.append(rssi)

        # Both vec and _baseline_vec are width W — no padding needed
        detrend = vec - self._baseline_vec

        # Update spectrogram (roll up, newest row at bottom)
        self.heatmap = np.roll(self.heatmap, -1, axis=0)
        self.heatmap[-1] = detrend

        self.last_amp = detrend

        # Motion = mean variance across subcarriers over last 0.5 s
        half = max(1, SAMPLE_RATE_HZ // 2)
        recent_rows = self.heatmap[-half:]
        score = float(np.mean(np.var(recent_rows, axis=0)))
        self.motion_buf.append(score)

    def stop(self):
        self._stop.set()

    @property
    def baseline_done(self):
        return self._baseline_done


# ── Figure layout ──────────────────────────────────────────────────────────

def dark(ax, ylabel):
    ax.set_facecolor("#111111")
    ax.set_ylabel(ylabel, color="#aaaaaa", fontsize=8)
    ax.tick_params(colors="#777777", labelsize=7)
    for s in ax.spines.values():
        s.set_edgecolor("#333333")


def make_figure():
    fig = plt.figure(figsize=(13, 8), facecolor="#0d0d0d")
    fig.suptitle("WiFi CSI Presence — forest sensor prototype",
                 color="#cccccc", fontsize=12, y=0.97)

    gs = GridSpec(4, 1, figure=fig, hspace=0.5,
                  top=0.92, bottom=0.06, left=0.08, right=0.97)

    # Row 0: raw RSSI
    ax0 = fig.add_subplot(gs[0])
    dark(ax0, "RSSI (dBm)")
    ax0.set_xlim(0, WINDOW_SAMPLES)
    ax0.set_ylim(-100, -20)
    line_rssi, = ax0.plot([], [], color="#4fc3f7", lw=0.8)
    status_txt = ax0.text(0.99, 0.92, "calibrating…",
                          transform=ax0.transAxes,
                          ha="right", va="top", fontsize=7, color="#888888")

    # Row 1: subcarrier amplitude snapshot
    ax1 = fig.add_subplot(gs[1])
    dark(ax1, "Δ amplitude")
    ax1.set_xlabel("subcarrier index", color="#777777", fontsize=7)
    ax1.set_ylim(-60, 60)
    line_amp, = ax1.plot([], [], color="#81c784", lw=0.9)
    ax1.axhline(0, color="#333333", lw=0.5, ls="--")

    # Row 2: spectrogram heatmap
    ax2 = fig.add_subplot(gs[2])
    ax2.set_facecolor("#111111")
    ax2.set_ylabel("time →", color="#aaaaaa", fontsize=8)
    ax2.tick_params(colors="#777777", labelsize=7)
    img = ax2.imshow(
        np.zeros((HEATMAP_ROWS, 64)),
        aspect="auto", origin="upper",
        cmap="inferno", vmin=-20, vmax=20,
        interpolation="nearest")
    ax2.set_xlabel("subcarrier index", color="#777777", fontsize=7)

    # Row 3: motion score
    ax3 = fig.add_subplot(gs[3])
    dark(ax3, "motion score")
    ax3.set_xlim(0, WINDOW_SAMPLES)
    ax3.set_ylim(0, 50)
    line_mot, = ax3.plot([], [], color="#ff8a65", lw=1.0)
    ax3.axhline(MOTION_THRESHOLD, color="#ef5350", lw=1.0, ls="--",
                label=f"threshold ({MOTION_THRESHOLD})")
    ax3.legend(facecolor="#1a1a1a", labelcolor="#aaaaaa", fontsize=7)

    presence_txt = ax3.text(
        0.98, 0.88, "", transform=ax3.transAxes,
        ha="right", va="top", fontsize=13, fontweight="bold")

    return (fig,
            line_rssi, line_amp, img, line_mot,
            presence_txt, status_txt,
            ax0, ax1)


def run(port: str, baud: int):
    reader = CSIReader(port, baud)
    reader.start()

    (fig,
     line_rssi, line_amp, img, line_mot,
     presence_txt, status_txt,
     ax0, ax1) = make_figure()

    x = np.arange(WINDOW_SAMPLES)

    def update(_frame):
        with reader.lock:
            rssi   = list(reader.rssi_buf)
            mot    = list(reader.motion_buf)
            amp    = reader.last_amp.copy()
            heat   = reader.heatmap.copy()
            rx     = reader.total_rx
            drop   = reader.total_drop
            b_done = reader.baseline_done

        # RSSI
        n = len(rssi)
        if n:
            line_rssi.set_data(x[:n], rssi)

        # Subcarrier snapshot
        if len(amp):
            sub_x = np.arange(len(amp))
            line_amp.set_data(sub_x, amp)
            ax1.set_xlim(0, max(len(amp), 1))

        # Spectrogram
        img.set_data(heat)

        # Motion score
        nm = len(mot)
        if nm:
            line_mot.set_data(x[:nm], mot)
            score = mot[-1]
            if score > MOTION_THRESHOLD:
                presence_txt.set_text("● PRESENCE")
                presence_txt.set_color("#ef5350")
            else:
                presence_txt.set_text("○ clear")
                presence_txt.set_color("#4caf50")

        # Status
        if not b_done:
            pct = int(100 * len(reader._baseline_buf) / BASELINE_FRAMES)
            status_txt.set_text(f"calibrating… {pct}%")
        else:
            dp  = 100 * drop / max(1, rx + drop)
            status_txt.set_text(
                f"rx={rx}  drop={drop}({dp:.1f}%)  "
                f"subcarriers={len(amp)}")

        return line_rssi, line_amp, img, line_mot, presence_txt, status_txt

    ani = animation.FuncAnimation(
        fig, update,
        interval=PLOT_INTERVAL_MS,
        blit=True,
        cache_frame_data=False)

    plt.show()
    reader.stop()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="CSI live visualizer")
    ap.add_argument("--port",  required=True)
    ap.add_argument("--baud",  type=int, default=921600)
    args = ap.parse_args()
    run(args.port, args.baud)
