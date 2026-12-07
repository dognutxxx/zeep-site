from PIL import Image, ImageDraw, ImageFont

W, H = 2200, 1500
img = Image.new('RGB', (W, H), 'white')
d = ImageDraw.Draw(img)
font_path = r'C:\Windows\Fonts\LeelawUI.ttf'
try:
    font = ImageFont.truetype(font_path, 28)
    small = ImageFont.truetype(font_path, 23)
    title = ImageFont.truetype(font_path, 38)
except OSError:
    font = small = title = ImageFont.load_default()

d.text((70, 35), 'ESP32-S3 IoT — Sequence Diagram การไหลของข้อมูล', fill='#111827', font=title)
names = ['DHT11\nGPIO4', 'ESP32-S3\nMicroPython', 'Relay/Fan\nGPIO6/7', 'Alarm LED\nGPIO17', 'Computer\nunified_bridge.py', 'InfluxDB\n:8086', 'Grafana\n:3000', 'Telegram/NVIDIA']
xs = [130, 410, 690, 930, 1210, 1500, 1740, 1990]
top, bottom = 120, 1420
for x, n in zip(xs, names):
    d.rounded_rectangle((x-95, top, x+95, top+70), 10, fill='#e8f0fe', outline='#3568a8', width=2)
    for j, line in enumerate(n.split('\n')):
        box = d.textbbox((0,0), line, font=small)
        d.text((x-(box[2]-box[0])/2, top+10+j*27), line, fill='#102a43', font=small)
    d.line((x, top+70, x, bottom), fill='#9aa7b5', width=2)

def arrow(y, a, b, text, color='#1f2937'):
    x1, x2 = xs[a], xs[b]
    if x1 < x2:
        d.line((x1, y, x2, y), fill=color, width=3)
        d.polygon([(x2,y),(x2-14,y-8),(x2-14,y+8)], fill=color)
    else:
        d.line((x1, y, x2, y), fill=color, width=3)
        d.polygon([(x2,y),(x2+14,y-8),(x2+14,y+8)], fill=color)
    box = d.textbbox((0,0), text, font=small)
    d.text(((x1+x2)//2-(box[2]-box[0])//2, y-34), text, fill=color, font=small)

arrow(210, 0, 1, 'temperature, humidity')
arrow(270, 1, 2, 'Fan1/Fan2 GPIO')
arrow(330, 1, 3, 'alarm GPIO')
d.text((90, 370), 'บนบอร์ด: sample_loop()', fill='#0f766e', font=font)
d.text((90, 415), 'Frozen MAD + latent inference + KARC + EventGate', fill='#374151', font=small)
d.text((135, 520), '≥36°C: Fan1+Fan2   |   ≥34°C: Fan1   |   <32°C: OFF', fill='#0f766e', font=small)
d.text((135, 555), 'actual ≥34°C: LED กระพริบ   |   ไม่มี cloud inference', fill='#0f766e', font=small)
d.text((90, 660), 'USB Serial / COM4 (115200 baud)', fill='#7c3aed', font=font)
arrow(725, 4, 1, '~MODELESS STATE')
arrow(790, 1, 4, '~MODELESS {JSON state}')
d.text((1130, 835), 'poll ทุก 1 วินาที', fill='#7c3aed', font=small)
d.text((90, 900), 'บนคอม: เลือกเฉพาะ event/heartbeat ที่ telemetry.send = true', fill='#374151', font=font)
arrow(970, 4, 5, 'POST iot_reading / Line Protocol')
arrow(1035, 5, 6, 'Flux query / dashboard')
arrow(1100, 7, 4, 'fan control / alerts')
arrow(1165, 4, 1, '~MODELESS CONTROL', color='#b45309')
d.text((90, 1260), 'หมายเหตุ: InfluxDB อยู่บนคอม ไม่ได้อยู่บน ESP32-S3', fill='#b91c1c', font=font)
d.text((90, 1310), 'hold sample จะไม่ถูกเขียนซ้ำ; timestamp ของ InfluxDB ใช้เวลาจากคอม', fill='#374151', font=small)
img.save('sequence_data_flow.png', 'PNG', optimize=True)
