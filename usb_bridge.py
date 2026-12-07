"""Expose ESP32-S3 USB serial as a local HTTP dashboard.

Usage: python usb_bridge.py --port COM4 --http-port 8765
Requires pyserial. Sampling and inference remain on the ESP32-S3.
"""

import argparse
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import Request, urlopen

import serial
from event_delivery import EventDelivery


def influx_line(state, timestamp_ns):
    """Encode one on-device sample in Influx line protocol."""
    sensor = state.get("sensor", {})
    anomaly = state.get("anomaly", {})
    telemetry = state.get("telemetry", {})
    rest = state.get("rest", {})
    fields = [
        "temperature_c=%s" % float(sensor.get("temperature_c", 0)),
        "humidity_percent=%s" % float(sensor.get("humidity_percent", 0)),
        "anomaly_score=%s" % float(anomaly.get("score") or 0),
        "alarm=%s" % str(bool(anomaly.get("alarm"))).lower(),
        "samples=%di" % int(state.get("samples", 0)),
        "logical_messages=%di" % int(state.get("sent", 0)),
        "overruns=%di" % int(state.get("overruns", 0)),
        "max_error=%s" % float(state.get("max_error", 0)),
        "logical_send=%s" % str(bool(telemetry.get("send"))).lower(),
        "logical_reason=\"%s\"" % str(telemetry.get("reason", "unknown")),
        "latent_label=\"%s\"" % str(telemetry.get("semantic_label", state.get("latent", {}).get("label", "waiting"))),
        "rest_active=%s" % str(bool(rest.get("active"))).lower(),
        "quiet_elapsed_ms=%di" % int(rest.get("quiet_elapsed_ms", 0)),
        "quiet_target_ms=%di" % int(rest.get("quiet_target_ms", 0)),
        "quiet_observed=%s" % str(bool(rest.get("quiet_observed"))).lower(),
    ]
    return ("iot_reading,device=esp32-s3,source=%s %s %d" %
            (state.get("source", "unknown"), ",".join(fields), timestamp_ns)).encode()


def rest_event_line(event, timestamp_ns):
    """Encode rest lifecycle events separately from regular sensor samples."""
    kind = str(event.get("kind", "unknown")).replace(" ", "_").replace(",", "_")
    fields = ["sequence=%di" % int(event.get("sequence", 0)),
              "interval_id=%di" % int(event.get("interval_id", 0))]
    if "profile" in event:
        fields.append("profile=\"%s\"" % event["profile"])
    if "sensor" in event:
        fields.append("sensor=\"%s\"" % event["sensor"])
    return ("rest_event,device=esp32-s3,kind=%s %s %d" %
            (kind, ",".join(fields), timestamp_ns)).encode()


def night_summary_line(summary, timestamp_ns):
    """Store factual interval aggregates without a sleep-quality interpretation."""
    temp = summary.get("temperature_c") or {}
    humidity = summary.get("humidity_percent") or {}
    fields = ["duration_ms=%di" % int(summary.get("duration_ms", 0)),
              "motion_events=%di" % int(summary.get("motion_events", 0)),
              "longest_quiet_ms=%di" % int(summary.get("longest_quiet_ms", 0)),
              "environment_deviations=%di" % int(summary.get("environment_deviations", 0)),
              "sensor_health_events=%di" % int(summary.get("sensor_health_events", 0))]
    for prefix, values in (("temperature_c", temp), ("humidity_percent", humidity)):
        for key in ("avg", "min", "max"):
            if values.get(key) is not None:
                fields.append("%s_%s=%s" % (prefix, key, float(values[key])))
    return ("night_summary,device=esp32-s3,profile=%s,interval_id=%d %s %d" %
            (summary.get("profile", "unknown"), int(summary.get("interval_id", 0)),
             ",".join(fields), timestamp_ns)).encode()


class InfluxWriter:
    def __init__(self, url, token, org, bucket):
        self.endpoint = "%s/api/v2/write?%s" % (
            url.rstrip("/"), urlencode({"org": org, "bucket": bucket, "precision": "ns"}))
        self.token = token
        self.last_sample = None
        self.last_event = 0
        self.delivery = EventDelivery()

    def record(self, state):
        queued = "telemetry_events" in state and state.get("source") == "dht11"
        if queued:
            self.delivery.deliver(state, self._send_events)
            state["transport"] = self.delivery.snapshot()
        sample = state.get("samples")
        # The database transport follows the board's event/heartbeat gate.  A
        # held sample is intentionally not written as another iot_reading.
        rows = []
        if not queued and sample is not None and sample != self.last_sample and state.get("telemetry", {}).get("send"):
            rows.append(influx_line(state, time.time_ns()))
        next_event = self.last_event
        for event in state.get("rest", {}).get("events", []):
            if int(event.get("sequence", 0)) > self.last_event:
                rows.append(rest_event_line(event, time.time_ns()))
                if event.get("kind") == "rest_ended" and event.get("summary"):
                    rows.append(night_summary_line(event["summary"], time.time_ns()))
                next_event = max(next_event, int(event["sequence"]))
        if not rows:
            if sample is not None:
                self.last_sample = sample
            return
        request = Request(self.endpoint, data=b"\n".join(rows), method="POST",
                          headers={"Authorization": "Token " + self.token,
                                   "Content-Type": "text/plain; charset=utf-8"})
        with urlopen(request, timeout=2) as response:
            if response.status != 204:
                raise OSError("InfluxDB returned HTTP %s" % response.status)
        if sample is not None:
            self.last_sample = sample
        self.last_event = next_event

    def _send_events(self, body):
        request = Request(self.endpoint, data=body, method="POST",
                          headers={"Authorization": "Token " + self.token,
                                   "Content-Type": "text/plain; charset=utf-8"})
        with urlopen(request, timeout=2) as response:
            if response.status != 204:
                raise OSError("InfluxDB returned HTTP %s" % response.status)


class BoardLink:
    def __init__(self, port, baud=115200):
        # A full 120-sample history is larger than one 115200-baud UART frame.
        # Keep the read window long enough for one complete JSON line.
        self.serial = serial.Serial(port, baudrate=baud, timeout=2.0,
                                    write_timeout=1, dsrdtr=False, rtscts=False)
        self.lock = threading.Lock()
        self.responses = queue.Queue()
        self.stop = threading.Event()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        time.sleep(2.0)  # Some USB-UART adapters reset the board when opened.
        self.serial.reset_input_buffer()

    def _read(self):
        while not self.stop.is_set():
            try:
                line = self.serial.readline().decode("utf-8", "replace").strip()
            except (OSError, serial.SerialException):
                return
            if line.startswith("~MODELESS "):
                try:
                    self.responses.put(json.loads(line[len("~MODELESS "):]))
                except json.JSONDecodeError:
                    pass

    def request(self, command, timeout=2.0):
        with self.lock:
            while True:
                try:
                    self.responses.get_nowait()
                except queue.Empty:
                    break
            self.serial.write(("~MODELESS " + command + "\r\n").encode("ascii"))
            self.serial.flush()
            try:
                response = self.responses.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError("ESP32-S3 did not answer over USB Serial") from exc
            if "error" in response:
                raise ValueError(response["error"])
            return response

    def close(self):
        self.stop.set()
        self.serial.close()
        self.reader.join(timeout=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="COM4", help="Board serial port")
    parser.add_argument("--http-port", type=int, default=8765)
    parser.add_argument("--influx-url", default=None)
    parser.add_argument("--influx-token", default=None)
    parser.add_argument("--influx-org", default="modelless-lab")
    parser.add_argument("--influx-bucket", default="iot")
    args = parser.parse_args()
    link = BoardLink(args.port)
    influx = (InfluxWriter(args.influx_url, args.influx_token, args.influx_org, args.influx_bucket)
              if args.influx_url and args.influx_token else None)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

        def dispatch(self, method):
            split = urlsplit(self.path)
            status, content_type = 200, "application/json; charset=utf-8"
            try:
                if split.path == "/" and method == "GET":
                    payload = Path(__file__).with_name("index.html").read_bytes()
                    content_type = "text/html; charset=utf-8"
                elif split.path == "/api/state" and method == "GET":
                    state = link.request("STATE")
                    if influx:
                        influx.record(state)
                    payload = json.dumps(state).encode()
                elif split.path == "/api/control" and method == "POST":
                    params = dict(parse_qsl(split.query, keep_blank_values=True))
                    if not params or set(params) - {"op", "value"}:
                        raise ValueError("Invalid control parameters")
                    payload = json.dumps(link.request("CONTROL " + urlencode(params))).encode()
                    if influx:
                        influx.record(link.request("STATE"))
                else:
                    status, payload = 404, b'{"error":"Unknown endpoint or method"}'
            except (TimeoutError, ValueError, OSError, serial.SerialException) as exc:
                status, payload = 503, json.dumps({"error": str(exc)}).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, fmt, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", args.http_port), Handler)
    print("ESP32-S3 USB dashboard: http://127.0.0.1:%d" % args.http_port, flush=True)
    try:
        state = link.request("STATE", timeout=4.0)
        print("Connected: %s, samples=%s" % (state["runtime"], state["samples"]), flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        link.close()


if __name__ == "__main__":
    main()
