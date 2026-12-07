# เตรียม ESP32-S3

บอร์ดที่ติดตั้งจริงตรวจพบเป็น ESP32-S3 revision 0.2, flash 16 MB, embedded
Octal PSRAM 8 MB ผ่าน FTDI COM4 จึงใช้ firmware generic S3 Octal-SPIRAM
v1.27.0 ยังคงตั้ง `ADC_PIN = None` เพราะไม่ทราบรุ่น development board/pinout
และไม่สมมติว่ามีจอ ไมโครโฟน หรือเซนเซอร์ใด โหมด synthetic ใช้บอร์ด สาย USB
data และอุปกรณ์เปิดเบราว์เซอร์เท่านั้น

## 1. เลือก firmware ให้ตรงบอร์ด

ชุดนี้ใช้ API ของ MicroPython **v1.27.0** เลือก firmware สำหรับชื่อบอร์ดตรงรุ่นจาก [MicroPython ESP32-S3 downloads](https://micropython.org/download/?mcu=esp32s3) หากเป็น generic board ให้ตรวจ module/flash/PSRAM แล้วเลือก variant ตาม [ESP32_GENERIC_S3](https://micropython.org/download/ESP32_GENERIC_S3/) เช่น octal PSRAM ต้องตรวจว่าเป็น octal จริง ไม่เลือกจากชื่อ ESP32-S3 อย่างเดียว

ถ้าบอร์ดมี MicroPython ใช้งานอยู่แล้ว ให้ข้ามการ erase/flash และสำรอง `main.py`, `config.py` หรือไฟล์ชื่อเดียวกันก่อนคัดลอกชุดนี้ การ erase ด้านล่างลบข้อมูลเดิมทั้งหมด

ติดตั้งเครื่องมือบน PC และเปลี่ยน `COM9` เป็นพอร์ตจริงของบอร์ด:

```powershell
python -m pip install mpremote esptool
python -m mpremote connect list
python -m esptool --chip esp32s3 --port COM9 flash-id
python -m esptool --chip esp32s3 --port COM9 read-flash 0 ALL esp32-before-experiment.bin
```

สำหรับการติดตั้งใหม่ หลังสำรองสำเร็จแล้ว ใช้ชื่อ `.bin` ที่ดาวน์โหลดจริงแทน `firmware.bin`:

```powershell
python -m esptool --chip esp32s3 --port COM9 erase-flash
python -m esptool --chip esp32s3 --port COM9 --baud 460800 write-flash 0 firmware.bin
```

offset นี้สำหรับ image ESP32-S3 ตามหน้า download เท่านั้น หากใช้ firmware คนละชนิดให้ทำตามคำสั่งของรุ่นนั้น รายละเอียด read/write/erase อยู่ใน [Espressif esptool](https://docs.espressif.com/projects/esptool/en/latest/esp32s3/esptool/basic-commands.html)

## 2. คัดลอกโค้ดและตรวจบนบอร์ด

เปิด PowerShell ที่ `examples/iot_esp32s3`:

```powershell
python -m mpremote connect COM9 fs cp core.py scenarios.py rest_monitor.py lab.py config.py index.html :
python -m mpremote connect COM9 run device_check.py
```

ต้องเห็น JSON ว่า assertions passed พร้อมชื่อ MCU/firmware และค่าที่วัดจริง ถ้า check ล้มเหลว ให้แก้ก่อนสาธิต ตัวตรวจนี้ปฏิเสธ CPython และบอร์ดที่ชื่อไม่ใช่ ESP32-S3 ไม่ต้อง upload `benchmark.py`, `simulator.py` หรือไฟล์ทดสอบขึ้นบอร์ด

จากนั้นติดตั้ง entry point และ hard reset:

```powershell
python -m mpremote connect COM9 fs cp main.py :main.py
python -m mpremote connect COM9 reset
```

หากต้องตรวจบันทึก serial โดยไม่หยุดโปรแกรม ใช้ `python -m mpremote connect COM9 repl` การส่งคำสั่งอื่นของ mpremote อาจ interrupt/reset โปรแกรม ระบุโหมดที่ใช้ทุกครั้งในผลวัด ดู [mpremote reference](https://docs.micropython.org/en/v1.27.0/reference/mpremote.html)

## 3. เปิดหน้าแสดงผล

เชื่อม Wi-Fi **Modelless-Lab**, password **modelless-demo** แล้วเปิด `http://192.168.4.1` หรือ IP ที่ serial พิมพ์ออกมา พาสเวิร์ดเปลี่ยนได้ใน `config.py` เครือข่ายนี้ไม่มี upstream internet; หากโทรศัพท์สลับไปเครือข่ายอื่น ให้เลือกคงการเชื่อมต่อ Wi-Fi นี้

หน้าเว็บบนบอร์ดแสดง **ON DEVICE · ESP32-S3** โหมดเริ่มต้นยังเป็น GENERATED INPUT ไม่ใช่เซนเซอร์จริง ตัว sampler ทำงานแม้ไม่มีเบราว์เซอร์เชื่อมต่อ ตั้งใจรองรับผู้สาธิต 1–2 เครื่อง ไม่ใช่ public multi-user service การตั้ง AP ใช้ [WLAN API](https://docs.micropython.org/en/v1.27.0/library/network.WLAN.html)

## 4. เพิ่มสัญญาณจริงแบบง่าย (ทางเลือก)

เลือก pin ADC1 ที่ว่างและถูกนำออกมาที่ header **จาก schematic ของบอร์ดจริง** สำหรับ ESP32-S3 โค้ดยอมรับ GPIO1..10 ห้ามอนุมานว่า GPIO ที่เลขตรงกันใช้ได้ทุก development board

ตัวอย่างวงจร potentiometer 10 kΩ: ปลายสองข้างต่อ 3V3 กับ GND; ขากลางต่อ pin ADC1 ที่เลือก ใช้ ground ร่วมกัน ป้อนเฉพาะระดับแรงดันที่บอร์ดรับได้ ห้ามต่อ 5 V เข้า ADC การอ่านใกล้ปลายช่วงอาจ saturate; ค่าที่ชุดนี้ใช้คือ `read_u16()/65535` ไม่ใช่โวลต์ที่สอบเทียบแล้ว

แก้ `ADC_PIN` ใน `config.py` คัดลอกไฟล์ใหม่แล้ว reset จากนั้นเลือก ADC บนหน้าเว็บ `ATTN_11DB` และ `read_u16()` อ้างอิง [MicroPython ESP32 quick reference](https://docs.micropython.org/en/v1.27.0/esp32/quickref.html#adc-analog-to-digital-conversion) ควรทดสอบ ground/midrange ก่อนเก็บข้อมูลและจดการต่อสายจริง

หากมี IMU, microphone หรือ temperature sensor ต้องเขียน adapter และตรวจการ normalize ใหม่ ชุดนี้ยังไม่มี driver ของอุปกรณ์เหล่านั้น

## 5. ตรวจสถานที่จัดแสดง

- Cold boot จาก USB power ต้องสร้าง AP และเปิดหน้าเว็บได้
- เลือก normal แล้วเก็บ baseline ให้ครบก่อนสร้างเหตุการณ์
- ทดลอง single/double/hold/unknown, เปลี่ยน source แล้ว baseline ต้องเริ่มใหม่
- ปิดเบราว์เซอร์และเปิดใหม่ sample counter ต้องเดินต่อ
- เก็บ `device_check.py` output และ raw CSV; ทดลองเปิดต่อเนื่อง 30 นาที ดู error/overruns/heap และ Wi-Fi reconnect
- ทดสอบบนจอจริงทั้ง desktop/mobile ก่อนวันงาน ยังไม่ได้ทำ visual browser QA ในสภาพแวดล้อมที่สร้างชุดนี้ เพราะไม่มี browser connector

หาพอร์ตไม่พบ: ตรวจสาย USB data/driver/USB connector ที่เลือก ปิด terminal ที่จับพอร์ตอยู่ แล้วทำ bootloader sequence ตามคู่มือบอร์ด หาก firmware บูตไม่ได้ตรวจ variant ก่อน ไม่เขียนทับ pin/flash settings แบบเดาสุ่ม

เอกสารทางการตรวจเมื่อ 2026-09-05; ติดตั้ง firmware, ตรวจอัลกอริทึมบน MCU,
และตรวจสถานะ AP แล้ว ผลละเอียดอยู่ใน [VALIDATION.md](VALIDATION.md) การทดสอบ
หน้าเว็บจากโทรศัพท์, ADC และ soak test ยังต้องทำ


## Rest Environment Monitor firmware

The Rest Environment Monitor adds `rest_monitor.py`; upload it with the other
firmware files. DHT11 remains on GPIO4. Leave `PIR_PIN`, `BUTTON_PIN`, and
`BUZZER_PIN` as `None` until their wires are verified. The rest UI still works
from USB with DHT11; PIR activity requires setting `PIR_PIN` to the confirmed
signal GPIO and restarting the board.

When updating a board that is running the USB bridge, first stop the bridge so
it releases the serial port. If `mpremote` cannot enter raw REPL, reset the
board into a known MicroPython REPL before copying files; do not erase flash as
a workaround.
