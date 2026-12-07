import serial
import time
import sys

s = serial.Serial('COM4', 115200, timeout=1)

# Interrupt and enter raw REPL
s.write(b'\x03\x03')
time.sleep(0.2)
s.reset_input_buffer()
s.write(b'\x01')  # Ctrl-A raw REPL
time.sleep(0.2)
s.read(200)

# Run 40 samples (approx 12 seconds)
script = b"""from machine import Pin
import time
p = Pin(5, Pin.IN)
for i in range(40):
    val = p.value()
    print("PIR_GPIO5:", val)
    time.sleep_ms(300)
"""

s.write(script + b'\x04')

start = time.time()
detected = False
while time.time() - start < 15:
    l = s.readline().decode('utf-8', errors='replace').strip()
    if "PIR_GPIO5:" in l:
        val = l.split(":")[-1].strip()
        if val == "1":
            print(f">>> [{time.strftime('%H:%M:%S')}] [DETECTED MOTION] GPIO 5 = 1")
            detected = True
        else:
            print(f"[{time.strftime('%H:%M:%S')}] [No motion] GPIO 5 = 0")

s.write(b'\x02')  # Ctrl-B exit raw REPL
s.close()

if not detected:
    print("\nResult: Still 0 throughout 12 seconds.")
else:
    print("\nResult: SUCCESS! Detected HIGH (1) from PIR sensor!")
