"""Bounded sensor quality, raw ventilation and guarded baseline policies.

All thresholds are explicit engineering settings, not fitted weights. Quality
coordinates accompany the semantic vector rather than changing its metric.
"""
import time
from core import FrozenMAD, _finite


def elapsed_ms(now, before):
    diff = getattr(time, "ticks_diff", None)
    return diff(now, before) if diff else now - before


class SensorQuality:
    def __init__(self, interval_ms=2000, stale_ms=10000, stuck_ms=600000):
        self.interval_ms = interval_ms
        self.stale_ms = stale_ms
        self.stuck_ms = stuck_ms
        self.last_ms = None
        self.changed_ms = None
        self.temperature = None
        self.humidity = None
        self.failures = 0
        self.missed = 0
        self.status = "waiting"
        self.age_ms = None
        self.rate_t = self.rate_h = 0.0
        self.coordinates = [0.0, 0.0, 1.0]  # health, freshness, uncertainty

    def observe(self, temperature, humidity, now):
        temperature = _finite(temperature, "temperature")
        humidity = _finite(humidity, "humidity")
        if not -20 <= temperature <= 80 or not 0 <= humidity <= 100:
            raise ValueError("sensor reading outside supported range")
        dt = self.interval_ms if self.last_ms is None else elapsed_ms(now, self.last_ms)
        if dt <= 0:
            raise ValueError("sample timestamp must increase")
        self.rate_t = 0.0 if self.temperature is None else (temperature-self.temperature)*1000/dt
        self.rate_h = 0.0 if self.humidity is None else (humidity-self.humidity)*1000/dt
        jump = abs(self.rate_t) > 10 or abs(self.rate_h) > 30
        if temperature != self.temperature or humidity != self.humidity:
            self.changed_ms = now
        self.missed += max(0, dt // self.interval_ms - 1)
        self.status = "jump" if jump else "late" if dt > self.interval_ms * 1.5 else "on_time"
        self.temperature, self.humidity, self.last_ms = temperature, humidity, now
        self.age_ms = 0
        self.refresh(now)
        return dt

    def fail(self, now):
        self.failures += 1
        self.status = "read_failure"
        self.refresh(now)

    def refresh(self, now):
        self.age_ms = None if self.last_ms is None else max(0, elapsed_ms(now, self.last_ms))
        if self.age_ms is not None and self.age_ms >= self.stale_ms:
            self.status = "stale"
        elif self.status in ("on_time", "late") and self.changed_ms is not None and elapsed_ms(now, self.changed_ms) >= self.stuck_ms:
            # Constant DHT data can be real. Report suspicion, not a proven fault.
            self.status = "stuck_suspected"
        healthy = self.status in ("on_time", "late")
        self.coordinates[0] = 1.0 if healthy else 0.0
        self.coordinates[1] = 0.0 if self.age_ms is None else max(0.0, 1-self.age_ms/self.stale_ms)
        self.coordinates[2] = 0.0 if healthy else 1.0

    def snapshot(self):
        return {"status": self.status, "age_ms": self.age_ms, "failures": self.failures,
                "missed_samples": self.missed, "coordinates": list(self.coordinates),
                "rate_temperature_c_s": self.rate_t, "rate_humidity_percent_s": self.rate_h}


class VentilationPolicy:
    """Raw-only Schmitt thresholds. Invalid data holds the last command.

    GPIO readback verifies the electrical command, never physical fan motion.
    """
    def __init__(self, stage1=34.0, stage2=36.0, recovery=32.0):
        if not recovery < stage1 < stage2:
            raise ValueError("ventilation thresholds must be ordered")
        self.stage1, self.stage2, self.recovery = stage1, stage2, recovery
        self.level = 0
        self.alarm = False
        self.fault = None

    def observe(self, temperature):
        temperature = _finite(temperature, "temperature")
        self.alarm = temperature >= self.stage1
        if temperature >= self.stage2:
            self.level = 2
        elif temperature >= self.stage1:
            self.level = 2 if self.level == 2 and temperature >= self.stage2-1 else 1
        elif temperature < self.recovery:
            self.level = 0
        return self.level

    def apply(self, fan1, fan2, manual=False):
        self.fault = None
        for pin, enabled in ((fan1, self.level >= 1), (fan2, self.level >= 2)):
            if pin is None or (manual and not enabled):
                continue
            expected = 0 if enabled else 1
            try:
                pin.value(expected)
                if pin.value() != expected:
                    self.fault = "gpio_readback_mismatch"
            except (OSError, ValueError) as exc:
                self.fault = "gpio_write_failed: " + str(exc)

    def snapshot(self):
        return {"level": self.level, "alarm": self.alarm, "fault": self.fault,
                "action": ("off", "fan1", "both_fans")[self.level],
                "feedback": "gpio_only"}


class GuardedBaseline:
    """Candidate MAD baseline; explicit commit with bounded cumulative movement.

    No automatic writes or anchor mutations. A candidate requires 32 consecutive
    healthy, stable, accepted, non-alarm readings; commit remains an explicit op.
    """
    def __init__(self, reference=27.0, window=32):
        self.origin = self.center = reference
        self.scale = 0.5
        self.generation = 0
        self.window = window
        self.candidate = FrozenMAD(window, scale_floor=0.5)

    def observe(self, temperature, eligible):
        if not eligible:
            self.candidate.reset()
        elif not self.candidate.ready:
            self.candidate.observe(temperature)

    def commit(self):
        candidate = self.candidate
        if not candidate.ready or candidate.scale > 1.0:
            raise ValueError("baseline needs a stable eligible window")
        if abs(candidate.center-self.center) > 2 or abs(candidate.center-self.origin) > 4:
            raise ValueError("baseline movement exceeds drift budget")
        self.center, self.scale = candidate.center, candidate.scale
        self.generation += 1
        candidate.reset()

    def snapshot(self):
        return {"origin": self.origin, "center": self.center, "scale": self.scale,
                "generation": self.generation, "candidate_ready": self.candidate.ready,
                "candidate_count": len(self.candidate._baseline)}

    def restore(self, record):
        origin = _finite(record["origin"], "origin")
        center = _finite(record["center"], "center")
        scale = _finite(record["scale"], "scale")
        generation = record["generation"]
        if not -20 <= origin <= 80 or abs(center-origin) > 4 or not 0.5 <= scale <= 1 or not isinstance(generation, int) or generation < 0:
            raise ValueError("invalid baseline snapshot")
        self.origin, self.center, self.scale, self.generation = origin, center, scale, generation
        self.candidate.reset()
