import serial
import time

s = serial.Serial('COM4', 115200, timeout=2)
# clear buffer
s.reset_input_buffer()
s.write(b'~MODELESS STATE\n')
time.sleep(0.5)
lines = s.readlines()
print("Lines received:", len(lines))
for line in lines:
    print(line.decode('utf-8', errors='replace')[:120])
s.close()
