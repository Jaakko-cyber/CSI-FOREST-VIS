#!/usr/bin/env python3
"""
csi_logger.py — Records CSI stream to CSV for offline analysis.
Use this at Oulanka to collect forest baseline data.

Usage:
    python csi_logger.py --port COM4 --out forest_run1.csv
    python csi_logger.py --port /dev/ttyUSB0 --duration 3600

Output columns:
    wall_time_iso, monotonic_s, seq, rssi_dbm, noise_dbm, csi_len,
    amp_mean, amp_std, [raw I/Q bytes as JSON array]

Dependencies:
    pip install pyserial numpy
"""

import argparse
import csv
import datetime
import json
import sys
import time

import numpy as np

try:
    import serial
except ImportError:
    print("pip install pyserial"); sys.exit(1)


def parse_iq(bracket_str: str):
    """Return numpy array of raw I/Q int8 values, or empty array."""
    s = bracket_str.strip("[]")
    if not s:
        return np.array([], dtype=np.int8)
    return np.array([int(x) for x in s.split(",")], dtype=np.int8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port",     required=True)
    ap.add_argument("--baud",     type=int, default=921600)
    ap.add_argument("--out",      default=None)
    ap.add_argument("--duration", type=float, default=0,
                    help="Stop after N seconds (0 = until Ctrl+C)")
    ap.add_argument("--raw",      action="store_true",
                    help="Include raw I/Q bytes in CSV (large files)")
    args = ap.parse_args()

    ts_str   = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = args.out or f"csi_{ts_str}.csv"

    print(f"Opening {args.port} @ {args.baud}...")
    try:
        ser = serial.Serial(args.port, args.baud, timeout=1)
    except Exception as e:
        print(f"OPEN FAILED: {e}"); sys.exit(1)

    print(f"Logging to {out_path}  (Ctrl+C to stop)")

    start_wall = time.monotonic()
    count   = 0
    dropped = 0
    prev_seq = None

    cols = ["wall_time_iso", "monotonic_s", "seq",
            "rssi_dbm", "noise_dbm", "csi_len", "amp_mean", "amp_std"]
    if args.raw:
        cols.append("iq_bytes")

    with open(out_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(cols)

        try:
            while True:
                if args.duration and \
                   (time.monotonic() - start_wall) >= args.duration:
                    print("\nDuration reached.")
                    break

                raw = ser.readline()
                if not raw:
                    continue

                text = raw.decode("utf-8", "ignore").strip()
                if not text.startswith("CSI_DATA"):
                    continue

                try:
                    bstart = text.index("[")
                    bend   = text.index("]")
                    header = text[:bstart].rstrip(",").split(",")
                    iq_str = text[bstart:bend+1]

                    seq   = int(header[1])
                    rssi  = int(header[3])
                    noise = int(header[4])
                    clen  = int(header[5])
                except (ValueError, IndexError):
                    continue

                iq  = parse_iq(iq_str)
                if len(iq) >= 2:
                    I   = iq[0::2].astype(np.float32)
                    Q   = iq[1::2].astype(np.float32)
                    amp = np.sqrt(I**2 + Q**2)
                else:
                    amp = np.abs(iq).astype(np.float32)

                amp_mean = float(amp.mean()) if len(amp) else 0.0
                amp_std  = float(amp.std())  if len(amp) else 0.0

                if prev_seq is not None and seq > prev_seq + 1:
                    dropped += seq - prev_seq - 1
                prev_seq = seq

                now = time.monotonic()
                iso = datetime.datetime.now().isoformat(timespec="milliseconds")
                row = [iso, f"{now - start_wall:.4f}",
                       seq, rssi, noise, clen,
                       f"{amp_mean:.3f}", f"{amp_std:.3f}"]
                if args.raw:
                    row.append(json.dumps(iq.tolist()))

                writer.writerow(row)
                count += 1

                if count % 500 == 0:
                    el  = now - start_wall
                    rate = count / el if el > 0 else 0
                    dp   = 100 * dropped / max(1, count + dropped)
                    print(f"  {count:7d} samples  {el:7.1f}s  "
                          f"{rate:.1f} Hz  drop={dropped}({dp:.1f}%)  "
                          f"rssi={rssi} dBm  subcarriers={len(amp)}")

        except KeyboardInterrupt:
            print("\nInterrupted.")

    el = time.monotonic() - start_wall
    print(f"\nDone. {count} samples in {el:.1f}s → {out_path}")
    if dropped:
        print(f"  Dropped packets: {dropped} "
              f"({100*dropped/max(1,count+dropped):.1f}%)")


if __name__ == "__main__":
    main()
