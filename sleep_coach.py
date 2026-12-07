"""Spoken sleep coaching for someone who cannot fall asleep in the pod. Thai, English and Chinese.

MedGemma writes a short, calm script in the sleeper's language from the pod's own readings; this module builds
that prompt, filters the reply (no medication, no diagnosis, no names, short enough to speak softly), and supplies
a vetted fallback script when the model is slow, offline or filtered.

Safety first: red_flags() runs BEFORE any coaching. Abnormal readings (low SpO2, very high pulse, apnea events,
no wrist signal) are a staff matter, never a "relax and breathe" message.
Sleep-hygiene guidance only; it is not a diagnosis or treatment (Google HAI-DEF terms for MedGemma).
"""
from __future__ import annotations

import json
import re

LANGS = ("th", "en", "zh")

# --- thresholds (education/demo values, not clinical cut-offs) ---
SPO2_LOW = 92            # % : below this, call staff instead of coaching
BPM_HIGH = 110           # absolute pulse that is not "just restless"
BPM_ABOVE_BASELINE = 30  # bpm above the sleeper's own resting baseline
MAX_SPOKEN_CHARS = {"th": 420, "en": 520, "zh": 200}   # ~30-40 s of slow speech

BANNED = {
    "th": ["ยา", "เมลาโทนิน", "melatonin", "มก.", " mg", "มิลลิกรัม", "แอลกอฮอล์", "เหล้า", "เบียร์", "กัญชา",
           "ยานอนหลับ", "ยาแก้แพ้", "ยาคลาย", "วินิจฉัย", "โรค", "ภาวะซึมเศร้า", "ผิดปกติทางจิต",
           "ฉุกเฉิน", "อันตราย", "เสียชีวิต"],
    "en": [r"\bmedic", r"\bpills?\b", r"\btablets?\b", r"\bmelatonin\b", r"\bmg\b", r"\bdose", r"\balcohol",
           r"\bwine\b", r"\bbeer\b", r"\bcannabis\b", r"\bdiagnos", r"\bdisorder", r"\bdisease", r"\bdepression\b",
           r"\bemergency\b", r"\bdanger", r"\bdeath\b", r"\bdie\b"],
    "zh": ["药", "褪黑素", "毫克", "mg", "酒", "大麻", "诊断", "疾病", "失眠症", "抑郁", "紧急", "危险", "死亡"],
}
# Thai "ยา" (medicine) is a substring of harmless words; these are scrubbed before the check
ALLOWED_WITH_YA = ["ยาว", "ยาก", "พยายาม", "ยาม", "อยาก", "ระยะ"]
SCRIPT_RE = {"th": r"[฀-๿]", "en": r"^[\x00-\x7F‘-”–—…°]+$", "zh": r"[一-鿿]"}


def norm_lang(lang: str | None) -> str:
    return lang if lang in LANGS else "th"


def red_flags(v: dict) -> str | None:
    """Return a staff-facing reason when the readings rule out coaching; None when coaching is fine."""
    if not v.get("sensor_contact", True):
        return "ไม่มีสัญญาณสายรัดข้อมือ · ตรวจสอบก่อน (ไม่เปิดคำแนะนำเสียง)"
    spo2 = v.get("spo2")
    if spo2 and spo2 < SPO2_LOW:
        return f"SpO₂ {spo2}% ต่ำกว่า {SPO2_LOW}% · ให้เจ้าหน้าที่ตรวจดูอาการ (ไม่เปิดคำแนะนำเสียง)"
    bpm, base = v.get("bpm"), v.get("baseline_bpm")
    if bpm and (bpm >= BPM_HIGH or (base and bpm - base >= BPM_ABOVE_BASELINE)):
        return f"ชีพจร {bpm} bpm สูงผิดปกติ · ให้เจ้าหน้าที่ตรวจดูอาการ (ไม่เปิดคำแนะนำเสียง)"
    if (v.get("apnea_events") or 0) > 0:
        return f"พบการหยุดหายใจ {v['apnea_events']} ครั้ง · ให้เจ้าหน้าที่ตรวจดู (ไม่เปิดคำแนะนำเสียง)"
    return None


def context_from(rec: dict, v: dict, controls: dict, awake_min: int, left_min: int | None) -> dict:
    """The readings MedGemma may use. Nothing else (no name) goes into the prompt."""
    return {
        "awake_min": int(awake_min),
        "minutes_until_wake": left_min,
        "stage_now": v.get("stage_code"),
        "pulse_bpm": v.get("bpm"),
        "resting_baseline_bpm": v.get("baseline_bpm"),
        "spo2_pct": v.get("spo2"),
        "breaths_per_min": v.get("resp_rpm"),
        "cabin_temp_c": v.get("temp_c"),
        "humidity_pct": v.get("humidity_rh"),
        "co2_ppm": v.get("co2_ppm"),
        "light_lux": v.get("light_lux"),
        "noise_db": v.get("snore_db"),
        "ac_on": controls.get("ac"), "ac_set_c": controls.get("ac_temp"),
        "lights_brightness_pct": controls.get("brightness"),
    }


def build_messages(ctx: dict, place: str, person: str, forbid: str = "", lang: str = "th") -> list[dict]:
    lang = norm_lang(lang)
    data = json.dumps(ctx, ensure_ascii=False)
    if lang == "en":
        sys_prompt = (
            f"You are the voice inside {place}, speaking to {person} who cannot fall asleep. "
            "Write a short, calm English script, spoken slowly, that helps them relax and sleep, using only the readings given. "
            "Rules: 1. At most 4 sentences, about 30 seconds. "
            "2. Start by saying it is normal not to sleep yet, and that resting with eyes closed already helps the body. "
            "3. Suggest only: slow breathing (for example in for 4, hold for 7, out for 8), relaxing muscles one area at a time, "
            "letting thoughts pass, or adjusting the air conditioning or lights in the app if temperature, CO2 or light look unsuitable. "
            "4. Never mention medication, supplements or alcohol; never diagnose or name a condition; never alarm; never use names. "
            "5. Few numbers, natural speech, no Markdown or symbols.")
        user = "Pod readings now (JSON): " + data + " Please write the script."
    elif lang == "zh":
        sys_prompt = (
            f"你是{place}里的语音助手，正在和一位还没睡着的{person}说话。"
            "请只根据提供的数据，用简体中文写一段简短、平静、语速缓慢的话，帮助对方放松入睡。"
            "规则：1. 不超过4句，约30秒。2. 先告诉对方暂时睡不着很正常，闭眼休息身体也在恢复。"
            "3. 只能建议：慢呼吸（例如吸气4秒、屏息7秒、呼气8秒）、逐个部位放松肌肉、让念头自然飘过，"
            "或在温度、二氧化碳、光线不合适时用应用调节空调或灯光。"
            "4. 绝不提及药物、保健品或酒精；不诊断、不说病名；不制造焦虑；不提姓名。5. 少用数字，口语自然，不用Markdown或符号。")
        user = "当前舱内数据（JSON）：" + data + " 请写这段话。"
    else:
        sys_prompt = (
            f"คุณคือเสียงผู้ช่วยในตู้นอนของ{place} พูดกับ{person}ที่ยังนอนไม่หลับ "
            "หน้าที่: แต่งคำพูดภาษาไทยสั้นๆ นุ่มนวล ช้าๆ เพื่อช่วยให้ผ่อนคลายและหลับได้ โดยอิงค่าที่ให้มาเท่านั้น "
            "กติกา: 1. ยาวไม่เกิน 4 ประโยค พูดได้ใน 30 วินาที "
            "2. เริ่มด้วยการปลอบว่าการยังไม่หลับเป็นเรื่องปกติ แค่นอนพักสายตาก็ช่วยให้ร่างกายได้พักแล้ว "
            "3. แนะนำได้เฉพาะ: หายใจช้า (เช่น หายใจเข้า 4 กลั้น 7 ออก 8), คลายกล้ามเนื้อทีละส่วน, ปล่อยความคิดผ่านไป, "
            "หรือบอกว่าปรับแอร์/ไฟได้จากแอป ถ้าค่าอุณหภูมิ CO2 หรือแสงในตู้ไม่เหมาะ "
            "4. ห้ามพูดถึงยา อาหารเสริม แอลกอฮอล์ ห้ามวินิจฉัยหรือเอ่ยชื่อโรค ห้ามขู่หรือทำให้กังวล ห้ามเอ่ยชื่อคน "
            "5. ห้ามบอกตัวเลขเยอะ พูดอย่างเป็นธรรมชาติ ห้ามใช้ Markdown หรือสัญลักษณ์"
            f"{(' ' + forbid) if forbid else ''}")
        user = "ค่าจากตู้ตอนนี้ (JSON): " + data + " ช่วยแต่งคำพูดให้หน่อย"
    return [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user}]


def _has_banned(text: str, lang: str) -> str | None:
    low = text.lower()
    for w in BANNED[lang]:
        if lang == "en":
            if re.search(w, low):
                return w
        elif lang == "th" and w == "ยา":
            scrub = low
            for ok in ALLOWED_WITH_YA:
                scrub = scrub.replace(ok, "")
            if "ยา" in scrub:
                return "ยา"
        elif w.lower() in low:
            return w.strip()
    return None


def filter_reply(text: str, guest_name: str | None = None, lang: str = "th") -> tuple[bool, str, str]:
    """(ok, cleaned, reason). Cleans markdown; rejects banned content, names, wrong language, empty or long text."""
    lang = norm_lang(lang)
    t = re.sub(r"[*#_`>\[\]]", "", text or "").strip()
    t = re.sub(r"\s+", " ", t)
    if not t:
        return False, "", "empty"
    if not re.search(SCRIPT_RE[lang], t):
        return False, t, f"not {lang}"
    bad = _has_banned(t, lang)
    if bad:
        return False, t, f"banned word: {bad}"
    if guest_name:
        parts = [guest_name.strip()] + [w for w in re.split(r"[\s.]+", guest_name) if len(w) >= 3 and w.lower() not in ("ms", "mr", "mrs")]
        if any(pn and len(pn) >= 2 and pn.lower() in t.lower() for pn in parts):
            return False, t, "contains the guest's name"
    limit = MAX_SPOKEN_CHARS[lang]
    if len(t) > limit:
        cut = t[:limit]
        # end of the last whole break: keep ". " as ".", and a Thai polite particle whole (not just its "ค")
        breaks = (". ", "! ") if lang == "en" else ("。", "！") if lang == "zh" else (" ", "ค่ะ", "ครับ")
        end = max(i + len(x.rstrip()) if i >= 0 else -1 for x in breaks for i in [cut.rfind(x)])
        t = cut[:end].strip() if end > limit // 4 else cut.strip()
    return True, t, "ok"


def fallback_script(ctx: dict, lang: str = "th") -> str:
    """Vetted text used when MedGemma is slow/offline or its reply was filtered."""
    lang = norm_lang(lang)
    t, co2, lux = ctx.get("cabin_temp_c"), ctx.get("co2_ppm"), ctx.get("light_lux")
    hot, cold, stuffy, bright = bool(t and t > 26), bool(t and t < 21), bool(co2 and co2 >= 1100), bool(lux and lux > 10)
    if lang == "en":
        tips = [x for c, x in ((hot, "If you feel warm, you can lower the air conditioning a little in the app."),
                               (cold, "If you feel cool, you can raise the temperature a little in the app."),
                               (stuffy, "Fresh air is coming in now."),
                               (bright, "You can dim the lights a little more in the app.")) if c][:2]
        return " ".join(["Not sleeping yet is perfectly fine. Resting with your eyes closed already lets your body recover.",
                         "Breathe in slowly for four, hold for seven, and let it out gently for eight. Repeat three times.",
                         *tips, "Let your thoughts drift past. There is no need to force sleep."])
    if lang == "zh":
        tips = [x for c, x in ((hot, "如果觉得热，可以在应用里把空调调低一点。"), (cold, "如果觉得冷，可以在应用里把温度调高一点。"),
                               (stuffy, "现在正在补充新鲜空气。"), (bright, "可以在应用里把灯光再调暗一些。")) if c][:2]
        return "".join(["暂时睡不着没关系，闭上眼睛休息，身体也在恢复。",
                        "慢慢吸气数到四，屏住数到七，再轻轻呼气数到八，重复三次。", *tips, "让念头自然飘过，不用强迫自己入睡。"])
    tips = [x for c, x in ((hot, "ถ้ารู้สึกอุ่นไป ลองลดแอร์ลงเล็กน้อยจากแอปได้นะคะ"),
                           (cold, "ถ้ารู้สึกเย็นไป ลองเพิ่มอุณหภูมิแอร์ขึ้นเล็กน้อยจากแอปได้นะคะ"),
                           (stuffy, "ระบบกำลังเติมอากาศให้สดชื่นขึ้นค่ะ"), (bright, "ลองหรี่ไฟลงอีกนิดจากแอปได้ค่ะ")) if c][:2]
    return " ".join(["ยังไม่หลับก็ไม่เป็นไรนะคะ แค่นอนพักสายตาร่างกายก็ได้พักแล้วค่ะ",
                     "ลองหายใจเข้าช้าๆ นับหนึ่งถึงสี่ กลั้นไว้นับถึงเจ็ด แล้วค่อยๆ ผ่อนออกนับถึงแปด ทำซ้ำสักสามรอบนะคะ",
                     *tips, "ปล่อยให้ความคิดผ่านไปเบาๆ ไม่ต้องพยายามบังคับให้หลับค่ะ"])
