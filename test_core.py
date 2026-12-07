"""Host checks for the identical inference code copied to MicroPython boards.

Run: python -m unittest discover -s examples/iot_esp32s3 -p test_core.py -v
These checks do not establish firmware/hardware performance or sensor accuracy.
"""

import unittest

from core import EventGate, FrozenMAD, TemplateMatcher
from scenarios import SignalSource, anomaly_rows, gesture_sequence


class FrozenMADTests(unittest.TestCase):
    def test_calibration_readiness_and_zero_mad_floor(self):
        detector = FrozenMAD(calibration_size=4)
        for _ in range(3):
            result = detector.observe(0.4)
            self.assertFalse(result["ready"])
            self.assertIsNone(result["score"])
        result = detector.observe(0.4)
        self.assertTrue(result["ready"])
        self.assertIsNone(result["score"])
        self.assertEqual(result["center"], 0.4)
        self.assertEqual(result["scale"], 0.01)
        self.assertFalse(detector.observe(0.41)["alarm"])
        self.assertTrue(detector.observe(0.8)["alarm"])

    def test_exact_mad_formula_and_threshold_boundary(self):
        detector = FrozenMAD(calibration_size=5, threshold=2, scale_floor=0.01)
        for value in [-2, -1, 0, 1, 2]:
            detector.observe(value)
        self.assertEqual(detector.center, 0)
        self.assertEqual(detector.scale, 1.4826)
        self.assertTrue(detector.observe(2 * 1.4826)["alarm"])
        self.assertFalse(detector.observe(1.99 * 1.4826)["alarm"])

    def test_minority_calibration_outlier_and_frozen_state(self):
        detector = FrozenMAD()
        for value in [0.4] * 63 + [0.95]:
            detector.observe(value)
        self.assertEqual(detector.center, 0.4)
        self.assertEqual(detector.scale, 0.01)
        for _ in range(100):
            self.assertTrue(detector.observe(0.9)["alarm"])
        self.assertEqual(detector.center, 0.4)
        self.assertEqual(len(detector._baseline), 0)

    def test_majority_contamination_is_exposed_not_magically_detected(self):
        detector = FrozenMAD()
        for value in [0.4] * 20 + [0.8] * 44:
            detector.observe(value)
        self.assertFalse(detector.observe(0.8)["alarm"])
        self.assertTrue(detector.observe(0.4)["alarm"])
        detector.reset()
        self.assertFalse(detector.ready)
        self.assertIsNone(detector.center)

    def test_invalid_inputs_do_not_poison_calibration(self):
        detector = FrozenMAD(calibration_size=3)
        for bad in [float("nan"), float("inf"), -float("inf"), None, True]:
            with self.assertRaises(ValueError):
                detector.observe(bad)
        self.assertEqual(len(detector._baseline), 0)
        for args in [{"calibration_size": 2}, {"calibration_size": 1025},
                     {"calibration_size": 4.0}, {"threshold": 0},
                     {"threshold": float("nan")}, {"scale_floor": -1}]:
            with self.assertRaises(ValueError):
                FrozenMAD(**args)

    def test_synthetic_spikes_are_detected_and_normal_controls_stay_quiet(self):
        detector = FrozenMAD()
        positives = negatives = 0
        for row in anomaly_rows("spike", 320, 9):
            result = detector.observe(row["value"])
            if row["expected_alarm"] is None:
                continue
            self.assertEqual(result["alarm"], row["expected_alarm"])
            positives += bool(row["expected_alarm"])
            negatives += not row["expected_alarm"]
        self.assertGreater(positives, 0)
        self.assertGreater(negatives, 0)


class TemplateTests(unittest.TestCase):
    def test_noisy_and_time_stretched_pulses(self):
        matcher = TemplateMatcher()
        for label in ("single", "double", "hold"):
            for length in (24, 48, 96, 160):
                for phase in (-0.02, 0.0, 0.02):
                    with self.subTest(label=label, length=length, phase=phase):
                        result = matcher.classify(gesture_sequence(label, length, 0.025, 13, phase))
                        self.assertEqual(result["label"], label)
                        self.assertLessEqual(result["distance"], matcher.distance_threshold)
                        self.assertGreaterEqual(result["margin"], matcher.ambiguity_margin)

    def test_unknown_controls_are_rejected(self):
        matcher = TemplateMatcher()
        for label in ("flat", "ramp", "oscillation", "triple"):
            for length in (24, 48, 96):
                with self.subTest(label=label, length=length):
                    result = matcher.classify(gesture_sequence(label, length, seed=7))
                    self.assertEqual(result["label"], "unknown")

    def test_ambiguity_rejection_is_independent_of_distance_cutoff(self):
        matcher = TemplateMatcher()
        mixture = [(a + b) / 2 for a, b in zip(matcher.templates["single"], matcher.templates["hold"])]
        result = matcher.classify(mixture)
        self.assertLess(result["distance"], matcher.distance_threshold)
        self.assertLess(result["margin"], matcher.ambiguity_margin)
        self.assertEqual(result["label"], "unknown")

    def test_isolated_spike_and_constant_plateaus_are_unknown(self):
        matcher = TemplateMatcher()
        for window in ([0.0] * 15 + [1.0] + [0.0] * 16,
                       [0.0] * 32, [1.0] * 32, [0.4] * 32):
            self.assertEqual(matcher.classify(window)["label"], "unknown")

    def test_shift_and_scale_invariance_with_raw_amplitude_guard(self):
        matcher = TemplateMatcher()
        original = gesture_sequence("double", noise=0)
        transformed = [value * 0.5 + 0.2 for value in original]
        self.assertEqual(matcher.classify(transformed)["label"], "double")
        self.assertEqual(matcher.classify([value * 0.01 for value in original])["label"], "unknown")

    def test_rejects_invalid_parameters_and_unbounded_windows(self):
        for args in [{"distance_threshold": 0}, {"distance_threshold": 1.1},
                     {"ambiguity_margin": -1}, {"ambiguity_margin": float("inf")},
                     {"min_amplitude": 0}]:
            with self.assertRaises(ValueError):
                TemplateMatcher(**args)
        matcher = TemplateMatcher()
        for sequence in [[], [0, 1, 0], [0] * 257, [0, 1, float("nan"), 0]]:
            with self.assertRaises(ValueError):
                matcher.classify(sequence)
        def forever():
            while True:
                yield 0.0
        with self.assertRaises(ValueError):
            matcher.classify(forever())


class EventGateTests(unittest.TestCase):
    def test_first_forced_change_and_hold(self):
        gate = EventGate(epsilon=0.125)
        self.assertEqual(gate.observe(0.5, 0)["reason"], "first")
        result = gate.observe(0.625, 1)
        self.assertFalse(result["send"])
        self.assertEqual(result["reconstructed"], 0.5)
        self.assertEqual(gate.observe(0.7, 2)["reason"], "change")
        self.assertEqual(gate.observe(0.7, 3, force=True)["reason"], "forced")

    def test_heartbeat_counts_observations_not_identifier_gap(self):
        gate = EventGate(heartbeat=3)
        self.assertEqual(gate.observe(0.4, 10)["reason"], "first")
        self.assertEqual(gate.observe(0.4, 999)["reason"], "hold")
        self.assertEqual(gate.observe(0.4, 1000)["reason"], "hold")
        self.assertEqual(gate.observe(0.4, 1001)["reason"], "heartbeat")

    def test_lossless_sampled_reconstruction_bound_over_signal_modes(self):
        for mode in ("normal", "spike", "step", "drift", "mixed"):
            for epsilon in (0.0, 0.01, 0.04, 0.2):
                gate = EventGate(epsilon=epsilon, heartbeat=20)
                source = SignalSource(mode, seed=19)
                receiver = None
                last_sent = 0
                for tick in range(500):
                    value = source.sample(tick)
                    result = gate.observe(value, tick, force=(tick % 113 == 0))
                    if result["send"]:
                        receiver = value
                        last_sent = tick
                    self.assertEqual(receiver, result["reconstructed"])
                    self.assertLessEqual(abs(value - receiver), epsilon + 1e-12)
                    self.assertLess(tick - last_sent, 20)

    def test_packet_loss_breaks_bound_and_is_not_hidden(self):
        gate = EventGate(epsilon=0.04)
        receiver = gate.observe(0.4, 0)["reconstructed"]
        sent = gate.observe(0.9, 1)
        self.assertTrue(sent["send"])
        # Deliberately drop the change packet: the receiver stays at 0.4.
        self.assertGreater(abs(0.9 - receiver), gate.epsilon)
        held = gate.observe(0.9, 2)
        self.assertFalse(held["send"])
        self.assertNotEqual(receiver, held["reconstructed"])

    def test_monotonic_identifiers_validation_and_reset(self):
        gate = EventGate()
        gate.observe(0.4, 5)
        for tick in [5, 4, -1, 6.0, True]:
            with self.assertRaises(ValueError):
                gate.observe(0.4, tick)
        with self.assertRaises(ValueError):
            gate.observe(float("nan"), 6)
        with self.assertRaises(ValueError):
            gate.observe(0.4, 6, force="yes")
        self.assertEqual(gate.observe(0.4, 6)["reason"], "hold")
        gate.reset()
        self.assertEqual(gate.observe(0.8, 0)["reason"], "first")
        for args in [{"epsilon": -1}, {"epsilon": float("nan")},
                     {"heartbeat": 0}, {"heartbeat": 1.5}, {"heartbeat": True}]:
            with self.assertRaises(ValueError):
                EventGate(**args)


class ScenarioTests(unittest.TestCase):
    def test_reproducibility_and_calibration_label_separation(self):
        first = list(anomaly_rows("mixed", 320, 22))
        self.assertEqual(first, list(anomaly_rows("mixed", 320, 22)))
        self.assertNotEqual(first, list(anomaly_rows("mixed", 320, 23)))
        self.assertTrue(all(row["expected_alarm"] is None for row in first[:64]))
        self.assertTrue(all(0 <= row["value"] <= 1 for row in first))
        self.assertEqual(set(row["phase"] for row in first),
                         {"normal", "calibration", "spike", "step", "drift"})


if __name__ == "__main__":
    unittest.main()
