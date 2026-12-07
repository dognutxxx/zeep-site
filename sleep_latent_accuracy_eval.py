"""Stress accuracy of sleep_latent.py (the 5-site ZEEP pod latent) beyond the demo.

The pod simulator draws vitals from POD_PROFILES, which are also the anchors, with
tiny jitter, so the live dashboards agree with the anchors almost by construction.
This script widens the noise to plausible night-to-night variability and asks:
does the latent still recover the state that generated the reading?

Truth = the generating profile. Not field accuracy.

The sleep stage is an input (the `awake` axis), and each profile's stage is part of
what defines it, so copying the true stage into the reading leaks the answer. Each
run is reported under three stage modes; the HEADLINE is "blank":
    blank     - no stage in the reading (awake axis = asleep)      <- headline
    perturbed - the wearable's stage is wrong STAGE_ERROR of the time (assumption)
    true      - the generating profile's stage (upper bound, leaks the label)
Run:
    python sleep_latent_accuracy_eval.py [--json out.json]
"""

import json
import math
import random
import sys

import sleep_latent as sl

STATES = tuple(sl.ANCHOR_PROFILES)
STAGE_MODES = ("blank", "perturbed", "true")   # first = headline
STAGES = ("Wake", "N1", "N2", "N3", "REM")
# Assumed wearable staging error: consumer devices agree with PSG on roughly 2/3 of 30-s epochs.
# A wrong stage is drawn uniformly from the other four. Not measured on this pod.
STAGE_ERROR = 0.35

# Per-field 1-sigma at each noise level. "demo" mirrors sleep_pod_server's jitter.
NOISE = {
    "demo":   dict(bpm=1.2, spo2=0.0, resp=0.0, snore=0.7, temp_c=0.06, humidity_rh=0.0, co2_ppm=7, light_rel=0.0),
    "mild":   dict(bpm=3.0, spo2=0.5, resp=1.0, snore=2.0, temp_c=0.3, humidity_rh=2.0, co2_ppm=40, light_rel=0.2),
    "real":   dict(bpm=6.0, spo2=1.0, resp=2.0, snore=4.0, temp_c=0.7, humidity_rh=4.0, co2_ppm=100, light_rel=0.5),
    "wide":   dict(bpm=9.0, spo2=1.5, resp=3.0, snore=6.0, temp_c=1.0, humidity_rh=6.0, co2_ppm=150, light_rel=0.8),
}


def wilson(k, n, z=1.96):
    if n == 0:
        return (None, None)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (round(c - h, 4), round(c + h, 4))


def sample(state, sig, rng, stage_mode="blank"):
    p = dict(sl.ANCHOR_PROFILES[state])
    if stage_mode == "blank":
        p.pop("stage_code")
    elif stage_mode == "perturbed" and rng.random() < STAGE_ERROR:
        p["stage_code"] = rng.choice([x for x in STAGES if x != p["stage_code"]])
    for k in ("bpm", "resp", "snore", "temp_c", "humidity_rh", "co2_ppm"):
        p[k] = p[k] + rng.gauss(0, sig[k])
    p["spo2"] = min(100.0, p["spo2"] + rng.gauss(0, sig["spo2"]))
    p["light_lux"] = max(0.0, p["light_lux"] * math.exp(rng.gauss(0, sig["light_rel"])))
    if sig["bpm"] > 2 and p["apnea_events"]:
        p["apnea_events"] = max(0, round(p["apnea_events"] + rng.gauss(0, 1.5)))
    return p


def raw_nearest(p):
    """No-latent baseline: nearest profile on z-scored raw fields (same scales as the encoder)."""
    scale = dict(bpm=15, spo2=3, resp=4, snore=10, temp_c=2, humidity_rh=10, co2_ppm=300, apnea_events=3)
    best, lab = None, None
    for s, a in sl.ANCHOR_PROFILES.items():
        d = sum(((p[k] - a[k]) / v) ** 2 for k, v in scale.items())
        d += (math.log10(p["light_lux"] + 1) - math.log10(a["light_lux"] + 1)) ** 2
        d += (sl.AWAKE_BY_STAGE.get(p.get("stage_code"), 0) - sl.AWAKE_BY_STAGE.get(a["stage_code"], 0)) ** 2
        if best is None or d < best:
            best, lab = d, s
    return lab


def score(pairs):
    n = len(pairs)
    k = sum(e == g for e, g, _n in pairs)
    near_k = sum(e == nn for e, _g, nn in pairs)
    abst = sum(g in ("ambiguous", "unknown") for _e, g, _n in pairs)
    per, conf = {}, {}
    for e, g, _n in pairs:
        a = per.setdefault(e, [0, 0, 0])
        a[1] += 1
        a[0] += e == g
        a[2] += g in ("ambiguous", "unknown")
        if e != g:
            conf[e + "->" + g] = conf.get(e + "->" + g, 0) + 1
    return {"n": n, "accuracy": round(k / n, 4), "ci95": wilson(k, n),
            "nearest_accuracy": round(near_k / n, 4),
            "abstain_rate": round(abst / n, 4),
            "wrong_confident_rate": round((n - k - abst) / n, 4),
            "per_class": {c: {"acc": round(v[0] / v[1], 3), "abstain": round(v[2] / v[1], 3)} for c, v in per.items()},
            "top_errors": sorted(((v, key) for key, v in conf.items()), reverse=True)[:6]}


def single_shot(level, n_per, rng, stage_mode):
    sig = NOISE[level]
    pairs, base = [], []
    for s in STATES:
        for _ in range(n_per):
            p = sample(s, sig, rng, stage_mode)
            out = sl.SleepLatentEngine().observe(p, 1.0)
            pairs.append((s, out["label"], out["nearest_label"]))
            b = raw_nearest(p)
            base.append((s, b, b))
    return score(pairs), score(base)


def stream(level, rng, stage_mode, nights=40, dwell=(300, 1200)):
    """Per-second readings; state switches every few minutes, as a night would."""
    sig = NOISE[level]
    pairs, settled = [], []
    for _ in range(nights):
        eng = sl.SleepLatentEngine()
        for _seg in range(6):
            s = rng.choice(STATES)
            secs = rng.randint(*dwell)
            for t in range(secs):
                out = eng.observe(sample(s, sig, rng, stage_mode), 1.0)
                pairs.append((s, out["label"], out["nearest_label"]))
                if t >= 90:  # 3 x STATE_TAU_S after the switch
                    settled.append((s, out["label"], out["nearest_label"]))
    return score(pairs), score(settled)


def run(stage_modes=STAGE_MODES, levels=tuple(NOISE), n_per=400, nights=40, seed=20261207):
    rep = {"truth": "generating POD_PROFILE; agreement under synthetic noise, not field accuracy",
           "headline_stage_mode": stage_modes[0], "stage_error_assumed": STAGE_ERROR,
           "noise_sigma": NOISE, "by_stage_mode": {}}
    for mode in stage_modes:
        rng = random.Random(seed)   # same noise draws per mode, so modes differ only by the stage
        blk = rep["by_stage_mode"][mode] = {"single_shot": {}, "stream": {}}
        for lvl in levels:
            lat, base = single_shot(lvl, n_per, rng, mode)
            blk["single_shot"][lvl] = {"latent": lat, "raw_nearest_baseline": base}
            all_t, settled = stream(lvl, rng, mode, nights=nights)
            blk["stream"][lvl] = {"all_ticks": all_t, "settled_ticks": settled}
    return rep


def main():
    rep = run()
    if "--json" in sys.argv:
        with open(sys.argv[sys.argv.index("--json") + 1], "w") as f:
            json.dump(rep, f, indent=1)
    for mode, blk in rep["by_stage_mode"].items():
        for sec in ("single_shot", "stream"):
            for lvl, b in blk[sec].items():
                print("\n== stage=%s / %s / %s" % (mode, sec, lvl))
                for name, s in b.items():
                    pc = " ".join("%s=%.2f" % (c[:8], v["acc"]) for c, v in s["per_class"].items())
                    print("%-22s acc=%.3f ci=%s nearest=%.3f abst=%.3f wrong=%.3f" % (
                        name, s["accuracy"], s["ci95"], s["nearest_accuracy"], s["abstain_rate"],
                        s["wrong_confident_rate"]))
                    print("%22s %s" % ("", pc))
                    print("%22s errs=%s" % ("", s["top_errors"][:4]))
    print("\n== SUMMARY (headline = stage %s; truth = generating profile, synthetic noise)" % rep["headline_stage_mode"])
    print("%-10s %-6s %-22s %-10s %-10s %-10s" % ("stage", "noise", "single-shot acc [95%CI]", "raw-base", "wrong", "stream-set"))
    for mode, blk in rep["by_stage_mode"].items():
        for lvl in blk["single_shot"]:
            lat = blk["single_shot"][lvl]["latent"]
            print("%-10s %-6s %.3f [%.3f,%.3f]    %-10.3f %-10.3f %-10.3f" % (
                mode, lvl, lat["accuracy"], lat["ci95"][0], lat["ci95"][1],
                blk["single_shot"][lvl]["raw_nearest_baseline"]["accuracy"], lat["wrong_confident_rate"],
                blk["stream"][lvl]["settled_ticks"]["accuracy"]))


if __name__ == "__main__":
    main()
