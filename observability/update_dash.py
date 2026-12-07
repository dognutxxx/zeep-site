import json

path = r'c:\Users\User\Desktop\katgpt\katgpt-rs\examples\iot_esp32s3\observability\grafana\provisioning\dashboards\json\iot-overview.json'
with open(path, 'r', encoding='utf-8') as f:
    data = json.load(f)

data['version'] = data.get('version', 1) + 1

for panel in data.get('panels', []):
    if panel.get('id') == 5:
        panel['title'] = 'Transmission efficiency: Samples vs Transmissions'
        panel['description'] = 'เปรียบเทียบจำนวนครั้งที่เซนเซอร์อ่านค่าจริง (samples) กับจำนวนแพ็กเก็ตที่ส่งออกจริง (logical_messages)'
        for target in panel.get('targets', []):
            target['query'] = 'from(bucket: "iot") |> range(start: v.timeRangeStart, stop: v.timeRangeStop) |> filter(fn: (r) => r._measurement == "iot_reading" and (r._field == "samples" or r._field == "logical_messages" or r._field == "max_error"))'

with open(path, 'w', encoding='utf-8') as f:
    json.dump(data, f, indent=4, ensure_ascii=False)

print('Updated successfully. Version:', data['version'])
