"""Deterministic transition benchmark for the 16-D INT8 latent engine."""
from latent_engine import Int8AssociativeLatentEngine


def run():
    engine = Int8AssociativeLatentEngine(state_alpha=0.0)
    stable = [(27.0, 55.0)] * 20
    rising = [(27.0 + 1.2 * n, 55.0) for n in range(1, 6)]
    rows = [engine.observe(t, h) for t, h in stable + rising]
    transition = rows[-5:]
    # This workload isolates state carry-over: the first step should remain a
    # rising event, but once input is steady, retrieval should be hot rather
    # than a stale trajectory label.  The gate is compared against the exact
    # same 16-D, alpha=0.5 engine and fixed anchors.
    step = [(27.0, 55.0)] * 10 + [(36.0, 55.0)] * 5
    baseline = Int8AssociativeLatentEngine(state_alpha=0.5)
    gated = Int8AssociativeLatentEngine(state_alpha=0.5,
                                        trajectory_gate=True)
    baseline_rows = [baseline.observe(t, h) for t, h in step]
    gated_rows = [gated.observe(t, h) for t, h in step]
    step_start = 10

    def first_hot_latency(rows):
        for offset, row in enumerate(rows[step_start:]):
            if row["label"] == "hot":
                return offset
        return len(rows) - step_start

    # A sustained ramp followed by a reversal must retrieve the explicit
    # falling advisory rather than retain positive trajectory evidence.
    reversal = ([(27.0, 55.0)] * 5 +
                [(28.2, 55.0), (29.4, 55.0), (30.6, 55.0), (31.8, 55.0),
                 (30.6, 55.0), (29.4, 55.0), (28.2, 55.0), (27.0, 55.0)])
    reversal_baseline = Int8AssociativeLatentEngine(state_alpha=0.5)
    reversal_gated = Int8AssociativeLatentEngine(state_alpha=0.5,
                                                  trajectory_gate=True)
    reversal_baseline_rows = [reversal_baseline.observe(t, h) for t, h in reversal]
    reversal_gated_rows = [reversal_gated.observe(t, h) for t, h in reversal]
    reversal_start = 9

    return {"stable_rising_false_positives": sum(r["label"] == "rising" for r in rows[:20]),
            "transition_rising_hits": sum(r["label"] == "rising" for r in transition),
            "transition_frames": len(transition),
            "max_acceleration_temperature": max(r.get("acceleration_temperature", 0) for r in transition),
            "baseline_step_hot_latency_frames": first_hot_latency(baseline_rows),
            "gated_step_hot_latency_frames": first_hot_latency(gated_rows),
            "gated_stable_false_rising": sum(r["label"] == "rising" for r in gated_rows[:step_start]),
            "baseline_reversal_stale_rising_frames": sum(
                r["label"] == "rising" for r in reversal_baseline_rows[reversal_start:]),
            "gated_reversal_stale_rising_frames": sum(
                r["label"] == "rising" for r in reversal_gated_rows[reversal_start:]),
            "baseline_reversal_first_label": reversal_baseline_rows[
                reversal_start]["label"]}


if __name__ == "__main__":
    print(run())
