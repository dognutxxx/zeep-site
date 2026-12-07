"""Zeep Sleep Intelligence Engine: safety rules, what it recommends, what it learns, and what it flags.
Run: python -m pytest -q test_sleep_intelligence.py"""
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import sleep_intelligence as si  # noqa: E402


def vitals(**kw):
    v = {"temp_c": 24.0, "humidity_rh": 55, "co2_ppm": 700, "bpm": 60, "rmssd_ms": 55, "resp_rpm": 14,
         "snore_db": 38, "light_lux": 1.0, "sensor_contact": True, "sleep_score": 80, "stage_code": "N2",
         "apnea_events": 0, "source_tag": "ZEEP_LIVE", "z_mad": 0.0, "sleep_state": "calm"}
    v.update(kw)
    return v


def occupied(**kw):
    rec = {"status": "occupied", "target_head_deg": 0.0, "target_knee_deg": 0.0, "safety_lock": True,
           "mins_to_boarding": 180}
    rec.update(kw)
    return rec


def feed(z, temp_c, scores, source_tag="ZEEP_LIVE", pid="P1", t0=0.0):
    """One observation per score, spaced past the bank's de-duplication interval."""
    t = t0
    for sc in scores:
        z.observe(pid, vitals(temp_c=temp_c, sleep_score=sc, source_tag=source_tag), True, now=t)
        t += si.OBSERVE_EVERY_S + 1
    return t


def by_id(acts, aid):
    return next((a for a in acts if a["id"] == aid), None)


class SafetyCheckTests(unittest.TestCase):
    def setUp(self):
        self.z = si.SleepIntelligence()

    def test_empty_pod_blocks_everything(self):
        ok, _ = self.z.safety_check({"status": "available"}, vitals(), "ac", 24)
        self.assertFalse(ok)

    def test_bed_is_locked_in_deep_sleep_by_any_signal(self):
        for v in (vitals(stage_code="N3"),                                  # the sleep stage alone
                  vitals(stage_code="N2", latent={"label": "deep_sleep"}),  # the latent alone
                  vitals(sleep_state="deep_sleep_candidate")):              # the HR tracker alone
            ok, why = self.z.safety_check(occupied(), v, "bed")
            self.assertFalse(ok, v)
            self.assertIn("Safety Lock", why)

    def test_bed_may_move_in_light_sleep(self):
        self.assertTrue(self.z.safety_check(occupied(), vitals(stage_code="N2"), "bed")[0])

    def test_lost_wrist_sensor_locks_the_bed(self):
        self.assertFalse(self.z.safety_check(occupied(), vitals(sensor_contact=False), "bed")[0])

    def test_admin_bypass_unlocks_deep_sleep(self):
        self.assertTrue(self.z.safety_check(occupied(safety_lock=False), vitals(stage_code="N3"), "bed")[0])

    def test_ac_set_point_must_be_in_the_safe_range(self):
        self.assertFalse(self.z.safety_check(occupied(), vitals(), "ac", 18)[0])
        self.assertFalse(self.z.safety_check(occupied(), vitals(), "ac", 30)[0])
        self.assertTrue(self.z.safety_check(occupied(), vitals(), "ac", 24)[0])


class BestTempTests(unittest.TestCase):
    def setUp(self):
        self.z = si.SleepIntelligence()
        self.rng = random.Random(7)

    def scores(self, mean, sd, n):
        return [max(1, round(self.rng.gauss(mean, sd))) for _ in range(n)]

    def test_clear_real_difference_is_learned(self):
        t = feed(self.z, 23.2, self.scores(86, 3, 40))
        feed(self.z, 25.2, self.scores(70, 3, 40), t0=t)
        best = self.z.best_temp()
        self.assertIsNotNone(best)
        self.assertLessEqual(abs(best["temp_c"] - 23.25), 0.25)

    def test_simulated_scores_teach_nothing(self):
        # the simulator scores 24 °C best by construction; learning that back is not a finding
        t = feed(self.z, 24.2, self.scores(88, 2, 60), source_tag="POD_SIM")
        feed(self.z, 26.2, self.scores(60, 2, 60), source_tag="POD_SIM", t0=t)
        self.assertIsNone(self.z.best_temp())

    def test_stale_feed_teaches_nothing(self):
        t = feed(self.z, 23.2, self.scores(86, 3, 40), source_tag="ZEEP_STALE")
        feed(self.z, 25.2, self.scores(70, 3, 40), source_tag="ZEEP_STALE", t0=t)
        self.assertIsNone(self.z.best_temp())

    def test_constant_scores_pick_no_bin(self):
        # a live feed that never sends a real score repeats one number for every temperature
        t = feed(self.z, 23.2, [89] * 40)
        feed(self.z, 25.2, [89] * 40, t0=t)
        self.assertIsNone(self.z.best_temp())

    def test_lead_within_the_noise_picks_no_bin(self):
        t = feed(self.z, 23.2, self.scores(80, 15, 25))
        feed(self.z, 25.2, self.scores(79, 15, 25), t0=t)
        self.assertIsNone(self.z.best_temp())

    def test_too_few_samples_pick_no_bin(self):
        t = feed(self.z, 23.2, [90] * (si.MIN_BIN_N - 1))
        feed(self.z, 25.2, [60] * (si.MIN_BIN_N - 1), t0=t)
        self.assertIsNone(self.z.best_temp())

    def test_a_single_bin_has_nothing_to_beat(self):
        feed(self.z, 23.2, self.scores(86, 3, 60))
        self.assertIsNone(self.z.best_temp())

    def test_missing_score_is_not_a_sample(self):
        t = feed(self.z, 23.2, [None] * 40)
        feed(self.z, 25.2, [None] * 40, t0=t)
        self.assertEqual(self.z.temp_table(), [])


class RecommendTests(unittest.TestCase):
    def setUp(self):
        self.z = si.SleepIntelligence()

    def learn_23_is_best(self):
        rng = random.Random(3)
        t = feed(self.z, 23.2, [round(rng.gauss(86, 3)) for _ in range(40)])
        feed(self.z, 25.2, [round(rng.gauss(70, 3)) for _ in range(40)], t0=t)

    def test_no_ac_change_without_a_real_finding(self):
        rng = random.Random(1)
        t = feed(self.z, 24.2, [round(rng.gauss(88, 2)) for _ in range(60)], source_tag="POD_SIM")
        feed(self.z, 26.2, [round(rng.gauss(60, 2)) for _ in range(60)], source_tag="POD_SIM", t0=t)
        acts = self.z.recommend(occupied(), vitals(temp_c=26.5), {"ac": True, "ac_temp": 26})
        self.assertIsNone(by_id(acts, "ac_best_temp"))

    def test_ac_follows_a_real_finding(self):
        self.learn_23_is_best()
        a = by_id(self.z.recommend(occupied(), vitals(temp_c=25.5), {"ac": True, "ac_temp": 26}), "ac_best_temp")
        self.assertIsNotNone(a)
        self.assertTrue(a["safe"])
        self.assertLessEqual(abs(a["action"][0]["temp"] - 23.25), 0.75)

    def test_clinical_ac_lock_wins(self):
        self.learn_23_is_best()
        acts = self.z.recommend(occupied(ac_locked=True), vitals(temp_c=25.5), {"ac": True, "ac_temp": 26})
        self.assertIsNone(by_id(acts, "ac_best_temp"))

    def test_manual_hold_keeps_the_ai_off_that_control(self):
        self.learn_23_is_best()
        rec = occupied(manual_hold={"ac": 1000.0 + si.MANUAL_HOLD_S})
        held = by_id(self.z.recommend(rec, vitals(temp_c=25.5), {"ac": True, "ac_temp": 26}, now=1000.0),
                     "ac_best_temp")
        self.assertIsNone(held["action"])
        after = by_id(self.z.recommend(rec, vitals(temp_c=25.5), {"ac": True, "ac_temp": 26},
                                       now=1001.0 + si.MANUAL_HOLD_S), "ac_best_temp")
        self.assertIsNotNone(after["action"])

    def test_snoring_card_reports_the_servers_head_raise_and_never_moves_the_bed(self):
        snore_db, apnea_min = si.snore_rule()
        self.assertEqual((snore_db, apnea_min), (58.0, 3))
        cases = ((vitals(snore_db=58, stage_code="N2"), "รอช่วง N3/REM"),
                 (vitals(snore_db=58, stage_code="N3"), "ยกช้าๆ"),
                 (vitals(snore_db=40, apnea_events=3, stage_code="N1"), "หยุดหายใจ"))
        for v, status in cases:
            a = by_id(self.z.recommend(occupied(), v, {}), "hobe")
            self.assertIsNotNone(a, v)
            self.assertIsNone(a["action"], "the server's snoring rule owns the bed")
            self.assertIn("10°", a["title"])
            self.assertIn(status, a["title"])

    def test_ai_auto_never_lifts_a_light_sleeper_for_snoring(self):
        self.z.auto["P1"] = True
        act = self.z.due_auto_action("P1", occupied(), vitals(snore_db=64, stage_code="N1"), {}, now=1000.0)
        self.assertFalse(act and act["id"] == "hobe", act)

    def test_no_head_raise_below_the_snoring_rule_or_once_raised(self):
        self.assertIsNone(by_id(self.z.recommend(occupied(), vitals(snore_db=57, stage_code="REM"), {}), "hobe"))
        self.assertIsNone(by_id(self.z.recommend(occupied(target_head_deg=10.0), vitals(snore_db=64), {}), "hobe"))

    def test_vent_card_only_when_the_fan_really_is_at_level_2(self):
        self.assertIsNone(by_id(self.z.recommend(occupied(), vitals(co2_ppm=1050), {}), "co2_vent"))
        self.assertIsNotNone(by_id(self.z.recommend(occupied(), vitals(co2_ppm=1150), {}), "co2_vent"))

    def test_deep_sleep_pulse_drop_does_not_call_staff(self):
        acts = self.z.recommend(occupied(), vitals(stage_code="N3", bpm=52, z_mad=-4.5), {})
        self.assertIsNone(by_id(acts, "hr_check"))

    def test_raised_or_out_of_range_pulse_calls_staff(self):
        for v in (vitals(bpm=88, z_mad=3.4), vitals(bpm=135, z_mad=1.0), vitals(bpm=38, z_mad=-2.0)):
            self.assertIsNotNone(by_id(self.z.recommend(occupied(), v, {}), "hr_check"), v)

    def test_wake_window_only_reports(self):
        acts = self.z.recommend(occupied(wake_phase="window"), vitals(snore_db=64), {})
        self.assertEqual([a["id"] for a in acts], ["auto_wake"])
        self.assertIsNone(acts[0]["action"])


class AutoModeTests(unittest.TestCase):
    def test_auto_mode_acts_then_waits_out_its_cooldown(self):
        z = si.SleepIntelligence()
        rec, v, controls = occupied(), vitals(stage_code="N2"), {"warm": True, "brightness": 40}
        self.assertIsNone(z.due_auto_action("P1", rec, v, controls, now=0.0))     # opt-in only
        z.auto["P1"] = True
        first = z.due_auto_action("P1", rec, v, controls, now=0.0)
        self.assertEqual(first["id"], "dim_light")
        self.assertIsNone(z.due_auto_action("P1", rec, v, controls, now=si.AUTO_EVERY_S - 1))
        self.assertIsNone(z.due_auto_action("P1", rec, v, controls, now=si.AUTO_EVERY_S + 1))   # cooldown
        again = z.due_auto_action("P1", rec, v, controls, now=si.ACTION_COOLDOWN_S + si.AUTO_EVERY_S)
        self.assertEqual(again["id"], "dim_light")

    def test_auto_mode_never_runs_an_unsafe_action(self):
        z = si.SleepIntelligence()
        z.auto["P1"] = True
        # snoring in deep sleep: the head-raise card exists but the deep-sleep lock vetoes it
        self.assertIsNone(z.due_auto_action("P1", occupied(), vitals(stage_code="N3", snore_db=64), {}, now=0.0))

    def test_new_stay_starts_without_auto_mode(self):
        z = si.SleepIntelligence()
        z.auto["P1"] = True
        z.reset_pod("P1")
        self.assertIsNone(z.due_auto_action("P1", occupied(), vitals(), {"warm": True}, now=0.0))


class SenseAndPredictTests(unittest.TestCase):
    def test_window_features_use_the_given_clock(self):
        z = si.SleepIntelligence()
        for i in range(13):
            z.observe("P1", vitals(bpm=60 + (i % 2) * 2, co2_ppm=700 + i * 10), True, now=1000.0 + 10 * i)
        w = z.window_features("P1", now=1120.0)
        self.assertEqual(w["window_s"], 120)
        self.assertEqual(w["bpm_avg_5m"], round((7 * 60 + 6 * 62) / 13, 1))
        self.assertEqual(w["co2_max_5m"], 820)
        self.assertEqual(z.window_features("P1", now=1120.0 + 600), {})   # all older than five minutes

    def test_predicted_score_follows_the_neighbours(self):
        z = si.SleepIntelligence()
        t = 0.0
        for i in range(60):
            stuffy = i % 2
            z.observe("P1", vitals(co2_ppm=1300 if stuffy else 650, sleep_score=60 if stuffy else 90), True, now=t)
            t += si.OBSERVE_EVERY_S + 1
        self.assertGreater(z.predict_score(vitals(co2_ppm=660))["score"],
                           z.predict_score(vitals(co2_ppm=1280))["score"])
        self.assertIsNone(z.predict_score(vitals(sensor_contact=False)))
        self.assertIsNone(si.SleepIntelligence().predict_score(vitals()))     # empty bank

    def test_anomaly_flags_only_the_odd_sensor(self):
        z = si.SleepIntelligence()
        rng = random.Random(5)
        t = 0.0
        for _ in range(80):
            z.observe("P1", vitals(co2_ppm=700 + rng.randint(-40, 40), temp_c=24 + rng.uniform(-0.5, 0.5)), True, now=t)
            t += si.OBSERVE_EVERY_S + 1
        flags = z.anomalies(vitals(co2_ppm=2400, temp_c=24.1))
        self.assertEqual([f["feature"] for f in flags], ["co2_ppm"])
        self.assertEqual(z.anomalies(vitals(co2_ppm=710, temp_c=24.1)), [])
        self.assertEqual(si.SleepIntelligence().anomalies(vitals(co2_ppm=2400)), [])   # too little data


if __name__ == "__main__":
    unittest.main()


class LearningSurvivesARestart(unittest.TestCase):
    """What ZSIE learns must come back after export_state -> load_state, and only real readings travel."""

    def feed(self, z, source, temp, pid, n=25, score=80):
        for i in range(n):
            v = {"sensor_contact": True, "sleep_score": score, "temp_c": temp, "bpm": 60, "source_tag": source}
            z.observe(pid, v, True, now=1000.0 + i * si.OBSERVE_EVERY_S)

    def test_real_learning_round_trips_and_simulator_rows_do_not(self):
        z = si.SleepIntelligence()
        self.feed(z, "ZEEP_LIVE", 23.2, "P1", score=90)
        self.feed(z, "POD_SIM", 25.2, "P2", score=40)
        self.assertEqual(len(z.bank), 50, "both kinds are in memory")
        z2 = si.SleepIntelligence()
        self.assertEqual(z2.load_state(json.loads(json.dumps(z.export_state()))), 25)
        self.assertEqual(len(z2.bank), 25, "simulator rows are not persisted")
        self.assertEqual(z2.temp_table(), z.temp_table())

    def test_malformed_state_is_skipped_not_fatal(self):
        z = si.SleepIntelligence()
        self.assertEqual(z.load_state({"v": 99, "bank": [[1] * 9]}), 0)
        self.assertEqual(z.load_state({"v": 1, "bank": [[1, 2], "x", [float("nan")] * 9], "temp_stats": [["a"]]}), 0)
        self.assertEqual(len(z.bank), 0)
