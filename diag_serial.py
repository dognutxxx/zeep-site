import serial
import time

s = serial.Serial('COM4', 115200, timeout=1)
s.reset_input_buffer()
s.write(b"~MODELESS STATE\n")
time.sleep(0.5)
raw = s.read(s.in_waiting or 100)
print("IN WAITING:", len(raw))
print("RAW REPR:", repr(raw[:300]))
s.close()
