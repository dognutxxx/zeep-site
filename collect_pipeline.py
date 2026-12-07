"""Collect distinct live DHT pipeline timings over the USB serial bridge."""

import argparse
import json
import time

import serial


def _percentile(values, probability):
    values = sorted(values)
    index = max(0, int(len(values) * probability + 0.999999) - 1)
    return values[index]


def _read_state(port):
    port.write(b"~MODELESS STATE\n")
    port.flush()
    deadline = time.monotonic() + 2.0
    buffer = b""
    while time.monotonic() < deadline:
        time.sleep(0.1)
        buffer += port.read(port.in_waiting or 1)
        for raw_line in buffer.splitlines():
            line = raw_line.decode("utf-8", errors="replace").strip()
            if line.startswith("~MODELESS {"):
                try:
                    return json.loads(line[len("~MODELESS "):])
                except json.JSONDecodeError:
                    # USB serial can expose a partial long state line before
                    # the next read; retain the buffer and wait for its tail.
                    pass
    raise RuntimeError("board did not return a state frame")


def run(port_name, samples):
    rows = []
    previous = None
    with serial.Serial(port_name, 115200, timeout=0.4) as port:
        # Match the proven live-reader reset sequence so a prior mpremote raw
        # session cannot leave stale REPL/output bytes in the evidence stream.
        port.dtr = False
        port.rts = True
        time.sleep(0.1)
        port.rts = False
        time.sleep(2.5)
        port.reset_input_buffer()
        while len(rows) < samples:
            state = _read_state(port)
            sequence = state.get("samples")
            sensor = state.get("sensor", {})
            if (sequence != previous and state.get("source") == "dht11"
                    and sensor.get("temperature_c") is not None
                    and sensor.get("humidity_percent") is not None):
                rows.append({"sample": sequence,
                             "temperature_c": sensor.get("temperature_c"),
                             "humidity_percent": sensor.get("humidity_percent"),
                             "sensor_read_us": state.get("last_sensor_read_us"),
                             "inference_us": state.get("last_inference_us"),
                             "pipeline_us": state.get("last_pipeline_us")})
                previous = sequence
            time.sleep(0.25)
    report = {"evidence": "ESP32-S3 live DHT11 pipeline via USB state frames",
              "scope": "DHT measure + Lab.step + raw-threshold control; excludes USB request, Wi-Fi/UI and energy",
              "samples": rows,
              "sensor_read": {"p50_us": _percentile([r["sensor_read_us"] for r in rows], .50),
                              "p95_us": _percentile([r["sensor_read_us"] for r in rows], .95),
                              "p99_us": _percentile([r["sensor_read_us"] for r in rows], .99)},
              "inference": {"p50_us": _percentile([r["inference_us"] for r in rows], .50),
                            "p95_us": _percentile([r["inference_us"] for r in rows], .95),
                            "p99_us": _percentile([r["inference_us"] for r in rows], .99)},
              "pipeline": {"p50_us": _percentile([r["pipeline_us"] for r in rows], .50),
                           "p95_us": _percentile([r["pipeline_us"] for r in rows], .95),
                           "p99_us": _percentile([r["pipeline_us"] for r in rows], .99)},
              "energy": "not_measured_no_external_power_meter"}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", default="COM4")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--out", default="results/device_dht_pipeline_2026-09-07.json")
    args = parser.parse_args()
    if args.samples < 3:
        raise ValueError("use at least 3 distinct DHT samples")
    result = run(args.port, args.samples)
    with open(args.out, "w", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
    print(json.dumps(result))
