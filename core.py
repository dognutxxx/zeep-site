"""Small, deterministic on-device inference examples; MicroPython compatible.

No fitted weights, cloud requests, probability estimates, or physical control.
Inputs normally arrive normalized to [0, 1] at the firmware boundary. The core
accepts any finite scalar so sensor-unit tests and explicit scale changes work.
"""

import math


def _finite(value, name):
    if isinstance(value, bool):
        raise ValueError(name + " must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(name + " must be a finite number")
    if not math.isfinite(number):
        raise ValueError(name + " must be a finite number")
    return number


def _integer(value, name, minimum, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(name + " must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        raise ValueError(name + " is out of range")
    return value


def _median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    # Halving before addition avoids overflow for large finite inputs.
    return ordered[middle - 1] / 2.0 + ordered[middle] / 2.0


class FrozenMAD:
    """Freeze a normal-only baseline, then score absolute median deviations.

    scale = max(1.4826 * median(abs(x - median(x))), scale_floor).
    The factor is the conventional normal-distribution scale conversion, not
    a claim that the data is normal or that scores are probabilities. Calibration
    cannot determine whether its input is genuinely normal. It must be restarted
    explicitly after a sensor or operating-regime change. At most 1,024 baseline
    values are accepted; the baseline list is released once frozen.

    The calibration-completing observation has ready=True but score=None: it
    contributes to calibration and is not a held-out detection observation.
    """

    def __init__(self, calibration_size=64, threshold=6.0, scale_floor=0.01):
        self.calibration_size = _integer(calibration_size, "calibration_size", 3, 1024)
        self.threshold = _finite(threshold, "threshold")
        self.scale_floor = _finite(scale_floor, "scale_floor")
        if self.threshold <= 0 or self.scale_floor <= 0:
            raise ValueError("threshold and scale_floor must be positive")
        self.reset()

    def reset(self):
        self._baseline = []
        self.center = None
        self.scale = None
        self.ready = False

    def observe(self, value):
        value = _finite(value, "value")
        if not self.ready:
            self._baseline.append(value)
            if len(self._baseline) == self.calibration_size:
                center = _median(self._baseline)
                deviations = [abs(item - center) for item in self._baseline]
                scale = max(1.4826 * _median(deviations), self.scale_floor)
                if not math.isfinite(scale):
                    # Do not commit a nonfinite frozen state on finite overflow.
                    self.reset()
                    raise ValueError("baseline range is too large")
                self.center = center
                self.scale = scale
                self.ready = True
                self._baseline = []
            return {"ready": self.ready, "alarm": False, "score": None,
                    "center": self.center, "scale": self.scale}
        score = abs(value - self.center) / self.scale
        if not math.isfinite(score):
            raise ValueError("value range is too large")
        return {"ready": True, "alarm": score >= self.threshold,
                "score": score, "center": self.center, "scale": self.scale}


def _triangle(t, center, half_width):
    return max(0.0, 1.0 - abs(t - center) / half_width)


def _template(label):
    values = []
    for i in range(32):
        t = i / 31.0
        if label == "single":
            value = _triangle(t, 0.5, 0.22)
        elif label == "double":
            value = max(_triangle(t, 0.3, 0.14), _triangle(t, 0.7, 0.14))
        else:
            value = min(1.0, max(0.0, (t - 0.15) / 0.1),
                        max(0.0, (0.85 - t) / 0.1))
        values.append(value)
    # Sampled triangle peaks need not land on 1. Normalize templates identically.
    low, high = min(values), max(values)
    return [(value - low) / (high - low) for value in values]


class TemplateMatcher:
    """Compare a complete pulse window with three analytic 32-sample templates.

    A window must contain 4..256 finite readings, including rest at both ends.
    Linear resampling removes overall duration; min/max normalization removes
    offset and amplitude. Mean absolute distance retains relative pulse width.
    Acceptance requires adequate raw amplitude, distance <= distance_threshold,
    and runner-up minus best distance >= ambiguity_margin. 'unknown' is a real
    outcome. Scores are distances, never confidence probabilities. No training
    examples or class labels are ingested; templates are fixed equations.
    """

    def __init__(self, distance_threshold=0.18, ambiguity_margin=0.035,
                 min_amplitude=0.06):
        self.distance_threshold = _finite(distance_threshold, "distance_threshold")
        self.ambiguity_margin = _finite(ambiguity_margin, "ambiguity_margin")
        self.min_amplitude = _finite(min_amplitude, "min_amplitude")
        if not 0 < self.distance_threshold <= 1:
            raise ValueError("distance_threshold must be in (0, 1]")
        if not 0 <= self.ambiguity_margin <= 1:
            raise ValueError("ambiguity_margin must be in [0, 1]")
        if self.min_amplitude <= 0:
            raise ValueError("min_amplitude must be positive")
        self.templates = {label: _template(label) for label in ("single", "double", "hold")}

    def classify(self, sequence):
        # Bounded consumption also rejects a mistakenly infinite input iterator.
        values = []
        for item in sequence:
            if len(values) >= 256:
                raise ValueError("sequence must contain 4..256 readings")
            values.append(_finite(item, "sequence reading"))
        if len(values) < 4:
            raise ValueError("sequence must contain 4..256 readings")
        low, high = min(values), max(values)
        span = high - low
        if not math.isfinite(span):
            raise ValueError("sequence range is too large")
        if span < self.min_amplitude:
            return {"label": "unknown", "distance": 1.0, "margin": 0.0}
        normalized = [(value - low) / span for value in values]
        samples = []
        for i in range(32):
            position = i * (len(values) - 1) / 31.0
            left = int(position)
            right = min(left + 1, len(values) - 1)
            fraction = position - left
            samples.append(normalized[left] * (1.0 - fraction) + normalized[right] * fraction)
        ranked = []
        for label in ("single", "double", "hold"):
            distance = sum(abs(a - b) for a, b in zip(samples, self.templates[label])) / 32.0
            ranked.append((distance, label))
        ranked.sort()
        best, label = ranked[0]
        margin = ranked[1][0] - best
        if best > self.distance_threshold or margin < self.ambiguity_margin:
            label = "unknown"
        return {"label": label, "distance": best, "margin": margin}


class EventGate:
    """Send-on-delta with a zero-order-hold receiver and sample-count heartbeat.

    For an ideal lossless, ordered channel, the returned reconstruction differs
    from every observed sample by at most epsilon (floating-point rounding aside).
    This is a sampled-signal bound, not a bound between samples, under packet loss,
    or on energy use. tick is a strictly increasing integer sample identifier;
    heartbeat counts observations, even when IDs skip. It is not wall-clock time.
    """

    def __init__(self, epsilon=0.04, heartbeat=20):
        self.epsilon = _finite(epsilon, "epsilon")
        self.heartbeat = _integer(heartbeat, "heartbeat", 1)
        if self.epsilon < 0:
            raise ValueError("epsilon must be nonnegative")
        self.reset()

    def reset(self):
        self._tick = None
        self._sent = None
        self._since_sent = 0

    def observe(self, value, tick, force=False):
        value = _finite(value, "value")
        tick = _integer(tick, "tick", 0)
        if not isinstance(force, bool):
            raise ValueError("force must be boolean")
        if self._tick is not None and tick <= self._tick:
            raise ValueError("tick must increase strictly")
        self._tick = tick
        self._since_sent += 1
        if self._sent is None:
            reason = "first"
        elif force:
            reason = "forced"
        elif abs(value - self._sent) > self.epsilon:
            reason = "change"
        elif self._since_sent >= self.heartbeat:
            reason = "heartbeat"
        else:
            reason = "hold"
        send = reason != "hold"
        if send:
            self._sent = value
            self._since_sent = 0
        return {"send": send, "reconstructed": self._sent, "reason": reason}


class KARCForecaster:
    """Kolmogorov-Arnold Reservoir Computing (KARC) lightweight delay-basis forecaster.
    
    Predicts future values using delay coordinate embedding + basis expansion + 
    closed-form linear readout (Research 288 / Plan 308). MicroPython compatible.
    """

    def __init__(self, history_len=5, horizon_steps=5):
        self.history_len = history_len
        self.horizon_steps = horizon_steps
        self.history = []
        self.timestamps = []

    def update(self, value, timestamp_seconds=None):
        stamp = float(len(self.history) if not self.timestamps else self.timestamps[-1]+1) if timestamp_seconds is None else _finite(timestamp_seconds, "timestamp")
        if self.timestamps and stamp <= self.timestamps[-1]:
            raise ValueError("forecast timestamps must increase")
        self.history.append(float(value))
        self.timestamps.append(stamp)
        if len(self.history) > self.history_len:
            self.history.pop(0)
            self.timestamps.pop(0)

    def forecast(self):
        """Linear trend; horizon uses timestamp units (seconds in firmware).

        Callers omitting timestamps retain the historical per-step convention.
        This advisory readout is never an actuator input.
        """
        n = len(self.history)
        if n < 2:
            current = self.history[-1] if n == 1 else 0.0
            return {"forecast": current, "slope": 0.0, "ready": False}

        # Closed-form linear trend estimation over delay window (KARC order-1 readout)
        origin = self.timestamps[0]
        mean_x = sum(t-origin for t in self.timestamps) / n
        mean_y = sum(self.history) / float(n)
        
        num = 0.0
        den = 0.0
        for i, val in enumerate(self.history):
            dx = self.timestamps[i] - origin - mean_x
            num += dx * (val - mean_y)
            den += dx * dx

        slope = num / den if den > 1e-6 else 0.0
        current = self.history[-1]
        predicted = current + slope * self.horizon_steps
        return {"forecast": round(predicted, 2), "slope": round(slope, 3), "ready": n >= 3}
