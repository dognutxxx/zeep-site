"""Host-side ordered retry cursor and measured HTTP body-byte accounting.

Events are encoded at one of three tiers. This extends the board's existing
EventGate; it never changes which events are emitted or the raw safety policy.
"""
import time


DETAILED_REASONS = frozenset(("alarm_raised", "alarm_cleared", "actuator_feedback",
                              "sensor_fault", "sensor_quality_changed", "safety_transition"))


def telemetry_tier(reason):
    """Return the smallest audit payload that preserves this event's meaning."""
    if reason == "heartbeat":
        return "compact"
    if reason in DETAILED_REASONS:
        return "detailed"
    return "standard"


class EventDelivery:
    def __init__(self):
        self.session = None
        self.sequence = 0
        self.bytes_attempted = 0
        self.bytes_sent = 0
        self.requests = 0
        self.failures = 0
        self.gaps = 0
        self.max_observed_delivery_ms = 0
        self._pending = None

    @staticmethod
    def encode_events(events, timestamp_ns=None, tier_override=None):
        """Encode event records as Influx line protocol without sending them.

        `tier_override="detailed"` is used only by the benchmark's deliberately
        expensive every-sample baseline. Normal delivery trusts the tier chosen
        by the board (or derives it for records produced by older firmware).
        """
        stamp = time.time_ns() if timestamp_ns is None else timestamp_ns
        rows = []
        for event in events:
            sensor = event["sensor"]
            tier = tier_override or event.get("telemetry_tier") or telemetry_tier(event["reason"])
            fields = ['sequence=%di' % event['sequence'],
                      'source_timestamp_ms=%di' % event['timestamp_ms'],
                      'alarm=%s' % str(bool(event['alarm'])).lower(),
                      'safety_level=%di' % event['safety_level'],
                      'latent_label="%s"' % event['label'],
                      'logical_reason="%s"' % event['reason'],
                      'telemetry_tier="%s"' % tier,
                      'quality="%s"' % event['quality'],
                      'samples=%di' % event.get('sample', event['sequence']),
                      'logical_messages=%di' % event.get('logical_messages', event['sequence']),
                      'logical_send=true']
            # This remains in compact heartbeats: an operator needs to know the
            # latest actuator evidence even while the rest of the fault payload
            # is intentionally withheld.
            feedback = event.get('fan_feedback') or {}
            fields.append('fan_feedback_status="%s"' % feedback.get('status', 'unknown'))
            for name in ('temperature_c', 'humidity_percent'):
                if sensor.get(name) is not None:
                    fields.append('%s=%s' % (name, float(sensor[name])))
            if tier != "compact":
                sequence = event.get('ngram') or {}
                fields.extend(['sequence_surprise=%s' % float(sequence.get('surprise') or 0),
                               'sequence_transition="%s"' % sequence.get('transition', 'unknown'),
                               'anomaly_score=%s' % float(event.get('anomaly_score') or 0),
                               'max_error=%s' % float(event.get('max_error', 0))])
            if tier == "detailed":
                latent_state = event.get('latent_state')
                if latent_state is not None:
                    for index, value in enumerate(latent_state):
                        fields.append('latent_%di=%s' % (index, float(value)))
            rows.append(('iot_reading,device=esp32-s3,source=dht11 %s %d' %
                         (','.join(fields), stamp)).encode())
            runtime = event.get('runtime')
            if runtime and tier != "compact":
                fields = ['last_%s=%di' % (key, runtime[key])
                          for key in ('inference_us', 'pipeline_us', 'sensor_read_us')]
                fields.append('latent_dimension=%di' % runtime['dimension'])
                rows.append(('latent_rnd,device=esp32-s3,engine=%s,source=dht11 %s %d' %
                             (runtime['mode'], ','.join(fields), stamp)).encode())
        return b'\n'.join(rows)

    def deliver(self, state, send):
        session = state.get("event_session")
        if session != self.session:
            self.session, self.sequence, self._pending = session, 0, None
        events = state.get("telemetry_events", [])
        if self._pending is None:
            pending = [e for e in events if e["sequence"] > self.sequence]
            if not pending:
                return
            gap = max(0, pending[0]['sequence'] - self.sequence - 1)
            # Retain identical bytes/timestamps across retries: Influx can
            # overwrite the same points if an acknowledgement was lost.
            sample_timestamp_ms = state.get('sample_timestamp_ms')
            # Directly after a board reboot the first serial state can carry
            # no monotonic timestamp yet.  The event is still valid; only its
            # observed queue age is unavailable.
            age = (0 if sample_timestamp_ms is None else
                   max(0, int(sample_timestamp_ms) - pending[0]['timestamp_ms']))
            self._pending = (self.encode_events(pending), pending[-1]['sequence'], gap,
                             time.monotonic(), age)
        body, sequence, gap, started, age = self._pending
        self.requests += 1
        self.bytes_attempted += len(body)
        try:
            send(body)
        except OSError:
            self.failures += 1
            raise
        self.bytes_sent += len(body)
        self.gaps += gap
        self.sequence = sequence
        self.max_observed_delivery_ms = max(self.max_observed_delivery_ms,
                                            age + int((time.monotonic()-started)*1000))
        self._pending = None

    def snapshot(self):
        return {"bytes_attempted": self.bytes_attempted, "bytes_sent": self.bytes_sent,
                "requests": self.requests, "failures": self.failures, "gaps": self.gaps,
                "max_observed_delivery_ms": self.max_observed_delivery_ms,
                "scope": "HTTP body bytes; observed queue age plus retry/HTTP time; excludes poll delay"}
