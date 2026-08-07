#!/usr/bin/env python3
"""
csi_diag.py — Raw serial diagnostic for CSI pipeline.
Verifies data is flowing before running the visualizer.

Usage:
    python csi_diag.py --port COM4
    python csi_diag.py --port /dev/ttyUSB0 --baud 921600 --lines 50
"""

import argparse
import sys

try:
    import serial
except ImportError:
    print("Missing dependency: pip install pyserial")
    sys.exit(1)

ap = argparse.ArgumentParser()
ap.add_argument("--port",  required=True)
ap.add_argument("--baud",  type=int, default=115200)
ap.add_argument("--lines", type=int, default=400)
args = ap.parse_args()

print(f"\nOpening {args.port} @ {args.baud} baud ...")
try:
    ser = serial.Serial(args.port, args.baud, timeout=1)
except Exception as e:
    print(f"\nOPEN FAILED: {e}")
    if "denied" in str(e).lower() or "permission" in str(e).lower():
        print("→ Another program (idf.py monitor, a prior run) still holds "
              "the port. Close it first.")
    sys.exit(1)

print(f"Port open. Capturing {args.lines} lines (Ctrl+C to stop early)...\n")

seen_any = False
seen_csi = False
rssi_vals = []
lengths   = []
n = 0

try:
    while n < args.lines:
        raw = ser.readline()
        if not raw:
            print("  <timeout: no bytes this second>")
            continue

        seen_any = True
        n += 1
        text = raw.decode("utf-8", "ignore").rstrip()
        tag  = ""

        if text.startswith("CSI_DATA"):
            seen_csi = True
            tag = "  <-- CSI"
            parts = text.split(",")
            # CSI_DATA,seq,mac,rssi,noise,len,[...]
            if len(parts) >= 6:
                try:
                    rssi_vals.append(int(parts[3]))
                    lengths.append(int(parts[5]))
                except ValueError:
                    pass

        print(f"[{n:3}] {text[:110]}{tag}")

except KeyboardInterrupt:
    print("\n(interrupted)")

print("\n─── summary ─────────────────────────────────────────────────")
print(f"  Bytes received   : {seen_any}")
print(f"  CSI_DATA lines   : {len(rssi_vals)}")
if rssi_vals:
    print(f"  RSSI range       : {min(rssi_vals)} … {max(rssi_vals)} dBm")
    print(f"  CSI len range    : {min(lengths)} … {max(lengths)} bytes")
    print(f"  Subcarrier pairs : {min(lengths)//2} … {max(lengths)//2}")

print()
if not seen_any:
    print(">> NOTHING on port. Check:")
    print("   1. Correct COM? (Device Manager / ls /dev/ttyUSB*)")
    print("   2. Receiver is powered and flashed.")
    print("   3. No other program holds the port.")
elif not seen_csi:
    print(">> Bytes arrive but no CSI_DATA. Possible causes:")
    print("   1. Baud mismatch — try --baud 115200 to confirm, then fix sdkconfig.")
    print("   2. Receiver not associated yet — is transmitter running?")
    print("   3. Monitoring the wrong COM (transmitter instead of receiver).")
else:
    print(">> CSI_DATA flowing. Run csi_visualizer.py next.")
