"""One-click demo: a sleeper who struggles to sleep, played end to end on a story-mode server. Thai / English / Chinese.

Start it with start_demo_story.ps1 (its own fresh database, time x30), open the dashboard, pick a language and
press the play button. The story checks in a guest who sleeps badly and snores, then plays the zeep app's sensor
feed phase by phase. Everything the guest gets comes from the real system, in the guest's language: the welcome,
the automatic MedGemma coaching after 20 min awake, the bed adjustment for snoring in deep sleep, the smart wake
in light sleep, the survey and the check-out. The banner says what the audience is seeing.
Demo only: never run it on a live site.
"""
from __future__ import annotations

import threading
import time

LANGS = ("th", "en", "zh")
MINS_TO_BOARDING = 100

GUESTS = {   # (name, flight)
    "th": ("คุณนภา ส.", "TG600"),
    "en": ("Ms. Sarah Collins", "EK203"),
    "zh": ("Ms. Lin Yue", "EK362"),
}

# step -> (title, text) per language; {g} guest, {f} flight, {p} pod
STEPS = {
    "th": {
        0: ("พร้อมเล่น demo", "ผู้ใช้ที่นอนหลับยากและนอนกรน · กด \"เล่น demo\" เพื่อดูว่าตู้ช่วยได้อย่างไรตลอดคืน"),
        1: ("Check-in", "{g} นอนหลับยาก นอนกรน · เที่ยวบิน {f} · เข้าตู้ {p}"),
        2: ("ประตูปิด · เสียงต้อนรับ", "เตรียมนอน: ไฟวอร์มค่อยๆ หรี่ แอร์ 24°C เตียงราบ"),
        3: ("ยังไม่หลับ", "เซนเซอร์เห็นว่ายังตื่นอยู่ (ระยะ Wake) · ถ้าเกิน 20 นาที ระบบจะช่วยเอง"),
        4: ("MedGemma ช่วยให้หลับ", "ครบ 20 นาทีที่ยังไม่หลับ · MedGemma แต่งคำแนะนำจากค่าในตู้ · พูดเบาๆ ไม่มีกริ่ง ไม่พูดถึงยา"),
        5: ("หลับแล้ว", "ระยะ N2 · ชีพจรลดลงเหลือ 64"),
        6: ("หลับลึก แต่นอนกรน", "เสียงกรน 63 dB ในช่วงหลับลึก · ยกหัวเตียง 10° ช้าๆ เพื่อเปิดทางเดินหายใจ โดยไม่ปลุก"),
        7: ("ใกล้เวลาปลุก", "30 นาทีก่อนขึ้นเครื่อง · ตอนนี้อยู่ในช่วงฝัน (REM) ซึ่งปลุกแล้วงัวเงีย · รอช่วงหลับตื้นก่อน"),
        8: ("ปลุกอัจฉริยะ", "เข้าช่วงหลับตื้น (N1) · ไฟค่อยๆ สว่าง หัวเตียงค่อยๆ ยกขึ้น"),
        9: ("ตื่นแล้ว + รายงานการนอน", "ประตูเปิด · เสียงปลุก แล้วตามด้วยสรุปการนอน: กว่าจะหลับ ตื่นกี่ครั้ง กรนกี่นาที (การ์ดด้านขวา)"),
        10: ("จบ demo", "{g} ได้คำแนะนำตอนนอนไม่หลับ หัวเตียงช่วยเรื่องกรน และตื่นในช่วงที่สดชื่น · ตู้เข้าคิวแม่บ้านและ UV-C"),
    },
    "en": {
        0: ("Ready to play", "A traveller who sleeps badly and snores · press \"Play demo\" to see how the pod helps all night"),
        1: ("Check-in", "{g} struggles to sleep and snores · flight {f} · pod {p}"),
        2: ("Door closed · welcome", "Wind-down: warm light dims slowly, AC 24°C, bed flat"),
        3: ("Still awake", "Sensors see she is still awake (stage Wake) · after 20 minutes the pod steps in"),
        4: ("MedGemma helps her sleep", "20 minutes awake · MedGemma writes advice from the cabin readings · spoken softly, no chime, no medication"),
        5: ("Asleep", "Stage N2 · pulse down to 64"),
        6: ("Deep sleep, but snoring", "63 dB snoring in deep sleep · the bed raises the head 10° slowly to open the airway, without waking her"),
        7: ("Wake window", "30 minutes before boarding · she is in REM (waking now means grogginess) · waiting for light sleep"),
        8: ("Smart wake", "Light sleep (N1) · lights brighten slowly, the bed head rises"),
        9: ("Awake + sleep report", "Door opens · wake voice, then her sleep summary: time to fall asleep, awakenings, snoring (card on the right)"),
        10: ("Demo complete", "{g} got help when she couldn't sleep, the bed eased her snoring, and she woke refreshed · pod queued for housekeeping and UV-C"),
    },
    "zh": {
        0: ("准备演示", "一位睡眠困难、会打鼾的旅客 · 点击\"播放演示\"，看看睡眠舱如何整晚帮助她"),
        1: ("入住", "{g}入睡困难、打鼾 · 航班 {f} · 睡眠舱 {p}"),
        2: ("舱门关闭 · 欢迎语", "睡前准备：暖光慢慢变暗，空调 24°C，床位放平"),
        3: ("还没睡着", "传感器显示她仍然清醒（Wake 阶段）· 超过 20 分钟，系统会主动帮忙"),
        4: ("MedGemma 帮助入睡", "清醒已满 20 分钟 · MedGemma 根据舱内数据生成建议 · 轻声播放，无提示音，不提药物"),
        5: ("已经入睡", "N2 阶段 · 心率降到 64"),
        6: ("深睡但在打鼾", "深睡中鼾声 63 分贝 · 床头缓慢抬高 10°，打开气道，不会吵醒她"),
        7: ("唤醒窗口", "登机前 30 分钟 · 她正处于 REM（此时叫醒会昏沉）· 等待浅睡阶段"),
        8: ("智能唤醒", "进入浅睡（N1）· 灯光慢慢变亮，床头缓缓抬起"),
        9: ("醒来 + 睡眠报告", "舱门打开 · 唤醒语音后播放睡眠总结：入睡用时、醒来次数、打鼾时长（见右侧卡片）"),
        10: ("演示结束", "{g}睡不着时得到了帮助，床位缓解了打鼾，并在最合适的时刻醒来 · 睡眠舱进入清洁和 UV-C 队列"),
    },
}

BASE = dict(bpm=82, spo2=97, resp_rpm=17.0, temp_c=26.4, humidity_rh=60, co2_ppm=820, light_lux=3.0,
            noise_dba=36.0, snore_db=33.0, apnea_events=0, sleep_score=40, contact=True, stage_code="Wake",
            stages_pct={"wake": 70, "n1": 30, "n2": 0, "n3": 0, "rem": 0})


class DemoStory:
    def __init__(self, fleet):
        self.fleet = fleet
        self.lock = threading.Lock()
        self.lang = fleet.P.get("lang", "th") if fleet.P.get("lang") in LANGS else "th"
        self.state = {"running": False, "step": 0, "steps": 10, "pod_id": None, "started": None, "lang": self.lang}
        self._fmt = {"g": GUESTS[self.lang][0], "f": GUESTS[self.lang][1], "p": "-"}
        self._feed = None
        self._stop = False

    # ---- what the dashboard reads: every language, so the screen can follow its own language switch ----
    def view(self) -> dict:
        with self.lock:
            v = dict(self.state)
            fmt = dict(self._fmt)
        step = v["step"]
        v["i18n"] = {lg: {"title": STEPS[lg][step][0], "text": STEPS[lg][step][1].format(**fmt)} for lg in LANGS}
        v["title"], v["text"] = v["i18n"][v["lang"]]["title"], v["i18n"][v["lang"]]["text"]
        if v["started"]:
            v["elapsed_s"] = round(time.time() - v["started"])
        return v

    def _say(self, step: int):
        with self.lock:
            self.state["step"] = step

    def start(self, lang: str | None = None) -> tuple[bool, str]:
        with self.lock:
            if self.state["running"]:
                return False, "demo กำลังเล่นอยู่"
            self.lang = lang if lang in LANGS else self.lang
            self.state.update(running=True, step=0, started=time.time(), lang=self.lang, pod_id=None)
            self._fmt = {"g": GUESTS[self.lang][0], "f": GUESTS[self.lang][1], "p": "-"}
        self._stop = False
        threading.Thread(target=self._run, daemon=True).start()
        return True, f"เริ่ม demo ({self.lang}): {GUESTS[self.lang][0]}"

    def _push(self):
        """The zeep app's sensor push, every 2 s, with whatever the current phase reports. Like the real app it
        carries the pod's pairing token for this stay."""
        while not self._stop and self._feed is not None:
            pid, token, values = self._feed
            self.fleet.ingest_zeep_payload({"pod_id": pid, "pair_token": token, **values}, simulated=True)
            time.sleep(2)

    def _wait(self, cond, timeout_s: float) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            if cond():
                return True
            time.sleep(0.5)
        return False

    def _run(self):
        f = self.fleet
        self._scale0 = f.time_scale
        guest, flight = GUESTS[self.lang]
        try:
            first_site = f.sites[0]["code"]
            pid = next((k for k, r in f.pods.items() if r["status"] == "available" and r.get("airport_code") == first_site),
                       None) or next(k for k, r in f.pods.items() if r["status"] == "available")
            rec = f.pods[pid]
            with self.lock:
                self.state["pod_id"] = pid
                self._fmt["p"] = pid
            ok, msg = f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": guest, "flight_no": flight,
                                      "mins_to_boarding": MINS_TO_BOARDING, "by": "staff", "lang": self.lang})
            if not ok:
                raise RuntimeError(msg)
            self._say(1)
            values = dict(BASE)
            self._feed = (pid, f.pairing_info(pid)["token"], values)
            threading.Thread(target=self._push, daemon=True).start()

            self._wait(lambda: rec.get("welcome_done"), 120)
            self._wait(lambda: rec.get("announce_state") in ("ready", "text_only", "text"), 90)
            self._say(2)
            time.sleep(8)

            self._say(3)
            self._wait(lambda: rec.get("coach_state"), 150)
            self._say(4)
            self._wait(lambda: rec.get("coach_state") == "ready", 90)
            time.sleep(14)   # let the audience hear it

            values.update(stage_code="N2", bpm=64, light_lux=0.8, sleep_score=72, noise_dba=40.0, snore_db=40.0,
                          stages_pct={"wake": 30, "n1": 25, "n2": 35, "n3": 5, "rem": 5})
            self._say(5)
            time.sleep(10)

            h0 = rec["target_head_deg"]
            values.update(stage_code="N3", snore_db=63.0, bpm=60)   # the app's snore detector, not room noise
            self._say(6)
            self._wait(lambda: rec["target_head_deg"] > h0 + 0.5, 40)
            time.sleep(10)

            values.update(stage_code="REM", snore_db=39.0, bpm=62, sleep_score=84)
            self._wait(lambda: rec.get("wake_phase") == "window", 300)
            self._say(7)
            time.sleep(8)

            values.update(stage_code="N1", bpm=63)
            self._wait(lambda: rec.get("wake_phase") in ("waking", "awake"), 120)
            self._say(8)
            f.report_delay_s = 10   # the summary follows the ~8 s wake line without talking over it
            self._wait(lambda: rec.get("wake_phase") == "awake", 120)
            scale0, f.time_scale = f.time_scale, 2.0   # slow the pod clock: the summary must not run past boarding
            self._say(9)
            self._wait(lambda: rec.get("announce_kind") == "report", 60)   # the spoken sleep summary
            time.sleep(16)

            self._feed = None
            f.admin_action({"op": "survey", "pod_id": pid, "q_sleep": 4, "q_refreshed": 4, "q_temp": "hot"})
            time.sleep(4)
            f.admin_action({"op": "checkout", "pod_id": pid})
            f.time_scale = scale0
            self._say(10)
        except Exception as exc:   # a demo must never take the server down
            with self.lock:
                self.state["error"] = str(exc)
        finally:
            self._feed = None
            f.time_scale = getattr(self, "_scale0", f.time_scale)
            with self.lock:
                self.state["running"] = False
