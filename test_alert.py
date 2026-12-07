"""Manual smoke test: sends a REAL Telegram alert. Run by hand only: python test_alert.py

Not a pytest test - the __main__ guard keeps `pytest` collection from messaging the live chat.
"""
import sys
import time

if __name__ == "__main__":
    sys.path.append('examples/iot_esp32s3')
    import ai_sentinel

    print("Testing NVIDIA AI Alert Generation...")
    msg = ai_sentinel.ask_nvidia_ai("อุณหภูมิห้องทดสอบพุ่งขึ้นฉับพลันจาก 25 °C เป็น 42 °C ความชื้นลดลงเหลือ 20 %RH มี Anomaly Score = 12.8")
    print("\n--- AI DRAFTED ALERT ---")
    print(msg.encode('ascii', errors='replace').decode('ascii'))

    full_alert = f"🚨 [ทดสอบระบบแจ้งเตือน AI + ESP32]\n\n{msg}\n\n⏱ เวลา: {time.strftime('%H:%M:%S')}"
    ai_sentinel.send_telegram(full_alert)
    print("\nSent to Telegram successfully!")
