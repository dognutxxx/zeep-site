import serial
import time

s = serial.Serial('COM4', 115200, timeout=1)

# Step 1: Interrupt and enter raw REPL
s.write(b'\x03\x03')
time.sleep(0.3)
s.reset_input_buffer()
s.write(b'\x01')  # Ctrl-A raw REPL
time.sleep(0.2)
s.read(s.in_waiting or 100)

# Step 2: Upload new config.py content
with open('examples/iot_esp32s3/config.py', 'rb') as f:
    config_content = f.read()

upload_code = (
    b"with open('config.py', 'wb') as f:\n"
    b"    f.write(" + repr(config_content).encode('utf-8') + b")\n"
)

s.write(upload_code + b'\x04')
time.sleep(0.5)
resp = s.read(s.in_waiting or 500).decode('utf-8', errors='replace')
print("Config update response:", resp)

# Step 3: Soft reset with Ctrl-D to start main.py cleanly
s.write(b'\x02')  # Exit raw REPL
time.sleep(0.1)
s.write(b'\x04')  # Soft reset
time.sleep(1.0)

boot = s.read(s.in_waiting or 1000).decode('utf-8', errors='replace')
print("Boot message after reset:\n", boot)

s.close()
