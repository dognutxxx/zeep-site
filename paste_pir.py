import serial
import time

s = serial.Serial('COM4', 115200, timeout=2)
# send Ctrl-C
s.write(b'\x03\x03')
time.sleep(0.3)
s.reset_input_buffer()

# enter paste mode with Ctrl-E
s.write(b'\x05')
time.sleep(0.2)
code = b"""
from machine import Pin
import time
pir = Pin(5, Pin.IN)
for i in range(25):
    print("GPIO5:", pir.value())
    time.sleep_ms(300)
"""
s.write(code.strip() + b'\r\n')
time.sleep(0.2)
# exit paste mode with Ctrl-D
s.write(b'\x04')

start = time.time()
while time.time() - start < 10:
    line = s.readline().decode('utf-8', errors='replace').strip()
    if line:
        print(line)

s.close()
