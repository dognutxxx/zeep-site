# Responsiveness verification — 2026-09-12

ESP32-S3 revision 0.2, COM4/FTDI, MicroPython 1.27.0 Octal-SPIRAM.
Measured CPU frequency was already 240 MHz. Sensor cadence remains 2 s;
relay thresholds, latent dimension, semantic anchors and snapshot format remain unchanged.

| Measurement | Before | After | Scope |
|---|---:|---:|---|
| Median serial state RTT | 187 ms | 157 ms | 40 requests per run, shortly after board reset |
| Maximum observed serial RTT | 438 ms | 344 ms | Same short probe; not a tail percentile |
| Median serial frame bytes | 1908.5 | 1636 | Growing startup history; compact JSON |
| Sampling overruns in partial-line probe | 1 | 0 | Send an unfinished command, wait 3.2 s, then finish |
| Median `Lab.step` | 3272 us | 2809 us | 1000 deterministic synthetic sensor inputs on physical MCU |
| `Lab.step` p99 | 3744 us | 3542 us | Nearest-rank index 989 of 1000 sorted observations |
| Maximum observed `Lab.step` | 12386 us | 10416 us | Includes interpreter/GC jitter |

The compute measurement hashes every decision, latent state, anomaly,
telemetry result and forecast. Before and after hashes match:
`4e6aa991833c6df3e3514eb09029c58dc5bdd4f97213e31512e9aecb20c23e75`.
This is a same-runtime equivalence check on the measured input stream, not
a claim of exhaustive equivalence for all possible inputs.

Changes:

- Serial input is polled one available character at a time, capped at 64
  characters per scheduler turn and 512 characters per command. Partial
  commands expire after 1 s and discard through the next newline. A missing
  newline no longer blocks the sensor task. Complete protocol commands retain
  their meaning; fragmented commands completing inside 1 s are supported.
- State JSON uses compact separators; all fields and history are preserved.
- INT8 projection rows 8..13 have only three distinct coefficient patterns.
  Compute these three integer sums once instead of 48 repeated coefficient
  calculations. Quantisation, shifts, saturation and output shape are unchanged.
- Startup waits up to 20 s for a live board state and reports a bridge process
  exit immediately. Its process cleanup matches this project's absolute bridge
  path instead of every script with the same filename.

Verification: 63 selected host tests passed, including 2000 deterministic
projection comparisons against the original formula and fragmented/oversized/
expired serial-command recovery. `device_check.py` also passed its on-device
algorithm assertions and executed 2000 synthetic updates. Host tests stub the
hardware and do not establish physical I/O timing.

Reproduce (stop this project's bridge before using COM4):

```powershell
python -m unittest test_firmware test_core test_lab test_latent_engine test_latent_snapshot test_rest_monitor test_event_transport test_telegram_cursor -q
python -m mpremote connect COM4 run benchmark_runtime.py
python benchmark_serial.py repeat --assert
.\start_system.ps1
```

An active application may need interruption into MicroPython REPL before
`mpremote run`. The serial benchmark resets the board itself. The original
board sources were saved locally in `run/main.before_opt.py`,
`run/config.before_opt.py` and `run/latent_engine.before_opt.py`.

The stock DHT read still takes about 272 ms; the full live sampling pipeline
still takes about 275 ms. These changes improve communication and calculation,
not the DHT hardware sampling frequency. The short startup serial test has
not measured a mature 120-row history or multiple concurrent clients, and
does not establish long-duration stability or maximum achievable performance.
