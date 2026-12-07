"""Crash-tolerant frozen-state snapshots for the educational latent runtime.

This is an explicit, low-frequency freeze/thaw operation; it never writes flash
from the sensor hot path.  Two alternating slots retain the last valid snapshot
when power fails or a write is corrupted.  The MicroPython firmware exposes only
SHA-256, so this is deliberately *not* a BLAKE3-compatible production envelope.
"""

import hashlib
import math
import os
import struct
import json


MAGIC = b"KGLS"
VERSION = 3
# Increment whenever named latent anchors or their encoding semantics change.
# A frozen state has meaning only relative to this immutable anchor set.
ANCHOR_SCHEMA = 4
HASH_BYTES = 32
PREFIX = "<4sBBBBI"
HEADER_V1 = "<4sBBBBIddd"
HEADER_V2 = "<4sBBBBIddddd"
PREFIX_BYTES = struct.calcsize(PREFIX)
HEADER_V1_BYTES = struct.calcsize(HEADER_V1)
HEADER_V2_BYTES = struct.calcsize(HEADER_V2)
FLAG_READY = 1
FLAG_PREVIOUS = 2


def _identity(engine):
    return {"kind": "int8" if getattr(engine, "state_is_int8", False) else "float",
            "humidity_reference": getattr(engine, "humidity_reference_percent", 55.0),
            "trajectory_gate": getattr(engine, "trajectory_gate", False),
            "trajectory_threshold": getattr(engine, "trajectory_gate_threshold", 2.0),
            "time_basis_seconds": 2.0}


class SnapshotError(ValueError):
    pass


def _paths(base_path):
    return (base_path + ".0", base_path + ".1")


def _finite(value, field):
    if not math.isfinite(value):
        raise SnapshotError(field + " is not finite")
    return value


def _encode(engine, generation):
    if getattr(engine, "adaptive_memory", False):
        raise SnapshotError("freeze requires immutable named anchors")
    if generation < 0 or generation > 0xFFFFFFFF:
        raise SnapshotError("generation is outside u32")
    flags = (FLAG_READY if engine.ready else 0)
    has_previous = engine.previous_temperature is not None
    if has_previous != (engine.previous_humidity is not None):
        raise SnapshotError("previous sensor fields disagree")
    if has_previous:
        flags |= FLAG_PREVIOUS
        previous_temperature = _finite(engine.previous_temperature, "previous_temperature")
        previous_humidity = _finite(engine.previous_humidity, "previous_humidity")
    else:
        previous_temperature = 0.0
        previous_humidity = 0.0
    previous_delta_temperature = _finite(
        getattr(engine, "previous_delta_temperature", 0.0),
        "previous_delta_temperature")
    previous_delta_humidity = _finite(
        getattr(engine, "previous_delta_humidity", 0.0),
        "previous_delta_humidity")
    values = [_finite(value, "state") for value in engine.state]
    if len(values) != engine.dimension:
        raise SnapshotError("state dimension mismatch")
    payload = struct.pack(HEADER_V2, MAGIC, VERSION, ANCHOR_SCHEMA,
                          engine.dimension, flags, generation,
                          _finite(engine.state_alpha, "state_alpha"),
                          previous_temperature, previous_humidity,
                          previous_delta_temperature, previous_delta_humidity)
    payload += struct.pack("<" + "d" * engine.dimension, *values)
    metadata = {"identity": _identity(engine)}
    if hasattr(engine, "baseline"):
        metadata["baseline"] = engine.baseline.snapshot()
    if hasattr(engine, "ngram"):
        metadata["ngram"] = engine.ngram.snapshot()
    payload += json.dumps(metadata).encode("utf-8")
    return payload + hashlib.sha256(payload).digest()


def _decode(blob, expected_dimension):
    if len(blob) < PREFIX_BYTES + HASH_BYTES:
        raise SnapshotError("snapshot is truncated")
    payload, checksum = blob[:-HASH_BYTES], blob[-HASH_BYTES:]
    if hashlib.sha256(payload).digest() != checksum:
        raise SnapshotError("snapshot SHA-256 mismatch")
    magic, version, schema, dimension, flags, generation = struct.unpack(
        PREFIX, payload[:PREFIX_BYTES])
    if magic != MAGIC or version != VERSION or schema != ANCHOR_SCHEMA:
        raise SnapshotError("unsupported snapshot schema")
    if version == 1:
        header, header_bytes = HEADER_V1, HEADER_V1_BYTES
    else:
        header, header_bytes = HEADER_V2, HEADER_V2_BYTES
    if len(payload) < header_bytes:
        raise SnapshotError("snapshot is truncated")
    values_header = struct.unpack(header, payload[:header_bytes])
    alpha, previous_t, previous_h = values_header[6:9]
    if version == 1:
        previous_delta_t, previous_delta_h = 0.0, 0.0
    else:
        previous_delta_t, previous_delta_h = values_header[9:11]
    if dimension != expected_dimension:
        raise SnapshotError("snapshot dimension does not match engine")
    expected_bytes = header_bytes + dimension * 8
    if len(payload) <= expected_bytes:
        raise SnapshotError("snapshot length does not match dimension")
    try:
        metadata = json.loads(payload[expected_bytes:].decode("utf-8"))
        identity = metadata["identity"]
        if identity["kind"] not in ("int8", "float"):
            raise ValueError("invalid engine kind")
        if "baseline" in metadata:
            from runtime_policy import GuardedBaseline
            GuardedBaseline().restore(metadata["baseline"])
        if "ngram" in metadata:
            from ngram_runtime import BoundedNGram
            BoundedNGram(order=3, capacity=64, decay_every=128).restore(metadata["ngram"])
    except (ValueError, KeyError, TypeError) as exc:
        raise SnapshotError("invalid snapshot metadata: " + str(exc))
    if flags & ~(FLAG_READY | FLAG_PREVIOUS):
        raise SnapshotError("snapshot flags are invalid")
    if not 0.0 <= alpha < 1.0:
        raise SnapshotError("snapshot state_alpha is invalid")
    state = list(struct.unpack("<" + "d" * dimension, payload[header_bytes:expected_bytes]))
    for value in state:
        _finite(value, "state")
        if identity["kind"] == "int8" and (value != int(value) or not -128 <= value <= 127):
            raise SnapshotError("invalid INT8 state")
        if identity["kind"] == "float" and abs(value) > 1.000001:
            raise SnapshotError("invalid normalized state")
    if identity["kind"] == "int8" and alpha not in (0.0, 0.5, 0.875):
        raise SnapshotError("invalid INT8 alpha")
    if identity["kind"] == "float" and flags & FLAG_READY:
        if abs(sum(value*value for value in state)-1.0) > 0.0001:
            raise SnapshotError("snapshot state is not a unit vector")
    previous = bool(flags & FLAG_PREVIOUS)
    if previous:
        _finite(previous_t, "previous_temperature")
        _finite(previous_h, "previous_humidity")
        if not -20 <= previous_t <= 80 or not 0 <= previous_h <= 100:
            raise SnapshotError("snapshot sensor history out of range")
    _finite(previous_delta_t, "previous_delta_temperature")
    _finite(previous_delta_h, "previous_delta_humidity")
    return {"generation": generation, "ready": bool(flags & FLAG_READY),
            "state_alpha": alpha, "state": state,
            "previous_temperature": previous_t if previous else None,
            "previous_humidity": previous_h if previous else None,
            "previous_delta_temperature": previous_delta_t,
            "previous_delta_humidity": previous_delta_h,
            "metadata": metadata, "bytes": len(blob), "integrity": "sha256"}


def _read(path, dimension):
    with open(path, "rb") as source:
        blob = source.read(4097)
        if len(blob) > 4096:
            raise SnapshotError("snapshot exceeds bounded envelope")
        return _decode(blob, dimension)


def inspect(base_path, dimension):
    """Return all valid slots; corrupt/missing slots are deliberately omitted."""
    valid = []
    for slot, path in enumerate(_paths(base_path)):
        try:
            item = _read(path, dimension)
            item["slot"] = slot
            valid.append(item)
        except (OSError, SnapshotError):
            pass
    return valid


def freeze(engine, base_path):
    """Write the next generation to the inactive slot, then verify it in place."""
    existing = inspect(base_path, engine.dimension)
    generation = 0 if not existing else max(item["generation"] for item in existing) + 1
    slot = generation & 1
    path = _paths(base_path)[slot]
    blob = _encode(engine, generation)
    with open(path, "wb") as target:
        target.write(blob)
        try:
            target.flush()
        except AttributeError:
            pass
    try:
        os.sync()
    except AttributeError:
        pass
    verified = _read(path, engine.dimension)
    if verified["generation"] != generation:
        raise SnapshotError("written generation did not verify")
    verified["slot"] = slot
    return verified


def thaw(engine, base_path):
    """Restore the newest valid slot, retaining engine state if neither is valid."""
    candidates = [item for item in inspect(base_path, engine.dimension)
                  if item["metadata"]["identity"] == _identity(engine)]
    if not candidates:
        return None
    chosen = max(candidates, key=lambda item: item["generation"])
    state = chosen["state"]
    if getattr(engine, "state_is_int8", False):
        state = [int(value) for value in state]
    engine.state[:] = state
    engine.ready = chosen["ready"]
    engine.state_alpha = chosen["state_alpha"]
    engine.previous_temperature = chosen["previous_temperature"]
    engine.previous_humidity = chosen["previous_humidity"]
    engine.previous_delta_temperature = chosen["previous_delta_temperature"]
    engine.previous_delta_humidity = chosen["previous_delta_humidity"]
    if hasattr(engine, "baseline") and "baseline" in chosen["metadata"]:
        engine.baseline.restore(chosen["metadata"]["baseline"])
    if hasattr(engine, "ngram") and "ngram" in chosen["metadata"]:
        engine.ngram.restore(chosen["metadata"]["ngram"])
    # Monotonic clocks do not survive reboot. Keep snapshot history for offline
    # replay, but firmware clears derivatives before its first physical sample.
    return chosen
