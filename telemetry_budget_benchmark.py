"""Compare full-every-sample telemetry with the board's tiered EventGate path.

This is a deterministic host simulation. It measures Influx HTTP-body bytes,
not Wi-Fi/TLS overhead, energy, or field performance.
"""
import json
import math
from pathlib import Path

from event_delivery import EventDelivery
from lab import Lab


def event_from_lab(lab, timestamp_ms, sequence, reason):
    return {"sequence": sequence, "timestamp_ms": timestamp_ms,
            "sample": lab.tick, "logical_messages": lab.sent,
            "anomaly_score": lab.anomaly.get("score"), "max_error": lab.max_error,
            "reason": reason, "sensor": dict(lab.sensor),
            "label": lab.latent.get("label"), "action": lab.latent.get("action"),
            "alarm": lab.safety.alarm, "safety_level": lab.safety.level,
            "quality": lab.quality.status, "ngram": dict(lab.sequence),
            "fan_feedback": lab.fan_feedback.snapshot(),
            "latent_state": list(lab.latent_engine.state),
            "telemetry_tier": "detailed"}


def run_trace(name, temperatures):
    lab = Lab(dht_available=True, latent_mode="int8_associative", telemetry_heartbeat=30)
    baseline, selective = [], []
    timestamp_ms = 1_000_000
    for index, temperature in enumerate(temperatures, 1):
        lab.step(sensor={"temperature_c": temperature, "humidity_percent": 55.0},
                 timestamp_ms=timestamp_ms)
        baseline.append(event_from_lab(lab, timestamp_ms, index, "every_sample"))
        if lab.telemetry["send"]:
            selective.append(dict(lab.events[-1]))
        timestamp_ms += 2000
    full = EventDelivery.encode_events(baseline, timestamp_ns=1, tier_override="detailed")
    saved = EventDelivery.encode_events(selective, timestamp_ns=1)
    tiers = {tier: sum(event.get("telemetry_tier") == tier for event in selective)
             for tier in ("compact", "standard", "detailed")}
    return {"trace": name, "samples": len(baseline), "full_messages": len(baseline),
            "selective_messages": len(selective), "full_bytes": len(full),
            "selective_bytes": len(saved), "bytes_saved": len(full) - len(saved),
            "byte_reduction": 1 - len(saved) / len(full), "tiers": tiers,
            "scope": "deterministic HTTP-body bytes only; excludes Wi-Fi/TLS/energy"}


def svg(report, path):
    width, height, left, top, chart_w, chart_h = 920, 430, 100, 70, 720, 260
    max_bytes = max(max(row["full_bytes"], row["selective_bytes"]) for row in report)
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">' % (width, height, width, height),
             '<style>text{font-family:Arial,sans-serif;fill:#1f2937}.title{font-size:21px;font-weight:bold}.label{font-size:14px}.small{font-size:12px}.full{fill:#ef4444}.saved{fill:#22c55e}.axis{stroke:#64748b}</style>',
             '<rect width="100%%" height="100%%" fill="#f8fafc"/><text x="%d" y="32" class="title">Telemetry HTTP-body bytes: full every sample vs selective tiers</text>' % left,
             '<text x="%d" y="52" class="small">Deterministic host simulation; not an energy or Wi-Fi measurement</text>' % left,
             '<line x1="%d" y1="%d" x2="%d" y2="%d" class="axis"/><line x1="%d" y1="%d" x2="%d" y2="%d" class="axis"/>' % (left, top, left, top+chart_h, left, top+chart_h, left+chart_w, top+chart_h)]
    group = chart_w / len(report)
    for index, row in enumerate(report):
        x = left + index * group + 55
        full_h = chart_h * row["full_bytes"] / max_bytes
        saved_h = chart_h * row["selective_bytes"] / max_bytes
        parts.append('<rect class="full" x="%.1f" y="%.1f" width="48" height="%.1f"/>' % (x, top+chart_h-full_h, full_h))
        parts.append('<rect class="saved" x="%.1f" y="%.1f" width="48" height="%.1f"/>' % (x+56, top+chart_h-saved_h, saved_h))
        parts.append('<text x="%.1f" y="%.1f" class="small">%d B</text>' % (x, top+chart_h-full_h-7, row["full_bytes"]))
        parts.append('<text x="%.1f" y="%.1f" class="small">%d B</text>' % (x+56, top+chart_h-saved_h-7, row["selective_bytes"]))
        parts.append('<text x="%.1f" y="%.1f" class="label">%s: %.1f%% saved</text>' % (x-15, top+chart_h+28, row["trace"], row["byte_reduction"]*100))
        parts.append('<text x="%.1f" y="%.1f" class="small">%d → %d messages</text>' % (x-5, top+chart_h+48, row["full_messages"], row["selective_messages"]))
    parts.extend(['<rect x="%d" y="%d" width="14" height="14" class="full"/><text x="%d" y="%d" class="label">full detail / every sample</text>' % (left, 370, left+20, 382),
                  '<rect x="%d" y="%d" width="14" height="14" class="saved"/><text x="%d" y="%d" class="label">EventGate + compact/standard/detailed</text>' % (left+270, 370, left+290, 382), '</svg>'])
    path.write_text(''.join(parts), encoding="utf-8")


def main():
    report = [
        run_trace("stable", [27.0 + 0.01 * math.sin(index / 4) for index in range(120)]),
        run_trace("warming", [27.0 + index * 0.08 for index in range(120)]),
        run_trace("cooldown", [36.5 - index * 0.06 for index in range(120)]),
    ]
    root = Path(__file__).parent / "results"
    root.mkdir(exist_ok=True)
    (root / "telemetry_budget_comparison.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    svg(report, root / "telemetry_budget_comparison.svg")
    for row in report:
        print("%(trace)s: %(full_messages)d -> %(selective_messages)d messages, %(full_bytes)d -> %(selective_bytes)d bytes (%(byte_reduction).1f%% saved)" % {**row, "byte_reduction": row["byte_reduction"] * 100})


if __name__ == "__main__":
    main()
