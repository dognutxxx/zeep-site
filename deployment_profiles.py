"""Deployment profiles: one codebase, behaviour per customer segment.

A profile decides:
- WHERE the pods are (its own site model: airports & concourses, office floors & nap rooms, guard posts,
  clinic recovery rooms, rooms in a home) — profiles never replace each other's sites, each keeps its own
  database, so an airport fleet and a company nap room can run side by side;
- what sets the wake deadline (a flight, a nap length, a shift break, a recovery time, an alarm clock);
- how the pod winds down and wakes the person, what the cabin voice says, which in-pod features are
  offered, what the post-wake check asks, what happens after check-out, and what the operator console
  may show (privacy).

Select with `python sleep_pod_server.py --profile <id>` (database: pods_<id>.db; airport keeps airport_pods.db).

Numbers are owner-tunable defaults, not study-derived prescriptions, except where noted:
- power naps of ~20 min are the common recommendation for alertness without the grogginess of waking
  from slow-wave sleep; cap them hard where the person must work right after (security_shift)
- KSS = Karolinska Sleepiness Scale (1 extremely alert … 9 very sleepy, fighting sleep), a standard
  self-report used in shift-work research; 7+ is commonly treated as "sleepy"
"""

from __future__ import annotations

import copy

# Airport sites (the original fleet). Other profiles define their own.
AIRPORT_SITES = [
    {"code": "BKK", "name": "สุวรรณภูมิ (BKK)", "zone": "Concourse D · Transit Lv.3", "count": 35, "rate_hr": 450},
    {"code": "DMK", "name": "ดอนเมือง (DMK)", "zone": "Terminal 1 · Gate 22", "count": 20, "rate_hr": 350},
    {"code": "HKT", "name": "ภูเก็ต (HKT)", "zone": "International · Lv.3", "count": 15, "rate_hr": 420},
    {"code": "CNX", "name": "เชียงใหม่ (CNX)", "zone": "Domestic/Intl · Lv.2", "count": 12, "rate_hr": 340},
    {"code": "UTP", "name": "อู่ตะเภา (UTP)", "zone": "Terminal 2 · Transit Lounge", "count": 10, "rate_hr": 320},
    {"code": "HDY", "name": "หาดใหญ่ (HDY)", "zone": "Passenger Terminal · Lv.2", "count": 8, "rate_hr": 300},
]

PROFILES: dict[str, dict] = {
    "airport": {
        "id": "airport",
        "ai": {"place": "ระบบตู้นอนในสนามบิน", "person": "ผู้โดยสาร", "reader": "ผู้จัดการกะและพนักงานหน้าเคาน์เตอร์", "speak": "แจ้งสรุปการพักผ่อนและเวลาเที่ยวบิน", "forbid": ""},
        # who uses this console and what they may do from it (persona)
        "ui": {"layout": "fleet", "staff_controls": "full", "bypass": True, "workflow_title": "ปฏิบัติการหน้าเคาน์เตอร์ & แม่บ้าน"},
        "label": "สนามบิน / โรงแรม",
        "icon": "fa-plane-departure",
        "console_title": "AERO-POD THAILAND",
        "console_sub": "ศูนย์ปฏิบัติการตู้นอนอัจฉริยะ 100 ตู้ · 6 ท่าอากาศยาน",
        "sites": AIRPORT_SITES,
        "site": {"all": "ทุกสนามบิน", "sort": "เรียงตามสนามบิน"},
        "session": {
            "kind": "flight",
            "checkin_bed": "flat",   # bed preset at check-in (server BED_PRESETS); flat = no motor move while the guest climbs in
            "deadline_word": "ขึ้นเครื่อง",
            "overtime_word": "เลยเวลาขึ้นเครื่อง",
            "awake_note": "เตรียมตัวไปขึ้นเครื่อง",
            "default_minutes": 120, "presets": [], "max_minutes": None, "tag": None,
            "person": "ผู้โดยสาร",
        },
        "wake": {"window_min": 30, "force_min": 20, "ramp_min": 10, "escalate_min": 5,
                 "escalate_to": "เจ้าหน้าที่", "head_deg": 20.0, "knee_deg": 8.0, "urgent_ramp_min": None},
        "winddown": {"minutes": 15, "start_brightness": 40, "aroma": True, "door_autoclose_s": 60},
        "voice": {"style": "airline", "say_name": True, "english": True},
        "features": {"aroma": True, "steam": True, "red": True, "star": True, "ai": True},
        "check": {"kind": "survey"},
        "turnover": "housekeeping",           # check-out -> housekeeping + UV-C -> staff marks ready
        "privacy": {"show_health": True, "show_revenue": True},
        "seed": None,                         # the original curated 100-pod airport fleet
    },

    "corporate_nap": {
        "id": "corporate_nap",
        "ai": {"place": "ห้องงีบพนักงานในบริษัท", "person": "พนักงาน", "reader": "ฝ่ายอาคาร", "speak": "แจ้งเวลาที่เหลือก่อนหมดเวลางีบ ห้ามเอ่ยชื่อผู้ใช้", "forbid": "ห้ามพูดถึงเที่ยวบิน สนามบิน หรือการขึ้นเครื่องเด็ดขาด"},
        # who uses this console and what they may do from it (persona)
        # staff_wake: a view-only console may still send the wake commands (boarding_wakeup / urgent_wake)
        "ui": {"layout": "fleet", "staff_controls": "view", "staff_wake": False, "bypass": False, "workflow_title": "การงีบ & ทำความสะอาด"},
        "label": "บริษัท · ห้องงีบพนักงาน",
        "icon": "fa-building",
        "console_title": "ZEEP NAP ROOM",
        "console_sub": "ห้องพักงีบพนักงาน · 3 ชั้น · งีบ 20 หรือ 90 นาที",
        "sites": [
            {"code": "F03", "name": "ชั้น 3 · ห้องงีบ A", "zone": "ข้างแพนทรี · ห้อง 3-07", "count": 6},
            {"code": "F08", "name": "ชั้น 8 · ห้องงีบ B", "zone": "โซน Engineering · ห้อง 8-12", "count": 4},
            {"code": "F15", "name": "ชั้น 15 · Wellness Room", "zone": "ค้างคืน / ผู้บริหาร · ห้อง 15-02", "count": 2},
        ],
        "site": {"all": "ทุกชั้น", "sort": "เรียงตามชั้น"},
        "session": {
            "kind": "nap",
            "checkin_bed": "flat",   # bed preset at check-in (server BED_PRESETS); flat = no motor move while the guest climbs in
            "deadline_word": "หมดเวลางีบ",
            "overtime_word": "เลยเวลางีบ",
            "awake_note": "พร้อมกลับไปทำงาน",
            "default_minutes": 20, "presets": [20, 90], "max_minutes": 90, "tag": "NAP",
            "person": "พนักงาน",
        },
        "wake": {"window_min": 5, "force_min": 2, "ramp_min": 2, "escalate_min": -10,
                 "escalate_to": "ฝ่ายอาคาร", "head_deg": 15.0, "knee_deg": 4.0, "urgent_ramp_min": None},
        "winddown": {"minutes": 2, "start_brightness": 25, "aroma": False, "door_autoclose_s": 20},
        "voice": {"style": "brief", "say_name": False, "english": False},   # shared space: never say names
        "features": {"aroma": False, "steam": False, "red": True, "star": True, "ai": True},
        "check": {"kind": "refreshed"},
        "turnover": "housekeeping",
        "privacy": {"show_health": False, "show_revenue": False},     # an employer never sees an employee's physiology
        "seed": {"occupancy": 0.45, "people": ["พนักงาน A.", "พนักงาน B.", "พนักงาน C.", "พนักงาน D.", "พนักงาน E."]},
    },

    "security_shift": {
        "id": "security_shift",
        "ai": {"place": "จุดพักงีบระหว่างเวรของบริษัทรักษาความปลอดภัย", "person": "เจ้าหน้าที่รักษาความปลอดภัย", "reader": "หัวหน้ากะ", "speak": "แจ้งเวลาที่เหลือก่อนกลับเข้าเวรอย่างกระชับ", "forbid": "ห้ามพูดถึงเที่ยวบิน สนามบิน หรือการขึ้นเครื่องเด็ดขาด"},
        # who uses this console and what they may do from it (persona)
        "ui": {"layout": "fleet", "staff_controls": "view", "staff_wake": True, "bypass": False, "workflow_title": "การพักของเจ้าหน้าที่ & หัวหน้ากะ"},   # the shift supervisor recalls a guard
        "label": "บริษัท รปภ. · งีบระหว่างเวร",
        "icon": "fa-shield-halved",
        "console_title": "ZEEP GUARD REST",
        "console_sub": "จุดพักงีบระหว่างเวร · 3 จุด · หัวหน้ากะ",
        "sites": [
            {"code": "PKA", "name": "อาคารจอดรถ A", "zone": "ป้อมชั้น G", "count": 2},
            {"code": "LBB", "name": "ล็อบบี้ อาคาร B", "zone": "ห้องพักหลังเคาน์เตอร์", "count": 2},
            {"code": "CTV", "name": "ห้องควบคุม CCTV", "zone": "ชั้น 2 · ห้องพักเวร", "count": 2},
        ],
        "site": {"all": "ทุกจุด", "sort": "เรียงตามจุดเวร"},
        "session": {
            "kind": "shift_nap",
            "checkin_bed": "flat",   # bed preset at check-in (server BED_PRESETS); flat = no motor move while the guest climbs in
            "deadline_word": "กลับเข้าเวร",
            "overtime_word": "เลยเวลาพัก",
            "awake_note": "ทำแบบประเมินความง่วงก่อนกลับเข้าเวร",
            "default_minutes": 20, "presets": [15, 20, 25], "max_minutes": 25, "tag": "SHIFT",
            "person": "เจ้าหน้าที่",
        },
        "wake": {"window_min": 3, "force_min": 1, "ramp_min": 1, "escalate_min": -2,
                 "escalate_to": "หัวหน้ากะ", "head_deg": 25.0, "knee_deg": 0.0, "urgent_ramp_min": 0.25},
        "winddown": {"minutes": 1, "start_brightness": 15, "aroma": False, "door_autoclose_s": 15},
        "voice": {"style": "command", "say_name": False, "english": False},
        "features": {"aroma": False, "steam": False, "red": True, "star": False, "ai": True},
        "check": {"kind": "kss"},
        "turnover": "self_clean",             # guard wipes down; pod is ready again after a short UV-C cycle
        "privacy": {"show_health": False, "show_revenue": False},     # supervisor sees readiness (KSS self-report), not vitals
        "seed": {"occupancy": 0.5, "people": ["รปภ. สมชาย", "รปภ. วิชัย", "รปภ. นภา", "รปภ. ประยุทธ"]},
    },

    "beauty_clinic": {
        "id": "beauty_clinic",
        "ai": {"place": "ห้องพักฟื้นของคลินิกความงาม", "person": "ลูกค้าที่เพิ่งทำหัตถการ", "reader": "พยาบาลประจำชั้น", "speak": "แจ้งเวลาพักฟื้นที่เหลืออย่างนุ่มนวล ห้ามวินิจฉัยหรือแนะนำการรักษา", "forbid": "ห้ามพูดถึงเที่ยวบิน สนามบิน หรือการขึ้นเครื่องเด็ดขาด"},
        # who uses this console and what they may do from it (persona)
        "ui": {"layout": "fleet", "staff_controls": "full", "bypass": False, "workflow_title": "การพักฟื้น & ทำความสะอาด"},
        "label": "คลินิกความงาม · ห้องพักฟื้น",
        "icon": "fa-spa",
        "console_title": "ZEEP RECOVERY",
        "console_sub": "ห้องพักฟื้นหลังทำหัตถการ · พยาบาลประจำชั้น",
        "sites": [
            {"code": "RCV", "name": "ห้องพักฟื้น ชั้น 2", "zone": "ติดห้องหัตถการ 1-3", "count": 4},
            {"code": "VIP", "name": "ห้อง VIP ชั้น 3", "zone": "ห้องส่วนตัว", "count": 2},
        ],
        "site": {"all": "ทุกห้อง", "sort": "เรียงตามห้อง"},
        "session": {
            "kind": "appointment",
            "checkin_bed": "flat",   # bed preset at check-in (server BED_PRESETS); flat = no motor move while the guest climbs in
            "deadline_word": "ครบเวลาพักฟื้น",
            "overtime_word": "เลยเวลาพักฟื้น",
            "awake_note": "พยาบาลเข้าตรวจก่อนกลับ",
            "default_minutes": 30, "presets": [15, 30, 45], "max_minutes": 90, "tag": "RECOVERY",
            "person": "ลูกค้า",
            # treatments that call for a cooler cabin and no aroma (fresh, sensitive skin)
            "treatments": {"laser": "เลเซอร์", "peel": "ผลัดเซลล์ผิว (Peel)", "injection": "ฉีด (Filler / Botox)",
                           "facial": "ทรีตเมนต์หน้า", "other": "อื่นๆ"},
            "sensitive": ["laser", "peel"],
            "sensitive_ac_temp": 22,
        },
        "wake": {"window_min": 5, "force_min": 3, "ramp_min": 3, "escalate_min": -5,
                 "escalate_to": "พยาบาล", "head_deg": 30.0, "knee_deg": 6.0, "urgent_ramp_min": None},
        "winddown": {"minutes": 3, "start_brightness": 30, "aroma": True, "door_autoclose_s": 30},
        "voice": {"style": "spa", "say_name": True, "english": False},
        # Lights are comfort features only: no therapeutic claims for red light / aroma in this product.
        "features": {"aroma": True, "steam": False, "red": True, "star": True, "ai": True},
        "check": {"kind": "comfort"},
        "turnover": "housekeeping",
        "privacy": {"show_health": True, "show_revenue": True},       # clinical staff monitor post-procedure
        "seed": {"occupancy": 0.5, "people": ["คุณนิดา ส.", "คุณพลอย ก.", "คุณมาลี ร.", "Ms. Anna K."]},
    },

    "home": {
        "id": "home",
        "ai": {"place": "ตู้นอนในบ้านส่วนตัว", "person": "สมาชิกในบ้าน", "reader": "เจ้าของบ้าน", "speak": "แจ้งสรุปการนอนและเวลาปลุกแบบเป็นกันเอง", "forbid": "ห้ามพูดถึงเที่ยวบิน สนามบิน การขึ้นเครื่อง เจ้าหน้าที่ หรือแม่บ้านเด็ดขาด"},
        # who uses this console and what they may do from it (persona)
        "ui": {"layout": "home", "staff_controls": "full", "bypass": False, "workflow_title": "การนอนของคุณ"},
        "label": "ใช้ที่บ้าน",
        "icon": "fa-house",
        "console_title": "ZEEP HOME",
        "console_sub": "ตู้นอนในบ้าน · ปลุกตามนาฬิกาปลุก",
        "sites": [
            {"code": "MBR", "name": "ห้องนอนใหญ่", "zone": "ชั้น 2", "count": 1},
            {"code": "GST", "name": "ห้องรับรองแขก", "zone": "ชั้น 1", "count": 1},
        ],
        "site": {"all": "ทั้งบ้าน", "sort": "เรียงตามห้อง"},
        "session": {
            "kind": "alarm",
            "checkin_bed": "flat",   # bed preset at check-in (server BED_PRESETS); flat = no motor move while the guest climbs in
            "deadline_word": "ถึงเวลาปลุก",
            "overtime_word": "เลยเวลาปลุก",
            "awake_note": "อรุณสวัสดิ์",
            "default_minutes": 480, "presets": [], "max_minutes": None, "tag": "ALARM",   # never clip an alarm clock
            "person": "สมาชิกในบ้าน",
            "default_alarm": "06:30",
        },
        # sunrise-style: light starts up to 30 min early on light sleep, at the latest 15 min before the alarm
        "wake": {"window_min": 30, "force_min": 15, "ramp_min": 15, "escalate_min": None,
                 "escalate_to": "", "head_deg": 12.0, "knee_deg": 0.0, "urgent_ramp_min": None},
        "winddown": {"minutes": 20, "start_brightness": 30, "aroma": True, "door_autoclose_s": 30},
        "voice": {"style": "home", "say_name": True, "english": False},
        "features": {"aroma": True, "steam": True, "red": True, "star": True, "ai": True},
        "check": {"kind": "survey"},
        "turnover": "none",                   # no housekeeping queue at home: ready again right away
        "privacy": {"show_health": True, "show_revenue": False},      # the owner's own data
        "seed": {"occupancy": 0.5, "people": ["คุณพ่อ", "คุณแม่"]},
    },
}

# Dubai launch demo: the airport profile, international. English on screen (dashboard overlay) and in every voice
# line, AED, Gulf Standard Time (UTC+4). The Thai `session` words stay: the server composes its log lines with them and
# the dashboard's English overlay translates those lines.
DXB_SITES = [
    {"code": "T3A", "name": "DXB Terminal 3 · Concourse A", "zone": "Concourse A · Gates A1-A24", "count": 12, "rate_hr": 95},
    {"code": "T3B", "name": "DXB Terminal 3 · Concourse B", "zone": "Concourse B · Gates B1-B32", "count": 12, "rate_hr": 95},
    {"code": "T1D", "name": "DXB Terminal 1 · Concourse D", "zone": "Concourse D · Gates D1-D22", "count": 8, "rate_hr": 85},
]
PROFILES["airport_dxb"] = copy.deepcopy(PROFILES["airport"]) | {
    "id": "airport_dxb",
    "label": "Airport · Dubai (DXB)",
    "console_title": "ZEEP · DUBAI INTERNATIONAL",
    "console_sub": "Smart sleep pods · 32 pods · DXB Terminals 1 and 3",
    "sites": DXB_SITES,
    "lang": "en",
    "utc_offset_h": 4,
    "currency": {"symbol": "AED ", "price": 180, "demo_revenue": 12_600},
    "voice": {"style": "airline", "say_name": True, "english": True},
    "ai_en": {"place": "a sleep pod at Dubai International Airport", "person": "a traveller between flights"},
    "seed": {"occupancy": 0.6,
             "people": ["Ms. Aisha Rahman", "Mr. Daniel Weber", "Ms. Priya Nair", "Mr. Omar Haddad", "Ms. Sofia Rossi",
                        "Mr. Kenji Sato", "Ms. Emily Carter", "Mr. Lucas Martin", "Ms. Fatima Al Mansoori",
                        "Mr. Arjun Mehta", "Ms. Olga Petrova", "Mr. Chen Wei"],
             "flights": ["EK203", "EK007", "EK384", "FZ1435", "EK501", "QR1001", "EK412", "LH631", "BA106", "EK316",
                         "FZ8021", "SQ495"]},
}
PROFILES["airport_dxb"]["session"] = copy.deepcopy(PROFILES["airport"]["session"]) | {"tag": None}

DEFAULT_PROFILE = "airport"


def get_profile(name: str | None) -> dict:
    key = (name or DEFAULT_PROFILE).strip()
    if key not in PROFILES:
        raise SystemExit(f"unknown --profile {key!r}; choose one of: {', '.join(PROFILES)}")
    return copy.deepcopy(PROFILES[key])


def public_view(p: dict) -> dict:
    """What the console needs to adapt its labels, forms and visible sections."""
    return {
        "id": p["id"], "label": p["label"], "icon": p["icon"],
        "console_title": p["console_title"], "console_sub": p["console_sub"],
        "site": p["site"], "session": p["session"], "turnover": p["turnover"],
        "wake": {k: p["wake"][k] for k in ("window_min", "force_min", "ramp_min", "escalate_min", "escalate_to")}
                | {"urgent": p["wake"]["urgent_ramp_min"] is not None},
        "features": p["features"], "check": p["check"], "privacy": p["privacy"], "ui": p["ui"],
        "winddown": {"minutes": p["winddown"]["minutes"], "start_brightness": p["winddown"]["start_brightness"]},
        "lang": p.get("lang", "th"),
        "currency_symbol": p.get("currency", {}).get("symbol", "฿"),
    }
