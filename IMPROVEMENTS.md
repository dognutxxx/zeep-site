# Modelless reliability work — 2026-09-12

Scope: all eight requested improvements in the educational MicroPython example.
Acceptance: rejection, raw control policy, guarded baseline, sensor quality,
elapsed-time trajectories, event transport, bounded hot-path storage, fault tests,
and sensorimotor fan feedback.

Substrate-first: searched rejection/novelty/margin, median/MAD/baseline,
heartbeat/event/stale in the local runtime and katgpt-core. Reuse FrozenMAD,
EventGate, existing encoders/memories and two-slot snapshots. Extend this existing
educational implementation under Issue 728; no new Rust primitive or dependency.
Only katgpt-rs is present in the derived local contract-repo set. The sibling
boundary scripts are unavailable, so no cross-workspace guard pass is claimed.
BOUNDARY.md permits upstream modelless work; this change adds no riir dependency.

## Implemented behaviour

| Request | Implementation and test scope |
|---|---|
| 1. Unknown / ambiguous | `Lab.step` gates retrieval using cosine <0.55 or INT8 negative squared distance <-24000. Margins <0.015 / <128 yield ambiguous. Both return observe; nearest_label is retained. These are engineering thresholds, not calibrated probabilities. Direct engine calls remain available for forced-retrieval experiments. |
| 2. Semantic / physical control | `VentilationPolicy` owns raw 34/36 C stages, 32 C recovery and stage-2 release below 35 C. Firmware applies it before inference. KARC is advisory. Manual control cannot disable required cooling. GPIO readback faults are exposed; they do not establish mechanical fan rotation. |
| 3. Calibration / drift | Reuses FrozenMAD for a bounded 32-consecutive-reading candidate. Eligibility requires healthy on-time data, comfortable label, confidence >=0.5, no anomaly/raw alarm, and rates <=0.1 C/s and <=0.5 %RH/s. Explicit baseline_commit permits <=2 C movement per commit, <=4 C total, and MAD scale <=1 C. The committed reference actually updates the anomaly detector. Hot startup cannot calibrate itself as normal. |
| 4. Quality | Missing/read failure, nonfinite/out-of-range rejection, late/missed samples, implausible jump, stale and stuck_suspected are exposed. Health/freshness/uncertainty coordinates accompany the latent vector; the semantic metric and anchor dimensions stay meaningful. A constant sensor after ten minutes is only suspected, since constant real readings are possible. |
| 5. Time | Firmware supplies monotonic timestamps with ticks_diff wrap handling. Rates use elapsed seconds; trajectory coordinates retain their documented nominal two-second anchor scale. Forecast regression uses actual elapsed seconds and a ten-second horizon. Reboot clears derivative history because monotonic clocks cannot be restored. |
| 6. Telemetry | Alarm entry/exit, stage and trajectory changes, semantic/unknown changes, faults and elapsed-time heartbeat produce events. A 16-event queue survives short polling gaps. Both bridges replay ordered batches, retry identical bytes/timestamps, commit cursors only after HTTP 204 and count actual body bytes, failed attempts, observed delay and sequence gaps. Events include bounded latent snapshots except heartbeat; no flash write occurs on a sensor tick. |
| 7. Hot path | 120 history rows are preallocated and reused as a ring; chronological copies are made at snapshot time. Sensor and engine decision buffers are reused. Other Python objects and event records still allocate: this is not a zero-allocation claim. INT8 projection reuse from the existing implementation is retained. |
| 8. Fault injection | Host tests cover unknown/ties, cadence changes, wrap/duplicate time, invalid inputs, stale/stuck/jump data, hot calibration, bounded drift, hysteresis, stuck GPIO readback, inference/heap failure before cooling, Wi-Fi/HTTP startup failure, torn snapshots, incompatible engine/calibration, queued event retry/gaps and bounded buffers. |
| 9. Sensorimotor fan feedback | `FanFeedbackMonitor` compares commanded level, GPIO readback, sensor quality and post-command temperature rate. It reports `relay_not_working`, `sensor_not_responding`, `fan_failed`, `fan_too_weak`, `external_heat`, `cooling_effective` or `evaluating`. Set `FAN_FEEDBACK_INSTALLED = False` until a physical fan is wired; it then reports `not_installed` rather than falsely diagnosing thermal response. The first two are direct evidence; the thermal classifications are bounded heuristics and remain advisory. |
| 10. Telegram actuator alerts | `SmartVentilationManager` sends deterministic Telegram alerts when fan-feedback state changes, including sensor failure, external heat and a `cooling_effective` recovery notice. Repeated samples with the same state are suppressed; the edge safety policy remains authoritative. |
| 11. Thermal recovery alert | Recovery is detected from the previous board safety level/fan state before syncing the new OFF state, so a real `>32 C -> <32 C` transition sends `normal_recovery` to Telegram. |

## Sensorimotor fan feedback

After the raw `VentilationPolicy` applies a fan command, firmware passes the
active-low GPIO readback and the next DHT11 sample into `FanFeedbackMonitor`.
The monitor keeps a bounded response window and compares the pre-command and
post-command temperature rates. This creates a closed loop:

`command -> electrical readback -> sensor response -> fault classification`

`relay_not_working` is reported when readback is below the commanded stage;
`sensor_not_responding` is reported for stale/read-failure/stuck/jump quality;
`fan_failed` means the relay reads correctly but temperature keeps rising;
`fan_too_weak` means cooling does not reverse the rate; and `external_heat`
means the rise accelerates while cooling is active. The last three are
evidence-based inferences, not proof of motor rotation. A tachometer, current
sensor or airflow sensor is required to distinguish a mechanically jammed fan
from a relay/load fault with certainty.

## N-gram transition layer

`ngram_runtime.py` adds a bounded trigram counter after quantization. A DHT
sample becomes an ASCII token such as `comfortable|on_time|S0`; raw floats never
become keys. The counter compares a transition before adding it, reports
`known`/`novel` and `sequence_surprise`, stores at most 64 context→token keys and
halves counts every 128 observations. This is a symbolic transition memory, not
a trained weight matrix or probability estimate.

The N-gram can emit `sequence_novelty` telemetry when a previously observed
context sees a new next state. Its output remains advisory. Raw temperature still
owns fan safety, and sensor-quality failure produces `uncertain` regardless of the
transition score. The N-gram state is included in the bounded latent snapshot and
is schema-checked on thaw.

The state API now includes `sequence` and `ngram`; event records carry the N-gram
summary under `ngram`. The bridge records `sequence_surprise` and
`sequence_transition` in event rows.

Snapshot envelope is now version 3 / anchor schema 4. It includes engine identity,
humidity reference, trajectory configuration and committed baseline under SHA-256.
Earlier schemas are rejected and left on disk; startup uses a fresh state. Two
slots still recover the previous valid snapshot after a truncated/corrupt newest
slot. Adaptive prototype experiments cannot be frozen because their mutated
anchors are not included. This remains an educational SHA-256 envelope, not the
Rust BLAKE3 production contract.

Read failure retains the last raw cooling command and marks semantic state
uncertain. A software reset still starts output pins off, as the original firmware
did; this is not a certified fail-safe controller. There is no physical fan-motion
sensor, so a mechanically jammed fan cannot be detected from GPIO readback.

The telemetry queue is bounded RAM, not durable storage. Long outages can exceed
16 events; the bridge reports sequence gaps. Cursor state is process-local and a
new bridge may replay the retained window. Byte counts cover HTTP request bodies,
not HTTP/TLS/Wi-Fi overhead. Delay excludes unobserved polling delay. No energy
saving follows from these counters without an external current measurement.

## Reproduce validation

From this directory:

```powershell
python -m unittest test_reliability test_core test_lab test_latent_engine test_latent_snapshot test_firmware test_event_transport test_rest_monitor test_telegram_cursor test_http test_energy_analyze -q
node test_ui.js
python -m py_compile main.py core.py lab.py latent_engine.py latent_snapshot.py runtime_policy.py ngram_runtime.py fan_feedback.py event_delivery.py usb_bridge.py unified_bridge.py reliability_benchmark.py
python reliability_benchmark.py --out results/reliability_host.json
python reliability_benchmark.py --live-url http://127.0.0.1:8765 --out results/reliability_live_replay_2026-09-12.json
```

Executed: **93 host tests passed**, Python syntax compilation passed, UI script
syntax and **10 DOM-stub assertions passed**. Explicit module selection avoids
the hardware/alert diagnostic scripts named `test_*.py`; discovery would execute
unrelated top-level I/O. The fault tests stub GPIO/network and do not send alerts.

The benchmark records input scope and source SHA-256 hashes. Its known fixtures
jitter four static anchors; unknown fixtures cover cold/dry readings outside the
prototype set. They test these engineering cases, not arbitrary field accuracy.
Buffer A/B compares allocating vs reused result dictionaries on the same new
engine, not the entire old firmware vs the new firmware.

## Use and deployment status

The new API state includes sensor_quality, safety, fan_feedback, baseline, telemetry_events,
event_session and event_overwrites. Bridge state additionally carries transport
counters after recording. Inspect these fields to distinguish uncertain data from
a thermal alarm.

After 32 eligible samples, POST `/api/control?op=baseline_commit` (or USB
`~MODELESS CONTROL op=baseline_commit`). It fails if the candidate is not eligible.
Then explicitly use `latent_freeze` to persist the baseline with the latent state.
Commit affects RAM only; freeze is the explicit flash operation.

The new firmware deployment must include
`runtime_policy.py` with the updated core/lab/latent/snapshot/main/config files,
`fan_feedback.py` and `event_delivery.py` alongside both updated host bridges.
Physical fan rotation still requires a tachometer/current/airflow sensor;
without one, `fan_failed` and `fan_too_weak` are thermal-response inferences.
