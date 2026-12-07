"""Physical ESP32-S3 memory-tier evidence without inventing allocator claims."""

import gc
import json
import sys

from latent_engine import ModellessLatentEngine, SUPPORTED_DIMS


def _regions():
    import esp32
    regions = esp32.idf_heap_info(esp32.HEAP_DATA)
    psram = [row for row in regions if row[0] >= 1024 * 1024]
    internal = [row for row in regions if row[0] < 1024 * 1024]
    return {"all": regions,
            "psram_total_bytes": sum(row[0] for row in psram),
            "psram_free_bytes": sum(row[1] for row in psram),
            "internal_total_bytes": sum(row[0] for row in internal),
            "internal_free_bytes": sum(row[1] for row in internal)}


def _delta(before, after):
    return {"psram_free_delta_bytes": before["psram_free_bytes"] - after["psram_free_bytes"],
            "internal_free_delta_bytes": before["internal_free_bytes"] - after["internal_free_bytes"]}


def run():
    if sys.implementation.name != "micropython" or sys.platform != "esp32":
        raise RuntimeError("run only on ESP32-S3 MicroPython")
    import uctypes
    gc.collect()
    baseline = _regions()
    rows = []
    for dimension in SUPPORTED_DIMS:
        gc.collect()
        before = _regions()
        gc_before = gc.mem_alloc()
        engine = ModellessLatentEngine(dimension)
        gc_after = gc.mem_alloc()
        after = _regions()
        # A bytearray has a buffer address, unlike MicroPython lists; it is a
        # placement probe for the engine's numeric-payload-sized byte block,
        # not a claim that the Python list engine has this exact layout.
        numeric_payload = engine.snapshot()["numeric_payload_bytes"]
        probe = bytearray(numeric_payload)
        probe_address = uctypes.addressof(probe)
        probe_after = _regions()
        rows.append({"dimension": dimension,
                     "engine_numeric_payload_bytes": numeric_payload,
                     "engine_gc_alloc_delta_bytes": gc_after - gc_before,
                     "engine_heap_region_delta": _delta(before, after),
                     "numeric_payload_probe_address": "0x%08x" % probe_address,
                     "numeric_payload_probe_heap_delta": _delta(after, probe_after)})
        del probe
        del engine
        gc.collect()
    report = {"evidence": "ESP32-S3 MicroPython allocator inspection",
              "baseline_heap_regions": baseline,
              "dimensions": rows,
              "interpretation": {
                  "psram": "regions >=1 MiB from esp32.idf_heap_info(HEAP_DATA)",
                  "internal": "remaining HEAP_DATA regions",
                  "address_probe": "addressable bytearray proxy only; Python list internals are not addressable",
                  "limitation": "MicroPython exposes no per-object SRAM/PSRAM capability query"},
              "energy": "not_measured_no_external_power_meter"}
    with open("latent_memory_tier_results.json", "w") as output:
        output.write(json.dumps(report))
    print(json.dumps(report))


if __name__ == "__main__":
    run()
