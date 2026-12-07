"""Expose ESP32-S3 USB serial as a local HTTP dashboard,
record to InfluxDB for Grafana, control ventilation fans with stage step-down,
trigger NVIDIA AI Alerts, and RECEIVE Telegram commands to control fans.
"""

import argparse
import http.client
import json
import os
import queue
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from urllib.request import Request, urlopen

import serial

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TELEGRAM_CURSOR_PATH = Path(__file__).with_name(".telegram_update_offset")
NVIDIA_API_KEY = os.environ.get("NVIDIA_API_KEY", "")
NVIDIA_MODEL = "meta/llama-3.2-11b-vision-instruct"


def load_telegram_offset():
    """Return the next Telegram update id, or None for a first-ever run."""
    try:
        return int(TELEGRAM_CURSOR_PATH.read_text(encoding="utf-8").strip())
    except (FileNotFoundError, ValueError, OSError):
        return None


def save_telegram_offset(offset: int):
    """Persist before handling a command: fan commands are at-most-once."""
    try:
        TELEGRAM_CURSOR_PATH.write_text(str(int(offset)), encoding="utf-8")
    except OSError as error:
        print(f"[{time.strftime('%H:%M:%S')}] Telegram cursor write failed: {error}", flush=True)


def telegram_updates(offset: int, timeout: int):
    query = urllib.parse.urlencode({"offset": offset, "timeout": timeout})
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates?{query}"
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout + 10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_telegram(text: str):
    """Send through http.client: urllib POST hangs on this Windows network."""
    try:
        data = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT_ID, "text": text})
        connection = http.client.HTTPSConnection("api.telegram.org", timeout=20)
        connection.request(
            "POST",
            f"/bot{TELEGRAM_TOKEN}/sendMessage",
            body=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response = connection.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        connection.close()
        if response.status != 200 or not payload.get("ok"):
            raise RuntimeError(payload.get("description", f"HTTP {response.status}"))
        print(f"[{time.strftime('%H:%M:%S')}] Telegram alert sent successfully!", flush=True)
        return True
    except Exception as e:
        print(f"[{time.strftime('%H:%M:%S')}] Failed to send Telegram: {e}", flush=True)
        return False


NVIDIA_API_ONLINE = True
SIMULATE_OFFLINE = False


def ask_nvidia_ai(event_type: str, context_info: str) -> tuple[str, bool]:
    """Query NVIDIA NIM AI or fallback to Local Rule-Based Offline Alert.
    
    Returns (message_text, is_online_mode).
    """
    global NVIDIA_API_ONLINE
    
    if SIMULATE_OFFLINE:
        NVIDIA_API_ONLINE = False
        print(f"[{time.strftime('%H:%M:%S')}] [SIMULATED OFFLINE MODE] Simulating API disconnection. Triggering local offline alert.", flush=True)
        return _get_offline_message(event_type, context_info), False

    url = "https://integrate.api.nvidia.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {NVIDIA_API_KEY}",
        "Content-Type": "application/json"
    }
    
    if event_type == "stage1_35c":
        scenario = (
            "อุณหภูมิห้องขึ้นถึง 35°C ระบบสั่งเปิดพัดลมระบายอากาศตัวที่ 1 (Fan 1 ON) ทำงานอัตโนมัติแล้ว\n"
            "กรุณาเขียนข้อความแจ้งเตือนภาษาไทยสั้นๆ กระชับ (2-3 บรรทัด) แจ้งว่าเปิดพัดลมตัวที่ 1 แล้ว และแนะนำให้เฝ้าระวัง ใส่ไอคอน ⚠️💨"
        )
    elif event_type == "stage2_40c":
        scenario = (
            "อุณหภูมิห้องขึ้นสูงมากถึง 40°C ระบบสั่งเปิดพัดลมระบายอากาศตัวที่ 2 (Fan 2 ON) เสริมการระบายอากาศขั้นสูงสุดแล้ว\n"
            "กรุณาเขียนข้อความแจ้งเตือนด่วนภาษาไทยสั้นๆ กระชับ (2-3 บรรทัด) แจ้งเตือนความร้อนวิกฤต เปิดพัดลมทั้งสองตัวแล้ว และให้รีบตรวจสอบ ใส่ไอคอน 🚨🔥💨"
        )
    elif event_type == "stage2_deescalate":
        scenario = (
            "อุณหภูมิลดลงต่ำกว่า 38.5°C พ้นจุดวิกฤตแล้ว ระบบสั่งตัดปิดพัดลมระบายอากาศตัวที่ 2 (Fan 2 OFF) และคงการทำงานของพัดลมตัวที่ 1 (Fan 1 ON) ไว้เพื่อระบายความร้อนต่อเนื่อง\n"
            "กรุณาเขียนข้อความแจ้งเตือนภาษาไทยสั้นๆ กระชับ (2 บรรทัด) ใส่ไอคอน 🟡💨"
        )
    elif event_type == "normal_recovery":
        scenario = (
            "อุณหภูมิลดระดับกลับลงมาสู่สภาวะปกติใกล้เคียง Baseline เรียบร้อยแล้ว (ต่ำกว่า 34°C ปลอดภัย สั่งตัดปิดพัดลมระบายอากาศตัวที่ 1 แล้ว)\n"
            "กรุณาเขียนข้อความแจ้งเตือนภาษาไทยสั้นๆ สุภาพ (2 บรรทัด) แจ้งว่าสถานการณ์กลับสู่ภาวะปกติแล้ว ใส่ไอคอน ✅🌿"
        )
    else:
        scenario = f"ตรวจพบความผิดปกติของอุณหภูมิ: {context_info}"

    prompt = (
        "คุณคือระบบ AI ผู้ช่วยเฝ้าระวังเซนเซอร์ IoT ประจำบ้าน (ESP32-S3 + DHT11)\n"
        f"สถานการณ์: {scenario}\n"
        f"ข้อมูลปัจจุบัน: {context_info}\n\n"
        "เขียนข้อความตอบกลับโดยตรง ไม่ต้องมีคำเกริ่นนำ"
    )
    
    payload = {
        "model": NVIDIA_MODEL,
        "messages": [
            {"role": "system", "content": "You are a concise Thai IoT ventilation alert assistant."},
            {"role": "user", "content": prompt}
        ],
        "max_tokens": 120,
        "temperature": 0.5
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                NVIDIA_API_ONLINE = True
                return data["choices"][0]["message"]["content"].strip(), True
        except Exception as e:
            if attempt == 0:
                print(f"[{time.strftime('%H:%M:%S')}] NVIDIA API attempt 1 timed out/failed ({e}), retrying once...", flush=True)
                time.sleep(1)
                continue
            NVIDIA_API_ONLINE = False
            print(f"[{time.strftime('%H:%M:%S')}] [OFFLINE MODE] Cannot reach NVIDIA API ({e}). Falling back to local offline alert rule.", flush=True)
            return _get_offline_message(event_type, context_info), False


def _get_offline_message(event_type: str, context_info: str) -> str:
    """Generate localized deterministic offline alerts without cloud LLM dependencies."""
    if event_type == "stage1_35c":
        return (
            "⚠️ [โหมดออฟไลน์ / ระบบอัตโนมัติ]\n"
            "อุณหภูมิถึงเกณฑ์ Stage 1 (≥35°C)\n"
            "ระบบสั่งเปิดพัดลมระบายอากาศตัวที่ 1 (Fan 1 ON) เรียบร้อยแล้วเพื่อเร่งระบายความร้อน"
        )
    elif event_type == "stage2_40c":
        return (
            "🚨 [โหมดออฟไลน์ / วิกฤตความร้อน]\n"
            "อุณหภูมิถึงเกณฑ์ Stage 2 (≥40°C)\n"
            "ระบบสั่งเปิดพัดลมระบายอากาศตัวที่ 2 (Fan 2 ON) เสริมแรงลมสูงสุดทันที!"
        )
    elif event_type == "stage2_deescalate":
        return (
            "🟡 [โหมดออฟไลน์ / ปรับลดระดับความเสี่ยง]\n"
            "อุณหภูมิลดลงต่ำกว่า 38.5°C พ้นจุดวิกฤต\n"
            "ระบบสั่งตัดปิดพัดลมตัวที่ 2 (Fan 2 OFF) และคงพัดลมตัวที่ 1 ไว้เพื่อระบายอากาศต่อเนื่อง"
        )
    elif event_type == "normal_recovery":
        return (
            "✅ [โหมดออฟไลน์ / สถานะปกติ]\n"
            "อุณหภูมิลดกลับสู่เกณฑ์ปกติปลอดภัย (<34°C)\n"
            "ระบบสั่งตัดปิดพัดลมระบายอากาศทั้งหมดเรียบร้อยแล้ว"
        )
    return f"⚠️ [โหมดออฟไลน์] แจ้งเตือนเหตุการณ์ผิดปกติ: {context_info}"


def chat_with_ai(user_question: str, state_data: dict) -> tuple[str, str | None]:
    """Conversational AI assistant with Tool/Action Calling to control hardware.
    
    Returns (reply_text, action_command).
    action_command can be: 'fan1_on', 'fan1_off', 'fan2_on', 'fan2_off', 'all_on', 'all_off', 'auto', or None.
    """
    sensor = state_data.get("sensor", {})
    temp = sensor.get("temperature_c", "N/A")
    hum = sensor.get("humidity_percent", "N/A")
    f1 = "เปิดอยู่" if state_data.get("fan1") else "ปิดอยู่"
    f2 = "เปิดอยู่" if state_data.get("fan2") else "ปิดอยู่"
    
    context = (
        f"สถานะอุปกรณ์ IoT (ESP32-S3) ปัจจุบัน:\n"
        f"- อุณหภูมิห้อง: {temp} °C\n"
        f"- ความชื้นสัมพัทธ์: {hum} %RH\n"
        f"- พัดลมระบายอากาศตัวที่ 1 (Fan 1): {f1}\n"
        f"- พัดลมระบายอากาศตัวที่ 2 (Fan 2): {f2}\n"
        f"- เกณฑ์ความปลอดภัย: ห้ามปิดพัดลมเด็ดขาดหากอุณหภูมิยังสูง (≥34°C)! ต่ำกว่า 32°C จึงจะปลอดภัยที่จะปิดพัดลม"
    )

    url = "https://integrate.api.nvidia.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {NVIDIA_API_KEY}",
        "Content-Type": "application/json"
    }
    
    prompt = (
        "คุณคือ AI ผู้ช่วยอัจฉริยะประจำบ้านที่สามารถ 'สั่งการฮาร์ดแวร์พัดลม' (Hardware Actuator Agent) และตอบคำถามเซนเซอร์ได้\n"
        f"{context}\n\n"
        f"คำสั่งหรือคำถามจากผู้ใช้: \"{user_question}\"\n\n"
        "กฎเหล็กด้านความปลอดภัย (SAFETY CRITICAL RULES):\n"
        "1. หากอุณหภูมิห้องปัจจุบันยังสูง (≥ 34.0°C) 'ห้าม' ใส่แท็กสั่งปิดพัดลมเด็ดขาด ([ACTION:FAN1_OFF], [ACTION:ALL_OFF] ห้ามออกเด็ดขาด!) แม้ผู้ใช้จะพิมพ์สั่งปิดก็ตาม ให้ปฏิเสธอย่างสุภาพและอธิบายว่าอุณหภูมิยังร้อนเกินไป (≥34°C) ต้องเปิดพัดลมระบายความร้อนเพื่อความปลอดภัย\n"
        "2. อนุญาตให้ปิดพัดลมได้เฉพาะเมื่ออุณหภูมิลดลงต่ำกว่าเกณฑ์ปลอดภัย (< 34.0°C) เท่านั้น\n"
        "3. หากผู้ใช้ไม่ได้สั่งเปิดหรือปิดพัดลม ให้ตอบคำถามข้อมูลทั่วไปโดย 'ไม่ต้องใส่แท็ก ACTION ใดๆ ทั้งสิ้น'\n"
        "4. แท็กสั่งการที่รองรับ (ใส่เฉพาะเมื่อได้รับคำสั่งและผ่านเกณฑ์ความปลอดภัย):\n"
        "- สั่งเปิดพัดลมตัวที่ 1: [ACTION:FAN1_ON]\n"
        "- สั่งปิดพัดลมตัวที่ 1 (เฉพาะเมื่อ temp < 34°C): [ACTION:FAN1_OFF]\n"
        "- สั่งเปิดพัดลมตัวที่ 2: [ACTION:FAN2_ON]\n"
        "- สั่งปิดพัดลมตัวที่ 2 (เฉพาะเมื่อ temp < 36°C): [ACTION:FAN2_OFF]\n"
        "- สั่งเปิดพัดลมทั้งหมด: [ACTION:ALL_ON]\n"
        "- สั่งปิดพัดลมทั้งหมด (เฉพาะเมื่อ temp < 34°C): [ACTION:ALL_OFF]\n"
        "- สั่งกลับโหมดอัตโนมัติ: [ACTION:AUTO]\n\n"
        "เขียนตอบผู้ใช้เป็นภาษาไทยอย่างสุภาพและกระชับ (2-3 บรรทัด)"
    )
    
    payload = {
        "model": NVIDIA_MODEL,
        "messages": [
            {"role": "system", "content": "You are a smart Thai IoT automation assistant that can control fans."},
            {"role": "user", "content": prompt}
        ],
        "max_tokens": 220,
        "temperature": 0.4
    }
    
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw_reply = data["choices"][0]["message"]["content"].strip()
            
            # Parse ACTION tag
            action = None
            for act in ("FAN1_ON", "FAN1_OFF", "FAN2_ON", "FAN2_OFF", "ALL_ON", "ALL_OFF", "AUTO"):
                tag = f"[ACTION:{act}]"
                if tag in raw_reply:
                    action = act.lower()
                    raw_reply = raw_reply.replace(tag, "").strip()
                    break
                    
            return raw_reply, action
    except Exception as e:
        return (
            f"🤖 [AI Assistant]\n"
            f"ปัจจุบันอุณหภูมิอยู่ที่ {temp}°C ความชื้น {hum}%\n"
            f"พัดลม 1: {f1} | พัดลม 2: {f2}\n"
            f"(ข้อความตอบรับออฟไลน์: {e})",
            None
        )


def extract_hardware_intent(user_text: str) -> str | None:
    """Robust natural language intent parser for Thai IoT hardware control."""
    q = user_text.lower().strip()
    
    # Ignore questions inquiring about status or when system will turn off/on
    if any(w in q for w in ("ตอนไหน", "เมื่อไหร่", "ทำไม", "หรือยัง", "รึยัง", "ไหม", "มั้ย", "เท่าไหร่", "กี่")):
        return None

    # Auto mode
    if any(w in q for w in ("อัตโนมัติ", "ออโต้", "/auto", "ตามอุณหภูมิ")):
        return "auto"
        
    # Turning ON
    if "เปิด" in q or "on" in q or "start" in q:
        if any(w in q for w in ("หมด", "ทั้งหมด", "ทั้งสอง", "ทั้ง 2", "2 ตัว", "สองตัว", "ทุกตัว", "all")):
            return "all_on"
        elif any(w in q for w in ("ตัวที่ 2", "ตัว 2", "เบอร์ 2", "fan2", "พัดลม 2", "พัดลม2", "2", "สอง")):
            return "fan2_on"
        elif any(w in q for w in ("ตัวที่ 1", "ตัว 1", "เบอร์ 1", "fan1", "พัดลม 1", "พัดลม1", "1", "หนึ่ง")):
            return "fan1_on"
        elif "พัดลม" in q:
            return "fan1_on"

    # Turning OFF (Must be an imperative command)
    if "ปิด" in q or "off" in q or "stop" in q:
        if any(w in q for w in ("หมด", "ทั้งหมด", "ทั้งสอง", "ทั้ง 2", "2 ตัว", "สองตัว", "ทุกตัว", "all")):
            return "all_off"
        elif any(w in q for w in ("ตัวที่ 2", "ตัว 2", "เบอร์ 2", "fan2", "พัดลม 2", "พัดลม2", "2", "สอง")):
            return "fan2_off"
        elif any(w in q for w in ("ตัวที่ 1", "ตัว 1", "เบอร์ 1", "fan1", "พัดลม 1", "พัดลม1", "1", "หนึ่ง")):
            return "fan1_off"
        elif "พัดลม" in q:
            return "all_off"
            
    return None


class SmartVentilationManager:
    """Manages Fan 1 and Fan 2 based on temperature thresholds and triggers AI alerts."""
    def __init__(self):
        self.fan1_active = False
        self.fan2_active = False
        self.alert_level = 0  # 0=normal, 1=over 35C, 2=over 40C
        self.last_alert_time = 0
        self.last_feedback_status = "idle"
        self.last_feedback_alert_time = 0
        self.last_board_safety_level = None
        self.manual_override = False
        self.calibrating_baseline = False
        self.safety_lock_enabled = True  # Default: Safety Interlock ON

    def toggle_safety(self, enabled: bool | None = None) -> bool:
        if enabled is None:
            self.safety_lock_enabled = not self.safety_lock_enabled
        else:
            self.safety_lock_enabled = enabled
        return self.safety_lock_enabled

    def trigger_baseline_calibration(self):
        self.calibrating_baseline = True
        self.alert_level = 0

    def _check_feedback_alert(self, state):
        """Send one deterministic Telegram alert per feedback-state transition."""
        feedback = state.get("fan_feedback", {})
        status = feedback.get("status", "idle")
        notify_statuses = {
            "relay_not_working", "sensor_not_responding", "fan_failed",
            "fan_too_weak", "external_heat", "cooling_effective",
        }
        if status == self.last_feedback_status:
            return
        self.last_feedback_status = status
        if status not in notify_statuses:
            return

        sensor = state.get("sensor", {})
        temperature = sensor.get("temperature_c", "N/A")
        humidity = sensor.get("humidity_percent", "N/A")
        confidence = feedback.get("confidence", 0.0)
        readback = feedback.get("readback_level", "N/A")
        evidence = feedback.get("evidence", "unknown")
        title = ("[ACTUATOR FEEDBACK RECOVERY]" if status == "cooling_effective"
                 else "[ACTUATOR FEEDBACK ALERT]")
        message = (
            "%s\n"
            "Status: %s\n"
            "Temperature: %s C | Humidity: %s %%RH\n"
            "Relay readback level: %s\n"
            "Confidence: %.2f\n"
            "Evidence: %s\n"
            "The edge safety policy remains in control; inspect the fan, relay and sensor."
            % (title, status, temperature, humidity, readback, float(confidence), evidence)
        )
        print("[%s] >>> TELEGRAM: actuator feedback %s" %
              (time.strftime('%H:%M:%S'), status), flush=True)
        threading.Thread(target=send_telegram, args=(message,), daemon=True).start()

    def check(self, state):
        anomaly = state.get("anomaly", {})
        anom_ready = anomaly.get("ready", False)

        # Baseline completion detection
        if self.calibrating_baseline and anom_ready:
            self.calibrating_baseline = False
            center = anomaly.get("center")
            scale = anomaly.get("scale")
            center_c = round(center * 50.0, 1) if center is not None else "N/A"
            sensor = state.get("sensor", {})
            temp = sensor.get("temperature_c", "N/A")
            hum = sensor.get("humidity_percent", "N/A")
            print(f"[{time.strftime('%H:%M:%S')}] >>> Baseline calibration COMPLETE: Center={center} ({center_c}C), Scale={scale}", flush=True)
            msg = (
                "🎯✅ [เรียนรู้ Baseline สำเร็จเรียบร้อย!]\n"
                "ระบบ Frozen MAD บันทึกสถิติสภาวะปกติครบ 10 ค่าแล้วครับ\n\n"
                f"📌 ค่าอุณหภูมิอ้างอิงปกติ (Baseline Center): {center_c} °C (norm: {center})\n"
                f"📏 ค่าการกระจายตัว (Scale MAD): {scale}\n"
                f"🌡 อุณหภูมิปัจจุบัน: {temp} °C | ความชื้น: {hum} %RH\n"
                f"🛡 สถานะ: Sentinel Anomaly พร้อมตรวจจับความผิดปกติแบบ Real-time แล้วครับ"
            )
            threading.Thread(target=send_telegram, args=(msg,), daemon=True).start()

        self._check_feedback_alert(state)

        if self.manual_override:
            # Sync with ESP32 reported state
            self.fan1_active = state.get("fan1", self.fan1_active)
            self.fan2_active = state.get("fan2", self.fan2_active)
            return

        sensor = state.get("sensor", {})
        temp = sensor.get("temperature_c")
        hum = sensor.get("humidity_percent")

        if temp is None:
            return

        # Always sync with physical relay state reported by ESP32
        previous_fans_active = self.fan1_active or self.fan2_active
        previous_board_level = self.last_board_safety_level
        self.fan1_active = state.get("fan1", self.fan1_active)
        self.fan2_active = state.get("fan2", self.fan2_active)
        board_level = state.get("safety", {}).get("level")
        self.last_board_safety_level = board_level

        karc = state.get("karc_prediction", {})
        pred_t = karc.get("forecast")
        karc_ready = karc.get("ready", False)

        now = time.time()
        event_to_trigger = None
        alert_title = None

        # Logic for Stage 2: Actual >= 36.0 C
        if temp >= 36.0:
            if self.alert_level < 2:
                event_to_trigger = "stage2_36c"
                alert_title = "🚨🚨 [วิกฤต: อุณหภูมิสูงแตะ 36°C - เปิดพัดลม 2 ตัวเต็มกำลัง]"
                new_alert_level = 2
            else:
                new_alert_level = 2

        # Logic for Stage 1: Actual >= 34.0 C
        elif temp >= 34.0:
            if self.alert_level == 2 and temp < 35.0:
                event_to_trigger = "stage2_deescalate"
                alert_title = "🟡 [พ้นจุดวิกฤต: ตัดพัดลมตัวที่ 2 - คงพัดลมตัวที่ 1]"
                new_alert_level = 1
            elif self.alert_level < 1:
                event_to_trigger = "stage1_34c"
                alert_title = "🚨 [เตือนภัย: อุณหภูมิแตะ 34°C - ไฟ LED สีแดงกระพริบ / พัดลม 1 ทำงาน]"
                new_alert_level = 1
            else:
                new_alert_level = self.alert_level

        # Logic for KARC Early Warning: Actual < 34 C but Predicted >= 33.5 C
        elif karc_ready and pred_t is not None and pred_t >= 33.5 and self.alert_level == 0:
            event_to_trigger = "early_warning_karc"
            alert_title = f"🔮 [KARC Early Warning] แนวโน้มอุณหภูมิ {pred_t}°C — คำแนะนำให้เฝ้าระวัง การควบคุมพัดลมใช้ค่าที่วัดจริง"
            new_alert_level = 0.5  # Soft alert level for early warning

        # Logic for Return to Normal: Temp falls back below 32 C
        elif temp < 32.0:
            recovered_from_board_cooling = (previous_board_level is not None and
                                             previous_board_level > 0 and
                                             board_level == 0)
            if (self.alert_level > 0 or previous_fans_active or
                    recovered_from_board_cooling):
                event_to_trigger = "normal_recovery"
                alert_title = "✅ [สถานะปกติ: อุณหภูมิลดลงสู่เกณฑ์ปลอดภัย (<32°C) - ปิดพัดลมทั้งหมด]"
                new_alert_level = 0
            else:
                new_alert_level = 0
        else:
            new_alert_level = self.alert_level

        # State transition triggers are high-priority (bypass cooldown on level change)
        level_changed = (new_alert_level != self.alert_level)
        if event_to_trigger and (level_changed or (now - self.last_alert_time > 30)):
            self.alert_level = new_alert_level
            print(f"[{time.strftime('%H:%M:%S')}] >>> EVENT: {event_to_trigger}! Temp={temp}C Hum={hum}% (level={self.alert_level})", flush=True)
            context = f"อุณหภูมิปัจจุบัน: {temp} °C, ความชื้น: {hum} %RH, สถานะพัดลม: Fan1={'เปิด' if self.fan1_active else 'ปิด'}, Fan2={'เปิด' if self.fan2_active else 'ปิด'}"
            
            def worker(ev, title, ctx):
                ai_text, is_online = ask_nvidia_ai(ev, ctx)
                mode_tag = "🌐 [NVIDIA AI Online]" if is_online else "📡 [Edge Offline Mode]"
                msg = f"{title}\n{mode_tag}\n\n{ai_text}\n\n📊 ข้อมูล: อุณหภูมิ {temp}°C | ความชื้น {hum}%\n⏱ เวลา: {time.strftime('%Y-%m-%d %H:%M:%S')}"
                send_telegram(msg)

            threading.Thread(target=worker, args=(event_to_trigger, alert_title, context), daemon=True).start()
            self.last_alert_time = now
        elif level_changed:
            self.alert_level = new_alert_level


def influx_line(state, timestamp_ns, fan_mgr):
    sensor = state.get("sensor", {})
    anomaly = state.get("anomaly", {})
    telemetry = state.get("telemetry", {})
    karc = state.get("karc_prediction", {})
    pred_temp = karc.get("forecast")
    if pred_temp is None:
        pred_temp = float(sensor.get("temperature_c", 0))
    slope = float(karc.get("slope") or 0.0)

    fields = [
        "temperature_c=%s" % float(sensor.get("temperature_c", 0)),
        "predicted_temp_c=%s" % float(pred_temp),
        "temp_slope=%s" % float(slope),
        "humidity_percent=%s" % float(sensor.get("humidity_percent", 0)),
        "anomaly_score=%s" % float(anomaly.get("score") or 0),
        "alarm=%s" % str(bool(anomaly.get("alarm"))).lower(),
        "fan1=%s" % str(bool(fan_mgr.fan1_active)).lower(),
        "fan2=%s" % str(bool(fan_mgr.fan2_active)).lower(),
        "samples=%di" % int(state.get("samples", 0)),
        "logical_messages=%di" % int(state.get("sent", 0)),
        "overruns=%di" % int(state.get("overruns", 0)),
        "max_error=%s" % float(state.get("max_error", 0)),
        "logical_send=%s" % str(bool(telemetry.get("send"))).lower(),
        "logical_reason=\"%s\"" % str(telemetry.get("reason", "unknown")),
        "latent_label=\"%s\"" % str(telemetry.get("semantic_label", state.get("latent", {}).get("label", "waiting"))),
    ]
    return ("iot_reading,device=esp32-s3,source=%s %s %d" %
            (state.get("source", "unknown"), ",".join(fields), timestamp_ns)).encode()


def latent_rnd_line(state, timestamp_ns):
    """Return one compact, board-produced latent-runtime measurement.

    This deliberately records runtime observations only.  Accuracy, benchmark
    percentiles, and energy are emitted only by their dedicated experiments so
    that a production sensor sample cannot be mistaken for a benchmark result.
    """
    latent = state.get("latent", {})
    fields = [
        "latent_dimension=%di" % int(latent.get("dimension", 0)),
        "memory_slots_used=%di" % int(latent.get("memory_slots_used", 0)),
        "acceleration_temperature=%s" % float(latent.get("acceleration_temperature", 0)),
        "acceleration_humidity=%s" % float(latent.get("acceleration_humidity", 0)),
        "trajectory_gate_applied=%s" % str(
            bool(latent.get("trajectory_gate_applied", False))).lower(),
        "last_inference_us=%di" % int(state.get("last_inference_us", 0)),
        "inference_us_avg=%s" % float(state.get("inference_us_avg", 0)),
        "inference_samples=%di" % int(state.get("inference_samples", 0)),
        "max_inference_us=%di" % int(state.get("max_inference_us", 0)),
        "last_pipeline_us=%di" % int(state.get("last_pipeline_us", 0)),
        "last_sensor_read_us=%di" % int(state.get("last_sensor_read_us", 0)),
        "heap_free=%di" % int(state.get("heap_free", 0)),
        "overruns=%di" % int(state.get("overruns", 0)),
        "max_error=%s" % float(state.get("max_error", 0)),
    ]
    engine = str(state.get("latent_mode", "unknown")).replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")
    source = str(state.get("source", "unknown")).replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")
    return ("latent_rnd,device=esp32-s3,engine=%s,source=%s %s %d" %
            (engine, source, ",".join(fields), timestamp_ns)).encode()


def influx_payload(state, timestamp_ns, fan_mgr):
    return b"\n".join((influx_line(state, timestamp_ns, fan_mgr),
                       latent_rnd_line(state, timestamp_ns)))


from event_delivery import EventDelivery


class InfluxWriter:
    def __init__(self, url, token, org, bucket):
        self.endpoint = "%s/api/v2/write?%s" % (
            url.rstrip("/"), urlencode({"org": org, "bucket": bucket, "precision": "ns"}))
        self.token = token
        self.last_sample = None
        self.last_live_sample = None
        self.delivery = EventDelivery()

    def record(self, state, fan_mgr):
        if state.get("source") == "dht11" and "sensor_quality" in state:
            self._record_live(state)
        if "telemetry_events" in state and state.get("source") == "dht11":
            try:
                self.delivery.deliver(state, self._send_events)
            except OSError:
                pass
            state["transport"] = self.delivery.snapshot()
            return
        sample = state.get("samples")
        if sample is None or sample == self.last_sample:
            return
        # Influx receives only board-approved events and heartbeats; the USB
        # poller may still inspect health, but it no longer creates a row for
        # every sample.
        if not state.get("telemetry", {}).get("send"):
            self.last_sample = sample
            return
        row = influx_payload(state, time.time_ns(), fan_mgr)
        request = Request(self.endpoint, data=row, method="POST",
                          headers={"Authorization": "Token " + self.token,
                                   "Content-Type": "text/plain; charset=utf-8"})
        try:
            with urlopen(request, timeout=2) as response:
                pass
            self.last_sample = sample
        except Exception:
            pass

    def _record_live(self, state):
        """Write one small dashboard row per new DHT11 sample.

        This is deliberately separate from ``iot_reading``: the latter remains
        the EventGate's sparse audit stream, while ``iot_live`` makes the
        operator view move at the two-second DHT cadence.
        """
        sample = state.get("samples")
        if sample is None or sample == self.last_live_sample:
            return
        sensor = state.get("sensor") or {}
        temperature, humidity = sensor.get("temperature_c"), sensor.get("humidity_percent")
        if temperature is None and humidity is None:
            return
        safety = state.get("safety") or {}
        quality = state.get("sensor_quality") or {}
        latent = state.get("latent") or {}
        feedback = state.get("fan_feedback") or {}
        anomaly = state.get("anomaly") or {}
        def text(value):
            return str(value).replace("\\", "\\\\").replace('"', '\\"')
        fields = ["samples=%di" % int(sample),
                  'quality="%s"' % text(quality.get("status", "unknown")),
                  'latent_label="%s"' % text(latent.get("label", "unknown")),
                  "safety_level=%di" % int(safety.get("level", 0)),
                  'fan_feedback_status="%s"' % text(feedback.get("status", "unknown")),
                  "alarm=%s" % str(bool(anomaly.get("alarm", False))).lower()]
        if temperature is not None:
            fields.append("temperature_c=%s" % float(temperature))
        if humidity is not None:
            fields.append("humidity_percent=%s" % float(humidity))
        if anomaly.get("score") is not None:
            fields.append("anomaly_score=%s" % float(anomaly["score"]))
        row = ('iot_live,device=esp32-s3,source=dht11 %s %d' %
               (','.join(fields), time.time_ns())).encode()
        try:
            self._send_events(row)
            self.last_live_sample = sample
        except OSError:
            pass

    def _send_events(self, body):
        request = Request(self.endpoint, data=body, method="POST",
                          headers={"Authorization": "Token " + self.token,
                                   "Content-Type": "text/plain; charset=utf-8"})
        with urlopen(request, timeout=2) as response:
            if response.status != 204:
                raise OSError("InfluxDB returned HTTP %s" % response.status)


class BoardLink:
    def __init__(self, port, baud=115200):
        self.serial = serial.Serial(port, baudrate=baud, timeout=1.0,
                                    write_timeout=1.0, dsrdtr=False, rtscts=False)
        self.lock = threading.Lock()
        self.responses = queue.Queue()
        self.stop = threading.Event()
        self.latest_state = None
        self.state_lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        time.sleep(2.0)
        self.serial.reset_input_buffer()

    def _read(self):
        while not self.stop.is_set():
            try:
                line = self.serial.readline().decode("utf-8", "replace").strip()
            except (OSError, serial.SerialException):
                return
            if line.startswith("~MODELESS "):
                try:
                    payload = json.loads(line[len("~MODELESS "):])
                    if "runtime" in payload or "sensor" in payload:
                        with self.state_lock:
                            self.latest_state = payload
                    self.responses.put(payload)
                except json.JSONDecodeError:
                    pass

    def get_cached_state(self):
        with self.state_lock:
            if self.latest_state:
                return dict(self.latest_state)
            return None

    def request(self, command, timeout=2.5):
        with self.lock:
            # Clear response queue
            while True:
                try:
                    self.responses.get_nowait()
                except queue.Empty:
                    break
            self.serial.write(("~MODELESS " + command + "\r\n").encode("ascii"))
            self.serial.flush()
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    remaining = max(0.1, deadline - time.time())
                    response = self.responses.get(timeout=remaining)
                    # If this was a CONTROL command, return whatever response arrived
                    if command.startswith("CONTROL"):
                        if "error" in response:
                            raise ValueError(response["error"])
                        return response
                    # If STATE was requested, return if it looks like state
                    if command == "STATE":
                        if "sensor" in response or "samples" in response:
                            return response
                except queue.Empty:
                    break
            raise TimeoutError("ESP32-S3 did not answer over USB Serial for: " + command)

    def close(self):
        self.stop.set()
        try:
            self.serial.close()
        except Exception:
            pass
        self.reader.join(timeout=1)


def telegram_command_listener(link, fan_mgr, stop_event):
    """Poll Telegram bot for incoming commands to toggle fans or check status."""
    print("Telegram Command Listener ACTIVE (@kat_bot123556bot)", flush=True)
    offset = load_telegram_offset()

    # A missing cursor means this is the first run after installing the
    # durable cursor.  Do not replay an entire chat history and flood the bot.
    if offset is None:
        try:
            backlog = telegram_updates(0, timeout=0).get("result", [])
            offset = max((item["update_id"] for item in backlog), default=-1) + 1
            save_telegram_offset(offset)
            print(
                f"[{time.strftime('%H:%M:%S')}] Telegram cursor initialized at {offset}; "
                f"skipped {len(backlog)} historical update(s)",
                flush=True,
            )
        except Exception as error:
            # Retrying with zero is safe: no update has been acted on yet.
            offset = 0
            print(f"[{time.strftime('%H:%M:%S')}] Telegram cursor initialization failed: {error}", flush=True)

    while not stop_event.is_set():
        try:
            data = telegram_updates(offset, timeout=5)

            for item in data.get("result", []):
                offset = item["update_id"] + 1
                # Advance before actuation so a process restart cannot replay
                # a potentially unsafe fan command or generate a reply flood.
                save_telegram_offset(offset)
                msg = item.get("message", {})
                chat_id = msg.get("chat", {}).get("id")
                if not TELEGRAM_CHAT_ID or str(chat_id) != str(TELEGRAM_CHAT_ID):
                    continue   # only the configured operator chat may actuate the fan
                text = (msg.get("text") or "").strip().lower()

                if not text:
                    continue

                print(f"[{time.strftime('%H:%M:%S')}] Received Telegram Command: '{text}' from {chat_id}", flush=True)

                reply_text = ""
                if text in ("/fan1_on", "เปิดพัดลม1", "เปิดพัดลม 1", "fan1 on"):
                    fan_mgr.manual_override = True
                    link.request("CONTROL op=fan1&value=on")
                    fan_mgr.fan1_active = True
                    reply_text = "💨 [คำสั่งสำเร็จ] สั่งเปิดพัดลมตัวที่ 1 (Fan 1 ON) ผ่าน Relay เรียบร้อยแล้วครับ!"

                elif text in ("/fan1_off", "ปิดพัดลม1", "ปิดพัดลม 1", "fan1 off"):
                    st = link.get_cached_state() or link.request("STATE")
                    cur_temp = st.get("sensor", {}).get("temperature_c")
                    if fan_mgr.safety_lock_enabled and cur_temp is not None and cur_temp >= 34.0:
                        reply_text = (
                            f"⚠️ [ระบบความปลอดภัยไม่อนุญาตให้ปิดพัดลม 1]\n"
                            f"อุณหภูมิห้องยังสูง ({cur_temp}°C ≥ 34.0°C) ต้องเปิดระบายความร้อนครับ\n"
                            f"💡 หากเป็นกรณีฉุกเฉินต้องการบังคับปิดจริงๆ ให้พิมพ์คำสั่ง: /safety เพื่อปลดล็อกกฎความปลอดภัย"
                        )
                    else:
                        fan_mgr.manual_override = True
                        link.request("CONTROL op=fan1&value=off")
                        fan_mgr.fan1_active = False
                        reply_text = "🛑 [คำสั่งสำเร็จ] สั่งปิดพัดลมตัวที่ 1 (Fan 1 OFF) ผ่าน Relay เรียบร้อยแล้วครับ"

                elif text in ("/fan2_on", "เปิดพัดลม2", "เปิดพัดลม 2", "fan2 on"):
                    fan_mgr.manual_override = True
                    link.request("CONTROL op=fan2&value=on")
                    fan_mgr.fan2_active = True
                    reply_text = "💨 [คำสั่งสำเร็จ] สั่งเปิดพัดลมตัวที่ 2 (Fan 2 ON) ผ่าน Relay เรียบร้อยแล้วครับ!"

                elif text in ("/fan2_off", "ปิดพัดลม2", "ปิดพัดลม 2", "fan2 off"):
                    st = link.get_cached_state() or link.request("STATE")
                    cur_temp = st.get("sensor", {}).get("temperature_c")
                    if fan_mgr.safety_lock_enabled and cur_temp is not None and cur_temp >= 36.0:
                        reply_text = (
                            f"⚠️ [ระบบความปลอดภัยไม่อนุญาตให้ปิดพัดลม 2]\n"
                            f"อุณหภูมิยังวิกฤต ({cur_temp}°C ≥ 36.0°C) ต้องเปิดพัดลมคู่ครับ\n"
                            f"💡 หากเป็นกรณีฉุกเฉินต้องการบังคับปิดจริงๆ ให้พิมพ์คำสั่ง: /safety เพื่อปลดล็อกกฎความปลอดภัย"
                        )
                    else:
                        fan_mgr.manual_override = True
                        link.request("CONTROL op=fan2&value=off")
                        fan_mgr.fan2_active = False
                        reply_text = "🛑 [คำสั่งสำเร็จ] สั่งปิดพัดลมตัวที่ 2 (Fan 2 OFF) ผ่าน Relay เรียบร้อยแล้วครับ"

                elif text in ("/all_on", "เปิดหมด", "เปิดพัดลมทั้งหมด"):
                    fan_mgr.manual_override = True
                    link.request("CONTROL op=fan1&value=on")
                    link.request("CONTROL op=fan2&value=on")
                    fan_mgr.fan1_active = True
                    fan_mgr.fan2_active = True
                    reply_text = "💨💨 [คำสั่งสำเร็จ] สั่งเปิดพัดลมระบายอากาศทั้ง 2 ตัวเต็มกำลังแล้วครับ!"

                elif text in ("/all_off", "ปิดหมด", "ปิดพัดลมทั้งหมด"):
                    st = link.get_cached_state() or link.request("STATE")
                    cur_temp = st.get("sensor", {}).get("temperature_c")
                    if fan_mgr.safety_lock_enabled and cur_temp is not None and cur_temp >= 34.0:
                        reply_text = (
                            f"⚠️ [ระบบความปลอดภัยไม่อนุญาตให้ปิดพัดลมทั้งหมด]\n"
                            f"อุณหภูมิห้องยังสูง ({cur_temp}°C ≥ 34.0°C) ต้องเปิดระบายความร้อนครับ\n"
                            f"💡 หากเป็นกรณีฉุกเฉินต้องการบังคับปิดจริงๆ ให้พิมพ์คำสั่ง: /safety เพื่อปลดล็อกกฎความปลอดภัย"
                        )
                    else:
                        fan_mgr.manual_override = True
                        link.request("CONTROL op=fan1&value=off")
                        link.request("CONTROL op=fan2&value=off")
                        fan_mgr.fan1_active = False
                        fan_mgr.fan2_active = False
                        reply_text = "🛑 [คำสั่งสำเร็จ] สั่งปิดพัดลมระบายอากาศทั้งหมดเรียบร้อยแล้วครับ"

                elif text in ("/safety", "/safety_override", "ปลดล็อกความปลอดภัย", "เซฟตี้"):
                    is_safe = fan_mgr.toggle_safety()
                    if not is_safe:
                        reply_text = (
                            "🚨🔓 [EMERGENCY SAFETY OVERRIDE: ปลดล็อกฉุกเฉิน]\n"
                            "ระบบความปลอดภัยถูก 'ปิดการทำงานชั่วคราว' แล้ว!\n"
                            "⚠️ คุณสามารถสั่งปิดพัดลม (/fan1_off หรือ /all_off) ได้ตามต้องการแม้ว่าอุณหภูมิจะสูง\n\n"
                            "💡 หากต้องการเปิดระบบความปลอดภัยกลับคืน ให้พิมพ์คำสั่ง: /safety อีกครั้งครับ"
                        )
                    else:
                        reply_text = (
                            "🛡🔒 [SAFETY LOCK ENABLED: เปิดการป้องกัน]\n"
                            "ระบบความปลอดภัยกลับมาทำงานตามปกติแล้วครับ\n"
                            "✅ พัดลมจะไม่สามารถถูกสั่งปิดได้หากอุณหภูมิห้องยังสูงเกินเกณฑ์ (≥34°C)"
                        )

                elif text in ("/auto", "ออโต้", "กลับโหมดอัตโนมัติ"):
                    fan_mgr.manual_override = False
                    link.request("CONTROL op=auto")
                    reply_text = "🤖 [เปลี่ยนโหมด] กลับสู่โหมดควบคุมอัตโนมัติตามอุณหภูมิ (Auto Temperature Stage) เรียบร้อยแล้วครับ"

                elif text in ("/set_baseline", "/reset_baseline", "ตั้งเบสไลน์", "เซ็ตเบสไลน์", "รีเซ็ตเบสไลน์"):
                    link.request("CONTROL op=reset")
                    fan_mgr.trigger_baseline_calibration()
                    reply_text = (
                        "🎯 [เริ่มเก็บ Baseline ใหม่สำเร็จ]\n"
                        "บอร์ด ESP32-S3 กำลังเก็บสถิติอุณหภูมิสภาวะปกติ 10 ค่าถัดไป (~20 วินาที)\n"
                        "กรุณาปล่อยให้เซนเซอร์อยู่ในอุณหภูมิห้องปกติ เมื่อเก็บครบแล้วผมจะส่งแจ้งเตือนให้ทราบทันทีครับ!"
                    )

                elif text in ("/status", "สถานะ", "อุณหภูมิ"):
                    st = link.request("STATE")
                    sensor = st.get("sensor", {})
                    temp = sensor.get("temperature_c")
                    hum = sensor.get("humidity_percent")
                    f1 = "เปิด 🟢" if st.get("fan1") else "ปิด ⚪"
                    f2 = "เปิด 🟢" if st.get("fan2") else "ปิด ⚪"
                    mode = "Manual (สั่งมือ)" if fan_mgr.manual_override else "Auto (อุณหภูมิ)"
                    reply_text = (
                        f"📊 [รายงานสถานะปัจจุบัน]\n"
                        f"🌡 อุณหภูมิ: {temp} °C\n"
                        f"💧 ความชื้น: {hum} %RH\n"
                        f"🌀 พัดลม 1: {f1}\n"
                        f"🌀 พัดลม 2: {f2}\n"
                        f"⚙️ โหมดควบคุม: {mode}"
                    )
                elif text in ("/start", "/help", "ช่วย", "เมนู"):
                    reply_text = (
                        "👋 ยินดีต้อนรับสู่ระบบผู้ช่วยอัจฉริยะ ESP32-S3 AI Agent\n\n"
                        "💡 คุณสามารถ 'พิมพ์คุยภาษาคน' กับผมได้เลย เช่น:\n"
                        "💬 \"ช่วยตรวจสอบอุณหภูมิให้หน่อย\"\n"
                        "💬 \"ตอนนี้อากาศร้อนไหม ต้องเปิดพัดลมไหม\"\n"
                        "💬 \"สถานการณ์ในห้องเป็นอย่างไรบ้าง\"\n\n"
                        "หรือใช้คำสั่งควบคุมด่วน:\n"
                        "🔹 /status - ดูข้อมูลเซนเซอร์และพัดลมแบบละเอียด\n"
                        "🔹 /fan1_on หรือ 'เปิดพัดลม 1'\n"
                        "🔹 /fan1_off หรือ 'ปิดพัดลม 1'\n"
                        "🔹 /fan2_on หรือ 'เปิดพัดลม 2'\n"
                        "🔹 /fan2_off หรือ 'ปิดพัดลม 2'\n"
                        "🔹 /all_on หรือ 'เปิดพัดลม 2 ตัว' / 'เปิดหมด'\n"
                        "🔹 /all_off หรือ 'ปิดหมด'\n"
                        "🔹 /safety หรือ 'ปลดล็อกความปลอดภัย' - ปลดล็อกฉุกเฉินให้ปิดพัดลมได้แม้ร้อน\n"
                        "🔹 /auto หรือ 'ออโต้' - โหมดอัตโนมัติ\n"
                        "🔹 /set_baseline หรือ 'เซ็ตเบสไลน์' - รีเซ็ตเพื่อเรียนรู้สภาวะปกติใหม่"
                    )
                elif any(kw in text for kw in ("เปิดพัดลม 2 ตัว", "เปิดพัดลมสองตัว", "เปิดพัดลมทั้งหมด")):
                    fan_mgr.manual_override = True
                    link.request("CONTROL op=fan1&value=on")
                    link.request("CONTROL op=fan2&value=on")
                    fan_mgr.fan1_active = True
                    fan_mgr.fan2_active = True
                    reply_text = "💨💨 [คำสั่งสำเร็จ] สั่งเปิดพัดลมระบายอากาศทั้ง 2 ตัวเต็มกำลังแล้วครับ!"
                elif text in ("เปิดพัดลม", "เปิดพัดลมหน่อย"):
                    fan_mgr.manual_override = True
                    link.request("CONTROL op=fan1&value=on")
                    fan_mgr.fan1_active = True
                    reply_text = "💨 [คำสั่งสำเร็จ] สั่งเปิดพัดลมตัวที่ 1 (Fan 1 ON) เรียบร้อยแล้วครับ!"
                else:
                    # Natural language / conversational query -> Route to NVIDIA LLM with Live IoT state
                    print(f"[{time.strftime('%H:%M:%S')}] Routing conversation query to AI: '{text}'", flush=True)
                    try:
                        st = link.request("STATE")
                        st["fan1"] = fan_mgr.fan1_active
                        st["fan2"] = fan_mgr.fan2_active
                        
                        # Direct intent check guarantees hardware execution
                        direct_action = extract_hardware_intent(text)
                        ai_reply, ai_action = chat_with_ai(msg.get("text") or text, st)
                        action = direct_action or ai_action
                        
                        # Execute AI action if requested with strict safety interlock
                        cur_temp = st.get("sensor", {}).get("temperature_c")
                        act_ack = ""
                        if action == "fan1_on":
                            fan_mgr.manual_override = True
                            link.request("CONTROL op=fan1&value=on")
                            fan_mgr.fan1_active = True
                            act_ack = "\n\n⚡ [ดำเนินการ] สั่งเปิดพัดลมตัวที่ 1 (Fan 1 ON) ให้แล้วครับ"
                        elif action == "fan1_off":
                            if fan_mgr.safety_lock_enabled and cur_temp is not None and cur_temp >= 34.0:
                                act_ack = f"\n\n⚠️ [ระบบความปลอดภัยปฏิเสธการปิด] อุณหภูมิห้องยังสูง ({cur_temp}°C ≥ 34.0°C) ต้องเปิดระบายความร้อนครับ\n💡 หากเป็นกรณีฉุกเฉินต้องการบังคับปิด ให้พิมพ์คำสั่ง: /safety"
                            else:
                                fan_mgr.manual_override = True
                                link.request("CONTROL op=fan1&value=off")
                                fan_mgr.fan1_active = False
                                act_ack = "\n\n🛑 [ดำเนินการ] สั่งปิดพัดลมตัวที่ 1 (Fan 1 OFF) ให้แล้วครับ"
                        elif action == "fan2_on":
                            fan_mgr.manual_override = True
                            link.request("CONTROL op=fan2&value=on")
                            fan_mgr.fan2_active = True
                            act_ack = "\n\n⚡ [ดำเนินการ] สั่งเปิดพัดลมตัวที่ 2 (Fan 2 ON) ให้แล้วครับ"
                        elif action == "fan2_off":
                            if fan_mgr.safety_lock_enabled and cur_temp is not None and cur_temp >= 36.0:
                                act_ack = f"\n\n⚠️ [ระบบความปลอดภัยปฏิเสธการปิด] อุณหภูมิยังวิกฤต ({cur_temp}°C ≥ 36.0°C) ต้องเปิดพัดลมคู่ครับ\n💡 หากเป็นกรณีฉุกเฉินต้องการบังคับปิด ให้พิมพ์คำสั่ง: /safety"
                            else:
                                fan_mgr.manual_override = True
                                link.request("CONTROL op=fan2&value=off")
                                fan_mgr.fan2_active = False
                                act_ack = "\n\n🛑 [ดำเนินการ] สั่งปิดพัดลมตัวที่ 2 (Fan 2 OFF) ให้แล้วครับ"
                        elif action == "all_on":
                            fan_mgr.manual_override = True
                            link.request("CONTROL op=fan1&value=on")
                            link.request("CONTROL op=fan2&value=on")
                            fan_mgr.fan1_active = True
                            fan_mgr.fan2_active = True
                            act_ack = "\n\n💨💨 [ดำเนินการ] สั่งเปิดพัดลมทั้ง 2 ตัวเต็มกำลังให้แล้วครับ"
                        elif action == "all_off":
                            if fan_mgr.safety_lock_enabled and cur_temp is not None and cur_temp >= 34.0:
                                act_ack = f"\n\n⚠️ [ระบบความปลอดภัยปฏิเสธการปิด] อุณหภูมิห้องยังสูง ({cur_temp}°C ≥ 34.0°C) จึงคงสถานะเปิดพัดลมไว้เพื่อความปลอดภัยครับ\n💡 หากเป็นกรณีฉุกเฉินต้องการบังคับปิด ให้พิมพ์คำสั่ง: /safety"
                            else:
                                fan_mgr.manual_override = True
                                link.request("CONTROL op=fan1&value=off")
                                link.request("CONTROL op=fan2&value=off")
                                fan_mgr.fan1_active = False
                                fan_mgr.fan2_active = False
                                act_ack = "\n\n🛑 [ดำเนินการ] สั่งปิดพัดลมระบายอากาศทั้งหมดให้แล้วครับ"
                        elif action == "auto":
                            fan_mgr.manual_override = False
                            link.request("CONTROL op=auto")
                            act_ack = "\n\n🤖 [ดำเนินการ] คืนการควบคุมให้ระบบอัตโนมัติเรียบร้อยครับ"
                            
                        reply_text = ai_reply + act_ack
                    except Exception as err:
                        reply_text = f"🤖 ขออภัยครับ ไม่สามารถดำเนินการได้ในขณะนี้ ({err})"

                if reply_text:
                    send_telegram(reply_text)

        except Exception as e:
            print(f"[{time.strftime('%H:%M:%S')}] Telegram Listener Exception: {e}", flush=True)
            time.sleep(2)

        time.sleep(0.5)


def background_poller(link, influx, fan_mgr, stop_event):
    while not stop_event.is_set():
        try:
            state = link.request("STATE", timeout=2.0)
            if influx:
                influx.record(state, fan_mgr)
            if fan_mgr:
                fan_mgr.check(state)
        except Exception:
            pass
        time.sleep(1.0)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", default="COM4", help="Board serial port")
    parser.add_argument("--http-port", type=int, default=8765)
    parser.add_argument("--influx-url", default="http://127.0.0.1:8086")
    parser.add_argument("--influx-token", default=os.environ.get("INFLUX_TOKEN", ""))
    parser.add_argument("--influx-org", default="modelless-lab")
    parser.add_argument("--influx-bucket", default="iot")
    parser.add_argument("--influx-enabled", action="store_true",
                        help="Enable optional InfluxDB recording (off by default)")
    parser.add_argument("--simulate-offline", action="store_true", help="Simulate AI API failure and run in offline fallback mode")
    args = parser.parse_args()

    global SIMULATE_OFFLINE
    SIMULATE_OFFLINE = args.simulate_offline
    if SIMULATE_OFFLINE:
        print(">>> [SIMULATION] Starting in FORCED OFFLINE MODE (--simulate-offline) <<<", flush=True)

    link = BoardLink(args.port)
    fan_mgr = SmartVentilationManager()
    influx = (InfluxWriter(args.influx_url, args.influx_token, args.influx_org,
                           args.influx_bucket) if args.influx_enabled else None)

    stop_event = threading.Event()
    poller = threading.Thread(target=background_poller, args=(link, influx, fan_mgr, stop_event), daemon=True)
    poller.start()

    tg_listener = threading.Thread(target=telegram_command_listener, args=(link, fan_mgr, stop_event), daemon=True)
    tg_listener.start()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            split = urlsplit(self.path)
            if split.path in ("/", "/index.html"):
                payload = Path(__file__).with_name("index.html").read_bytes()
                content_type = "text/html; charset=utf-8"
            elif split.path == "/latent_space.html":
                payload = Path(__file__).with_name("latent_space.html").read_bytes()
                content_type = "text/html; charset=utf-8"
            elif split.path == "/latent_16d.html":
                payload = Path(__file__).with_name("latent_16d.html").read_bytes()
                content_type = "text/html; charset=utf-8"
            elif split.path == "/SYSTEM_DESIGN_MOBILE_JWT.svg":
                payload = Path(__file__).with_name("SYSTEM_DESIGN_MOBILE_JWT.svg").read_bytes()
                content_type = "image/svg+xml; charset=utf-8"
            elif split.path == "/MODELESS_IOT_CHEAT_SHEET.svg":
                payload = Path(__file__).with_name("MODELESS_IOT_CHEAT_SHEET.svg").read_bytes()
                content_type = "image/svg+xml; charset=utf-8"
            elif split.path == "/api/state":
                try:
                    state = link.get_cached_state()
                    if state is None:
                        state = link.request("STATE", timeout=2.0)
                    state["fan1"] = fan_mgr.fan1_active
                    state["fan2"] = fan_mgr.fan2_active
                    state["safety_lock_enabled"] = fan_mgr.safety_lock_enabled
                    state["nvidia_online"] = (NVIDIA_API_ONLINE and not SIMULATE_OFFLINE)
                    state["simulate_offline"] = SIMULATE_OFFLINE
                    payload = json.dumps(state).encode()
                    content_type = "application/json; charset=utf-8"
                except Exception as e:
                    self.send_error(503, str(e))
                    return
            else:
                self.send_error(404)
                return

            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            split = urlsplit(self.path)
            if split.path == "/api/control":
                query = parse_qs(split.query)
                op = query.get("op", [""])[0]
                val = query.get("value", [""])[0]
                try:
                    if op in ("fan1", "fan2"):
                        st = link.get_cached_state() or link.request("STATE")
                        cur_temp = st.get("sensor", {}).get("temperature_c")
                        is_turning_off = (val not in ("1", "on", "true"))

                        if fan_mgr.safety_lock_enabled:
                            if is_turning_off and op == "fan1" and cur_temp is not None and cur_temp >= 34.0:
                                self.send_error(400, f"Safety violation: Cannot turn off Fan 1 while temperature is {cur_temp}C (>= 34.0C). Use /safety to override.")
                                return
                            if is_turning_off and op == "fan2" and cur_temp is not None and cur_temp >= 36.0:
                                self.send_error(400, f"Safety violation: Cannot turn off Fan 2 while temperature is {cur_temp}C (>= 36.0C). Use /safety to override.")
                                return

                        fan_mgr.manual_override = True
                        res = link.request(f"CONTROL op={op}&value={val}")
                        if op == "fan1":
                            fan_mgr.fan1_active = (val in ("1", "on", "true"))
                        elif op == "fan2":
                            fan_mgr.fan2_active = (val in ("1", "on", "true"))
                        payload = json.dumps(res).encode()
                    elif op == "safety":
                        target_enabled = None
                        if val in ("1", "on", "true"):
                            target_enabled = True
                        elif val in ("0", "off", "false"):
                            target_enabled = False
                        is_safe = fan_mgr.toggle_safety(target_enabled)
                        # Keep the explicit operator override synchronized with
                        # the board; otherwise the host says Bypass while the
                        # firmware still rejects a forced OFF on uncertain data.
                        link.request("CONTROL op=safety&value=%s" %
                                     ("off" if is_safe else "on"))
                        print(f"[{time.strftime('%H:%M:%S')}] Web API Safety Lock toggled: {is_safe}", flush=True)
                        payload = json.dumps({"ok": True, "safety_lock_enabled": is_safe}).encode()
                    elif op == "auto":
                        fan_mgr.manual_override = False
                        res = link.request("CONTROL op=auto")
                        payload = json.dumps(res).encode()
                    elif op == "simulate_offline":
                        global SIMULATE_OFFLINE
                        SIMULATE_OFFLINE = (val in ("1", "on", "true"))
                        print(f"[{time.strftime('%H:%M:%S')}] Simulated Offline Mode set to: {SIMULATE_OFFLINE}", flush=True)
                        payload = json.dumps({"ok": True, "simulate_offline": SIMULATE_OFFLINE}).encode()
                    elif op == "reset":
                        res = link.request("CONTROL op=reset")
                        fan_mgr.trigger_baseline_calibration()
                        payload = json.dumps(res).encode()
                    else:
                        param_str = split.query
                        res = link.request(f"CONTROL {param_str}")
                        payload = json.dumps(res).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except ValueError as e:
                    payload = json.dumps({"ok": False, "error": str(e),
                                          "safety_lock_enabled": fan_mgr.safety_lock_enabled}).encode()
                    self.send_response(409)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except Exception as e:
                    self.send_error(500, str(e))
            else:
                self.send_error(404)

        def log_message(self, fmt, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", args.http_port), Handler)
    print(f"ESP32-S3 Smart Ventilation & Bidirectional Telegram System Running!")
    print(f"- Web Dashboard: http://127.0.0.1:{args.http_port}")
    print(f"- Telegram Two-Way Control: LISTENING on @kat_bot123556bot")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()
        link.close()


if __name__ == "__main__":
    main()
