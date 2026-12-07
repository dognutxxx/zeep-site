"""Post-sleep report: metrics, snoring screen, spoken text in 3 languages, and the end-to-end stay.
Run: python -m pytest -q test_sleep_report.py"""
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import sleep_coach  # noqa: E402
import sleep_pod_server as s  # noqa: E402
import sleep_report as sr  # noqa: E402
import sleep_intelligence as si  # noqa: E402


def night(script):
    """script: list of (minutes, stage, snore_db, spo2, apnea)."""
    n = sr.new_night()
    for mins, stage, snore, spo2, apnea in script:
        for _ in range(int(mins)):
            sr.tick(n, 60, stage, snore, spo2, apnea)
    return n


class ReportMetricsTests(unittest.TestCase):
    def test_cbti_metrics(self):
        n = night([(25, "Wake", 35, 97, 0), (60, "N2", 40, 96, 0), (5, "Wake", 35, 97, 0), (30, "N3", 40, 96, 0),
                   (20, "REM", 40, 96, 0)])
        r = sr.build(n)
        self.assertEqual(r["time_in_bed_min"], 140)
        self.assertEqual(r["onset_min"], 26)          # asleep in the 26th minute
        self.assertEqual(r["awakenings"], 1)
        self.assertEqual(r["waso_min"], 5)
        self.assertEqual(r["sleep_min"], 110)
        self.assertEqual(r["efficiency_pct"], round(100 * 110 / 140))
        self.assertEqual(r["tip"], "slow_onset")
        self.assertFalse(r["screen_concern"])

    def test_snoring_with_low_oxygen_raises_the_screen(self):
        r = sr.build(night([(5, "N1", 40, 96, 0), (40, "N3", 63, 90, 2)]))
        self.assertGreaterEqual(r["snore_min"], 20)
        self.assertTrue(r["screen_concern"])

    def test_snoring_with_low_oxygen_is_said_as_such(self):
        r = sr.build(night([(5, "N1", 40, 96, 0), (40, "N3", 63, 90, 2)]))
        self.assertIn("Snoring came with dips in oxygen", sr.spoken(r, "en"))

    def test_breathing_pauses_alone_are_not_called_snoring(self):
        # 60 min of N2 with 6 apnea events and no snoring
        r = sr.build(night([(60, "N2", 40, 96, 6)]))
        self.assertTrue(r["screen_concern"])
        self.assertEqual(r["screen_reasons"], ["apnea"])
        en = sr.spoken(r, "en")
        self.assertIn("pauses in breathing", en)
        self.assertNotIn("Snoring", en)
        self.assertNotIn("เสียงกรน", sr.spoken(r, "th"))
        self.assertNotIn("打鼾", sr.spoken(r, "zh"))

    def test_low_oxygen_alone_is_not_called_snoring(self):
        r = sr.build(night([(60, "N2", 40, 88, 0)]))
        self.assertEqual(r["screen_reasons"], ["low_o2"])
        en = sr.spoken(r, "en")
        self.assertIn("oxygen level dipped below 90 percent", en)
        self.assertNotIn("Snoring", en)

    def test_bed_head_is_mentioned_only_when_the_bed_moved(self):
        n = night([(5, "N1", 40, 96, 0), (40, "N3", 63, 96, 0)])
        quiet = sr.build(n)
        self.assertNotIn("raised the bed head", sr.spoken(quiet, "en"))
        self.assertNotIn("ยกหัวเตียง", sr.spoken(quiet, "th"))
        self.assertNotIn("床头", sr.spoken(quiet, "zh"))
        sr.note_bed_move(n)
        moved = sr.build(n)
        self.assertEqual(moved["bed_moves"], 1)
        self.assertIn("raised the bed head", sr.spoken(moved, "en"))
        self.assertIn("ยกหัวเตียง", sr.spoken(moved, "th"))
        self.assertIn("床头", sr.spoken(moved, "zh"))
        sr.note_bed_move(None)   # a move before the night started is not counted and does not crash

    def test_snore_threshold_is_the_beds_snoring_rule(self):
        self.assertEqual(sr.SNORE_DB, si.snore_rule()[0])

    def test_snoring_alone_does_not(self):
        self.assertFalse(sr.build(night([(5, "N1", 40, 96, 0), (40, "N3", 63, 96, 0)]))["screen_concern"])

    def test_no_report_without_time_in_bed(self):
        self.assertIsNone(sr.build(None))
        self.assertIsNone(sr.build(sr.new_night()))

    def test_spoken_text_in_each_language_is_safe(self):
        r = sr.build(night([(25, "Wake", 35, 97, 0), (40, "N3", 63, 90, 2)]))
        for lang in ("th", "en", "zh"):
            text = sr.spoken(r, lang)
            self.assertTrue(text)
            self.assertIsNone(sleep_coach._has_banned(text.replace("ไม่ใช่การวินิจฉัย", "").replace("not a diagnosis", "")
                                                    .replace("不是医学诊断", "").replace("Sleep Test", ""), lang), (lang, text))
        self.assertIn("sleep test", sr.spoken(r, "en").lower())


class ReportFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="report_test_"))
        self.saved = (s.synthesize, s.ANNOUNCE_DIR, s.REPORT_DELAY_S)
        self.spoken = []
        s.ANNOUNCE_DIR = self.tmp / "ann"
        s.REPORT_DELAY_S = 0.05

        def fake(script, out):
            self.spoken.append(script)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"ID3" + b"\0" * 6000)
            return True
        s.synthesize = fake

    def tearDown(self):
        s.synthesize, s.ANNOUNCE_DIR, s.REPORT_DELAY_S = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stay_produces_a_report_and_speaks_it_in_the_guests_language(self):
        f = s.FleetManager(db_path=self.tmp / "r.db", profile="airport_dxb")
        pid = next(k for k, r in f.pods.items() if r["status"] == "available")
        f.admin_action({"op": "checkin", "pod_id": pid, "guest_name": "Ms. Lin Yue", "flight_no": "EK362",
                        "mins_to_boarding": 180, "by": "staff", "lang": "zh"})
        rec = f.pods[pid]
        rec["welcome_done"], rec["wake_phase"] = True, "sleep"
        ov = {"ts_mono": time.monotonic(), "contact": True, "bpm": 62, "spo2": 96, "stage_code": "Wake",
              "noise_dba": 38, "co2_ppm": 800, "temp_c": 25}
        rec["zeep_override"] = ov
        for stage, ticks, snore in (("Wake", 20, 38), ("N2", 40, 40), ("N3", 30, 63)):
            ov.update(stage_code=stage, snore_db=snore, ts_mono=time.monotonic())   # the app's snore detector
            for _ in range(ticks):
                f.step_fleet(60.0)   # one tick = one minute of pod time
        n = rec["night"]
        self.assertIsNotNone(n)
        # finish the wake ramp
        rec["wake_phase"], rec["wake_t0"], rec["wake_ramp_min"] = "waking", f.ops_clock_s - 3600, 10
        f.step_fleet(1.0)
        self.assertEqual(rec["wake_phase"], "awake")
        r = rec["report"]
        self.assertIsNotNone(r)
        self.assertGreaterEqual(r["onset_min"], 15)
        self.assertGreaterEqual(r["snore_min"], 20)
        for _ in range(40):
            if rec.get("announce_kind") == "report":
                break
            time.sleep(0.05)
        self.assertEqual(rec["announce_kind"], "report")
        self.assertTrue(self.spoken[-1]["zh"].startswith("这是您的睡眠总结"))
        self.assertEqual(f.app_view(pid)["report"]["sleep_min"], r["sleep_min"])


if __name__ == "__main__":
    unittest.main()
