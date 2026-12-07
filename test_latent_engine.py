"""Host tests for the identical latent engine used on ESP32-S3."""

import math
import random
import unittest
from trajectory_benchmark import run as trajectory_run

from latent_engine import (AnalyticSensorEncoder, Int8AssociativeLatentEngine,
                           Int8SensorEncoder, ModellessLatentEngine)


class LatentEngineTests(unittest.TestCase):
    def test_int8_projection_matches_original_operator(self):
        rng = random.Random(20260912)
        encoder = Int8SensorEncoder()
        output = [0] * 16
        for _ in range(2000):
            values = [rng.uniform(-100, 150) for _ in range(6)]
            self.assertIs(encoder.encode_into(*values[:4], output, *values[4:]), output)
            clip = lambda x: max(-128, min(127, int(x)))
            t = clip(round((values[0] - 27) * 8))
            h = clip(round((values[1] - 55) * 2))
            dt = clip(round(values[2] * 32))
            dh = clip(round(values[3] * 4))
            raw = [t, h, dt, dh] + [clip(abs(v)) for v in (t, h, dt, dh)]
            expected = raw + [clip(sum((((i+3)*(f+5)+i*f) % 3 - 1) * raw[f]
                                       for f in range(8)) >> 2) for i in range(8, 14)]
            expected += [clip(round(values[4]*16)), clip(round(values[5]*2))]
            self.assertEqual(output, expected)

    def test_trajectory_benchmark_has_no_stable_false_rising(self):
        report = trajectory_run()
        self.assertEqual(report["stable_rising_false_positives"], 0)
        self.assertGreater(report["transition_rising_hits"], 0)

    def test_trajectory_benchmark_gate_reduces_step_settle_latency(self):
        report = trajectory_run()
        self.assertLess(report["gated_step_hot_latency_frames"],
                        report["baseline_step_hot_latency_frames"])
        self.assertEqual(report["gated_stable_false_rising"], 0)

    def test_trajectory_benchmark_retrieves_falling_after_reversal(self):
        report = trajectory_run()
        self.assertEqual(report["gated_reversal_stale_rising_frames"], 0)
        self.assertEqual(report["baseline_reversal_stale_rising_frames"], 0)
        self.assertEqual(report["baseline_reversal_first_label"], "falling")
    def test_supported_dimensions_are_unit_norm_and_deterministic(self):
        for dimension in (4, 8, 16, 32):
            encoder = AnalyticSensorEncoder(dimension)
            first = [0.0] * dimension
            second = [0.0] * dimension
            encoder.encode_into(31, 67, 0.4, -2, first)
            encoder.encode_into(31, 67, 0.4, -2, second)
            self.assertEqual(first, second)
            self.assertAlmostEqual(math.sqrt(sum(value * value for value in first)), 1.0)

    def test_flow_updates_latent_state_and_retrieves_regimes(self):
        cases = ((27, 55, "comfortable"), (28, 82, "humid"),
                 (36, 55, "hot"), (36, 82, "hot_humid"))
        for temperature, humidity, expected in cases:
            engine = ModellessLatentEngine(8, state_alpha=0.0)
            result = engine.observe(temperature, humidity)
            self.assertEqual(result["label"], expected)
            self.assertEqual(len(engine.snapshot()["state"]), 8)

    def test_rising_uses_temporal_delta_not_absolute_heat(self):
        engine = ModellessLatentEngine(16, state_alpha=0.0)
        engine.observe(30.0, 60.0)
        result = engine.observe(31.2, 60.0)
        self.assertEqual(result["label"], "rising")
        self.assertAlmostEqual(result["delta_temperature"], 1.2)

    def test_current_decision_reads_without_mutating_state(self):
        engine = ModellessLatentEngine(4)
        engine.observe(28.0, 55.0)
        before = list(engine.state)
        decision = engine.current_decision()
        self.assertEqual(decision["label"], "comfortable")
        self.assertEqual(engine.state, before)

    def test_bad_inputs_and_dimensions_are_rejected(self):
        with self.assertRaises(ValueError):
            AnalyticSensorEncoder(7)
        engine = ModellessLatentEngine()
        for temperature, humidity in ((float("nan"), 50), (25, 101), (-21, 50)):
            with self.assertRaises(ValueError):
                engine.observe(temperature, humidity)

    def test_numeric_payload_scales_linearly_with_dimension(self):
        sizes = [ModellessLatentEngine(dim).snapshot()["numeric_payload_bytes"]
                 for dim in (4, 8, 16, 32)]
        self.assertEqual(sizes, sorted(sizes))
        self.assertEqual(sizes[-1], sizes[0] * 8)

    def test_int8_associative_engine_is_bounded_and_retrieves_anchors(self):
        encoder = Int8SensorEncoder()
        vector = [0] * 16
        encoder.encode_into(36, 55, 0, 0, vector)
        self.assertTrue(all(isinstance(value, int) and -128 <= value <= 127
                            for value in vector))
        engine = Int8AssociativeLatentEngine()
        self.assertEqual(engine.observe(27, 55)["label"], "comfortable")
        self.assertEqual(Int8AssociativeLatentEngine().observe(36, 55)["label"], "hot")
        snapshot = engine.snapshot()
        self.assertEqual(snapshot["dimension"], 16)
        self.assertEqual(snapshot["memory_slots_used"], 6)
        self.assertLessEqual(snapshot["associative_memory_bytes"], 152)

    def test_int8_encoder_reserves_signed_coordinates_for_acceleration(self):
        encoder = Int8SensorEncoder()
        vector = [0] * 16
        encoder.encode_into(30, 60, 0.4, -0.5, vector,
                            acceleration_temperature=1.2,
                            acceleration_humidity=-3.0)
        self.assertGreater(vector[14], 0)
        self.assertLess(vector[15], 0)
        self.assertTrue(all(-128 <= value <= 127 for value in vector))

    def test_int8_humidity_reference_is_calibratable_without_changing_scale(self):
        default = Int8SensorEncoder()
        calibrated = Int8SensorEncoder(humidity_reference_percent=38.0)
        default_vector = [0] * 16
        calibrated_vector = [0] * 16
        default.encode_into(38.0, 38.0, 0.0, 0.0, default_vector)
        calibrated.encode_into(38.0, 38.0, 0.0, 0.0, calibrated_vector)
        self.assertEqual(default_vector[1], -34)
        self.assertEqual(calibrated_vector[1], 0)
        self.assertEqual(calibrated_vector[5], 0)
        engine = Int8AssociativeLatentEngine(
            state_alpha=0.0, humidity_reference_percent=38.0)
        self.assertEqual(engine.snapshot()["humidity_reference_percent"], 38.0)

    def test_int8_associative_current_decision_is_read_only(self):
        engine = Int8AssociativeLatentEngine()
        engine.observe(36, 55)
        before = [list(vector) for vector in engine.memory.vectors]
        engine.current_decision()
        self.assertEqual(engine.memory.vectors, before)

    def test_int8_trajectory_retains_positive_temperature_direction(self):
        engine = Int8AssociativeLatentEngine(state_alpha=0.0)
        engine.observe(30.0, 60.0)
        result = engine.observe(31.2, 60.0)
        self.assertGreater(result["delta_temperature"], 1.0)
        self.assertEqual(result["label"], "rising")
        self.assertGreater(result["acceleration_temperature"], 1.0)

    def test_int8_trajectory_retrieves_a_falling_advisory_anchor(self):
        engine = Int8AssociativeLatentEngine(state_alpha=0.0)
        engine.observe(30.0, 60.0)
        result = engine.observe(28.8, 60.0)
        self.assertEqual(result["label"], "falling")
        self.assertEqual(result["action"], "cooling_trend")
        self.assertEqual(result["memory_slots_used"], 6)

    def test_int8_trajectory_gate_discards_stale_rising_state_after_a_step(self):
        """An abrupt step followed by steady data must regain its raw regime."""
        engine = Int8AssociativeLatentEngine(state_alpha=0.5,
                                             trajectory_gate=True)
        for _ in range(10):
            engine.observe(27.0, 55.0)
        first = engine.observe(36.0, 55.0)
        settled = engine.observe(36.0, 55.0)
        self.assertEqual(first["label"], "rising")
        self.assertEqual(settled["label"], "hot")
        self.assertTrue(settled["trajectory_gate_applied"])

    def test_int8_named_anchors_do_not_drift_during_hot_interval(self):
        engine = Int8AssociativeLatentEngine(state_alpha=0.5)
        comfortable_before = list(engine.memory.vectors[0])
        for _ in range(20):
            engine.observe(36, 55)
        self.assertEqual(engine.memory.vectors[0], comfortable_before)
        self.assertEqual(engine.observe(35, 54)["label"], "hot")


if __name__ == "__main__":
    unittest.main()
