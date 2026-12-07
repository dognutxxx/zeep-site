# Modelless Lab — AI บน ESP32-S3

อัปเดต 2026-09-12: [การปรับปรุง Modelless First ทั้งแปดข้อและผลทดสอบ](IMPROVEMENTS.md)
ครอบคลุม unknown/ambiguous, คุณภาพเซนเซอร์, raw control policy, guarded baseline,
เวลาจริง, event retry, bounded buffers และ symbolic trigram transition memory
สำหรับตรวจลำดับเหตุการณ์; firmware รุ่นล่าสุดถูกทดสอบบน ESP32-S3 แล้ว
ผลฮาร์ดแวร์เดิมด้านล่างเป็นหลักฐานของเวอร์ชันเดิม

ชุดทดลอง 3 แบบสำหรับสาธิตในงานประชุมวิชาการ: **บอร์ดเป็นผู้ตรวจจับ จำแนก และตัดสินใจ** ส่วนเบราว์เซอร์แสดงผลหรือส่งค่าดิบเท่านั้น ไม่มีการเรียก cloud API ไม่มีไฟล์ neural-network weights และไม่มี backpropagation

คำว่า *modelless-first* ในชุดนี้หมายถึงเริ่มจากสถิติ รูปแบบที่นิยามด้วยสูตร และสถานะขนาดเล็ก ก่อนใช้โมเดลที่ต้องฝึก ไม่ได้หมายความว่าไม่มีสมมติฐานหรือไม่มีพารามิเตอร์เลย เป็น narrow edge intelligence ไม่ใช่ LLM หรือ chatbot

| Experiment | สิ่งที่บอร์ดตัดสินใจ | สิ่งที่ผู้ชมลองได้ |
|---|---|---|
| 01 Anomaly Sentinel | ค่านี้เบี่ยงเบนจาก baseline หรือไม่ | เพิ่ม spike, step, drift แล้วดู alarm |
| 02 Pattern Interpreter | รูปแบบ single / double / hold / unknown | กดสร้างรูปแบบ หรือจับสัญญาณจากแถบเลื่อน/ADC |
| 03 Selective Telemetry | ส่งค่าตอนนี้ หรือคงค่าที่ตัวรับจำไว้ | ดูจำนวน logical messages กับ reconstruction error |

**สถานะ:** แฟลชและรันบน ESP32-S3 จริงแล้ว การตรวจอัลกอริทึมบน MicroPython ผ่าน และ Access Point ของบอร์ดทำงานที่ `192.168.4.1` ผลวัดบนบอร์ดพร้อมขอบเขตการวัดอยู่ใน [results/device_COM4_2026-09-05.json](results/device_COM4_2026-09-05.json) และ [VALIDATION.md](VALIDATION.md) ส่วนการตรวจหน้าเว็บจากโทรศัพท์ เซนเซอร์ ADC และการรันต่อเนื่อง 30 นาทียังต้องทำก่อนนำไปอ้างเป็นผลฮาร์ดแวร์ฉบับสมบูรณ์

**DHT11 ที่ติดตั้ง:** `S → GPIO4`, `+ → 3V3`, `− → GND`; อ่านทุก 2 วินาที ใช้อุณหภูมิที่ normalize จากช่วง 0–50 °C เพื่อตรวจความผิดปกติ และแสดงความชื้นเป็นบริบทประกอบ เก็บ baseline 10 ค่า (ประมาณ 20 วินาที) ก่อนเริ่มแจ้งเตือน

## ZEEP sleep pod console (5 site)

โฟลเดอร์นี้มีระบบ console ของตู้นอน ZEEP ด้วย แยกจาก Modelless Lab ข้างบน มี 5 profile ใน
`deployment_profiles.py`: `airport` (8780), `corporate_nap` (8781), `security_shift` (8782),
`beauty_clinic` (8783) และ `home` (8784)

```powershell
.\start_sleep_pod_sites.ps1            # เดโม (คนจำลอง)
.\start_sleep_pod_sites.ps1 -NoDemo    # site จริง ไม่มีคนจำลอง
python -m pytest -q test_sleep_pod_server.py test_sleep_latent.py test_sleep_coach.py test_sleep_report.py
```

- การแจ้งเตือนตัดสินจากค่าดิบใน `classify_alert` (`sleep_pod_server.py`) ส่วน `sleep_latent.py`
  เป็นแค่คำแนะนำ ไม่สั่ง alert หรือฮาร์ดแวร์
- ความแม่นของ latent: `python sleep_latent_accuracy_eval.py` ผลเป็นข้อมูลจำลอง ไม่ใช่ข้อมูลคนจริง
- ไฟล์ `*.db` และเสียงใน `announcements/` มีชื่อแขกกับข้อมูลการนอน จึงอยู่ใน `.gitignore`

### ความลับ (environment variables)

ไม่มี key อยู่ในโค้ดแล้ว ตั้งค่าก่อนรันสคริปต์ที่ต้องใช้:

| ตัวแปร | ใช้ใน |
|---|---|
| `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` | `unified_bridge.py`, `ai_sentinel.py` (บอทรับคำสั่งจาก chat นี้เท่านั้น) |
| `NVIDIA_API_KEY` | `unified_bridge.py`, `ai_sentinel.py`, `test_nv_api.py` |
| `INFLUX_TOKEN` | `unified_bridge.py --influx-token`, `query_influx.py` |

สคริปต์ `test_*.py` ที่ต่อบอร์ดหรือคลาวด์จริงถูกตัดออกจาก pytest ใน `conftest.py` ให้รันด้วยมือเท่านั้น

## เริ่มซ้อมทันที

เปิด terminal ที่ `katgpt-rs` แล้วรัน:

```powershell
python examples/iot_esp32s3/simulator.py
```

## Latent-space runtime บนบอร์ดจริง

เส้นทางใหม่ทำงานใน firmware โดยตรง:
`DHT11 → analytic encode → latent vector/state → cosine prototype retrieval → advisory output`
ไม่ใช้ LLM, neural-network training หรือ cloud inference และไม่ได้อ้างว่า encoder
เป็น Johnson–Lindenstrauss projection ตัวควบคุมรีเลย์/พัดลมยังยึดค่าอุณหภูมิและ
ความชื้นดิบ ส่วน latent output เป็นคำแนะนำที่แสดงใน API, USB Serial และ dashboard

ผล sweep บน ESP32-S3 N16R8 เลือก 4D: accuracy 96.5% บน synthetic regime dataset
ที่ประมวลผลบนบอร์ดจริง, p99 2.218 ms, throughput ประมาณ 1,122 inference/s และ
numeric payload 128 bytes ดูตารางครบและข้อจำกัดใน [VALIDATION.md](VALIDATION.md)
กับหลักฐานเครื่องอ่านได้ที่
[results/device_latent_2026-09-07.json](results/device_latent_2026-09-07.json)
accuracy ยังไม่ใช่ผลจาก field dataset และพลังงานยังไม่ได้วัดเพราะไม่มี external
power meter

รันซ้ำบนบอร์ดที่ต่ออยู่กับ COM4:

```powershell
python -m mpremote connect COM4 run latent_benchmark.py
python read_live.py
```

### Frozen latent state (explicit flash write)

`latent_snapshot.py` เก็บ latent state เป็น two-slot snapshot ที่เลือก generation
ล่าสุดซึ่งผ่าน SHA-256 เมื่อบูตใหม่ จึงกู้ slot ก่อนหน้าได้หากการเขียนล่าสุดเสียหาย
firmware ไม่เขียน flash ระหว่าง sampling: สั่ง snapshot เฉพาะเมื่อพร้อมเก็บ state
ด้วย `POST /api/control?op=latent_freeze` หรือ USB command
`~MODELESS CONTROL op=latent_freeze` เท่านั้น

บนบอร์ดจริง snapshot 4D มี 100 bytes; freeze สองครั้งวัดได้ 15.228 และ 18.578 ms,
ส่วน thaw p99 10.828 ms (20 reads). นี่เป็น latency ของ explicit persistence เท่านั้น
ไม่ใช่ latency ต่อ sensor tick, และ integrity ใช้ SHA-256 เพราะ MicroPython build
นี้ไม่มี BLAKE3. ผลเต็มอยู่ที่
[device_latent_snapshot_2026-09-07.json](results/device_latent_snapshot_2026-09-07.json)

### Live sensor-to-decision latency

การเก็บ DHT11 จริง 10 readings แยกเวลาให้เห็นคอขวด: DHT read p99 272.048 ms,
`Lab.step` + latent/decision p99 7.553 ms, และ pipeline p99 279.731 ms. ดังนั้น
latency หลักของ flow นี้คือ timing ของ DHT11 ไม่ใช่ latent retrieval. การวัดไม่รวม
USB request, Wi-Fi/UI หรือพลังงาน; raw samples อยู่ที่
[device_dht_pipeline_2026-09-07.json](results/device_dht_pipeline_2026-09-07.json).

การวัดพลังงานต้องมี meter ภายนอกเท่านั้น; workload, CSV integration และ protocol
พร้อมใช้ใน [ENERGY_PROTOCOL.md](ENERGY_PROTOCOL.md) แต่ไม่มีผล joule จนกว่าจะมี
voltage/current capture จริง

ผล allocator จริงและข้อจำกัดการแยก SRAM/PSRAM ต่อ object อยู่ที่
[device_memory_tier_2026-09-07.json](results/device_memory_tier_2026-09-07.json);
อย่าอ่าน GC allocation เป็น physical-tier allocation

เปิด <http://127.0.0.1:8765> หน้าเว็บจะแสดง **DESKTOP REHEARSAL** ชัดเจน โหมดนี้ใช้ไฟล์ `core.py` เดียวกับบอร์ด แต่เวลาที่วัดได้เป็นของคอมพิวเตอร์

## เปิดผลจากบอร์ดบนคอมพิวเตอร์ผ่าน USB Serial

เมื่อคอมพิวเตอร์ไม่มี Wi-Fi ให้เสียบบอร์ดด้วย USB และรัน:

```powershell
python -m pip install pyserial
python examples/iot_esp32s3/usb_bridge.py --port COM4
```

จากนั้นเปิด <http://127.0.0.1:8765> หน้าเว็บต้องแสดง **ON DEVICE · ESP32-S3** การสุ่มตัวอย่างและการตัดสินใจทั้งหมดเกิดบนบอร์ด โปรแกรม `usb_bridge.py` ทำหน้าที่ส่งคำสั่งและแปลงสถานะ Serial เป็น HTTP สำหรับเบราว์เซอร์เท่านั้น ปิดด้วย `Ctrl+C` และห้ามเปิด `mpremote` หรือ Serial Monitor พร้อมกัน

## ฐานข้อมูลเวลาและ Grafana ด้วย Docker

ชุด [observability](observability) เริ่ม InfluxDB และ Grafana บนเครื่องเดียวกัน
โดย bind เฉพาะ `127.0.0.1` ข้อมูลหนึ่งจุดมีเวลา, อุณหภูมิ, ความชื้น,
anomaly score, alarm, จำนวน logical messages, error และ overrun

```powershell
cd examples/iot_esp32s3/observability
Copy-Item .env.example .env
# เปลี่ยนค่า password และ token ใน .env ก่อนใช้นอกเครื่องสาธิต
docker compose --env-file .env -f docker-compose.yml up -d
$cfg = Get-Content .env | ConvertFrom-StringData
python ..\usb_bridge.py --port COM4 --influx-url http://127.0.0.1:8086 --influx-token $cfg.INFLUX_TOKEN --influx-org $cfg.INFLUX_ORG --influx-bucket $cfg.INFLUX_BUCKET
```

เปิด Grafana ที่ <http://127.0.0.1:3000/d/modelless-iot/esp32-s3-c2b7-modelless-lab>
เพื่อดู dashboard ที่ provision ไว้: อุณหภูมิ/ความชื้น, anomaly score เทียบ
เกณฑ์ 3, ค่าล่าสุด และการส่งข้อมูลแบบเลือกส่ง Grafana เปิดแบบ viewer เฉพาะ
localhost; รหัสผู้ดูแลอยู่ในไฟล์ `.env` ซึ่งไม่ถูกเก็บใน Git

การขึ้นบอร์ดและการเลือก firmware อยู่ใน [HARDWARE.md](HARDWARE.md) ไม่ต้องมีเซนเซอร์เพิ่มสำหรับโหมดสัญญาณจำลองที่สร้าง **ภายในบอร์ด** ภายหลังสามารถเลือก ADC ที่ตรวจ pin กับ schematic แล้วได้

## แผนสาธิต 5 นาที

1. **0:00–0:40:** เชื่อม Wi-Fi ของบอร์ด เปิดหน้าเว็บ ชี้ป้าย ON DEVICE และอธิบายว่า Wi-Fi นี้ไม่มีอินเทอร์เน็ต สัญญาณเริ่มต้นสร้างใน firmware
2. **0:40–1:40:** เลือก Spike รอ baseline 64 ค่า ประมาณ 3.2 วินาทีที่เป้าหมาย 20 Hz แล้วดูจุด alarm เปลี่ยนเป็น Drift เพื่อแสดงว่าการเปลี่ยนเล็กน้อยยังไม่ถูกแจ้งทันที
3. **1:40–2:40:** กด Single, Double, Hold ให้บอร์ดสร้างและจำแนกหน้าต่าง 32 ค่า จากนั้นกด Unknown: ramp ให้เห็นการปฏิเสธ ไม่ใช่บังคับทายทุกครั้ง
4. **2:40–3:40:** เลือก Manual ให้คงค่าเพื่อเก็บ baseline ก่อน แล้วกดจับสัญญาณ 32 ค่าและขยับ slider ทั้งหน้าต่าง หากจับไม่ตรงตำแหน่งอาจได้ unknown — แสดงข้อจำกัดนี้ด้วย
5. **3:40–4:30:** กลับ Normal เปรียบเทียบ input กับ reconstructed ชี้ว่าการลด logical messages ยังไม่ใช่การวัดพลังงานหรือ Wi-Fi packets
6. **4:30–5:00:** ปิดเบราว์เซอร์ประมาณ 5 วินาทีแล้วเปิดใหม่ sample counter ต้องเดินต่อ แสดงการทำงานโดยอิสระจากหน้าเว็บ พร้อมชี้ผลจำลองและช่องผลบนบอร์ดที่วัดจริง

ปุ่ม pattern ส่งเพียงคำสั่งให้ **ตัวสร้างข้อมูล** เลือกรูปแบบ ส่วน classifier รับเฉพาะตัวเลข 32 ค่า ทดสอบเส้นทางนี้ใน `test_lab.py` แล้ว ความแม่นยำกับรูปแบบสังเคราะห์ไม่ใช่ความแม่นยำการแตะของคนจริง

## วิธีทดลองเชิงวิชาการ

ล็อกพารามิเตอร์ก่อนเก็บชุดทดสอบ แยกชุดพัฒนา/ปรับค่าออกจากชุดทดสอบ และบันทึกผลทุกครั้งรวมการปฏิเสธหรือความล้มเหลว อย่าปรับ threshold จาก test set แล้วนำผลเดิมมาอ้าง

### E01 — baseline ที่ตรึงไว้ตรวจจับการเปลี่ยนแปลงได้เพียงใด

คำนวณ `center = median(x)` จาก 64 ค่าภาวะปกติ แล้วตรึง
`scale = max(1.4826 × median(|x-center|), 0.01)` และแจ้งเมื่อ
`|x-center| / scale >= 6` ตัวคูณเป็นนิยาม scaling ไม่ใช่การรับรองว่าข้อมูลเป็น Gaussian; score ไม่ใช่ probability

- ตัวแปรต้น: normal/spike/step/drift/mixed, ระดับ noise, baseline ปนเปื้อน
- ตัวเปรียบเทียบใน benchmark: fixed threshold `|x-0.4| >= 0.1`
- วัด: TP/FP/FN/TN, precision, recall, false-positive rate แยกสถานการณ์; สำหรับข้อมูลจริงให้ผู้ทดลองบันทึกเวลาเริ่มเหตุการณ์เพื่อนับ detection delay เพิ่ม
- ข้อจำกัด: frozen baseline ไม่ติดตาม operating regime ใหม่; drift ขนาดเล็กอาจยังต่ำกว่า threshold; baseline ที่ส่วนใหญ่ผิดปกติทำให้ reference ผิดได้
- เกณฑ์เสนอสำหรับชุดจริงก่อนเก็บ: normal FPR ≤5%, spike recall ≥90%, รายงาน drift delay ทุกครั้ง เกณฑ์นี้เป็นแผน ไม่ใช่ผลที่วัดแล้ว

ตัวเปรียบเทียบทั้งสองมี threshold ต่างกัน จึงใช้เพื่อให้เห็น trade-off เท่านั้น ผลที่ MAD พบ drift มากกว่า **ไม่พิสูจน์ความเหนือกว่าโดยทั่วไป** ต้องเปรียบเทียบที่ false-positive budget เดียวกันบนชุด validation แยกก่อนอ้างเช่นนั้น

### E02 — จำแนกรูปแบบโดยไม่มีชุดฝึก neural network

กำหนด template 3 แบบด้วยสูตร resample input เป็น 32 ค่า ลบ offset/ปรับ amplitude แล้ววัด mean absolute distance รับคำตอบเมื่อ distance ≤0.18, ช่องว่างจากอันดับสอง ≥0.035 และ raw amplitude ≥0.06 มิฉะนั้นตอบ unknown ไม่มี DTW และไม่มีการเรียน weights

- ตัวแปรต้น: class, duration, noise, ตำแหน่งเริ่มในหน้าต่าง, รูปแบบที่ไม่เคยนิยาม
- ตัวเปรียบเทียบ: template/resampling เหมือนกัน แต่บังคับเลือก class โดยไม่ reject (ablation)
- วัด: confusion matrix, known-class accuracy, unknown rejection แยกกัน ไม่รวมเป็น accuracy ตัวเดียวอย่างเดียว
- ชุดจำลอง: 5 seeds × 3 lengths × 7 รูปแบบ × 3 regimes = 315 windows; generator ใกล้กับสูตร template จึงเป็น controlled fixture ไม่ใช่ external validation
- ชุดจริงเสนอ: ผู้สาธิตอย่างน้อย 5 คน ทำ class ละ 10 ครั้ง และ unknown อย่างน้อยคนละ 10 ครั้ง; สลับลำดับ เก็บข้อมูลดิบ ห้ามทิ้งครั้งที่จับหน้าต่างไม่ดี
- เกณฑ์เสนอสำหรับชุดจริง: known accuracy ≥85% และ unknown rejection ≥80%; รายงานแยกผู้ทดลองและระบุว่ากลุ่มตัวอย่างเล็ก

จุดล้มเหลวสำคัญคือ alignment: resampling ชดเชยระยะเวลาทั้งหน้าต่างได้ แต่ไม่ได้แก้ตำแหน่งเริ่มรูปแบบที่เลื่อนมาก การเพิ่ม automatic segmentation เป็นงานต่อยอด ไม่ได้รวมอยู่ในผลชุดนี้

### E03 — ลดการส่งโดยยอมให้ค่าคลาดเคลื่อนได้ไม่เกินงบที่กำหนด

ส่งค่าแรก จากนั้นส่งเมื่อ `|x-last_sent| > 0.04` หรือครบ 20 observations ตัวรับจำลองใช้ค่าที่ได้รับล่าสุด เปรียบเทียบกับส่งทุก sample และ periodic schedule ที่มี message budget เท่ากัน โดย schedule นี้คำนวณหลังรู้ budget จึงเป็น **offline comparator**

- วัด: message count, MAE, maximum error แยกสถานการณ์
- เกณฑ์เชิงกลไก: ทุก sampled value บนช่องสัญญาณ ordered/lossless มี error ≤ε ภายใน tolerance float; ทดสอบ 10,000 samples ของ core แล้ว
- ข้อจำกัด: ไม่รับรองค่าระหว่าง samples, ภายใต้ packet loss หรือเวลาหน่วงจริง; heartbeat นับ samples ไม่ใช่นาฬิกา
- หน้าเว็บยัง poll ทุก 250 ms และส่งกราฟเพื่อสาธิต จำนวน logical messages จึงไม่ใช่ network traffic จริง
- หากจะศึกษาแบตเตอรี่: เพิ่มช่องส่งจริงและเครื่องวัดกระแส ควบคุม sampling/radio/UI ให้เท่ากัน วัด joules ต่อระยะเวลาเดียวกันอย่างน้อย 10 runs อย่าใช้เปอร์เซ็นต์ลด messages แทนเปอร์เซ็นต์ประหยัดพลังงาน

## เก็บหลักฐานและรันทดสอบ

จาก root repository:

```powershell
python -m unittest discover -s examples/iot_esp32s3 -p "test_*.py" -v
python examples/iot_esp32s3/benchmark.py
python examples/iot_esp32s3/collect.py --url http://192.168.4.1 --seconds 60 --out run01.csv
```

`benchmark.py` เขียน [results/synthetic.json](results/synthetic.json) พร้อม source SHA256 และ [raw CSV](results/synthetic_trace.csv) ส่วน `collect.py` เก็บหน้าต่างจากบอร์ด/โหมดซ้อมโดยระบุ runtime และตรวจ sample ที่หายหลังหน้าต่างแรก ห้าม reset หรือเปลี่ยน source ระหว่าง run; เริ่มไฟล์ใหม่แต่ละครั้ง ปุ่ม CSV ในหน้าเว็บเก็บเพียงล่าสุดไม่เกิน 120 ค่า

บันทึกแต่ละ run: run ID, board/module/flash/PSRAM, firmware/version, source SHA256, CPU frequency, SAMPLE_MS, sensor/pin/การสอบเทียบ, parameters, input source, ผู้ทดลอง/ลำดับ trial, ผลดิบ, latency, missed samples, heap และข้อผิดพลาด ค่า 20 Hz เป็นเป้าหมาย scheduler ไม่ใช่การยืนยันอัตราที่วัดจริง

## แนวทางเขียนชื่อผลงานและบทคัดย่อ

**ชื่อเสนอ:** “Modelless-First Edge Intelligence on ESP32-S3: An Experimental Demonstration of Anomaly Detection, Temporal Pattern Recognition, and Selective Telemetry”

**ร่างบทคัดย่อ:** งานนี้นำเสนอชุดสาธิตการประมวลผลบน ESP32-S3 ที่ใช้สถิติอ้างอิงแบบตรึง การเทียบรูปแบบสัญญาณ และการส่งข้อมูลเมื่อเกิดการเปลี่ยนแปลง โดยไม่ใช้ neural-network training ชุดทดลองแยกการตัดสินใจในอุปกรณ์ออกจากส่วนแสดงผล และกำหนด baseline กับกรณีล้มเหลวที่ตรวจสอบซ้ำได้ ผลการจำลองเป็นหลักฐานเฉพาะข้อมูลสังเคราะห์ ส่วนประสิทธิภาพบนฮาร์ดแวร์และข้อมูลเซนเซอร์จริงต้องรายงานจากการวัดโดยตรง

นี่คือ **ชุดทดลองใหม่ใน repository** ไม่ใช่ข้ออ้างว่า MAD/template matching/send-on-delta เป็นอัลกอริทึมใหม่ ห้ามเติมตัวเลขความแม่นยำทั่วไปหรือพลังงานลงบทคัดย่อก่อนมีหลักฐานจริง

## ความสัมพันธ์กับ katgpt-rs

อ่านขอบเขต [BOUNDARY.md](../../BOUNDARY.md), แนวคิด modelless-first ใน [AGENTS.md](../../AGENTS.md) และตัวอย่างเซนเซอร์ [set_attention_demo.rs](../set_attention_demo.rs) แล้ว ชุดนี้เป็น educational example แบบ opt-in สำหรับ MicroPython ไม่ได้เรียก Rust crate บน MCU และไม่ได้ promote primitive/feature ใหม่ มีบันทึก substrate search ใน [Issue 728](../../.issues/728_esp32s3_modelless_exhibition.md)

สำรวจรายชื่อและค้นเนื้อหาครอบคลุมไฟล์ที่ค้นพบ 4,138 ไฟล์รวม hidden docs ไม่รวม `.git` จากนั้นอ่านข้อกำหนดและ source ที่เกี่ยวข้อง รายงานนี้ **ไม่ได้อ้างว่าอ่านทุกบรรทัดของทุกไฟล์** ส่วน sibling repositories ที่เอกสารเดิมอ้างถึงไม่มีใน workspace นี้
