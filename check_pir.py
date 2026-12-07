import serial
import time

s = serial.Serial('COM4', 115200, timeout=1)
# Toggle DTR/RTS to reset ESP32 into boot
s.dtr = False
s.rts = True
time.sleep(0.1)
s.rts = False
time.sleep(0.5)

# Wait for boot banner and break
boot = s.read(1000).decode('utf-8', errors='replace')
print("Boot message:", boot)

# send Ctrl-C
s.write(b'\x03\x03')
time.sleep(0.3)
print("After Ctrl-C:", s.read(1000).decode('utf-8', errors='replace'))

s.write(b'print("REPL_ALIVE")\r\n')
time.sleep(0.3)
print("REPL test:", s.read(1000).decode('utf-8', errors='replace'))

s.close()
