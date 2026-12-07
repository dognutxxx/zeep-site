# External-energy measurement protocol

Status: protocol and workloads are ready; **no energy result exists** until an
external voltage/current meter records data.

Use an INA219/INA226 logger, Joulescope, Nordic PPK2, or USB power meter that can
export timestamped samples. Place it in the board's supply path, not only on a
logic/GPIO rail. Record `elapsed_s,voltage_v,current_a` at the instrument's native
rate. Do not infer joules from CPU time, heap, telemetry-message count, or USB data.

For each paired trial, keep the board, supply voltage, firmware hash, CPU setting,
ambient conditions and the radio state fixed. `energy_workload.py` disables both
radios and prints start/end markers. Capture ten pairs in alternating order:

```powershell
# Meter starts recording before each MCU command.
python -m mpremote connect COM4 run energy_idle_workload.py
python -m mpremote connect COM4 run energy_workload.py
```

`mpremote run` passes no script arguments, so both committed workload files use
a fixed 60-second duration. Do not replace these with an interactive/raw-REPL
command while `main.py` owns the serial loop.

Copy the reported `iterations` from the latent end marker. Export each logger
capture as CSV, then integrate it without silently treating an energy proxy as a
measurement:

```powershell
python energy_analyze.py --workload latent_01.csv --idle idle_01.csv --iterations <N> --out results/energy_01.json
```

Report all ten raw pairs, median and p95 of workload and incremental joules per
inference, meter model/range/sample rate, supply voltage, duration mismatch, and
any negative incremental result. A negative incremental result is measurement noise
or an invalid baseline—not evidence that computation creates energy.
