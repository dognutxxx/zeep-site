"""Integrate external meter CSV captures; never substitutes CPU time for joules."""

import argparse
import csv
import json


def read_capture(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            rows.append((float(row["elapsed_s"]), float(row["voltage_v"]),
                         float(row["current_a"])))
    if len(rows) < 2:
        raise ValueError(path + " needs at least two samples")
    if any(right[0] <= left[0] for left, right in zip(rows, rows[1:])):
        raise ValueError(path + " elapsed_s must strictly increase")
    return rows


def integrate_joules(rows):
    joules = 0.0
    for left, right in zip(rows, rows[1:]):
        dt = right[0] - left[0]
        watts_left = left[1] * left[2]
        watts_right = right[1] * right[2]
        joules += dt * (watts_left + watts_right) / 2.0
    return joules, rows[-1][0] - rows[0][0]


def analyze(workload_csv, idle_csv, iterations):
    workload_j, workload_s = integrate_joules(read_capture(workload_csv))
    idle_j, idle_s = integrate_joules(read_capture(idle_csv))
    if iterations < 1:
        raise ValueError("iterations must be positive")
    if abs(workload_s - idle_s) > max(0.25, workload_s * 0.01):
        raise ValueError("workload and idle captures must have matching duration")
    # Normalise idle energy to the exact workload duration before subtraction.
    idle_scaled_j = idle_j * workload_s / idle_s
    return {"evidence": "external voltage/current meter CSV",
            "workload_duration_s": workload_s, "iterations": iterations,
            "workload_energy_j": workload_j, "idle_energy_j_scaled": idle_scaled_j,
            "incremental_latent_energy_j": workload_j - idle_scaled_j,
            "workload_joules_per_inference": workload_j / iterations,
            "incremental_joules_per_inference": (workload_j - idle_scaled_j) / iterations,
            "integration": "trapezoidal V*I over logger samples"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--workload", required=True,
                        help="CSV: elapsed_s,voltage_v,current_a for latent run")
    parser.add_argument("--idle", required=True,
                        help="same CSV schema for equally long idle run")
    parser.add_argument("--iterations", required=True, type=int)
    parser.add_argument("--out", default="results/device_energy_external_meter.json")
    args = parser.parse_args()
    result = analyze(args.workload, args.idle, args.iterations)
    with open(args.out, "w", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
    print(json.dumps(result))
