import serial
import time
import json

s = serial.Serial('COM4', 115200, timeout=1)
print("Monitoring PIR pin status from ESP32 for 10 seconds...")
print("Please wave your hand in front of the HC-SR501 sensor...")

start_time = time.time()
last_val = None

while time.time() - start_time < 10:
    s.write(b'~MODELESS STATE\n')
    line = s.readline().decode('utf-8', errors='replace').strip()
    if line.startswith('~MODELESS '):
        try:
            data = json.loads(line[len('~MODELESS '):])
            pir_high = data.get('pir_high')
            samples = data.get('samples')
            if pir_high != last_val:
                print(f"[{time.strftime('%H:%M:%S')}] PIR State Changed -> pir_high = {pir_high} (Samples: {samples})")
                last_val = pir_high
            else:
                print(f"[{time.strftime('%H:%M:%S')}] pir_high = {pir_high}")
        except Exception as e:
            pass
    time.sleep(1)

s.close()
