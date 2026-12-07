"""Deterministic synthetic comparisons; no measured MCU or energy claims."""
import csv
import hashlib
import json
from pathlib import Path

from core import EventGate, FrozenMAD, TemplateMatcher
from scenarios import anomaly_rows, gesture_sequence


def confusion(expected, predicted):
    counts = {"tp": 0, "tn": 0, "fp": 0, "fn": 0}
    for truth, result in zip(expected, predicted):
        counts["tp" if truth and result else "fn" if truth else "fp" if result else "tn"] += 1
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    counts["precision"] = tp / (tp + fp) if tp + fp else None
    counts["recall"] = tp / (tp + fn) if tp + fn else None
    counts["false_positive_rate"] = fp / (fp + counts["tn"]) if fp + counts["tn"] else None
    return counts


def forced_choice(matcher, sequence):
    # Same normalization/resampling/templates as the accepted arm; only rejection
    # is removed. The baseline has no unknown class, deliberately an ablation.
    baseline = TemplateMatcher(distance_threshold=1, ambiguity_margin=0, min_amplitude=1e-12)
    result = baseline.classify(sequence)
    return result["label"] if result["label"] != "unknown" else "single"


def run():
    report = {"evidence": "synthetic CPython evaluation; NOT ESP32 measurements",
              "seeds": [101, 203, 307, 409, 503], "anomaly": [], "gesture": [], "telemetry": []}
    raw = []
    for mode in ("normal", "spike", "step", "drift", "mixed"):
        for seed in report["seeds"]:
            rows = list(anomaly_rows(mode, 400, seed))
            detector, gate = FrozenMAD(), EventGate()
            expected, mad, absolute = [], [], []
            sent, errors = [], []
            for row in rows:
                value, tick = row["value"], row["tick"]
                a, g = detector.observe(value), gate.observe(value, tick)
                if row["expected_alarm"] is not None:
                    expected.append(row["expected_alarm"])
                    mad.append(a["alarm"])
                    absolute.append(abs(value - 0.4) >= 0.1)
                sent.append(g["send"])
                errors.append(abs(value - g["reconstructed"]))
                raw.append([mode, seed, tick, value, row["phase"], row["expected_alarm"],
                            a["alarm"], g["send"], g["reconstructed"]])
            report["anomaly"].append({"mode": mode, "seed": seed,
                                       "frozen_mad": confusion(expected, mad),
                                       "fixed_0_4_plus_minus_0_1": confusion(expected, absolute)})
            # Offline schedule with exactly the same message budget: this is a
            # budget-matched comparator, not a causal online rate controller.
            budget = sum(sent)
            positions = {i * len(rows) // budget for i in range(budget)}
            held = None
            fixed_errors = []
            for i, row in enumerate(rows):
                if i in positions:
                    held = row["value"]
                fixed_errors.append(abs(row["value"] - held))
            report["telemetry"].append({"mode": mode, "seed": seed, "samples": len(rows),
                "messages": budget, "reduction": 1 - budget / len(rows),
                "event_max_error": max(errors), "event_mae": sum(errors) / len(errors),
                "budget_matched_periodic_messages": len(positions),
                "periodic_max_error": max(fixed_errors),
                "periodic_mae": sum(fixed_errors) / len(fixed_errors),
                "every_sample_messages": len(rows), "every_sample_max_error": 0.0})
    matcher = TemplateMatcher()
    for regime, phase, noise in (("aligned", 0.0, 0.02), ("shifted_failure", 0.2, 0.02),
                                  ("noisy", 0.0, 0.12)):
        records = []
        for label in ("single", "double", "hold", "ramp", "oscillation", "flat", "triple"):
            expected = label if label in matcher.templates else "unknown"
            for seed in report["seeds"]:
                for length in (24, 48, 80):
                    values = gesture_sequence(label, length, noise, seed, phase)
                    prediction = matcher.classify(values)["label"]
                    records.append({"fixture": label, "seed": seed, "length": length,
                                    "expected": expected, "predicted": prediction,
                                    "forced_choice": forced_choice(matcher, values)})
        known = [r for r in records if r["expected"] != "unknown"]
        unknown = [r for r in records if r["expected"] == "unknown"]
        report["gesture"].append({"regime": regime, "n": len(records),
            "accuracy": sum(r["predicted"] == r["expected"] for r in records) / len(records),
            "known_accuracy": sum(r["predicted"] == r["expected"] for r in known) / len(known),
            "unknown_rejection": sum(r["predicted"] == "unknown" for r in unknown) / len(unknown),
            "forced_choice_accuracy": sum(r["forced_choice"] == r["expected"] for r in records) / len(records),
            "records": records})
    return report, raw


def main():
    report, raw = run()
    root = Path(__file__).parent
    report["source_sha256"] = {name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                               for name in ("core.py", "scenarios.py", "benchmark.py")}
    output = root / "results"
    output.mkdir(exist_ok=True)
    (output / "synthetic.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    with (output / "synthetic_trace.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["scenario", "seed", "sample", "value", "phase", "expected_alarm",
                         "predicted_alarm", "logical_send", "reconstructed"])
        writer.writerows(raw)
    print(report["evidence"])
    for item in report["gesture"]:
        print(item["regime"], "known accuracy", item["known_accuracy"], "unknown rejection", item["unknown_rejection"])
    print("25 telemetry trials; max sampled error:", max(r["event_max_error"] for r in report["telemetry"]))
    print("Saved", output)


if __name__ == "__main__":
    main()
