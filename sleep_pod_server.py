"""ZEEP sleep-pod admin server: one codebase, five deployment profiles (deployment_profiles.py).

Each profile brings its own sites, pod count, session rules and privacy policy: the airport fleet
(6 Thai airports by default, or Dubai), a company nap room, a security-guard rest post, a beauty-clinic
recovery room and a home. Per profile it provides:
  - A persistent SQLite database (bookings, wake deadlines, housekeeping / UV-C state, audit log).
  - A real-time Tier-1 modelless engine (``SleepVitalsTracker`` + stage-aware rules) on every occupied
    pod: gentle anti-snore head raise, deep-sleep bed lock, off-wrist / lost-feed lock, smart wake.
  - Tier-2 local MedGemma via Ollama with tool calling, for the shift summary and per-pod triage /
    announcements, plus spoken sleep coaching.
"""

from __future__ import annotations

import argparse
import hmac
import secrets
import copy
from collections import deque
import gzip
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import random
import sqlite3
import sys
import threading
import time
import urllib.parse

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from apple_watch_ble import (  # noqa: E402
    SleepVitalsTracker,
    build_hr_packet,
    parse_heart_rate_measurement,
)
from sleep_intelligence import MANUAL_HOLD_S, SleepIntelligence, is_deep_sleep  # noqa: E402
from pod_announcements import synthesize, wake_script, welcome_script  # noqa: E402
from deployment_profiles import DEFAULT_PROFILE, get_profile, public_view  # noqa: E402
from medgemma_sleep_coach import (  # noqa: E402
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    call_ollama_chat,
    clean_text_for_tts,
    get_bed_safety_interlock_contract,
)
import sleep_coach  # noqa: E402
import ai_trace  # noqa: E402
import sleep_report  # noqa: E402
import sleep_latent  # noqa: E402  (advisory latent-to-latent layer; never drives alerts)

BASE_DIR = Path(__file__).resolve().parent
HTML_PATH = BASE_DIR / "sleep_pod_dashboard.html"
ASSETS_DIR = BASE_DIR / "assets"
_ASSET_CACHE: dict = {}
DB_PATH = BASE_DIR / "airport_pods.db"
ANNOUNCE_DIR = BASE_DIR / "announcements"   # <pod>_welcome.mp3 / <pod>_wake.mp3, overwritten per stay

SITE_UTC_OFFSET_H = None   # set from the profile; None = the machine's own clock (Thai sites)


def _lt(t=None):
    """Local time at the SITE (e.g. Dubai, UTC+4), not at the machine running the server."""
    t = time.time() if t is None else t
    return time.gmtime(t + SITE_UTC_OFFSET_H * 3600) if SITE_UTC_OFFSET_H is not None else time.localtime(t)


SAMPLE_FLIGHTS = [
    ("TG910", "01:40", "London"), ("TG614", "10:15", "Beijing"), ("SQ705", "09:45", "Singapore"),
    ("JL034", "22:05", "Tokyo"), ("FD3021", "08:20", "Phuket"), ("VZ108", "07:50", "Chiang Mai"),
    ("PG215", "11:10", "Samui"), ("EK385", "01:05", "Dubai"), ("QR837", "02:30", "Doha"),
    ("CX700", "08:15", "Hong Kong"), ("NH806", "07:10", "Tokyo"), ("EVA068", "12:30", "Taipei"),
    ("SL104", "09:05", "Hat Yai"), ("DD124", "08:45", "Udon Thani"), ("WE202", "10:40", "Krabi"),
]

SAMPLE_GUESTS = [
    "คุณกิตติพงศ์ ว.", "Mr. Kenji Sato", "คุณพิมพ์ชนก อ.", "Ms. Sarah Jenkins",
    "คุณณัฐพล ศ.", "Mr. Lukas Weber", "คุณชญานิษฐ์ ป.", "Ms. Mei Lin",
    "คุณธนภัทร ก.", "Mr. David Park", "คุณอัญชลี ร.", "Dr. Somchai T.",
    "คุณวรเมธ จ.", "Ms. Chloe Dubois", "คุณปภาวรินท์ ส.", "Mr. Arjun Mehta",
]

# Simulation assumptions (POD_SIM only, NOT measured): the cabin follows the AC set point with a
# ~60 s first-order lag, and the simulated sleep score drops SIM_COMFORT_PENALTY points per °C away
# from SIM_COMFORT_C. They exist so the ZSIE demo has a closed loop to learn from; replace with real data.
# Boarding countdown & automatic wake-up. The deadline is an absolute time on the ops clock
# (advanced by --time-scale), so the countdown is real and survives restarts via mins_to_boarding.
# Wake window / force / ramp / escalation, wind-down and door timings are per deployment profile
# (deployment_profiles.py: airport, corporate_nap, security_shift).
LIGHT_SLEEP_STAGES = ("N1", "N2", "Wake")   # easiest to wake from (lowest arousal threshold)

# Simulated people (demo only, never applied to ZEEP_LIVE pods): after waking most people answer the
# app survey and walk out within 1–3 minutes; SIM_LINGER_P of them stay so the overtime escalation is
# still visible. Empty pods get a new booking every SIM_IDLE_MIN minutes on average. Without this the
# seeded sessions all expire together and the console turns into a permanent wall of red.
def _opt_text(payload: dict, key: str, default):
    """An optional text field from a request: missing/empty -> default, anything but a string -> ValueError (400)."""
    v = payload.get(key)
    if v is None or v == "":
        return default
    if not isinstance(v, str):
        raise ValueError(f"{key} ต้องเป็นข้อความ")
    return v.strip() or default


def _clean_name(raw) -> str:
    """Display name from a form: no markup characters, bounded length."""
    s = "".join(ch for ch in str(raw or "") if ch not in "<>&\"'`").strip()
    return s[:40]


PAIR_REFUSED = "การจับคู่ไม่ถูกต้องหรือหมดอายุ · สแกน QR ที่ตู้อีกครั้ง"


def _token_ok(given, expected) -> bool:
    """Constant-time check of a pairing token; any non-string or empty value is simply wrong."""
    return (isinstance(given, str) and isinstance(expected, str) and bool(expected)
            and hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")))


def _parse_zeep_telemetry(p: dict) -> dict:
    """Validate a zeep app packet; never stores NaN/inf or wrong types. A malformed or wrongly typed field
    raises ValueError (400); a well-formed reading outside its plausible range raises OutOfRange (409)."""
    def num(k, default, lo, hi, cast=float):
        return cast(_finite(p.get(k, default), k, lo, hi))

    stages = p.get("stages_pct") or {"wake": 6, "n1": 54, "n2": 11, "n3": 13, "rem": 16}
    if not isinstance(stages, dict) or set(stages) - {"wake", "n1", "n2", "n3", "rem"}:
        raise ValueError("stages_pct ต้องเป็น {wake,n1,n2,n3,rem}")
    stages = {k: int(_finite(v, f"stages_pct.{k}", 0, 100)) for k, v in stages.items()}
    stage = str(p.get("stage_code", "N1"))
    if stage not in ("Wake", "N1", "N2", "N3", "REM"):
        raise ValueError("stage_code ต้องเป็น Wake/N1/N2/N3/REM")

    def opt(k, lo, hi, cast=float):   # a reading the app may not have: None, never an invented value
        return None if p.get(k) is None else num(k, None, lo, hi, cast)

    contact = p.get("contact", True)
    if not isinstance(contact, bool):
        raise ValueError("contact ต้องเป็น true/false")
    bt = p.get("controls")   # settings changed over Bluetooth; the in-bed rules are applied by the caller
    if bt is not None:
        if not isinstance(bt, dict):
            raise ValueError("controls ต้องเป็น object เช่น {\"ac\": true, \"brightness\": 5}")
        for k in ("ac", "warm", "star"):
            if k in bt and not isinstance(bt[k], bool):
                raise ValueError(f"controls.{k} ต้องเป็น true/false")
        for k in ("ac_temp", "brightness"):
            if k in bt:
                _finite(bt[k], f"controls.{k}")
        if "door" in bt and bt["door"] not in ("open", "closed"):
            raise ValueError('controls.door ต้องเป็น "open" หรือ "closed"')

    return {
        "temp_c": num("temp_c", 24.9, 5, 45), "humidity_rh": num("humidity_rh", 60, 0, 100, int),
        "bpm": num("bpm", 67, 0, 250, int), "spo2": num("spo2", 98, 0, 100, int),
        "resp_rpm": num("resp_rpm", 14.2, 0, 80), "co2_ppm": num("co2_ppm", 939, 200, 10000, int),
        "light_lux": num("light_lux", 1.3, 0, 100000), "noise_dba": num("noise_dba", 38.5, 0, 140),
        "snore_db": opt("snore_db", 0, 140),   # the app's snore detector; ambient noise_dba is not snoring
        "apnea_events": num("apnea_events", 0, 0, 500, int), "sleep_score": opt("sleep_score", 0, 100, int),
        "stage_code": stage, "stages_pct": stages, "contact": contact, "controls": bt,
    }


class OutOfRange(ValueError):
    """A well-formed number outside its plausible range: refused by a rule (409 on ingest), not malformed (400)."""


def _finite(v, name, lo=-math.inf, hi=math.inf) -> float:
    """A JSON number (a numeric string is accepted). Not a number, a bool or NaN/inf -> ValueError."""
    if isinstance(v, bool):
        raise ValueError(f"{name} ต้องเป็นตัวเลข")
    try:
        v = float(v)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} ต้องเป็นตัวเลข") from None
    if not math.isfinite(v):
        raise ValueError(f"{name} ต้องเป็นตัวเลข")
    if not lo <= v <= hi:
        raise OutOfRange(f"{name}={v:g} อยู่นอกช่วง {lo:g}–{hi:g}")
    return v


SIM_LINGER_P = 0.12
ZEEP_LOG_EVERY_S = 300        # audit line for repeated zeep pushes with nothing new
INSOMNIA_AWAKE_S = 20 * 60      # still awake this long after lights-out -> offer spoken sleep coaching


def _rm(path: Path) -> None:
    """Delete a stale audio file; one a browser or an old server still holds open is left for next time."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
COACH_COOLDOWN_S = 20 * 60      # wall clock between two coaching messages in one pod
COACH_MAX_PER_STAY = 3
COACH_MIN_LEFT_MIN = 15         # never 'relax and sleep' just before the wake-up
AI_THINK_TIMEOUT_S = 120       # staff-only reasoning pass (runs after the sleeper already has the answer)
AI_THINK_TOKENS = 700
COACH_LLM_TIMEOUT_S = 45        # MedGemma must answer in time, otherwise the vetted fallback is spoken
REPORT_DELAY_S = 20   # the spoken sleep summary follows the wake announcement
ZSIE_SAVE_EVERY_S = 60.0   # how often ZSIE's learning is written to the database (wall clock)
BYPASS_MAX_S = 600   # an admin Safety bypass re-locks itself after 10 minutes (wall clock) so it is never left on
DEMO_REVENUE_SEED_THB = 148_650   # demo only (seed_demo_revenue); a live site starts each day at 0
SIM_LEAVE_S = (45, 180)
SIM_LINGER_S = (480, 900)       # a lingerer still leaves eventually (after the escalation has shown)
SIM_HK_S = {"uv": (180, 480), "ready": (60, 180)}   # housekeeper: bedding change, then the check after UV-C
SIM_IDLE_MIN = {"flight": 25, "nap": 30, "shift_nap": 20, "appointment": 30, "alarm": 60}   # home: someone goes to bed again

# Before sleep (wind-down), during sleep, after waking. Owner-tunable defaults, not study-derived.
SLEEP_DEFER_MAX_MIN = 10        # a snoring-only bed tweak waits for N3/REM at most this long
# Per-person health fields; redacted from the console when the profile's privacy.show_health is False
# (an employer / supervisor sees occupancy and readiness, never an employee's physiology).
HEALTH_KEYS = ("bpm", "spo2", "rmssd_ms", "z_mad", "baseline_bpm", "resp_rpm", "snore_db", "apnea_events",
               "sleep_score", "stage_code", "stages_pct", "sleep_state", "advisory",
               "latent",   # the sleep latent is near-invertible to vitals, so it is health data too
               "report", "sleep_help", "coach_state", "ai_trace")   # sleep report / sleep difficulty / coaching
BED_ANGLE_KEYS = ("head_deg", "knee_deg", "target_head_deg", "target_knee_deg")   # hidden like health on privacy sites
HEALTH_CAUSES = ("spo2_critical", "spo2_low", "hr_abnormal", "snoring")   # alert causes that are physiology
SNORE_DB = 58.0                 # dB from the snore detector: at or above this the guest is snoring
SNORE_APNEA_EVENTS = 3          # apnea events at or above this count as snoring/apnea regardless of loudness
HOBE_TARGET_DEG = 10            # head-of-bed elevation for snoring (shared with ZSIE; import it from here)
# Named bed positions (head°, knee°). The app sends {"op": "set_angles", "preset": name}; a profile's
# session.checkin_bed names the position at check-in. flat is also where UV-C leaves an empty pod, so a
# check-in at flat moves no motor while the guest is still climbing in.
BED_PRESETS = {"flat": (0.0, 0.0), "zero_g": (6.0, 10.0)}
SLEEP_HEAD_MAX_DEG = 12.0       # no automatic/AI head move above this while the guest is in bed (the wake ramp may)
ASLEEP_PHASES = ("winddown", "sleep", "window")   # in bed and not being woken
LATENT_SNORE_NEUTRAL_DB = 38.0  # sleep_latent's zero point on the snore axis: "no snore reading" adds no signal
KSS_SLEEPY = 7                  # Karolinska Sleepiness Scale >= 7 is commonly treated as "sleepy"
ZEEP_FEED_STALE_S = 120.0       # app telemetry older than this is a lost feed, never a reason to simulate
SPO2_CRITICAL = 88              # %: sleep-screening desaturation level
SPO2_WARNING = 92
HR_CRITICAL_LOW = 40            # bpm, raw reading while the strap has contact
HR_CRITICAL_HIGH = 130
WAKE_PHASES = ("window", "waking", "awake")


def classify_alert(*, feed_stale: bool, contact: bool, spo2: float, bpm: float, wake_escalate: bool,
                   kss: int | None, wake_phase: str | None, snoring: bool, co2_ppm: float) -> tuple[str, str]:
    """Pure priority table -> (cause, level). First match wins.

    Signal loss and clinical readings come before the wake window, so a desaturation near
    the deadline is never shown as "boarding"."""
    if feed_stale:
        return "feed_lost", "critical"
    if not contact:
        return "no_contact", "critical"
    if spo2 < SPO2_CRITICAL:
        return "spo2_critical", "critical"
    if not HR_CRITICAL_LOW <= bpm <= HR_CRITICAL_HIGH:
        return "hr_abnormal", "critical"
    if wake_escalate:
        return "wake_escalate", "critical"
    if spo2 < SPO2_WARNING:
        return "spo2_low", "warning"
    if kss is not None and kss >= KSS_SLEEPY:
        return "sleepy", "warning"
    if wake_phase in WAKE_PHASES:
        return "wake_window", "boarding"
    if snoring:
        return "snoring", "warning"
    if co2_ppm >= 1100:
        return "co2", "warning"
    return "none", "none"
SLEEP_ADJUST_STAGES = ("N3", "REM", "Wake")  # highest arousal thresholds (or already awake): safest to move
GENTLE_SLEW_DEG_S = 0.5         # bed speed for automatic adjustments while the guest sleeps (normal: 4°/s)

SIM_COMFORT_C = 24.0
SIM_COMFORT_PENALTY = 3.0
SIM_AC_TAU_S = 60.0

POD_PROFILES = {
    "deep_sleep": {
        "bpm": 56, "jitter": 1, "rr": 1060, "spo2": 98, "resp": 11.8, "snore": 34.5,
        "temp_c": 23.4, "humidity_rh": 55, "co2_ppm": 620, "light_lux": 0.8, "apnea_events": 0,
        "sleep_score": 92, "stage_code": "N3",
        "stages_pct": {"wake": 4, "n1": 18, "n2": 36, "n3": 24, "rem": 18},
        "contact": True, "light": "#459A92",
    },
    "light_sleep": {
        "bpm": 63, "jitter": 2, "rr": 950, "spo2": 98, "resp": 14.2, "snore": 38.5,
        "temp_c": 24.2, "humidity_rh": 58, "co2_ppm": 740, "light_lux": 1.2, "apnea_events": 0,
        "sleep_score": 86, "stage_code": "N2",
        "stages_pct": {"wake": 6, "n1": 28, "n2": 34, "n3": 16, "rem": 16},
        "contact": True, "light": "#459A92",
    },
    "zero_g_onset": {
        "bpm": 67, "jitter": 1, "rr": 900, "spo2": 99, "resp": 14.2, "snore": 38.5,
        "temp_c": 24.9, "humidity_rh": 60, "co2_ppm": 939, "light_lux": 1.3, "apnea_events": 0,
        "sleep_score": 89, "stage_code": "N1",
        "stages_pct": {"wake": 6, "n1": 54, "n2": 11, "n3": 13, "rem": 16},
        "contact": True, "light": "#C98A3B",
    },
    "co2_stuffy": {
        "bpm": 70, "jitter": 2, "rr": 855, "spo2": 96, "resp": 16.8, "snore": 41.0,
        "temp_c": 26.1, "humidity_rh": 65, "co2_ppm": 1165, "light_lux": 1.5, "apnea_events": 1,
        "sleep_score": 71, "stage_code": "N1",
        "stages_pct": {"wake": 14, "n1": 58, "n2": 12, "n3": 6, "rem": 10},
        "contact": True, "light": "#C98A3B",
    },
    "snore_distress": {
        "bpm": 79, "jitter": 2, "rr": 755, "spo2": 93, "resp": 19.5, "snore": 64.5,
        "temp_c": 25.2, "humidity_rh": 61, "co2_ppm": 980, "light_lux": 1.4, "apnea_events": 6,
        "sleep_score": 64, "stage_code": "N1",
        "stages_pct": {"wake": 18, "n1": 49, "n2": 15, "n3": 7, "rem": 11},
        "contact": True, "light": "#C98A3B",
    },
    "off_wrist_fault": {
        "bpm": 0, "jitter": 0, "rr": 0, "spo2": 0, "resp": 13.0, "snore": 36.0,
        "temp_c": 24.4, "humidity_rh": 57, "co2_ppm": 710, "light_lux": 1.1, "apnea_events": 0,
        "sleep_score": 0, "stage_code": "Wake",
        "stages_pct": {"wake": 0, "n1": 0, "n2": 0, "n3": 0, "rem": 0},
        "contact": False, "light": "#C45A5A",
    },
    # Lying awake in the dark: pulse and breathing a little up, quiet (no snore), room normal.
    # The sleeper this product exists for; awake time also drives the 20-minute sleep coaching.
    "insomnia_awake": {
        "bpm": 74, "jitter": 3, "rr": 810, "spo2": 98, "resp": 16.5, "snore": 33.0,
        "temp_c": 24.3, "humidity_rh": 56, "co2_ppm": 720, "light_lux": 1.0, "apnea_events": 0,
        "sleep_score": 38, "stage_code": "Wake",
        "stages_pct": {"wake": 46, "n1": 34, "n2": 12, "n3": 2, "rem": 6},
        "contact": True, "light": "#C98A3B",
    },
    "boarding_wake": {
        "bpm": 68, "jitter": 2, "rr": 880, "spo2": 98, "resp": 16.2, "snore": 35.0,
        "temp_c": 23.8, "humidity_rh": 55, "co2_ppm": 640, "light_lux": 185.0, "apnea_events": 0,
        "sleep_score": 88, "stage_code": "Wake",
        "stages_pct": {"wake": 8, "n1": 24, "n2": 32, "n3": 19, "rem": 17},
        "contact": True, "light": "#C98A3B",
    },
}

ADMIN_TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "get_nationwide_airport_fleet_summary",
            "description": (
                "Fetch real-time operational KPIs, occupancy by airport, and active safety/medical/boarding "
                "alerts across every sleep pod of this airport deployment."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pod_telemetry_detail",
            "description": "Fetch detailed vitals, FrozenMAD Z-score, flight info, and actuator angles for a specific pod_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pod_id": {"type": "string", "description": "Pod ID such as BKK-04 or DMK-02"}
                },
                "required": ["pod_id"],
            },
        },
    },
]


class FleetManager:
    def __init__(self, db_path: Path = DB_PATH, ollama_model: str = DEFAULT_MODEL, ollama_url: str = DEFAULT_OLLAMA_URL,
                 time_scale: float = 1.0, profile: str = DEFAULT_PROFILE, demo: bool = True):
        self.lock = threading.Lock()
        self.demo = demo                       # False = real site: no seeded people, no simulation tools
        self._batch: set[str] | None = None    # pod ids whose DB save is deferred to the end of a tick
        self.P = get_profile(profile)
        global SITE_UTC_OFFSET_H
        SITE_UTC_OFFSET_H = self.P.get("utc_offset_h")
        import pod_announcements as _pa
        _pa.SITE_UTC_OFFSET_H = SITE_UTC_OFFSET_H
        self.sites = self.P["sites"]           # this profile's own site model (airports, floors, posts, rooms)
        self.time_scale = max(0.1, float(time_scale))
        self.ops_clock_s = 0.0
        self.audio_path = BASE_DIR / f"sleep_pod_live_{self.P['id']}.mp3"   # one file per server/profile
        self.zsie = SleepIntelligence(deadline_word=self.P["session"]["deadline_word"],
                                      person=self.P["session"]["person"], force_min=self.P["wake"]["force_min"])
        self._zsie_saved = time.monotonic()
        self.zsie.check_title = ("ควรเข้าไปดูอาการ" if self.P["ui"]["layout"] == "home"
                                 else f"ให้{self.P['wake']['escalate_to'] or 'เจ้าหน้าที่'}ตรวจสอบ")
        self.db_path = db_path
        self.ollama_model = ollama_model
        self.ollama_url = ollama_url
        self.ai_traces: dict[str, dict] = {}   # pod -> what MedGemma wrote for this stay (staff-only view)
        self._think_busy = False               # one reasoning pass at a time: it shares the GPU with coaching

        self.pods: dict[str, dict] = {}
        self.trackers: dict[str, SleepVitalsTracker] = {}
        self.histories: dict[str, deque] = {}
        self.latent_memory = sleep_latent.AnchorMemory()  # shared, immutable anchors
        self.latent_engines: dict[str, sleep_latent.SleepLatentEngine] = {}
        self.audit_log: deque[dict] = deque(maxlen=60)
        self._rev_day, self._rev_thb = None, 0   # today's takings, persisted in daily_revenue (see revenue_today_thb)

        self.story = None   # demo_story.DemoStory on a --story server only
        self.ai_busy = False
        self.ai_mode = "fleet"
        self.ai_target_pod: str | None = None
        self.ai_report = (
            "ผู้ช่วย AI พร้อมใช้งาน (MedGemma 2 บนเครื่องนี้) — กด 'สรุปการนอน' หรือเลือกตู้แล้วกด 'วิเคราะห์ตู้นี้'"
            if self.P["ui"]["layout"] == "home" else
            "ระบบ AI ปฏิบัติการพร้อมใช้งาน (Local RTX 5060 Ti) — กด 'สรุปกะ' "
            "หรือเลือกตู้ที่มีแจ้งเตือนแล้วกด 'วิเคราะห์ตู้ & ประกาศเสียง' ได้ทันที"
        )
        self.ai_audio_version = 0
        self.ai_latency_s: float | None = None
        self.ai_tok_s: float | None = None

        self._init_db_and_load()

    def _connect_db(self):
        return sqlite3.connect(str(self.db_path), check_same_thread=False)

    # Today's revenue survives a restart and starts from 0 on a new day (it used to be a hard-coded
    # 148,650 in memory, shown even with --no-demo and lost on every restart).
    @property
    def revenue_today_thb(self) -> int:
        today = time.strftime("%Y-%m-%d", _lt())
        if self._rev_day != today:
            with self._connect_db() as conn:
                row = conn.execute("SELECT thb FROM daily_revenue WHERE day = ?", (today,)).fetchone()
            self._rev_day, self._rev_thb = today, (row[0] if row else 0)
        return self._rev_thb

    @revenue_today_thb.setter
    def revenue_today_thb(self, thb: int):
        self._rev_day, self._rev_thb = time.strftime("%Y-%m-%d", _lt()), int(thb)
        with self._connect_db() as conn:
            conn.execute("INSERT INTO daily_revenue (day, thb) VALUES (?, ?) "
                         "ON CONFLICT(day) DO UPDATE SET thb = excluded.thb", (self._rev_day, self._rev_thb))

    def seed_demo_revenue(self, thb: int | None = None):
        """Demo only: a believable figure on a fresh day, never on top of real takings."""
        thb = thb if thb is not None else self.P.get("currency", {}).get("demo_revenue", DEMO_REVENUE_SEED_THB)
        if self.P["privacy"]["show_revenue"] and self.revenue_today_thb == 0:
            self.revenue_today_thb = thb

    def _init_db_and_load(self):
        with self._connect_db() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pods (
                    pod_id TEXT PRIMARY KEY,
                    airport_code TEXT NOT NULL,
                    airport_name TEXT NOT NULL,
                    zone TEXT NOT NULL,
                    status TEXT NOT NULL,
                    sim_profile TEXT NOT NULL,
                    guest_name TEXT,
                    flight_no TEXT,
                    boarding_time TEXT,
                    mins_to_boarding INTEGER,
                    safety_lock INTEGER NOT NULL DEFAULT 1,
                    head_deg REAL NOT NULL DEFAULT 0.0,
                    knee_deg REAL NOT NULL DEFAULT 0.0,
                    target_head_deg REAL NOT NULL DEFAULT 0.0,
                    target_knee_deg REAL NOT NULL DEFAULT 0.0,
                    uvc_progress INTEGER NOT NULL DEFAULT 0,
                    note TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    pod_id TEXT NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sleep_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pod_id TEXT NOT NULL,
                    guest_name TEXT,
                    flight_no TEXT,
                    checkin_ts TEXT,
                    wake_ts TEXT,
                    end_ts TEXT NOT NULL,
                    minutes_in_pod REAL,
                    avg_sleep_score REAL,
                    avg_temp_c REAL,
                    avg_co2_ppm REAL,
                    bed_adjustments INTEGER,
                    q_sleep INTEGER,
                    q_refreshed INTEGER,
                    q_temp TEXT,
                    source TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE TABLE IF NOT EXISTS daily_revenue (day TEXT PRIMARY KEY, thb INTEGER NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS zsie_state (id INTEGER PRIMARY KEY CHECK (id = 1), "
                         "state_json TEXT NOT NULL, saved_ts TEXT NOT NULL)")
            # simulated: 1 = demo/story, 0 = real. NULL = written before the flag existed; unknown, so never replayed
            for ddl in ("ALTER TABLE sleep_sessions ADD COLUMN q_kss INTEGER",
                        "ALTER TABLE sleep_sessions ADD COLUMN simulated INTEGER",
                        "ALTER TABLE pods ADD COLUMN controls_json TEXT"):
                try:
                    conn.execute(ddl)
                except sqlite3.OperationalError:
                    pass   # column already there
            # Layout changed (pod count or sites): drop only idle pods that left the layout and seed the
            # missing ones. Pods still in the layout keep their state, and an occupied pod is never wiped:
            # it is a live stay. Seeders use INSERT OR IGNORE, so existing rows win.
            expected_ids = {f"{site['code']}-{i:02d}" for site in self.sites for i in range(1, site["count"] + 1)}
            have = dict(conn.execute("SELECT pod_id, status FROM pods").fetchall())
            if set(have) != expected_ids:
                stale = [(pid,) for pid, st in have.items() if pid not in expected_ids and st != "occupied"]
                conn.executemany("DELETE FROM pods WHERE pod_id = ?", stale)
                if not self.demo:
                    self._seed_empty_pods(conn)         # a real site starts with nobody in any pod
                elif self.P["seed"] is None:
                    self._seed_100_pods(conn)           # the curated airport demo fleet
                else:
                    self._seed_profile_pods(conn)
            conn.commit()

            rows = conn.execute("SELECT * FROM pods ORDER BY pod_id").fetchall()
            cols = [d[0] for d in conn.execute("SELECT * FROM pods LIMIT 1").description]
            for row in rows:
                rec = dict(zip(cols, row))
                rec["safety_lock"] = bool(rec["safety_lock"])
                if not rec["safety_lock"]:
                    rec["bypass_until"] = time.monotonic() + BYPASS_MAX_S   # a restart does not make a bypass permanent
                saved = rec.pop("controls_json", None)
                stay = None
                if saved:
                    try:
                        loaded = json.loads(saved)
                        stay = loaded.pop("_stay", None)
                        rec["controls"] = {**self._default_controls(), **loaded}
                    except (TypeError, ValueError):
                        pass
                pid = rec["pod_id"]
                self.pods[pid] = rec
                self.histories[pid] = deque(maxlen=48)
                self._init_pod_tracker(pid, rec)
                self._adapt_seed_to_profile(rec)
                self._arm_wake(rec)
                if rec["status"] == "occupied" and stay:
                    self._resume_stay(rec, pid, stay)
                    if (rec.get("door_close_at") is None and not rec.get("welcome_done")
                            and rec.get("wake_phase") in ASLEEP_PHASES and rec["controls"].get("door") == "open"):
                        # saved before door_close_in_s was persisted: the check-in door never closed
                        rec["door_close_at"] = self.ops_clock_s
                if rec["status"] == "occupied" and "controls" not in rec:
                    self._restore_sleep_cabin(rec)
                elif rec["status"] == "cleaning" and "controls" not in rec:
                    # waiting for housekeeping -> door open + full light; mid-UV-C -> door stays closed
                    c = self._default_controls()
                    if rec["uvc_progress"] == 0:
                        c.update({"door": "open", "warm": True, "brightness": 100})
                    rec["controls"] = c

            ev_rows = conn.execute(
                "SELECT ts, pod_id, level, message FROM audit_events ORDER BY id DESC LIMIT 40"
            ).fetchall()
            for ts, pid, lvl, msg in reversed(ev_rows):
                self.audit_log.appendleft({"time": ts, "pod_id": pid, "level": lvl, "message": msg})

            # What ZSIE learned before the restart: temperature statistics + real readings, then the surveys
            row = conn.execute("SELECT state_json FROM zsie_state WHERE id = 1").fetchone()
            if row:
                try:
                    self.zsie.load_state(json.loads(row[0]))
                except ValueError as exc:
                    print(f"[zsie] saved learning unreadable, starting fresh: {exc!r}", file=sys.stderr)
            for avg_t, q_sleep, q_ref, q_temp, q_kss in reversed(conn.execute(
                    "SELECT avg_temp_c, q_sleep, q_refreshed, q_temp, q_kss FROM sleep_sessions "
                    "WHERE COALESCE(q_sleep, q_refreshed, q_temp, q_kss) IS NOT NULL AND simulated = 0 "
                    "ORDER BY id DESC LIMIT ?", (self.zsie.surveys.maxlen,)).fetchall()):
                answers = {k: v for k, v in (("q_sleep", q_sleep), ("q_refreshed", q_ref),
                                             ("q_temp", q_temp), ("q_kss", q_kss)) if v is not None}
                self.zsie.add_survey(avg_t, answers)

        if not self.audit_log:
            self._record_event("SYSTEM", "INFO", f"เริ่มระบบ {self.P['console_title']} · {self.P['label']} · {len(self.pods)} ตู้")

    _INSERT_POD = ("INSERT OR IGNORE INTO pods (pod_id, airport_code, airport_name, zone, status, sim_profile, guest_name,"
                   " flight_no, boarding_time, mins_to_boarding, safety_lock, head_deg, knee_deg, target_head_deg,"
                   " target_knee_deg, uvc_progress, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")

    def _clock_in(self, ops_minutes: float) -> str:
        """Site wall-clock HH:MM when `ops_minutes` of the (scaled) ops clock will have passed."""
        return time.strftime("%H:%M", _lt(time.time() + ops_minutes * 60 / self.time_scale))

    def _seed_empty_pods(self, conn: sqlite3.Connection):
        """Real site (--no-demo): every pod ready and empty; nobody is invented."""
        for site in self.sites:
            for idx in range(1, site["count"] + 1):
                conn.execute(self._INSERT_POD, (f"{site['code']}-{idx:02d}", site["code"], site["name"], site["zone"],
                                                "available", "zero_g_onset", None, None, None, None, 1,
                                                0.0, 0.0, 0.0, 0.0, 100, "พร้อมใช้งาน"))

    def _seed_profile_pods(self, conn: sqlite3.Connection):
        """Seed a non-airport profile with its own sites (floors / posts / rooms) and people."""
        rng = random.Random(f"{self.P['id']}-20261205")
        seed, ses = self.P["seed"], self.P["session"]
        people = seed.get("people") or ["ผู้ใช้"]
        first = True
        for site in self.sites:
            for idx in range(1, site["count"] + 1):
                pid = f"{site['code']}-{idx:02d}"
                roll = rng.random()
                if first or roll < seed.get("occupancy", 0.5):   # at least one person resting, for the demo
                    st = "occupied"
                    prof = rng.choice(["light_sleep", "deep_sleep", "zero_g_onset"])
                    gname = rng.choice(people)
                    mins = rng.randint(120, 420) if ses["kind"] == "alarm" else rng.randint(4, ses["default_minutes"])
                    flt = rng.choice(seed["flights"]) if seed.get("flights") else ses["tag"]
                    if ses["kind"] == "flight":
                        mins = rng.randint(35, 240)
                    btime = self._clock_in(mins)
                    hd, kn = (6.0, 10.0) if prof == "zero_g_onset" else (0.0, 0.0)
                    uvc, note = 0, ""
                elif roll < 0.9 or self.P["turnover"] == "none":
                    st, prof, gname, flt, btime, mins = "available", "zero_g_onset", None, None, None, None
                    hd, kn, uvc, note = 0.0, 0.0, 100, "พร้อมใช้งาน"
                else:
                    st, prof, gname, flt, btime, mins = "cleaning", "zero_g_onset", None, None, None, None
                    hd, kn, uvc, note = 0.0, 0.0, 40, "กำลังอบ UV-C"
                first = False
                conn.execute(
                    self._INSERT_POD,
                    (pid, site["code"], site["name"], site["zone"], st, prof,
                     gname, flt, btime, mins, 1, hd, kn, hd, kn, uvc, note),
                )

    def _seed_100_pods(self, conn: sqlite3.Connection):
        rng = random.Random(20261205)
        # Curated alert pods so admins immediately have realistic incidents to manage
        curated_alerts = {
            "BKK-04": ("occupied", "snore_distress", "คุณกิตติพงศ์ ว.", "TG910", "01:40", 95, 10.0, 4.0),
            "BKK-12": ("occupied", "boarding_wake", "Ms. Sarah Jenkins", "SQ705", "11:45", 18, 20.0, 8.0),
            "DMK-03": ("occupied", "off_wrist_fault", "Mr. Kenji Sato", "FD3021", "12:30", 65, 6.0, 10.0),
            "HKT-02": ("occupied", "snore_distress", "Mr. Lukas Weber", "EK385", "13:10", 110, 10.0, 4.0),
            "CNX-05": ("occupied", "boarding_wake", "คุณพิมพ์ชนก อ.", "VZ108", "11:40", 14, 20.0, 8.0),
        }

        for ap in self.sites:   # the profile's own airport sites (Thai fleet by default)
            code = ap["code"]
            for idx in range(1, ap["count"] + 1):
                pid = f"{code}-{idx:02d}"
                if pid in curated_alerts:
                    st, prof, gname, flt, _, mins_b, hd, kn = curated_alerts[pid]
                    btime = self._clock_in(mins_b)
                    uvc = 0
                    note = "ต้องติดตามโดยเจ้าหน้าที่กะปัจจุบัน"
                else:
                    roll = rng.random()
                    if roll < 0.62:
                        st = "occupied"
                        prof = rng.choices(
                            ["deep_sleep", "light_sleep", "zero_g_onset"],
                            weights=[0.38, 0.42, 0.20],
                        )[0]
                        gname = rng.choice(SAMPLE_GUESTS)
                        flt, _, _ = rng.choice(SAMPLE_FLIGHTS)
                        mins_b = rng.randint(35, 240)
                        btime = self._clock_in(mins_b)
                        hd, kn = (6.0, 10.0) if prof == "zero_g_onset" else (0.0, 0.0)
                        uvc = 0
                        note = ""
                    elif roll < 0.85:
                        st = "available"
                        prof = "zero_g_onset"
                        gname, flt, btime, mins_b = None, None, None, None
                        hd, kn, uvc = 0.0, 0.0, 100
                        note = "อบฆ่าเชื้อ UV-C ผ่านแล้ว พร้อม Check-in"
                    elif roll < 0.96:
                        st = "cleaning"
                        prof = "zero_g_onset"
                        gname, flt, btime, mins_b = None, None, None, None
                        hd, kn = 0.0, 0.0
                        uvc = rng.choice([0, 35, 70])
                        note = "กำลังอบ UV-C อัตโนมัติ" if uvc > 0 else "รอแม่บ้านเปลี่ยนชุดเครื่องนอน"
                    else:
                        st = "maintenance"
                        prof = "zero_g_onset"
                        gname, flt, btime, mins_b = None, None, None, None
                        hd, kn, uvc = 0.0, 0.0, 0
                        note = "ตรวจเช็กลิมิตสวิตช์มอเตอร์ตามรอบปกติ"

                conn.execute(
                    self._INSERT_POD,
                    (
                        pid, code, ap["name"], ap["zone"], st, prof,
                        gname, flt, btime, mins_b, 1, hd, kn, hd, kn, uvc, note,
                    ),
                )

    def _init_pod_tracker(self, pid: str, rec: dict):
        tracker = SleepVitalsTracker(calibration_size=8, cooldown_s=1200.0)
        base_hr = 64 + (hash(pid) % 5)
        for offset in (0, -1, 1, 0, -1, 1, 0, 0):
            pkt = build_hr_packet(base_hr + offset, rr_ms_list=[920, 930], sensor_contact=True)
            tracker.observe(parse_heart_rate_measurement(pkt), now=1.0)
        self.trackers[pid] = tracker
        rec["vitals"] = {
            "bpm": base_hr if rec["status"] == "occupied" else 0,
            "baseline_bpm": float(base_hr),
            "z_mad": 0.0,
            "rmssd_ms": 34.0,
            "spo2": 98,
            "resp_rpm": 14.0,
            "snore_db": 28,
            "sensor_contact": True,
            "sleep_state": "ready",
            "advisory": "STANDBY",
            "alert_level": "none",
            "alert_reason": "",
        }

    def _pod_row(self, rec: dict) -> tuple:
        return (
            rec["status"], rec["sim_profile"], rec["guest_name"], rec["flight_no"],
            rec["boarding_time"], rec["mins_to_boarding"], 1 if rec["safety_lock"] else 0,
            rec["head_deg"], rec["knee_deg"], rec["target_head_deg"],
            rec["target_knee_deg"], rec["uvc_progress"], rec["note"],
            json.dumps({**{k: v for k, v in rec["controls"].items() if not k.endswith("_until")},
                        "_stay": self._stay_state(rec)})
            if rec.get("controls") else None,
            rec["pod_id"],
        )

    def _persist_pods(self, recs: list[dict]):
        """One connection and one transaction for any number of pods."""
        if not recs:
            return
        with self._connect_db() as conn:
            conn.executemany(
                """
                UPDATE pods SET
                    status=?, sim_profile=?, guest_name=?, flight_no=?, boarding_time=?,
                    mins_to_boarding=?, safety_lock=?, head_deg=?, knee_deg=?,
                    target_head_deg=?, target_knee_deg=?, uvc_progress=?, note=?, controls_json=?
                WHERE pod_id=?
                """,
                [self._pod_row(r) for r in recs],
            )
            conn.commit()

    def _persist_pod(self, rec: dict):
        if self._batch is not None:     # inside step_fleet: saved once, with every other pod, at the end of the tick
            self._batch.add(rec["pod_id"])
            return
        self._persist_pods([rec])

    def _record_event(self, pod_id: str, level: str, message: str, private: str | None = None):
        """`private`: the same event without health details, logged instead where privacy.show_health is off."""
        if private is not None and not self.P["privacy"]["show_health"]:
            message = private
        ts = time.strftime("%H:%M:%S", _lt())
        self.audit_log.appendleft({"time": ts, "pod_id": pod_id, "level": level, "message": message})
        try:
            with self._connect_db() as conn:
                conn.execute(
                    "INSERT INTO audit_events (ts, pod_id, level, message) VALUES (?,?,?,?)",
                    (ts, pod_id, level, message),
                )
                conn.commit()
        except Exception as exc:   # the in-memory log still has it; say why the DB copy is missing
            print(f"[audit] DB write failed for {pod_id}: {exc!r}", file=sys.stderr)

    def step_fleet(self, dt_s: float = 1.0):
        with self.lock:
            self._batch = set()
            try:
                self._step_fleet_locked(dt_s)
            finally:
                batch, self._batch = self._batch, None
                self._persist_pods([self.pods[pid] for pid in sorted(batch)])
                if time.monotonic() - self._zsie_saved >= ZSIE_SAVE_EVERY_S:
                    self.save_learning()

    def save_learning(self):
        """Write what ZSIE has learned, so a restart does not forget it (at most ZSIE_SAVE_EVERY_S is lost)."""
        self._zsie_saved = time.monotonic()
        try:
            state = json.dumps(self.zsie.export_state(), separators=(",", ":"))
            with self._connect_db() as conn:
                conn.execute("INSERT INTO zsie_state (id, state_json, saved_ts) VALUES (1, ?, ?) "
                             "ON CONFLICT(id) DO UPDATE SET state_json = excluded.state_json, saved_ts = excluded.saved_ts",
                             (state, time.strftime("%Y-%m-%d %H:%M:%S", _lt())))
                conn.commit()
        except Exception as exc:   # learning stays in memory; the next save retries
            print(f"[zsie] saving learning failed: {exc!r}", file=sys.stderr)

    def _step_fleet_locked(self, dt_s: float):
        """Caller holds self.lock; step_fleet saves every pod this tick touched in one transaction."""
        self.ops_clock_s += dt_s * self.time_scale
        slew = 4.0 * dt_s

        for pid, rec in self.pods.items():
            if not rec["safety_lock"] and time.monotonic() >= rec.get("bypass_until", float("inf")):
                rec["safety_lock"] = True
                rec.pop("bypass_until", None)
                self._persist_pod(rec)
                self._record_event(pid, "SAFETY", f"ตู้ {pid}: Safety Interlock กลับเป็น ON อัตโนมัติ (bypass ครบ {BYPASS_MAX_S // 60} นาที)")
            st = rec["status"]
            if st != "occupied":
                self.latent_engines.pop(pid, None)  # next guest starts from a fresh latent state
            if st == "occupied" and not self.demo and not rec.get("zeep_override"):
                # Live site, no app packet yet this stay: nothing was measured, so nothing is shown (never a
                # simulated sleeper). No contact = the bed does not move; no stage = smart wake waits for force_min.
                self._wake_tick(pid, rec, None, False)
                lost = time.monotonic() - rec.setdefault("checkin_mono", time.monotonic()) >= ZEEP_FEED_STALE_S
                cause, alert_level = (classify_alert(feed_stale=True, contact=False, spo2=0, bpm=0, wake_escalate=False,
                                                     kss=None, wake_phase=None, snoring=False, co2_ppm=0)
                                      if lost else ("none", "none"))
                if lost:
                    rec["target_head_deg"] = rec["head_deg"]
                    rec["target_knee_deg"] = rec["knee_deg"]
                rec["vitals"] = {
                    **{k: None for k in ("bpm", "baseline_bpm", "z_mad", "rmssd_ms", "spo2", "resp_rpm", "snore_db",
                                         "noise_dba", "temp_c", "humidity_rh", "co2_ppm", "light_lux", "apnea_events",
                                         "sleep_score", "stage_code", "stages_pct", "latent")},
                    "vent_stage": 0, "source_tag": "ZEEP_WAITING", "sensor_contact": False,
                    "sleep_state": "รอข้อมูลจากแอป zeep", "advisory": "รอข้อมูลจากแอป zeep · ยังไม่มีค่าที่วัดได้",
                    "alert_level": alert_level, "alert_cause": cause,
                    "alert_reason": (f"ไม่ได้รับข้อมูลจากแอป zeep เกิน {ZEEP_FEED_STALE_S:.0f} วินาที (LOCK_HOLD)"
                                     if lost else ""),
                    "pod_light": "#A1A1AA",
                }
                rec["awake_run_s"] = 0.0
                self.zsie.observe(pid, rec["vitals"], True)
            elif st == "occupied":
                prof_key = rec["sim_profile"]
                prof = POD_PROFILES.get(prof_key, POD_PROFILES["light_sleep"])
                zeep_ov = rec.get("zeep_override")
                tracker = self.trackers[pid]

                feed_stale = bool(zeep_ov) and time.monotonic() - zeep_ov.get("ts_mono", 0) >= ZEEP_FEED_STALE_S
                if zeep_ov:
                    contact = bool(zeep_ov.get("contact", True)) and not feed_stale
                    bpm_in = int(zeep_ov.get("bpm", 67))
                    pkt = build_hr_packet(bpm_in if contact else 0, rr_ms_list=[895, 905] if contact else [], sensor_contact=contact)
                    spo2 = int(zeep_ov.get("spo2", 98)) if contact else 0
                    resp_rpm = round(float(zeep_ov.get("resp_rpm", 14.2)), 1)
                    snore = None if zeep_ov.get("snore_db") is None else round(float(zeep_ov["snore_db"]), 1)
                    noise = round(float(zeep_ov.get("noise_dba", 38.5)), 1)
                    temp_c = round(float(zeep_ov.get("temp_c", 24.9)), 1)
                    humidity_rh = int(zeep_ov.get("humidity_rh", 60))
                    co2_ppm = int(zeep_ov.get("co2_ppm", 939))
                    light_lux = round(float(zeep_ov.get("light_lux", 1.3)), 1)
                    apnea_events = int(zeep_ov.get("apnea_events", 0))
                    sleep_score = None if zeep_ov.get("sleep_score") is None else int(zeep_ov["sleep_score"])
                    stage_code = str(zeep_ov.get("stage_code", "N1"))
                    stages_pct = dict(zeep_ov.get("stages_pct") or prof["stages_pct"])
                    source_tag = ("ZEEP_STALE" if feed_stale else
                                  "ZEEP_SIM" if zeep_ov.get("simulated") else "ZEEP_LIVE")
                else:
                    contact = prof["contact"]
                    if contact:
                        bpm_in = prof["bpm"] + random.randint(-prof["jitter"], prof["jitter"])
                        rr1 = prof["rr"] + random.randint(-14, 14)
                        rr2 = prof["rr"] + random.randint(-14, 14)
                        pkt = build_hr_packet(bpm_in, rr_ms_list=[rr1, rr2], sensor_contact=True)
                        spo2 = prof["spo2"]
                        snore = round(max(26.0, prof["snore"] + random.uniform(-1.2, 1.2)), 1)
                    else:
                        bpm_in = 0
                        pkt = build_hr_packet(0, rr_ms_list=[], sensor_contact=False)
                        spo2 = 0
                        snore = prof["snore"]
                    resp_rpm = prof["resp"]
                    ctl = self._controls(rec)
                    t_state = rec.get("temp_state", prof["temp_c"])
                    t_goal = float(ctl["ac_temp"]) if ctl["ac"] else prof["temp_c"]
                    t_state += (t_goal - t_state) * min(1.0, dt_s / SIM_AC_TAU_S)
                    rec["temp_state"] = t_state
                    temp_c = round(t_state + random.uniform(-0.1, 0.1), 1)
                    humidity_rh = prof["humidity_rh"]
                    co2_ppm = prof["co2_ppm"] + random.randint(-12, 12)
                    light_lux = prof["light_lux"]
                    if ctl["warm"]:
                        light_lux = round(max(light_lux, 1.0 + 1.85 * ctl["brightness"]), 1)
                    apnea_events = prof["apnea_events"]
                    sleep_score = prof["sleep_score"]
                    if sleep_score:
                        sleep_score = max(0, round(sleep_score - SIM_COMFORT_PENALTY * abs(temp_c - SIM_COMFORT_C)))
                    stage_code = prof["stage_code"]
                    stages_pct = prof["stages_pct"]
                    noise = None
                    source_tag = "POD_SIM"

                # Fresh-air ventilation stage from CO2 and cabin temperature (fixed thresholds, no model)
                if co2_ppm >= 1100 or temp_c >= 26.0:
                    vent_stage = 2  # High-flow fresh air purge
                elif co2_ppm >= 900 or temp_c >= 24.8:
                    vent_stage = 1  # Gentle laminar fresh air intake (matches zeep 939 ppm & 24.9C!)
                else:
                    vent_stage = 0  # Whisper baseline circulation

                decision = tracker.observe(parse_heart_rate_measurement(pkt), now=self.ops_clock_s)
                self._wake_tick(pid, rec, stage_code, contact)
                alert_reason = ""
                left = rec.get("mins_to_boarding")
                phase = rec.get("wake_phase")
                snoring = (apnea_events >= SNORE_APNEA_EVENTS or (snore is not None and snore >= SNORE_DB)
                           or prof_key == "snore_distress")
                if not snoring:
                    rec["bed_defer_since"] = None

                cause, alert_level = classify_alert(
                    feed_stale=feed_stale, contact=contact, spo2=spo2, bpm=bpm_in,
                    wake_escalate=bool(rec.get("wake_escalate")), kss=rec.get("kss"),
                    wake_phase=phase, snoring=snoring, co2_ppm=co2_ppm)
                if cause in ("feed_lost", "no_contact"):
                    alert_reason = (f"ไม่ได้รับข้อมูลจากแอป zeep เกิน {ZEEP_FEED_STALE_S:.0f} วินาที (LOCK_HOLD)"
                                    if cause == "feed_lost" else "สัญญาณสายรัดข้อมือขาด (LOCK_HOLD)")
                    rec["target_head_deg"] = rec["head_deg"]
                    rec["target_knee_deg"] = rec["knee_deg"]
                elif cause in ("spo2_critical", "spo2_low"):
                    alert_reason = f"ออกซิเจนในเลือดต่ำ SpO2 {spo2}% · ให้เจ้าหน้าที่ตรวจดูทันที"
                elif cause == "hr_abnormal":
                    alert_reason = f"ชีพจรผิดปกติ {bpm_in} bpm · ให้เจ้าหน้าที่ตรวจดูทันที"
                elif cause == "wake_escalate":
                    to = self.P["wake"]["escalate_to"]
                    ot = rec.get("overtime_min", 0)
                    alert_reason = (f"{self.P['session']['overtime_word']}มาแล้ว {ot} นาที แต่ยังอยู่ในตู้ · แจ้ง{to}" if ot > 0
                                    else f"เหลือ {left} นาทีถึง{self._deadline(rec)} แต่ยังอยู่ในตู้ · แจ้ง{to}")
                elif cause == "sleepy":
                    alert_reason = f"ประเมินความง่วง KSS {rec['kss']}/9 · ยังไม่พร้อม · ให้{self.P['wake']['escalate_to']}พิจารณาก่อน{self.P['session']['deadline_word']}"
                elif cause == "wake_window":
                    if phase == "window":
                        alert_reason = (f"{self._deadline(rec)} อีก {left} นาที · รอปลุกช่วงหลับตื้น"
                                        + (f" (ตอนนี้ {stage_code})" if self.P["privacy"]["show_health"] else ""))
                    elif phase == "waking":
                        alert_reason = f"กำลังปลุก · {self._deadline(rec)} อีก {left} นาที · ไฟ {self._controls(rec)['brightness']}%"
                    else:
                        alert_reason = (f"ตื่นแล้ว · {self._deadline(rec)} อีก {left} นาที" if (left or 0) > 0
                                        else "ตื่นแล้ว · ครบเวลาแล้ว")
                elif cause == "snoring":
                    alert_reason = self._sleep_bed_adjust(pid, rec, stage_code, apnea_events, snore)
                elif cause == "co2":
                    alert_reason = f"CO2 สะสม {co2_ppm} ppm · เร่งพัดลมเติมอากาศระดับ 2"
                # A higher alert (low SpO2, abnormal pulse) names the cause, but the snoring bed rule still runs:
                # apnoea with a desaturation is the case that needs the head raised most. Not without the strap
                # or a feed (the bed is frozen), and not in the wake sequence (the wake ramp owns the bed).
                if snoring and cause not in ("snoring", "feed_lost", "no_contact") and phase not in WAKE_PHASES:
                    self._sleep_bed_adjust(pid, rec, stage_code, apnea_events, snore)

                rec["vitals"] = {
                    "bpm": decision["bpm"],
                    "baseline_bpm": decision["baseline_bpm"],
                    "z_mad": decision["deviation_score"],
                    "rmssd_ms": decision["rmssd_ms"],
                    "spo2": spo2,
                    "resp_rpm": resp_rpm,
                    "snore_db": snore,
                    "noise_dba": noise,   # ambient room noise (feeds the latent noise axis), not snoring
                    "temp_c": temp_c,
                    "humidity_rh": humidity_rh,
                    "co2_ppm": co2_ppm,
                    "light_lux": light_lux,
                    "apnea_events": apnea_events,
                    "sleep_score": sleep_score,
                    "stage_code": stage_code,
                    "stages_pct": stages_pct,
                    "vent_stage": vent_stage,
                    "source_tag": source_tag,
                    "sensor_contact": contact,
                    "sleep_state": decision["state"],
                    "advisory": decision["bed_advisory"],
                    "alert_level": alert_level,
                    "alert_cause": cause,
                    "alert_reason": alert_reason,
                    "pod_light": prof["light"],
                }
                # Latent-to-latent (advisory only): sleep_latent.py. Reads the vitals above, never alerts.
                eng = self.latent_engines.get(pid)
                if eng is None:
                    eng = self.latent_engines[pid] = sleep_latent.SleepLatentEngine(memory=self.latent_memory)
                lat_in = rec["vitals"] if snore is not None else {**rec["vitals"], "snore_db": LATENT_SNORE_NEUTRAL_DB}
                lat = eng.observe(lat_in, dt_s * self.time_scale)
                rec["vitals"]["latent"] = {
                    "label": lat["label"], "action": lat["action"], "nearest": lat["nearest_label"],
                    "distance": lat["distance"], "margin": lat["margin"], "trend": lat.get("trend"),
                    "quality": lat["quality"], "state": [round(v, 3) for v in eng.state],
                }
                if phase in ("winddown", "sleep") and rec.get("welcome_done") and contact and stage_code == "Wake":
                    rec["awake_run_s"] = rec.get("awake_run_s", 0.0) + dt_s * self.time_scale
                else:
                    rec["awake_run_s"] = 0.0
                if rec["awake_run_s"] >= INSOMNIA_AWAKE_S:
                    rec["awake_run_s"] = 0.0
                    self._start_coach(rec, pid, trigger="auto")
                if rec.get("welcome_done") and phase in ASLEEP_PHASES and contact:
                    if rec.get("night") is None:
                        rec["night"] = sleep_report.new_night()
                    sleep_report.tick(rec["night"], dt_s * self.time_scale, stage_code, snore, spo2, apnea_events)
                self.histories[pid].append(
                    {
                        "bpm": decision["bpm"] if contact else None,
                        "baseline": decision["baseline_bpm"],
                        "head_deg": round(rec["head_deg"], 1),
                        "co2_ppm": co2_ppm,
                    }
                )
                self.zsie.observe(pid, rec["vitals"], True)
                sess = self._session(rec)
                sess["n"] += 1
                sess["temp_sum"] += temp_c
                sess["co2_sum"] += co2_ppm
                if sleep_score:
                    sess["score_n"] += 1
                    sess["score_sum"] += sleep_score
                tag = rec["vitals"].get("source_tag")
                if tag == "ZEEP_LIVE":
                    sess["live_n"] += 1
                elif tag == "ZEEP_SIM":
                    sess["scripted"] = True
                auto_act = self.zsie.due_auto_action(pid, rec, rec["vitals"], self._controls(rec))
                if auto_act:
                    self._execute_ai(rec, pid, auto_act, auto=True)
            elif st == "cleaning":
                if self.P["turnover"] == "self_clean":
                    # nobody marks a self-clean pod ready: a pod seeded / restored mid-turnover must finish by itself
                    if rec["uvc_progress"] == 0 and rec.get("auto_uvc_at") is None:
                        rec["auto_uvc_at"] = self.ops_clock_s + 30
                    elif rec["uvc_progress"] >= 100:
                        rec["status"], rec["note"] = "available", "อบ UV-C ครบ · พร้อมใช้งาน"
                        self._persist_pod(rec)
                if rec.get("auto_uvc_at") is not None and self.ops_clock_s >= rec["auto_uvc_at"]:
                    ok, msg = self._start_uvc(rec, pid, "อัตโนมัติ")
                    if not ok:                                      # try again once nobody can be inside
                        rec["auto_uvc_at"] = self.ops_clock_s + 30
                        if rec["note"] != msg:
                            rec["note"] = msg
                            self._persist_pod(rec)
                            self._record_event(pid, "SAFETY_BLOCK", msg)
                uv_door_open = self._controls(rec)["door"] != "closed"
                if 0 < rec["uvc_progress"] < 100 and uv_door_open:
                    rec["note"] = "UV-C หยุดชั่วคราว: ประตูเปิด (interlock) · ปิดประตูเพื่ออบต่อ"
                elif 0 < rec["uvc_progress"] < 100:
                    rec["uvc_progress"] = min(100, rec["uvc_progress"] + 4)
                    rec["note"] = f"กำลังอบ UV-C {rec['uvc_progress']}% · ประตูปิด"
                    if rec["uvc_progress"] == 100:
                        rec["note"] = "อบฆ่าเชื้อ UV-C ครบ 100% รอตรวจรับเปิดขาย"
                        if self.P["turnover"] == "self_clean":
                            rec["status"] = "available"
                            rec["note"] = "อบ UV-C ครบ · พร้อมใช้งาน"
                            self._persist_pod(rec)
                rec["vitals"] = {
                    "bpm": 0, "baseline_bpm": None, "z_mad": None, "rmssd_ms": None,
                    "spo2": 0, "resp_rpm": 0.0, "snore_db": 28.0,
                    "temp_c": 23.5, "humidity_rh": 52, "co2_ppm": 460, "light_lux": 65.0,
                    "apnea_events": 0, "sleep_score": 0, "stage_code": "—", "stages_pct": None,
                    "vent_stage": 2, "source_tag": "POD_ENV", "sensor_contact": False,
                    "sleep_state": f"UV-C {rec['uvc_progress']}%" if rec["uvc_progress"] > 0 else "รอแม่บ้าน",
                    "advisory": "SANITIZING", "alert_level": "none", "alert_reason": "",
                    "pod_light": "#A1A1AA",
                }
            elif st == "available":
                rec["vitals"] = {
                    "bpm": 0, "baseline_bpm": None, "z_mad": None, "rmssd_ms": None,
                    "spo2": 0, "resp_rpm": 0.0, "snore_db": 26.0,
                    "temp_c": 23.6, "humidity_rh": 53, "co2_ppm": 435, "light_lux": 38.0,
                    "apnea_events": 0, "sleep_score": 0, "stage_code": "—", "stages_pct": None,
                    "vent_stage": 0, "source_tag": "POD_ENV", "sensor_contact": False,
                    "sleep_state": "พร้อมใช้งาน", "advisory": "READY_FLAT",
                    "alert_level": "none", "alert_reason": "", "pod_light": "#4D9A6A",
                }
            else:  # maintenance
                rec["vitals"] = {
                    "bpm": 0, "baseline_bpm": None, "z_mad": None, "rmssd_ms": None,
                    "spo2": 0, "resp_rpm": 0.0, "snore_db": 26.0,
                    "temp_c": 24.5, "humidity_rh": 56, "co2_ppm": 445, "light_lux": 80.0,
                    "apnea_events": 0, "sleep_score": 0, "stage_code": "—", "stages_pct": None,
                    "vent_stage": 0, "source_tag": "POD_ENV", "sensor_contact": False,
                    "sleep_state": "ปิดซ่อมบำรุง", "advisory": "MAINTENANCE_LOCK",
                    "alert_level": "maintenance", "alert_reason": rec["note"] or "ปิดซ่อมบำรุง",
                    "pod_light": "#52525B",
                }

            # An empty, ready pod should not stand with its door open (home after waking, after inspection)
            if st == "available":
                cz = self._controls(rec)
                if cz["door"] == "open":
                    if rec.get("idle_close_at") is None:
                        rec["idle_close_at"] = self.ops_clock_s + 60
                    elif self.ops_clock_s >= rec["idle_close_at"]:
                        cz["door"] = "closed"
                        rec["idle_close_at"] = None
                else:
                    rec["idle_close_at"] = None

            # Smooth actuator slewing on every pod
            pod_slew = (GENTLE_SLEW_DEG_S * dt_s if rec.get("wake_phase") in ("sleep", "window") or st != "occupied"
                        else slew)
            for curr_k, targ_k in (("head_deg", "target_head_deg"), ("knee_deg", "target_knee_deg")):
                diff = rec[targ_k] - rec[curr_k]
                if abs(diff) <= pod_slew:
                    rec[curr_k] = rec[targ_k]
                else:
                    rec[curr_k] = round(rec[curr_k] + math.copysign(pod_slew, diff), 2)

    # ---------------- Boarding countdown & automatic wake-up ----------------
    _STAY_KEYS = ("wake_phase", "wake_progress", "wake_ramp_min", "survey_pending", "survey_done", "welcome_done",
                  "treatment", "nap_minutes", "kss", "stay_id", "sim_guest", "ac_locked", "wake_from", "pair_token", "lang",
                  "night", "report", "coach_n")

    def _stay_state(self, rec: dict) -> dict | None:
        """What a restart needs to continue a stay: phase, timers (as ops seconds at `saved_wall`) and the
        stay's facts. `saved_wall` anchors them to the wall clock, so time the server was down still counts."""
        if rec.get("status") != "occupied":
            return None
        st = {k: rec.get(k) for k in self._STAY_KEYS}
        clk = self.ops_clock_s
        st["saved_wall"] = time.time()
        st["wake_elapsed_s"] = clk - rec["wake_t0"] if rec.get("wake_t0") is not None else None
        st["winddown_elapsed_s"] = clk - rec["winddown_t0"] if rec.get("winddown_t0") is not None else None
        st["left_s"] = rec["boarding_at_s"] - clk if rec.get("boarding_at_s") is not None else None
        st["door_close_in_s"] = rec["door_close_at"] - clk if rec.get("door_close_at") is not None else None
        st["coach_ago_s"] = time.monotonic() - rec["coach_last"] if rec.get("coach_last") is not None else None
        return st

    def _resume_stay(self, rec: dict, pid: str, st: dict):
        down_wall = max(0.0, time.time() - float(st.get("saved_wall") or time.time()))
        down_ops = down_wall * self.time_scale    # the deadline kept running while the server was off
        clk = self.ops_clock_s - down_ops
        for k in self._STAY_KEYS:
            if k in st:
                rec[k] = st[k]
        if st.get("coach_ago_s") is not None:    # coaching cooldown is wall time (monotonic restarts at boot)
            rec["coach_last"] = time.monotonic() - float(st["coach_ago_s"]) - down_wall
        if rec.get("sim_guest") is None:
            # seeded demo guests never had the flag; restoring None made sim_people treat them as real
            # guests who never leave, so every restart left the airport console a wall of red
            rec.pop("sim_guest", None)
        if isinstance(rec.get("wake_from"), list):
            rec["wake_from"] = tuple(rec["wake_from"])
        if st.get("left_s") is not None:                    # keeps overtime (negative) across the restart
            rec["boarding_at_s"] = clk + float(st["left_s"])
        if st.get("wake_elapsed_s") is not None:
            rec["wake_t0"] = clk - float(st["wake_elapsed_s"])
        if st.get("winddown_elapsed_s") is not None:
            rec["winddown_t0"] = clk - float(st["winddown_elapsed_s"])
        if st.get("door_close_in_s") is not None:
            rec["door_close_at"] = clk + float(st["door_close_in_s"])
        if rec.get("stay_id"):
            self._prepare_welcome(rec, pid)                 # the wake line is ready again (welcome already done)

    def _arm_wake(self, rec: dict, fresh: bool = False):
        m = rec.get("mins_to_boarding")
        occupied = rec.get("status") == "occupied" and m is not None
        rec["boarding_at_s"] = self.ops_clock_s + float(m) * 60.0 if occupied else None
        rec["wake_phase"] = ("winddown" if fresh else "sleep") if occupied else None
        rec["wake_t0"] = None
        rec["wake_progress"] = 0.0
        rec["survey_pending"] = False
        rec["survey_done"] = False
        rec["bed_defer_since"] = None
        rec["welcome_done"] = not fresh      # guests already asleep at server start are not re-welcomed
        if fresh:
            rec["announce_text"] = None
            rec["announce_state"] = None
            rec["ann"] = None

    # ---- deployment profile helpers
    def _is_flight(self) -> bool:
        return self.P["session"]["kind"] == "flight"

    def _deadline(self, rec: dict) -> str:
        word = self.P["session"]["deadline_word"]
        return f"{word} {rec.get('flight_no') or ''}".strip() if self._is_flight() else word

    def _adapt_seed_to_profile(self, rec: dict):
        """Non-flight profile: an occupied row that does not carry this profile's session tag (a stay restored
        from a database last run with another profile) becomes a session of this profile's default length."""
        ses = self.P["session"]
        if self._is_flight() or rec.get("status") != "occupied" or rec.get("flight_no") == ses["tag"]:
            return
        mins = 1 + sum(map(ord, rec["pod_id"])) % ses["default_minutes"]   # deterministic spread
        rec["flight_no"] = ses["tag"]
        rec["mins_to_boarding"] = mins
        rec["boarding_time"] = self._clock_in(mins)
        rec["note"] = f"พักงีบ {ses['default_minutes']} นาที"
        self._persist_pod(rec)

    # ---- airline-style welcome, played once per stay when the door first closes.
    # TTS takes ~1 min, so the audio is prepared at check-in (while the door is open for the guest)
    # and released the moment the door closes — or as soon as it finishes, if it is still rendering.
    # Both scripted announcements of a stay ("welcome" when the door first closes, "wake" when the wake ramp
    # completes) are rendered at check-in and released at their moment (or as soon as rendering finishes).
    def _prepare_welcome(self, rec: dict, pid: str):
        place = str(rec.get("airport_name") or rec.get("airport_code") or "").split(" (")[0]
        scripts = {
            "welcome": welcome_script(rec, self._controls(rec), place, self.P["wake"]["window_min"], self.P),
            "wake": wake_script(rec, self.P),
        }
        if self.P["session"]["kind"] in ("nap", "shift_nap", "appointment"):   # a wake before the end says so
            scripts["wake_early"] = wake_script(rec, self.P, early=True)
        lang = rec.get("lang") or self.P.get("lang", "th")
        for sc in scripts.values():   # speak and caption the guest's own language (Thai keeps its English line)
            if lang == "th" or not sc.get(lang):
                sc["zh"], sc["zh_tts"] = "", ""       # Thai, or no line in that language yet for this place
                if not self.P["voice"].get("english"):
                    sc["en"], sc["en_tts"] = "", ""   # Thai-only places stay Thai-only for Thai guests
            elif lang == "en":
                sc["en_tts"] = sc.get("en_tts") or sc["en"]
                sc["th"], sc["th_tts"], sc["zh"], sc["zh_tts"] = "", "", "", ""
            else:
                sc["zh_tts"] = sc.get("zh_tts") or sc["zh"]
                sc["th"], sc["th_tts"], sc["en"], sc["en_tts"] = "", "", "", ""
        rec["ann"] = {k: {"text": sc, "ok": None, "requested": False} for k, sc in scripts.items()}
        stay_id = rec.get("stay_id") or "x"
        for old in ANNOUNCE_DIR.glob(f"{pid}_*.mp3"):   # previous stays' audio is nobody's any more
            if stay_id not in old.name:
                _rm(old)
        rec["announce_kind"] = "welcome"
        rec["announce_text"] = scripts["welcome"]
        rec["announce_state"] = "generating"
        if rec.get("sim_guest"):
            for a in rec["ann"].values():
                a["ok"], a["silent"] = False, True   # captions only
            return
        def _work(kind: str, sc: dict):
            ok = synthesize(sc, ANNOUNCE_DIR / f"{pid}_{stay_id}_{kind}.mp3")
            with self.lock:
                if rec.get("stay_id") != stay_id or not rec.get("ann"):
                    return   # the guest already left; this audio belongs to nobody
                a = rec["ann"][kind]
                a["ok"] = ok
                if a["requested"]:
                    self._release_announcement(rec, pid, kind)

        for kind, sc in scripts.items():
            threading.Thread(target=_work, args=(kind, sc), daemon=True).start()

    def _release_announcement(self, rec: dict, pid: str, kind: str):
        a = (rec.get("ann") or {}).get(kind)
        if not a:
            return
        a["requested"] = True
        rec["announce_kind"] = kind
        rec["announce_text"] = a["text"]
        if a["ok"] is None:
            rec["announce_state"] = "generating"   # released by _prepare_welcome when rendering finishes
            return
        rec["announce_state"] = "ready" if a["ok"] else ("text" if a.get("silent") else "text_only")
        if a["ok"]:
            rec["announce_ver"] = int(rec.get("announce_ver") or 0) + 1
        elif not a.get("silent"):
            self._record_event(pid, "ANNOUNCE", f"ตู้ {pid}: สร้างเสียงประกาศไม่สำเร็จ (TTS ต้องต่ออินเทอร์เน็ต) · แสดงเป็นข้อความแทน")

    def _announce_welcome(self, rec: dict, pid: str):
        if rec.get("welcome_done") or rec.get("status") != "occupied" or rec.get("wake_phase") != "winddown":
            return
        rec["welcome_done"] = True
        if not rec.get("ann"):
            self._prepare_welcome(rec, pid)
        self._record_event(pid, "ANNOUNCE", f"ตู้ {pid}: ประตูปิด · ประกาศต้อนรับและแนะนำการใช้งาน")
        self._release_announcement(rec, pid, "welcome")

    # ---------------- Post-sleep report (sleep_report.py) ----------------
    def _finish_report(self, rec: dict, pid: str):
        """Caller holds self.lock: at the end of the wake ramp, turn tonight's numbers into the report."""
        r = sleep_report.build(rec.get("night"))
        rec["report"] = r
        if not r:
            return
        o = "-" if r["onset_min"] is None else r["onset_min"]
        self._record_event(pid, "REPORT", f"ตู้ {pid}: รายงานการนอน หลับ {r['sleep_min']} นาที · กว่าจะหลับ {o} นาที · "
                                          f"ตื่น {r['awakenings']} ครั้ง · ประสิทธิภาพ {r['efficiency_pct']}% · กรน {r['snore_min']} นาที",
                           private=f"ตู้ {pid}: ส่งรายงานการนอนให้ผู้ใช้ทางแอปแล้ว")
        if r["screen_concern"] and self.P["privacy"]["show_health"]:   # the person still gets it in their report
            screen_text = getattr(sleep_report, "screen_text", None)
            why = screen_text(r, "th") if screen_text else ""
            self._record_event(pid, "REPORT", f"ตู้ {pid}: {why or 'รายงานการนอนพบสิ่งที่ควรปรึกษาแพทย์เรื่องตรวจการนอน'}")
        if self.P["voice"]["style"] in ("airline", "spa", "home"):   # shared nap rooms: report on screen/app only
            threading.Timer(getattr(self, 'report_delay_s', REPORT_DELAY_S), self._speak_report, args=(pid, rec.get("stay_id"))).start()

    def _speak_report(self, pid: str, stay_id):
        with self.lock:
            rec = self.pods.get(pid)
            if not rec or rec.get("stay_id") != stay_id or not rec.get("report"):
                return
            lang = sleep_coach.norm_lang(rec.get("lang") or self.P.get("lang", "th"))
            text = sleep_report.spoken(rec["report"], lang)
        script = {"th": "", "en": "", "zh": ""}
        script[lang] = text
        out = ANNOUNCE_DIR / f"{pid}_{stay_id}_report.mp3"
        ok = synthesize(script, out)
        with self.lock:
            rec = self.pods.get(pid)
            if not rec or rec.get("stay_id") != stay_id:
                _rm(out)
                return
            rec.setdefault("ann", {})["report"] = {"text": script, "ok": ok, "requested": False, "silent": False}
            self._release_announcement(rec, pid, "report")

    # ---------------- "What is the AI thinking" (ai_trace.py, staff only) ----------------
    def _trace_begin(self, pid: str, stay_id, msgs: list, lang: str, ctx: dict):
        with self.lock:
            self.ai_traces[pid] = {
                "pod_id": pid, "stay_id": stay_id, "model": self.ollama_model, "lang": lang,
                "started": time.strftime("%H:%M:%S", _lt()), "status": "writing", "reason": "",
                "content": "", "spoken": "", "tokens": [], "msgs": msgs,
                "ctx": {k: v for k, v in ctx.items() if isinstance(v, (int, float, str)) or v is None},
                "thinking": "", "think_status": None, "think_error": "",
            }

    def _trace_update(self, pid: str, stay_id, part: dict):
        with self.lock:
            t = self.ai_traces.get(pid)
            if t and t["stay_id"] == stay_id:
                t["content"], t["tokens"] = part["content"], list(part["tokens"])

    def _trace_end(self, pid: str, stay_id, status: str, reason: str, spoken: str):
        with self.lock:
            t = self.ai_traces.get(pid)
            if t and t["stay_id"] == stay_id:
                t.update({"status": status, "reason": reason, "spoken": spoken})

    def ai_trace_view(self, pid: str) -> dict:
        with self.lock:
            t = self.ai_traces.get(pid)
            rec = self.pods.get(pid)
            if not t or not rec or t["stay_id"] != rec.get("stay_id"):
                return {"pod_id": pid, "status": None}
            if not self.P["privacy"]["show_health"]:   # the trace is built from the sleeper's vitals
                return {"pod_id": pid, "status": None, "hidden": "privacy"}
            out = {k: v for k, v in t.items() if k != "msgs"}
            out["tokens"] = list(t["tokens"])
            out["summary"] = ai_trace.summary(t["tokens"])
            out["think_busy"] = self._think_busy
            return out

    def _start_think(self, pid: str) -> tuple[bool, str]:
        """Caller holds self.lock. Staff-only reasoning pass on the same prompt, after the spoken answer."""
        if not self.P["privacy"]["show_health"]:
            return False, "ไซต์นี้ซ่อนข้อมูลสุขภาพตามนโยบายความเป็นส่วนตัว · ดูความคิดของ AI ไม่ได้"
        t = self.ai_traces.get(pid)
        rec = self.pods.get(pid)
        if not t or not rec or t["stay_id"] != rec.get("stay_id"):
            return False, f"ตู้ {pid}: ยังไม่มีคำแนะนำจาก AI ในรอบนี้"
        if t["status"] == "writing":
            return False, f"ตู้ {pid}: รอให้ AI ตอบลูกค้าเสร็จก่อน แล้วค่อยดูความคิด"
        if self._think_busy:
            return False, "AI กำลังวิเคราะห์อีกตู้อยู่ · ลองใหม่อีกครู่"
        if not self.P["features"].get("ai", True):
            return False, "ไซต์นี้ปิดการใช้ AI"
        self._think_busy = True
        t.update({"thinking": "", "think_status": "thinking", "think_error": ""})
        threading.Thread(target=self._think_work, args=(pid, t["stay_id"], t["msgs"], t["lang"]), daemon=True).start()
        self._record_event(pid, "AI", f"ตู้ {pid}: เจ้าหน้าที่เปิดดูความคิดของ AI (รอบวิเคราะห์ ไม่พูดให้ลูกค้าฟัง)")
        return True, f"ตู้ {pid}: AI กำลังคิดให้ดู · ไม่มีเสียงออกในตู้"

    def _think_work(self, pid: str, stay_id, msgs: list, lang: str):
        def upd(part):
            with self.lock:
                t = self.ai_traces.get(pid)
                if t and t["stay_id"] == stay_id:
                    t["thinking"] = part["thinking"]
        status, err = "done", ""
        try:
            ai_trace.stream_chat(msgs, model=self.ollama_model, url=self.ollama_url, think=True,
                                 num_predict=AI_THINK_TOKENS, deadline_s=AI_THINK_TIMEOUT_S, lang=lang, on_update=upd)
        except Exception as exc:   # noqa: BLE001 - staff view only; the sleeper is unaffected
            status, err = "error", type(exc).__name__
        with self.lock:
            self._think_busy = False
            t = self.ai_traces.get(pid)
            if t and t["stay_id"] == stay_id:
                t["think_status"], t["think_error"] = status, err

    # ---------------- Spoken sleep coaching (sleep_coach.py) ----------------
    def _start_coach(self, rec: dict, pid: str, trigger: str) -> tuple[bool, str]:
        """Caller holds self.lock. trigger: 'request' (sleeper's app / console) or 'auto' (still awake)."""
        if rec.get("status") != "occupied" or rec.get("wake_phase") not in ("winddown", "sleep"):
            return False, f"ตู้ {pid}: คำแนะนำช่วยให้หลับใช้ได้ระหว่างเตรียมนอนหรือนอนอยู่เท่านั้น"
        if not rec.get("welcome_done"):
            return False, f"ตู้ {pid}: รอประตูปิดและประกาศต้อนรับก่อน แล้วค่อยขอคำแนะนำ"
        left = rec.get("mins_to_boarding")
        if left is not None and left < COACH_MIN_LEFT_MIN:
            return False, f"ตู้ {pid}: อีก {left} นาทีจะถึงเวลาปลุก · ไม่เปิดคำแนะนำช่วยให้หลับ"
        if rec.get("coach_state") == "thinking":
            return False, f"ตู้ {pid}: กำลังเตรียมคำแนะนำอยู่"
        if (rec.get("coach_n") or 0) >= COACH_MAX_PER_STAY:
            return False, f"ตู้ {pid}: ให้คำแนะนำครบ {COACH_MAX_PER_STAY} ครั้งในรอบนี้แล้ว"
        last = rec.get("coach_last")
        if last is not None and time.monotonic() - last < COACH_COOLDOWN_S:
            wait = int((COACH_COOLDOWN_S - (time.monotonic() - last)) // 60) + 1
            return False, f"ตู้ {pid}: เพิ่งให้คำแนะนำไป · ขออีกครั้งได้ในอีก {wait} นาที"
        v = rec.get("vitals") or {}
        flag = sleep_coach.red_flags(v)
        if flag:
            self._record_event(pid, "COACH_BLOCK", f"ตู้ {pid}: ยังไม่หลับแต่ {flag}",
                               private=f"ตู้ {pid}: ไม่เปิดคำแนะนำเสียง · ให้เจ้าหน้าที่ตรวจดู (รายละเอียดสุขภาพซ่อนตามนโยบาย)")
            return False, f"ตู้ {pid}: {flag}"
        t0 = rec.get("winddown_t0")
        awake_min = int(round((self.ops_clock_s - t0) / 60)) if t0 is not None else 0
        ctx = sleep_coach.context_from(rec, v, self._controls(rec), awake_min, left)
        rec["coach_state"] = "thinking"
        rec["coach_n"] = (rec.get("coach_n") or 0) + 1
        if rec.get("night"):
            rec["night"]["coach_n"] = rec["night"].get("coach_n", 0) + 1
        rec["coach_last"] = time.monotonic()
        threading.Thread(target=self._coach_work, args=(pid, rec.get("stay_id"), ctx, rec.get("guest_name")),
                         daemon=True).start()
        why = "ตรวจพบว่ายังไม่หลับนานเกิน 20 นาที" if trigger == "auto" else "ผู้ใช้ขอคำแนะนำ"
        self._record_event(pid, "COACH", f"ตู้ {pid}: {why} · MedGemma กำลังเตรียมคำแนะนำเสียง",
                           private=f"ตู้ {pid}: กำลังเตรียมคำแนะนำเสียงให้ผู้ใช้")
        return True, f"ตู้ {pid}: กำลังเตรียมคำแนะนำช่วยให้หลับ (เสียงเบา)"

    def _coach_work(self, pid: str, stay_id, ctx: dict, guest):
        g_lang = sleep_coach.norm_lang((self.pods.get(pid) or {}).get("lang") or self.P.get("lang", "th"))
        ai = self.P["ai"]
        text, source = "", "fallback"
        if self.P["features"].get("ai", True):
            try:
                lang = (self.pods.get(pid) or {}).get("lang") or self.P.get("lang", "th")
                ai_l = self.P.get("ai_en", ai) if lang == "en" else ai
                msgs = sleep_coach.build_messages(ctx, ai_l["place"], ai_l["person"], ai.get("forbid", ""), lang=lang)
                self._trace_begin(pid, stay_id, msgs, lang, ctx)
                resp = ai_trace.stream_chat(msgs, model=self.ollama_model, url=self.ollama_url, think=False,
                                            num_predict=300, deadline_s=COACH_LLM_TIMEOUT_S, lang=lang,
                                            on_update=lambda part: self._trace_update(pid, stay_id, part))
                ok, cleaned, reason = sleep_coach.filter_reply(resp["content"], guest, lang=lang)
                if ok:
                    text, source = cleaned, "MedGemma"
                else:
                    source = f"fallback, filtered: {reason}"
                self._trace_end(pid, stay_id, "spoken" if ok else "filtered", reason if not ok else "",
                                cleaned if ok else "")
            except Exception as exc:   # offline / timed out: the vetted script still helps
                source = f"fallback, {type(exc).__name__}"
                self._trace_end(pid, stay_id, "error", type(exc).__name__, "")
        if not text:
            text = sleep_coach.fallback_script(ctx, lang=g_lang)
        script = {"th": "", "en": "", "zh": "", "rate": "-18%"}
        script[g_lang] = text   # slow and soft: this voice must not wake anyone up
        out = ANNOUNCE_DIR / f"{pid}_{stay_id}_coach.mp3"
        ok_audio = synthesize(script, out)
        with self.lock:
            rec = self.pods.get(pid)
            if not rec or rec.get("stay_id") != stay_id:
                _rm(out)
                return   # the sleeper already left
            rec.setdefault("ann", {})["coach"] = {"text": script, "ok": ok_audio, "requested": False, "silent": False}
            rec["coach_state"] = "ready"
            rec["coach_source"] = source
            self._release_announcement(rec, pid, "coach")
            self._record_event(pid, "COACH", f"ตู้ {pid}: คำแนะนำช่วยให้หลับ ({source}) · {text[:70]}",
                               private=f"ตู้ {pid}: เล่นคำแนะนำเสียงให้ผู้ใช้แล้ว")

    def _announce_wake(self, rec: dict, pid: str):
        if not rec.get("ann"):
            return   # guest from before a restart: the light/bed wake still runs, silently
        kind = "wake_early" if (rec.get("mins_to_boarding") or 0) > 2 and "wake_early" in rec["ann"] else "wake"
        self._record_event(pid, "ANNOUNCE", f"ตู้ {pid}: ประกาศปลุก · {(rec['ann'][kind]['text'].get('th') or rec['ann'][kind]['text'].get('en') or rec['ann'][kind]['text'].get('zh') or '')[:60]}")
        self._release_announcement(rec, pid, kind)

    # ---- session record (Ground Truth): one per stay, written at survey or check-out
    def _session(self, rec: dict) -> dict:
        if not rec.get("session"):
            rec["session"] = {"checkin_ts": None, "checkin_ops": self.ops_clock_s, "wake_ts": None,
                              "n": 0, "temp_sum": 0.0, "co2_sum": 0.0, "score_n": 0, "score_sum": 0.0,
                              "adjustments": 0, "live_n": 0, "scripted": False, "saved": False}
        return rec["session"]

    def _session_simulated(self, sess: dict) -> bool:
        """A stay is simulated when a script fed it (--story), or when a demo server ran it without one real
        reading from the zeep app (the vitals came from POD_SIM and the survey from _sim_answers)."""
        return bool(sess.get("scripted")) or (self.demo and not sess.get("live_n"))

    def _save_session(self, rec: dict, pid: str, answers: dict | None, source: str):
        sess = self._session(rec)
        if sess["saved"]:
            return
        simulated = self._session_simulated(sess)
        n = max(1, sess["n"])
        row = (pid, rec.get("guest_name"), rec.get("flight_no"), sess["checkin_ts"], sess["wake_ts"],
               time.strftime("%Y-%m-%d %H:%M:%S", _lt()),
               round((self.ops_clock_s - sess["checkin_ops"]) / 60.0, 1),
               round(sess["score_sum"] / sess["score_n"], 1) if sess["score_n"] else None,
               round(sess["temp_sum"] / n, 2), round(sess["co2_sum"] / n, 1), sess["adjustments"],
               (answers or {}).get("q_sleep"), (answers or {}).get("q_refreshed"), (answers or {}).get("q_temp"),
               source, (answers or {}).get("q_kss"), int(simulated))
        try:
            with self._connect_db() as conn:
                conn.execute(
                    "INSERT INTO sleep_sessions (pod_id, guest_name, flight_no, checkin_ts, wake_ts, end_ts, minutes_in_pod,"
                    " avg_sleep_score, avg_temp_c, avg_co2_ppm, bed_adjustments, q_sleep, q_refreshed, q_temp, source, q_kss,"
                    " simulated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
                conn.commit()
        except Exception as exc:
            print(f"[session] DB write failed for {pid}: {exc!r}", file=sys.stderr)
            return   # not saved: a later checkout/survey retries
        sess["saved"] = True
        if answers:   # shown now even when simulated (the demo panel); only simulated = 0 rows come back after a restart
            self.zsie.add_survey(row[9], answers)

    # ---- before sleep: prepare the cabin, then fade the light out
    def _start_winddown(self, rec: dict, pid: str):
        c = self._controls(rec)
        best = self.zsie.best_temp()
        ac_temp = int(min(28, max(20, round(best["temp_c"])))) if best else 24
        wd = self.P["winddown"]
        ses = self.P["session"]
        sensitive = rec.get("treatment") in (ses.get("sensitive") or [])
        rec["ac_locked"] = None
        if sensitive:
            ac_temp = int(ses.get("sensitive_ac_temp", ac_temp))
            rec["ac_locked"] = f"ตั้งตามหัตถการ ({(ses.get('treatments') or {}).get(rec.get('treatment'), rec.get('treatment'))}) {ac_temp}°C"
        c.update({"door": "open", "warm": True, "brightness": wd["start_brightness"],
                  "ac": True, "ac_temp": ac_temp, "star": False})
        if wd["aroma"] and self.P["features"]["aroma"] and not sensitive:
            c["aroma_until"] = time.time() + self.SPRAY_SECONDS
        rec["winddown_t0"] = self.ops_clock_s
        rec["door_close_at"] = self.ops_clock_s + wd["door_autoclose_s"]
        sess = self._session(rec)
        sess["checkin_ts"] = time.strftime("%Y-%m-%d %H:%M:%S", _lt())
        src = rec["ac_locked"] if sensitive else ("ค่าที่ Zeep AI เรียนรู้" if best else "ค่าตั้งต้น")
        aroma = (" · งดกลิ่น (ผิวบอบบางหลังหัตถการ)" if sensitive
                 else " · พ่นกลิ่น" if (wd["aroma"] and self.P["features"]["aroma"]) else "")
        self._record_event(pid, "WINDDOWN", f"ตู้ {pid}: เตรียมนอน · ประตูเปิดรับ · แอร์ {ac_temp}°C ({src}){aroma} · ไฟวอร์ม {wd['start_brightness']}% ค่อยๆ หรี่ใน {wd['minutes']} นาที")

    # ---- during sleep: move the bed in the stage where it is least likely to wake the guest
    def _sleep_bed_adjust(self, pid: str, rec: dict, stage: str, apnea: int, snore: float | None) -> str:
        head = f"กรน {'-' if snore is None else f'{snore:.0f}'}dB / Apnea {apnea}"
        if rec["target_head_deg"] >= HOBE_TARGET_DEG:
            return f"{head} · หัวเตียงยก {HOBE_TARGET_DEG}° แล้ว"
        if apnea >= SNORE_APNEA_EVENTS:
            why = "หยุดหายใจ ปรับทันที"
        elif stage in SLEEP_ADJUST_STAGES:
            why = f"ระยะ {stage} ตื่นยาก"
        else:
            since = rec.get("bed_defer_since")
            if since is None:
                rec["bed_defer_since"] = since = self.ops_clock_s
            waited = (self.ops_clock_s - since) / 60.0
            if waited < SLEEP_DEFER_MAX_MIN:
                return f"{head} · รอช่วง N3/REM เพื่อยกหัวเตียง (ตอนนี้ {stage}, รอได้อีก {SLEEP_DEFER_MAX_MIN - waited:.0f} นาที)"
            why = f"รอครบ {SLEEP_DEFER_MAX_MIN} นาทีแล้ว"
        rec["target_head_deg"] = float(HOBE_TARGET_DEG)
        rec["target_knee_deg"] = max(rec["target_knee_deg"], 4.0)
        rec["bed_defer_since"] = None
        self._session(rec)["adjustments"] += 1
        note_bed_move = getattr(sleep_report, "note_bed_move", None)
        if note_bed_move and rec.get("night") is not None:
            note_bed_move(rec["night"])
        self._record_event(pid, "SLEEP_ADJ", f"ตู้ {pid}: ยกหัวเตียง {HOBE_TARGET_DEG}° ช้าๆ ({why}) · {head}",
                           private=f"ตู้ {pid}: ระบบปรับตู้อัตโนมัติระหว่างนอน (รายละเอียดซ่อนตามนโยบายความเป็นส่วนตัว)")
        return f"{head} · กำลังยกหัวเตียง {HOBE_TARGET_DEG}° ช้าๆ ({why})"

    def _start_wake(self, rec: dict, pid: str, reason: str, ramp_min: float | None = None):
        if rec.get("wake_phase") in ("waking", "awake"):
            if ramp_min is not None:   # urgent recall shortens a ramp already running
                rec["wake_ramp_min"] = min(rec.get("wake_ramp_min", ramp_min), ramp_min)
            return
        rec["wake_phase"] = "waking"
        if ramp_min is None:
            ramp_min = self.P["wake"]["ramp_min"]
            if rec.get("boarding_at_s") is not None:          # late: finish before the deadline, not after it
                left_min = (rec["boarding_at_s"] - self.ops_clock_s) / 60.0
                ramp_min = round(min(ramp_min, max(0.5, left_min - 1.0)), 1)
        rec["wake_ramp_min"] = ramp_min
        rec["wake_t0"] = self.ops_clock_s
        rec["wake_from"] = (rec["target_head_deg"], rec["target_knee_deg"])
        if rec.get("sim_profile") != "off_wrist_fault":
            rec["sim_profile"] = "boarding_wake"
        # privacy sites hide the bed angles, so no console text names the bed either
        bed = " + ยกหัวเตียง" if self.P["privacy"]["show_health"] else ""
        rec["note"] = f"กำลังปลุก · {self._deadline(rec)} · ไฟค่อยๆ สว่าง{bed}"
        self._persist_pod(rec)
        self._record_event(pid, "WAKE", f"ตู้ {pid}: เริ่มปลุก ({reason}) · ไฟและหัวเตียงค่อยๆ ขึ้นใน {rec['wake_ramp_min']:g} นาที",
                           private=f"ตู้ {pid}: เริ่มปลุก · ไฟค่อยๆ สว่างขึ้นใน {rec['wake_ramp_min']:g} นาที")

    def _wake_tick(self, pid: str, rec: dict, stage: str, contact: bool):
        at = rec.get("boarding_at_s")
        if at is None:
            return
        left_s = at - self.ops_clock_s
        mins = max(0, math.ceil(left_s / 60.0))
        if mins != rec.get("mins_to_boarding"):
            rec["mins_to_boarding"] = mins
            self._persist_pod(rec)   # at most once a minute per pod: the countdown survives restarts
        rec["overtime_min"] = max(0, math.ceil(-left_s / 60.0))
        esc = self.P["wake"]["escalate_min"]
        rec["wake_escalate"] = esc is not None and left_s <= esc * 60
        W = self.P["wake"]

        c0 = self._controls(rec)
        if rec.get("door_close_at") is not None and self.ops_clock_s >= rec["door_close_at"]:
            rec["door_close_at"] = None
            if rec.get("wake_phase") in ASLEEP_PHASES:
                c0["door"] = "closed"
                if rec["wake_phase"] == "winddown":
                    self._announce_welcome(rec, pid)
                else:
                    self._record_event(pid, "SAFETY", f"ตู้ {pid}: ปิดประตูที่ค้างเปิดตั้งแต่ check-in (server รีสตาร์ทก่อนประตูปิด)")
        if rec.get("wake_phase") == "winddown":
            wd = self.P["winddown"]
            prog = min(1.0, (self.ops_clock_s - rec.get("winddown_t0", self.ops_clock_s)) / (wd["minutes"] * 60.0))
            c0["brightness"] = max(0, int(round(wd["start_brightness"] * (1.0 - prog))))
            if prog >= 1.0:
                c0["warm"] = False
                c0["brightness"] = 5   # dim, not the wind-down start: warm light switched on in bed must pass the 30% rule
                rec["wake_phase"] = "sleep"
                rec["note"] = "หลับพักผ่อน · ไฟดับ" + (" · ปรับเตียงเฉพาะช่วงหลับลึก" if self.P["privacy"]["show_health"] else "")
                if c0["door"] == "open":   # opened by the person during wind-down: that cleared the timer
                    c0["door"] = "closed"
                    rec["door_close_at"] = None
                    rec["welcome_done"] = True   # lights-out: no welcome speech now, but the night is recorded
                    self._record_event(pid, "SAFETY", f"ตู้ {pid}: ปิดประตูที่เปิดค้างไว้ระหว่างเตรียมนอน (ไฟดับ เข้าสู่ช่วงนอน)")
                self._persist_pod(rec)
                self._record_event(pid, "WINDDOWN", f"ตู้ {pid}: ไฟดับ เข้าสู่ช่วงนอน")

        if rec.get("wake_phase") in ("winddown", "sleep") and left_s <= W["window_min"] * 60:
            rec["wake_phase"] = "window"
            self._record_event(pid, "WAKE", f"ตู้ {pid}: เข้าหน้าต่างปลุก {W['window_min']:g} นาทีก่อน{self._deadline(rec)} · รอช่วงหลับตื้น")
        if rec.get("wake_phase") == "window":
            if stage in LIGHT_SLEEP_STAGES and contact:      # no sensor = no stage: wait for the force time
                self._start_wake(rec, pid, f"{'ตื่นอยู่แล้ว' if stage == 'Wake' else 'หลับตื้น ' + stage}")
            elif left_s <= W["force_min"] * 60:
                self._start_wake(rec, pid, f"ถึง {W['force_min']:g} นาทีก่อน{self.P['session']['deadline_word']} ขณะอยู่ระยะ {stage or 'ไม่ทราบ'}")

        if rec.get("wake_phase") in ("waking", "awake"):
            prog = min(1.0, (self.ops_clock_s - rec["wake_t0"]) / (rec.get("wake_ramp_min", W["ramp_min"]) * 60.0))
            rec["wake_progress"] = prog
            c = self._controls(rec)
            c["warm"] = True
            c["brightness"] = int(round(5 + 95 * prog))
            # The bed only moves with the wrist sensor on (or an admin Safety bypass) — same rule as set_angles.
            if contact or not rec["safety_lock"]:
                h0, k0 = rec.get("wake_from", (0.0, 0.0))
                rec["target_head_deg"] = round(h0 + (max(h0, W["head_deg"]) - h0) * prog, 1)
                rec["target_knee_deg"] = round(k0 + (W["knee_deg"] - k0) * prog, 1)
            if prog >= 1.0 and rec["wake_phase"] == "waking":
                rec["wake_phase"] = "awake"
                self._finish_report(rec, pid)
                c["door"] = "open"
                rec["survey_pending"] = True
                self._session(rec)["wake_ts"] = time.strftime("%Y-%m-%d %H:%M:%S", _lt())
                self._announce_wake(rec, pid)
                rec["note"] = f"ตื่นแล้ว · ประตูเปิดแล้ว · {self.P['session']['awake_note']}"
                self._persist_pod(rec)
                left_txt = f"{self._deadline(rec)} อีก {mins} นาที" if (mins or 0) > 0 else "ครบเวลาแล้ว"
                self._record_event(pid, "WAKE", f"ตู้ {pid}: ปลุกครบ ไฟ 100% หัวเตียง {W['head_deg']:.0f}° · {left_txt}",
                                   private=f"ตู้ {pid}: ปลุกครบ ไฟ 100% · {left_txt}")

    # ---------------- Zeep Sleep Intelligence Engine (modelless Sense -> Learn -> Adapt) ----------------
    def _asleep(self, rec: dict) -> bool:
        return rec.get("status") == "occupied" and rec.get("wake_phase") in ASLEEP_PHASES

    def _deep_sleep_block(self, rec: dict, pid: str, head: float) -> str | None:
        """A requested (console / app / AI) head move of more than 2° is refused in deep sleep while the Safety
        Lock is on. Deep sleep = sleep_intelligence.is_deep_sleep, the same test the AI safety rule uses. The
        snoring rule in _sleep_bed_adjust is the one deliberate exception: it slews gently in N3 because N3 is
        hard to wake from."""
        v = rec.get("vitals") or {}
        if (rec["safety_lock"] and rec["status"] == "occupied" and abs(head - rec["head_deg"]) > 2
                and is_deep_sleep(v)):
            msg = f"Safety Lock บล็อกตู้ {pid}: {self.P['session']['person']}กำลังหลับลึก ห้ามรบกวน"
            self._record_event(pid, "SAFETY_BLOCK", msg,
                               private=f"Safety Lock บล็อกตู้ {pid}: ไม่รับคำสั่งนี้ตอนนี้ (รายละเอียดสุขภาพซ่อนตามนโยบาย)")
            return msg
        return None

    def _execute_ai(self, rec: dict, pid: str, act: dict, auto: bool = False) -> tuple[bool, str]:
        steps = act.get("action") or []
        for step in steps:
            if step["op"] == "set_angles":
                blocked = self._deep_sleep_block(rec, pid, float(step.get("head", rec["target_head_deg"])))
                if blocked:
                    return False, blocked
        head_max = SLEEP_HEAD_MAX_DEG if self._asleep(rec) else 26.0   # the wake ramp is not an AI action
        for step in steps:
            if step["op"] == "pod_control":
                self._pod_control(rec, pid, step)
            elif step["op"] == "set_angles":
                rec["target_head_deg"] = max(0.0, min(head_max, float(step.get("head", rec["target_head_deg"]))))
                rec["target_knee_deg"] = max(0.0, min(18.0, float(step.get("knee", rec["target_knee_deg"]))))
                self._persist_pod(rec)
        msg = f"ตู้ {pid}: Zeep AI {'(อัตโนมัติ) ' if auto else ''}→ {act['title']}"
        moves_bed = any(step["op"] == "set_angles" for step in steps)   # the title names the angle and the reason
        self._record_event(pid, "AI", msg, private=(f"ตู้ {pid}: Zeep AI {'(อัตโนมัติ) ' if auto else ''}→ ปรับตู้ตามคำแนะนำ "
                                                    "(รายละเอียดซ่อนตามนโยบายความเป็นส่วนตัว)") if moves_bed else None)
        return True, msg

    # ---------------- In-pod control panel (zeep app: door / light / AC / bed / aroma) ----------------
    SPRAY_SECONDS = 5.0  # zeep app: "กดแล้วพ่นประมาณ 5 วินาที", button locked until done
    FEATURE_TH = {"aroma": "การพ่นกลิ่น", "steam": "การพ่นไอน้ำ", "star": "ไฟดาว", "red": "ไฟแดง"}

    @staticmethod
    def _default_controls() -> dict:
        return {
            "door": "closed",
            "warm": False,
            "brightness": 70,
            "star": False,
            "red": {"head": False, "body": False, "feet": False},
            "ac": False,
            "ac_temp": 25,
            "aroma_until": 0.0,
            "steam_until": 0.0,
        }

    def _restore_sleep_cabin(self, rec: dict):
        """A guest who was already asleep (seed data or a server restart) gets the cabin a sleeper needs."""
        c = self._default_controls()
        best = self.zsie.best_temp()
        c.update({"ac": True, "ac_temp": int(round(best["temp_c"])) if best else 24, "warm": False, "door": "closed"})
        rec["controls"] = c

    def sim_people(self, dt_s: float = 1.0):
        """Demo only (POD_SIM pods): people leave after waking, new people book empty pods."""
        todo = []
        kind = self.P["session"]["kind"]
        with self.lock:
            now = self.ops_clock_s
            for pid, rec in self.pods.items():
                if rec.get("zeep_override"):
                    continue   # a real zeep app user decides for themselves
                if rec["status"] == "occupied" and rec.get("wake_phase") == "awake" and rec.get("sim_guest", True):
                    if "sim_leave_at" not in rec:
                        rec["sim_leave_at"] = now + random.uniform(
                            *(SIM_LINGER_S if random.random() < SIM_LINGER_P else SIM_LEAVE_S))
                    if rec["sim_leave_at"] is not None and now >= rec["sim_leave_at"]:
                        rec["sim_leave_at"] = None
                        todo.append(("leave", pid, bool(rec.get("survey_done"))))
                elif rec["status"] == "cleaning":
                    uv = rec.get("uvc_progress") or 0
                    stage = ("ready" if uv >= 100 else
                             "uv" if uv == 0 and self.P["turnover"] == "housekeeping" else None)
                    hk = rec.get("sim_hk")
                    if stage and (not hk or hk[0] != stage):
                        rec["sim_hk"] = (stage, now + random.uniform(*SIM_HK_S[stage]))
                    elif stage and now >= hk[1]:
                        rec["sim_hk"] = (stage, float("inf"))
                        todo.append(("start_uvc" if stage == "uv" else "mark_ready", pid, None))
                elif (rec["status"] == "available" and kind in SIM_IDLE_MIN
                      and random.random() < dt_s * self.time_scale / (SIM_IDLE_MIN[kind] * 60.0)):
                    todo.append(("arrive", pid, None))
        for what, pid, surveyed in todo:   # through admin_action so every rule and log line applies
            if what == "leave":
                if not surveyed:
                    self.admin_action({"op": "survey", "pod_id": pid, **self._sim_answers()})
                self.admin_action({"op": "checkout", "pod_id": pid, "by": "self"})
            elif what == "arrive":
                self.admin_action(self._sim_booking(pid))
            else:
                self.admin_action({"op": what, "pod_id": pid, "by": "sim"})

    def _sim_answers(self) -> dict:
        r = random.random
        return {"q_kss": random.choice([2, 3, 3, 4, 4, 5, 5, 6, 7]),
                "q_sleep": random.choice([3, 4, 4, 5]), "q_refreshed": random.choice([3, 4, 4, 5]),
                "q_temp": "ok" if r() < 0.8 else random.choice(["cold", "hot"])}

    def _sim_booking(self, pid: str) -> dict:
        ses = self.P["session"]
        b = {"op": "checkin", "pod_id": pid, "by": "sim"}
        if ses["kind"] == "flight":
            flt = random.choice((self.P.get("seed") or {}).get("flights") or [f[0] for f in SAMPLE_FLIGHTS])
            guests = (self.P.get("seed") or {}).get("people") or SAMPLE_GUESTS
            mins = random.randint(90, 240)
            busy = {r.get("guest_name") for r in self.pods.values() if r["status"] == "occupied"}
            b.update(guest_name=random.choice([g for g in guests if g not in busy] or guests), flight_no=flt, mins_to_boarding=mins,
                     boarding_time=time.strftime("%H:%M", _lt(time.time() + mins * 60 / self.time_scale)))
        else:
            busy = {r.get("guest_name") for r in self.pods.values() if r["status"] == "occupied"}
            free_names = [n for n in (self.P["seed"].get("people") or [""]) if n not in busy] or [""]
            b["guest_name"] = random.choice(free_names)
            if ses["kind"] == "alarm":   # home: to bed now, alarm 6-8 h later
                b["alarm_time"] = time.strftime(
                    "%H:%M", _lt(time.time() + random.randint(360, 480) * 60 / self.time_scale))
            else:
                b["mins_to_boarding"] = random.choice(ses.get("presets") or [ses["default_minutes"]])
            if ses.get("treatments"):
                b["treatment"] = random.choice(list(ses["treatments"]))
        return b

    def _begin_housekeeping(self, rec: dict):
        """Step 1 after check-out: door open + full light for staff; UV-C must NOT run yet."""
        c = self._default_controls()
        c.update({"door": "open", "warm": True, "brightness": 100})
        rec["controls"] = c
        rec["uvc_progress"] = 0
        rec["note"] = "รอแม่บ้านเปลี่ยนชุดเครื่องนอน · ประตูเปิด"
        if self.P["turnover"] == "self_clean":          # guard wipes down; UV starts itself shortly after
            rec["auto_uvc_at"] = self.ops_clock_s + 30
            rec["note"] = "ทำความสะอาดเบื้องต้น · จะปิดประตูและอบ UV-C อัตโนมัติใน 30 วินาที"

    def _person_evidence(self, rec: dict) -> str | None:
        """Why someone may still be inside, or None. UV-C must never start while any of these holds."""
        if rec["status"] == "occupied":
            return "มีผู้ใช้อยู่ในตู้ · Check-out ก่อน"
        if rec.get("wake_phase") in ("winddown", "sleep", "window", "waking"):
            return "ระบบยังเห็นว่ามีคนนอนอยู่"
        seen = rec.get("contact_seen_mono")
        if seen is not None and time.monotonic() - seen < ZEEP_FEED_STALE_S:
            return f"สายรัดข้อมือยังส่งสัญญาณว่ามีคนสวมอยู่เมื่อ {time.monotonic() - seen:.0f} วินาทีก่อน · ตรวจดูในตู้ก่อน"
        return None

    def _start_uvc(self, rec: dict, pid: str, by: str) -> tuple[bool, str]:
        """Step 2: UV-C needs an EMPTY pod with the door CLOSED (UV-C is harmful to skin and eyes)."""
        why = self._person_evidence(rec)
        if why:
            return False, f"ห้ามอบ UV-C ตู้ {pid}: {why}"
        c = self._controls(rec)
        c.update({"door": "closed", "warm": False, "ac": False, "star": False})
        rec["status"] = "cleaning"
        rec["uvc_progress"] = max(4, rec["uvc_progress"] if rec["uvc_progress"] < 100 else 4)
        rec["target_head_deg"] = 0.0
        rec["target_knee_deg"] = 0.0
        rec["auto_uvc_at"] = None
        rec["note"] = "กำลังอบ UV-C · ประตูปิดล็อก ห้ามเปิดระหว่างอบ"
        self._persist_pod(rec)
        msg = f"เริ่มอบฆ่าเชื้อ UV-C ตู้ {pid} ({by}) · ปิดประตู ปิดไฟและแอร์ก่อนอบ"
        self._record_event(pid, "UVC", msg)
        return True, msg

    def _controls(self, rec: dict) -> dict:
        if "controls" not in rec:
            rec["controls"] = self._default_controls()
        return rec["controls"]

    def _controls_view(self, rec: dict) -> dict:
        c = self._controls(rec)
        now = time.time()
        view = {k: v for k, v in c.items() if not k.endswith("_until")}
        view["red"] = dict(c["red"])
        view["aroma_left"] = round(max(0.0, c["aroma_until"] - now), 1)
        view["steam_left"] = round(max(0.0, c["steam_until"] - now), 1)
        return view

    def _pod_control(self, rec: dict, pid: str, payload: dict) -> tuple[bool, str]:
        c = self._controls(rec)
        key = payload.get("key", "")
        val = payload.get("value")
        now = time.time()
        # Persona rule: where staff may only watch (corporate, security), console commands into someone's
        # pod are refused — except opening the door, which is an egress/safety action. The guest's own
        # zeep app sends no "source" and is unaffected.
        if rec["status"] != "occupied" and key not in ("door", "warm", "brightness"):
            return False, f"ตู้ {pid} ไม่มีผู้ใช้ · คำสั่งนี้ใช้ได้เมื่อมีผู้ใช้อยู่ในตู้ (เจ้าหน้าที่สั่งได้แค่ประตูและไฟ)"
        feat = {"aroma": "aroma", "steam": "steam", "star": "star"}.get(key, "red" if key.startswith("red_") else None)
        if feat and not self.P["features"].get(feat, True):   # every channel: console, app, AI
            return False, f"ตู้ {pid}: {self.FEATURE_TH[feat]}ไม่มีให้ใช้ในสถานที่นี้ (ปิดตามโปรไฟล์)"
        sensitive = rec.get("treatment") in (self.P["session"].get("sensitive") or [])
        if key == "aroma" and sensitive:
            return False, f"ตู้ {pid}: งดพ่นกลิ่นหลังหัตถการนี้ (ผิวบอบบาง)"
        if rec.get("ac_locked") and (key == "ac_temp" or (key == "ac" and payload.get("temp") is not None)):
            want = int(max(15, min(28, _finite(val if key == "ac_temp" else payload["temp"], "temp"))))
            if want != c["ac_temp"]:
                return False, f"ตู้ {pid}: อุณหภูมิแอร์ล็อกไว้ {rec['ac_locked']} · เปลี่ยนไม่ได้ระหว่างพักฟื้น"
        if key == "door":
            c["door"] = "open" if val == "open" else "closed"
            msg = f"ตู้ {pid}: {'เปิด' if c['door'] == 'open' else 'ปิด'}ประตู"
            rec["door_close_at"] = None                  # a person's open/close always beats the timer
            if c["door"] == "closed" and rec.get("wake_phase") == "winddown":
                self._announce_welcome(rec, pid)
            elif rec["status"] == "cleaning" and 0 < rec["uvc_progress"] < 100:
                msg += " · UV-C หยุดอัตโนมัติจนกว่าประตูจะปิด (interlock)"
        elif key == "warm":
            c["warm"] = bool(val)
            msg = f"ตู้ {pid}: ไฟวอร์ม {'เปิด' if c['warm'] else 'ปิด'}"
        elif key == "brightness":
            c["brightness"] = int(max(1, min(100, _finite(val, "brightness"))))
            msg = f"ตู้ {pid}: ความสว่างไฟวอร์ม {c['brightness']}%"
        elif key == "star":
            c["star"] = bool(val)
            msg = f"ตู้ {pid}: ไฟดาว {'เปิด' if c['star'] else 'ปิด'}"
        elif key in ("red_head", "red_body", "red_feet"):
            zone = key.split("_", 1)[1]
            c["red"][zone] = not c["red"][zone]
            label = {"head": "ศีรษะ", "body": "ลำตัว", "feet": "เท้า"}[zone]
            msg = f"ตู้ {pid}: ไฟแดงโซน{label} {'เปิด' if c['red'][zone] else 'ปิด'}"
        elif key == "ac":
            c["ac"] = bool(val)
            if payload.get("temp") is not None:
                c["ac_temp"] = int(max(15, min(28, _finite(payload["temp"], "temp"))))
            msg = f"ตู้ {pid}: แอร์ {'เปิด ' + str(c['ac_temp']) + '°C' if c['ac'] else 'ปิด'}"
        elif key == "ac_temp":
            if not c["ac"]:
                return False, "เปิดแอร์ก่อนจึงจะส่งค่าอุณหภูมิได้"
            c["ac_temp"] = int(max(15, min(28, _finite(val, "ac_temp"))))
            msg = f"ตู้ {pid}: ตั้งแอร์ {c['ac_temp']}°C"
        elif key in ("aroma", "steam"):
            until_k = f"{key}_until"
            if c[until_k] > now:
                return False, f"ตู้ {pid}: กำลังพ่น{'กลิ่น' if key == 'aroma' else 'ไอน้ำ'}อยู่ รอให้เสร็จก่อน"
            c[until_k] = now + self.SPRAY_SECONDS
            msg = f"ตู้ {pid}: พ่น{'กลิ่น' if key == 'aroma' else 'ไอน้ำ'} {self.SPRAY_SECONDS:.0f} วินาที"
        else:
            return False, f"ไม่รู้จักคำสั่งแผงควบคุม: {key}" if key else "ไม่ได้ระบุปุ่มแผงควบคุม (key)"
        self._record_event(pid, "POD_CTRL", msg)
        self._persist_pod(rec)
        return True, msg

    # ---------------- zeep app channel (paired phone, via this server) ----------------
    APP_OPS = ("pod_control", "set_angles", "sleep_coach", "survey", "ai_auto")

    def _sleep_forbids(self, rec: dict, key: str, value) -> str | None:
        """While the person is in bed (wind-down, asleep, waiting for the smart wake) nothing but the wake
        sequence may switch the AC off or make the cabin bright. Same rule for the console, the app and
        Bluetooth changes reported through /api/zeep/ingest. Returns what was refused (Thai), or None."""
        if not self._asleep(rec):
            return None
        if key == "ac" and not value:
            return "ห้ามปิดแอร์"
        if key == "brightness" and _finite(value or 0, "brightness") > 30:
            return f"ห้ามตั้งไฟสว่างเกิน 30% (ขอ {_finite(value, 'brightness'):.0f}%)"
        b = self._controls(rec).get("brightness", 0)
        if key == "warm" and value and b > 30:
            return f"ห้ามเปิดไฟวอร์มขณะตั้งความสว่างไว้ {b}% · ลดความสว่างให้ไม่เกิน 30% ก่อน"
        return None

    def _apply_bt_controls(self, rec: dict, bt: dict) -> tuple[list[str], list[str]]:
        """Caller holds self.lock. Validates and mirrors controls set over Bluetooth through the same in-bed
        rule as the app channel; returns (what changed, what was refused)."""
        c = self._controls(rec)
        changed, refused, hold = [], [], set()
        if "ac" in bt and bool(bt["ac"]) != c["ac"]:
            if self._sleep_forbids(rec, "ac", bt["ac"]):
                refused.append("ปิดแอร์ (ระหว่างนอน)")
            else:
                c["ac"] = bool(bt["ac"]); changed.append(f"แอร์{'เปิด' if c['ac'] else 'ปิด'}"); hold.add("ac")
        if "ac_temp" in bt:
            t = int(max(15, min(28, _finite(bt["ac_temp"], "controls.ac_temp"))))
            if t != c["ac_temp"] and rec.get("ac_locked"):
                refused.append(f"แอร์ {t}°C (ล็อกตามหัตถการ)")
            elif t != c["ac_temp"]:
                c["ac_temp"] = t; changed.append(f"แอร์ {t}°C"); hold.add("ac")
        if "brightness" in bt:
            b = int(max(1, min(100, _finite(bt["brightness"], "controls.brightness"))))
            if b != c["brightness"]:
                if self._sleep_forbids(rec, "brightness", b):
                    refused.append(f"ไฟ {b}% (ระหว่างนอน)")
                else:
                    c["brightness"] = b; changed.append(f"ไฟ {b}%"); hold.add("light")
        if "warm" in bt and bool(bt["warm"]) != c["warm"]:
            if self._sleep_forbids(rec, "warm", bt["warm"]):
                refused.append("เปิดไฟวอร์ม (ระหว่างนอน)")
            else:
                c["warm"] = bool(bt["warm"]); changed.append(f"ไฟวอร์ม{'เปิด' if c['warm'] else 'ปิด'}"); hold.add("light")
        if "star" in bt and bool(bt["star"]) != c["star"]:
            if not self.P["features"].get("star", True):
                refused.append("ไฟดาว (ไม่มีในสถานที่นี้)")
            else:
                c["star"] = bool(bt["star"]); changed.append(f"ไฟดาว{'เปิด' if c['star'] else 'ปิด'}")
        if bt.get("door") in ("open", "closed") and bt["door"] != c["door"]:
            c["door"] = bt["door"]; changed.append("เปิดประตู" if c["door"] == "open" else "ปิดประตู")
        for kind in hold:
            rec.setdefault("manual_hold", {})[kind] = time.monotonic() + MANUAL_HOLD_S
        return changed, refused

    def app_view(self, pid: str) -> dict | None:
        with self.lock:
            rec = self.pods.get(pid)
            if not rec:
                return None
            return {"pod_id": pid, "status": rec.get("status"), "wake_phase": rec.get("wake_phase"),
                    "controls": self._controls_view(rec), "head_deg": rec.get("head_deg"),
                    "coach_state": rec.get("coach_state"), "survey_pending": bool(rec.get("survey_pending")),
                    "report": rec.get("report")}

    APP_LINK_FRESH_S = 120
    SLEEP_HELP_AWAKE_S = 10 * 60   # show staff a sleeper still awake 10 min after lights-out (coaching starts at 20)

    def _sleep_help(self, rec: dict) -> dict | None:
        """Who is struggling to sleep right now, for the staff list: awake long, coached, or a snoring screen."""
        if rec.get("status") != "occupied":
            return None
        in_bed = rec.get("wake_phase") in ("winddown", "sleep")
        if in_bed and rec.get("awake_run_s", 0) >= self.SLEEP_HELP_AWAKE_S:
            return {"kind": "awake", "min": round(rec["awake_run_s"] / 60)}
        if in_bed and rec.get("coach_state") in ("thinking", "ready"):
            return {"kind": "coached", "n": rec.get("coach_n") or 1}
        r = rec.get("report")
        if r and r.get("screen_concern"):
            return {"kind": "screen"}
        return None

    def _app_link(self, rec: dict) -> str:
        """'idle' (nobody in the pod) / 'live' (app or pod data heard in the last 2 min) / 'none'."""
        if rec.get("status") != "occupied":
            return "idle"
        now = time.monotonic()
        ov = rec.get("zeep_override") or {}
        heard = max(rec.get("app_seen", 0), ov.get("ts_mono", 0))
        return "live" if now - heard < self.APP_LINK_FRESH_S else "none"

    def pairing_info(self, pid: str) -> dict | None:
        """Staff screen only: what the pod's QR carries for this stay. None when nobody is in the pod."""
        with self.lock:
            rec = self.pods.get(pid)
            if not rec or rec.get("status") != "occupied" or not rec.get("pair_token"):
                return None
            return {"pod_id": pid, "token": rec["pair_token"],
                    "qr": f"zeep://pair?site={self.P['id']}&pod={pid}&token={rec['pair_token']}"}

    def app_action(self, payload: dict) -> tuple[bool, str]:
        """A command from the paired zeep app. The pairing token of the CURRENT stay is the credential:
        it is minted at check-in, changes every stay and dies at check-out. The person inside owns the
        cabin, so the view-only rule for staff consoles does not apply here."""
        pid = str(payload.get("pod_id") or "").strip().upper()
        op = payload.get("op", "")
        with self.lock:
            rec = self.pods.get(pid)
            good = rec is not None and rec.get("status") == "occupied" and _token_ok(payload.get("pair_token"), rec.get("pair_token"))
        if not good:
            return False, PAIR_REFUSED
        if not op:
            return False, "ไม่ได้ระบุคำสั่ง (op)"
        if op not in self.APP_OPS:
            return False, f"แอปสั่งคำสั่ง {op} ไม่ได้"
        rec["app_seen"] = time.monotonic()
        body = {k: v for k, v in payload.items() if k != "pair_token"}
        body["pod_id"] = pid
        if op == "survey":
            body["by"] = "app"
        return self.admin_action(body, channel="app")

    # ---------------- Real Admin Operations ----------------
    def admin_action(self, payload: dict, channel: str = "console") -> tuple[bool, str]:
        op = payload.get("op", "")
        pid = str(payload.get("pod_id") or "").strip().upper()   # same as the app channel: "bkk-04" is BKK-04
        if not op:
            return False, "ไม่ได้ระบุคำสั่ง (op)"

        if op == "story_start":
            if not self.story:
                return False, "เซิร์ฟเวอร์นี้ไม่ได้เปิดโหมด demo (start_demo_story.ps1)"
            return self.story.start(payload.get("lang"))

        if op == "ask_medgemma":
            mode = payload.get("mode", "fleet")
            speak = bool(payload.get("speak", False))
            threading.Thread(
                target=self.run_medgemma_admin,
                kwargs={"mode": mode, "pod_id": pid or None, "speak": speak},
                daemon=True,
            ).start()
            return True, "เริ่มประมวลผลด้วย MedGemma 2 E4B แล้ว"

        with self.lock:
            rec = self.pods.get(pid)
            if not rec:
                return False, f"ไม่พบรหัสตู้นอน {pid}"

            # Persona rule: where staff may only watch (corporate, security), the console cannot drive the
            # cabin or the sleeper's AI settings while someone is inside — except opening the door (egress).
            # Every /api/fleet/action request is a console request; the sleeper's app is a separate channel.
            if (channel == "console" and self.P["ui"]["staff_controls"] == "view" and rec["status"] == "occupied"
                    and op in ("pod_control", "set_angles", "ai_auto", "ai_apply", "sleep_coach", "toggle_safety")
                    and not (op == "pod_control" and payload.get("key") == "door" and payload.get("value") == "open")):
                return False, f"ตู้ {pid}: เจ้าหน้าที่ดูสถานะได้อย่างเดียว · ผู้ที่อยู่ในตู้ปรับเองจากแอป zeep (เปิดประตูฉุกเฉินได้)"
            if (channel == "console" and self.P["ui"]["staff_controls"] == "view" and not self.P["ui"].get("staff_wake", True)
                    and rec["status"] == "occupied" and op in ("boarding_wakeup", "urgent_wake")):
                return False, f"ตู้ {pid}: หน้าจอนี้สั่งปลุกไม่ได้ · ระบบปลุกเองตามเวลาที่ตั้งไว้ (เปิดประตูฉุกเฉินได้)"

            forbid = self._sleep_forbids(rec, payload.get("key"), payload.get("value")) if op == "pod_control" else None
            if forbid:
                return False, (f"ตู้ {pid}: {self.P['session']['person']}กำลังนอน · {forbid} · "
                               "ถ้าต้องการให้ตื่น ใช้ปุ่มปลุก ระบบจะค่อยๆ เพิ่มแสง")

            if op == "checkin":
                if rec["status"] != "available":
                    why = {"occupied": f"มี{self.P['session']['person']}ใช้อยู่", "cleaning": "รอทำความสะอาด/อบ UV-C",
                           "maintenance": "ปิดซ่อมบำรุง"}.get(rec["status"], rec["status"])
                    return False, f"ตู้ {pid} ยังไม่พร้อมใช้ ({why})"
                guest_in = _clean_name(_opt_text(payload, "guest_name", ""))   # {"a": 1} is refused, not stored as text
                guest = guest_in or "Transit Passenger"
                flight = (_opt_text(payload, "flight_no", None) or "").upper()
                btime = _opt_text(payload, "boarding_time", None)
                alarm = _opt_text(payload, "alarm_time", None)
                raw_m = payload.get("mins_to_boarding")
                try:
                    if isinstance(raw_m, bool):
                        raise ValueError
                    mins_f = float(raw_m) if raw_m not in (None, "") else float(self.P["session"]["default_minutes"])
                    mins_b = int(mins_f)
                except (TypeError, ValueError, OverflowError):
                    return False, "ระยะเวลา (mins_to_boarding) ต้องเป็นตัวเลขนาที"
                if mins_b != mins_f:   # 25.9 is not silently cut to 25
                    return False, f"ระยะเวลา (mins_to_boarding) ต้องเป็นจำนวนเต็มนาที (ได้รับ {mins_f:g})"
                lang_in = payload.get("lang")
                if lang_in not in (None, "") and lang_in not in sleep_coach.LANGS:
                    return False, (f"ไม่รู้จักภาษา (lang) '{_clean_name(lang_in)}' · เลือกจาก: "
                                   + ", ".join(sleep_coach.LANGS))
                nap_minutes = None
                kind = self.P["session"]["kind"]
                ses = self.P["session"]
                # Refuse what cannot be honoured instead of silently changing it (no invented flight, no clipping)
                if kind == "flight" and not flight:
                    return False, "ต้องระบุเลขเที่ยวบิน (flight_no) ก่อน Check-in"
                if kind not in ("flight", "alarm"):
                    hi = int(ses["max_minutes"] or 999)
                    if not 5 <= mins_b <= hi:
                        opts = "/".join(str(m) for m in ses.get("presets") or []) or f"5–{hi}"
                        return False, f"ระยะเวลา {mins_b} นาทีไม่ได้ · ต้องอยู่ระหว่าง 5–{hi} นาที (ตัวเลือก {opts} นาที)"
                treatments = ses.get("treatments") or {}
                tr_in = payload.get("treatment")
                if tr_in not in (None, "") and (not isinstance(tr_in, str) or tr_in not in treatments):
                    known = ", ".join(treatments) or "ไม่มี"
                    return False, f"ไม่รู้จักหัตถการ '{_clean_name(tr_in)}' · เลือกจาก: {known}"
                btime = btime or self._clock_in(mins_b)       # no time given: when the countdown actually ends
                min_flight = self.P["wake"]["window_min"] + self.P["winddown"]["minutes"] + 10
                if kind == "flight" and mins_b <= min_flight:
                    return False, (f"เหลือเวลาก่อนขึ้นเครื่อง {mins_b} นาที น้อยเกินไปสำหรับการนอน "
                                   f"(ต้องมากกว่า {min_flight} นาที เพื่อให้มีเวลาหลับและปลุกอย่างนุ่มนวล)")
                if kind == "alarm":                           # home: wake at a clock time
                    ses = self.P["session"]
                    alarm = alarm or ses.get("default_alarm") or "06:30"
                    try:
                        ah, am = (int(x) for x in alarm.split(":")[:2])
                    except ValueError:
                        return False, "รูปแบบเวลาปลุกต้องเป็น HH:MM"
                    if not (0 <= ah < 24 and 0 <= am < 60):
                        return False, "รูปแบบเวลาปลุกต้องเป็น HH:MM"
                    now_t = _lt()
                    secs = ((ah * 60 + am) * 60 - (now_t.tm_hour * 3600 + now_t.tm_min * 60 + now_t.tm_sec)) % 86400 or 86400
                    mins_b = max(1, round(secs * self.time_scale / 60))   # wall time to the alarm, on the ops clock
                    mins_b = min(int(ses["max_minutes"] or mins_b), mins_b)
                    flight = ses["tag"]
                    guest = guest_in or ses["person"]
                    btime = f"{ah:02d}:{am:02d}"
                elif not self._is_flight():                   # nap / shift break / recovery: length sets the deadline
                    nap_minutes = mins_b                      # range checked above
                    flight = ses["tag"]
                    guest = guest_in or "ไม่ระบุชื่อ"
                    btime = self._clock_in(mins_b)
                rec.update(
                    {
                        "status": "occupied",
                        "sim_profile": "zero_g_onset",
                        "guest_name": guest,
                        "flight_no": flight,
                        "boarding_time": btime,
                        "mins_to_boarding": mins_b,
                        "safety_lock": True,
                        "target_head_deg": BED_PRESETS[ses.get("checkin_bed", "flat")][0],
                        "target_knee_deg": BED_PRESETS[ses.get("checkin_bed", "flat")][1],
                        "note": ("เพิ่ง Check-in · เตียงราบ" if kind == "flight" else
                                 f"เข้านอน · ตั้งปลุก {btime} น." if kind == "alarm" else
                                 f"เริ่มพักฟื้น {nap_minutes} นาที" if kind == "appointment" else
                                 f"เริ่มพักงีบ {nap_minutes} นาที"),
                    }
                )
                rec["nap_minutes"] = nap_minutes
                rec["kss"] = None
                rec["sim_guest"] = payload.get("by") == "sim"
                rec["lang"] = lang_in or self.P.get("lang", "th")   # validated above
                rec["coach_n"], rec["coach_last"], rec["coach_state"], rec["awake_run_s"] = 0, None, None, 0.0
                self.ai_traces.pop(pid, None)
                rec["night"], rec["report"] = None, None
                rec.pop("sim_leave_at", None)
                rec["stay_id"] = f"{int(time.time() * 1000):x}"
                rec["pair_token"] = secrets.token_urlsafe(12)   # the QR on the pod carries it; one stay only
                rec.pop("last_pair_token", None)
                rec["manual_hold"] = {}
                rec.pop("zeep_override", None)
                rec["checkin_mono"] = time.monotonic()   # the app has ZEEP_FEED_STALE_S from now to send its first packet
                self.zsie.reset_pod(pid)          # the previous sleeper's AI settings and window are not yours
                rec["treatment"] = tr_in or None              # validated above
                self._init_pod_tracker(pid, rec)
                rec["session"] = None
                rec["controls"] = self._default_controls()
                self._arm_wake(rec, fresh=True)
                self._start_winddown(rec, pid)
                self._prepare_welcome(rec, pid)
                if self.P["privacy"]["show_revenue"]:
                    self.revenue_today_thb += self.P.get("currency", {}).get("price", 900)
                self._persist_pod(rec)
                if kind == "alarm":
                    msg = f"เข้านอน ตู้ {pid} · ตั้งปลุก {btime} น. (อีก {mins_b // 60} ชม. {mins_b % 60} นาที)"
                elif kind == "appointment":
                    tr = treatments.get(rec["treatment"])
                    msg = (f"เริ่มพักฟื้น {nap_minutes} นาที ตู้ {pid} · {'หลัง' + tr if tr else 'ไม่ได้ระบุหัตถการ'}"
                           f" · ครบเวลา {btime} น.")
                elif nap_minutes is not None:
                    msg = f"เริ่มพักงีบ {nap_minutes} นาที ตู้ {pid} · ปลุกเวลา {btime} น."
                else:
                    msg = f"Check-in สำเร็จ: {guest} (เที่ยวบิน {flight}) เข้าพักตู้ {pid}"
                self._record_event(pid, "CHECKIN", msg)
                return True, msg

            if op == "checkout":
                if rec.get("status") != "occupied":
                    return False, f"ตู้ {pid} ไม่มีผู้ใช้อยู่ (สถานะ {rec['status']}) · Check-out ได้เฉพาะตู้ที่มีคนพัก"
                # "I left" is the person's own word only from their paired app; a console request that says
                # by:"self" is still a console request and must confirm the pod is empty before UV-C follows.
                self_reported = payload.get("by") == "self" and channel == "app"
                if rec.get("wake_phase") not in ("awake", None) and not self_reported and not payload.get("confirm_left"):
                    phase_th = {"winddown": "กำลังเตรียมนอน", "sleep": "กำลังหลับ", "window": "กำลังหลับ (ช่วงรอปลุก)",
                                "waking": "กำลังถูกปลุก"}.get(rec.get("wake_phase"), rec.get("wake_phase"))
                    return False, (f"ตู้ {pid}: {self.P['session']['person']}ยังอยู่ในตู้ ({phase_th}) · "
                                   "ต้องยืนยันว่าออกจากตู้แล้วจริงก่อน เพราะขั้นต่อไปจะปิดประตูและอบ UV-C")
                self._save_session(rec, pid, None, "checkout_no_survey")
                prev_guest = rec["guest_name"] or self.P["session"]["person"]
                by_self = payload.get("by") == "self"
                rec["safety_lock"] = True
                rec.pop("bypass_until", None)
                rec.pop("sim_leave_at", None)
                rec.pop("zeep_override", None)    # the app user left; the pod returns to normal operation
                rec["stay_id"] = None
                rec["last_pair_token"] = rec.get("pair_token")   # its strap data still counts as "someone inside"
                rec["pair_token"] = None   # the phone loses control the moment the stay ends
                self.zsie.reset_pod(pid)
                rec.update(
                    {
                        "status": "cleaning",
                        "guest_name": None,
                        "flight_no": None,
                        "boarding_time": None,
                        "mins_to_boarding": None,
                        "target_head_deg": 0.0,
                        "target_knee_deg": 0.0,
                        "uvc_progress": 0,
                    }
                )
                self._arm_wake(rec)
                rec["session"] = None
                if self.P["turnover"] == "none":      # home: no housekeeping queue; door closes itself later
                    rec.update({"status": "available", "uvc_progress": 100, "note": "พร้อมใช้งาน"})
                    rec["controls"] = self._default_controls()
                    rec["controls"]["door"] = "open"
                    msg = f"จบการนอน ตู้ {pid} · พร้อมใช้งาน"
                else:
                    self._begin_housekeeping(rec)
                    nxt = "รอแม่บ้านเปลี่ยนชุดเครื่องนอน แล้วจึงอบ UV-C" if self.P["turnover"] == "housekeeping" else "ทำความสะอาดแล้วอบ UV-C"
                    msg = (f"{prev_guest} ออกจากตู้ {pid} เอง (แอป zeep) · {nxt}" if by_self
                           else f"Check-out {prev_guest} ออกจากตู้ {pid} · {nxt}")
                self._persist_pod(rec)
                self._record_event(pid, "CHECKOUT", msg)
                return True, msg

            if op == "start_uvc":
                ok, msg = self._start_uvc(rec, pid, "เจ้าหน้าที่")
                if not ok:
                    self._record_event(pid, "SAFETY_BLOCK", msg)
                    return False, msg
                return True, msg

            if op == "mark_ready":
                if rec["status"] != "cleaning" or rec["uvc_progress"] < 100:
                    return False, f"ตรวจรับตู้ {pid} ไม่ได้: ต้องเปลี่ยนชุดเครื่องนอนและอบ UV-C ให้ครบ 100% ก่อน (ตอนนี้ {rec['uvc_progress']}%)"
                rec["controls"] = self._default_controls()   # door closed, everything off
                rec.update(
                    {
                        "status": "available",
                        "guest_name": None,
                        "flight_no": None,
                        "boarding_time": None,
                        "mins_to_boarding": None,
                        "uvc_progress": 100,
                        "target_head_deg": 0.0,
                        "target_knee_deg": 0.0,
                        "safety_lock": True,
                        "note": "สะอาดผ่านเกณฑ์ พร้อมขายหน้าเคาน์เตอร์",
                    }
                )
                self._persist_pod(rec)
                msg = f"ตรวจรับตู้ {pid} พร้อม{'เปิดขาย' if self._is_flight() else 'ใช้งาน'}"
                self._record_event(pid, "READY", msg)
                return True, msg

            if op == "urgent_wake":
                ramp = self.P["wake"]["urgent_ramp_min"]
                if ramp is None:
                    return False, "โปรไฟล์นี้ไม่มีการเรียกปลุกด่วน"
                if rec["status"] != "occupied":
                    return False, "สั่งปลุกได้เฉพาะตู้ที่มีผู้ใช้งาน"
                self._start_wake(rec, pid, f"{self.P['wake']['escalate_to']}เรียกปลุกด่วน", ramp_min=ramp)
                bed = "และยกหัวเตียง" if self.P["privacy"]["show_health"] else ""   # the reply is console text too
                msg = f"เรียกปลุกด่วนตู้ {pid} · ไฟเต็ม{bed}ภายใน {ramp * 60:.0f} วินาที"
                self._record_event(pid, "URGENT_WAKE", msg)
                return True, msg

            if op == "boarding_wakeup":
                if rec["status"] != "occupied":
                    return False, f"สั่งปลุกได้เฉพาะตู้ที่มี{self.P['session']['person']}อยู่"
                self._start_wake(rec, pid, "เจ้าหน้าที่สั่งปลุก")
                bed = " + ยกหัวเตียง" if self.P["privacy"]["show_health"] else ""   # the reply is console text too
                msg = (f"สั่งปลุกตู้ {pid} ({rec['guest_name']} · {self._deadline(rec)}) ไฟค่อยๆ สว่าง{bed}ใน "
                       f"{rec.get('wake_ramp_min', self.P['wake']['ramp_min']):g} นาที")
                self._record_event(pid, "WAKEUP", msg)
                if payload.get("speak"):
                    threading.Thread(
                        target=self.run_medgemma_admin,
                        kwargs={"mode": "pod", "pod_id": pid, "speak": True},
                        daemon=True,
                    ).start()
                return True, msg

            if op == "set_angles":
                preset = payload.get("preset")
                if preset is not None:
                    if preset not in BED_PRESETS:
                        raise ValueError(f"ไม่รู้จักท่าเตียง preset ({', '.join(BED_PRESETS)})")
                    payload = {**payload, "head": BED_PRESETS[preset][0], "knee": BED_PRESETS[preset][1]}
                head = max(0.0, min(26.0, _finite(payload.get("head", 0.0), "head")))
                knee = max(0.0, min(18.0, _finite(payload.get("knee", 0.0), "knee")))
                v = rec.get("vitals", {})
                if rec["status"] != "occupied":
                    stopping = abs(head - rec["head_deg"]) < 0.5 and abs(knee - rec["knee_deg"]) < 0.5
                    if not stopping:
                        if self._controls(rec)["door"] != "open":
                            msg = f"ตู้ {pid}: ตู้ว่างขยับเตียงได้เมื่อเปิดประตูอยู่เท่านั้น (ต้องมองเห็นว่าไม่มีคนในตู้)"
                            self._record_event(pid, "SAFETY_BLOCK", msg)
                            return False, msg
                        if not payload.get("confirm_empty"):
                            return False, f"ตู้ {pid}: ยืนยันก่อนว่ามองแล้วไม่มีคนหรือสิ่งของในตู้"
                        self._record_event(pid, "SAFETY", f"ตู้ {pid}: ขยับเตียงตู้ว่าง · เจ้าหน้าที่ยืนยันแล้วว่าไม่มีคนในตู้")
                if rec["safety_lock"] and rec["status"] == "occupied":
                    if not v.get("sensor_contact", True):
                        msg = f"Safety Lock บล็อกตู้ {pid}: เซนเซอร์ข้อมือหลุด ห้ามขยับมอเตอร์ระยะไกล"
                        self._record_event(pid, "SAFETY_BLOCK", msg)
                        return False, msg
                    blocked = self._deep_sleep_block(rec, pid, head)
                    if blocked:
                        return False, blocked
                rec["target_head_deg"] = head
                rec["target_knee_deg"] = knee
                if rec["status"] == "occupied":
                    rec.setdefault("manual_hold", {})["bed"] = time.monotonic() + MANUAL_HOLD_S
                self._persist_pod(rec)
                msg = f"ปรับระดับเตียงตู้ {pid} -> ศีรษะ {head:.0f}°, เข่า {knee:.0f}°"
                self._record_event(pid, "ACTUATOR", msg,   # an occupied pod's angles are hidden on privacy sites
                                   private=f"ตู้ {pid}: ผู้ใช้ปรับตู้เอง" if rec["status"] == "occupied" else None)
                return True, msg

            if op == "sleep_coach":
                return self._start_coach(rec, pid, trigger="request")

            if op == "ai_think":
                return self._start_think(pid)

            if op == "pod_control":
                ok, msg = self._pod_control(rec, pid, payload)
                kind = {"ac": "ac", "ac_temp": "ac", "warm": "light", "brightness": "light"}.get(payload.get("key"))
                if ok and kind and rec["status"] == "occupied":
                    rec.setdefault("manual_hold", {})[kind] = time.monotonic() + MANUAL_HOLD_S
                return ok, msg

            if op == "survey":
                if not self.demo and channel != "app":
                    return False, "ไซต์จริง: แบบสอบถามมาจากแอป zeep ของผู้ใช้เท่านั้น เจ้าหน้าที่ตอบแทนไม่ได้"
                if rec.get("status") != "occupied":
                    return False, f"ส่งแบบสอบถามได้เฉพาะตู้ที่มี{self.P['session']['person']}อยู่"
                if rec.get("survey_done"):
                    return False, "ได้รับแบบสอบถามของรอบนี้แล้ว"
                if not rec.get("survey_pending"):   # answered early it would end the session before the real answer
                    return False, "แบบสอบถามเปิดให้ตอบหลังตื่นแล้วเท่านั้น · ตอนนี้ยังไม่ถึงเวลา"
                kind = self.P["check"]["kind"]

                def _int(k, lo, hi):
                    try:
                        v = int(payload.get(k))
                    except (TypeError, ValueError):
                        return None
                    return v if lo <= v <= hi else None

                if kind == "kss":
                    kss = _int("q_kss", 1, 9)
                    if kss is None:
                        return False, "เลือกระดับความง่วง (KSS 1–9) ก่อนบันทึก"
                    answers = {"q_kss": kss}
                    rec["kss"] = kss
                    fit = kss < KSS_SLEEPY
                    msg = f"ตู้ {pid}: ประเมินความง่วง KSS {kss}/9 · " + ("พร้อมกลับเข้าเวร" if fit else f"ยังง่วง แจ้ง{self.P['wake']['escalate_to']}")
                elif kind in ("refreshed", "comfort"):
                    q_ref = _int("q_refreshed", 1, 5)
                    if q_ref is None:
                        return False, "เลือกคะแนนก่อนบันทึก"
                    answers = {"q_refreshed": q_ref}
                    msg = (f"ตู้ {pid}: ความสบายหลังพักฟื้น {q_ref}/5" if kind == "comfort"
                           else f"ตู้ {pid}: ความสดชื่นหลังงีบ {q_ref}/5")
                else:
                    q_sleep, q_ref = _int("q_sleep", 1, 5), _int("q_refreshed", 1, 5)
                    q_temp = payload.get("q_temp")
                    if q_sleep is None or q_ref is None or q_temp not in ("cold", "ok", "hot"):
                        return False, "ตอบให้ครบทุกข้อก่อนบันทึก"
                    answers = {"q_sleep": q_sleep, "q_refreshed": q_ref, "q_temp": q_temp}
                    msg = f"ตู้ {pid}: ได้รับแบบสอบถามหลังตื่น (หลับดี {q_sleep}/5 · สดชื่น {q_ref}/5 · อุณหภูมิ {q_temp})"
                self._save_session(rec, pid, answers, "survey")
                rec["survey_done"] = True
                rec["survey_pending"] = False
                self._record_event(pid, "SURVEY", msg)
                return True, msg

            if op == "ai_auto":
                self.zsie.auto[pid] = bool(payload.get("value"))
                msg = f"ตู้ {pid}: Zeep AI ปรับอัตโนมัติ {'เปิด' if self.zsie.auto[pid] else 'ปิด'}"
                self._record_event(pid, "AI", msg)
                return True, msg

            if op == "ai_apply":
                acts = self.zsie.recommend(rec, rec.get("vitals", {}), self._controls(rec))
                act = next((a for a in acts if a["id"] == payload.get("action_id")), None)
                if not act or not act["action"]:
                    return False, "คำแนะนำนี้ไม่มีแล้ว (สภาวะเปลี่ยน) หรือไม่มีคำสั่งให้ทำ"
                if not act["safe"]:
                    msg = f"ตู้ {pid}: Safety Rule ปฏิเสธคำแนะนำ AI — {act['rule']}"
                    self._record_event(pid, "SAFETY_BLOCK", msg)
                    return False, msg
                return self._execute_ai(rec, pid, act)

            if op == "toggle_safety":
                if rec["safety_lock"] and not self.P["ui"]["bypass"]:
                    msg = f"ตู้ {pid}: โปรไฟล์นี้ไม่อนุญาตให้ปิด Safety Lock จากหน้าจอ (ติดต่อผู้ดูแลระบบ/ช่าง)"
                    self._record_event(pid, "SAFETY_BLOCK", msg)
                    return False, msg
                rec["safety_lock"] = not rec["safety_lock"]
                if rec["safety_lock"]:
                    rec.pop("bypass_until", None)
                else:
                    rec["bypass_until"] = time.monotonic() + BYPASS_MAX_S
                self._persist_pod(rec)
                state_str = ("ON (ปกติ)" if rec["safety_lock"]
                             else f"BYPASS (ปลดล็อกฉุกเฉินโดย Admin · ล็อกคืนอัตโนมัติใน {BYPASS_MAX_S // 60} นาที)")
                msg = f"เปลี่ยนสถานะ Safety Interlock ตู้ {pid} -> {state_str}"
                self._record_event(pid, "SAFETY", msg)
                return True, msg

            if op == "toggle_maintenance":
                if rec["status"] == "occupied":
                    return False, f"ต้องจบการใช้งานของ{self.P['session']['person']}ก่อนปิดซ่อมบำรุง"
                if rec["status"] == "maintenance":
                    if (rec.get("uvc_progress") or 0) >= 100 or self.P["turnover"] == "none":
                        rec["status"], rec["note"] = "available", "เปิดใช้งานปกติ"
                    else:   # a technician was inside: clean + UV-C before anyone sleeps here again
                        rec["status"] = "cleaning"
                        self._begin_housekeeping(rec)
                        rec["note"] = "ซ่อมเสร็จ · ต้องทำความสะอาดและอบ UV-C ก่อนเปิดใช้"
                else:
                    rec["status"], rec["note"] = "maintenance", "ปิดซ่อมบำรุงโดยฝ่ายช่าง"
                rec["target_head_deg"] = 0.0
                rec["target_knee_deg"] = 0.0
                self._persist_pod(rec)
                msg = f"เปลี่ยนสถานะตู้ {pid} -> {rec['status'].upper()}"
                self._record_event(pid, "MAINT", msg)
                return True, msg

            if op == "simulate_incident":
                if not self.demo:
                    return False, "ไซต์จริงไม่มีเครื่องมือจำลองเหตุการณ์ (เปิดได้เฉพาะโหมด demo)"
                if rec["status"] != "occupied":
                    return False, "จำลองเหตุการณ์สรีรวิทยาได้เฉพาะตู้ที่มีผู้เข้าพัก"
                if rec.get("zeep_override"):
                    return False, f"ตู้ {pid} รับข้อมูลจริงจากแอป zeep อยู่ · ห้ามเขียนทับด้วยข้อมูลจำลอง"
                inc = payload.get("incident", "snore_distress")
                if inc in POD_PROFILES:
                    rec["zeep_override"] = None
                    rec["sim_profile"] = inc
                    if inc == "deep_sleep":
                        rec["target_head_deg"], rec["target_knee_deg"] = 0.0, 0.0
                    elif inc == "zero_g_onset":
                        rec["target_head_deg"], rec["target_knee_deg"] = 6.0, 10.0
                    self._persist_pod(rec)
                    msg = f"จำลองสภาวะ '{inc}' บนตู้ {pid}"
                    self._record_event(pid, "SIM", msg)
                    return True, msg

        return False, f"ไม่รู้จักคำสั่ง {op}"

    def ingest_zeep_payload(self, payload: dict, simulated: bool = False) -> tuple[bool, str]:
        """Receive live 8-sensor + sleep-stage telemetry pushed from the paired zeep app.
        The pod's pairing token of the current stay is the credential, exactly as on /api/app/action.
        simulated=True is for an in-process script (demo_story): the readings show as ZEEP_SIM and teach the AI
        nothing. It is a keyword argument, never read from the payload, so HTTP can only send real data."""
        pid = str(payload.get("pod_id") or "").strip().upper()
        if not pid:
            return False, "ต้องระบุ pod_id"
        token = payload.get("pair_token")
        with self.lock:
            rec = self.pods.get(pid)
            if not rec:
                return False, f"ไม่พบรหัสตู้นอน {pid}"
            if not (rec["status"] == "occupied" and _token_ok(token, rec.get("pair_token"))):
                # A pod under UV-C / maintenance never becomes "occupied" by telemetry. But a strap still
                # worn under the stay that just ended is evidence someone is inside: UV-C waits for it.
                if _token_ok(token, rec.get("last_pair_token")) and payload.get("contact", True) is not False:
                    rec["contact_seen_mono"] = time.monotonic()
                return False, PAIR_REFUSED
        try:
            ov = _parse_zeep_telemetry(payload)
        except OutOfRange as exc:   # well-formed but implausible: refused (409); malformed raises on (400)
            return False, f"ข้อมูลจากแอป zeep ไม่ถูกต้อง: {exc}"
        co2_val, temp_val, apnea_val, snore_val = ov["co2_ppm"], ov["temp_c"], ov["apnea_events"], ov["snore_db"]
        with self.lock:
            if rec["status"] != "occupied" or not _token_ok(token, rec.get("pair_token")):
                return False, PAIR_REFUSED   # the stay ended while this packet was being parsed
            rec["zeep_override"] = {"ts_mono": time.monotonic(), **ov, "simulated": bool(simulated)}
            if ov["contact"]:
                rec["contact_seen_mono"] = rec["zeep_override"]["ts_mono"]

            actions = []
            if co2_val >= 900 or temp_val >= 24.8:
                actions.append(f"เปิดพัดลมเติมอากาศลด CO2 ({co2_val} ppm / {temp_val:.1f}°C)")
            if ((apnea_val >= SNORE_APNEA_EVENTS or (snore_val is not None and snore_val >= SNORE_DB))
                    and self.P["privacy"]["show_health"]):
                # the bed itself is moved by _sleep_bed_adjust on the next tick, which waits for N3/REM so the
                # adjustment does not wake the sleeper (moving it here bypassed that rule and the session count)
                actions.append("ตรวจพบเสียงกรน/หยุดหายใจ · ระบบจะยกหัวเตียงช้าๆ ในช่วงหลับลึก")
            # settings the person changed over Bluetooth (phone -> pod directly) come back here, so the
            # staff screen shows the real cabin and the AI does not undo a person's own choice
            bt = ov["controls"]   # validated above: a dict or None
            if bt:
                changed, refused = self._apply_bt_controls(rec, bt)
                if changed:
                    actions.append("ผู้ใช้ปรับผ่าน Bluetooth: " + ", ".join(changed))
                if refused:
                    actions.append("ไม่รับคำสั่ง: " + ", ".join(refused))
            rec["note"] = "ซิงก์ข้อมูลสดจากแอป zeep (" + (", ".join(actions) if actions else "สภาวะปกติ") + ")"
            self._persist_pod(rec)

        score = "-" if ov["sleep_score"] is None else ov["sleep_score"]
        msg = f"รับข้อมูลสดจากแอป zeep เข้าตู้ {pid} สำเร็จ (Score {score}, CO2 {co2_val} ppm)"
        # the app pushes every few seconds: log the first push, any change in what the system does about it,
        # and otherwise at most every 5 minutes, so snoring / coaching events are not pushed out of the audit list
        with self.lock:
            sig = rec.get("note")
            now = time.monotonic()
            if sig != rec.get("zeep_log_sig") or now - rec.get("zeep_log_at", 0) >= ZEEP_LOG_EVERY_S:
                rec["zeep_log_sig"], rec["zeep_log_at"] = sig, now
                self._record_event(pid, "ZEEP_SYNC", msg,
                                   private=f"รับข้อมูลสดจากแอป zeep เข้าตู้ {pid} สำเร็จ (CO2 {co2_val} ppm)")
        return True, msg

    # ---------------- Snapshot & MedGemma 2 Fleet/Pod AI ----------------
    def _alert_reason_view(self, v: dict) -> str:
        """The alert text a console may show: physiology is replaced where privacy.show_health is off."""
        if self.P["privacy"]["show_health"] or v.get("alert_cause") not in HEALTH_CAUSES:
            return v.get("alert_reason", "")
        if v.get("alert_level") == "critical":
            return "แจ้งเตือนด่วนในตู้ · ให้เข้าไปตรวจดูทันที (รายละเอียดสุขภาพซ่อนตามนโยบายความเป็นส่วนตัว)"
        return "มีแจ้งเตือนในตู้ · รายละเอียดสุขภาพซ่อนตามนโยบายความเป็นส่วนตัว"

    def build_fleet_summary_tool(self) -> dict:
        show_health = self.P["privacy"]["show_health"]
        with self.lock:
            by_airport = {}
            counts = {"total": len(self.pods), "occupied": 0, "available": 0, "cleaning": 0, "maintenance": 0, "alerts": 0}
            active_alerts = []

            for ap in self.sites:
                by_airport[ap["code"]] = {"name": ap["name"], "total": ap["count"], "occupied": 0, "available": 0, "alerts": 0}

            for pid, rec in self.pods.items():
                st = rec["status"]
                counts[st] = counts.get(st, 0) + 1
                ap_bucket = by_airport.setdefault(   # a live stay kept from an older site layout still counts
                    rec["airport_code"], {"name": rec["airport_name"], "total": 0, "occupied": 0, "available": 0, "alerts": 0})
                if st == "occupied":
                    ap_bucket["occupied"] += 1
                elif st == "available":
                    ap_bucket["available"] += 1

                v = rec.get("vitals", {})
                al = v.get("alert_level", "none")
                if al in ("critical", "warning", "boarding"):
                    if al != "boarding":
                        counts["alerts"] += 1
                        ap_bucket["alerts"] += 1
                    active_alerts.append(
                        {
                            "pod_id": pid,
                            "airport": rec["airport_code"],
                            "guest": rec["guest_name"],
                            "flight": rec["flight_no"],
                            "mins_to_boarding": rec["mins_to_boarding"],
                            "bpm": v.get("bpm") if show_health else None,
                            "spo2": v.get("spo2") if show_health else None,
                            "alert_level": al,
                            "reason": self._alert_reason_view(v),
                        }
                    )

            return {
                "counts": counts,
                "occupancy_percent": round(100 * counts["occupied"] / max(1, len(self.pods))),
                "revenue_today_thb": self.revenue_today_thb if self.P["privacy"]["show_revenue"] else None,
                "airports": by_airport,
                "active_alerts": active_alerts,
            }

    def _fleet_summary_text(self) -> str:
        """Deterministic shift summary from the real counts, used when MedGemma returns nothing."""
        d = self.build_fleet_summary_tool()
        c = d["counts"]
        lines = [f"สรุปจากข้อมูลระบบ (MedGemma ไม่ได้ตอบในรอบนี้) · {c['total']} ตู้",
                 f"ใช้งาน {c['occupied']} · ว่าง {c['available']} · ทำความสะอาด {c.get('cleaning', 0)}"
                 f" · ซ่อมบำรุง {c.get('maintenance', 0)} · เคสด่วน {c['alerts']}"]
        if len(d["airports"]) > 1:
            lines.append(" · ".join(f"{k} ใช้ {v['occupied']}/{v['total']}" + (f" ด่วน {v['alerts']}" if v["alerts"] else "")
                                    for k, v in d["airports"].items()))
        urgent = [a for a in d["active_alerts"] if a["alert_level"] == "critical"]
        urgent += [a for a in d["active_alerts"] if a["alert_level"] == "warning"]
        for a in urgent[:6]:
            lines.append(f"- {a['pod_id']}: {a['reason']}")
        if not urgent:
            lines.append("ไม่มีเคสด่วนตอนนี้")
        return "\n".join(lines)

    def build_fleet_summary_for_ai(self) -> dict:
        """Same numbers as the dashboard, in the vocabulary of this deployment (no flight words outside airports)."""
        s = self.build_fleet_summary_tool()
        flight = self._is_flight()
        alerts = []
        for a in s["active_alerts"]:
            b = {"pod_id": a["pod_id"], "site": a["airport"], "minutes_left": a["mins_to_boarding"],
                 "bpm": a["bpm"], "spo2": a["spo2"], "reason": a["reason"],
                 # "boarding" is the internal code for the wake window
                 "alert_level": a["alert_level"] if flight or a["alert_level"] != "boarding" else "wake_window"}
            if flight:
                b["flight"] = a["flight"]
            if self.P["voice"].get("say_name"):
                b["person"] = a["guest"]       # shared workplaces: the AI summary names nobody
            alerts.append(b)
        out = {"counts": s["counts"], "occupancy_percent": s["occupancy_percent"], "sites": s["airports"],
               "active_alerts": alerts}
        if self.P["privacy"]["show_revenue"]:
            out["revenue_today_thb"] = s["revenue_today_thb"]
        return out

    def build_pod_detail_tool(self, pod_id: str) -> dict:
        with self.lock:
            rec = self.pods.get(pod_id)
            if not rec:
                return {"error": f"pod {pod_id} not found"}
            ses = self.P["session"]
            out = {
                "pod_id": rec["pod_id"],
                "site": rec["airport_name"],
                "zone": rec["zone"],
                "status": rec["status"],
                "person": rec["guest_name"] if self.P["voice"].get("say_name") else None,
                "session": ses["deadline_word"],
                "deadline_clock": rec["boarding_time"],
                "minutes_left": rec["mins_to_boarding"],
                **({k: rec[k] for k in ("head_deg", "knee_deg")} if self.P["privacy"]["show_health"] else {}),
                "safety_lock": rec["safety_lock"],
                "vitals": ({**rec.get("vitals", {}), **({"alert_level": "wake_window"}
                            if not self._is_flight() and rec.get("vitals", {}).get("alert_level") == "boarding" else {})}
                           if self.P["privacy"]["show_health"] else "hidden by privacy policy"),
                "safety_contract": get_bed_safety_interlock_contract(),
            }
            if self._is_flight():
                out["flight_no"] = rec["flight_no"]
            return out

    def run_medgemma_admin(self, mode: str = "fleet", pod_id: str | None = None, speak: bool = False):
        with self.lock:
            if self.ai_busy:
                return
            self.ai_busy = True
            self.ai_mode = mode
            self.ai_target_pod = pod_id

        # The AI is told where the pods are, who is inside and who reads the answer (deployment profile),
        # so it never talks about flights to someone asleep at home.
        ai = self.P["ai"]
        fleet_tool = "get_nationwide_airport_fleet_summary" if self._is_flight() else "get_fleet_summary"
        tools = copy.deepcopy(ADMIN_TOOLS_SCHEMA)
        if not self._is_flight():
            tools[0]["function"]["name"] = fleet_tool
            tools[0]["function"]["description"] = (
                f"Fetch occupancy by site and active alerts for all {len(self.pods)} pods of this deployment ({ai['place']}).")
            tools[1]["function"]["description"] = "Fetch status, time left and actuator angles for a specific pod_id."
            tools[1]["function"]["parameters"]["properties"]["pod_id"]["description"] = f"Pod ID such as {next(iter(self.pods))}"
        tool_dispatch = {
            fleet_tool: self.build_fleet_summary_for_ai,
            "get_pod_telemetry_detail": lambda pod_id=next(iter(self.pods)): self.build_pod_detail_tool(pod_id),
        }
        forbid = f" {ai['forbid']}" if ai["forbid"] else ""

        if mode == "pod" and pod_id:
            sys_prompt = (
                f"คุณคือผู้ช่วย AI ของ{ai['place']} ผู้ที่อยู่ในตู้คือ{ai['person']} "
                "กติกา: 1. เรียกใช้ get_pod_telemetry_detail สำหรับรหัสตู้ที่ระบุก่อนตอบเสมอ "
                f"2. หากเป็นการพูดประกาศในตู้ ให้พูดภาษาไทยสุภาพ นุ่มนวล 2-3 ประโยค {ai['speak']} "
                f"โดยไม่ใช้สัญลักษณ์ Markdown ทุกชนิด{forbid}"
            )
            user_prompt = f"ช่วยดึงข้อมูลตู้ {pod_id} แล้วสรุปสถานการณ์หรือคำพูดในตู้อย่างนุ่มนวลให้หน่อยครับ"
        else:
            if self.P["ui"]["layout"] == "home":
                sys_prompt = (
                    f"คุณคือผู้ช่วย AI ของ{ai['place']} คุยกับ{ai['reader']}แบบเป็นกันเอง "
                    f"กติกา: 1. เรียกใช้ {fleet_tool} ก่อนตอบเสมอ ห้ามเดาตัวเลขเอง "
                    "2. สรุปสั้นๆ 2-4 ประโยคว่าแต่ละตู้ตอนนี้มีใครนอนอยู่ นอนเป็นอย่างไร จะตื่นอีกกี่นาที และมีอะไรที่ควรดูแลไหม "
                    "ห้ามพูดถึงอัตราการใช้งาน เปอร์เซ็นต์การเข้าพัก หรือรายได้ เขียนเป็นข้อความธรรมดา ห้ามใช้สัญลักษณ์ Markdown ทุกชนิด"
                    f"{forbid}"
                )
            else:
                sys_prompt = (
                    f"คุณคือผู้ช่วย AI สรุปภาพรวมตู้นอนของ{ai['place']} {len(self.pods)} ตู้ สำหรับ{ai['reader']} "
                    f"กติกา: 1. เรียกใช้ {fleet_tool} ก่อนตอบเสมอ ห้ามเดาตัวเลขเอง "
                    "2. สรุปสั้นๆ กระชับ ชัดเจน: ภาพรวมการใช้งานแยกตามสถานที่ และรายการตู้ที่มีแจ้งเตือนด่วนเรียงตามความสำคัญ "
                    "เขียนเป็นข้อความธรรมดาแบ่งบรรทัดได้ ห้ามใช้สัญลักษณ์ Markdown เช่น * # ** ทุกชนิด"
                    f"{forbid}"
                )
            user_prompt = f"สรุปภาพรวมตู้นอน {len(self.pods)} ตู้และเคสที่ต้องดูแลตอนนี้หน่อยครับ"

        if self.P.get("lang") == "en":
            sys_prompt += " Answer in English only."
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ]

        try:
            t0 = time.perf_counter()
            eval_tok = 0
            eval_ns = 0
            final_text = ""

            for _ in range(4):
                resp = call_ollama_chat(
                    messages,
                    model=self.ollama_model,
                    url=self.ollama_url,
                    tools=tools,
                    num_predict=1024,
                )
                eval_tok += int(resp.get("eval_count") or 0)
                eval_ns += int(resp.get("eval_duration") or 0)
                msg = resp.get("message", {})
                messages.append(msg)
                tcalls = msg.get("tool_calls") or []
                if not tcalls:
                    final_text = (msg.get("content") or "").strip()
                    break
                for tc in tcalls:
                    fn = tc.get("function", {})
                    fname = fn.get("name", "")
                    fargs = fn.get("arguments") or {}
                    if isinstance(fargs, str):
                        try:
                            fargs = json.loads(fargs)
                        except Exception:
                            fargs = {}
                    if fname == "get_pod_telemetry_detail":
                        res = self.build_pod_detail_tool(fargs.get("pod_id") or pod_id or next(iter(self.pods)))
                    elif fname in tool_dispatch:
                        res = tool_dispatch[fname]()
                    else:
                        res = {"error": f"unknown tool {fname}"}
                    messages.append(
                        {"role": "tool", "name": fname, "content": json.dumps(res, ensure_ascii=False)}
                    )

            if not final_text:
                # Measured: on the 100-pod airport summary the model sometimes burns the whole token budget and
                # returns empty content (before the cap this hung until the 180 s timeout). Ask once more for
                # plain text with no tools, then fall back to a summary computed from the real numbers.
                messages.append({"role": "user", "content": "ตอบเป็นข้อความสรุปสั้นๆ ตอนนี้เลย ไม่ต้องเรียกเครื่องมือเพิ่ม"})
                resp = call_ollama_chat(messages, model=self.ollama_model, url=self.ollama_url, num_predict=700)
                eval_tok += int(resp.get("eval_count") or 0)
                eval_ns += int(resp.get("eval_duration") or 0)
                final_text = ((resp.get("message") or {}).get("content") or "").strip()
            if not final_text and mode == "fleet":
                final_text = self._fleet_summary_text()

            elapsed_s = round(time.perf_counter() - t0, 2)
            tok_s = round(eval_tok / (eval_ns / 1e9), 1) if eval_ns > 0 else 0.0

            audio_ready = False
            if speak and final_text:
                spoken_clean = clean_text_for_tts(final_text)
                tmp_audio = self.audio_path.with_suffix(".tmp.mp3")
                try:
                    import asyncio
                    import edge_tts

                    async def _edge():
                        await edge_tts.Communicate(
                            spoken_clean, voice="th-TH-PremwadeeNeural", rate="-4%"
                        ).save(str(tmp_audio))

                    asyncio.run(_edge())
                    tmp_audio.replace(self.audio_path)
                    audio_ready = True
                except Exception:
                    try:
                        from gtts import gTTS

                        gTTS(text=spoken_clean, lang="th", slow=False).save(str(tmp_audio))
                        tmp_audio.replace(self.audio_path)
                        audio_ready = True
                    except Exception as exc:   # no voice is not a failed analysis: keep the text
                        _rm(tmp_audio)
                        self._record_event(pod_id or "SYSTEM", "AI", f"สร้างเสียงสรุปไม่สำเร็จ (TTS ต้องต่ออินเทอร์เน็ต): {exc.__class__.__name__} · แสดงเป็นข้อความแทน")

            with self.lock:
                self.ai_report = final_text
                self.ai_latency_s = elapsed_s
                self.ai_tok_s = tok_s
                if audio_ready:
                    self.ai_audio_version += 1
                self.ai_busy = False

            self._record_event(
                pod_id or "FLEET",
                "MEDGEMMA",
                f"ผู้ช่วย AI (MedGemma 2) สรุปเสร็จใน {elapsed_s:.0f} วินาที",
            )
        except Exception as exc:
            with self.lock:
                self.ai_busy = False
                self.ai_report = f"เรียก MedGemma 2 ไม่สำเร็จ: {exc}"

    def snapshot(self, selected_pod_id: str | None = None) -> dict:
        summary = self.build_fleet_summary_tool()
        with self.lock:
            pods_brief = []
            for pid, rec in self.pods.items():
                v = rec.get("vitals", {})
                pods_brief.append(
                    {
                        "pod_id": pid,
                        "airport_code": rec["airport_code"],
                        "zone": rec["zone"],
                        "status": rec["status"],
                        "sim_profile": rec["sim_profile"],
                        "guest_name": rec["guest_name"],
                        "flight_no": rec["flight_no"],
                        "boarding_time": rec["boarding_time"],
                        "mins_to_boarding": rec["mins_to_boarding"],
                        "wake_phase": rec.get("wake_phase"),
                        "overtime_min": int(rec.get("overtime_min") or 0) if rec.get("wake_escalate") else 0,
                        "survey_pending": bool(rec.get("survey_pending")),
                        "coach_state": rec.get("coach_state"),
                        "app_link": self._app_link(rec),
                        "sleep_help": self._sleep_help(rec),
                        "ai_trace": (self.ai_traces.get(pid) or {}).get("status")
                                    if (self.ai_traces.get(pid) or {}).get("stay_id") == rec.get("stay_id") else None,
                        "lang": rec.get("lang"),
                        "report": rec.get("report"),
                        "welcome_done": bool(rec.get("welcome_done")),
                        "survey_done": bool(rec.get("survey_done")),
                        "announce_ver": int(rec.get("announce_ver") or 0),
                        "treatment": rec.get("treatment"),
                        "wake_progress": round(rec.get("wake_progress", 0.0), 2),
                        "safety_lock": rec["safety_lock"],
                        "head_deg": round(rec["head_deg"], 1),
                        "knee_deg": round(rec["knee_deg"], 1),
                        "target_head_deg": round(rec["target_head_deg"], 1),
                        "target_knee_deg": round(rec["target_knee_deg"], 1),
                        "uvc_progress": rec["uvc_progress"],
                        "note": rec["note"],
                        "bpm": v.get("bpm", 0),
                        "spo2": v.get("spo2", 0),
                        "rmssd_ms": v.get("rmssd_ms"),
                        "z_mad": v.get("z_mad"),
                        "baseline_bpm": v.get("baseline_bpm"),
                        "resp_rpm": v.get("resp_rpm", 0.0),
                        "snore_db": v.get("snore_db", 28.0),
                        "noise_dba": v.get("noise_dba"),
                        "temp_c": v.get("temp_c", 24.0),
                        "humidity_rh": v.get("humidity_rh", 56),
                        "co2_ppm": v.get("co2_ppm", 500),
                        "light_lux": v.get("light_lux", 1.2),
                        "apnea_events": v.get("apnea_events", 0),
                        "sleep_score": v.get("sleep_score", 0),
                        "stage_code": v.get("stage_code", "—"),
                        "stages_pct": v.get("stages_pct"),
                        "vent_stage": v.get("vent_stage", 0),
                        "source_tag": v.get("source_tag", "POD_SIM"),
                        "sensor_contact": v.get("sensor_contact", False),
                        "sleep_state": v.get("sleep_state", ""),
                        "advisory": v.get("advisory", ""),
                        "alert_level": v.get("alert_level", "none"),
                        "alert_reason": self._alert_reason_view(v),
                        "pod_light": v.get("pod_light", "#38bdf8"),
                        "latent": v.get("latent"),
                    }
                )

            if not self.P["privacy"]["show_health"]:
                for b in pods_brief:
                    for k in HEALTH_KEYS:
                        b[k] = None
                    if b["status"] == "occupied":   # the snoring head raise would show in the angles
                        for k in BED_ANGLE_KEYS:
                            b[k] = None
                    b["kss"] = self.pods[b["pod_id"]].get("kss")
            if selected_pod_id in self.pods:
                sel_id = selected_pod_id
            else:   # first resting pod of this profile's sites, else the first pod
                sel_id = next((k for k, r in self.pods.items() if r["status"] == "occupied"), next(iter(self.pods)))
            sel_history = list(self.histories.get(sel_id, ()))

            return {
                "server_time": time.strftime("%H:%M:%S", _lt()),
                "demo": bool(getattr(self, "demo", True)),
                "airports_meta": self.sites,
                "summary": summary,
                "pods": pods_brief,
                "selected_pod_id": sel_id,
                "selected_history": sel_history if self.P["privacy"]["show_health"] else [],
                "profile": public_view(self.P),
                "selected_controls": self._controls_view(self.pods[sel_id]),
                "selected_announcement": {
                    "ver": int(self.pods[sel_id].get("announce_ver") or 0),
                    "state": self.pods[sel_id].get("announce_state"),
                    "kind": self.pods[sel_id].get("announce_kind") or "welcome",
                    "text": self.pods[sel_id].get("announce_text"),
                },
                "selected_ai": (self.zsie.view(sel_id, self.pods[sel_id], self.pods[sel_id].get("vitals", {}),
                                               self._controls(self.pods[sel_id]))
                                if self.P["features"]["ai"] and self.P["privacy"]["show_health"] else None),
                "audit_log": list(self.audit_log)[:20],
                "story": self.story.view() if self.story else None,
                "medgemma": {
                    "busy": self.ai_busy,
                    "mode": self.ai_mode,
                    "target_pod": self.ai_target_pod,
                    "report": self.ai_report,
                    "audio_version": self.ai_audio_version,
                    "latency_s": self.ai_latency_s,
                    "tok_s": self.ai_tok_s,
                },
            }


MAX_BODY_BYTES = 64 * 1024        # a larger POST body is refused with 413 before it is read
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def _host_name(host_header: str) -> str:
    """'127.0.0.1:8780' -> '127.0.0.1', '[::1]:8780' -> '[::1]', 'LocalHost' -> 'localhost'."""
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return h[:h.find("]") + 1] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def allowed_hosts(bind_host: str, extra: list[str] | None = None) -> frozenset[str]:
    """Host header values this server answers (DNS-rebinding guard): loopback, the bind address, --allow-host."""
    names = {*LOOPBACK_HOSTS, bind_host, *(extra or [])}
    return frozenset(f"[{n}]" if ":" in n and not n.startswith("[") else n.lower() for n in names if n)


def make_handler(fleet: FleetManager, hosts: frozenset[str] = frozenset(LOOPBACK_HOSTS)):
    class AdminHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _host_refused(self) -> bool:
            """A page on another site can resolve its own name to 127.0.0.1 (DNS rebinding); the browser then
            sends that name in Host. Every request, GET included, must name this server."""
            if _host_name(self.headers.get("Host") or "") in hosts:
                return False
            self._send_json({"ok": False, "message": "host not allowed"}, status=403)
            return True

        def _send_json(self, obj: dict, status: int = 200):
            raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            if "gzip" in (self.headers.get("Accept-Encoding") or "") and len(raw) > 1024:
                raw = gzip.compress(raw, compresslevel=3)
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_asset(self, rel: str):
            # Static, cacheable 3D assets (e.g. the ZEEP Pod A mesh pack); no path traversal.
            target = (ASSETS_DIR / rel).resolve()
            if ASSETS_DIR.resolve() not in target.parents or not target.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            gz_ok = "gzip" in (self.headers.get("Accept-Encoding") or "")
            key = (str(target), target.stat().st_mtime, gz_ok)
            body = _ASSET_CACHE.get(key)
            if body is None:
                raw = target.read_bytes()
                body = gzip.compress(raw, compresslevel=6) if gz_ok else raw
                _ASSET_CACHE[key] = body
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "public, max-age=86400")
            if gz_ok:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self._host_refused():
                return
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            qpod = qs.get("pod", [""])[0].strip().upper()   # every GET pod id: "f15-01" is F15-01, as on POST
            if parsed.path in ("/", "/index.html"):
                body = HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                    body = gzip.compress(body, compresslevel=6)
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif parsed.path.startswith("/assets/"):
                self._send_asset(parsed.path[len("/assets/"):])
            elif parsed.path == "/api/fleet/state":
                self._send_json(fleet.snapshot(selected_pod_id=qpod or None))
            elif parsed.path == "/api/ai/trace":
                self._send_json(fleet.ai_trace_view(qpod))
            elif parsed.path == "/api/pod/pairing":
                info = fleet.pairing_info(qpod)
                if not info:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self._send_json(info)
            elif parsed.path == "/api/pod/announcement":
                pid = qpod
                kind = qs.get("kind", ["welcome"])[0]
                if kind not in ("welcome", "wake", "wake_early", "coach", "report"):
                    self.send_error(HTTPStatus.BAD_REQUEST)
                    return
                stay = (fleet.pods.get(pid) or {}).get("stay_id")
                path = ANNOUNCE_DIR / f"{pid}_{stay}_{kind}.mp3"
                if pid not in fleet.pods or not stay or not path.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                raw = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif parsed.path == "/api/pod/audio":
                if not fleet.audio_path.exists():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                raw = fleet.audio_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self):
            if self._host_refused():
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path not in ("/api/fleet/action", "/api/zeep/ingest", "/api/app/action"):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            # CSRF guard: a JSON content type forces a CORS preflight, and a cross-site Origin is refused.
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                self._send_json({"ok": False, "message": "ต้องส่งเป็น application/json"}, status=415)
                return
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlparse(origin).netloc != (self.headers.get("Host") or ""):
                self._send_json({"ok": False, "message": "cross-origin request refused"}, status=403)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._send_json({"ok": False, "message": "คำขอไม่ถูกต้อง: Content-Length"}, status=400)
                return
            if length > MAX_BODY_BYTES:
                self.close_connection = True   # the unread body must not be parsed as the next request
                self._send_json({"ok": False, "message": f"ข้อมูลใหญ่เกิน {MAX_BODY_BYTES // 1024} KiB"}, status=413)
                return
            try:
                if length < 0:
                    raise ValueError("Content-Length")
                payload = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
                if not isinstance(payload, dict):
                    raise ValueError("body must be a JSON object")
                if parsed.path == "/api/zeep/ingest":
                    ok, msg = fleet.ingest_zeep_payload(payload)
                    # the phone gets its own pod back at most, never the fleet (other guests, flights, vitals, log)
                    pid = str(payload.get("pod_id") or "").strip().upper()
                    self._send_json({"ok": ok, "message": msg, "pod": fleet.app_view(pid) if ok else None},
                                    status=200 if ok else 403 if msg == PAIR_REFUSED else 409)
                    return
                elif parsed.path == "/api/app/action":
                    ok, msg = fleet.app_action(payload)
                    # the phone gets its own pod's controls back, never the staff console's fleet snapshot
                    pid = str(payload.get("pod_id") or "").strip().upper()
                    view = fleet.app_view(pid) if ok else None
                    self._send_json({"ok": ok, "message": msg, "pod": view}, status=200 if ok else 403 if msg == PAIR_REFUSED else 409)
                    return
                else:
                    ok, msg = fleet.admin_action(payload)
            except (ValueError, TypeError, KeyError, AttributeError) as exc:   # bad input: always a JSON reply
                # Our own validation messages are Thai and name the field; Python's own text ("invalid literal
                # for int()") is logged here and never sent to the client.
                print(f"[http] {parsed.path} bad input: {exc!r}", file=sys.stderr)
                own = isinstance(exc, ValueError) and any("\u0e00" <= ch <= "\u0e7f" for ch in str(exc))
                self._send_json({"ok": False, "message": f"คำขอไม่ถูกต้อง: {exc}" if own
                                 else "คำขอไม่ถูกต้อง: ข้อมูลไม่ครบหรือผิดรูปแบบ"}, status=400)
                return
            except Exception as exc:   # noqa: BLE001 - a bug must still answer, not drop the connection
                print(f"[http] {parsed.path} failed: {exc!r}", file=sys.stderr)
                self._send_json({"ok": False, "message": "เกิดข้อผิดพลาดภายในเซิร์ฟเวอร์"}, status=500)
                return
            sel = str(payload.get("pod_id") or "").strip().upper() or None
            self._send_json(
                {"ok": ok, "message": msg, "state": fleet.snapshot(selected_pod_id=sel)},
                status=200 if ok else 409,
            )

    return AdminHandler


def main():
    parser = argparse.ArgumentParser(description="ZEEP sleep-pod admin server (one deployment profile per process)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address; there is no login yet, so expose beyond this machine only behind an authenticating proxy")
    parser.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                        help="extra Host header name to answer (e.g. the proxy's public name); repeatable. "
                             "Loopback names and --host are always allowed")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        help="deployment profile: airport | corporate_nap | security_shift | beauty_clinic | home")
    parser.add_argument("--no-demo", action="store_true",
                        help="real site: no simulated people, no demo incident tools, survey only from the sleeper's app")
    parser.add_argument("--db", default=None, help="database file (default: per profile); the demo story uses its own")
    parser.add_argument("--story", action="store_true", help="demo only: enable the one-click sleep-problem story (demo_story.py)")
    parser.add_argument("--time-scale", type=float, default=1.0,
                        help="speed of the boarding countdown (e.g. 30 = 1 real second counts as 30 s; demos only)")
    args = parser.parse_args()

    get_profile(args.profile)   # fail fast on a typo
    db_path = Path(args.db) if args.db else (DB_PATH if args.profile == DEFAULT_PROFILE else BASE_DIR / f"pods_{args.profile}.db")
    fleet = FleetManager(db_path=db_path, ollama_model=args.model, time_scale=args.time_scale, profile=args.profile,
                         demo=not args.no_demo)
    if args.story:
        from demo_story import DemoStory
        fleet.story = DemoStory(fleet)
    if fleet.demo:
        fleet.seed_demo_revenue()
    print(f"Deployment profile: {fleet.P['id']} ({fleet.P['label']}) · database {db_path.name}")

    def _sim_loop():
        while True:
            time.sleep(1.0)
            try:
                fleet.step_fleet(dt_s=1.0)
                if fleet.demo:
                    fleet.sim_people(dt_s=1.0)
            except Exception:   # one bad record must not freeze every pod for good
                import traceback
                traceback.print_exc()

    threading.Thread(target=_sim_loop, daemon=True).start()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(fleet, allowed_hosts(args.host, args.allow_host)))
    print(f"{fleet.P['console_title']} ({len(fleet.pods)} pods, {'demo' if fleet.demo else 'live'}) running on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server.")
        with fleet.lock:
            fleet.save_learning()


if __name__ == "__main__":
    main()
