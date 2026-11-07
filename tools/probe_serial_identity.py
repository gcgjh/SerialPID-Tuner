"""抓串口原始字节，先确认对面到底是什么板，再决定发不发 PING。

用法：
    python tools/probe_serial_identity.py [COMx]

不传端口时取 list_ports 的第一个，并打印 VID:PID。DTR/RTS 显式设为无效电平，
并把这两个状态写进输出——ESP32 下载电路会用它们控制 EN/IO0。
"""
import sys
import time

import serial
from serial.tools import list_ports

port = sys.argv[1] if len(sys.argv) > 1 else None
if port is None:
    ports = list(list_ports.comports())
    if not ports:
        raise SystemExit("no serial port")
    port = ports[0].device
    hwid = ports[0].hwid
else:
    hwid = next((p.hwid for p in list_ports.comports() if p.device == port), "?")

s = serial.Serial(port, 115200, timeout=0.2)
s.dtr = False
s.rts = False
time.sleep(0.2)
s.reset_input_buffer()

raw = bytearray()
t = time.time()
while time.time() - t < 3.0:
    d = s.read(256)
    if d:
        raw.extend(d)
s.close()

print("PORT", port, "HWID", hwid, "DTR", False, "RTS", False, "BYTES", len(raw))
text = bytes(raw).decode("utf-8", errors="replace")
for line in text.splitlines():
    if line.strip():
        print(line)

low = text.lower()
if "esp_image" in low or "esp-rom" in low or "rst:0x" in low:
    print("TARGET_HINT ESP32 (ESP-IDF bootloader log)")
elif b"\xaa\x55" in raw:
    print("TARGET_HINT SerialPID frame stream (AA55 found)")
else:
    print("TARGET_HINT unknown (no ESP-IDF log, no AA55 frame)")
