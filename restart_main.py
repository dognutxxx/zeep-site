import serial
import time

s = serial.Serial('COM4', 115200, timeout=1)
# Soft reset to restart main.py
s.write(b'\x03\x03')
time.sleep(0.2)
s.write(b'\x04')  # Ctrl-D soft reboot
time.sleep(1.0)
out = s.read(s.in_waiting or 1000).decode('utf-8', errors='replace')
print(out)
s.close()
