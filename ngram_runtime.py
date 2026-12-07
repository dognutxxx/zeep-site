"""Bounded symbolic N-gram memory for sensor-state transitions.

This is a deterministic transition counter, not a neural model and not a
probability claim. It stores at most ``capacity`` keys and decays counts by
half at a fixed interval. Counts are observations, not mutable neural weights.
"""


class BoundedNGram:
    def __init__(self, order=3, capacity=64, decay_every=128):
        if order not in (2, 3):
            raise ValueError("order must be 2 or 3")
        if capacity < 4 or capacity > 256 or decay_every < 8:
            raise ValueError("invalid bounded N-gram configuration")
        self.order = order
        self.capacity = capacity
        self.decay_every = decay_every
        self.counts = {}
        self.totals = {}
        self.history = [None] * (order - 1)
        self.observations = 0
        self.evictions = 0
        self.decays = 0

    @staticmethod
    def _token(token):
        if not isinstance(token, str) or not token or len(token) > 48:
            raise ValueError("token must be a non-empty bounded string")
        if any(ord(char) > 127 for char in token):
            raise ValueError("token must be ASCII for deterministic device storage")
        return token

    def _keys(self, token):
        prior = [item for item in self.history if item is not None]
        keys = []
        for width in range(1, min(self.order - 1, len(prior)) + 1):
            context = tuple(prior[-width:])
            keys.append((context, token))
        return keys

    def observe(self, token):
        token = self._token(token)
        keys = self._keys(token)
        best_count = 0
        best_total = 0
        best_context = None
        for context, key_token in keys:
            total = self.totals.get(context, 0)
            count = self.counts.get((context, key_token), 0)
            if total > best_total:
                best_count, best_total, best_context = count, total, context
        known = best_total > 0
        # 0 = repeated transition, 1 = unseen transition after known context.
        surprise = 1.0 if not known else 1.0 - (best_count / float(best_total))
        if known and best_count == 0:
            surprise = 1.0
        for context, key_token in keys:
            key = (context, key_token)
            if key not in self.counts and len(self.counts) >= self.capacity:
                self._evict_one()
            self.counts[key] = self.counts.get(key, 0) + 1
            self.totals[context] = self.totals.get(context, 0) + 1
        self.history = (self.history + [token])[-(self.order - 1):]
        self.observations += 1
        if self.observations % self.decay_every == 0:
            self._decay()
        return {"token": token, "context": list(best_context or ()),
                "known": known, "surprise": round(surprise, 6),
                "transition": "known" if known and best_count else "novel",
                "observations": self.observations,
                "entries": len(self.counts)}

    def _evict_one(self):
        if not self.counts:
            return
        key = min(self.counts, key=self.counts.get)
        context, token = key
        del self.counts[key]
        total = self.totals.get(context, 0) - 1
        if total <= 0:
            self.totals.pop(context, None)
        else:
            self.totals[context] = total
        self.evictions += 1

    def _decay(self):
        for key in list(self.counts):
            count = self.counts[key] >> 1
            if count == 0:
                context = key[0]
                del self.counts[key]
                total = self.totals.get(context, 0) - 1
                if total <= 0:
                    self.totals.pop(context, None)
                else:
                    self.totals[context] = total
            else:
                self.counts[key] = count
        for context in list(self.totals):
            total = self.totals[context] >> 1
            if total:
                self.totals[context] = total
            else:
                self.totals.pop(context, None)
        self.decays += 1

    def snapshot(self):
        return {"order": self.order, "capacity": self.capacity,
                "decay_every": self.decay_every, "history": list(self.history),
                "observations": self.observations, "entries": len(self.counts),
                "evictions": self.evictions, "decays": self.decays,
                "counts": [[list(context), token, count]
                           for (context, token), count in self.counts.items()]}

    def restore(self, record):
        if (record.get("order") != self.order or record.get("capacity") != self.capacity
                or record.get("decay_every") != self.decay_every):
            raise ValueError("N-gram schema mismatch")
        counts = record.get("counts", [])
        if len(counts) > self.capacity:
            raise ValueError("N-gram snapshot exceeds capacity")
        self.counts.clear()
        self.totals.clear()
        for context, token, count in counts:
            if not isinstance(count, int) or count < 1:
                raise ValueError("invalid N-gram count")
            context = tuple(self._token(item) for item in context)
            token = self._token(token)
            self.counts[(context, token)] = count
            self.totals[context] = self.totals.get(context, 0) + count
        history = record.get("history", [])
        if len(history) != self.order - 1:
            raise ValueError("invalid N-gram history")
        self.history = [None if item is None else self._token(item) for item in history]
        self.observations = int(record.get("observations", 0))
        self.evictions = int(record.get("evictions", 0))
        self.decays = int(record.get("decays", 0))

