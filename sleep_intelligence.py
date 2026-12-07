"""Zeep Sleep Intelligence Engine (ZSIE) — modelless Sense -> Learn -> Adapt for the pod fleet.

Nothing here is trained. Every "learned" quantity is either a running statistic or an
instance lookup over observations collected while the server runs:

* Sense  — per-pod 5-minute rolling features + fleet-relative robust z-score anomalies.
* Learn  — (a) per-person heart-rate baseline (already provided by the FrozenMAD tracker),
           (b) online Welford statistics of sleep score per temperature / CO2 bin,
           (c) k-nearest-neighbour sleep-score estimate over the observation bank.
* Adapt  — rule-based recommendations that cite (a)-(c) or published evidence, each checked by
           Safety Rules that live outside the AI and can veto it.

Learning (b) uses only real, scored samples: a POD_SIM score is the simulator's own comfort formula, so
learning a "best temperature" from it would only hand that assumption back as advice.
"""

from __future__ import annotations

import math
import sys
import time
from collections import deque

FEATURES = ("temp_c", "humidity_rh", "co2_ppm", "bpm", "rmssd_ms", "resp_rpm", "snore_db", "light_lux")
FEATURE_LABELS = {
    "temp_c": "อุณหภูมิ", "humidity_rh": "ความชื้น", "co2_ppm": "CO₂", "bpm": "ชีพจร",
    "rmssd_ms": "HRV", "resp_rpm": "การหายใจ", "snore_db": "เสียง", "light_lux": "แสง",
}
TEMP_BINS = [(lo / 2, lo / 2 + 0.5) for lo in range(42, 56)]  # 21.0 .. 28.0 °C in 0.5 °C bins
OBSERVE_EVERY_S = 10.0   # sample each pod into the bank every 10 s (adjacent ticks are near-duplicates)
MIN_BIN_N = 20           # a temperature bin needs this many observations before it can drive advice
AUTO_EVERY_S = 15.0
ACTION_COOLDOWN_S = 90.0
MANUAL_HOLD_S = 30 * 60.0   # a person's own change wins: the AI does not touch that control for 30 min
AC_SAFE_RANGE = (20, 28)
NOT_LEARNED_SOURCES = ("POD_SIM", "ZEEP_SIM", "ZEEP_STALE", "ZEEP_WAITING")   # simulator or scripted output, a repeated stale reading and no reading at all teach nothing
VENT_STAGE2_CO2 = 1100   # sleep_pod_server's vent rule: fan level 2 at CO2 >= 1100 ppm (or >= 26 °C)


def pod_rule(name: str, default):
    """A threshold sleep_pod_server owns, read at call time so the AI and the server never disagree.
    The server imports this module before it defines its constants, so a module-level import cannot work;
    without a loaded server (unit tests, tools) the server's documented value is the fallback."""
    for mod in (sys.modules.get("sleep_pod_server"), sys.modules.get("__main__")):
        if mod is not None and hasattr(mod, name):
            return getattr(mod, name)
    return default


def hobe_target_deg() -> float:
    return float(pod_rule("HOBE_TARGET_DEG", 10))


def snore_rule() -> tuple[float, int]:
    """(snore dB, apnea events): either one counts as snoring for the bed, same as the server."""
    return float(pod_rule("SNORE_DB", 58.0)), int(pod_rule("SNORE_APNEA_EVENTS", 3))


def hr_critical() -> tuple[int, int]:
    return int(pod_rule("HR_CRITICAL_LOW", 40)), int(pod_rule("HR_CRITICAL_HIGH", 130))


def is_deep_sleep(v: dict) -> bool:
    """Deep sleep by any of the three signals the pod has: the HR tracker, the sleep stage, the sleep latent."""
    latent = v.get("latent") or {}
    return (v.get("sleep_state") == "deep_sleep_candidate" or v.get("stage_code") == "N3"
            or (isinstance(latent, dict) and latent.get("label") == "deep_sleep"))


class _Welford:
    __slots__ = ("n", "mean", "m2")

    def __init__(self):
        self.n, self.mean, self.m2 = 0, 0.0, 0.0

    def add(self, x: float):
        self.n += 1
        d = x - self.mean
        self.mean += d / self.n
        self.m2 += d * (x - self.mean)

    def ci95(self) -> float:
        if self.n < 2:
            return float("nan")
        return 1.96 * math.sqrt(self.m2 / (self.n - 1)) / math.sqrt(self.n)


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


class SleepIntelligence:
    def __init__(self, bank_size: int = 3000, deadline_word: str = "ขึ้นเครื่อง", person: str = "ผู้โดยสาร",
                 force_min: int = 20):
        self.deadline_word, self.person, self.force_min = deadline_word, person, force_min   # profile wording
        self.check_title = "ให้เจ้าหน้าที่ตรวจสอบ"
        self.bank: deque = deque(maxlen=bank_size)          # (feature tuple, sleep_score)
        self.bank_real: deque = deque(maxlen=bank_size)     # parallel to bank: True = a real reading (persisted)
        self.temp_stats = {b: _Welford() for b in TEMP_BINS}
        self.windows: dict[str, deque] = {}                  # pod -> recent (t, vitals) for 5-min features
        self.last_obs: dict[str, float] = {}
        self.auto: dict[str, bool] = {}
        self.last_auto: dict[str, float] = {}
        self.action_cooldown: dict[tuple[str, str], float] = {}
        self._scale_cache: tuple[int, list[float], list[float]] | None = None
        self.surveys: deque = deque(maxlen=500)   # post-wake answers = Ground Truth (not model training)

    # ------------------------------------------------------------------ Persist
    # What survives a restart: the temperature statistics and the real readings in the bank. Simulator
    # rows stay in memory only, so a demo never leaves "learned" data behind. Surveys are not stored here:
    # the server replays them from its sleep_sessions table.
    STATE_VERSION = 1

    def export_state(self) -> dict:
        return {
            "v": self.STATE_VERSION,
            "temp_stats": [[lo, w.n, w.mean, w.m2] for (lo, _hi), w in self.temp_stats.items() if w.n],
            "bank": [[*row, score] for (row, score), real in zip(self.bank, self.bank_real) if real],
        }

    def load_state(self, st: dict) -> int:
        """Restore export_state(); returns how many bank rows came back. Unknown or malformed parts are skipped."""
        if not isinstance(st, dict) or st.get("v") != self.STATE_VERSION:
            return 0
        bins = {lo: b for b in self.temp_stats for lo in (b[0],)}
        for item in st.get("temp_stats") or []:
            try:
                lo, n, mean, m2 = float(item[0]), int(item[1]), float(item[2]), float(item[3])
            except (TypeError, ValueError, IndexError):
                continue
            if lo in bins and n > 0 and all(map(math.isfinite, (mean, m2))):
                w = self.temp_stats[bins[lo]]
                w.n, w.mean, w.m2 = n, mean, m2
        width = len(FEATURES) + 1
        n_rows = 0
        for item in st.get("bank") or []:
            if not isinstance(item, list) or len(item) != width:
                continue
            try:
                vals = [float(x) for x in item]
            except (TypeError, ValueError):
                continue
            if all(map(math.isfinite, vals)):
                self.bank.append((tuple(vals[:-1]), vals[-1]))
                self.bank_real.append(True)
                n_rows += 1
        self._scale_cache = None
        return n_rows

    def add_survey(self, avg_temp_c: float | None, answers: dict):
        self.surveys.append({"temp_c": avg_temp_c, **answers})

    def survey_view(self) -> dict | None:
        if not self.surveys:
            return None
        n = len(self.surveys)

        def avg(k):
            vals = [s[k] for s in self.surveys if s.get(k) is not None]
            return round(sum(vals) / len(vals), 1) if vals else None

        return {
            "n": n,
            "avg_sleep": avg("q_sleep"),
            "avg_refreshed": avg("q_refreshed"),
            "too_hot": sum(1 for s in self.surveys if s.get("q_temp") == "hot"),
            "too_cold": sum(1 for s in self.surveys if s.get("q_temp") == "cold"),
        }

    # ------------------------------------------------------------------ Sense
    def observe(self, pid: str, v: dict, occupied: bool, now: float | None = None):
        now = time.monotonic() if now is None else now
        win = self.windows.setdefault(pid, deque(maxlen=300))
        if not occupied:
            win.clear()
            return
        win.append((now, {k: v.get(k) for k in FEATURES}))
        if not v.get("sensor_contact") or not v.get("sleep_score"):
            return
        if now - self.last_obs.get(pid, -1e9) < OBSERVE_EVERY_S:
            return
        self.last_obs[pid] = now
        row = tuple(float(v.get(k) or 0.0) for k in FEATURES)
        score = float(v["sleep_score"])
        real = v.get("source_tag") not in NOT_LEARNED_SOURCES
        self.bank.append((row, score))
        self.bank_real.append(real)
        if not real:
            return
        t = float(v.get("temp_c") or 0.0)
        for b in TEMP_BINS:
            if b[0] <= t < b[1]:
                self.temp_stats[b].add(score)
                break

    def window_features(self, pid: str, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else now
        win = self.windows.get(pid) or ()
        cutoff = now - 300.0
        rows = [r for t, r in win if t >= cutoff]
        if not rows:
            return {}

        def vals(k):
            return [r[k] for r in rows if r.get(k) not in (None, 0)]

        bpm, co2, temp = vals("bpm"), vals("co2_ppm"), vals("temp_c")
        out = {"window_s": round(min(300.0, now - win[0][0]))}
        if bpm:
            out["bpm_avg_5m"] = round(sum(bpm) / len(bpm), 1)
        if co2:
            out["co2_max_5m"] = int(max(co2))
        if len(temp) > 1:
            m = sum(temp) / len(temp)
            out["temp_sd_5m"] = round(math.sqrt(sum((x - m) ** 2 for x in temp) / (len(temp) - 1)), 2)
        return out

    def anomalies(self, v: dict) -> list[dict]:
        """Fleet-relative robust z-score (median / MAD) per sensor; |z| >= 3.5 is flagged."""
        if len(self.bank) < 60:
            return []
        flags = []
        for i, k in enumerate(FEATURES):
            x = v.get(k)
            if x in (None, 0):
                continue
            col = [row[i] for row, _ in self.bank]
            med = _median(col)
            mad = _median([abs(c - med) for c in col])
            if mad < 1e-9:
                continue
            z = 0.6745 * (float(x) - med) / mad
            if abs(z) >= 3.5:
                flags.append({"feature": k, "label": FEATURE_LABELS[k], "value": x, "z": round(z, 1),
                              "fleet_median": round(med, 1)})
        return flags

    # ------------------------------------------------------------------ Learn
    def _scales(self) -> tuple[list[float], list[float]]:
        n = len(self.bank)
        if self._scale_cache and self._scale_cache[0] == n:
            return self._scale_cache[1], self._scale_cache[2]
        means, sds = [], []
        for i in range(len(FEATURES)):
            col = [row[i] for row, _ in self.bank]
            m = sum(col) / len(col)
            sd = math.sqrt(sum((c - m) ** 2 for c in col) / max(1, len(col) - 1)) or 1.0
            means.append(m)
            sds.append(sd)
        self._scale_cache = (n, means, sds)
        return means, sds

    def predict_score(self, v: dict, k: int = 15) -> dict | None:
        """Instance-based (kNN) estimate — no fitted parameters, only the stored observations."""
        if len(self.bank) < 50 or not v.get("sensor_contact"):
            return None
        means, sds = self._scales()
        q = [(float(v.get(f) or 0.0) - means[i]) / sds[i] for i, f in enumerate(FEATURES)]
        dists = []
        for row, score in self.bank:
            d = 0.0
            for i in range(len(q)):
                z = (row[i] - means[i]) / sds[i] - q[i]
                d += z * z
            dists.append((d, score))
        dists.sort(key=lambda x: x[0])
        top = [s for _, s in dists[:k]]
        mean = sum(top) / len(top)
        spread = math.sqrt(sum((s - mean) ** 2 for s in top) / max(1, len(top) - 1))
        return {"score": round(mean), "spread": round(spread, 1), "k": len(top), "bank_n": len(self.bank)}

    def temp_table(self) -> list[dict]:
        out = []
        for (lo, hi), w in self.temp_stats.items():
            if w.n:
                ci = w.ci95()
                out.append({"lo": lo, "hi": hi, "n": w.n, "mean": round(w.mean, 1),
                            "ci95": None if math.isnan(ci) else round(ci, 1)})
        return out

    def best_temp(self) -> dict | None:
        """The bin whose mean score beats the runner-up by more than the 95% CI of that difference.
        None when fewer than two bins have MIN_BIN_N samples, or when the lead is within the noise."""
        cands = sorted(((w.mean, (lo + hi) / 2, w) for (lo, hi), w in self.temp_stats.items() if w.n >= MIN_BIN_N),
                       key=lambda c: c[0], reverse=True)
        if len(cands) < 2:
            return None
        (_, mid, w), (_, _, w2) = cands[0], cands[1]
        lead, noise = w.mean - w2.mean, math.hypot(w.ci95(), w2.ci95())
        if not lead > noise:
            return None
        return {"temp_c": round(mid * 2) / 2, "mean": round(w.mean, 1), "n": w.n,
                "lead": round(lead, 1), "ci95": round(noise, 1)}

    # ------------------------------------------------------------------ Adapt
    def reset_pod(self, pid: str):
        """A new stay starts clean: auto-adapt opt-in, the 5-minute window and cooldowns are per person."""
        for d in (self.windows, self.last_obs, self.auto, self.last_auto):
            d.pop(pid, None)
        for key in [k for k in self.action_cooldown if k[0] == pid]:
            del self.action_cooldown[key]

    def safety_check(self, rec: dict, v: dict, kind: str, value=None) -> tuple[bool, str]:
        """Hard rules that sit outside the AI. The AI may only act when these pass."""
        if rec.get("status") != "occupied":
            return False, "ตู้ไม่มีผู้เข้าพัก"
        if kind == "bed":
            if not v.get("sensor_contact", True) and rec.get("safety_lock", True):
                return False, "Safety Lock: เซนเซอร์ข้อมือหลุด ห้ามขยับมอเตอร์"
            if rec.get("safety_lock", True) and is_deep_sleep(v):
                return False, f"Safety Lock: {self.person}หลับลึก ห้ามรบกวน"
        if kind == "ac" and value is not None and not (AC_SAFE_RANGE[0] <= value <= AC_SAFE_RANGE[1]):
            return False, f"อุณหภูมินอกช่วงปลอดภัย {AC_SAFE_RANGE[0]}–{AC_SAFE_RANGE[1]}°C"
        return True, "ผ่าน Safety Rules"

    def recommend(self, rec: dict, v: dict, controls: dict, now: float | None = None) -> list[dict]:
        acts: list[dict] = []
        if rec.get("status") != "occupied":
            return acts
        temp = float(v.get("temp_c") or 0)
        co2 = int(v.get("co2_ppm") or 0)
        snore = float(v.get("snore_db") or 0)
        apnea = int(v.get("apnea_events") or 0)
        stage = v.get("stage_code", "")
        mins = rec.get("mins_to_boarding")

        hold = rec.get("manual_hold") or {}
        now_m = time.monotonic() if now is None else now

        def add(aid, title, reason, evidence, kind, action, value=None, info_only=False):
            if not info_only and hold.get(kind, 0) > now_m:   # never fight the person in the pod
                left = max(1, math.ceil((hold[kind] - now_m) / 60))
                acts.append({"id": aid, "title": title, "reason": reason, "evidence": evidence, "action": None,
                             "safe": True, "rule": f"ผู้ใช้ปรับเองเมื่อสักครู่ · AI จะไม่ปรับทับอีก {left} นาที"})
                return
            ok, rule = (True, "ข้อมูลประกอบ ไม่สั่งงานอุปกรณ์") if info_only else self.safety_check(rec, v, kind, value)
            acts.append({"id": aid, "title": title, "reason": reason, "evidence": evidence,
                         "action": None if info_only else action, "safe": ok, "rule": rule})

        # 1) Wake-up window beats sleep optimisation. The server's wake engine (_wake_tick) owns the
        #    lights and bed in this window; the AI only reports it, so the two never fight.
        phase = rec.get("wake_phase")
        if phase in ("window", "waking", "awake"):
            pct = int(round(100 * float(rec.get("wake_progress") or 0)))
            title, reason = {
                "window": ("ปลุกอัตโนมัติ: รอช่วงหลับตื้น",
                           f"อีก {mins} นาที{self.deadline_word} · ระยะตอนนี้ {stage} · บังคับปลุกเมื่อเหลือ {self.force_min} นาที"),
                "waking": (f"ปลุกอัตโนมัติ: กำลังปลุก {pct}%", f"ไฟวอร์มและหัวเตียงค่อยๆ ขึ้น · {self.deadline_word}อีก {mins} นาที"),
                "awake": ("ปลุกอัตโนมัติ: ตื่นแล้ว",
                          f"{self.deadline_word}อีก {mins} นาที" if (mins or 0) > 0 else "ครบกำหนดเวลาแล้ว"),
            }[phase]
            add("auto_wake", title, reason,
                "ปลุกในช่วงหลับตื้น (N1/N2) ซึ่งเกณฑ์การตื่นต่ำที่สุด และค่อยๆ เพิ่มแสงแทนการปลุกทันที",
                "none", None, info_only=True)
            return acts

        # 2) Temperature from the fleet's own running statistics
        best = self.best_temp()
        if best and abs(temp - best["temp_c"]) >= 1.0 and not rec.get("ac_locked"):   # clinical set point wins
            target = int(round(best["temp_c"]))
            if not controls.get("ac") or controls.get("ac_temp") != target:
                add("ac_best_temp", f"ตั้งแอร์ {target}°C",
                    f"ตอนนี้ {temp:.1f}°C ห่างจากช่วงที่ให้คะแนนการนอนดีที่สุดในข้อมูลสะสม",
                    f"ช่วง {best['temp_c']:.1f}°C: คะแนนเฉลี่ย {best['mean']} จาก {best['n']} ตัวอย่าง "
                    f"นำช่วงถัดไป {best['lead']} คะแนน (เกินช่วงความคลาดเคลื่อน ±{best['ci95']}) · สถิติสะสมจากข้อมูลจริง ไม่ใช่โมเดลที่ train",
                    "ac", [{"op": "pod_control", "key": "ac", "value": True, "temp": target}], target)

        # 3) Snoring / apnoea -> head-of-bed elevation (published evidence). The server's snoring rule
        #    (_sleep_bed_adjust) owns the move: it waits for N3/REM, the stages hardest to wake from, unless
        #    breathing stops or the wait runs out. The AI only reports it, so a light sleeper (N1/N2) is never
        #    lifted early and the two never fight over the bed.
        snore_db, apnea_min = snore_rule()
        head = hobe_target_deg()
        if (apnea >= apnea_min or snore >= snore_db) and float(rec.get("target_head_deg", 0)) < head:
            if apnea >= apnea_min:
                status = "กำลังยกทันที (หยุดหายใจ)"
            elif stage in pod_rule("SLEEP_ADJUST_STAGES", ("N3", "REM", "Wake")):
                status = f"กำลังยกช้าๆ (ระยะ {stage} ตื่นยาก)"
            else:
                status = (f"รอช่วง N3/REM (ตอนนี้ {stage or 'ไม่ทราบระยะ'}) "
                          f"ไม่เกิน {pod_rule('SLEEP_DEFER_MAX_MIN', 10):g} นาที")
            add("hobe", f"ยกหัวเตียง {head:g}°: {status}",
                f"กรน {snore:.0f} dB · หยุดหายใจ {apnea} ครั้ง",
                "งานวิจัยยกหัวเตียง 7.5–30° ลด AHI และการกรนโดยไม่เปลี่ยนโครงสร้างการนอน (PMC5700252, PMC9571825) "
                "· ระบบเตียงของตู้เป็นผู้ยก รอช่วงที่ตื่นยากเพื่อไม่ปลุก",
                "none", None, info_only=True)

        # 4) Air quality: the vent rule acts on its own; the AI only reports it
        if co2 >= VENT_STAGE2_CO2:
            add("co2_vent", "ระบายอากาศ: พัดลมระดับ 2 ทำงานแล้ว",
                f"CO₂ {co2} ppm", "Safety Rule ระบายอากาศ (CO₂ ≥ 1100 หรือ ≥ 26°C) ทำงานเองโดยไม่ต้องรอ AI",
                "none", None, info_only=True)

        # 5) Light while asleep
        if controls.get("warm") and stage in ("N1", "N2", "N3", "REM") and rec.get("wake_phase") != "winddown":
            add("dim_light", "ปิดไฟวอร์ม",
                f"{self.person}อยู่ในระยะ {stage} แต่ไฟวอร์มยังเปิด {controls.get('brightness', 0)}%",
                "แสงระหว่างหลับรบกวนการนอน ควรมืดที่สุดในช่วงหลับ",
                "light", [{"op": "pod_control", "key": "warm", "value": False}])

        # 6) Heart rate: only a raised pulse or a raw reading out of range. A pulse BELOW the personal baseline
        #    is the normal drop of deep sleep, not a reason to send staff.
        zm, bpm = v.get("z_mad"), v.get("bpm")
        lo, hi = hr_critical()
        if v.get("sensor_contact", True) and bpm and not (lo <= bpm <= hi):
            add("hr_check", self.check_title, f"ชีพจร {bpm} bpm นอกช่วง {lo}–{hi} bpm",
                "เกณฑ์ชีพจรเดียวกับ Safety Rule ของตู้", "none", None, info_only=True)
        elif zm is not None and zm >= 3.0:
            add("hr_check", self.check_title,
                f"ชีพจรสูงกว่า baseline ส่วนตัว Z-MAD {zm:+.1f}",
                "FrozenMAD baseline รายบุคคล (เรียนรู้จากคืนนี้ของผู้เข้าพักเอง)", "none", None, info_only=True)
        return acts

    # ------------------------------------------------------------------ Auto mode
    def due_auto_action(self, pid: str, rec: dict, v: dict, controls: dict, now: float | None = None) -> dict | None:
        if not self.auto.get(pid):
            return None
        now = time.monotonic() if now is None else now
        if now - self.last_auto.get(pid, -1e9) < AUTO_EVERY_S:
            return None
        self.last_auto[pid] = now
        for a in self.recommend(rec, v, controls, now):
            if a["action"] and a["safe"] and now - self.action_cooldown.get((pid, a["id"]), -1e9) >= ACTION_COOLDOWN_S:
                self.action_cooldown[(pid, a["id"])] = now
                return a
        return None

    def view(self, pid: str, rec: dict, v: dict, controls: dict) -> dict:
        occupied = rec.get("status") == "occupied"
        return {
            "sense": {
                "window": self.window_features(pid) if occupied else {},
                "anomalies": self.anomalies(v) if occupied else [],
            },
            "learn": {
                "baseline_bpm": v.get("baseline_bpm"),
                "z_mad": v.get("z_mad"),
                "predicted": self.predict_score(v) if occupied else None,
                "actual_score": v.get("sleep_score") or None,
                "temp_table": self.temp_table(),
                "best_temp": self.best_temp(),
                "bank_n": len(self.bank),
                "surveys": self.survey_view(),
            },
            "adapt": {
                "auto": bool(self.auto.get(pid)),
                "actions": self.recommend(rec, v, controls),
            },
        }
