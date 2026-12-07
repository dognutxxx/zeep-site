import serial
import time

s = serial.Serial('COM4', 115200, timeout=1)

# Interrupt and enter raw REPL
s.write(b'\x03\x03')
time.sleep(0.3)
s.reset_input_buffer()
s.write(b'\x01')  # Ctrl-A raw REPL
time.sleep(0.2)
s.read(200)

code = b"""
import dht
from machine import Pin
import time

sensor = dht.DHT11(Pin(4))
for i in range(5):
    try:
        sensor.measure()
        print("READING:", sensor.temperature(), sensor.humidity())
    except Exception as e:
        print("ERR:", type(e).__name__, e)
    time.sleep(1.5)
"""

s.write(code.strip() + b'\x04')
start = time.time()
while time.time() - start < 10:
    l = s.readline().decode('utf-8', errors='replace').strip()
    if l:
        print(l)

s.write(b'\x02')  # Exit raw REPL
s.close()
