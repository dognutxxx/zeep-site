"""Low-write flash benchmark for explicit latent-state freeze/thaw on ESP32-S3."""

import gc
import json
import os
import sys
import time

from latent_engine import ModellessLatentEngine
from latent_snapshot import freeze, thaw


BASE = "latent_snapshot_bench"


def _remove_slots():
    for suffix in (".0", ".1"):
        try:
            os.remove(BASE + suffix)
        except OSError:
            pass


def _elapsed(start):
    return time.ticks_diff(time.ticks_us(), start)


def _percentile(values, p):
    values.sort()
    index = max(0, int(len(values) * p + 0.999999) - 1)
    return values[index]


def run():
    on_device = sys.implementation.name == "micropython" and sys.platform == "esp32"
    if not on_device:
        raise RuntimeError("This script is an ESP32-S3 flash measurement, not a simulator")
    _remove_slots()
    engine = ModellessLatentEngine(4)
    engine.observe(28.0, 55.0)
    gc.collect()
    before = gc.mem_free()
    write_us = []
    for temperature, humidity in ((29.2, 56.0), (30.0, 58.0)):
        engine.observe(temperature, humidity)
        start = time.ticks_us()
        record = freeze(engine, BASE)
        write_us.append(_elapsed(start))
    thaw_us = []
    for _ in range(20):
        restored = ModellessLatentEngine(4)
        start = time.ticks_us()
        recovered = thaw(restored, BASE)
        thaw_us.append(_elapsed(start))
        if recovered is None or restored.state != engine.state:
            raise AssertionError("snapshot thaw did not round-trip latest state")
    fs = os.statvfs("/")
    report = {"evidence": "ESP32-S3 physical flash execution",
              "dimension": 4, "integrity": record["integrity"],
              "snapshot_bytes": record["bytes"],
              "two_slot_files": 2, "freeze_write_samples": len(write_us),
              "freeze_write_us": write_us,
              "freeze_write_max_us": max(write_us),
              "thaw_samples": len(thaw_us),
              "thaw_p50_us": _percentile(thaw_us, 0.50),
              "thaw_p95_us": _percentile(thaw_us, 0.95),
              "thaw_p99_us": _percentile(thaw_us, 0.99),
              "gc_heap_delta_bytes": before - gc.mem_free(),
              "filesystem_total_bytes": fs[0] * fs[2],
              "filesystem_free_bytes": fs[0] * fs[3],
              "energy": "not_measured_no_external_power_meter",
              "scope": "explicit freeze/thaw only; no sensor, Wi-Fi, UI or actuator"}
    with open("latent_snapshot_results.json", "w") as output:
        output.write(json.dumps(report))
    _remove_slots()
    print(json.dumps(report))


if __name__ == "__main__":
    run()
