"""Dimension/resource benchmark for the modelless latent engine.

The same file runs under CPython (simulation) and MicroPython (real board).
Only a MicroPython run whose platform is ``esp32`` is labelled hardware.
Energy remains explicitly unmeasured unless an external power instrument is
used; CPU time and telemetry count are not energy measurements.
"""

import gc
import json
import os
import sys
import time

from latent_engine import Int8AssociativeLatentEngine, ModellessLatentEngine, SUPPORTED_DIMS


class Lcg:
    def __init__(self, seed):
        self.state = seed & 0xFFFFFFFF

    def unit(self):
        self.state = (1664525 * self.state + 1013904223) & 0xFFFFFFFF
        return self.state / 4294967296.0

    def between(self, low, high):
        return low + (high - low) * self.unit()


def _now_us():
    ticks = getattr(time, "ticks_us", None)
    return ticks() if ticks else time.perf_counter_ns() // 1000


def _elapsed_us(start):
    diff = getattr(time, "ticks_diff", None)
    now = _now_us()
    return diff(now, start) if diff else now - start


def _percentile(sorted_values, probability):
    index = max(0, (len(sorted_values) * probability + 0.999999999) // 1 - 1)
    return sorted_values[int(index)]


def _heap_regions():
    if sys.implementation.name != "micropython" or sys.platform != "esp32":
        return None
    import esp32
    regions = esp32.idf_heap_info(esp32.HEAP_DATA)
    psram_total = psram_free = internal_total = internal_free = 0
    for total, free, _largest, _minimum in regions:
        if total >= 1024 * 1024:
            psram_total += total
            psram_free += free
        else:
            internal_total += total
            internal_free += free
    return {"psram_total_bytes": psram_total, "psram_free_bytes": psram_free,
            "internal_total_bytes": internal_total,
            "internal_free_bytes": internal_free,
            "regions": regions}


def _case(label, rng):
    # Separated operating regimes avoid manufacturing ambiguous ground truth at
    # threshold boundaries. Labels come from the documented raw protocol, not
    # from the latent retriever itself.
    if label == "comfortable":
        return rng.between(22, 31), rng.between(35, 70), rng.between(-0.3, 0.3)
    if label == "humid":
        return rng.between(24, 32), rng.between(78, 95), rng.between(-0.3, 0.3)
    if label == "hot":
        return rng.between(35, 42), rng.between(35, 65), rng.between(-0.3, 0.3)
    if label == "hot_humid":
        return rng.between(35, 42), rng.between(75, 95), rng.between(-0.3, 0.3)
    return rng.between(28, 33), rng.between(40, 70), rng.between(0.8, 1.6)


def _accuracy(engine_factory, cases_per_class=100):
    labels = ("comfortable", "humid", "hot", "hot_humid", "rising")
    rng = Lcg(20260907)
    correct = 0
    confusion = {}
    per_class = {}
    for expected in labels:
        class_correct = 0
        for _ in range(cases_per_class):
            # Fresh engines keep this evaluation about retrieval quality, not
            # about order-dependent online memory adaptation.
            engine = engine_factory()
            temperature, humidity, delta = _case(expected, rng)
            engine.previous_temperature = temperature - delta
            engine.previous_humidity = humidity
            result = engine.observe(temperature, humidity)
            predicted = result["label"]
            key = expected + "->" + predicted
            confusion[key] = confusion.get(key, 0) + 1
            if predicted == expected:
                correct += 1
                class_correct += 1
        per_class[expected] = class_correct / cases_per_class
    total = cases_per_class * len(labels)
    return correct / total, per_class, confusion, total


def _timing(engine, iterations=2000):
    durations = []
    for index in range(100):
        engine.observe(28.0 + (index % 7) * 0.2, 55.0 + (index % 5))
    for index in range(iterations):
        start = _now_us()
        engine.observe(28.0 + (index % 11) * 0.2, 55.0 + (index % 7))
        durations.append(_elapsed_us(start))
    durations.sort()
    total = sum(durations)
    mean = total / len(durations)
    return {"iterations": iterations, "mean_us": mean,
            "p50_us": _percentile(durations, 0.50),
            "p95_us": _percentile(durations, 0.95),
            "p99_us": _percentile(durations, 0.99),
            "max_us": durations[-1],
            "throughput_inferences_per_s": 1000000.0 / mean if mean else None}


def _file_bytes(path):
    try:
        return os.stat(path)[6]
    except OSError:
        return None


def run():
    on_device = sys.implementation.name == "micropython" and sys.platform == "esp32"
    report = {"evidence": ("ESP32-S3 hardware execution" if on_device
                            else "CPython simulation; NOT device evidence"),
              "runtime": str(sys.implementation), "platform": sys.platform,
              "dimensions": [],
              "energy": {"status": "not_measured_no_external_power_meter",
                         "required": "inline voltage/current logger; report joules and joules/inference",
                         "proxies_rejected": ["CPU latency", "logical telemetry count"]},
              "flash": {"latent_engine_source_bytes": _file_bytes("latent_engine.py")
                         or _file_bytes("examples/iot_esp32s3/latent_engine.py"),
                         "latent_benchmark_source_bytes": _file_bytes("latent_benchmark.py")
                         or _file_bytes("examples/iot_esp32s3/latent_benchmark.py")}}
    try:
        fs = os.statvfs("/")
        report["flash"]["filesystem_total_bytes"] = fs[0] * fs[2]
        report["flash"]["filesystem_free_bytes"] = fs[0] * fs[3]
    except (AttributeError, OSError):
        pass

    for dimension in SUPPORTED_DIMS:
        gc.collect()
        regions_before = _heap_regions()
        free_fn = getattr(gc, "mem_free", None)
        heap_before = free_fn() if free_fn else None
        engine = ModellessLatentEngine(dimension)
        gc.collect()
        heap_after = free_fn() if free_fn else None
        regions_after = _heap_regions()
        # Keep a real-board sweep bounded enough for an interactive run while
        # preserving 200 labelled retrievals and ten p99 tail observations per
        # dimension. CPython uses the larger rehearsal population.
        cases_per_class = 40 if on_device else 100
        timing_iterations = 1000 if on_device else 2000
        accuracy, per_class, confusion, samples = _accuracy(
            lambda: ModellessLatentEngine(dimension, state_alpha=0.0),
            cases_per_class=cases_per_class)
        item = {"dimension": dimension,
                "prototype_count": engine.memory.count,
                "numeric_payload_bytes": engine.snapshot()["numeric_payload_bytes"],
                "retrieval_accuracy": accuracy,
                "per_class_accuracy": per_class,
                "confusion": confusion, "evaluation_samples": samples,
                "timing": _timing(engine, iterations=timing_iterations)}
        if heap_before is not None:
            item["gc_heap_delta_bytes"] = heap_before - heap_after
            item["heap_before_bytes"] = heap_before
            item["heap_after_bytes"] = heap_after
        if regions_before is not None:
            item["idf_heap_before"] = regions_before
            item["idf_heap_after"] = regions_after
            item["psram_free_delta_bytes"] = (regions_before["psram_free_bytes"]
                                                - regions_after["psram_free_bytes"])
            item["internal_free_delta_bytes"] = (regions_before["internal_free_bytes"]
                                                   - regions_after["internal_free_bytes"])
        report["dimensions"].append(item)
        del engine
        gc.collect()

    # This is a separate candidate, not silently mixed into the float
    # dimension sweep.  It is the fixed 16-D engine used for the board A/B.
    gc.collect()
    int8_regions_before = _heap_regions()
    int8_before = free_fn() if free_fn else None
    int8_engine = Int8AssociativeLatentEngine(state_alpha=0.0)
    gc.collect()
    int8_after = free_fn() if free_fn else None
    int8_regions_after = _heap_regions()
    accuracy, per_class, confusion, samples = _accuracy(
        lambda: Int8AssociativeLatentEngine(state_alpha=0.0),
        cases_per_class=40 if on_device else 100)
    report["int8_associative"] = {
        "dimension": int8_engine.dimension,
        "prototype_count": int8_engine.memory.count,
        "memory_slots_capacity": int8_engine.memory.capacity,
        "numeric_payload_bytes": int8_engine.snapshot()["numeric_payload_bytes"],
        "associative_memory_bytes": int8_engine.snapshot()["associative_memory_bytes"],
        "retrieval_accuracy": accuracy, "per_class_accuracy": per_class,
        "confusion": confusion, "evaluation_samples": samples,
        "timing": _timing(int8_engine, iterations=1000 if on_device else 2000),
    }
    if int8_before is not None:
        report["int8_associative"]["gc_heap_delta_bytes"] = int8_before - int8_after
    if int8_regions_before is not None:
        report["int8_associative"]["idf_heap_before"] = int8_regions_before
        report["int8_associative"]["idf_heap_after"] = int8_regions_after
        report["int8_associative"]["psram_free_delta_bytes"] = (
            int8_regions_before["psram_free_bytes"] - int8_regions_after["psram_free_bytes"])
        report["int8_associative"]["internal_free_delta_bytes"] = (
            int8_regions_before["internal_free_bytes"] - int8_regions_after["internal_free_bytes"])

    eligible = [item for item in report["dimensions"]
                if item["retrieval_accuracy"] >= 0.90]
    if eligible:
        best = min(eligible, key=lambda item: (item["timing"]["p99_us"],
                                               item["numeric_payload_bytes"]))
        report["selection"] = {"dimension": best["dimension"],
                               "rule": "accuracy>=0.90, then minimum p99 latency, then payload"}
    else:
        report["selection"] = {"dimension": None,
                               "rule": "no dimension met retrieval_accuracy>=0.90"}
    return report


if __name__ == "__main__":
    result = run()
    encoded = json.dumps(result)
    if sys.implementation.name == "micropython" and sys.platform == "esp32":
        with open("latent_results.json", "w") as output:
            output.write(encoded)
        print(json.dumps({"evidence": result["evidence"],
                          "selection": result["selection"],
                          "result_file": "latent_results.json"}))
    else:
        print(encoded)
