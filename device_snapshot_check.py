"""Physical ESP32-S3 check for two-slot latent freeze/thaw recovery."""

import os
import sys

from latent_engine import ModellessLatentEngine
from latent_snapshot import freeze, thaw


BASE = "latent_snapshot_probe"


def _remove_slots():
    for suffix in (".0", ".1"):
        try:
            os.remove(BASE + suffix)
        except OSError:
            pass


def run():
    if sys.implementation.name != "micropython" or sys.platform != "esp32":
        raise RuntimeError("Run this check on ESP32-S3 MicroPython")
    _remove_slots()
    first = ModellessLatentEngine(4)
    first.observe(28.0, 55.0)
    first.observe(29.2, 56.0)
    one = freeze(first, BASE)
    second = ModellessLatentEngine(4)
    second.observe(36.0, 82.0)
    two = freeze(second, BASE)
    with open(BASE + "." + str(two["slot"]), "r+b") as target:
        target.seek(0)
        target.write(b"!")
    restored = ModellessLatentEngine(4)
    recovered = thaw(restored, BASE)
    assert recovered is not None
    assert recovered["generation"] == one["generation"]
    assert restored.state == first.state
    report = {"evidence": "ESP32-S3 physical snapshot execution",
              "integrity": recovered["integrity"],
              "fallback_generation": recovered["generation"],
              "snapshot_bytes": one["bytes"],
              "corrupt_newest_rejected": True}
    _remove_slots()
    print(report)


if __name__ == "__main__":
    run()
