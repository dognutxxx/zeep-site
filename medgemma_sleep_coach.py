"""Two-Tier Hybrid Sleep Sentinel & Coach: Modelless Core + Local MedGemma 2 E4B.

Architecture:
  - Tier 1 (Fast Edge / Deterministic Safety):
      ``apple_watch_ble.SleepVitalsTracker`` + ``core.FrozenMAD`` process raw
      BLE 0x2A37 packets in microseconds, enforce off-wrist & cooldown safety
      interlocks, and decide physical bed-angle advisories deterministically.
  - Tier 2 (Offline Clinical & Sleep Reasoning):
      Google ``MedGemma 2 E4B`` running locally via Ollama
      (``http://127.0.0.1:11434/api/chat``) uses Native Medical Tool Calling
      to inspect the Modelless overnight telemetry + safety contract and produce
      an explainable Thai morning report and safe parameter-tuning advice.
      The reasoning stays on this machine. ``--speak`` does not: the report text
      is sent to a cloud text-to-speech service (edge-tts -> Microsoft, or the
      gTTS fallback -> Google) to make the MP3.

Note: MedGemma 2 outputs are informational/assistive for wellness & engineering
tuning only, not autonomous medical diagnosis (Google HAI-DEF terms).

Usage:
    python examples/iot_esp32s3/medgemma_sleep_coach.py
    python examples/iot_esp32s3/medgemma_sleep_coach.py --model medgemma2:e4b
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from apple_watch_ble import (  # noqa: E402
    SleepVitalsTracker,
    build_hr_packet,
    parse_heart_rate_measurement,
)
from sleep_intelligence import hobe_target_deg, pod_rule  # noqa: E402

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_MODEL = "medgemma2:e4b"


def build_overnight_modelless_session() -> dict:
    """Run a realistic overnight vital-sign trajectory through Tier-1 Modelless Core."""
    tracker = SleepVitalsTracker(calibration_size=8, cooldown_s=1200.0)

    # Each tuple: (minute_offset, bpm, rr_ms_list, sensor_contact, note)
    timeline = [
        # 23:00 - 23:07 Pre-sleep calibration on bed (8 samples)
        (0, 66, [905, 912], True, "pre-sleep rest"),
        (1, 65, [920, 928], True, "pre-sleep rest"),
        (2, 66, [910, 918], True, "pre-sleep rest"),
        (3, 64, [935, 926], True, "pre-sleep rest"),
        (4, 65, [922, 930], True, "pre-sleep rest"),
        (5, 65, [918, 925], True, "pre-sleep rest"),
        (6, 64, [938, 930], True, "pre-sleep rest"),
        (7, 65, [924, 920], True, "baseline locked"),
        # 23:15 - 23:30 Sleep onset relaxation
        (15, 63, [950, 960], True, "sleep onset"),
        (25, 62, [965, 974], True, "sleep onset"),
        # 00:10 - 01:10 Deep sleep cycle 1 (steady low HR 56-58 bpm, high HRV)
        (70, 58, [1025, 1068], True, "deep cycle 1"),
        (90, 57, [1030, 1075], True, "deep cycle 1"),
        (110, 57, [1022, 1070], True, "deep cycle 1"),
        (130, 56, [1040, 1088], True, "deep cycle 1"),
        # 02:15 Positional snoring / airway arousal spike -> bed elevates head 8 deg
        (195, 79, [760, 748], True, "arousal spike #1"),
        # 02:20 Second spike within 20-min cooldown -> blocked by cooldown safety
        (200, 77, [780, 772], True, "post-spike settling"),
        # 02:30 Recovery after head elevation -> returns to calm/deep sleep
        (210, 61, [980, 992], True, "post-elevation recovery"),
        (240, 58, [1020, 1065], True, "deep cycle 2"),
        (270, 57, [1028, 1074], True, "deep cycle 2"),
        # 04:10 Brief loose watch strap -> off-wrist safety lock holds bed still
        (310, 0, [], False, "watch strap loose briefly"),
        # 05:30 - 06:30 Morning light sleep
        (390, 63, [948, 955], True, "morning light sleep"),
        (450, 66, [908, 915], True, "waking up"),
    ]

    state_counts: dict[str, int] = {}
    events: list[dict] = []
    min_bpm = 999
    max_bpm = 0
    rmssd_values: list[float] = []

    for minute_offset, bpm, rr_list, contact, note in timeline:
        pkt = build_hr_packet(bpm, rr_ms_list=rr_list, sensor_contact=contact)
        parsed = parse_heart_rate_measurement(pkt)
        decision = tracker.observe(parsed, now=minute_offset * 60.0)
        state = decision["state"]
        state_counts[state] = state_counts.get(state, 0) + 1

        if contact and bpm > 0:
            min_bpm = min(min_bpm, bpm)
            max_bpm = max(max_bpm, bpm)
        if decision["rmssd_ms"] is not None and state != "arousal_or_distress":
            rmssd_values.append(decision["rmssd_ms"])

        if state in ("arousal_or_distress", "sensor_off_wrist", "deep_sleep_candidate"):
            events.append(
                {
                    "minute_from_bedtime": minute_offset,
                    "bpm": bpm,
                    "z_mad": decision["deviation_score"],
                    "rmssd_ms": decision["rmssd_ms"],
                    "state": state,
                    "bed_advisory": decision["bed_advisory"],
                    "context": note,
                }
            )

    return {
        "device_source": "Apple Watch BLE (0x180D / 0x2A37) -> Modelless SleepVitalsTracker",
        "bed_head_raise_count": sum(str(e["bed_advisory"]).startswith("HEAD_UP") for e in events),
        "total_duration_hours": 7.5,
        "personalized_resting_baseline_bpm": round(tracker.hr_mad.center or 0.0, 1),
        "frozen_mad_scale_bpm": round(tracker.hr_mad.scale or 0.0, 2),
        "observed_bpm_range": {"min": min_bpm, "max": max_bpm},
        "mean_calm_rmssd_ms": round(sum(rmssd_values) / max(1, len(rmssd_values)), 1),
        "state_sample_counts": state_counts,
        "notable_events": events,
    }


def get_bed_safety_interlock_contract() -> dict:
    """Return the immutable Tier-1 Modelless hardware safety rules."""
    return {
        "owner": "Tier-1 Deterministic Modelless Firmware (ESP32-S3)",
        "llm_direct_motor_access": False,
        "max_head_elevation_deg": float(pod_rule("SLEEP_HEAD_MAX_DEG", 12.0)),   # the server's in-bed limit
        "default_anti_snore_elevation_deg": hobe_target_deg(),   # the server's snoring/apnea head-up target
        "min_cooldown_between_movements_min": 20,
        "forbid_movement_during_deep_sleep": True,
        "forbid_movement_on_sensor_off_wrist_or_stale": True,
        "tunable_config_bounds": {
            "arousal_z_mad_threshold": [2.5, 4.5],
            "anti_snore_head_angle_deg": [6.0, 12.0],
            "cooldown_minutes": [20, 45],
        },
    }


TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "get_overnight_sleep_telemetry",
            "description": (
                "Fetch the verified overnight sleep vitals (HR, FrozenMAD Z-score, "
                "RMSSD HRV) and smart-bed actuator events recorded by the Modelless Edge tracker."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_bed_safety_interlock_contract",
            "description": (
                "Fetch the hardware safety interlock constraints and allowed tuning "
                "ranges for the smart adjustable bed."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]


def call_ollama_chat(
    messages: list[dict],
    model: str = DEFAULT_MODEL,
    url: str = DEFAULT_OLLAMA_URL,
    tools: list[dict] | None = None,
    num_predict: int | None = None,
    timeout: float = 180,
) -> dict:
    options: dict = {"temperature": 0.2}
    if num_predict:
        options["num_predict"] = num_predict   # cap the reply so a runaway generation cannot hold the model for minutes
    payload: dict = {
        "model": model,
        "messages": messages,
        "stream": False,
        "think": False,
        "keep_alive": "10m",
        "options": options,
    }
    if tools:
        payload["tools"] = tools

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def spoken_system_prompt(overnight: dict) -> str:
    """Morning voice prompt. What it says about the bed comes from last night's telemetry, never a fixed line."""
    raises = int(overnight.get("bed_head_raise_count") or 0)
    bed = (f"และบอกว่าเมื่อคืนเตียงช่วยปรับศีรษะขึ้นเล็กน้อย {raises} ครั้งเพื่อให้หายใจโล่งขึ้น (อ่านจำนวนเป็นคำ) " if raises
           else "และบอกว่าเมื่อคืนเตียงไม่ได้ขยับเลย ")
    return (
        "คุณคือเสียงผู้ช่วยอัจฉริยะประจำตู้ Sleep Pod (MedGemma 2 Sleep Pod Voice Assistant) "
        "ทำหน้าที่กล่าวปลุกผู้ใช้งานตอนเช้าอย่างนุ่มนวล อบอุ่น และผ่อนคลาย\n"
        "กติกาสำคัญ:\n"
        "1. ต้องเรียกใช้ Tool get_overnight_sleep_telemetry และ get_bed_safety_interlock_contract ก่อนตอบเสมอ ห้ามเดาตัวเลขเอง\n"
        "2. เขียนเป็นบทพูดภาษาไทยธรรมชาติแบบย่อหน้าเดียวสั้นๆ 3 ถึง 4 ประโยค (ใช้เวลาพูดประมาณ 20 วินาที)\n"
        "3. ห้ามใช้สัญลักษณ์ Markdown ทุกชนิด (ห้ามมี *, #, -, วงเล็บ หรือชื่อตัวแปรภาษาอังกฤษ เช่น HEAD_UP_8_DEG หรือ LOCK_HOLD เด็ดขาด)\n"
        "4. อ่านหน่วยเป็นภาษาพูดที่รื่นหู เช่น หกสิบห้าครั้งต่อนาที หรือ แปดองศา "
        f"โดยสรุปเวลาพักผ่อน ค่าชีพจรขณะพัก ช่วงหลับลึก {bed}"
        "พร้อมปิดท้ายอวยพรตอนเช้าอย่างอบอุ่น"
    )


def run_medgemma_coach(
    model: str = DEFAULT_MODEL,
    url: str = DEFAULT_OLLAMA_URL,
    spoken_mode: bool = False,
) -> str:
    overnight_data = build_overnight_modelless_session()
    safety_contract = get_bed_safety_interlock_contract()

    tool_dispatch = {
        "get_overnight_sleep_telemetry": lambda: overnight_data,
        "get_bed_safety_interlock_contract": lambda: safety_contract,
    }

    if spoken_mode:
        system_prompt = spoken_system_prompt(overnight_data)
        user_prompt = "อรุณสวัสดิ์ ช่วยสรุปผลการนอนและการทำงานของเตียงเมื่อคืนเป็นเสียงพูดต้อนรับตอนเช้าในตู้ Sleep Pod ให้หน่อยครับ"
    else:
        system_prompt = (
            "คุณคือผู้ช่วยวิเคราะห์การนอนหลับและวิศวกรรมเตียงอัจฉริยะ (MedGemma 2 Local Sleep Coach) "
            "ทำงานแบบ Offline ร่วมกับระบบ Tier-1 Modelless Safety Core บน ESP32-S3\n"
            "หน้าที่ของคุณ:\n"
            "1. เรียกใช้ Tool เพื่อดึงข้อมูลชีพจรเมื่อคืน (get_overnight_sleep_telemetry) "
            "และกฎความปลอดภัยของเตียง (get_bed_safety_interlock_contract) ก่อนตอบเสมอ ห้ามเดาตัวเลขเอง\n"
            "2. สรุปผลการนอนเมื่อคืนเป็นภาษาไทยที่เข้าใจง่าย กระชับ เป็นหัวข้อชัดเจน: "
            "ค่า Baseline เฉพาะบุคคล, ช่วงหลับลึก, เหตุการณ์ชีพจรพุ่งตอนกลางดึกและการตอบสนองของเตียง "
            "(รวมถึงการทำงานของ Cooldown และ Off-wrist Safety Lock)\n"
            "3. แนะนำการตั้งค่าพารามิเตอร์คืนถัดไปภายในขอบเขตที่ Safety Interlock อนุญาตเท่านั้น\n"
            "4. ปิดท้ายสั้นๆ ว่าข้อมูลนี้เป็นคำแนะนำเพื่อสุขอนามัยการนอน ไม่ใช่การวินิจฉัยทางการแพทย์"
        )
        user_prompt = "ช่วยดึงข้อมูลการนอนจาก Apple Watch และการปรับเตียงเมื่อคืนมาวิเคราะห์สรุปผลตอนเช้า พร้อมแนะนำค่าพารามิเตอร์ที่เหมาะสมให้หน่อยครับ"

    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    print(f"=== กำลังเชื่อมต่อ Local Ollama ({model}) ที่ {url} ===")
    t0 = time.perf_counter()
    total_eval_tokens = 0
    total_eval_ns = 0

    for round_idx in range(1, 5):
        resp = call_ollama_chat(messages, model=model, url=url, tools=TOOLS_SCHEMA)
        total_eval_tokens += int(resp.get("eval_count") or 0)
        total_eval_ns += int(resp.get("eval_duration") or 0)

        msg = resp.get("message", {})
        messages.append(msg)
        tool_calls = msg.get("tool_calls") or []

        if not tool_calls:
            elapsed = time.perf_counter() - t0
            tok_per_s = (
                (total_eval_tokens / (total_eval_ns / 1e9))
                if total_eval_ns > 0
                else 0.0
            )
            print(
                f"[สำเร็จใน {elapsed:.2f} วินาที | ความเร็ว GPU เฉลี่ย: {tok_per_s:.1f} tokens/s | "
                f"จำนวนรอบ Tool Calling: {round_idx - 1}]\n"
            )
            return (msg.get("content") or "").strip()

        for tc in tool_calls:
            fn = tc.get("function", {})
            fn_name = fn.get("name", "")
            print(f"  -> [Tool Call รอบที่ {round_idx}] MedGemma 2 เรียกใช้: {fn_name}()")
            handler = tool_dispatch.get(fn_name)
            result_obj = handler() if handler else {"error": f"unknown tool: {fn_name}"}
            messages.append(
                {
                    "role": "tool",
                    "name": fn_name,
                    "content": json.dumps(result_obj, ensure_ascii=False),
                }
            )

    return "สิ้นสุดรอบการเรียก Tool สูงสุดโดยยังไม่ได้คำตอบสุดท้าย"


def clean_text_for_tts(text: str) -> str:
    """Strip stray markdown formatting so TTS reads smoothly inside the Sleep Pod."""
    import re

    cleaned = re.sub(r"[*#`_~>]+", "", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def synthesize_and_play_sleep_pod_audio(
    text: str,
    voice: str = "th-TH-PremwadeeNeural",
    rate: str = "-6%",
    output_mp3: str | None = None,
    play_audio: bool = True,
) -> str:
    """Convert Sleep Pod summary text to Thai speech MP3 and play through speakers."""
    import asyncio
    from pathlib import Path
    import subprocess

    spoken_text = clean_text_for_tts(text)
    target_path = (
        Path(output_mp3)
        if output_mp3
        else Path(__file__).resolve().parent / "sleep_pod_wakeup.mp3"
    )

    t0 = time.perf_counter()
    engine_used = f"edge-tts ({voice})"
    try:
        import edge_tts

        async def _save_edge():
            communicate = edge_tts.Communicate(spoken_text, voice=voice, rate=rate)
            await communicate.save(str(target_path))

        asyncio.run(_save_edge())
    except Exception:
        from gtts import gTTS

        engine_used = "gTTS (th)"
        gTTS(text=spoken_text, lang="th", slow=False).save(str(target_path))

    tts_sec = time.perf_counter() - t0
    print(
        f"[TTS: {engine_used}] สร้างไฟล์เสียง Sleep Pod เรียบร้อยใน {tts_sec:.2f} วินาที -> {target_path}"
    )

    if play_audio and sys.platform == "win32":
        print(f"[Sleep Pod Speaker] กำลังเล่นเสียงออกลำโพง ({voice}, rate {rate})...")
        ps_uri = target_path.resolve().as_uri()
        ps_script = (
            "Add-Type -AssemblyName PresentationCore; "
            "$p = New-Object System.Windows.Media.MediaPlayer; "
            f"$p.Open([Uri]'{ps_uri}'); "
            "$sw = [Diagnostics.Stopwatch]::StartNew(); "
            "while (-not $p.NaturalDuration.HasTimeSpan -and $sw.ElapsedMilliseconds -lt 5000) { Start-Sleep -Milliseconds 100 }; "
            "$p.Volume = 1.0; "
            "$p.Play(); "
            "if ($p.NaturalDuration.HasTimeSpan) { "
            "  $ms = [int]$p.NaturalDuration.TimeSpan.TotalMilliseconds + 400; "
            "  Start-Sleep -Milliseconds $ms "
            "} else { Start-Sleep -Seconds 18 }; "
            "$p.Close()"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            check=False,
        )
        print("[Sleep Pod Speaker] เล่นเสียงสรุปการนอนจบสมบูรณ์ครับ")

    return str(target_path)


def maybe_send_telegram(report_text: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[!] ไม่ได้ตั้งค่า TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID ใน Environment ข้ามการส่ง Telegram")
        return
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": report_text[:4000]}).encode("utf-8")
    with urllib.request.urlopen(urllib.request.Request(api_url, data=data), timeout=10):
        print("[+] ส่งรายงานสรุปการนอนเข้า Telegram เรียบร้อยแล้ว!")


def main():
    parser = argparse.ArgumentParser(description="Local MedGemma 2 E4B Sleep Coach + Modelless Safety Core")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="ชื่อโมเดลใน Ollama (ค่าเริ่มต้น: medgemma2:e4b)")
    parser.add_argument("--url", default=DEFAULT_OLLAMA_URL, help="Ollama Chat API URL")
    parser.add_argument("--dump-telemetry", action="store_true", help="แสดงข้อมูล JSON จาก Modelless Core แล้วจบ")
    parser.add_argument("--speak", action="store_true", help="สร้างบทพูดปลุกตอนเช้าและพูดออกลำโพงตู้ Sleep Pod")
    parser.add_argument(
        "--voice",
        default="th-TH-PremwadeeNeural",
        help="เสียงพูดภาษาไทย (เช่น th-TH-PremwadeeNeural หรือ th-TH-NiwatNeural)",
    )
    parser.add_argument("--audio-out", default=None, help="พาธบันทึกไฟล์เสียง .mp3")
    parser.add_argument("--no-play", action="store_true", help="สร้างไฟล์ .mp3 อย่างเดียวโดยไม่เปิดเสียงลำโพง")
    parser.add_argument("--telegram", action="store_true", help="ส่งผลสรุปเข้า Telegram ด้วย (อ่าน Token จาก Env)")
    args = parser.parse_args()

    if args.dump_telemetry:
        print(json.dumps(build_overnight_modelless_session(), indent=2, ensure_ascii=False))
        return

    try:
        report = run_medgemma_coach(
            model=args.model,
            url=args.url,
            spoken_mode=args.speak,
        )
        print("=" * 74)
        print(report)
        print("=" * 74)
        if args.speak and report:
            synthesize_and_play_sleep_pod_audio(
                report,
                voice=args.voice,
                output_mp3=args.audio_out,
                play_audio=not args.no_play,
            )
        if args.telegram and report:
            maybe_send_telegram(report)
    except urllib.error.URLError as err:
        print(f"\n[!] ยังไม่สามารถเชื่อมต่อ Ollama ที่ {args.url} ได้: {err}")
        print(f"    ตรวจเช็กว่าเปิด Ollama แล้ว และดึงโมเดลด้วยคำสั่ง: ollama pull {args.model}")


if __name__ == "__main__":
    main()
