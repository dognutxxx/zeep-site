import serial
import time
import json

s = serial.Serial('COM4', 115200, timeout=1)
time.sleep(2.5)  # wait for first DHT11 measurement (DHT11 samples every 2s)
s.reset_input_buffer()

print("Testing live temperature & humidity readings from DHT11 on GPIO 4:")
print("------------------------------------------------------------------")

for i in range(5):
    s.write(b'~MODELESS STATE\n')
    line = s.readline().decode('utf-8', errors='replace').strip()
    if '~MODELESS ' in line:
        data = json.loads(line[line.find('~MODELESS ') + len('~MODELESS '):])
        sensor = data.get('sensor', {})
        temp = sensor.get('temperature_c')
        hum = sensor.get('humidity_percent')
        samples = data.get('samples')
        anomaly = data.get('anomaly', {})
        score = anomaly.get('score')
        alarm = anomaly.get('alarm')
        print(f"[{time.strftime('%H:%M:%S')}] Sample #{samples}: Temperature = {temp} C | Humidity = {hum} %RH | Anomaly Score = {score} | Alarm = {alarm}")
    time.sleep(2)

s.close()
