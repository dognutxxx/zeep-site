"""Bounded experiment orchestration shared by MCU and desktop rehearsal.

Inference is in core.py. There is no browser-side classifier or remote API.
Samples are dimensionless [0,1], not calibrated volts or a confidence value.
"""

import time
import os

from core import EventGate, FrozenMAD, TemplateMatcher, KARCForecaster
from latent_engine import Int8AssociativeLatentEngine, ModellessLatentEngine, reject_decision
from runtime_policy import SensorQuality, VentilationPolicy, GuardedBaseline, elapsed_ms
from ngram_runtime import BoundedNGram
from fan_feedback import FanFeedbackMonitor
from rest_monitor import RestMonitor
from scenarios import SignalSource, gesture_sequence


def now_ms():
    ticks = getattr(time, "ticks_ms", None)
    return ticks() if ticks else int(time.monotonic() * 1000)


class Lab:
    def __init__(self, adc_available=False, dht_available=False, latent_dimension=4,
                 latent_mode="float_prototype", telemetry_heartbeat=20,
                 latent_state_alpha=0.5, latent_adaptive_memory=False,
                 latent_trajectory_gate=False,
                 latent_trajectory_gate_threshold=2.0,
                 latent_humidity_reference_percent=55.0, sample_interval_ms=2000,
                 stage1_temp=34.0, stage2_temp=36.0, recovery_temp=32.0,
                 ngram_order=3, ngram_capacity=64, ngram_decay_every=128,
                 fan_feedback_installed=True):
        self.adc_available = adc_available
        self.dht_available = dht_available
        self.source = "dht11" if dht_available else "synthetic"
        self.scenario = "mixed"
        self.manual_value = 0.5
        self.sensor = {"temperature_c": None, "humidity_percent": None}
        self.rest = RestMonitor()
        self.pir_high = False
        self.forecaster = KARCForecaster(history_len=5, horizon_steps=5)
        self.karc_prediction = {"forecast": None, "slope": 0.0, "ready": False}
        self.latent_dimension = latent_dimension
        if latent_mode not in ("float_prototype", "int8_associative"):
            raise ValueError("Unknown latent mode")
        self.latent_mode = latent_mode
        self.latent_state_alpha = latent_state_alpha
        self.latent_adaptive_memory = latent_adaptive_memory
        self.latent_trajectory_gate = latent_trajectory_gate
        self.latent_trajectory_gate_threshold = latent_trajectory_gate_threshold
        self.latent_humidity_reference_percent = latent_humidity_reference_percent
        self.telemetry_heartbeat = telemetry_heartbeat
        self.sample_interval_ms = sample_interval_ms
        self.ngram_order = ngram_order
        self.ngram_capacity = ngram_capacity
        self.ngram_decay_every = ngram_decay_every
        self.fan_feedback_installed = bool(fan_feedback_installed)
        self.safety = VentilationPolicy(stage1_temp, stage2_temp, recovery_temp)
        self.safety_override = False
        self.manual_override = False
        self.reset()

    def reset(self):
        self.forecaster = KARCForecaster(history_len=5, horizon_steps=10)
        self._elapsed_seconds = 0.0
        self.detector = (FrozenMAD(calibration_size=10, threshold=3.0, scale_floor=0.02)
                         if self.source == "dht11" else FrozenMAD())
        self.matcher = TemplateMatcher()
        self.gate = EventGate(heartbeat=self.telemetry_heartbeat)
        self.latent_engine = (Int8AssociativeLatentEngine(
                                  state_alpha=self.latent_state_alpha,
                                  adaptive_memory=self.latent_adaptive_memory,
                                  trajectory_gate=self.latent_trajectory_gate,
                                  trajectory_gate_threshold=self.latent_trajectory_gate_threshold,
                                  humidity_reference_percent=self.latent_humidity_reference_percent)
                              if self.latent_mode == "int8_associative"
                              else ModellessLatentEngine(self.latent_dimension))
        self.latent_dimension = self.latent_engine.dimension
        self.quality = SensorQuality(self.sample_interval_ms)
        self.baseline = GuardedBaseline()
        self.latent_engine.baseline = self.baseline
        self.ngram = BoundedNGram(order=self.ngram_order, capacity=self.ngram_capacity,
                                  decay_every=self.ngram_decay_every)
        self.latent_engine.ngram = self.ngram
        self.fan_feedback = FanFeedbackMonitor(installed=self.fan_feedback_installed)
        self._sample_time = None
        self._last_event_ms = None
        self.events = []
        self.event_sequence = 0
        self.event_overwrites = 0
        self.event_session = os.urandom(8).hex()
        self._last_direction = None
        self._last_safety_level = self.safety.level
        self._last_fan_feedback_status = "idle"
        self.latent = {"ready": False, "dimension": self.latent_dimension,
                       "label": "waiting", "action": "observe",
                       "similarity": None, "margin": None, "confidence": None}
        self.generator = SignalSource(self.scenario, seed=20260905)
        self.tick = 0
        self._history = [[0, 0.0, 0.0, 0, 0] for _ in range(120)]
        self._history_count = 0
        self._history_index = 0
        self.capture = None
        self.injected = []
        self.gesture = {"label": "not_captured", "distance": None, "margin": None}
        self.anomaly = {"ready": False, "alarm": False, "score": None,
                        "center": None, "scale": None}
        self.telemetry = {"send": False, "reconstructed": None, "reason": "waiting"}
        self.sequence = {"token": "waiting", "context": [], "known": False,
                         "surprise": None, "transition": "warmup", "observations": 0,
                         "entries": 0}
        self._last_sent_semantic = None
        self._last_alarm = False
        self.sent = 0
        self.max_error = 0.0
        self.last_inference_us = 0
        self.last_sensor_read_us = 0
        self.last_pipeline_us = 0
        self.max_inference_us = 0
        self.inference_total_us = 0
        self.inference_samples = 0
        self.overruns = 0
        self.last_error = None

    def control(self, params):
        op = params.get("op", "")
        if op == "reset":
            self.reset()
        elif op == "source":
            source = params.get("value")
            if source not in ("synthetic", "manual", "adc", "dht11"):
                raise ValueError("Unknown input source")
            if source == "adc" and not self.adc_available:
                raise ValueError("ADC disabled: configure ADC_PIN and restart firmware")
            if source == "dht11" and not self.dht_available:
                raise ValueError("DHT11 disabled: configure DHT_PIN and restart firmware")
            self.source = source
            self.reset()
        elif op == "scenario":
            scenario = params.get("value")
            if scenario not in ("normal", "spike", "step", "drift", "mixed"):
                raise ValueError("Unknown scenario")
            self.scenario = scenario
            self.source = "synthetic"
            self.reset()
        elif op == "input":
            value = float(params.get("value", "nan"))
            if not 0.0 <= value <= 1.0:
                raise ValueError("Input must be a finite value in [0,1]")
            self.manual_value = value
        elif op == "capture":
            self.capture = []
            self.gesture = {"label": "capturing", "distance": None, "margin": None}
        elif op == "gesture":
            label = params.get("value")
            if label not in ("single", "double", "hold", "ramp", "triple", "flat"):
                raise ValueError("Unknown pattern")
            if self.source != "synthetic":
                raise ValueError("Generated patterns require synthetic input")
            self.injected = gesture_sequence(label, length=32, noise=0.01, seed=17)
            self.capture = []
            self.gesture = {"label": "capturing", "distance": None, "margin": None}
        elif op == "rest_profile":
            self.rest.set_profile(params.get("value"))
        elif op == "rest_toggle":
            self.rest.toggle(now_ms())
        elif op == "rest_start":
            self.rest.start(now_ms())
        elif op == "rest_end":
            self.rest.end(now_ms())
        elif op == "baseline_commit":
            self.baseline.commit()
            self.detector.center = self.baseline.center / 50.0
            self.detector.scale = self.baseline.scale / 50.0
            self.detector.ready = True
        elif op == "safety":
            value = str(params.get("value", "off")).lower()
            self.safety_override = value in ("1", "on", "true", "bypass")
        else:
            raise ValueError("Unknown operation")

    def step(self, adc_value=None, sensor=None, timestamp_ms=None, actuator_feedback=None):
        # Explicit timestamps are supplied by firmware. Synthetic callers use
        # the configured cadence, making replay deterministic and reproducible.
        stamp = (0 if self._sample_time is None else self._sample_time + self.sample_interval_ms) if timestamp_ms is None else timestamp_ms
        if self.source == "adc":
            if adc_value is None or not 0.0 <= adc_value <= 1.0:
                raise ValueError("ADC sample missing or out of range")
            value = adc_value
        elif self.source == "dht11":
            if not sensor:
                raise ValueError("DHT11 reading missing")
            temperature = float(sensor["temperature_c"])
            humidity = float(sensor["humidity_percent"])
            if not -20 <= temperature <= 80 or not 0 <= humidity <= 100:
                raise ValueError("DHT11 reading out of range")
            self.safety.observe(temperature)
            dt = self.quality.observe(temperature, humidity, stamp)
            if actuator_feedback is not None:
                self.fan_feedback.observe(
                    self.safety.level, temperature, self.quality.rate_t,
                    self.quality.status, actuator_feedback.get("readback_level"))
            self.sensor["temperature_c"] = temperature
            self.sensor["humidity_percent"] = humidity
            self.rest.observe_environment(temperature, humidity, stamp)
            value = max(0.0, min(1.0, temperature / 50.0))
            self._elapsed_seconds += dt / 1000.0
            self.forecaster.update(temperature, self._elapsed_seconds)
            self.karc_prediction = self.forecaster.forecast()
            if self.quality.status in ("jump", "stuck_suspected"):
                self.latent.clear()
                self.latent.update({"label": "uncertain", "action": "observe", "confidence": 0.0})
                self.latent_engine.previous_temperature = None
                self.latent_engine.previous_humidity = None
                self.latent_engine.ready = False
            else:
                self.latent = reject_decision(self.latent_engine.observe(temperature, humidity, dt / 1000.0, output=self.latent),
                                              self.latent_mode == "int8_associative")
            self.latent["ready"] = True
            self.latent["dimension"] = self.latent_dimension
            self.latent["semantic_label"] = self.latent["label"]
            self.latent["advisory_action"] = self.latent["action"]
            self.latent["safety_action"] = ("off", "fan1", "both_fans")[self.safety.level]
            token = "%s|%s|S%d" % (self.latent["label"], self.quality.status,
                                    self.safety.level)
            self.sequence = self.ngram.observe(token)
        elif self.source == "manual":
            value = self.manual_value
        elif self.injected:
            value = self.injected.pop(0)
        else:
            value = self.generator.sample(self.tick)
        if self.source != "dht11" or self.detector.ready or (not self.safety.alarm and self.quality.status in ("on_time", "late")):
            self.anomaly = self.detector.observe(value)
        self._sample_time = stamp
        if self.source == "dht11":
            eligible = (self.quality.status == "on_time" and not self.safety.alarm
                        and not self.anomaly["alarm"] and self.latent.get("label") == "comfortable"
                        and self.latent.get("confidence", 0.0) >= 0.5
                        and abs(self.quality.rate_t) <= 0.1 and abs(self.quality.rate_h) <= 0.5)
            self.baseline.observe(temperature, eligible)
        # A semantic transition and a newly-raised safety alarm become real
        # transport events.  Heartbeats preserve liveness when nothing changes.
        semantic = (self.latent.get("label"), self.latent.get("action")) \
            if self.latent.get("ready") else None
        semantic_changed = semantic is not None and semantic != self._last_sent_semantic
        alarm = bool(self.anomaly["alarm"]) or (self.source == "dht11" and self.safety.alarm)
        alarm_changed = alarm != self._last_alarm
        alarm_raised = alarm and alarm_changed
        direction = (1 if self.quality.rate_t > 0.1 else -1 if self.quality.rate_t < -0.1 else 0,
                     1 if self.quality.rate_h > 0.5 else -1 if self.quality.rate_h < -0.5 else 0)
        direction_changed = self.source == "dht11" and self._last_direction is not None and direction != self._last_direction
        safety_changed = self.source == "dht11" and self.safety.level != self._last_safety_level
        actuator_fault = (self.source == "dht11" and
                          self.fan_feedback.status in ("relay_not_working", "sensor_not_responding",
                                                       "fan_failed", "fan_too_weak", "external_heat"))
        feedback_changed = (self.source == "dht11" and
                            self.fan_feedback.status != self._last_fan_feedback_status)
        sequence_novel = (self.source == "dht11" and self.sequence["known"]
                          and self.sequence["surprise"] >= 0.75)
        heartbeat = self._last_event_ms is not None and elapsed_ms(stamp, self._last_event_ms) >= self.telemetry_heartbeat * self.sample_interval_ms
        self.telemetry = self.gate.observe(value, self.tick,
                                           force=semantic_changed or alarm_changed or heartbeat or direction_changed or safety_changed or sequence_novel or feedback_changed)
        if self.telemetry["send"]:
            if alarm_changed:
                self.telemetry["reason"] = "alarm_raised" if alarm_raised else "alarm_cleared"
            elif self.tick != 0 and semantic_changed:
                self.telemetry["reason"] = "semantic_transition"
            elif safety_changed:
                self.telemetry["reason"] = "safety_transition"
            elif direction_changed:
                self.telemetry["reason"] = "trajectory_transition"
            elif sequence_novel:
                self.telemetry["reason"] = "sequence_novelty"
            elif feedback_changed:
                self.telemetry["reason"] = "actuator_feedback"
            elif heartbeat:
                self.telemetry["reason"] = "heartbeat"
            self.telemetry["semantic_label"] = self.latent.get("label")
            self.telemetry["semantic_action"] = self.latent.get("action")
            self._last_sent_semantic = semantic
        self._last_alarm = alarm
        self._last_direction = direction
        self._last_safety_level = self.safety.level
        self._last_fan_feedback_status = self.fan_feedback.status
        error = abs(value - self.telemetry["reconstructed"])
        self.max_error = max(self.max_error, error)
        if self.telemetry["send"]:
            self.sent += 1
            self._last_event_ms = stamp
            self._queue_event(stamp, self.telemetry["reason"])
        if self.capture is not None:
            self.capture.append(value)
            if len(self.capture) == 32:
                self.gesture = self.matcher.classify(self.capture)
                self.capture = None
        row = self._history[self._history_index]
        row[0], row[1], row[2] = self.tick, value, self.telemetry["reconstructed"]
        row[3], row[4] = int(self.anomaly["alarm"]), int(self.telemetry["send"])
        self._history_index = (self._history_index + 1) % 120
        self._history_count = min(120, self._history_count + 1)
        self.tick += 1
        return value

    @property
    def history(self):
        start = self._history_index if self._history_count == 120 else 0
        return [list(self._history[(start+i) % 120]) for i in range(self._history_count)]

    def _queue_event(self, stamp, reason):
        self.event_sequence += 1
        if len(self.events) == 16:
            self.events.pop(0)
            self.event_overwrites += 1
        tier = ("compact" if reason == "heartbeat" else
                "detailed" if reason in ("alarm_raised", "alarm_cleared", "actuator_feedback",
                                          "sensor_fault", "sensor_quality_changed", "safety_transition") else
                "standard")
        self.events.append({"sequence": self.event_sequence, "timestamp_ms": stamp,
                            "sample": self.tick + 1, "logical_messages": self.sent,
                            "anomaly_score": self.anomaly.get("score"),
                            "max_error": self.max_error,
                            "reason": reason, "sensor": dict(self.sensor),
                            "label": self.latent.get("label"),
                            "action": self.latent.get("action"),
                            "alarm": self.safety.alarm, "safety_level": self.safety.level,
                            "quality": self.quality.status, "telemetry_tier": tier,
                            "ngram": dict(self.sequence),
                            "fan_feedback": self.fan_feedback.snapshot(),
                            "latent_state": list(self.latent_engine.state) if reason != "heartbeat" else None})

    def observe_pir(self, high, timestamp_ms=None):
        self.pir_high = bool(high)
        self.rest.observe_motion(high, now_ms() if timestamp_ms is None else timestamp_ms)

    def sensor_error(self, sensor, message, timestamp_ms=None):
        stamp = now_ms() if timestamp_ms is None else timestamp_ms
        self.rest.sensor_error(sensor, message, stamp)
        if sensor == "dht11":
            self.quality.fail(stamp)
            self.baseline.observe(0.0, False)
            self.latent.update({"label": "uncertain", "action": "observe", "confidence": 0.0,
                                "semantic_label": "uncertain", "advisory_action": "observe"})
            self.latent_engine.previous_temperature = None
            self.latent_engine.previous_humidity = None
            self.latent_engine.previous_delta_temperature = 0.0
            self.latent_engine.previous_delta_humidity = 0.0
            self.latent_engine.ready = False
            self._queue_event(stamp, "sensor_fault")

    def refresh_quality(self, stamp):
        if self.source != "dht11":
            return
        previous = self.quality.status
        self.quality.refresh(stamp)
        if self.quality.status != previous:
            self.latent.update({"label": "uncertain", "action": "observe", "confidence": 0.0,
                                "semantic_label": "uncertain", "advisory_action": "observe"})
            self._queue_event(stamp, "sensor_quality_changed")

    def record_runtime_timing(self, inference_us, pipeline_us, sensor_read_us=0):
        """Record one completed sampling cycle for the R&D telemetry seam."""
        inference_us = max(0, int(inference_us))
        self.last_inference_us = inference_us
        self.last_pipeline_us = max(0, int(pipeline_us))
        self.last_sensor_read_us = max(0, int(sensor_read_us))
        self.max_inference_us = max(self.max_inference_us, inference_us)
        self.inference_total_us += inference_us
        self.inference_samples += 1
        if self.events and self.events[-1]["sample"] == self.tick:
            self.events[-1]["runtime"] = {"inference_us": inference_us,
                                            "pipeline_us": self.last_pipeline_us,
                                            "sensor_read_us": self.last_sensor_read_us,
                                            "dimension": self.latent_dimension,
                                            "mode": self.latent_mode}

    def snapshot(self):
        return {"source": self.source, "scenario": self.scenario,
                "adc_available": self.adc_available, "dht_available": self.dht_available,
                "sensor": dict(self.sensor), "samples": self.tick,
                "latent_mode": self.latent_mode,
                "latent_space": self.latent_engine.snapshot(),
                "anomaly": self.anomaly, "gesture": self.gesture,
                "karc_prediction": self.karc_prediction,
                "latent": dict(self.latent),
                "sensor_quality": self.quality.snapshot(),
                "sequence": dict(self.sequence),
                "ngram": self.ngram.snapshot(),
                "safety": self.safety.snapshot(), "baseline": self.baseline.snapshot(),
                "safety_override": self.safety_override,
                "fan_feedback": self.fan_feedback.snapshot(),
                "telemetry_events": list(self.events), "event_session": self.event_session,
                "sample_timestamp_ms": self._sample_time,
                "event_overwrites": self.event_overwrites,
                "capture_remaining": 0 if self.capture is None else 32 - len(self.capture),
                "telemetry": self.telemetry, "sent": self.sent,
                "max_error": self.max_error, "epsilon": self.gate.epsilon,
                "history": self.history, "last_inference_us": self.last_inference_us,
                "inference_us_avg": (self.inference_total_us / self.inference_samples
                                     if self.inference_samples else 0.0),
                "inference_samples": self.inference_samples,
                "last_sensor_read_us": self.last_sensor_read_us,
                "last_pipeline_us": self.last_pipeline_us,
                "max_inference_us": self.max_inference_us, "overruns": self.overruns,
                "last_error": self.last_error, "pir_high": self.pir_high,
                "rest": self.rest.snapshot(now_ms())}


def parse_target(target):
    """Only ASCII operation names/numbers are part of this tiny local API."""
    parts = target.split("?", 1)
    params = {}
    if len(parts) == 2:
        for pair in parts[1].split("&"):
            item = pair.split("=", 1)
            if len(item) == 2:
                params[item[0]] = item[1]
    return parts[0], params
