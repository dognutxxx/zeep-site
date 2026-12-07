"""Reset COM4 and probe firmware responsiveness; stop its host bridge first.

Usage: python benchmark_serial.py LABEL [--assert]
The partial-command probe must not stall sampling or produce an overrun.
These are short startup measurements, not steady-state full-history timings.
"""
import json
import statistics
import sys
import time

import serial


def state(port, send=True):
    start = time.monotonic()
    if send:
        port.write(b'~MODELESS STATE\n')
    deadline = start + 3
    while time.monotonic() < deadline:
        line = port.readline()
        if line.startswith(b'~MODELESS {'):
            data = json.loads(line[10:])
            if 'samples' in data:
                return data, (time.monotonic() - start) * 1000, len(line)
    raise RuntimeError('No state response')


with serial.Serial('COM4', 115200, timeout=2) as port:
    port.dtr = False
    port.rts = True
    time.sleep(.1)
    port.rts = False
    time.sleep(3)
    port.reset_input_buffer()
    before, _, _ = state(port)
    port.write(b'~MODELESS STA')
    time.sleep(3.2)
    port.write(b'TE\n')
    # A timed-out partial command may be discarded by the fixed firmware.
    time.sleep(.2)
    port.reset_input_buffer()
    after, _, _ = state(port)
    latencies, sizes, timings = [], [], {}
    for _ in range(40):
        data, elapsed, size = state(port)
        latencies.append(elapsed)
        sizes.append(size)
        timings[data['samples']] = data['last_pipeline_us']
        time.sleep(.1)
    report = dict(phase=sys.argv[1], partial_sample_progress=after['samples']-before['samples'],
                  requests=len(latencies), median_rtt_ms=statistics.median(latencies),
                  max_rtt_ms=max(latencies), median_frame_bytes=statistics.median(sizes),
                  distinct_samples=len(timings), median_pipeline_us=statistics.median(timings.values()),
                  overruns=data['overruns'], last_error=data['last_error'])
    print(json.dumps(report))
    if '--assert' in sys.argv:
        assert report['partial_sample_progress'] >= 1, report
        assert report['last_error'] is None, report
        assert report['overruns'] == 0, report
