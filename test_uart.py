import serial
import time

s = serial.Serial('COM4', 115200, timeout=1)
# Reset board cleanly
s.dtr = False
s.rts = True
time.sleep(0.1)
s.rts = False
time.sleep(1.0)

print("Listening on COM4 for 5 seconds...")
start = time.time()
while time.time() - start < 5:
    if s.in_waiting:
        data = s.read(s.in_waiting)
        print(data.decode('utf-8', errors='replace'), end='')
    time.sleep(0.1)

print("\n--- Try sending a newline ---")
s.write(b"\r\n")
time.sleep(1)
if s.in_waiting:
    print("Response:", s.read(s.in_waiting).decode('utf-8', errors='replace'))
else:
    print("No response on COM4 (Native UART).")

s.close()
