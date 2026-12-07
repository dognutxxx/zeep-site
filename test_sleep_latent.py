"""Latent-to-latent layer for the sleep pod: encoder, state, anchors, quality gate, wire.
Run: python -m pytest -q test_sleep_latent.py"""
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import sleep_latent as sl  # noqa: E402
import sleep_latent_accuracy_eval as ev  # noqa: E402
import sleep_pod_server as s  # noqa: E402


def run(engine, reading, seconds):
    out = None
    for _ in range(seconds):
        out = engine.observe(reading, 1.0)
    return out


def live_vitals(profile):
    """Shape of rec["vitals"] produced by FleetManager.step_fleet."""
    p = s.POD_PROFILES[profile]
    return {"bpm": p["bpm"], "spo2": p["spo2"], "resp_rpm": p["resp"], "snore_db": p["snore"],
            "temp_c": p["temp_c"], "humidity_rh": p["humidity_rh"], "co2_ppm": p["co2_ppm"],
            "light_lux": p["light_lux"], "apnea_events": p["apnea_events"],
            "sensor_contact": p["contact"], "stage_code": p["stage_code"]}


class AnchorTests(unittest.TestCase):
    def test_anchors_match_server_profiles(self):
        for label, anchor in sl.ANCHOR_PROFILES.items():
            for key, value in anchor.items():
                self.assertEqual(s.POD_PROFILES[label][key], value, f"{label}.{key}")
        missing = set(s.POD_PROFILES) - set(sl.ANCHOR_PROFILES) - {"off_wrist_fault"}
        self.assertFalse(missing, f"profiles without an anchor: {missing}")

    def test_every_profile_retrieves_itself_from_live_vitals(self):
        for label in sl.ANCHOR_PROFILES:
            out = run(sl.SleepLatentEngine(), live_vitals(label), 60)
            self.assertEqual(out["label"], label)
            self.assertEqual(out["action"], sl.ANCHOR_ADVICE[label])
            self.assertLess(out["distance"], 1e-6)
        # The exact profile IS the anchor, so the case above holds for any encoder. A reading about one
        # night-to-night sigma away on every vital, in both directions, must still land on its own state.
        for sign in (1, -1):
            for label in sl.ANCHOR_PROFILES:
                v = live_vitals(label)
                v.update(bpm=v["bpm"] + 3 * sign, spo2=v["spo2"] - 0.5 * sign, resp_rpm=v["resp_rpm"] + sign,
                         snore_db=v["snore_db"] + 2 * sign, temp_c=v["temp_c"] + 0.3 * sign,
                         humidity_rh=v["humidity_rh"] + 2 * sign, co2_ppm=v["co2_ppm"] + 40 * sign,
                         light_lux=v["light_lux"] * 1.2 ** sign)
                out = run(sl.SleepLatentEngine(), v, 60)
                self.assertEqual(out["label"], label, (sign, out))
                self.assertGreater(out["distance"], 0.0)
                self.assertLess(out["distance"], 1.0, (sign, label))

    def test_anchor_geometry_supports_thresholds(self):
        m = sl.AnchorMemory()
        n = len(m.vectors)
        pairs = [sl._sq_dist(m.vectors[i], m.vectors[j]) for i in range(n) for j in range(i + 1, n)]
        self.assertGreater(min(pairs), 4 * sl.AMBIGUOUS_MARGIN)

    def test_midpoint_between_close_anchors_is_ambiguous(self):
        # sleep stage is a category, so the midpoint is taken in latent space (where it is exactly equidistant)
        m = sl.AnchorMemory()
        a, b = (m.vectors[m.labels.index(k)] for k in ("light_sleep", "zero_g_onset"))
        out = m.decide([(x + y) / 2 for x, y in zip(a, b)])
        self.assertEqual(out["label"], "ambiguous")
        self.assertEqual(out["action"], "observe")

    def test_lying_awake_in_the_dark_reads_as_insomnia_not_sleep_onset(self):
        out = run(sl.SleepLatentEngine(), live_vitals("insomnia_awake"), 60)
        self.assertEqual((out["label"], out["action"]), ("insomnia_awake", "offer_wind_down"))
        self.assertGreater(out["margin"], 1.0)
        # the stage axis carries the difference: dozing (N1) with a raised pulse is still "not asleep yet",
        # the same vitals once asleep (N2) read as light sleep
        dozing = dict(live_vitals("insomnia_awake"), stage_code="N1")
        self.assertEqual(run(sl.SleepLatentEngine(), dozing, 60)["label"], "insomnia_awake")
        asleep = dict(live_vitals("insomnia_awake"), stage_code="N2")
        self.assertEqual(run(sl.SleepLatentEngine(), asleep, 60)["label"], "light_sleep")
        # a reading with no sleep stage at all still works (awake axis defaults to asleep)
        no_stage = {k: v for k, v in live_vitals("light_sleep").items() if k != "stage_code"}
        self.assertEqual(run(sl.SleepLatentEngine(), no_stage, 60)["label"], "light_sleep")

    def test_far_state_is_unknown(self):
        hot = dict(sl.ANCHOR_PROFILES["light_sleep"], temp_c=34.0, humidity_rh=90, co2_ppm=2500)
        out = run(sl.SleepLatentEngine(), hot, 30)
        self.assertEqual(out["label"], "unknown")
        self.assertGreater(out["distance"], sl.UNKNOWN_DISTANCE)


class AccuracyEvalTests(unittest.TestCase):
    def test_headline_accuracy_does_not_read_the_true_stage(self):
        rng = random.Random(1)
        for state in sl.ANCHOR_PROFILES:
            self.assertNotIn("stage_code", ev.sample(state, ev.NOISE["real"], rng, "blank"))
            self.assertEqual(ev.sample(state, ev.NOISE["real"], rng, "true")["stage_code"],
                             sl.ANCHOR_PROFILES[state]["stage_code"])
        rep = ev.run(levels=("demo",), n_per=10, nights=1)
        self.assertEqual(rep["headline_stage_mode"], "blank")
        self.assertEqual(list(rep["by_stage_mode"]), ["blank", "perturbed", "true"])
        # without the stage, lying awake in the dark looks like light sleep: the stage was carrying that class
        acc = {m: b["single_shot"]["demo"]["latent"]["per_class"]["insomnia_awake"]["acc"]
               for m, b in rep["by_stage_mode"].items()}
        self.assertLess(acc["blank"], acc["true"])


class StateTests(unittest.TestCase):
    def test_state_moves_gradually_not_instantly(self):
        eng = sl.SleepLatentEngine()
        run(eng, sl.ANCHOR_PROFILES["light_sleep"], 60)
        out = eng.observe(sl.ANCHOR_PROFILES["snore_distress"], 1.0)
        self.assertEqual(out["label"], "light_sleep")  # one bad second is not a night
        out = run(eng, sl.ANCHOR_PROFILES["snore_distress"], 180)
        self.assertEqual(out["label"], "snore_distress")

    def test_trend_is_positive_while_worsening_and_negative_while_recovering(self):
        eng = sl.SleepLatentEngine()
        run(eng, sl.ANCHOR_PROFILES["light_sleep"], 120)
        worse = run(eng, sl.ANCHOR_PROFILES["snore_distress"], 90)
        self.assertGreater(worse["trend"], 1.0)
        run(eng, sl.ANCHOR_PROFILES["snore_distress"], 900)
        better = run(eng, sl.ANCHOR_PROFILES["light_sleep"], 90)
        self.assertLess(better["trend"], -1.0)

    def test_dt_scales_memory(self):
        a, b = sl.SleepLatentEngine(), sl.SleepLatentEngine()
        for e in (a, b):
            e.observe(sl.ANCHOR_PROFILES["light_sleep"], 1.0)
        a.observe(sl.ANCHOR_PROFILES["snore_distress"], 1.0)
        b.observe(sl.ANCHOR_PROFILES["snore_distress"], 60.0)
        self.assertGreater(b.state[3], a.state[3])

    def test_demo_night_round_trip(self):
        rows, _ = sl.demo_night()
        labels = [o["label"] for _, o in rows]
        self.assertEqual(labels[0], "light_sleep")
        self.assertIn("snore_distress", labels)
        self.assertIn("no_signal", labels)
        self.assertEqual(labels[-1], "light_sleep")


class QualityGateTests(unittest.TestCase):
    def test_contact_loss_holds_state(self):
        eng = sl.SleepLatentEngine()
        run(eng, sl.ANCHOR_PROFILES["snore_distress"], 60)
        before = list(eng.state)
        out = run(eng, live_vitals("off_wrist_fault"), 30)
        self.assertEqual(out["label"], "no_signal")
        self.assertEqual(out["quality"], "no_contact")
        self.assertEqual(out["nearest_label"], "snore_distress")
        self.assertEqual(eng.state, before)

    def test_invalid_reading_does_not_crash_or_move_state(self):
        eng = sl.SleepLatentEngine()
        run(eng, sl.ANCHOR_PROFILES["light_sleep"], 10)
        before = list(eng.state)
        for bad in ({"bpm": float("nan")}, dict(sl.ANCHOR_PROFILES["light_sleep"], spo2="x"),
                    dict(sl.ANCHOR_PROFILES["light_sleep"], co2_ppm=None), {}):
            out = eng.observe(bad, 1.0)
            self.assertEqual(out["quality"], "invalid")
        self.assertEqual(eng.state, before)

    def test_no_signal_before_first_reading(self):
        out = sl.SleepLatentEngine().observe(live_vitals("off_wrist_fault"), 1.0)
        self.assertEqual(out["label"], "no_signal")
        self.assertIsNone(out["distance"])

    def test_bad_dt_rejected(self):
        with self.assertRaises(ValueError):
            sl.SleepLatentEngine().observe(sl.ANCHOR_PROFILES["light_sleep"], 0)


class WireTests(unittest.TestCase):
    def test_receiver_decides_same_label_from_latent_only(self):
        mem = sl.AnchorMemory()
        for label in sl.ANCHOR_PROFILES:
            eng = sl.SleepLatentEngine(memory=mem)
            run(eng, sl.ANCHOR_PROFILES[label], 60)
            blob = sl.to_wire(42, eng.state)
            self.assertEqual(len(blob), sl.WIRE_BYTES)
            pod, state = sl.from_wire(blob)
            self.assertEqual(pod, 42)
            self.assertEqual(mem.decide(state)["label"], label)
            self.assertTrue(all(abs(x - y) <= 0.5 / sl.WIRE_SCALE + 1e-9 for x, y in zip(state, eng.state)))

    def test_tampered_or_truncated_packet_rejected(self):
        blob = bytearray(sl.to_wire(1, [0.5] * sl.DIM))
        blob[6] ^= 1
        with self.assertRaises(ValueError):
            sl.from_wire(bytes(blob))
        with self.assertRaises(ValueError):
            sl.from_wire(bytes(blob[:-1]))

    def test_snapshot_is_json_shaped(self):
        eng = sl.SleepLatentEngine()
        run(eng, sl.ANCHOR_PROFILES["deep_sleep"], 5)
        snap = eng.snapshot()
        self.assertEqual(len(snap["axes"]), sl.DIM)
        self.assertEqual(len(snap["prototypes"]), len(sl.ANCHOR_PROFILES))
        self.assertTrue(all(math.isfinite(v) for v in snap["state"]))


if __name__ == "__main__":
    unittest.main()
