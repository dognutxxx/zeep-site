"""Spoken sleep coaching: filter, red flags, and the server flow (MedGemma + TTS stubbed, temp DB).
Run: python -m pytest -q test_sleep_coach.py"""
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import medgemma_sleep_coach as mg  # noqa: E402
import sleep_coach as sc  # noqa: E402
import sleep_intelligence as si  # noqa: E402
import sleep_pod_server as s  # noqa: E402

CALM = {"sensor_contact": True, "spo2": 97, "bpm": 66, "baseline_bpm": 62, "apnea_events": 0,
        "stage_code": "Wake", "temp_c": 27.0, "co2_ppm": 900, "light_lux": 2.0}


class FilterTests(unittest.TestCase):
    def test_good_reply_passes_and_markdown_is_stripped(self):
        ok, t, _ = sc.filter_reply("**ยังไม่หลับก็ไม่เป็นไรนะคะ** ลองหายใจเข้าช้าๆ นับหนึ่งถึงสี่ค่ะ")
        self.assertTrue(ok)
        self.assertNotIn("*", t)

    def test_medication_and_diagnosis_are_rejected(self):
        for bad in ("ลองทานยานอนหลับสักเม็ดนะคะ", "ทานเมลาโทนิน 3 มก. ค่ะ", "อาการนี้อาจเป็นโรคนอนไม่หลับค่ะ",
                    "ลองดื่มเบียร์สักแก้วค่ะ"):
            self.assertFalse(sc.filter_reply(bad)[0], bad)

    def test_harmless_words_containing_ya_are_allowed(self):
        self.assertTrue(sc.filter_reply("ไม่ต้องพยายามบังคับให้หลับ หายใจยาวๆ ค่ะ")[0])

    def test_guest_name_and_non_thai_are_rejected(self):
        self.assertFalse(sc.filter_reply("คุณสมชายลองหายใจช้าๆ นะคะ", guest_name="สมชาย")[0])
        self.assertFalse(sc.filter_reply("Just breathe slowly.")[0])

    def test_long_reply_is_trimmed(self):
        ok, t, _ = sc.filter_reply("หายใจช้าๆ ค่ะ " * 80)
        self.assertTrue(ok)
        self.assertLessEqual(len(t), sc.MAX_SPOKEN_CHARS["th"])

    def test_trimming_keeps_the_whole_polite_particle(self):
        for particle in ("ค่ะ", "ครับ"):
            ok, t, _ = sc.filter_reply(("หายใจช้าๆ" + particle) * 60)
            self.assertTrue(ok)
            self.assertLessEqual(len(t), sc.MAX_SPOKEN_CHARS["th"])
            self.assertTrue(t.endswith(particle), t[-6:])
        ok, t, _ = sc.filter_reply("Breathe in slowly. " * 40, lang="en")
        self.assertTrue(t.endswith("slowly."), t[-12:])

    def test_fallback_passes_its_own_filter_in_every_language(self):
        for lang in sc.LANGS:
            for ctx in ({}, {"cabin_temp_c": 28, "co2_ppm": 1200, "light_lux": 30}, {"cabin_temp_c": 19}):
                self.assertTrue(sc.filter_reply(sc.fallback_script(ctx, lang), lang=lang)[0], (lang, ctx))

    def test_english_filter(self):
        self.assertTrue(sc.filter_reply("It is fine not to sleep yet. Breathe in slowly for four.", lang="en")[0])
        for bad in ("Try a sleeping pill tonight.", "Melatonin 3 mg may help.", "This sounds like an insomnia disorder.",
                    "A glass of wine helps.", "ยังไม่หลับก็ไม่เป็นไร"):
            self.assertFalse(sc.filter_reply(bad, lang="en")[0], bad)
        self.assertFalse(sc.filter_reply("Sarah, breathe slowly.", guest_name="Ms. Sarah Collins", lang="en")[0])

    def test_chinese_filter(self):
        self.assertTrue(sc.filter_reply("暂时睡不着没关系，慢慢吸气数到四。", lang="zh")[0])
        for bad in ("可以吃一片安眠药。", "睡前喝点酒有帮助。", "这可能是失眠症。", "Breathe slowly."):
            self.assertFalse(sc.filter_reply(bad, lang="zh")[0], bad)

    def test_prompt_is_in_the_sleepers_language(self):
        self.assertIn("English", sc.build_messages({}, "a pod", "a traveller", lang="en")[0]["content"])
        self.assertIn("简体中文", sc.build_messages({}, "睡眠舱", "旅客", lang="zh")[0]["content"])

    def test_red_flags(self):
        self.assertIsNone(sc.red_flags(CALM))
        self.assertIsNotNone(sc.red_flags({**CALM, "spo2": 89}))
        self.assertIsNotNone(sc.red_flags({**CALM, "bpm": 120}))
        self.assertIsNotNone(sc.red_flags({**CALM, "bpm": 95, "baseline_bpm": 60}))
        self.assertIsNotNone(sc.red_flags({**CALM, "apnea_events": 2}))
        self.assertIsNotNone(sc.red_flags({**CALM, "sensor_contact": False}))


class MedGemmaCoachTests(unittest.TestCase):
    def test_contract_states_the_servers_bed_angles(self):
        c = mg.get_bed_safety_interlock_contract()
        self.assertEqual(c["max_head_elevation_deg"], 12.0)
        self.assertEqual(c["default_anti_snore_elevation_deg"], si.hobe_target_deg())
        self.assertEqual(si.hobe_target_deg(), 10.0)

    def test_morning_prompt_tells_what_the_bed_really_did(self):
        night = mg.build_overnight_modelless_session()
        moved = night["bed_head_raise_count"]
        self.assertEqual(moved, 1)   # one HEAD_UP advisory in the demo night; the second spike hit the cooldown
        self.assertIn(f"{moved} ครั้ง", mg.spoken_system_prompt(night))
        still = mg.spoken_system_prompt(dict(night, bed_head_raise_count=0))
        self.assertNotIn("ปรับศีรษะขึ้น", still)
        self.assertIn("ไม่ได้ขยับ", still)

    def test_speech_falls_back_to_gtts_when_edge_tts_is_missing(self):
        used = []

        class FakeGTTS:
            def __init__(self, text, lang, slow):
                used.append((text, lang))

            def save(self, path):
                Path(path).write_bytes(b"ID3")

        saved = {k: sys.modules.get(k) for k in ("edge_tts", "gtts")}
        sys.modules["edge_tts"] = None                       # import edge_tts -> ImportError
        sys.modules["gtts"] = types.SimpleNamespace(gTTS=FakeGTTS)
        tmp = Path(tempfile.mkdtemp(prefix="tts_test_"))
        try:
            out = mg.synthesize_and_play_sleep_pod_audio("**อรุณสวัสดิ์**ค่ะ", output_mp3=str(tmp / "a.mp3"),
                                                         play_audio=False)
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        self.assertEqual(used, [("อรุณสวัสดิ์ค่ะ", "th")])
        self.assertTrue(Path(out).exists())
        shutil.rmtree(tmp, ignore_errors=True)

    def test_docstring_does_not_claim_speech_stays_local(self):
        self.assertNotIn("100% locally", mg.__doc__)
        self.assertIn("cloud", mg.__doc__)


class CoachFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="coach_test_"))
        self.saved = (s.synthesize, s.ANNOUNCE_DIR, s.call_ollama_chat, s.ai_trace.stream_chat)

        def fake_stream(messages, **kw):   # coaching streams via ai_trace; route it to the per-test fake LLM
            on_update = kw.pop("on_update", None)
            content = (s.call_ollama_chat(messages, **kw).get("message") or {}).get("content", "")
            part = {"content": content, "thinking": "", "tokens": []}
            if on_update:
                on_update(part)
            return part
        s.ai_trace.stream_chat = fake_stream
        self.spoken, self.prompts = [], []
        s.ANNOUNCE_DIR = self.tmp / "ann"

        def fake_synth(script, out):
            self.spoken.append(script)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"ID3" + b"\0" * 6000)
            return True
        s.synthesize = fake_synth
        self.reply = "ยังไม่หลับก็ไม่เป็นไรนะคะ ลองหายใจเข้าช้าๆ นับสี่ กลั้นนับเจ็ด แล้วผ่อนออกนับแปดค่ะ"

        def fake_llm(messages, **kw):
            self.prompts.append((messages, kw))
            return {"message": {"content": self.reply}}
        s.call_ollama_chat = fake_llm

    def tearDown(self):
        s.synthesize, s.ANNOUNCE_DIR, s.call_ollama_chat, s.ai_trace.stream_chat = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sleeper(self, profile="airport", mins=180):
        f = s.FleetManager(db_path=self.tmp / f"{profile}.db", profile=profile)
        pid = next(k for k, r in f.pods.items() if r["status"] == "available")
        ok, msg = f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": "สมชาย ใจดี", "flight_no": "TG910",
                                  "mins_to_boarding": mins, "by": "staff"})   # a flight check-in names its flight
        self.assertTrue(ok, msg)
        f.pods[pid]["vitals"] = dict(CALM)
        f.pods[pid]["welcome_done"] = True   # door closed and the welcome played
        return f, pid

    def test_not_before_the_door_closes_and_welcome_plays(self):
        f, pid = self.sleeper()
        f.pods[pid]["welcome_done"] = False
        ok, msg = f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.assertFalse(ok)
        self.assertIn("ประกาศต้อนรับ", msg)

    def wait_ready(self, f, pid):
        for _ in range(100):
            if f.pods[pid].get("coach_state") == "ready":
                return
            time.sleep(0.05)
        self.fail("coaching never became ready")

    def test_request_speaks_medgemma_reply_softly_without_the_name(self):
        f, pid = self.sleeper()
        ok, msg = f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.assertTrue(ok, msg)
        self.wait_ready(f, pid)
        rec = f.pods[pid]
        self.assertEqual(rec["announce_kind"], "coach")
        self.assertEqual(rec["announce_state"], "ready")
        self.assertEqual(rec["coach_source"], "MedGemma")
        self.assertEqual(self.spoken[-1]["th"], self.reply)
        self.assertEqual(self.spoken[-1]["rate"], "-18%")
        messages, kw = self.prompts[-1]
        self.assertNotIn("สมชาย", str(messages), "the name never goes to the model")
        self.assertEqual(kw.get("num_predict"), 300)
        self.assertTrue((s.ANNOUNCE_DIR / f"{pid}_{rec['stay_id']}_coach.mp3").is_file())

    def test_chinese_guest_gets_chinese_coaching_and_welcome(self):
        self.reply = "暂时睡不着没关系，闭上眼睛休息，身体也在恢复。慢慢吸气数到四，再轻轻呼气。"
        f = s.FleetManager(db_path=self.tmp / "zh.db", profile="airport")
        pid = next(k for k, r in f.pods.items() if r["status"] == "available")
        ok, msg = f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": "Ms. Lin Yue", "flight_no": "EK384",
                                  "mins_to_boarding": 180, "by": "staff", "lang": "zh"})
        self.assertTrue(ok, msg)
        welcome = f.pods[pid]["ann"]["welcome"]["text"]
        self.assertTrue(welcome["zh"] and not welcome["th"] and not welcome["en"], "welcome in Chinese only")
        f.pods[pid]["vitals"] = dict(CALM)
        f.pods[pid]["welcome_done"] = True
        f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.wait_ready(f, pid)
        self.assertIn("简体中文", self.prompts[-1][0][0]["content"])
        self.assertEqual(self.spoken[-1]["zh"], self.reply)
        self.assertEqual(f.pods[pid]["coach_source"], "MedGemma")

    def test_english_guest_gets_english_welcome(self):
        f = s.FleetManager(db_path=self.tmp / "en.db", profile="airport_dxb")
        pid = next(k for k, r in f.pods.items() if r["status"] == "available")
        f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": "Ms. Sarah Collins", "flight_no": "EK203",
                        "mins_to_boarding": 180, "by": "staff"})   # DXB default language = English
        w = f.pods[pid]["ann"]["welcome"]["text"]
        self.assertTrue(w["en"] and not w["th"] and not w["zh"])
        self.assertIn("Sarah Collins", w["en"])

    def test_filtered_reply_falls_back_to_vetted_script(self):
        self.reply = "ลองทานยานอนหลับสักเม็ดนะคะ"
        f, pid = self.sleeper()
        f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.wait_ready(f, pid)
        self.assertIn("filtered", f.pods[pid]["coach_source"])
        self.assertNotIn("ยานอนหลับ", self.spoken[-1]["th"])

    def test_staff_trace_shows_what_was_written_and_reasoning_runs_after(self):
        f, pid = self.sleeper()
        ok, msg = f.admin_action({"op": "ai_think", "pod_id": pid})
        self.assertFalse(ok, "nothing to look at before any coaching")
        f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.wait_ready(f, pid)
        v = f.ai_trace_view(pid)
        self.assertEqual((v["status"], v["content"]), ("spoken", self.reply))
        self.assertNotIn("msgs", v, "the prompt is not sent to the browser")
        self.assertEqual(next(p for p in f.snapshot()["pods"] if p["pod_id"] == pid)["ai_trace"], "spoken")
        kinds = []
        real = s.ai_trace.stream_chat

        def think_stream(messages, **kw):
            kinds.append(kw["think"])
            kw["on_update"]({"content": "", "thinking": "sleeper awake 20 min; suggest breathing", "tokens": []})
            return {"content": "", "thinking": "", "tokens": []}
        s.ai_trace.stream_chat = think_stream
        try:
            ok, msg = f.admin_action({"op": "ai_think", "pod_id": pid})
            self.assertTrue(ok, msg)
            for _ in range(100):
                if f.ai_trace_view(pid)["think_status"] == "done":
                    break
                time.sleep(0.02)
        finally:
            s.ai_trace.stream_chat = real
        v = f.ai_trace_view(pid)
        self.assertEqual((kinds, v["think_status"]), ([True], "done"))
        self.assertIn("breathing", v["thinking"])
        ok, msg = f.app_action({"op": "ai_think", "pod_id": pid, "pair_token": f.pods[pid]["pair_token"]})
        self.assertFalse(ok, "the sleeper's app cannot open the staff view")

    def test_model_offline_falls_back(self):
        def boom(*a, **k):
            raise TimeoutError("timed out")
        s.call_ollama_chat = boom
        f, pid = self.sleeper()
        f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.wait_ready(f, pid)
        self.assertIn("TimeoutError", f.pods[pid]["coach_source"])
        self.assertTrue(self.spoken)

    def test_abnormal_readings_go_to_staff_not_to_the_voice(self):
        f, pid = self.sleeper()
        f.pods[pid]["vitals"]["spo2"] = 88
        ok, msg = f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.assertFalse(ok)
        self.assertIn("SpO₂", msg)
        self.assertEqual(self.prompts, [])
        self.assertEqual(f.audit_log[0]["level"], "COACH_BLOCK")

    def test_cooldown_and_per_stay_limit(self):
        f, pid = self.sleeper()
        self.assertTrue(f.admin_action({"op": "sleep_coach", "pod_id": pid})[0])
        self.wait_ready(f, pid)
        ok, msg = f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.assertFalse(ok)
        self.assertIn("อีกครั้งได้ในอีก", msg)
        f.pods[pid]["coach_last"] = time.monotonic() - s.COACH_COOLDOWN_S - 1
        f.pods[pid]["coach_n"] = s.COACH_MAX_PER_STAY
        self.assertFalse(f.admin_action({"op": "sleep_coach", "pod_id": pid})[0])

    def test_not_just_before_wake_up(self):
        f, pid = self.sleeper(mins=60)
        f.pods[pid]["mins_to_boarding"] = 10
        ok, msg = f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.assertFalse(ok)
        self.assertIn("เวลาปลุก", msg)

    def test_view_only_console_cannot_trigger_it(self):
        f, pid = self.sleeper("corporate_nap", mins=None)
        ok, _ = f.admin_action({"op": "sleep_coach", "pod_id": pid})
        self.assertFalse(ok)

    def test_auto_offer_after_twenty_minutes_awake(self):
        f, pid = self.sleeper()
        rec = f.pods[pid]
        rec["zeep_override"] = {"ts_mono": time.monotonic(), "contact": True, "bpm": 66, "spo2": 97,
                                "stage_code": "Wake", "temp_c": 25.0, "co2_ppm": 800, "light_lux": 1.0}
        rec["wake_phase"] = "sleep"
        rec["awake_run_s"] = s.INSOMNIA_AWAKE_S - 1
        f.step_fleet(2.0)
        self.assertIn(rec.get("coach_state"), ("thinking", "ready"))
        self.wait_ready(f, pid)
        self.assertEqual(rec["coach_n"], 1)

    def test_sleeper_left_before_audio_finished_discards_it(self):
        f, pid = self.sleeper()
        f.admin_action({"op": "sleep_coach", "pod_id": pid})
        f.pods[pid]["stay_id"] = "someone-else"
        time.sleep(0.5)
        self.assertNotEqual(f.pods[pid].get("announce_kind"), "coach")


if __name__ == "__main__":
    unittest.main()
