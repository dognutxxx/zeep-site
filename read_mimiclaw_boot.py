import serial
import time
import sys

s = serial.Serial('COM4', 115200, timeout=2)
# Hardware reset via RTS
s.dtr = False
s.rts = True
time.sleep(0.1)
s.rts = False
time.sleep(2.0)

raw = s.read(s.in_waiting or 4000)
# print safely
text = raw.decode('utf-8', errors='replace')
for line in text.splitlines():
    print(line.encode('ascii', errors='replace').decode('ascii'))

s.close()
