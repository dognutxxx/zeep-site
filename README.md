# ZEEP sleep pod console (5 site)

ระบบ console ของตู้นอน ZEEP ตัวเดียวรองรับ 5 แบบการใช้งาน แต่ละ site เลือกด้วย profile ใน `deployment_profiles.py`

| Profile | พอร์ต | การใช้งาน |
|---|---|---|
| `airport` | 8780 | ผู้โดยสารรอขึ้นเครื่อง ปลุกตามเวลาขึ้นเครื่อง |
| `corporate_nap` | 8781 | พนักงานงีบในออฟฟิศ |
| `security_shift` | 8782 | รปภ. พักระหว่างกะ หัวหน้ากะสั่งปลุกได้ |
| `beauty_clinic` | 8783 | พักฟื้นหลังทำหัตถการ |
| `home` | 8784 | ใช้ที่บ้าน |

`airport_dxb` เป็นอีก profile ของสนามบิน

## เริ่มใช้งาน

ต้องใช้ Python 3.12 ขึ้นไป และ Node.js สำหรับเทสต์ของ dashboard

```powershell
.\start_sleep_pod_sites.ps1            # เดโม มีผู้ใช้จำลอง
.\start_sleep_pod_sites.ps1 -NoDemo    # site จริง ไม่มีผู้ใช้จำลอง รอข้อมูลจากแอป zeep
.\start_sleep_pod_sites.ps1 -Stop
.\start_demo_story.ps1                 # เดโมแบบเล่าเรื่องคืนเดียว พอร์ต 8790
```

รันทีละ site:

```powershell
python sleep_pod_server.py --profile airport --port 8780
python sleep_pod_server.py --profile corporate_nap --port 8781 --no-demo
```

เปิด dashboard ที่ `http://127.0.0.1:<พอร์ต>/`

## เทสต์

```powershell
python -m pytest -q
node test_dashboard.js
```

## ไฟล์หลัก

| ไฟล์ | หน้าที่ |
|---|---|
| `sleep_pod_server.py` | server ของ site: สถานะตู้, กฎความปลอดภัย, การแจ้งเตือน (`classify_alert`), การปลุก, ฐานข้อมูล SQLite และ HTTP API |
| `sleep_pod_dashboard.html` | หน้า console ของเจ้าหน้าที่ รวมมุมมอง 3D ของตู้ |
| `deployment_profiles.py` | ค่าของแต่ละ site: เวลาปลุก, มุมเตียง, ความเป็นส่วนตัว, ฟีเจอร์ |
| `sleep_intelligence.py` | Zeep AI (ZSIE) เรียนรู้แบบไม่ train โมเดล: สถิติคะแนนตามอุณหภูมิ, kNN, ค่าผิดปกติ |
| `sleep_latent.py` | ประเมินสถานะการนอนจากค่าเซนเซอร์ เป็นคำแนะนำเท่านั้น ไม่สั่ง alert หรืออุปกรณ์ |
| `sleep_report.py` | รายงานหลังตื่น (efficiency, onset, WASO, หลับลึก, REM, กรน) |
| `sleep_coach.py`, `medgemma_sleep_coach.py`, `ai_trace.py` | คำแนะนำเสียงจาก MedGemma ผ่าน Ollama ในเครื่อง |
| `pod_announcements.py` | เสียงประกาศต้อนรับและปลุก |
| `apple_watch_ble.py`, `core.py` | อ่านชีพจรจากอุปกรณ์ BLE และ baseline ชีพจรรายบุคคล (FrozenMAD) |
| `demo_story.py` | สคริปต์เดโมแบบเล่าเรื่อง ข้อมูลติดป้าย `ZEEP_SIM` และ AI ไม่เรียนจากข้อมูลนี้ |
| `APP_API.md` | API สำหรับแอป zeep: จับคู่ตู้ด้วย QR, ส่งค่าเซนเซอร์, สั่งงานตู้ |
| `DESIGN.md` | ระบบสีและรูปแบบของ dashboard |

## ข้อมูลจริงและข้อมูลจำลอง

- ค่าที่แสดงบนจอมีป้ายบอกแหล่งที่มา: `ZEEP_LIVE` คือข้อมูลจริงจากแอป, `POD_SIM` คือข้อมูลจำลองของเดโม, `ZEEP_SIM` คือข้อมูลจากสคริปต์เดโม และ `ZEEP_WAITING` คือยังไม่มีข้อมูล
- AI เรียนรู้จาก `ZEEP_LIVE` เท่านั้น การเข้าพักแต่ละครั้งในตาราง `sleep_sessions` มีคอลัมน์ `simulated`
- ไฟล์ `*.db` และเสียงใน `announcements/` มีชื่อผู้ใช้และข้อมูลการนอน จึงอยู่ใน `.gitignore`
