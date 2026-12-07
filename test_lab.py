import unittest

from benchmark import confusion, run
from cadence import AdaptiveCadence
from lab import Lab, parse_target


class LabTests(unittest.TestCase):
    def test_adaptive_cadence_uses_steady_interval_only_after_stability(self):
        cadence = AdaptiveCadence(active_ms=2000, steady_ms=4000, stable_samples=3)
        self.assertEqual(cadence.next_interval_ms(False), 2000)
        self.assertEqual(cadence.next_interval_ms(False), 2000)
        self.assertEqual(cadence.next_interval_ms(False), 4000)
        self.assertEqual(cadence.next_interval_ms(True), 2000)
    def test_capture_calls_classifier_and_history_is_bounded(self):
        lab = Lab()
        for _ in range(100):
            lab.step()
        for label in ("single", "double", "hold", "ramp"):
            lab.control({"op": "gesture", "value": label})
            for _ in range(32):
                lab.step()
            self.assertEqual(lab.gesture["label"], "unknown" if label == "ramp" else label)
            self.assertIsNone(lab.capture)
        self.assertEqual(len(lab.history), 120)
        self.assertLessEqual(lab.max_error, 0.040001)

    def test_source_switch_resets_state_and_disabled_adc_refuses(self):
        lab = Lab()
        for _ in range(65):
            lab.step()
        self.assertTrue(lab.anomaly["ready"])
        lab.control({"op": "source", "value": "manual"})
        lab.control({"op": "input", "value": "0.2"})
        self.assertEqual(lab.step(), 0.2)
        self.assertFalse(lab.anomaly["ready"])
        with self.assertRaises(ValueError):
            lab.control({"op": "source", "value": "adc"})
        with self.assertRaises(ValueError):
            lab.control({"op": "input", "value": "nan"})
        self.assertEqual(lab.manual_value, 0.2)

    def test_adc_requires_actual_reading(self):
        lab = Lab(adc_available=True)
        lab.control({"op": "source", "value": "adc"})
        with self.assertRaises(ValueError):
            lab.step()
        self.assertEqual(lab.tick, 0)
        self.assertEqual(lab.step(0.31), 0.31)

    def test_dht11_uses_temperature_and_keeps_humidity_as_context(self):
        lab = Lab(dht_available=True)
        self.assertEqual(lab.source, "dht11")
        self.assertAlmostEqual(lab.step(sensor={"temperature_c": 25, "humidity_percent": 60}), .5)
        self.assertEqual(lab.snapshot()["sensor"], {"temperature_c": 25.0,
                                                     "humidity_percent": 60.0})
        self.assertTrue(lab.snapshot()["latent"]["ready"])
        self.assertEqual(lab.snapshot()["latent"]["dimension"], 4)
        self.assertEqual(lab.snapshot()["last_sensor_read_us"], 0)
        self.assertEqual(lab.snapshot()["last_pipeline_us"], 0)
        self.assertEqual(lab.detector.calibration_size, 10)
        with self.assertRaises(ValueError):
            lab.step(sensor={"temperature_c": 25, "humidity_percent": 101})

    def test_uninstalled_fan_reports_installation_state_not_thermal_fault(self):
        lab = Lab(dht_available=True, fan_feedback_installed=False)
        for _ in range(5):
            lab.step(sensor={"temperature_c": 38, "humidity_percent": 55},
                     actuator_feedback={"readback_level": 2})
        feedback = lab.snapshot()["fan_feedback"]
        self.assertEqual(feedback["status"], "not_installed")
        self.assertTrue(feedback["installed"] is False)
        self.assertEqual(feedback["evidence"], "fan_not_installed")
        self.assertEqual(lab.snapshot()["safety"]["level"], 2)

    def test_semantic_transition_and_heartbeat_are_transport_events(self):
        lab = Lab(dht_available=True, latent_mode="int8_associative",
                  telemetry_heartbeat=3)
        lab.step(sensor={"temperature_c": 27, "humidity_percent": 55})
        self.assertTrue(lab.telemetry["send"])
        self.assertEqual(lab.latent["dimension"], 16)
        lab.step(sensor={"temperature_c": 27, "humidity_percent": 55})
        self.assertFalse(lab.telemetry["send"])
        lab.step(sensor={"temperature_c": 27, "humidity_percent": 55})
        self.assertFalse(lab.telemetry["send"])
        lab.step(sensor={"temperature_c": 27, "humidity_percent": 55})
        self.assertTrue(lab.telemetry["send"])
        self.assertEqual(lab.telemetry["reason"], "heartbeat")

    def test_int8_trajectory_gate_is_selected_at_the_lab_seam(self):
        lab = Lab(dht_available=True, latent_mode="int8_associative",
                  latent_state_alpha=0.5, latent_trajectory_gate=True)
        for _ in range(10):
            lab.step(sensor={"temperature_c": 27, "humidity_percent": 55})
        lab.step(sensor={"temperature_c": 36, "humidity_percent": 55})
        lab.step(sensor={"temperature_c": 36, "humidity_percent": 55})
        self.assertEqual(lab.snapshot()["latent"]["label"], "hot")
        self.assertTrue(lab.snapshot()["latent"]["trajectory_gate_applied"])

    def test_runtime_timing_snapshot_reports_a_bounded_rolling_summary(self):
        lab = Lab()
        lab.record_runtime_timing(inference_us=100, pipeline_us=300, sensor_read_us=200)
        lab.record_runtime_timing(inference_us=200, pipeline_us=400, sensor_read_us=250)
        runtime = lab.snapshot()
        self.assertEqual(runtime["inference_samples"], 2)
        self.assertEqual(runtime["inference_us_avg"], 150.0)
        self.assertEqual(runtime["last_inference_us"], 200)
        self.assertEqual(runtime["max_inference_us"], 200)
        self.assertEqual(runtime["last_pipeline_us"], 400)
        self.assertEqual(runtime["last_sensor_read_us"], 250)

    def test_generated_label_is_not_classifier_input(self):
        lab = Lab()
        class RejectEverything:
            def classify(self, sequence):
                self.values = sequence
                return {"label": "unknown", "distance": 1.0, "margin": 0.0}
        spy = RejectEverything()
        lab.matcher = spy
        lab.control({"op": "gesture", "value": "single"})
        for _ in range(32):
            lab.step()
        self.assertEqual(lab.gesture["label"], "unknown")
        self.assertEqual(len(spy.values), 32)
        self.assertTrue(all(isinstance(v, float) for v in spy.values))

    def test_target_parser(self):
        self.assertEqual(parse_target('/api/control?op=input&value=0.3'),
                         ('/api/control', {'op': 'input', 'value': '0.3'}))


class BenchmarkTests(unittest.TestCase):
    def test_confusion_has_independently_known_counts(self):
        self.assertEqual(confusion([True, True, False, False], [True, False, True, False]),
                         {'tp': 1, 'tn': 1, 'fp': 1, 'fn': 1, 'precision': 0.5,
                          'recall': 0.5, 'false_positive_rate': 0.5})

    def test_benchmark_budget_and_failure_regime_are_real(self):
        report, rows = run()
        self.assertEqual(len(rows), 10000)
        for trial in report['telemetry']:
            self.assertEqual(trial['messages'], trial['budget_matched_periodic_messages'])
            self.assertLessEqual(trial['event_max_error'], 0.040001)
        aligned, shifted, _ = report['gesture']
        self.assertLess(shifted['known_accuracy'], aligned['known_accuracy'])
        self.assertEqual(len(aligned['records']), 105)


if __name__ == '__main__':
    unittest.main()
