"""Latent-to-latent (LTL) layer for the ZEEP sleep pod, modelless.

    pod vitals --encode once--> z_t (16-D)
        LTL #1  time    : s_t = keep * s_{t-1} + (1 - keep) * z_t   (EMA, dt-aware)
        LTL #2  memory  : nearest anchor latent (squared distance) -> label + advice
        LTL #3  wire    : s_t as 16 INT8 + SHA-256 (52 bytes); the receiver runs the
                          same retrieval on the latent and never needs the raw vitals

No trained weights, no cloud call. The encoder is a fixed formula: subtract a normal
sleeping reference, divide by a normal range, clamp to [-2, 2]. Anchors are the
POD_PROFILES presets of sleep_pod_server.py, encoded once.

Coordinates are clamped to [-3, 3].

ADVISORY ONLY. Safety stays on raw thresholds in sleep_pod_server.py (contact loss,
SpO2, apnea, CO2). This module never raises an alarm and never drives hardware.

PRIVACY. The first coordinates are interpretable and nearly invertible, so a latent
here is still health data. It is smaller and integrity-checked, not anonymous.

The reference values below are a first draft, not tuned on real sleep data.
"""

import hashlib
import math
import struct

DIM = 16
# +-3 (not 2): at +-2 an extreme pod (34 C, 90 %RH, 2500 ppm) saturated into the
# co2_stuffy anchor instead of reading as "unknown".
CLAMP = 3.0
WIRE_SCALE = 42  # float in [-3, 3] -> int8 in [-126, 126]
WIRE_BYTES = 4 + DIM + 32

# Coordinate names; the dashboard can show them as axes.
AXES = (
    "heart_rate", "o2_drop", "breathing_rate", "snore", "co2", "temperature",
    "humidity", "light", "apnea", "heart_rate_trend", "o2_drop_trend",
    "snore_trend", "snore_x_o2_drop", "co2_x_heat", "noise", "awake",
)

# Anchors: copied from sleep_pod_server.POD_PROFILES (test_sleep_latent.py asserts they
# still match). off_wrist_fault is not an anchor: lost contact is a quality gate.
ANCHOR_PROFILES = {
    "deep_sleep":     dict(bpm=56, spo2=98, resp=11.8, snore=34.5, temp_c=23.4, humidity_rh=55, co2_ppm=620, light_lux=0.8, apnea_events=0, stage_code="N3"),
    "light_sleep":    dict(bpm=63, spo2=98, resp=14.2, snore=38.5, temp_c=24.2, humidity_rh=58, co2_ppm=740, light_lux=1.2, apnea_events=0, stage_code="N2"),
    "zero_g_onset":   dict(bpm=67, spo2=99, resp=14.2, snore=38.5, temp_c=24.9, humidity_rh=60, co2_ppm=939, light_lux=1.3, apnea_events=0, stage_code="N1"),
    "co2_stuffy":     dict(bpm=70, spo2=96, resp=16.8, snore=41.0, temp_c=26.1, humidity_rh=65, co2_ppm=1165, light_lux=1.5, apnea_events=1, stage_code="N1"),
    "snore_distress": dict(bpm=79, spo2=93, resp=19.5, snore=64.5, temp_c=25.2, humidity_rh=61, co2_ppm=980, light_lux=1.4, apnea_events=6, stage_code="N1"),
    "boarding_wake":  dict(bpm=68, spo2=98, resp=16.2, snore=35.0, temp_c=23.8, humidity_rh=55, co2_ppm=640, light_lux=185.0, apnea_events=0, stage_code="Wake"),
    # Awake in the dark is close to zero_g_onset on vitals alone; the `awake` axis (sleep stage) is what separates them.
    "insomnia_awake": dict(bpm=74, spo2=98, resp=16.5, snore=33.0, temp_c=24.3, humidity_rh=56, co2_ppm=720, light_lux=1.0, apnea_events=0, stage_code="Wake"),
}

# Sleeper-centred advice per anchor (advisory; staff/pod logic decides what to do).
ANCHOR_ADVICE = {
    "deep_sleep": "keep_quiet",
    "light_sleep": "keep_quiet",
    "zero_g_onset": "hold_zero_g",
    "co2_stuffy": "fresh_air",
    "snore_distress": "raise_head_side_sleep",
    "boarding_wake": "wake_ready",
    # Shown on the dashboard only. Nothing reads it: spoken coaching (sleep_coach) is started by the server's own
    # awake timer (INSOMNIA_AWAKE_S on stage == "Wake"), not by this label.
    "insomnia_awake": "offer_wind_down",
}

# Engineering cut-offs in squared-distance units (not probabilities). Calibrated on
# the anchor geometry: the closest anchor pair (light_sleep / zero_g_onset) is 0.90
# apart, so a margin under 0.12 means "between two states". Anchor pairs span 0.9-34;
# > 4.0 from the nearest anchor is treated as a state none of them describes.
UNKNOWN_DISTANCE = 4.0
AMBIGUOUS_MARGIN = 0.12

# Axis 15: awake signal from the sleep stage. Weight measured on the anchor geometry: at 1.5 the
# insomnia anchor sits 2.43 from its nearest neighbour (zero_g_onset) and no pair drops below 1.16.
AWAKE_W = 1.5
AWAKE_BY_STAGE = {"Wake": AWAKE_W, "N1": AWAKE_W / 2}

STATE_TAU_S = 30.0       # LTL #1: how long the latent state "remembers"
BASELINE_TAU_S = 300.0   # slow raw baseline used for the trend coordinates


def _clamp(v, lo=-CLAMP, hi=CLAMP):
    return lo if v < lo else hi if v > hi else v


def _num(reading, *keys, default=None):
    for k in keys:
        if k in reading and reading[k] is not None:
            v = reading[k]
            if isinstance(v, bool):
                raise ValueError(k + " must be a number")
            v = float(v)
            if not math.isfinite(v):
                raise ValueError(k + " must be finite")
            return v
    if default is None:
        raise ValueError("missing " + "/".join(keys))
    return default


def normalize_reading(reading):
    """Accept live vitals (resp_rpm, snore_db, sensor_contact) or profile keys."""
    return {
        "bpm": _num(reading, "bpm"),
        "spo2": _num(reading, "spo2"),
        "resp": _num(reading, "resp_rpm", "resp"),
        "snore": _num(reading, "snore_db", "snore"),
        "temp_c": _num(reading, "temp_c"),
        "humidity_rh": _num(reading, "humidity_rh"),
        "co2_ppm": _num(reading, "co2_ppm"),
        "light_lux": max(0.0, _num(reading, "light_lux")),
        "apnea_events": max(0.0, _num(reading, "apnea_events", default=0.0)),
        "noise_dba": _num(reading, "noise_dba", default=35.0),
        "contact": bool(reading.get("sensor_contact", reading.get("contact", True))),
        "awake": AWAKE_BY_STAGE.get(str(reading.get("stage_code") or ""), 0.0),
    }


def encode_into(r, baseline, out):
    """Raw (normalized dict) -> 16-D latent. baseline=None gives zero trends."""
    hr = _clamp((r["bpm"] - 60.0) / 15.0)
    o2_drop = _clamp((97.0 - r["spo2"]) / 3.0)
    snore = _clamp((r["snore"] - 38.0) / 10.0)
    co2 = _clamp((r["co2_ppm"] - 700.0) / 300.0)
    temp = _clamp((r["temp_c"] - 24.0) / 2.0)
    out[0] = hr
    out[1] = o2_drop
    out[2] = _clamp((r["resp"] - 14.0) / 4.0)
    out[3] = snore
    out[4] = co2
    out[5] = temp
    out[6] = _clamp((r["humidity_rh"] - 55.0) / 10.0)
    out[7] = _clamp(math.log10(r["light_lux"] + 1.0))
    out[8] = _clamp(r["apnea_events"] / 3.0)
    if baseline is None:
        out[9] = out[10] = out[11] = 0.0
    else:
        out[9] = _clamp((r["bpm"] - baseline["bpm"]) / 10.0)
        out[10] = _clamp((baseline["spo2"] - r["spo2"]) / 2.0)
        out[11] = _clamp((r["snore"] - baseline["snore"]) / 8.0)
    out[12] = _clamp(max(snore, 0.0) * max(o2_drop, 0.0))
    out[13] = _clamp(max(co2, 0.0) * max(temp, 0.0))
    out[14] = _clamp((r["noise_dba"] - 35.0) / 10.0)
    out[15] = r["awake"]
    return out


# Retrieval compares *where* the sleeper is, not *how fast it is moving*: anchors are
# steady states with zero trend, so trend axes (9-11) are left
# out of the distance and reported separately as `trend`. Axis 15 (awake) is a steady state, so it counts.
RETRIEVAL_AXES = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 13, 14, 15)
TREND_AXES = (9, 10, 11)


def _sq_dist(a, b):
    d = 0.0
    for i in RETRIEVAL_AXES:
        x = a[i] - b[i]
        d += x * x
    return d


class AnchorMemory:
    """LTL #2: fixed anchor latents, nearest by squared distance (keeps magnitude)."""

    def __init__(self, profiles=ANCHOR_PROFILES):
        self.labels = []
        self.vectors = []
        for label, prof in profiles.items():
            r = normalize_reading(prof)
            self.labels.append(label)
            self.vectors.append(encode_into(r, None, [0.0] * DIM))

    def retrieve(self, query):
        best, second, best_i = float("inf"), float("inf"), -1
        for i, v in enumerate(self.vectors):
            d = _sq_dist(query, v)
            if d < best:
                second, best, best_i = best, d, i
            elif d < second:
                second = d
        return best_i, best, second - best

    def decide(self, query):
        i, dist, margin = self.retrieve(query)
        nearest = self.labels[i]
        if dist > UNKNOWN_DISTANCE:
            label, action = "unknown", "observe"
        elif margin < AMBIGUOUS_MARGIN:
            label, action = "ambiguous", "observe"
        else:
            label, action = nearest, ANCHOR_ADVICE[nearest]
        return {"label": label, "action": action, "nearest_label": nearest,
                "distance": round(dist, 4), "margin": round(margin, 4),
                # UI hint only, not a calibrated probability.
                "confidence": round(max(0.0, min(1.0, margin / 1.0)), 3)}


class SleepLatentEngine:
    """One per pod: encode -> LTL #1 state -> LTL #2 decision."""

    def __init__(self, memory=None, state_tau_s=STATE_TAU_S, baseline_tau_s=BASELINE_TAU_S):
        if state_tau_s <= 0 or baseline_tau_s <= 0:
            raise ValueError("time constants must be positive")
        self.memory = memory or AnchorMemory()
        self.state_tau_s = float(state_tau_s)
        self.baseline_tau_s = float(baseline_tau_s)
        self.current = [0.0] * DIM
        self.state = [0.0] * DIM
        self.baseline = None
        self.ready = False

    def reset(self):
        self.state = [0.0] * DIM
        self.baseline = None
        self.ready = False

    def observe(self, reading, dt_s=1.0):
        dt_s = float(dt_s)
        if not math.isfinite(dt_s) or dt_s <= 0:
            raise ValueError("dt_s must be positive")
        try:
            r = normalize_reading(reading)
        except (ValueError, TypeError) as exc:
            return self._hold("invalid", str(exc))
        if not r["contact"] or r["bpm"] <= 0 or r["spo2"] <= 0:
            # Quality gate: do not let a dead sensor pull the state anywhere.
            return self._hold("no_contact", "sensor contact lost")

        encode_into(r, self.baseline, self.current)
        if not self.ready:
            self.state[:] = self.current
            self.baseline = {k: r[k] for k in ("bpm", "spo2", "snore")}
            self.ready = True
        else:
            keep = math.exp(-dt_s / self.state_tau_s)
            for i in range(DIM):
                self.state[i] = keep * self.state[i] + (1.0 - keep) * self.current[i]
            b_keep = math.exp(-dt_s / self.baseline_tau_s)
            for k in ("bpm", "spo2", "snore"):
                self.baseline[k] = b_keep * self.baseline[k] + (1.0 - b_keep) * r[k]
        out = self.memory.decide(self.state)
        out["quality"] = "ok"
        # >0: heart rate up / O2 down / snore up versus the last ~5 minutes.
        out["trend"] = round(sum(self.state[i] for i in TREND_AXES), 3)
        return out

    def _hold(self, quality, reason):
        out = self.memory.decide(self.state) if self.ready else {
            "nearest_label": None, "distance": None, "margin": None, "confidence": None}
        out.update(label="no_signal", action="check_sensor", quality=quality, reason=reason)
        return out

    def snapshot(self):
        return {"dimension": DIM, "axes": list(AXES), "ready": self.ready,
                "state": [round(v, 4) for v in self.state],
                "prototypes": [{"label": l, "action": ANCHOR_ADVICE[l],
                                "vector": [round(v, 4) for v in vec]}
                               for l, vec in zip(self.memory.labels, self.memory.vectors)]}


# ---- LTL #3: wire format -------------------------------------------------------

def to_wire(pod_id, state):
    """pod_id u32 LE + 16 int8 + SHA-256 over both = 52 bytes."""
    q = bytes((int(round(_clamp(v) * WIRE_SCALE)) & 0xFF) for v in state)
    head = struct.pack("<I", pod_id) + q
    return head + hashlib.sha256(head).digest()


def from_wire(blob):
    """Returns (pod_id, state). Raises ValueError on a bad size or hash."""
    if len(blob) != WIRE_BYTES:
        raise ValueError("bad latent packet size")
    head, digest = blob[:4 + DIM], blob[4 + DIM:]
    if hashlib.sha256(head).digest() != digest:
        raise ValueError("latent packet hash mismatch")
    pod_id = struct.unpack("<I", head[:4])[0]
    state = [((b - 256) if b > 127 else b) / WIRE_SCALE for b in head[4:]]
    return pod_id, state


# ---- demo ----------------------------------------------------------------------

def _blend(a, b, t):
    """Numbers blend linearly; a category (stage_code) switches at the halfway point."""
    return {k: a[k] + (b[k] - a[k]) * t if isinstance(a[k], (int, float)) else (a[k] if t < 0.5 else b[k])
            for k in a}


def demo_night():
    """light_sleep -> snoring with O2 drop -> sensor off -> back to light sleep."""
    light, snore = ANCHOR_PROFILES["light_sleep"], ANCHOR_PROFILES["snore_distress"]
    script = [(light, 120)]
    script += [(_blend(light, snore, i / 10), 30) for i in range(1, 11)]
    script += [(snore, 120), (dict(snore, contact=False, bpm=0, spo2=0), 20)]
    script += [(_blend(snore, light, i / 6), 30) for i in range(1, 7)]
    script += [(light, 120)]
    eng, t, rows, last = SleepLatentEngine(), 0, [], None
    for reading, secs in script:
        for _ in range(secs):
            out = eng.observe(reading, 1.0)
            t += 1
            if t % 60 == 0 or out["label"] != last:
                rows.append((t, out))
            last = out["label"]
    return rows, eng


if __name__ == "__main__":
    rows, eng = demo_night()
    print(f"{'t(s)':>5}  {'label':<16}{'nearest':<16}{'dist':>7}{'margin':>8}{'trend':>7}  action")
    for t, o in rows:
        print(f"{t:>5}  {o['label']:<16}{str(o['nearest_label']):<16}"
              f"{o['distance'] if o['distance'] is not None else '-':>7}"
              f"{o['margin'] if o['margin'] is not None else '-':>8}"
              f"{o.get('trend', '-'):>7}  {o['action']}")
    blob = to_wire(7, eng.state)
    pid, back = from_wire(blob)
    print(f"\nwire: {len(blob)} bytes, pod {pid}, receiver decides "
          f"{eng.memory.decide(back)['label']} (sender: {eng.memory.decide(eng.state)['label']})")
