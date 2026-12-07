"""Deterministic synthetic inputs shared by board demos and host benchmarks.

These are demonstration fixtures, not collected sensor data. Their expected
labels are available only to evaluation code, never to the inference core.
"""

import math


class _Noise:
    def __init__(self, seed):
        self.state = int(seed) & 0x7fffffff

    def sample(self):
        self.state = (1103515245 * self.state + 12345) & 0x7fffffff
        return self.state / 2147483647.0 * 2.0 - 1.0


def _clip(value):
    return min(1.0, max(0.0, value))


class SignalSource:
    """Stateful source: sample(tick) -> value in [0, 1], normal first 64 ticks.

    Modes: normal, spike (one spike per 80 ticks), step (persistent step after
    tick 128), drift (slow change after tick 96), mixed (spikes then step/drift).
    Reset by constructing a source with the same seed. Call sample once per tick.
    """

    def __init__(self, mode="normal", seed=1):
        if mode not in ("normal", "spike", "step", "drift", "mixed"):
            raise ValueError("unknown signal mode")
        self.mode = mode
        self.noise = _Noise(seed)

    def sample(self, tick):
        value = 0.4 + 0.009 * math.sin(tick * 0.23) + 0.006 * self.noise.sample()
        if self.mode in ("spike", "mixed") and tick >= 64 and tick % 80 == 0:
            value += 0.38
        if self.mode == "step" and tick >= 128:
            value += 0.2
        if self.mode == "drift" and tick >= 96:
            value += min(0.24, (tick - 96) * 0.001)
        if self.mode == "mixed":
            if 160 <= tick < 208:
                value += 0.2
            elif tick >= 224:
                value += min(0.24, (tick - 224) * 0.003)
        return _clip(value)


def anomaly_rows(mode="mixed", count=320, seed=1):
    """Yield dicts tick/value/expected_alarm/phase for synthetic evaluation.

    expected_alarm means an injected abnormal regime, not a guarantee that a
    detector can resolve its onset. All nonzero drift is labelled abnormal,
    intentionally exposing the detector's finite sensitivity and detection lag.
    Calibration ticks have expected_alarm=None and phase='calibration'.
    """
    source = SignalSource(mode, seed)
    for tick in range(count):
        expected = False
        phase = "normal"
        if tick < 64:
            expected, phase = None, "calibration"
        elif mode in ("spike", "mixed") and tick % 80 == 0:
            expected, phase = True, "spike"
        if mode == "step" and tick >= 128:
            expected, phase = True, "step"
        if mode == "drift" and tick > 96:
            expected, phase = True, "drift"
        if mode == "mixed":
            if 160 <= tick < 208:
                expected, phase = True, "step"
            elif tick > 224:
                expected, phase = True, "drift"
        yield {"tick": tick, "value": source.sample(tick),
               "expected_alarm": expected, "phase": phase}


def gesture_sequence(label, length=48, noise=0.015, seed=1, phase=0.0):
    """Return a synthetic window, with duration/noise/phase perturbations.

    Positive labels: single, double, hold. Negative labels: ramp, oscillation,
    flat, triple. Waveforms are independently sampled analytic signal fixtures.
    Use 'unknown' as the expected classification for every negative label.
    """
    if not isinstance(length, int) or isinstance(length, bool) or not 4 <= length <= 256:
        raise ValueError("length must be an integer in [4, 256]")
    if not math.isfinite(noise) or noise < 0 or not math.isfinite(phase):
        raise ValueError("noise must be nonnegative and phase finite")
    if label not in ("single", "double", "hold", "ramp", "oscillation", "flat", "triple"):
        raise ValueError("unknown gesture fixture")
    generator = _Noise(seed)
    values = []
    for i in range(length):
        t = i / (length - 1.0) - phase
        if label == "single":
            pulse = max(0.0, 1.0 - abs(t - 0.5) / 0.23)
        elif label == "double":
            pulse = max(0.0, 1.0 - abs(t - 0.30) / 0.135,
                        1.0 - abs(t - 0.70) / 0.135)
        elif label == "hold":
            pulse = min(1.0, max(0.0, (t - 0.16) / 0.11),
                        max(0.0, (0.84 - t) / 0.11))
        elif label == "ramp":
            pulse = _clip(t)
        elif label == "oscillation":
            pulse = 0.5 + 0.5 * math.sin(12.0 * math.pi * t)
        elif label == "triple":
            pulse = max(0.0, 1.0 - abs(t - 0.2) / 0.09,
                        1.0 - abs(t - 0.5) / 0.09, 1.0 - abs(t - 0.8) / 0.09)
        else:
            pulse = 0.0
        values.append(_clip(0.15 + 0.7 * pulse + noise * generator.sample()))
    return values
