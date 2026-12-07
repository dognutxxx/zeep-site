"""Desktop rehearsal only: python simulator.py --port 8765 (no dependencies)."""

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lab import Lab, parse_target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    lab = Lab()
    lock = threading.Lock()
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            with lock:
                start = time.perf_counter_ns()
                lab.step()
                elapsed = (time.perf_counter_ns() - start) // 1000
                lab.last_inference_us = elapsed
                lab.max_inference_us = max(lab.max_inference_us, elapsed)
                if elapsed >= 50000:
                    lab.overruns += 1
            stop.wait(max(0.001, 0.05 - elapsed / 1000000.0))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.handle_request("GET")

        def do_POST(self):
            self.handle_request("POST")

        def handle_request(self, method):
            path, params = parse_target(self.path)
            content_type = "application/json"
            status = 200
            try:
                if path == "/" and method == "GET":
                    payload = Path(__file__).with_name("index.html").read_bytes()
                    content_type = "text/html; charset=utf-8"
                elif path == "/api/state" and method == "GET":
                    with lock:
                        state = lab.snapshot()
                        state.update({"runtime": "DESKTOP REHEARSAL / CPython",
                                      "on_device": False, "sample_ms": 50, "heap_free": None})
                        payload = json.dumps(state).encode()
                elif path == "/api/control" and method == "POST":
                    with lock:
                        lab.control(params)
                    payload = b'{"ok":true}'
                else:
                    status, payload = 404, b'{"error":"Unknown endpoint or method"}'
            except (ValueError, TypeError) as exc:
                status, payload = 400, json.dumps({"error": str(exc)}).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, fmt, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    worker = threading.Thread(target=sample, daemon=True)
    worker.start()
    print("Desktop rehearsal (NOT ESP32 evidence): http://127.0.0.1:%d" % args.port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        worker.join(timeout=2)


if __name__ == "__main__":
    main()
