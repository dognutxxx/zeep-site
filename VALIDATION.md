# Evidence record — 2026-09-05, extended 2026-09-07

**Completed software checks and scoped physical ESP32-S3 execution.**

| Scope | Evidence | Result |
|---|---|---|
| Core algorithms, failure cases, integration, real host HTTP, firmware HTTP with hardware stubs | `python -m unittest discover -s examples/iot_esp32s3 -p "test_*.py" -v` | 28 tests passed |
| Browser script parsing/state updates | `node examples/iot_esp32s3/test_ui.js` | 7 assertions passed with DOM stubs; not visual QA |
| MicroPython syntax/bytecode compilation | `mpy-cross` v1.27.0, package `mpy-cross==1.27.0.post2` | config/core/scenarios/lab/main/device_check all compiled |
| Reproducible evaluation | `python examples/iot_esp32s3/benchmark.py` | 25 streaming trials, 10,000 raw rows, 315 pattern windows |
| Continuous export against running host server | `collect.py --url http://127.0.0.1:8765 --seconds 2 ...` | 145 rows including initial history window, no missing IDs after first window |
| Result provenance | SHA256 of core.py/scenarios.py/benchmark.py against synthetic.json | Exact match |
| MCU identity and runtime | esptool 5.4 + MicroPython `os.uname()` | ESP32-S3 rev 0.2, 16 MB flash, 8 MB Octal PSRAM; MicroPython 1.27.0 |
| On-device algorithm assertions | `mpremote connect COM4 resume run device_check.py` | Passed anomaly, three known patterns, unknown rejection, and EventGate bound |
| On-device timing | 2,000 `Lab.step` calls using generated signal, no capture/network/UI | p99 692 µs (tail support 21), max 5,140 µs |
| On-device pattern timing | one 32-value double-pattern classification | 5,262 µs; label `double` |
| Device filesystem provenance | `mpremote fs sha256sum` over six deployed files | Exact remote hashes recorded; local comparison required after any edit |
| Boot network state | AP queried through MicroPython after installing `main.py` | active, SSID `Modelless-Lab`, `192.168.4.1` |
| USB Serial dashboard | `usb_bridge.py` on COM4; host HTTP state and `gesture=double` control round trip | `on_device=true`, sample counter advanced, label `double` |
| DHT11 sensor integration | DHT11 on GPIO4; `/api/state` through USB dashboard | 31 °C, 66 %RH; source `dht11`, no runtime error, 10-sample baseline ready |
| Time-series persistence | USB bridge POSTs each new sample to local InfluxDB 2.7 in Docker | query returned live `temperature_c=23` from measurement `iot_reading` |
| Grafana dashboard | provisioned local Grafana 11.6 viewer dashboard | HTTP 200; five panels: temperature/humidity, score, latest values, and telemetry/error |
| Repo document checks | Each of the 10 CHECKS from `scripts/docs_gate.sh` invoked with Python on Windows | 9 pass; cfg-gated floor check fails on Windows path separators |
| Whitespace | `git diff --check` | Passed for tracked edits |

Host: Windows, CPython 3.12.10, Node 24.15.0. Board: ESP32-S3 QFN56 revision
0.2 at COM4 through FTDI, MAC suffix recorded in the local esptool log; 16 MB
flash, 8 MB embedded PSRAM, 240 MHz capability. Firmware:
`ESP32_GENERIC_S3-SPIRAM_OCT-20251209-v1.27.0.bin`, SHA256
`F5C3E76E4AD4F9829EBDB22169C204122A7243D8C890A1A25A4A5E22EC050336`;
esptool validated its image checksum and post-write data hash. Firmware HTTP
unit tests use stubs; the real HTTP integration test executes the CPython
rehearsal server. The on-device check executes actual MicroPython algorithms.

The board previously ran a custom `CSI & Light System` firmware. The user
explicitly authorised deletion after being told a full backup had not succeeded.
A 64 KiB ROM-loader prefix backup was retained under ignored `output/iot_tools`;
it is not a restorable full backup. Flash erase and replacement are irreversible
without the original build or a complete image.

The document-check failure names the same five existing Rust test targets once
with Windows `\` separators and once with pinned `/` separators. They were not
modified by this experiment. A separate first-attempt encoding failure in
`skill_repo_set_gate.py` passed when re-run as `python -X utf8 ...`. No whole-repo
green is claimed and no unrelated gate/allowlist was modified. Rust source and
Cargo manifests were not changed; no Rust build or full macOS gate was run.

## Synthetic observations, not hardware results

Source data and per-trial results: [synthetic.json](results/synthetic.json),
[synthetic_trace.csv](results/synthetic_trace.csv). These fixtures deliberately
control the signal family and are not independent real-world sensor datasets.

- All 25 EventGate trials stayed within ε=0.04; measured maximum sampled error
  was **0.03879132154193732** on CPython's floating-point path.
- Logical-message reduction ranged **93.25–95.00%** across these smooth fixtures.
  This is not measured Wi-Fi traffic or energy reduction. The every-sample arm
  has zero reconstruction error by construction. The periodic comparator uses
  exactly the same message budget, scheduled offline.
- Aligned pattern fixtures: **45/45 known** classified correctly and **60/60
  unknown** rejected. Noisy fixtures used here also passed those counts.
- Phase-shifted fixtures expose failure: **0/45 known** classified correctly;
  the classifier rejected them. Its alignment assumption is material.
- Example seed 101: drift recall **0.7855** for frozen MAD and **0.6766** for the
  fixed absolute threshold; normal controls had no false alarms. Threshold
  operating points differ, so this is not a general superiority claim.
- Tests also demonstrate failure under majority-contaminated calibration and
  packet loss. Neither is silently treated as covered by the ideal guarantee.

No model training dataset was used. That fact does not make a hand-designed
template family independent of the synthetic test family; use the real trials
in [README.md](README.md) before making external validity claims.

## On-device result and remaining checks

### Modelless latent runtime extension — measured 2026-09-07

The implemented path is `DHT11 → analytic feature encoder → normalized latent
vector → EMA latent state → five fixed prototypes → cosine retrieval + sigmoid
confidence → advisory output`. It uses no trained weights and makes no random-
projection or distance-preservation claim. Raw DHT thresholds remain authoritative
for physical outputs; latent retrieval is advisory.

The dimension sweep used a deterministic, balanced synthetic operating-regime
dataset. Accuracy is therefore synthetic-dataset accuracy, even in the rows whose
inference executed physically on the MCU. Latency and throughput in the device
rows are real single-board measurements of the latent inference path, excluding
DHT I/O, networking, UI and actuator latency.

| Runtime / dimension | Accuracy | p50 / p95 / p99 (µs) | Throughput (inference/s) | Numeric payload | GC heap delta |
|---|---:|---:|---:|---:|---:|
| CPython simulation / 4D | 96.4% | — / — / 10 | 145,064 | 128 B | host-only |
| ESP32-S3 / 4D | **96.5%** | 834 / 956 / 2,218 | **1,122.2** | **128 B** | 1,040 B |
| ESP32-S3 / 8D | 94.0% | 1,175 / 2,516 / 2,618 | 782.4 | 256 B | 1,472 B |
| ESP32-S3 / 16D | 94.0% | 2,644 / 4,144 / 4,804 | 349.3 | 512 B | 2,368 B |
| ESP32-S3 / 32D | 91.0% | 5,567 / 7,890 / 7,943 | 168.2 | 1,024 B | 4,160 B |

The predeclared selection rule was accuracy at least 90%, then lowest p99, then
smallest payload; it selected 4D. Each device accuracy row used 200 cases (40 per
class), and each timing row used 1,000 inference calls. The 4D per-class accuracy
was comfortable 87.5%, humid 100%, hot 100%, hot+humid 100%, and rising 95%.
This exposes the weaker comfortable boundary rather than hiding it in the aggregate.

Flash/file-system observations were 14,680,064 B total and 14,520,320 B free;
`latent_engine.py` occupied 9,199 B and the benchmark 8,736 B as source files.
ESP-IDF heap-region inspection confirmed an 8,388,608 B external-SPIRAM region
and approximately 345,675 B of internal data-capable regions at observation time.
MicroPython allocates from its managed GC arena, so the per-engine GC deltas above
cannot honestly be split into SRAM versus PSRAM. Zero change in ESP-IDF region
snapshots around one allocation is not a zero-allocation claim.

Energy remains `not_measured_no_external_power_meter`. CPU time, heap usage and
message count are not energy proxies. A defensible next experiment needs an
external current/power instrument, fixed radio/UI/sampling conditions, joules per
inference and at least ten repeated runs.

The repository now includes a radio-off 60-second idle/latent workload pair plus
a host CSV trapezoidal integrator, but this is measurement infrastructure, not an
energy result. The MCU scripts were copied to the board; a full 60-second external-
meter execution remains intentionally unclaimed until a logger is attached. See
[ENERGY_PROTOCOL.md](ENERGY_PROTOCOL.md).

After deployment, the on-device assertion suite passed and its latest separate 2,000-call
`Lab.step` synthetic check measured p99 930 µs (max 6,380 µs); that number is not
the dimension-sweep latency because the timed scopes differ. A reset followed by
live serial reads completed the real sensor path: DHT11 GPIO4 reported 28.0 °C,
55.0 %RH and the 4D latent engine retrieved `comfortable` repeatedly. This is
hardware integration evidence, not a DHT calibration or field-accuracy study.
SHA256 comparison after upload matched local and board copies for the four
production latent/snapshot integration files (`latent_engine.py`,
`latent_snapshot.py`, `config.py`, `main.py`). The scoped host suite passed 43 Python tests,
Python syntax compilation, and 10 DOM-stub UI state assertions; no visual browser
QA or whole-repository green is claimed.
Machine-readable sweep evidence is in
[device_latent_2026-09-07.json](results/device_latent_2026-09-07.json).

An on-device packed-`array('f')` storage candidate was deliberately **not**
promoted. It retained 4D accuracy (96.5%) and reduced the measured GC delta
(1,040 B to 672 B), but p99 regressed from 2,218 to 3,223 µs and throughput from
1,122 to 926 inference/s. N16R8 has ample PSRAM for this bounded runtime, so the
latency/throughput regression loses the stated selection rule. The rejected arm is
preserved as [device_latent_f32_candidate_2026-09-07.json](results/device_latent_f32_candidate_2026-09-07.json).

### Explicit freeze/thaw flash arm — measured 2026-09-07

The runtime now has an opt-in two-slot state envelope. `latent_freeze` writes
only the inactive slot; on boot, thaw accepts the highest valid generation. A
deliberately corrupted newest slot was rejected on the physical ESP32-S3 and
the older generation restored. The envelope stores the latent state, previous
sensor values and EMA coefficient, but not anchors: anchors are deterministic
source-defined schema 1. This makes the action a state freeze/thaw, not a
trained-memory update.

| Evidence scope | Result |
|---|---|
| Physical corruption-recovery check | 100-byte snapshot; SHA-256 mismatch rejected; generation 0 recovered |
| Physical explicit freeze writes | 2 samples: 18,578 µs and 15,228 µs |
| Physical thaw reads | 20 samples; p50 10,303 µs, p95 10,701 µs, p99 10,828 µs |
| Boot integration | USB `latent_freeze` succeeded; after reset, state API showed `Snapshot = restored` before first DHT sample |
| Energy | `not_measured_no_external_power_meter` |

The persisted source is deliberately SHA-256, not BLAKE3: this MicroPython 1.27
build exposes SHA-256 but not BLAKE3. It is therefore an educational MCU envelope,
not a claim of BLAKE3 parity with the Rust freeze/thaw contract. Two slots preserve
one known-good state under a torn/corrupt write, but this measurement does not prove
flash endurance or power-cut atomicity across a large population. The 35,840-byte
GC delta reported by the two-write benchmark is transient benchmark allocation, not
the 100-byte on-flash envelope size. Full record:
[device_latent_snapshot_2026-09-07.json](results/device_latent_snapshot_2026-09-07.json).

### Live DHT11 sensor-to-decision arm — measured 2026-09-07

Ten distinct physical DHT11 readings were collected from the running board through
USB state frames. This is a board timing measurement; USB was only the observer.
The reported pipeline begins immediately before `dht.measure()` and ends after
`Lab.step` plus raw-threshold control. It excludes USB request/serialization,
Wi-Fi/UI, actuator switching delay and energy.

| Stage | p50 | p95 | p99 |
|---|---:|---:|---:|
| DHT11 read | 272.020 ms | 272.048 ms | 272.048 ms |
| `Lab.step` + latent/decision | 2.275 ms | 7.553 ms | 7.553 ms |
| Sensor-to-decision pipeline | 274.467 ms | 279.731 ms | 279.731 ms |

The sensor protocol, not the latent engine, dominates this live pipeline. The
single 7.553-ms inference tail is retained rather than averaged away. This does
not supersede the synthetic-input latent-only dimension sweep; it answers a wider
timing scope. DHT readings were 28.0 °C and 51–52% RH in this run, so it is not
a temperature/humidity accuracy or calibration study. Evidence:
[device_dht_pipeline_2026-09-07.json](results/device_dht_pipeline_2026-09-07.json).

### SRAM / PSRAM allocator arm — measured 2026-09-07

`esp32.idf_heap_info(HEAP_DATA)` on the physical SPIRAM firmware reported
8,388,608 B total / 8,320,372 B free in the >=1 MiB region used as the PSRAM
measurement bucket, and 345,675 B total / 224,383 B free across the remaining
internal-data regions. A fresh engine construction had these MicroPython GC
allocation deltas:

| Dimension | Numeric payload model | GC allocation delta |
|---:|---:|---:|
| 4D | 128 B | 2,816 B |
| 8D | 256 B | 3,904 B |
| 16D | 512 B | 17,840 B |
| 32D | 1,024 B | 45,632 B |

The heap-region deltas were zero after these constructions because MicroPython
serves object allocations from its managed GC arena. Addressable bytearray probes
of matching numeric-payload sizes were placed at `0x3c193a40` through
`0x3c19f680`, but those are probes—not addresses of the engine's Python list
internals. MicroPython exposes no per-object SRAM/PSRAM capability query, so this
record explicitly does **not** split an engine's bytes between SRAM and PSRAM.
The script instead records the physical allocator state and the honest limitation:
[device_memory_tier_2026-09-07.json](results/device_memory_tier_2026-09-07.json).

The machine-readable board record is
[device_COM4_2026-09-05.json](results/device_COM4_2026-09-05.json). The device
check produced this result before `main.py` was installed:

```json
{"assertions":"passed","updates":2000,"update_p99_us":692,"tail_support":21,"update_max_us":5140,"one_capture_classify_us":5262,"one_capture_label":"double","heap_before_bytes":8303376,"heap_after_bytes":8158880}
```

Timing is a single-board observation, not a population estimate. It includes
MicroPython allocation/GC, excludes sensor I/O, active pattern capture,
HTTP/Wi-Fi/UI and energy. Heap values bracket different live objects and are not
an allocation-free proof. The 50 ms sampling target has wide headroom in this
narrow check, but only a longer run with the full dashboard can establish
sustained deadline behavior.

The initial algorithm assertions used generated signals. A DHT11 was then wired
to GPIO4 and returned 31 °C / 66 %RH through the on-device API. This is one
live reading, not an accuracy or calibration study. The phone can open the board-hosted page over `Modelless-Lab`. The
Windows host has no Wi-Fi adapter, so a USB Serial bridge was installed and its
HTTP/API round trip was verified. Automated computer-use had no browser
available, so the actual desktop visual layout, ADC behavior, and a 30-minute
run remain unverified.

Before presenting as a working hardware result:

1. Verify the webpage and all three controls from a phone, then reload after
   leaving the UI closed and confirm the sample counter progressed.
2. Verify selected physical ADC pin/normalization if using a sensor.
3. Record raw participant trials and a 30-minute run with
   timing/overruns/memory observations.
4. Inspect the UI on the actual conference display. Keep hardware numbers separate from
   this report; do not overwrite synthetic evidence with unlabeled real data.

The delivered implementation is an opt-in educational kit. It is not a new
promoted production primitive, a novel-algorithm claim, or a completed study.
