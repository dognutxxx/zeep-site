"""Deterministic sensorimotor feedback for commanded ventilation.

This is an inference layer, not a safety controller.  GPIO readback identifies
an electrical command/relay problem; temperature response identifies likely
mechanical or environmental problems.  A tachometer/current sensor is still
required for proof of physical fan rotation.
"""


class FanFeedbackMonitor:
    """Compare a fan command with the measured thermal response."""

    def __init__(self, response_samples=3, worsening_rate_c_s=0.08,
                 weak_rate_c_s=-0.02, external_delta_c_s=0.05,
                 installed=True):
        if response_samples < 1:
            raise ValueError("response_samples must be positive")
        self.response_samples = response_samples
        self.worsening_rate_c_s = float(worsening_rate_c_s)
        self.weak_rate_c_s = float(weak_rate_c_s)
        self.external_delta_c_s = float(external_delta_c_s)
        # A GPIO output can be present before a physical fan is wired.  In
        # that installation state, lack of cooling is expected evidence, not
        # a motor diagnosis.
        self.installed = bool(installed)
        self.reset()

    def reset(self):
        self.command_level = 0
        self.readback_level = None
        self.status = "idle" if self.installed else "not_installed"
        self.confidence = 0.0
        self.samples = 0
        self.pre_rate_c_s = 0.0
        self.response_rate_c_s = 0.0
        self.temperature_c = None
        self.sensor_status = "waiting"
        self.evidence = "no_fan_command" if self.installed else "fan_not_installed"

    def _set(self, status, confidence, evidence):
        self.status = status
        self.confidence = max(0.0, min(1.0, float(confidence)))
        self.evidence = evidence

    def observe(self, command_level, temperature_c, rate_t_c_s,
                sensor_status="on_time", readback_level=None):
        """Observe one sample after the current fan command was applied.

        ``rate_t_c_s`` is the sensor-quality derivative.  A missing readback
        means electrical state cannot be verified; it is not treated as a
        relay failure.  Classifications after the response window are
        evidence-based heuristics and intentionally remain advisory.
        """
        level = max(0, min(2, int(command_level)))
        self.temperature_c = float(temperature_c) if temperature_c is not None else None
        self.sensor_status = str(sensor_status)
        self.readback_level = readback_level

        if not self.installed:
            self.command_level = level
            self.samples = 0
            self.response_rate_c_s = 0.0
            self._set("not_installed", 1.0, "fan_not_installed")
            return self.snapshot()

        if level == 0:
            self.command_level = 0
            self.samples = 0
            self.response_rate_c_s = 0.0
            self._set("idle", 0.0, "no_fan_command")
            return self.snapshot()

        if readback_level is not None and int(readback_level) < level:
            self._set("relay_not_working", 1.0,
                      "gpio_readback_below_command")
            return self.snapshot()

        if sensor_status in ("read_failure", "stale", "stuck_suspected",
                             "jump", "low_heap"):
            confidence = 1.0 if sensor_status in ("read_failure", "stale") else 0.85
            self._set("sensor_not_responding", confidence,
                      "sensor_status_" + sensor_status)
            return self.snapshot()

        if level != self.command_level:
            self.command_level = level
            self.samples = 0
            self.pre_rate_c_s = float(rate_t_c_s)
            self.response_rate_c_s = 0.0
            self._set("evaluating", 0.0, "command_started")
            return self.snapshot()

        self.samples += 1
        current = float(rate_t_c_s)
        # Stable bounded EMA: no allocation and no unbounded history on MCU.
        if self.samples == 1:
            self.response_rate_c_s = current
        else:
            self.response_rate_c_s = (self.response_rate_c_s * 0.5) + (current * 0.5)

        if self.samples < self.response_samples:
            self._set("evaluating", 0.0, "response_window_%d/%d" %
                      (self.samples, self.response_samples))
        elif self.response_rate_c_s >= self.worsening_rate_c_s:
            delta = self.response_rate_c_s - self.pre_rate_c_s
            if self.pre_rate_c_s >= self.worsening_rate_c_s and delta >= self.external_delta_c_s:
                self._set("external_heat", 0.82, "rise_accelerated_during_cooling")
            else:
                self._set("fan_failed", 0.78, "temperature_keeps_rising")
        elif self.response_rate_c_s > self.weak_rate_c_s:
            self._set("fan_too_weak", 0.68, "cooling_response_below_threshold")
        else:
            self._set("cooling_effective", 0.9, "temperature_rate_reversed")
        return self.snapshot()

    def snapshot(self):
        return {"status": self.status, "confidence": self.confidence,
                "installed": self.installed,
                "command_level": self.command_level,
                "readback_level": self.readback_level, "samples": self.samples,
                "pre_rate_c_s": round(self.pre_rate_c_s, 4),
                "response_rate_c_s": round(self.response_rate_c_s, 4),
                "temperature_c": self.temperature_c,
                "sensor_status": self.sensor_status,
                "evidence": self.evidence}
