import serial
import time
import json

s = serial.Serial('COM4', 115200, timeout=1)

# Hardware reset via RTS
s.dtr = False
s.rts = True
time.sleep(0.1)
s.rts = False
time.sleep(2.0)

s.reset_input_buffer()
print("Reading firmware state via Serial:")

for i in range(5):
    s.write(b'~MODELESS STATE\n')
    time.sleep(0.3)
    raw = s.read(s.in_waiting or 100).decode('utf-8', errors='replace')
    for line in raw.splitlines():
        if '~MODELESS ' in line:
            try:
                data = json.loads(line[line.find('~MODELESS ') + len('~MODELESS '):])
                sensor = data.get('sensor', {})
                latent = data.get('latent', {})
                frozen = data.get('latent_snapshot', {})
                print(f"Sample #{data.get('samples')}: Temp = {sensor.get('temperature_c')} C | Hum = {sensor.get('humidity_percent')} %RH | Latent = {latent.get('label')} ({latent.get('dimension')}D) | Snapshot = {frozen.get('status')} | Heap = {data.get('heap_free')} B")
            except Exception as e:
                pass
    time.sleep(1.5)

s.close()
