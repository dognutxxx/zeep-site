"""Dry-run demonstration of sensorimotor fan feedback.

No GPIO, relay, DHT11, network or cloud service is used.  The input rows are
synthetic observations shaped like the firmware's post-command samples.
"""

from fan_feedback import FanFeedbackMonitor


CASES = {
    "relay_not_working": [
        {"rate": 0.20, "quality": "on_time", "readback": 0},
    ],
    "sensor_not_responding": [
        {"rate": 0.00, "quality": "stale", "readback": 1},
    ],
    "fan_failed": [
        {"rate": 0.20, "quality": "on_time", "readback": 1},
        {"rate": 0.12, "quality": "on_time", "readback": 1},
        {"rate": 0.12, "quality": "on_time", "readback": 1},
    ],
    "fan_too_weak": [
        {"rate": 0.01, "quality": "on_time", "readback": 1},
        {"rate": 0.01, "quality": "on_time", "readback": 1},
        {"rate": 0.01, "quality": "on_time", "readback": 1},
    ],
    "external_heat": [
        {"rate": 0.10, "quality": "on_time", "readback": 1},
        {"rate": 0.22, "quality": "on_time", "readback": 1},
        {"rate": 0.22, "quality": "on_time", "readback": 1},
    ],
    "cooling_effective": [
        {"rate": 0.02, "quality": "on_time", "readback": 1},
        {"rate": -0.05, "quality": "on_time", "readback": 1},
        {"rate": -0.05, "quality": "on_time", "readback": 1},
    ],
}


def run_case(name, rows):
    monitor = FanFeedbackMonitor(response_samples=2)
    print("\n[%s] command=fan1_on, expected=%s" % (name, name))
    for index, row in enumerate(rows, 1):
        result = monitor.observe(1, 36.0 + row["rate"] * index,
                                 row["rate"], row["quality"], row["readback"])
        print("  sample=%d rate=%+.2fC/s readback=%d quality=%s -> %s confidence=%.2f evidence=%s" %
              (index, row["rate"], row["readback"], row["quality"],
               result["status"], result["confidence"], result["evidence"]))
    return result


def main():
    print("Sensorimotor feedback dry run (synthetic input; no hardware control)")
    results = {name: run_case(name, rows)["status"] for name, rows in CASES.items()}
    print("\nSummary:")
    for expected, actual in results.items():
        print("  %-24s -> %s" % (expected, actual))
    if any(expected != actual for expected, actual in results.items()):
        raise SystemExit("demo classification mismatch")
    print("\nAll simulated classifications passed.")


if __name__ == "__main__":
    main()
