"""Non-medical Rest Interval state machine shared by simulator and ESP32-S3."""

DEMO_QUIET_MS = 60_000
STANDARD_QUIET_MS = 15 * 60_000


class RestMonitor:
    """Records observed quiet time; it never asserts that a person is asleep."""

    def __init__(self):
        self.profile = "demo"
        self.active = False
        self.interval_id = 0
        self.started_ms = None
        self.last_motion_ms = None
        self.motion_high = False
        self.events = []
        self.sensor_health = 0
        self.deviations = 0
        self.samples = []
        self.baseline = []
        self.latest_sensor = {"temperature_c": None, "humidity_percent": None}

    def quiet_ms(self):
        return DEMO_QUIET_MS if self.profile == "demo" else STANDARD_QUIET_MS

    def _event(self, kind, now_ms, **values):
        item = {"sequence": len(self.events) + 1, "kind": kind,
                "at_ms": int(now_ms), "interval_id": self.interval_id}
        item.update(values)
        self.events.append(item)
        if len(self.events) > 64:
            self.events.pop(0)
        return item

    def set_profile(self, profile):
        if profile not in ("demo", "standard"):
            raise ValueError("Quiet Profile must be demo or standard")
        if self.active:
            raise ValueError("Quiet Profile is fixed until the Rest Interval ends")
        self.profile = profile

    def toggle(self, now_ms):
        if self.active:
            return self.end(now_ms)
        return self.start(now_ms)

    def start(self, now_ms):
        if self.active:
            raise ValueError("Rest Interval already active")
        self.interval_id += 1
        self.active = True
        self.started_ms = int(now_ms)
        self.last_motion_ms = int(now_ms)
        self.motion_high = False
        self.samples = []
        self.baseline = []
        self.sensor_health = 0
        self.deviations = 0
        return self._event("rest_started", now_ms, profile=self.profile)

    def end(self, now_ms):
        if not self.active:
            raise ValueError("No active Rest Interval")
        summary = self.summary(now_ms)
        self._event("rest_ended", now_ms, summary=summary)
        self.active = False
        return summary

    def observe_motion(self, high, now_ms):
        high = bool(high)
        if high and not self.motion_high and self.active:
            self.last_motion_ms = int(now_ms)
            self._event("motion", now_ms)
        elif high and self.active:
            # A held PIR output means the quiet period has not resumed, but is
            # deliberately not a new Motion Event.
            self.last_motion_ms = int(now_ms)
        self.motion_high = high

    def observe_environment(self, temperature_c, humidity_percent, now_ms):
        if not -20 <= float(temperature_c) <= 80 or not 0 <= float(humidity_percent) <= 100:
            raise ValueError("DHT11 reading out of range")
        reading = {"temperature_c": float(temperature_c),
                   "humidity_percent": float(humidity_percent)}
        self.latest_sensor = reading
        if not self.active:
            return None
        self.samples.append(reading)
        if len(self.baseline) < 10:
            self.baseline.append(reading)
            return None
        baseline_t = sum(x["temperature_c"] for x in self.baseline) / len(self.baseline)
        baseline_h = sum(x["humidity_percent"] for x in self.baseline) / len(self.baseline)
        # DHT11 resolution and normal room variation make 2 C / 10 %RH a
        # review marker, not an environmental or health alarm.
        if abs(reading["temperature_c"] - baseline_t) >= 2 or abs(reading["humidity_percent"] - baseline_h) >= 10:
            self.deviations += 1
            return self._event("environment_deviation", now_ms,
                               temperature_delta=reading["temperature_c"] - baseline_t,
                               humidity_delta=reading["humidity_percent"] - baseline_h)
        return None

    def sensor_error(self, sensor, message, now_ms):
        if sensor not in ("dht11", "pir"):
            raise ValueError("Unknown sensor")
        self.sensor_health += 1
        return self._event("sensor_health", now_ms, sensor=sensor, message=str(message)[:80])

    def quiet_elapsed_ms(self, now_ms):
        if not self.active or self.last_motion_ms is None:
            return 0
        return max(0, int(now_ms) - self.last_motion_ms)

    def quiet_observed(self, now_ms):
        return self.active and self.quiet_elapsed_ms(now_ms) >= self.quiet_ms()

    def summary(self, now_ms):
        values = self.samples
        def stats(name):
            items = [x[name] for x in values]
            return None if not items else {"avg": sum(items) / len(items), "min": min(items), "max": max(items)}
        motions = sum(1 for x in self.events if x["interval_id"] == self.interval_id and x["kind"] == "motion")
        return {"interval_id": self.interval_id, "profile": self.profile,
                "started_ms": self.started_ms, "ended_ms": int(now_ms),
                "duration_ms": max(0, int(now_ms) - self.started_ms),
                "motion_events": motions, "longest_quiet_ms": self.quiet_elapsed_ms(now_ms),
                "temperature_c": stats("temperature_c"), "humidity_percent": stats("humidity_percent"),
                "environment_deviations": self.deviations, "sensor_health_events": self.sensor_health}

    def snapshot(self, now_ms):
        return {"active": self.active, "interval_id": self.interval_id,
                "profile": self.profile, "quiet_target_ms": self.quiet_ms(),
                "quiet_elapsed_ms": self.quiet_elapsed_ms(now_ms),
                "quiet_observed": self.quiet_observed(now_ms),
                "latest_sensor": self.latest_sensor, "events": self.events[-12:]}
