"""Marker-emitting ESP32-S3 workload for an external energy-meter trial.

This never claims to measure energy itself.  It creates two reproducible phases
for a meter/logger connected outside the MCU: radio-off idle and radio-off latent
inference.  Run only when an external current/voltage instrument is recording.
"""

import gc
import json
import sys
import time

from latent_engine import ModellessLatentEngine


def _argument(name, default):
    prefix = name + "="
    for item in sys.argv[1:]:
        if item.startswith(prefix):
            return int(item[len(prefix):])
    return default


def _off_radios():
    try:
        import network
        network.WLAN(network.WLAN.IF_STA).active(False)
        network.WLAN(network.WLAN.IF_AP).active(False)
    except ImportError:
        pass


def run(mode="latent", duration_ms=60000):
    if sys.implementation.name != "micropython" or sys.platform != "esp32":
        raise RuntimeError("run only on the physical ESP32-S3")
    if mode not in ("latent", "idle") or not 1000 <= duration_ms <= 600000:
        raise ValueError("mode is latent|idle and duration_ms is 1000..600000")
    _off_radios()
    gc.collect()
    engine = ModellessLatentEngine(4)
    for index in range(128):
        engine.observe(28.0 + (index % 11) * 0.2, 52.0 + (index % 7))
    start = time.ticks_us()
    deadline = time.ticks_add(time.ticks_ms(), duration_ms)
    print("~ENERGY " + json.dumps({"marker": "start", "mode": mode,
                                   "duration_ms": duration_ms,
                                   "dimension": 4, "radios": "off"}))
    iterations = 0
    while time.ticks_diff(deadline, time.ticks_ms()) > 0:
        if mode == "latent":
            engine.observe(28.0 + (iterations % 11) * 0.2, 52.0 + (iterations % 7))
            iterations += 1
        else:
            time.sleep_ms(1)
    elapsed_us = time.ticks_diff(time.ticks_us(), start)
    print("~ENERGY " + json.dumps({"marker": "end", "mode": mode,
                                   "elapsed_us": elapsed_us, "iterations": iterations,
                                   "dimension": 4, "radios": "off",
                                   "energy": "external_meter_required"}))


if __name__ == "__main__":
    mode = _argument("--mode", "latent")
    duration_ms = _argument("--duration-ms", 60000)
    run(mode, duration_ms)
