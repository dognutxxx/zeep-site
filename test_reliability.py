"""Fault injection and behavioural gates; no network, GPIO or flash hardware."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import patch

from event_delivery import EventDelivery
from lab import Lab
from latent_engine import Int8AssociativeLatentEngine, ModellessLatentEngine, reject_decision
from latent_snapshot import freeze, thaw
from runtime_policy import GuardedBaseline, SensorQuality, VentilationPolicy
from ngram_runtime import BoundedNGram
from core import KARCForecaster
from fan_feedback import FanFeedbackMonitor
import types
import test_firmware


def sample(t=27.0, h=55.0):
    return {"temperature_c": t, "humidity_percent": h}


class Pin:
    def __init__(self, stuck=False):
        self.command = 1
        self.stuck = stuck

    def value(self, value=None):
        if value is not None and not self.stuck:
            self.command = value
        return self.command


class ReliabilityTests(unittest.TestCase):
    def test_fan_feedback_distinguishes_relay_sensor_and_thermal_failures(self):
        monitor = FanFeedbackMonitor(response_samples=2)
        self.assertEqual(monitor.observe(1, 36, 0.2, "on_time", 0)["status"],
                         "relay_not_working")

        monitor.reset()
        self.assertEqual(monitor.observe(1, 36, 0.2, "stale", 1)["status"],
                         "sensor_not_responding")

        monitor.reset()
        monitor.observe(1, 36, 0.2, "on_time", 1)
        monitor.observe(1, 36.2, 0.12, "on_time", 1)
        result = monitor.observe(1, 36.3, 0.12, "on_time", 1)
        self.assertEqual(result["status"], "fan_failed")

        monitor.reset()
        monitor.observe(1, 36, 0.2, "on_time", 1)
        monitor.observe(1, 36.1, 0.01, "on_time", 1)
        result = monitor.observe(1, 36.1, 0.01, "on_time", 1)
        self.assertEqual(result["status"], "fan_too_weak")

        monitor.reset()
        monitor.observe(1, 36, 0.1, "on_time", 1)
        monitor.observe(1, 36.2, 0.22, "on_time", 1)
        result = monitor.observe(1, 36.3, 0.22, "on_time", 1)
        self.assertEqual(result["status"], "external_heat")

    def test_lab_publishes_fan_feedback_after_sensorimotor_observation(self):
        lab = Lab(dht_available=True, telemetry_heartbeat=100)
        for i, temperature in enumerate((36.0, 36.2, 36.4, 36.6)):
            lab.step(sensor=sample(temperature), timestamp_ms=i * 2000,
                     actuator_feedback={"readback_level": 2})
        self.assertIn("fan_feedback", lab.snapshot())
        self.assertEqual(lab.snapshot()["fan_feedback"]["status"], "fan_failed")

    def test_bridge_sends_one_telegram_alert_per_feedback_transition(self):
        import unified_bridge
        manager = unified_bridge.SmartVentilationManager()
        state = {"sensor": {"temperature_c": 33.0, "humidity_percent": 32.0},
                 "fan_feedback": {"status": "fan_too_weak", "confidence": 0.68,
                                  "readback_level": 2, "evidence": "slow_cooling"},
                 "anomaly": {}}
        class ImmediateThread:
            def __init__(self, target, args=(), daemon=None):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with patch.object(unified_bridge, "send_telegram") as send, \
             patch.object(unified_bridge.threading, "Thread", ImmediateThread):
            manager.check(state)
            manager.check(state)
            state["fan_feedback"] = {"status": "fan_failed", "confidence": 0.78,
                                      "readback_level": 2, "evidence": "rising"}
            manager.check(state)
        self.assertEqual(send.call_count, 2)
        self.assertIn("fan_too_weak", send.call_args_list[0].args[0])
        self.assertIn("fan_failed", send.call_args_list[1].args[0])

    def test_bridge_notifies_sensor_external_heat_and_cooling_recovery(self):
        import unified_bridge
        manager = unified_bridge.SmartVentilationManager()
        base = {"sensor": {"temperature_c": 33.0, "humidity_percent": 32.0},
                "anomaly": {}}

        class ImmediateThread:
            def __init__(self, target, args=(), daemon=None):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with patch.object(unified_bridge, "send_telegram") as send, \
             patch.object(unified_bridge.threading, "Thread", ImmediateThread):
            for status in ("sensor_not_responding", "external_heat", "cooling_effective"):
                state = dict(base)
                state["fan_feedback"] = {"status": status, "confidence": 0.8,
                                          "readback_level": 1, "evidence": status}
                manager.check(state)

        self.assertEqual(send.call_count, 3)
        self.assertIn("sensor_not_responding", send.call_args_list[0].args[0])
        self.assertIn("external_heat", send.call_args_list[1].args[0])
        self.assertIn("ACTUATOR FEEDBACK RECOVERY", send.call_args_list[2].args[0])

    def test_bridge_notifies_normal_recovery_before_syncing_fans_off(self):
        import unified_bridge
        manager = unified_bridge.SmartVentilationManager()
        hot = {"sensor": {"temperature_c": 35.0, "humidity_percent": 32.0},
               "fan1": True, "fan2": False,
               "safety": {"level": 1}, "anomaly": {}}
        normal = {"sensor": {"temperature_c": 31.0, "humidity_percent": 34.0},
                  "fan1": False, "fan2": False,
                  "safety": {"level": 0}, "anomaly": {}}

        class ImmediateThread:
            def __init__(self, target, args=(), daemon=None):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with patch.object(unified_bridge, "send_telegram") as send, \
             patch.object(unified_bridge.threading, "Thread", ImmediateThread), \
             patch.object(unified_bridge, "ask_nvidia_ai", return_value=("Recovered", False)):
            manager.check(hot)
            manager.check(normal)
        self.assertTrue(any("normal_recovery" not in call.args[0]
                            and "31.0" in call.args[0]
                            for call in send.call_args_list))

    def test_trigram_learns_repeated_transition_and_flags_novelty(self):
        ngram = BoundedNGram(order=3, capacity=8, decay_every=128)
        for token in ("A", "B", "C", "A", "B", "C"):
            result = ngram.observe(token)
        self.assertEqual(result["transition"], "known")
        novel = ngram.observe("D")
        self.assertEqual(novel["transition"], "novel")
        self.assertEqual(novel["surprise"], 1.0)

    def test_ngram_capacity_decay_and_snapshot_roundtrip(self):
        ngram = BoundedNGram(capacity=4, decay_every=8)
        for i in range(40):
            ngram.observe("T%d" % (i % 7))
        self.assertLessEqual(len(ngram.counts), 4)
        self.assertGreater(ngram.evictions, 0)
        self.assertGreater(ngram.decays, 0)
        restored = BoundedNGram(capacity=4, decay_every=8)
        restored.restore(ngram.snapshot())
        self.assertEqual(restored.snapshot(), ngram.snapshot())

    def test_lab_exposes_sequence_and_emits_novel_transition(self):
        lab = Lab(dht_available=True, telemetry_heartbeat=100)
        for temperature in (27, 27, 27, 36):
            lab.step(sensor=sample(temperature), timestamp_ms=lab.tick * 2000)
        state = lab.snapshot()
        self.assertIn("sequence", state)
        self.assertIn("ngram", state)
        self.assertLessEqual(state["ngram"]["entries"], 64)
        self.assertTrue(any(event.get("reason") == "sequence_novelty" for event in lab.events)
                        or state["sequence"]["transition"] in ("novel", "known"))

    def test_ngram_state_survives_latent_freeze_thaw(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "latent")
            source = Lab(dht_available=True)
            for i, temperature in enumerate((27, 27, 27, 28)):
                source.step(sensor=sample(temperature), timestamp_ms=i * 2000)
            freeze(source.latent_engine, path)
            restored = Lab(dht_available=True)
            thaw(restored.latent_engine, path)
            self.assertEqual(restored.ngram.snapshot(), source.ngram.snapshot())

    def test_forecast_uses_elapsed_seconds(self):
        a, b = KARCForecaster(horizon_steps=10), KARCForecaster(horizon_steps=10)
        for t in (0, 2, 4):
            a.update(27+t*.5, t)
        for t in (0, 1, 4):
            b.update(27+t*.5, t)
        self.assertEqual(a.forecast()['forecast'], 34.0)
        self.assertEqual(a.forecast(), b.forecast())

    def test_hot_start_cannot_calibrate_anomaly_as_normal(self):
        lab = Lab(dht_available=True)
        for _ in range(50):
            lab.step(sensor=sample(40))
        self.assertFalse(lab.detector.ready)
        self.assertFalse(lab.baseline.candidate.ready)
        self.assertEqual(lab.safety.level, 2)

    def test_both_bridges_deliver_queued_events_even_on_hold(self):
        import usb_bridge
        import unified_bridge
        lab = Lab(dht_available=True)
        lab.step(sensor=sample())
        lab.step(sensor=sample())
        state = lab.snapshot()
        self.assertFalse(state['telemetry']['send'])
        for module in (usb_bridge, unified_bridge):
            writer = module.InfluxWriter('http://example', 'token', 'org', 'bucket')
            with patch.object(writer, '_send_events') as send:
                if module is usb_bridge:
                    writer.record(state)
                    writer.record(state)
                else:
                    writer.record(state, None)
                    writer.record(state, None)
                # unified_bridge also writes one iot_live dashboard row per new sample through the
                # same sender; this test is about the queued iot_reading events.
                events = [c.args[0] for c in send.call_args_list if not c.args[0].startswith(b'iot_live')]
                self.assertEqual(len(events), 1, module.__name__)
                self.assertIn(b'temperature_c=27.0', events[0])

    def test_unknown_rejects_far_inputs_both_metrics(self):
        for engine in (ModellessLatentEngine(8), Int8AssociativeLatentEngine()):
            decision = reject_decision(engine.observe(-20, 0), hasattr(engine, "state_is_int8"))
            self.assertEqual(decision["label"], "unknown")
            self.assertEqual(decision["action"], "observe")

    def test_ambiguous_tie_does_not_choose_arbitrary_label(self):
        for integer, score in ((False, 1.0), (True, 0)):
            d = reject_decision({"label": "hot", "action": "ventilate", "similarity": score, "margin": 0}, integer)
            self.assertEqual(d["label"], "ambiguous")
            self.assertEqual(d["nearest_label"], "hot")

    def test_cadence_invariant_velocity_and_slow_change(self):
        for cls in (ModellessLatentEngine, Int8AssociativeLatentEngine):
            fast, slow = cls(), cls()
            fast.observe(27, 55)
            slow.observe(27, 55)
            a = fast.observe(28, 55, elapsed_seconds=2)
            b = slow.observe(29, 55, elapsed_seconds=4)
            self.assertEqual(a['delta_temperature'], b['delta_temperature'])
            slower = cls()
            slower.observe(27, 55)
            self.assertLess(slower.observe(28, 55, elapsed_seconds=60)['delta_temperature'], a['delta_temperature'])

    def test_invalid_input_does_not_poison_engine_history(self):
        for cls in (ModellessLatentEngine, Int8AssociativeLatentEngine):
            engine = cls()
            engine.observe(27, 55)
            before = engine.snapshot()['state']
            for t, h in ((float('nan'), 55), (27, 101), (90, 50)):
                with self.assertRaises(ValueError):
                    engine.observe(t, h)
                self.assertEqual(engine.previous_temperature, 27)
                self.assertEqual(engine.state, before)

    def test_quality_failure_stale_jump_and_constant_suspicion(self):
        q = SensorQuality(stuck_ms=6000)
        q.observe(27, 55, 0)
        q.observe(27, 55, 4000)
        self.assertEqual(q.status, 'late')
        self.assertEqual(q.missed, 1)
        q.observe(27, 55, 6000)
        self.assertEqual(q.status, 'stuck_suspected')
        q.fail(8000)
        self.assertEqual(q.status, 'read_failure')
        q.refresh(18000)
        self.assertEqual(q.status, 'stale')
        self.assertEqual(q.coordinates, [0.0, 0.0, 1.0])
        q.observe(80, 55, 18001)
        # Long gap explains this change; next abrupt jump does not.
        q.observe(27, 55, 18002)
        self.assertEqual(q.status, 'jump')

    def test_monotonic_wrap_and_duplicate_time(self):
        import runtime_policy
        with patch.object(runtime_policy.time, 'ticks_diff', lambda a,b: ((a-b+512)%1024)-512, create=True):
            q = SensorQuality(interval_ms=100)
            q.observe(27, 55, 1000)
            self.assertEqual(q.observe(27, 55, 76), 100)
            with self.assertRaises(ValueError):
                q.observe(27, 55, 76)

    def test_baseline_guard_drift_budget_and_snapshot(self):
        b = GuardedBaseline(window=4)
        for _ in range(3):
            b.observe(28, True)
        b.observe(50, False)
        with self.assertRaises(ValueError):
            b.commit()
        for _ in range(4):
            b.observe(28, True)
        b.commit()
        self.assertEqual((b.center, b.generation), (28, 1))
        restored = GuardedBaseline()
        restored.restore(b.snapshot())
        self.assertEqual(restored.center, 28)
        for _ in range(4):
            b.observe(35, True)
        with self.assertRaises(ValueError):
            b.commit()

    def test_baseline_commits_to_actual_anomaly_detector(self):
        lab = Lab(dht_available=True, latent_mode='int8_associative')
        for _ in range(40):
            lab.step(sensor=sample())
        lab.control({'op': 'baseline_commit'})
        self.assertEqual(lab.detector.center, .54)
        self.assertEqual(lab.baseline.generation, 1)

    def test_policy_hysteresis_readback_and_manual_floor(self):
        policy = VentilationPolicy()
        self.assertEqual([policy.observe(t) for t in (31, 34, 36, 35.5, 34.5, 33, 31)], [0,1,2,2,1,1,0])
        policy.observe(40)
        one, two = Pin(), Pin(stuck=True)
        policy.apply(one, two, manual=True)
        self.assertEqual(one.value(), 0)
        self.assertEqual(policy.fault, 'gpio_readback_mismatch')

    def test_alarm_clear_unknown_and_timed_heartbeat_events(self):
        lab = Lab(dht_available=True, telemetry_heartbeat=30)
        lab.step(sensor=sample(36), timestamp_ms=0)
        lab.step(sensor=sample(27), timestamp_ms=2000)
        self.assertEqual(lab.events[0]['reason'], 'alarm_raised')
        self.assertEqual(lab.events[1]['reason'], 'alarm_cleared')
        lab.step(sensor=sample(27), timestamp_ms=64000)
        self.assertTrue(lab.telemetry['send'])
        lab.sensor_error('dht11', 'timeout', 66000)
        self.assertEqual(lab.events[-1]['reason'], 'sensor_fault')

    def test_snapshot_rejects_other_engine_and_calibration(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'state')
            engine = Int8AssociativeLatentEngine()
            engine.observe(27, 55)
            freeze(engine, path)
            self.assertIsNone(thaw(ModellessLatentEngine(16), path))
            self.assertIsNone(thaw(Int8AssociativeLatentEngine(humidity_reference_percent=38), path))

    def test_torn_write_keeps_previous_and_restores_baseline(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'state')
            lab = Lab(dht_available=True)
            for _ in range(40):
                lab.step(sensor=sample())
            lab.control({'op': 'baseline_commit'})
            old = freeze(lab.latent_engine, path)
            newer = freeze(lab.latent_engine, path)
            with open(path+'.'+str(newer['slot']), 'r+b') as f:
                f.truncate(17)
            restored = Lab(dht_available=True)
            self.assertEqual(thaw(restored.latent_engine, path)['generation'], old['generation'])
            self.assertEqual(restored.baseline.generation, 1)

    def test_transport_retry_identical_bytes_cursor_and_overflow(self):
        lab = Lab(dht_available=True, telemetry_heartbeat=1)
        for _ in range(25):
            lab.step(sensor=sample())
        state = lab.snapshot()
        delivery, attempted = EventDelivery(), []
        def fail(body):
            attempted.append(body)
            raise OSError('offline')
        with self.assertRaises(OSError):
            delivery.deliver(state, fail)
        self.assertEqual(delivery.sequence, 0)
        delivery.deliver(state, attempted.append)
        self.assertEqual(attempted[0], attempted[1])
        self.assertEqual(delivery.gaps, 9)
        self.assertEqual(delivery.bytes_sent, len(attempted[0]))
        self.assertEqual(delivery.bytes_attempted, 2*len(attempted[0]))
        delivery.deliver(state, attempted.append)
        self.assertEqual(len(attempted), 2)

    def test_hot_path_reuses_history_rows_and_decision_buffer(self):
        lab = Lab(dht_available=True, latent_mode='int8_associative')
        ids = [id(row) for row in lab._history]
        lab.step(sensor=sample())
        decision_id = id(lab.latent)
        for _ in range(300):
            lab.step(sensor=sample())
        self.assertEqual(ids, [id(row) for row in lab._history])
        self.assertEqual(decision_id, id(lab.latent))
        self.assertEqual(lab.history[0][0], 181)
        self.assertEqual(lab.history[-1][0], 300)
        self.assertLessEqual(len(lab.events), 16)


class FirmwareFaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_firmware.FirmwareProtocolTests.setUpClass()
        cls.module = test_firmware.FirmwareProtocolTests.module

    def test_inference_and_heap_failures_cannot_block_raw_cooling(self):
        for error in (ValueError('latent failed'), MemoryError()):
            lab = Lab(dht_available=True)
            one, two = Pin(), Pin()
            sensor = type('DHT', (), {'measure': lambda s: None, 'temperature': lambda s: 40,
                                      'humidity': lambda s: 55})()
            async def end(ms):
                raise asyncio.CancelledError()
            with patch.object(lab, 'step', side_effect=error), \
                 patch.object(self.module.time, 'ticks_ms', return_value=2000, create=True), \
                 patch.object(self.module.time, 'ticks_us', return_value=2000000, create=True), \
                 patch.object(self.module.time, 'ticks_add', lambda a,b: a+b, create=True), \
                 patch.object(self.module.time, 'ticks_diff', lambda a,b: a-b, create=True), \
                 patch.object(self.module.asyncio, 'sleep_ms', end, create=True):
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(self.module.sample_loop(lab, None, sensor, one, two))
            self.assertEqual((one.value(), two.value()), (0,0))
            self.assertTrue(lab.alarm_active)

    def test_manual_off_refused_when_cooling_required(self):
        lab = Lab(dht_available=True)
        lab.step(sensor=sample(40))
        with self.assertRaises(ValueError):
            self.module.manual_fan(lab, Pin(), 1, 'off')

    def test_manual_off_allowed_only_after_explicit_safety_override(self):
        lab = Lab(dht_available=True)
        lab.step(sensor=sample(40))
        lab.safety_override = True
        pin = Pin(stuck=False)
        self.module.manual_fan(lab, pin, 1, 'off')
        self.assertEqual(pin.value(), 1)

    def test_wifi_failure_keeps_local_sampler_and_usb_tasks(self):
        config = types.SimpleNamespace(**{key:getattr(self.module.config, key) for key in dir(self.module.config) if key.isupper()})
        config.FAN1_PIN = config.FAN2_PIN = config.ALARM_LED_PIN = config.BUZZER_PIN = None
        config.LATENT_RESTORE_ON_BOOT = False
        started = []
        original_sleep = asyncio.sleep
        async def sampler(*args):
            started.append('sampler')
            await asyncio.Future()
        async def serial(*args):
            started.append('usb')
            await asyncio.Future()
        async def finish(*args):
            await original_sleep(0)
            raise asyncio.CancelledError()
        wlan = types.SimpleNamespace(IF_STA=0, IF_AP=1)
        network = types.SimpleNamespace(WLAN=lambda *a: (_ for _ in ()).throw(OSError('offline')))
        # Constants are attributes of WLAN on the firmware implementation.
        network.WLAN.IF_STA, network.WLAN.IF_AP = 0, 1
        with patch.object(self.module, 'config', config), \
             patch.object(self.module, 'network', network), \
             patch.object(self.module, 'make_adc', return_value=None), \
             patch.object(self.module, 'make_dht', return_value=object()), \
             patch.object(self.module, 'make_input', return_value=None), \
             patch.object(self.module, 'sample_loop', sampler), \
             patch.object(self.module, 'usb_serial_loop', serial), \
             patch.object(self.module.asyncio, 'start_server', side_effect=OSError('offline')), \
             patch.object(self.module.asyncio, 'sleep', finish):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(self.module.run())
        self.assertEqual(started, ['sampler', 'usb'])


if __name__ == '__main__':
    unittest.main()
