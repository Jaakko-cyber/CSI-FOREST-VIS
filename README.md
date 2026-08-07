<< CURRENTLY THE PROJECT SITS IN 'CSI_FULL' FOLDER >>

# WiFi CSI Presence Pipeline
## Forest sensor / art installation — full CSI version

```
transmitter/        ESP-IDF project — flash to TX ESP32 (no USB after flash)
receiver/           ESP-IDF project — flash to RX ESP32 (stays plugged in)
python/
  csi_diag.py       Step 1: verify data is flowing
  csi_visualizer.py Step 2: live 4-panel plot + presence flag
  csi_logger.py     Step 3: record to CSV (Oulanka forest sessions)
```

---

## Hardware

```
[TX ESP32] ── WiFi AP ch6 "CSI_TX" ──> [RX ESP32] ──USB──> [laptop]
  battery/brick                          USB → COM4 / /dev/ttyUSB0
```

**Boot order: power TX first (~3 s), then RX.**

---

## Build & flash

```bash
cd esp/esp-idf
```
```
./export.ps1
```

### Fix baud rate first (navigate to the right folder depending what you want to flash on the board)

```
cd ..
cd csi_full/transmitter
-- or --
cd csi_full/transmitter
```

```
idf.py menuconfig
→ Component config → ESP System Settings → UART console baud rate → 921600
&
→ Component config → WiFI → WiFi CSI (ENABLE THIS)
```

### Flash transmitter
```bash
cd transmitter
idf.py set-target esp32
idf.py build flash
# Disconnect and attach to battery
```

### Flash receiver
```bash
cd receiver
idf.py set-target esp32
idf.py build flash
# Leave connected to laptop
```

---

## Python pipeline

```bash
pip install pyserial matplotlib numpy
```

### Step 1 — Verify data flow (replace PORT with what ever com port your your USD-device is attached to ie. 'COM4')
```bash
python python/csi_diag.py --port PORT
```
Healthy output includes lines like:
```
CSI_DATA,42,30:c9:22:13:09:e8,-62,-95,128,[12,-4,8,...]  <-- CSI
```

### Step 2 — Live visualizer
```bash
python python/csi_visualizer.py --port COM4
```

Four panels:
- **RSSI** — raw signal level rolling 10 s
- **Subcarrier snapshot** — baseline-subtracted amplitude per subcarrier
- **Spectrogram** — rolling 2D heatmap (time × subcarrier)
- **Motion score** — variance across subcarriers + PRESENCE/clear flag

First 150 frames (~1.5 s) auto-calibrate baseline. Stand clear during this.

### Step 3 — Logger (forest data collection)
```bash
python python/csi_logger.py --port COM4 --out forest_wind.csv --duration 3600
```
Columns: `wall_time_iso, monotonic_s, seq, rssi_dbm, noise_dbm, csi_len, amp_mean, amp_std`
Add `--raw` to include full I/Q byte arrays (large files).

---

## Ring-buffer memory budget

| Parameter | Value | RAM cost |
|---|---|---|
| `CSI_BUF_BYTES` | 128 | payload per entry |
| `sizeof(csi_msg_t)` | ~148 B | total struct size |
| `CSI_QUEUE_LEN` | 32 | queue depth |
| **Total queue RAM** | **~4.7 KB** | of ~300 KB available |

At 100 Hz the print task drains one entry every 10 ms; printing takes ~3-4 ms at 921600 baud, leaving a comfortable margin. Raise `CSI_QUEUE_LEN` to 64 if you push above 200 Hz.

---

## Tuning

| Parameter | Location | Default | Effect |
|---|---|---|---|
| `PACKET_RATE_HZ` | transmitter/main/main.c | 100 | CSI sample rate |
| `CSI_QUEUE_LEN` | receiver/main/main.c | 32 | ESP32 queue depth |
| `CSI_BUF_BYTES` | receiver/main/main.c | 128 | Bytes stored per packet |
| `BASELINE_FRAMES` | csi_visualizer.py | 150 | Calibration length |
| `MOTION_THRESHOLD` | csi_visualizer.py | 5.0 | Presence sensitivity |
| `HEATMAP_ROWS` | csi_visualizer.py | 80 | Spectrogram history depth |

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Nothing on port | Wrong COM / not powered | Device Manager / `ls /dev/tty*` |
| Garbled text | Baud mismatch | Set sdkconfig to 921600 |
| No CSI after boot | TX not running / wrong channel | Boot TX first; check `#define` values |
| RX never associates | SSID/password mismatch | Verify `WIFI_SSID`/`WIFI_PASS` match |
| High drop % | Print task can't keep up | Raise `CSI_QUEUE_LEN` |
| Checksum warning | Stale flash | `idf.py erase-flash` then reflash |
| `amp=[]` in logs | Empty CSI payload | Check `lltf_en = true` in csi_config |
