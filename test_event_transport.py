"""Regression checks: only board-approved telemetry reaches InfluxDB."""

import unittest
from unittest.mock import MagicMock, patch

import unified_bridge
import usb_bridge
from event_delivery import EventDelivery, telemetry_tier


def state(sample, send, reason="hold"):
    return {"samples": sample, "source": "dht11", "sent": 1,
            "sensor": {"temperature_c": 27.0, "humidity_percent": 55.0},
            "anomaly": {"score": 0.0, "alarm": False},
            "telemetry": {"send": send, "reason": reason,
                          "semantic_label": "comfortable"},
            "latent_mode": "int8_associative",
            "latent": {"dimension": 16, "memory_slots_used": 5,
                       "acceleration_temperature": -9.0,
                       "acceleration_humidity": 0.0,
                       "trajectory_gate_applied": True},
            "last_inference_us": 1600,
            "inference_us_avg": 1550.5,
            "inference_samples": 40,
            "max_inference_us": 2100,
            "last_pipeline_us": 280000,
            "last_sensor_read_us": 271000,
            "heap_free": 8300000,
            "rest": {"events": []}}


class EventTransportTests(unittest.TestCase):
    def test_payload_tiers_preserve_safety_evidence_and_shrink_heartbeats(self):
        event = {"sequence": 1, "timestamp_ms": 1000, "sample": 1,
                 "logical_messages": 1, "anomaly_score": 0.0, "max_error": 0.0,
                 "sensor": {"temperature_c": 27.0, "humidity_percent": 55.0},
                 "label": "comfortable", "alarm": False, "safety_level": 0,
                 "quality": "on_time", "ngram": {}, "fan_feedback": {"status": "idle"},
                 "latent_state": [0.1, 0.2]}
        heartbeat = dict(event, reason="heartbeat", telemetry_tier="compact")
        alarm = dict(event, reason="alarm_raised", telemetry_tier="detailed")
        compact = EventDelivery.encode_events([heartbeat], timestamp_ns=1)
        detailed = EventDelivery.encode_events([alarm], timestamp_ns=1)
        self.assertLess(len(compact), len(detailed))
        self.assertIn(b'telemetry_tier="compact"', compact)
        self.assertNotIn(b'anomaly_score=', compact)
        self.assertIn(b'fan_feedback_status="idle"', compact)
        self.assertIn(b'fan_feedback_status="idle"', detailed)
        self.assertIn(b'latent_0i=', detailed)
        self.assertEqual(telemetry_tier("heartbeat"), "compact")
        self.assertEqual(telemetry_tier("semantic_transition"), "standard")
        self.assertEqual(telemetry_tier("alarm_raised"), "detailed")

    def test_delivery_accepts_event_when_reboot_timestamp_is_not_ready(self):
        event = {"sequence": 1, "timestamp_ms": 1000, "sample": 1,
                 "logical_messages": 1, "anomaly_score": 0.0, "max_error": 0.0,
                 "sensor": {"temperature_c": 27.0, "humidity_percent": 55.0},
                 "label": "comfortable", "alarm": False, "safety_level": 0,
                 "quality": "on_time", "ngram": {}, "fan_feedback": {"status": "idle"},
                 "reason": "heartbeat", "telemetry_tier": "compact"}
        delivery, sent = EventDelivery(), []
        delivery.deliver({"event_session": "reboot", "sample_timestamp_ms": None,
                          "telemetry_events": [event]}, sent.append)
        self.assertEqual(len(sent), 1)
        self.assertEqual(delivery.snapshot()["failures"], 0)

    def test_unified_bridge_writes_live_measurement_once_per_dht_sample(self):
        writer = unified_bridge.InfluxWriter("http://example", "token", "org", "bucket")
        live = state(1, False)
        live.update({"safety": {"level": 0}, "sensor_quality": {"status": "on_time"},
                     "fan_feedback": {"status": "not_installed"}})
        live["latent"]["label"] = "comfortable"
        response = MagicMock()
        response.__enter__.return_value.status = 204
        with patch("unified_bridge.urlopen", return_value=response) as send:
            writer.record(live, None)
            writer.record(live, None)
        self.assertEqual(send.call_count, 1)
        payload = send.call_args.args[0].data
        self.assertIn(b"iot_live,device=esp32-s3,source=dht11", payload)
        self.assertIn(b"fan_feedback_status=\"not_installed\"", payload)
    def test_usb_bridge_writes_event_but_not_hold(self):
        writer = usb_bridge.InfluxWriter("http://example", "token", "org", "bucket")
        response = MagicMock()
        response.__enter__.return_value.status = 204
        with patch("usb_bridge.urlopen", return_value=response) as send:
            writer.record(state(1, False))
            self.assertEqual(send.call_count, 0)
            self.assertEqual(writer.last_sample, 1)
            writer.record(state(2, True, "heartbeat"))
            self.assertEqual(send.call_count, 1)

    def test_unified_bridge_writes_event_but_not_hold(self):
        writer = unified_bridge.InfluxWriter("http://example", "token", "org", "bucket")
        fan_mgr = type("Fans", (), {"fan1_active": False, "fan2_active": False})()
        response = MagicMock()
        response.__enter__.return_value.status = 204
        with patch("unified_bridge.urlopen", return_value=response) as send:
            writer.record(state(1, False), fan_mgr)
            self.assertEqual(send.call_count, 0)
            self.assertEqual(writer.last_sample, 1)
            writer.record(state(2, True, "semantic_transition"), fan_mgr)
            self.assertEqual(send.call_count, 1)

    def test_unified_bridge_emits_separate_rnd_measurement(self):
        writer = unified_bridge.InfluxWriter("http://example", "token", "org", "bucket")
        fan_mgr = type("Fans", (), {"fan1_active": False, "fan2_active": False})()
        response = MagicMock()
        response.__enter__.return_value.status = 204
        with patch("unified_bridge.urlopen", return_value=response) as send:
            writer.record(state(1, True, "heartbeat"), fan_mgr)
        payload = send.call_args.args[0].data.decode("utf-8")
        self.assertIn("iot_reading,device=esp32-s3", payload)
        self.assertIn("latent_rnd,device=esp32-s3,engine=int8_associative,source=dht11", payload)
        self.assertIn("latent_dimension=16i", payload)
        self.assertIn("inference_us_avg=1550.5", payload)
        self.assertIn("memory_slots_used=5i", payload)
        self.assertIn("acceleration_temperature=-9.0", payload)
        self.assertIn("trajectory_gate_applied=true", payload)


if __name__ == "__main__":
    unittest.main()
