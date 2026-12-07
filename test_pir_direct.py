import serial
import time

s = serial.Serial('COM4', 115200, timeout=1)

# Step 1: Send Ctrl+C multiple times to kill the running main.start()
print("Interrupting running loop...")
for _ in range(5):
    s.write(b'\x03')
    time.sleep(0.1)

time.sleep(0.5)
s.reset_input_buffer()

# Step 2: Test if we are in REPL
s.write(b'print("REPL_READY")\r\n')
time.sleep(0.3)
resp = s.read(s.in_waiting or 500).decode('utf-8', errors='replace')
print("REPL Response:", resp)

if "REPL_READY" in resp:
    print("SUCCESS: REPL is alive!")
    # Check GPIO 5 directly
    test_code = (
        b"from machine import Pin\r\n"
        b"import time\r\n"
        b"pir = Pin(5, Pin.IN)\r\n"
        b"for i in range(20):\r\n"
        b"    print('VAL:', pir.value())\r\n"
        b"    time.sleep(0.5)\r\n"
    )
    s.write(test_code)
    time.sleep(11)
    results = s.read(s.in_waiting or 2000).decode('utf-8', errors='replace')
    print("--- 10-SECOND PIN 5 READINGS ---")
    vals = [line for line in results.splitlines() if 'VAL:' in line]
    print("\n".join(vals))
else:
    print("Could not enter REPL cleanly.")

s.close()
