#!/usr/bin/env python3
"""
csi_diag.py — Dumb serial diagnostic. No matplotlib, no threads.
Prints exactly what's coming off the port so we can see where it breaks.

    python csi_diag.py --port COM4
"""
import argparse, sys
try:
    import serial
except ImportError:
    print("pip install pyserial"); sys.exit(1)

ap = argparse.ArgumentParser()
ap.add_argument("--port", required=True)
ap.add_argument("--baud", type=int, default=115200)
args = ap.parse_args()

print(f"Opening {args.port} @ {args.baud} ...")
try:
    ser = serial.Serial(args.port, args.baud, timeout=1)
except Exception as e:
    print(f"OPEN FAILED: {e}")
    print("If 'Access is denied' or 'PermissionError': another program "
          "(idf.py monitor, Arduino, a previous run) still holds the port.")
    sys.exit(1)

print("Port open. Reading 30 lines (Ctrl+C to stop)...\n")
seen_any = False
seen_csi = False
n = 0
try:
    while n < 30:
        raw = ser.readline()
        if not raw:
            print("  <timeout: no bytes this second>")
            continue
        seen_any = True
        n += 1
        text = raw.decode("utf-8", "ignore").rstrip()
        tag = ""
        if "CSI_DATA" in text:
            seen_csi = True
            tag = "  <-- CSI"
        # show first 100 chars so long CSI lines don't flood
        print(f"[{n:2}] {text[:100]}{tag}")
except KeyboardInterrupt:
    pass

print("\n--- summary ---")
print(f"bytes received at all : {seen_any}")
print(f"CSI_DATA lines seen   : {seen_csi}")
if not seen_any:
    print(">> Nothing on the port. Wrong COM number, or the board isn't "
          "powered / not the receiver. Check Device Manager for the right COMx.")
elif not seen_csi:
    print(">> Bytes arrive but no CSI_DATA. Likely a BAUD mismatch (garbled "
          "text?) or the receiver never associated. Try --baud 921600.")
else:
    print(">> CSI_DATA is arriving fine. The plotting script should work — "
          "make sure no monitor holds the port and --port matches exactly.")
