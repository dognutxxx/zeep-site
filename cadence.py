class AdaptiveCadence:
    """Use the low-energy interval only after a run of stable observations."""
    def __init__(self, active_ms, steady_ms, stable_samples):
        if active_ms < 1000 or steady_ms < active_ms or stable_samples < 1:
            raise ValueError("invalid cadence configuration")
        self.active_ms = active_ms
        self.steady_ms = steady_ms
        self.stable_samples = stable_samples
        self.stable_count = 0

    def next_interval_ms(self, event):
        if event:
            self.stable_count = 0
            return self.active_ms
        self.stable_count += 1
        return self.steady_ms if self.stable_count >= self.stable_samples else self.active_ms
