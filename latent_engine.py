"""Bounded modelless latent runtime for temperature/humidity streams.

The device owns the complete path:

    raw sensor -> analytic encoder -> latent state -> prototype retrieval
    -> advisory decision

There are no learned weights and no cloud call.  The encoder is a deterministic
feature map, not a Johnson-Lindenstrauss projection and not an embedding model.
Physical safety control must continue to use the raw sensor thresholds in
``main.py``; the label produced here is semantic/advisory state.
"""

import math


SUPPORTED_DIMS = (4, 8, 16, 32)
INT8_DIMENSION = 16
INT8_CAPACITY = 8


def reject_decision(result, integer=False):
    """Engine-specific engineering cutoffs; scores are not probabilities."""
    result["nearest_label"] = result["label"]
    score, margin = result["similarity"], result["margin"]
    if score is None:
        return result
    novel = score < -24000 if integer else score < 0.55
    ambiguous = margin < 128 if integer else margin < 0.015
    result["novelty"] = max(0.0, -score / 24000.0) if integer else max(0.0, 1.0-score)
    if novel or ambiguous:
        result["label"] = "unknown" if novel else "ambiguous"
        result["action"] = "observe"
    result["semantic_label"] = result["label"]
    result["advisory_action"] = result["action"]
    return result


def _clamp(value, low, high):
    return low if value < low else high if value > high else value


def _finite(value, name):
    if isinstance(value, bool):
        raise ValueError(name + " must be finite")
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(name + " must be finite")
    if not math.isfinite(value):
        raise ValueError(name + " must be finite")
    return value


def _sigmoid(value):
    value = _clamp(value, -20.0, 20.0)
    return 1.0 / (1.0 + math.exp(-value))


class AnalyticSensorEncoder:
    """Map raw readings to a unit latent vector without fitted parameters.

    The first eight coordinates are interpretable sensor features.  Larger
    dimensions add fixed ternary mixtures and bounded nonlinearities.  Higher
    dimensions therefore add capacity; they do not claim a random-projection
    distance guarantee.
    """

    def __init__(self, dimension=8):
        if dimension not in SUPPORTED_DIMS:
            raise ValueError("dimension must be one of 4, 8, 16, 32")
        self.dimension = dimension
        self._raw = [0.0] * 8

    def encode_into(self, temperature_c, humidity_percent, delta_temperature,
                    delta_humidity, output):
        if len(output) != self.dimension:
            raise ValueError("output length must equal latent dimension")
        temperature_c = _finite(temperature_c, "temperature_c")
        humidity_percent = _finite(humidity_percent, "humidity_percent")
        delta_temperature = _finite(delta_temperature, "delta_temperature")
        delta_humidity = _finite(delta_humidity, "delta_humidity")
        if not -20.0 <= temperature_c <= 80.0:
            raise ValueError("temperature_c is outside DHT operating envelope")
        if not 0.0 <= humidity_percent <= 100.0:
            raise ValueError("humidity_percent must be in [0, 100]")

        temp = _clamp((temperature_c - 27.0) / 10.0, -2.0, 2.0)
        humid = _clamp((humidity_percent - 55.0) / 30.0, -2.0, 2.0)
        dtemp = _clamp(delta_temperature / 2.0, -2.0, 2.0)
        dhumid = _clamp(delta_humidity / 10.0, -2.0, 2.0)
        raw = self._raw
        raw[0] = 1.0
        raw[1] = temp
        raw[2] = humid
        raw[3] = dtemp
        raw[4] = dhumid
        raw[5] = temp * humid
        raw[6] = abs(temp)
        raw[7] = abs(humid)

        for index in range(self.dimension):
            if index < 8:
                value = raw[index]
            else:
                dot = 0.0
                # A fixed ternary feature bank.  The integer expression is
                # deterministic across CPython/MicroPython and stores no matrix.
                for feature in range(8):
                    weight = ((index + 3) * (feature + 5) + index * feature) % 3 - 1
                    dot += weight * raw[feature]
                value = dot / (1.0 + abs(dot))
            output[index] = value

        norm_sq = 0.0
        for value in output:
            norm_sq += value * value
        inverse = 1.0 / math.sqrt(max(norm_sq, 1e-12))
        for index in range(self.dimension):
            output[index] *= inverse
        return output


class LatentPrototypeMemory:
    """Fixed-capacity cosine retrieval over immutable analytic prototypes."""

    def __init__(self, dimension, capacity=8):
        if capacity < 1 or capacity > 32:
            raise ValueError("capacity must be in [1, 32]")
        self.dimension = dimension
        self.capacity = capacity
        self.labels = [None] * capacity
        self.payloads = [None] * capacity
        self.vectors = [[0.0] * dimension for _ in range(capacity)]
        self.count = 0

    def add(self, label, vector, payload):
        if self.count >= self.capacity:
            raise ValueError("prototype memory is full")
        if len(vector) != self.dimension:
            raise ValueError("prototype dimension mismatch")
        slot = self.count
        self.labels[slot] = label
        self.payloads[slot] = payload
        self.vectors[slot][:] = vector
        self.count += 1

    def retrieve(self, query):
        if len(query) != self.dimension or self.count == 0:
            raise ValueError("invalid query or empty memory")
        best_index = -1
        best = -2.0
        second = -2.0
        for slot in range(self.count):
            dot = 0.0
            vector = self.vectors[slot]
            for index in range(self.dimension):
                dot += query[index] * vector[index]
            if dot > best:
                second = best
                best = dot
                best_index = slot
            elif dot > second:
                second = dot
        return best_index, best, best - second

    def space_points(self):
        """Expose the first two latent coordinates for the local diagnostics UI."""
        return [{"label": self.labels[slot], "action": self.payloads[slot],
                 "vector": list(self.vectors[slot])}
                for slot in range(self.count)]


class ModellessLatentEngine:
    """Encode, remember latent state, retrieve, and emit an advisory decision."""

    ANCHORS = (
        ("comfortable", 27.0, 55.0, 0.0, 0.0, "observe"),
        ("humid", 28.0, 82.0, 0.0, 0.0, "dehumidify"),
        ("hot", 36.0, 55.0, 0.0, 0.0, "ventilate"),
        ("hot_humid", 36.0, 82.0, 0.0, 0.0, "ventilate_high"),
        ("rising", 32.0, 60.0, 1.2, 0.0, "early_warning"),
    )

    def __init__(self, dimension=8, state_alpha=0.25):
        state_alpha = _finite(state_alpha, "state_alpha")
        if not 0.0 <= state_alpha < 1.0:
            raise ValueError("state_alpha must be in [0, 1)")
        self.dimension = dimension
        self.state_alpha = state_alpha
        self.encoder = AnalyticSensorEncoder(dimension)
        self.memory = LatentPrototypeMemory(dimension, len(self.ANCHORS))
        self.current = [0.0] * dimension
        self.state = [0.0] * dimension
        self.prototype_scratch = [0.0] * dimension
        self.previous_temperature = None
        self.previous_humidity = None
        self.previous_delta_temperature = 0.0
        self.previous_delta_humidity = 0.0
        self.ready = False
        for label, temp, humid, dtemp, dhumid, action in self.ANCHORS:
            self.encoder.encode_into(temp, humid, dtemp, dhumid,
                                     self.prototype_scratch)
            self.memory.add(label, self.prototype_scratch, action)

    @staticmethod
    def expected_label(temperature_c, humidity_percent, delta_temperature):
        """Independent raw-rule oracle used only to evaluate retrieval quality."""
        if temperature_c >= 34.0 and humidity_percent >= 70.0:
            return "hot_humid"
        if temperature_c >= 34.0:
            return "hot"
        if humidity_percent >= 75.0:
            return "humid"
        if delta_temperature >= 0.6:
            return "rising"
        return "comfortable"

    def observe(self, temperature_c, humidity_percent, elapsed_seconds=2.0, output=None):
        temperature_c = _finite(temperature_c, "temperature_c")
        humidity_percent = _finite(humidity_percent, "humidity_percent")
        elapsed_seconds = _finite(elapsed_seconds, "elapsed_seconds")
        if elapsed_seconds <= 0 or not -20 <= temperature_c <= 80 or not 0 <= humidity_percent <= 100:
            raise ValueError("invalid sensor reading or elapsed time")
        if self.previous_temperature is None:
            delta_temperature = 0.0
            delta_humidity = 0.0
        else:
            delta_temperature = (temperature_c - self.previous_temperature) * 2.0 / elapsed_seconds
            previous_humidity = self.previous_humidity
            if previous_humidity is None:
                delta_humidity = 0.0
            else:
                delta_humidity = (humidity_percent - previous_humidity) * 2.0 / elapsed_seconds
        self.previous_temperature = temperature_c
        self.previous_humidity = humidity_percent
        self.encoder.encode_into(temperature_c, humidity_percent,
                                 delta_temperature, delta_humidity, self.current)

        if not self.ready:
            self.state[:] = self.current
            self.ready = True
        else:
            keep = self.state_alpha
            inject = 1.0 - keep
            norm_sq = 0.0
            for index in range(self.dimension):
                value = keep * self.state[index] + inject * self.current[index]
                self.state[index] = value
                norm_sq += value * value
            inverse = 1.0 / math.sqrt(max(norm_sq, 1e-12))
            for index in range(self.dimension):
                self.state[index] *= inverse

        return self.current_decision(delta_temperature, delta_humidity, output=output)

    def current_decision(self, delta_temperature=0.0, delta_humidity=0.0, output=None):
        """Read current latent state without mutating it (used after thaw)."""
        if not self.ready:
            return {"label": "waiting", "action": "observe", "similarity": None,
                    "margin": None, "confidence": None, "dimension": self.dimension,
                    "delta_temperature": delta_temperature, "delta_humidity": delta_humidity}
        slot, similarity, margin = self.memory.retrieve(self.state)
        confidence = _sigmoid(8.0 * (margin - 0.04))
        result = {} if output is None else output
        result["label"] = self.memory.labels[slot]
        result["action"] = self.memory.payloads[slot]
        result["similarity"], result["margin"] = similarity, margin
        result["confidence"], result["dimension"] = confidence, self.dimension
        result["delta_temperature"], result["delta_humidity"] = delta_temperature, delta_humidity
        return result

    def snapshot(self):
        return {"ready": self.ready, "dimension": self.dimension,
                "state": list(self.state), "prototype_count": self.memory.count,
                "prototypes": self.memory.space_points(),
                "numeric_payload_bytes": (3 * self.dimension
                                            + self.memory.count * self.dimension) * 4}


def _i8(value):
    """Clamp one deterministic fixed-point coordinate to signed INT8."""
    value = int(value)
    return -128 if value < -128 else 127 if value > 127 else value


class Int8SensorEncoder:
    """16-D integer-only hot path for the ESP32-S3 latent experiment.

    Sensor inputs arrive as Python numbers, but after their one-time decimal
    quantisation this encoder uses only integer add, multiply, shift and clamp.
    Its fixed ternary feature bank is deterministic; there are no trained
    weights or nonlinear float functions.
    """

    def __init__(self, dimension=INT8_DIMENSION, humidity_reference_percent=55.0):
        if dimension != INT8_DIMENSION:
            raise ValueError("INT8 encoder requires dimension 16")
        humidity_reference_percent = _finite(
            humidity_reference_percent, "humidity_reference_percent")
        if not 0.0 <= humidity_reference_percent <= 100.0:
            raise ValueError("humidity_reference_percent must be in [0, 100]")
        self.dimension = dimension
        self.humidity_reference_percent = humidity_reference_percent

    def encode_into(self, temperature_c, humidity_percent,
                    delta_temperature, delta_humidity, output,
                    acceleration_temperature=0.0, acceleration_humidity=0.0):
        if len(output) != self.dimension:
            raise ValueError("output length must equal INT8 latent dimension")
        # Decimal sensor units -> bounded Q0 integer features.  The scales are
        # deliberately explicit so the device/host path remains identical.
        temp = _i8(round((_finite(temperature_c, "temperature_c") - 27.0) * 8.0))
        humidity = _i8(round((_finite(humidity_percent, "humidity_percent")
                             - self.humidity_reference_percent) * 2.0))
        delta_t = _i8(round(_finite(delta_temperature, "delta_temperature") * 32.0))
        delta_h = _i8(round(_finite(delta_humidity, "delta_humidity") * 4.0))
        acceleration_t = _i8(round(_finite(
            acceleration_temperature, "acceleration_temperature") * 16.0))
        acceleration_h = _i8(round(_finite(
            acceleration_humidity, "acceleration_humidity") * 2.0))
        raw = (temp, humidity, delta_t, delta_h,
               _i8(abs(temp)), _i8(abs(humidity)), _i8(abs(delta_t)), _i8(abs(delta_h)))
        for index in range(8):
            output[index] = raw[index]
        # The original ternary weight simplifies modulo 3 to
        # (2 * index * (feature + 1)) % 3 - 1. Rows 8..13 therefore
        # repeat three fixed projections twice. Evaluate each once;
        # preserve the original sum, arithmetic shift and saturation exactly.
        dot0 = -(raw[0] + raw[1] + raw[2] + raw[3] + raw[4] + raw[5] + raw[6] + raw[7])
        dot1 = raw[0] - raw[2] + raw[3] - raw[5] + raw[6]
        dot2 = raw[1] - raw[2] + raw[4] - raw[5] + raw[7]
        output[8] = output[11] = _i8(dot2 >> 2)
        output[9] = output[12] = _i8(dot0 >> 2)
        output[10] = output[13] = _i8(dot1 >> 2)
        output[14] = acceleration_t
        output[15] = acceleration_h
        return output


class Int8AssociativeMemory:
    """Bounded nearest-prototype memory with integer EMA updates only."""

    def __init__(self, dimension=INT8_DIMENSION, capacity=INT8_CAPACITY):
        if dimension != INT8_DIMENSION or not 1 <= capacity <= INT8_CAPACITY:
            raise ValueError("invalid INT8 associative-memory shape")
        self.dimension = dimension
        self.capacity = capacity
        self.labels = [None] * capacity
        self.payloads = [None] * capacity
        self.vectors = [[0] * dimension for _ in range(capacity)]
        self.uses = [0] * capacity
        self.count = 0

    def add(self, label, vector, payload):
        if self.count >= self.capacity or len(vector) != self.dimension:
            raise ValueError("invalid INT8 memory insert")
        slot = self.count
        self.labels[slot] = label
        self.payloads[slot] = payload
        self.vectors[slot][:] = [_i8(value) for value in vector]
        self.count += 1

    def retrieve(self, query):
        if len(query) != self.dimension or self.count == 0:
            raise ValueError("invalid query or empty INT8 memory")
        best_slot, best_score, second_score = -1, -(1 << 62), -(1 << 62)
        for slot in range(self.count):
            # Negative squared distance avoids sqrt/division while preserving
            # nearest-prototype ordering in this bounded, fixed-scale space.
            score = 0
            vector = self.vectors[slot]
            for index in range(self.dimension):
                delta = query[index] - vector[index]
                score -= delta * delta
            if score > best_score:
                second_score, best_score, best_slot = best_score, score, slot
            elif score > second_score:
                second_score = score
        return best_slot, best_score, best_score - second_score

    def space_points(self):
        """Expose bounded prototype vectors for the local diagnostics UI."""
        return [{"label": self.labels[slot], "action": self.payloads[slot],
                 "vector": list(self.vectors[slot])}
                for slot in range(self.count)]

    def update(self, slot, query):
        """Integer EMA: retain 7/8 of an assigned semantic slot."""
        vector = self.vectors[slot]
        for index in range(self.dimension):
            vector[index] = _i8((7 * vector[index] + query[index]) >> 3)
        self.uses[slot] += 1


class Int8AssociativeLatentEngine:
    """16-D fixed-point latent state plus an eight-slot associative memory.

    This is an experimental modelless runtime.  It supplies the same public
    decision shape as ``ModellessLatentEngine`` so transport and safety wiring
    can be compared fairly.  Physical fan/alarm decisions remain raw-threshold
    controls in ``main.py``.
    """

    ANCHORS = ModellessLatentEngine.ANCHORS + (
        ("falling", 29.0, 60.0, -1.2, 0.0, "cooling_trend"),
    )

    def __init__(self, state_alpha=0.5, adaptive_memory=False,
                 trajectory_gate=False, trajectory_gate_threshold=2.0,
                 humidity_reference_percent=55.0):
        self.dimension = INT8_DIMENSION
        self.state_alpha = _finite(state_alpha, "state_alpha")
        if not 0.0 <= self.state_alpha < 1.0:
            raise ValueError("state_alpha must be in [0, 1)")
        if self.state_alpha not in (0.0, 0.5, 0.875):
            raise ValueError("INT8 state_alpha is 0.0, 0.5, or 0.875")
        self.adaptive_memory = bool(adaptive_memory)
        self.trajectory_gate = bool(trajectory_gate)
        self.trajectory_gate_threshold = _finite(
            trajectory_gate_threshold, "trajectory_gate_threshold")
        if self.trajectory_gate_threshold <= 0.0:
            raise ValueError("trajectory_gate_threshold must be positive")
        self.encoder = Int8SensorEncoder(
            humidity_reference_percent=humidity_reference_percent)
        self.humidity_reference_percent = self.encoder.humidity_reference_percent
        self.state_is_int8 = True
        self.current = [0] * self.dimension
        self.state = [0] * self.dimension
        self.memory = Int8AssociativeMemory()
        self.prototype_scratch = [0] * self.dimension
        for label, temperature, humidity, delta_t, delta_h, action in self.ANCHORS:
            # A trajectory anchor represents an onset, where acceleration and
            # delta have the same signed direction.  Steady anchors retain a
            # zero trajectory coordinate.
            self.encoder.encode_into(temperature, humidity, delta_t, delta_h,
                                     self.prototype_scratch, delta_t, delta_h)
            self.memory.add(label, self.prototype_scratch, action)
        self.ready = False
        self.previous_temperature = None
        self.previous_humidity = None
        self.previous_delta_temperature = 0.0
        self.previous_delta_humidity = 0.0

    def observe(self, temperature_c, humidity_percent, elapsed_seconds=2.0, output=None):
        temperature_c = _finite(temperature_c, "temperature_c")
        humidity_percent = _finite(humidity_percent, "humidity_percent")
        if not -20.0 <= temperature_c <= 80.0 or not 0.0 <= humidity_percent <= 100.0:
            raise ValueError("sensor reading outside supported range")
        elapsed_seconds = _finite(elapsed_seconds, "elapsed_seconds")
        if elapsed_seconds <= 0:
            raise ValueError("elapsed_seconds must be positive")
        factor = 2.0 / elapsed_seconds  # anchors use a nominal two-second interval
        delta_t = 0.0 if self.previous_temperature is None else (temperature_c - self.previous_temperature)*factor
        delta_h = 0.0 if self.previous_humidity is None else (humidity_percent - self.previous_humidity)*factor
        acceleration_t = (delta_t - self.previous_delta_temperature)*factor
        acceleration_h = (delta_h - self.previous_delta_humidity)*factor
        self.previous_temperature, self.previous_humidity = temperature_c, humidity_percent
        self.previous_delta_temperature, self.previous_delta_humidity = delta_t, delta_h
        self.encoder.encode_into(temperature_c, humidity_percent, delta_t, delta_h,
                                 self.current, acceleration_t, acceleration_h)
        trajectory_gate_applied = self.trajectory_gate and (
            abs(acceleration_t) >= self.trajectory_gate_threshold or
            abs(acceleration_h) >= self.trajectory_gate_threshold)
        if not self.ready:
            self.state[:] = self.current
            self.ready = True
        elif self.state_alpha == 0.0 or trajectory_gate_applied:
            self.state[:] = self.current
        elif self.state_alpha == 0.5:
            for index in range(self.dimension):
                self.state[index] = _i8((self.state[index] + self.current[index]) >> 1)
        else:
            for index in range(self.dimension):
                self.state[index] = _i8((7 * self.state[index] + self.current[index]) >> 3)
        result = self.current_decision(delta_t, delta_h, update_memory=True, output=output)
        result["acceleration_temperature"] = acceleration_t
        result["acceleration_humidity"] = acceleration_h
        result["trajectory_gate_applied"] = trajectory_gate_applied
        return result

    def current_decision(self, delta_temperature=0.0, delta_humidity=0.0,
                         update_memory=False, output=None):
        if not self.ready:
            return {"label": "waiting", "action": "observe", "similarity": None,
                    "margin": None, "confidence": None, "dimension": self.dimension,
                    "delta_temperature": delta_temperature, "delta_humidity": delta_humidity,
                    "memory_slots_used": self.memory.count}
        slot, score, margin = self.memory.retrieve(self.state)
        # Retrieval/update is integer-only.  This bounded conversion is UI
        # reporting only, not a calibrated probability or control decision.
        confidence = max(0.0, min(1.0, margin / 4096.0))
        # Seeded labels are semantic anchors, not online-trained weights.
        # Keeping them frozen prevents a long hot interval from moving the
        # "comfortable" prototype until its label becomes false.
        if update_memory and self.adaptive_memory:
            self.memory.update(slot, self.state)
        result = {} if output is None else output
        result["label"], result["action"] = self.memory.labels[slot], self.memory.payloads[slot]
        result["similarity"], result["margin"] = score, margin
        result["confidence"], result["dimension"] = confidence, self.dimension
        result["delta_temperature"], result["delta_humidity"] = delta_temperature, delta_humidity
        result["memory_slots_used"], result["memory_slot"] = self.memory.count, slot
        return result

    def snapshot(self):
        return {"ready": self.ready, "dimension": self.dimension,
                "state": list(self.state), "prototype_count": self.memory.count,
                "memory_slots_used": self.memory.count,
                "prototypes": self.memory.space_points(),
                "adaptive_memory": self.adaptive_memory,
                "humidity_reference_percent": self.humidity_reference_percent,
                "trajectory_gate": self.trajectory_gate,
                "trajectory_gate_threshold": self.trajectory_gate_threshold,
                "numeric_payload_bytes": self.dimension + self.memory.count * self.dimension,
                "associative_memory_bytes": self.memory.capacity * self.dimension + self.memory.capacity * 3}
