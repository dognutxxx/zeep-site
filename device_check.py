"""Run with mpremote on the MCU, after uploading core.py/scenarios.py/lab.py.

This refuses to label a desktop execution as hardware evidence. Timings include
Python allocation/GC, exclude network/UI, and are not end-to-end sensor latency.
"""
import gc
import json
import math
import os
import sys
import time

from core import EventGate, FrozenMAD, TemplateMatcher
from lab import Lab
from latent_engine import ModellessLatentEngine
from scenarios import gesture_sequence


def run():
    if sys.implementation.name != "micropython" or sys.platform != "esp32":
        raise RuntimeError("Run this check on the ESP32-S3, not CPython")
    machine_name = os.uname().machine
    if "ESP32S3" not in machine_name.upper().replace("-", ""):
        raise RuntimeError("Unexpected board: " + machine_name)
    detector = FrozenMAD()
    for _ in range(64):
        detector.observe(0.4)
    assert not detector.observe(0.4)["alarm"]
    assert detector.observe(0.8)["alarm"]
    matcher = TemplateMatcher()
    for label in ("single", "double", "hold"):
        assert matcher.classify(gesture_sequence(label, 32, seed=19))["label"] == label
    assert matcher.classify([0.5] * 32)["label"] == "unknown"
    for temperature, humidity, expected in ((27, 55, "comfortable"),
                                             (28, 82, "humid"),
                                             (36, 55, "hot"),
                                             (36, 82, "hot_humid")):
        # Isolate static anchor checks so the preceding sample's delta cannot
        # intentionally turn a hot reading into the temporal "rising" class.
        latent = ModellessLatentEngine(4, state_alpha=0.0)
        assert latent.observe(temperature, humidity)["label"] == expected
    latent = ModellessLatentEngine(4, state_alpha=0.0)
    latent.previous_temperature = 30.0
    latent.previous_humidity = 60.0
    assert latent.observe(31.2, 60.0)["label"] == "rising"
    gate = EventGate()
    for tick in range(500):
        value = (tick % 41) / 40.0
        result = gate.observe(value, tick)
        assert abs(result["reconstructed"] - value) <= 0.040001
    gc.collect()
    before = gc.mem_free()
    lab = Lab()
    for _ in range(100):
        lab.step()
    durations = []
    for _ in range(2000):
        start = time.ticks_us()
        lab.step()
        durations.append(time.ticks_diff(time.ticks_us(), start))
    durations.sort()
    index = max(0, math.ceil(0.99 * len(durations)) - 1)
    # Device float/GC differences must be measured, never copied from CPython.
    report = {"evidence": "ESP32-S3 synthetic hardware execution",
              "machine": machine_name, "firmware": str(sys.implementation),
              "assertions": "passed", "updates": len(durations),
              "update_p99_us": durations[index], "tail_support": len(durations) - index,
              "update_max_us": max(durations), "heap_before_bytes": before,
              "heap_after_bytes": gc.mem_free(),
              "latent_dimension": 4, "latent_assertions": "passed",
              "timing_scope": "Lab.step, synthetic input, no active capture, no Wi-Fi/UI"}
    samples = gesture_sequence("double", 32, seed=37)
    start = time.ticks_us()
    result = matcher.classify(samples)
    report["one_capture_classify_us"] = time.ticks_diff(time.ticks_us(), start)
    report["one_capture_label"] = result["label"]
    print(json.dumps(report))


if __name__ == "__main__":
    run()
