"""AI Sentinel: Monitor ESP32-S3 sensor data and trigger NVIDIA LLM alerts to Telegram."""

import argparse
import json
import os
import time
import urllib.parse
import urllib.request
import serial

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
NVIDIA_API_KEY = os.environ.get("NVIDIA_API_KEY", "")
NVIDIA_MODEL = "meta/llama-3.2-11b-vision-instruct"


def send_telegram(text: str):
    """Send alert message to user via Telegram."""
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT_ID, "text": text}).encode("utf-8")
        req = urllib.request.Request(url, data=data)
        with urllib.request.urlopen(req, timeout=10) as resp:
            pass
        print(f"[{time.strftime('%H:%M:%S')}] Telegram alert sent successfully!")
    except Exception as e:
        print(f"[{time.strftime('%H:%M:%S')}] Failed to send Telegram: {e}")


def ask_nvidia_ai(context_info: str) -> str:
    """Ask NVIDIA LLM to analyze the anomaly and draft an emergency notification in Thai."""
    url = "https://integrate.api.nvidia.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {NVIDIA_API_KEY}",
        "Content-Type": "application/json"
    }
    prompt = (
        "คุณคือระบบ AI ผู้ช่วยเฝ้าระวังเซนเซอร์ IoT ประจำบ้าน (ESP32-S3 + DHT11)\n"
        "ได้รับรายงานว่าระบบ Edge Anomaly Detection ตรวจพบความผิดปกติ (ALARM DETECTED):\n"
        f"{context_info}\n\n"
        "กรุณาเขียนข้อความแจ้งเตือนภาษาไทยสั้นๆ กระชับ ชัดเจน (ไม่เกิน 3-4 บรรทัด) "
        "สรุปสถานการณ์ แนะนำสิ่งที่ควรระวังหรือควรตรวจสอบ และใส่ไอคอนเตือนภัย (เช่น 🚨/⚠️)"
    )
    payload = {
        "model": NVIDIA_MODEL,
        "messages": [
            {"role": "system", "content": "You are a concise Thai IoT alert assistant."},
            {"role": "user", "content": prompt}
        ],
        "max_tokens": 120,
        "temperature": 0.6
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return f"⚠️ ตรวจพบความผิดปกติจากเซนเซอร์: {context_info}"


def monitor_loop(port="COM4"):
    print(f"Connecting to ESP32-S3 on {port}...")
    s = serial.Serial(port, 115200, timeout=1)
    time.sleep(2)
    s.reset_input_buffer()

    print("AI Sentinel Active: Monitoring ESP32-S3 for Anomaly Alarms...")
    last_alarm_state = False
    last_alert_time = 0

    while True:
        try:
            s.write(b"~MODELESS STATE\n")
            line = s.readline().decode("utf-8", errors="replace").strip()
            if "~MODELESS " in line:
                json_str = line[line.find("~MODELESS ") + len("~MODELESS "):]
                state = json.loads(json_str)
                anomaly = state.get("anomaly", {})
                sensor = state.get("sensor", {})
                alarm = anomaly.get("alarm", False)
                score = anomaly.get("score")
                temp = sensor.get("temperature_c")
                hum = sensor.get("humidity_percent")

                # Log status
                print(f"[{time.strftime('%H:%M:%S')}] Temp={temp}C Hum={hum}% AnomalyScore={score} Alarm={alarm}")

                # Check if alarm triggered (with 60s cooldown)
                now = time.time()
                if alarm and (not last_alarm_state or now - last_alert_time > 60):
                    print(">>> ALARM TRIGGERED! Requesting NVIDIA AI analysis...")
                    context = f"อุณหภูมิปัจจุบัน: {temp} °C, ความชื้น: {hum} %RH, Anomaly Score: {score}"
                    ai_message = ask_nvidia_ai(context)
                    full_alert = f"🚨 [ESP32-S3 ANOMALY ALERT]\n\n{ai_message}\n\n⏱ เวลา: {time.strftime('%Y-%m-%d %H:%M:%S')}"
                    send_telegram(full_alert)
                    last_alert_time = now

                last_alarm_state = alarm

        except Exception as e:
            print("Loop error:", e)

        time.sleep(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", default="COM4")
    args = parser.parse_args()
    monitor_loop(args.port)
