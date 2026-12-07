"""Post-sleep report: what the pod measured tonight, told back to the sleeper. Thai / English / Chinese.

Metrics follow the sleep diary used in CBT-I (time in bed, time to fall asleep, awakenings, wake after sleep onset,
sleep efficiency) plus the stage split and a snoring screen. The pod's sensors are not a sleep test: the report
never diagnoses; when snoring comes with low oxygen, oxygen dips low on its own, or breathing pauses repeat, it names
that cause and suggests talking to a doctor about a sleep test. Thresholds are demo/education values, not clinical
cut-offs. It only says the bed head was raised when the server reported a move (note_bed_move).
"""
from __future__ import annotations

STAGES = ("Wake", "N1", "N2", "N3", "REM")
SNORE_DB = 58.0            # same threshold as the bed's snoring rule (test_sleep_report asserts it)
CONCERN_SNORE_MIN = 20     # minutes of snoring in one sleep ...
CONCERN_SPO2 = 92          # ... together with SpO2 below this
CONCERN_SPO2_ALONE = 90
CONCERN_APNEA = 5


def new_night() -> dict:
    return {"t_bed": 0.0, "onset": None, "stage_s": {s: 0.0 for s in STAGES}, "waso_s": 0.0, "awakenings": 0,
            "last": None, "snore_s": 0.0, "min_spo2": None, "apnea_max": 0, "coach_n": 0, "bed_moves": 0}


def note_bed_move(n: dict | None):
    """The server applied a sleep-time bed adjustment tonight. A bed move before the night started is not counted."""
    if n is not None:
        n["bed_moves"] = n.get("bed_moves", 0) + 1


def tick(n: dict, dt_s: float, stage: str, snore_db: float, spo2: int | None, apnea: int):
    """One sensor tick while the person is in bed with the lights out (caller decides when)."""
    stage = stage if stage in STAGES else "N1"
    n["t_bed"] += dt_s
    n["stage_s"][stage] += dt_s
    asleep = stage != "Wake"
    if asleep and n["onset"] is None:
        n["onset"] = n["t_bed"]
    if n["onset"] is not None and not asleep:
        n["waso_s"] += dt_s
        if n["last"] not in (None, "Wake"):
            n["awakenings"] += 1
    n["last"] = stage
    if asleep and snore_db is not None and snore_db >= SNORE_DB:
        n["snore_s"] += dt_s
    if spo2:
        n["min_spo2"] = spo2 if n["min_spo2"] is None else min(n["min_spo2"], spo2)
    n["apnea_max"] = max(n["apnea_max"], int(apnea or 0))


def build(n: dict | None, temp_feedback: str | None = None) -> dict | None:
    """Numbers + flags from one night; None when there was no time in bed."""
    if not n or n["t_bed"] < 60:
        return None
    tib = n["t_bed"] / 60
    sleep_s = sum(v for k, v in n["stage_s"].items() if k != "Wake")
    onset = None if n["onset"] is None else n["onset"] / 60
    deep, rem = n["stage_s"]["N3"], n["stage_s"]["REM"]
    light = n["stage_s"]["N1"] + n["stage_s"]["N2"]
    snore_min = n["snore_s"] / 60
    spo2 = n["min_spo2"]
    reasons = [why for why, hit in (
        ("snore_low_o2", snore_min >= CONCERN_SNORE_MIN and spo2 and spo2 < CONCERN_SPO2),
        ("low_o2", spo2 and spo2 < CONCERN_SPO2_ALONE),
        ("apnea", n["apnea_max"] >= CONCERN_APNEA)) if hit]
    r = {
        "time_in_bed_min": round(tib), "sleep_min": round(sleep_s / 60),
        "onset_min": None if onset is None else round(onset), "awakenings": n["awakenings"],
        "waso_min": round(n["waso_s"] / 60),
        "efficiency_pct": round(100 * sleep_s / n["t_bed"]) if n["t_bed"] else 0,
        "deep_pct": round(100 * deep / sleep_s) if sleep_s else 0,
        "rem_pct": round(100 * rem / sleep_s) if sleep_s else 0,
        "light_pct": round(100 * light / sleep_s) if sleep_s else 0,
        "snore_min": round(snore_min), "min_spo2": n["min_spo2"], "apnea_max": n["apnea_max"],
        "coach_n": n.get("coach_n", 0), "bed_moves": n.get("bed_moves", 0),
        "screen_concern": bool(reasons), "screen_reasons": reasons,
    }
    r["tip"] = ("slow_onset" if r["onset_min"] is not None and r["onset_min"] >= 20 else
                "awakenings" if r["awakenings"] >= 3 else
                "too_warm" if temp_feedback == "hot" else "too_cold" if temp_feedback == "cold" else "keep")
    return r


def _hm(m: int, lang: str) -> str:
    h, mm = divmod(int(m), 60)
    if lang == "en":
        return f"{h} h {mm} min" if h else f"{mm} min"
    if lang == "zh":
        return f"{h}小时{mm}分钟" if h else f"{mm}分钟"
    return f"{h} ชม. {mm} นาที" if h else f"{mm} นาที"


TIPS = {
    "slow_onset": {"th": "คืนหน้าลองหายใจช้าๆ สักห้านาทีก่อนนอน และไม่ต้องพยายามบังคับให้หลับค่ะ",
                   "en": "Next time, try five minutes of slow breathing before sleep, and don't force it.",
                   "zh": "下次睡前可以先慢慢呼吸五分钟，不必强迫自己入睡。"},
    "awakenings": {"th": "ถ้าตื่นกลางดึกบ่อย ลองงดเครื่องดื่มคาเฟอีนหลังบ่ายและไม่ดูเวลาเมื่อตื่นค่ะ",
                   "en": "If you wake often, skip caffeine after midday and avoid checking the time at night.",
                   "zh": "如果夜里常醒，下午后避免含咖啡因的饮品，醒来时不要看时间。"},
    "too_warm": {"th": "คุณบอกว่าร้อนไป ครั้งหน้าลองลดแอร์ลงหนึ่งองศาจากแอปตั้งแต่เริ่มนอนนะคะ",
                 "en": "You said it was too warm; next time, lower the AC by one degree in the app when you lie down.",
                 "zh": "您反馈太热，下次躺下时可以在应用里把空调调低一度。"},
    "too_cold": {"th": "คุณบอกว่าหนาวไป ครั้งหน้าลองเพิ่มอุณหภูมิแอร์หนึ่งองศาจากแอปตั้งแต่เริ่มนอนนะคะ",
                 "en": "You said it was too cold; next time, raise the AC by one degree in the app when you lie down.",
                 "zh": "您反馈太冷，下次躺下时可以在应用里把空调调高一度。"},
    "keep": {"th": "ทำต่อแบบนี้นะคะ", "en": "Keep it up.", "zh": "继续保持。"},
}
# One sentence per screen cause, so the report says what was actually measured.
SCREEN_CAUSE = {
    "snore_low_o2": {"th": "เสียงกรนร่วมกับออกซิเจนลดลงเป็นช่วงๆ", "en": "Snoring came with dips in oxygen.",
                     "zh": "打鼾时伴有血氧下降。"},
    "low_o2": {"th": f"ออกซิเจนในเลือดลดลงต่ำกว่า {CONCERN_SPO2_ALONE} เปอร์เซ็นต์เป็นช่วงๆ",
               "en": f"Your oxygen level dipped below {CONCERN_SPO2_ALONE} percent at times.",
               "zh": f"血氧有时降到{CONCERN_SPO2_ALONE}%以下。"},
    "apnea": {"th": "ระบบนับการหยุดหายใจได้หลายครั้ง", "en": "The pod counted repeated pauses in breathing.",
              "zh": "检测到多次呼吸暂停。"},
}
SCREEN_ADVICE = {"th": "ถ้าเป็นแบบนี้บ่อย ลองปรึกษาแพทย์เรื่องตรวจการนอน (Sleep Test) นะคะ นี่ไม่ใช่การวินิจฉัย",
                 "en": "If this happens often, consider asking a doctor about a sleep test. This is not a diagnosis.",
                 "zh": "如果经常这样，建议咨询医生做睡眠检查。这不是医学诊断。"}


def screen_text(r: dict, lang: str) -> str:
    """The measured causes, then the advice; empty when nothing was flagged."""
    why = list(r.get("screen_reasons") or [])
    if "snore_low_o2" in why and "low_o2" in why:
        why.remove("low_o2")   # the snoring sentence already says oxygen dipped
    if not why:
        return ""
    return (" " if lang != "zh" else "").join([SCREEN_CAUSE[w][lang] for w in why] + [SCREEN_ADVICE[lang]])


def spoken(r: dict, lang: str) -> str:
    """Two or three calm sentences for the pod speaker."""
    lang = lang if lang in ("th", "en", "zh") else "th"
    o = r["onset_min"]
    moved = r.get("bed_moves", 0) > 0
    if lang == "en":
        s = [f"Here is your sleep summary. You slept {_hm(r['sleep_min'], 'en')}"
             + (f", and it took about {o} minutes to fall asleep." if o is not None else ".")]
        if r["awakenings"]:
            s.append(f"You woke {r['awakenings']} time{'s' if r['awakenings'] > 1 else ''} during the night.")
        if r["snore_min"] >= 5:
            s.append(f"We noticed about {r['snore_min']} minutes of snoring"
                     + (" and raised the bed head to help." if moved else "."))
    elif lang == "zh":
        s = [f"这是您的睡眠总结。您睡了{_hm(r['sleep_min'], 'zh')}" + (f"，大约用了{o}分钟入睡。" if o is not None else "。")]
        if r["awakenings"]:
            s.append(f"夜里醒来{r['awakenings']}次。")
        if r["snore_min"] >= 5:
            s.append(f"检测到约{r['snore_min']}分钟的鼾声" + ("，床头已为您抬高。" if moved else "。"))
    else:
        s = [f"สรุปการนอนของคุณค่ะ คุณหลับไป {_hm(r['sleep_min'], 'th')}" + (f" ใช้เวลาประมาณ {o} นาทีกว่าจะหลับ" if o is not None else "")]
        if r["awakenings"]:
            s.append(f"ตื่นกลางดึก {r['awakenings']} ครั้ง")
        if r["snore_min"] >= 5:
            s.append(f"มีเสียงกรนประมาณ {r['snore_min']} นาที" + (" ระบบยกหัวเตียงช่วยให้แล้วค่ะ" if moved else "ค่ะ"))
    screen = screen_text(r, lang)
    if screen:
        s.append(screen)
    s.append(TIPS[r["tip"]][lang])
    return (" " if lang != "zh" else "").join(s)
