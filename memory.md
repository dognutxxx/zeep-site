# บันทึกความจำโครงการและการปรับปรุงระบบ (Project Memory)

**โปรเจกต์ย่อย:** `katgpt-rs/examples/iot_esp32s3`  
**ฮาร์ดแวร์เป้าหมาย:** บอร์ด ESP32-S3-N16R8 (MicroPython) + เซนเซอร์ DHT11 + โมดูลรีเลย์ 2 ช่อง (Relay Module) + ไฟ LED แจ้งเตือน  
**โฮสต์ควบคุม:** Python 3.12 Unified Bridge (`unified_bridge.py`) + InfluxDB + Web Dashboard 3D + Telegram Bot (`@kat_bot123556bot`)  
**อัปเดตล่าสุด:** 2026-09-06  

---

## 1. สถาปัตยกรรมระบบและการเชื่อมต่อ (System Architecture)

```
+----------------------------------------------------------------------------------+
|                             เฟิร์มแวร์ ESP32-S3 (MicroPython)                    |
|  - GPIO 4: เซนเซอร์ DHT11 (วัดอุณหภูมิและความชื้น อ่านค่าทุก 2000 ms)           |
|  - GPIO 6: Relay IN1 -> พัดลมตัวที่ 1 (Active-Low: 0=เปิด, 1=ปิด)                |
|  - GPIO 7: Relay IN2 -> พัดลมตัวที่ 2 (Active-Low: 0=เปิด, 1=ปิด)                |
|  - GPIO 17: หลอดไฟ LED สีแดงเตือนภัยอุณหภูมิ (Active-High: 1=ติด, 0=ดับ)         |
|  - ระบบตรวจจับผิดปกติ (Anomaly Sentinel): Frozen MAD (เรียนรู้ Baseline 10 ค่า) |
|  - การคาดการณ์ (Model-less Inference): KARC ทำนายแนวโน้มอุณหภูมิและค่าความชัน    |
|  - โปรโตคอล Serial: สื่อสารผ่าน ASCII Framed `~MODELESS <COMMAND>` (115200 baud) |
+----------------------------------------------------------------------------------+
                                        ▲
                         พอร์ต USB Serial COM4 | Baud 115200
                                        ▼
+----------------------------------------------------------------------------------+
|                          เครื่องคอมพิวเตอร์โฮสต์: unified_bridge.py               |
|  - Background Poller: วนอ่านคำสั่ง `STATE` และบันทึกลงฐานข้อมูล InfluxDB        |
|  - Smart Ventilation Manager: ระบบควบคุมพัดลมอัตโนมัติตามเกณฑ์อุณหภูมิ           |
|  - Web HTTP Server (Port 8765): ให้บริการ REST API (`/api/state`, `/api/control`) |
|  - Web 3D Dashboard: หน้าจอ Three.js Digital Twin ควบคุมพัดลมแบบเรียลไทม์        |
|  - Telegram Bot Listener: บอทพูดคุยภาษาธรรมชาติ + ควบคุมเปิด-ปิดอุปกรณ์          |
|  - AI Decision Engine: เชื่อมต่อ NVIDIA NIM API พร้อมระบบสำรองแบบออฟไลน์        |
|  - Safety Interlock Engine: กลไกป้องกันการสั่งปิดพัดลมเมื่ออุณหภูมิห้องยังสูง    |
+----------------------------------------------------------------------------------+
```

---

## 2. เกณฑ์อุณหภูมิและกฎการทำงานของพัดลม (Ventilation Thresholds)

| ขั้นตอน (Stage) | เงื่อนไขการตรวจจับ | การทำงานของอุปกรณ์ | การคืนสู่สภาวะปกติ |
|---|---|---|---|
| **Early Warning** | KARC คาดการณ์ล่วงหน้าว่าอุณหภูมิจะแตะ $\ge 33.5^\circ\text{C}$ (ขณะที่ค่าจริง $< 34^\circ\text{C}$) | เปิดพัดลม 1 ล่วงหน้า (ป้องกันความร้อนพุ่ง) | หากอุณหภูมิไม่ขึ้นต่อ |
| **Stage 1** | อุณหภูมิจริงแตะ $\ge 34.0^\circ\text{C}$ | เปิดพัดลม 1 + ไฟ LED แดงเตือนภัยเริ่มทำงาน | เมื่ออุณหภูมิลดลงต่ำกว่า $32.0^\circ\text{C}$ |
| **Stage 2 (วิกฤต)** | อุณหภูมิจริงแตะ $\ge 36.0^\circ\text{C}$ | เปิดพัดลม 1 + เปิดพัดลม 2 (ทำงานคู่เต็มกำลัง) + ส่งแจ้งเตือนด่วน | เมื่อลดลง $< 35.0^\circ\text{C}$ จะลดลงเหลือ Stage 1 |
| **Normal Recovery** | อุณหภูมิลดลงต่ำกว่า $32.0^\circ\text{C}$ | สั่งปิดพัดลมทั้งหมดอัตโนมัติ และไฟ LED ดับ | กลับสู่โหมดปกติ |

---

## 3. ประวัติปัญหาที่เกิดขึ้น สาเหตุ และแนวทางแก้ไข (Issue History & Fixes)

### 3.1. ระบบการเก็บค่าอ้างอิงเริ่มต้น (Baseline Calibration & แจ้งเตือน)
- **ปัญหาเดิม:** ทุกครั้งที่มีการรีเซ็ตหรือรีบูตบอร์ด ESP32-S3 ค่า Baseline สภาวะปกติจะถูกล้างใหม่ ทำให้ตรวจจับ Anomaly ไม่แม่นยำ และไม่มีวิธีสั่งเก็บค่าใหม่จาก Telegram หรือหน้าเว็บ อีกทั้งเมื่อเก็บเสร็จไม่มีข้อความแจ้งเตือนบอกผู้ใช้
- **การแก้ไข:**
  - เพิ่มคำสั่งบน Telegram: `/set_baseline`, `/reset_baseline`, `ตั้งเบสไลน์`, `เซ็ตเบสไลน์`, `รีเซ็ตเบสไลน์`
  - เพิ่มปุ่มกด **`CALIBRATE`** บนแถบ Master Cockpit หน้าเว็บ Dashboard (`/api/control?op=reset`)
  - เพิ่มตัวตรวจจับใน `SmartVentilationManager`: เมื่อเซนเซอร์เก็บค่าสภาวะปกติครบ 10 ตัวอย่าง (`ready=True`) บอท Telegram จะส่งข้อความแจ้งเตือนทันที พร้อมรายงานค่าอุณหภูมิอ้างอิง (Center), ค่าการกระจายตัว (Scale MAD) และอุณหภูมิปัจจุบัน

### 3.2. ปัญหา AI สั่งปิดพัดลมผิดพลาดจากคำถามเชิงสมมติ (False Positive Shutdown)
- **ปัญหาเดิม:** เมื่อผู้ใช้พิมพ์คำถามเชิงปรึกษาหรือคำถามสมมติ เช่น *"ถ้าถึง 40 องศาให้ปิดพัดลมได้ไหม"* หรือเมื่อ API ขัดข้อง ระบบ Fallback / ตัวแยก Intent ดึงเจอคำว่า `"ปิด"` และ `"พัดลม"` ทำให้เข้าใจผิดว่าเป็นคำสั่ง แล้วสั่งปิดพัดลมจริงขณะที่ห้องร้อนจัด ($38\text{--}40^\circ\text{C}$)
- **การแก้ไข:**
  - ปรับปรุงฟังก์ชัน `extract_hardware_intent()` เพิ่มการกรองคำถามเชิงเงื่อนไขและประโยคคำถาม: ถ้ามีคำว่า `ได้ไหม`, `ไหม`, `มั้ย`, `ถ้า`, `สมมติ`, `ตอนไหน`, `เมื่อไหร่`, `หรือยัง`, `กี่`, `เท่าไหร่` ระบบจะ**ไม่ส่งคำสั่งควบคุมฮาร์ดแวร์เด็ดขาด**
  - กำหนด System Prompt ให้ AI รับทราบกฎความปลอดภัยอย่างเคร่งครัด ห้ามสร้าง Action สั่งปิดพัดลมเด็ดขาดหากอุณหภูมิ $\ge 34^\circ\text{C}$

### 3.3. ระบบป้องกันความปลอดภัยของพัดลม (Safety Interlock System)
- **ปัญหาเดิม:** แม้ผู้ใช้จะตั้งใจพิมพ์สั่งปิดโดยตรง (`/fan1_off`, `/all_off`) แต่อุณหภูมิยังร้อนมาก การปิดพัดลมจะทำให้อุปกรณ์เสี่ยงเกิดความร้อนสูงจนเสียหาย
- **การแก้ไข:**
  - สร้างตัวแปรความปลอดภัย `safety_lock_enabled` (ค่าเริ่มต้น: `True` เปิดตลอดเวลา)
  - **กฎความปลอดภัยที่ 1:** ถ้า `safety_lock_enabled` เป็น `True` และอุณหภูมิ $\ge 34.0^\circ\text{C}$ ระบบจะ**ปฏิเสธการปิดพัดลมตัวที่ 1 และปฏิเสธการปิดพัดลมทั้งหมด**
  - **กฎความปลอดภัยที่ 2:** ถ้า `safety_lock_enabled` เป็น `True` และอุณหภูมิ $\ge 36.0^\circ\text{C}$ ระบบจะ**ปฏิเสธการปิดพัดลมตัวที่ 2**
  - ครอบคลุมการป้องกันครบ 3 ช่องทาง:
    1. คำสั่งโดยตรงบน Telegram (`/fan1_off`, `/fan2_off`, `/all_off`)
    2. คำสั่งที่แปลงมาจากบทสนทนา AI
    3. คำสั่งที่ยิงผ่าน Web API (`/api/control?op=fan1&value=off`) โดยส่งรหัสแจ้งเตือน HTTP 400

### 3.4. คำสั่งปลดล็อกความปลอดภัยกรณีฉุกเฉิน (`/safety`)
- **ปัญหาเดิม:** ในกรณีเกิดเหตุฉุกเฉินจริง (เช่น เกิดไฟฟ้าลัดวงจร, มีควัน, พัดลมติดขัด, หรือต้องการตรวจเช็กฮาร์ดแวร์) ผู้ดูแลระบบจำเป็นต้องสามารถบังคับปิดพัดลมได้ทันทีโดยไม่ถูกกฎความปลอดภัยบล็อก
- **การแก้ไข:**
  - เพิ่มคำสั่งบน Telegram: `/safety`, `/safety_override`, `ปลดล็อกความปลอดภัย`, `เซฟตี้` สำหรับสลับสถานะ (Toggle)
  - เพิ่มฟังก์ชัน `toggle_safety()` ในคลาส `SmartVentilationManager`
  - เพิ่ม Web API Endpoint `/api/control?op=safety`
  - ส่งค่า `safety_lock_enabled` ไปใน `/api/state` แบบ Real-time
  - เพิ่มปุ่มกด **`SAFETY: ON` / `SAFETY: BYPASS`** บนหน้าเว็บ Dashboard (สีเขียว = ปลอดภัยปกติ, สีแดง = โหมดปลดล็อกฉุกเฉิน)
  - อัปเดตเมนู `/help` และ `/start` บน Telegram ให้แสดงคำสั่งนี้

### 3.5. ปัญหาหน้าต่าง Windows Console แครชจากรหัสภาษา (`charmap`)
- **ปัญหาเดิม:** เวลา Python ปริ้นท์ข้อความภาษาไทยหรืออีโมจิลงบน Windows PowerShell จะเกิดข้อผิดพลาด `UnicodeEncodeError: 'charmap' codec can't encode character` ทำให้โปรเซสหยุดทำงาน
- **การแก้ไข:** ใส่คำสั่ง `sys.reconfigure(encoding="utf-8", errors="replace")` ให้ทั้ง `sys.stdout` และ `sys.stderr` ในสคริปต์ `unified_bridge.py`

---

## 4. สรุปคำสั่งบน Telegram Bot (`@kat_bot123556bot`)

| คำสั่ง / ข้อความ | คำอธิบายการทำงาน |
|---|---|
| `/status`, `สถานะ`, `อุณหภูมิ` | ดูค่าอุณหภูมิ, ความชื้น, สถานะพัดลม 1-2 และโหมดปัจจุบัน |
| `/safety`, `ปลดล็อกความปลอดภัย` | **ปลดล็อกฉุกเฉิน (Toggle):** เปิด/ปิดระบบป้องกัน เพื่อให้สั่งปิดพัดลมได้แม้ห้องร้อน |
| `/fan1_on`, `เปิดพัดลม 1` | สั่งเปิดพัดลมตัวที่ 1 (Relay Channel 1) |
| `/fan1_off`, `ปิดพัดลม 1` | สั่งปิดพัดลมตัวที่ 1 (จะถูกบล็อกถ้าอุณหภูมิ $\ge 34^\circ\text{C}$ เว้นแต่เปิด `/safety`) |
| `/fan2_on`, `เปิดพัดลม 2` | สั่งเปิดพัดลมตัวที่ 2 (Relay Channel 2) |
| `/fan2_off`, `ปิดพัดลม 2` | สั่งปิดพัดลมตัวที่ 2 (จะถูกบล็อกถ้าอุณหภูมิ $\ge 36^\circ\text{C}$ เว้นแต่เปิด `/safety`) |
| `/all_on`, `เปิดพัดลมทั้งหมด` | สั่งเปิดพัดลมทั้ง 2 ตัวพร้อมกันเต็มกำลัง |
| `/all_off`, `ปิดพัดลมทั้งหมด` | สั่งปิดพัดลมทั้งหมด (อยู่ภายใต้กฎความปลอดภัย) |
| `/auto`, `ออโต้` | ยกเลิกการสั่งมือ คืนการควบคุมให้ระบบอัตโนมัติตามอุณหภูมิ |
| `/set_baseline`, `เซ็ตเบสไลน์` | สั่งให้บอร์ด ESP32 เริ่มเก็บสถิติสภาวะปกติ 10 ค่าใหม่ |
| `/help`, `ช่วย` | แสดงคู่มือและรายการคำสั่งทั้งหมด |

### 3.6. ปรับเปลี่ยนธีม Dashboard เป็นแบบ Minimal สะอาดตา (Clean Minimal Theme)
- **ปัญหาเดิม:** ธีมเดิมเป็นแบบ Cyberpunk ที่มีแสงนีออนฟุ้งจัด (Bloom Glow), เส้นกริดเลเซอร์กวาดพื้น, ลาย Scanline และตัวหนังสือฟอนต์ไซเบอร์ ทำให้ดูรกตาและอ่านค่ายาก
- **การแก้ไข:**
  - เปลี่ยนชุดสีเป็น **Nordic Slate Dark** เรียบหรู สะอาดตา สบายตา
  - ปรับกระจกการ์ด UI เป็น Flat Frosted Glass ขอบมน ปราณีต ไร้มุมตัดไซไฟ
  - เปลี่ยน Typography เป็น **Plus Jakarta Sans** + **JetBrains Mono** อ่านค่าง่าย คมชัด สไตล์ Dashboard สากล
  - ปรับแสง 3D Scene เป็นแสงธรรมชาติ Studio Lighting ถอด Effect แสงนีออนฟุ้ง (Bloom Pass), ลายตาราง Hex และเลเซอร์กวาดพื้นออก
  - ปรับพัดลม 3D และบอร์ด ESP32/Relay เป็นวัสดุ Matte Satin เรียบง่าย ไม่สะท้อนตา

---

## 4. สรุปคำสั่งบน Telegram Bot (`@kat_bot123556bot`)

| คำสั่ง / ข้อความ | คำอธิบายการทำงาน |
|---|---|
| `/status`, `สถานะ`, `อุณหภูมิ` | ดูค่าอุณหภูมิ, ความชื้น, สถานะพัดลม 1-2 และโหมดปัจจุบัน |
| `/safety`, `ปลดล็อกความปลอดภัย` | **ปลดล็อกฉุกเฉิน (Toggle):** เปิด/ปิดระบบป้องกัน เพื่อให้สั่งปิดพัดลมได้แม้ห้องร้อน |
| `/fan1_on`, `เปิดพัดลม 1` | สั่งเปิดพัดลมตัวที่ 1 (Relay Channel 1) |
| `/fan1_off`, `ปิดพัดลม 1` | สั่งปิดพัดลมตัวที่ 1 (จะถูกบล็อกถ้าอุณหภูมิ $\ge 34^\circ\text{C}$ เว้นแต่เปิด `/safety`) |
| `/fan2_on`, `เปิดพัดลม 2` | สั่งเปิดพัดลมตัวที่ 2 (Relay Channel 2) |
| `/fan2_off`, `ปิดพัดลม 2` | สั่งปิดพัดลมตัวที่ 2 (จะถูกบล็อกถ้าอุณหภูมิ $\ge 36^\circ\text{C}$ เว้นแต่เปิด `/safety`) |
| `/all_on`, `เปิดพัดลมทั้งหมด` | สั่งเปิดพัดลมทั้ง 2 ตัวพร้อมกันเต็มกำลัง |
| `/all_off`, `ปิดพัดลมทั้งหมด` | สั่งปิดพัดลมทั้งหมด (อยู่ภายใต้กฎความปลอดภัย) |
| `/auto`, `ออโต้` | ยกเลิกการสั่งมือ คืนการควบคุมให้ระบบอัตโนมัติตามอุณหภูมิ |
| `/set_baseline`, `เซ็ตเบสไลน์` | สั่งให้บอร์ด ESP32 เริ่มเก็บสถิติสภาวะปกติ 10 ค่าใหม่ |
| `/help`, `ช่วย` | แสดงคู่มือและรายการคำสั่งทั้งหมด |

---

## 5. ปุ่มควบคุมบนหน้า Web Dashboard (`http://127.0.0.1:8765`)

- **3D Digital Twin:** แสดงผลการจำลอง 3 มิติของโมเดลพัดลมและโมดูล ESP32/Relay ในธีม Minimal Studio
- **Fan Controls (แยกตัว):** ปุ่ม Force ON / Force OFF สำหรับพัดลม 1 และพัดลม 2
- **Master Controls (แผงควบคุมหลัก):**
  - `All ON`: เปิดพัดลมทั้งสองตัวทันที
  - `All OFF`: ปิดพัดลมทั้งหมด (มีระบบความปลอดภัยตรวจสอบ)
  - `Auto`: กลับเข้าสู่โหมดควบคุมอัตโนมัติตามเกณฑ์อุณหภูมิ
  - `Safety`: ปุ่มสลับโหมดปลดล็อกความปลอดภัยฉุกเฉิน
  - `Calibrate`: สั่งเรียนรู้ Baseline สภาวะปกติใหม่
- **Offline Simulation:** ปุ่มสลับเพื่อจำลองสถานการณ์เมื่อ AI ภายนอกใช้งานไม่ได้

---

## 2026-09-12 Update — Modelless reliability, N-gram and sensorimotor feedback

This section records the work completed after the original project memory was
written. The implementation remains local-first and modelless: no cloud
inference, training, backpropagation or runtime weight mutation is required.

### Runtime capabilities added

- **Decision rejection:** unknown and ambiguous latent decisions now return
  `observe` instead of forcing a label. Similarity and margin gates retain the
  nearest label only as diagnostic context.
- **Raw safety policy:** `VentilationPolicy` owns the physical temperature
  thresholds and hysteresis. The latent/KARC layers are advisory; they cannot
  turn off required cooling.
- **Sensor quality:** DHT11 failures, stale/late samples, implausible jumps and
  stuck readings are represented explicitly as quality state and health,
  freshness and uncertainty coordinates.
- **Guarded baseline:** `GuardedBaseline` uses a bounded eligible window and an
  explicit commit. Anomaly readings cannot poison the reference; freeze/thaw
  persists the committed baseline.
- **Elapsed-time dynamics:** rates and KARC forecasts use real elapsed time,
  not an assumed fixed cadence. The forecast is a lightweight modelless trend
  prediction with bounded history.
- **Bounded event transport:** event records, retries, cursors, heartbeats and
  sequence-gap reporting are bounded and recoverable. Sensor sampling does not
  write flash; snapshots are explicit two-slot freeze/thaw operations.
- **Bounded hot path:** history, N-gram entries and event queues have explicit
  limits. Runtime timing, heap and overrun counters are exposed for evidence.

### Symbolic sequence memory

`ngram_runtime.py` adds a bounded trigram transition layer. A DHT observation is
quantized to an ASCII token such as
`comfortable|on_time|S0`. The layer records context-to-next-token counts,
reports `known`/`novel`, emits `sequence_surprise`, evicts beyond its capacity,
periodically halves counts, and survives latent snapshot freeze/thaw. It is
symbolic runtime memory, not a trained model or probability claim. Novel
transitions can force selective telemetry but never override physical safety.

### Sensorimotor fan feedback

`fan_feedback.py` adds `FanFeedbackMonitor` after the existing raw ventilation
command. The firmware passes the active-low GPIO readback and the next sensor
sample into a bounded response window:

`command -> GPIO readback -> sensor response -> fault classification`

The monitor reports:

- `relay_not_working` — electrical readback is below the commanded fan stage;
- `sensor_not_responding` — sensor quality is stale, failed, stuck or invalid;
- `fan_failed` — relay reads correctly but temperature keeps rising;
- `fan_too_weak` — cooling response does not reverse the temperature rate;
- `external_heat` — temperature rise accelerates while cooling is active;
- `cooling_effective` — the measured temperature rate reverses;
- `evaluating` — the response window is not complete yet.

Feedback is included in `/api/state`, event records and telemetry. Events are
forced on feedback-state transitions only, preventing a persistent fault from
flooding the queue. The first two classifications are direct evidence. The
thermal classifications are bounded heuristics; a tachometer, current sensor
or airflow sensor is required to prove physical motor rotation or to perfectly
separate a jammed fan from a load/relay fault.

`unified_bridge.py` now forwards each new actuator state to Telegram with a
deterministic message containing temperature, humidity, relay readback,
confidence and evidence. This includes `sensor_not_responding`,
`external_heat` and the recovery confirmation `cooling_effective`, in addition
to actuator faults. The bridge suppresses duplicate messages while the same
state persists. This alert path does not call NVIDIA and cannot override the
raw edge safety policy.

Thermal recovery is also tracked across board-state transitions. The bridge
captures the previous safety level and fan activity before syncing the current
OFF state, so a real hot-to-normal transition below 32 C emits the existing
`normal_recovery` Telegram message instead of silently losing the evidence.

### Validation record

- Host regression: **93 tests passed**.
- Python syntax compilation: passed, including `fan_feedback.py`.
- UI check: **10 DOM-stub assertions passed**.
- ESP32-S3 MicroPython device check: **2,000 updates passed**.
- Latest device timing: update p99 about **1.42 ms**, heap after test about
  **8.0 MB**; latent assertions passed.
- Direct board execution classified `relay_not_working`, `fan_failed` and
  `external_heat` as expected.
- Unified bridge was restarted on `COM4`, HTTP port `8765` after flashing.

### Files added or materially extended

`fan_feedback.py`, `ngram_runtime.py`, `runtime_policy.py`, `lab.py`, `main.py`,
`latent_engine.py`, `latent_snapshot.py`, `event_delivery.py`, `config.py`,
`test_reliability.py`, `IMPROVEMENTS.md` and the host validation artifacts.

### Current boundary and limitations

This is an educational ESP32-S3 demonstrator, not a certified fail-safe
controller. GPIO readback confirms the commanded electrical state, not airflow.
The N-gram, KARC forecast, latent retrieval and fan feedback are advisory
analytics around the raw safety policy. Energy savings, physical fan rotation,
relay contact health and long-duration field calibration still require physical
instrumentation and sustained testing.

### Dry-run demonstration without attached hardware

`fan_feedback_demo.py` replays synthetic post-command observations without
opening GPIO, relay, DHT11, network or cloud connections. Run:

```powershell
python fan_feedback_demo.py
```

The demo shows the timeline for `relay_not_working`, `sensor_not_responding`,
`fan_failed`, `fan_too_weak`, `external_heat` and the normal
`cooling_effective` path. It also makes the response window visible: the
monitor first reports `evaluating`, then emits a classification once enough
post-command samples have arrived.
