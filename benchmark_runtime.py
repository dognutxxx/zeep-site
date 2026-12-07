"""Run via mpremote: deterministic on-device compute benchmark, no sensor I/O."""
import gc
import hashlib
import json
import sys
import time
from lab import Lab

assert sys.implementation.name == 'micropython'
lab = Lab(dht_available=True, latent_mode='int8_associative',
          latent_state_alpha=.5, latent_trajectory_gate=True)
rows = [{'temperature_c': 24 + i % 17, 'humidity_percent': 35 + i * 7 % 56}
        for i in range(64)]
for i in range(128):
    lab.step(sensor=rows[i % 64])
gc.collect()
times = []
digest = hashlib.sha256()
for i in range(1000):
    start = time.ticks_us()
    lab.step(sensor=rows[i % 64])
    times.append(time.ticks_diff(time.ticks_us(), start))
    digest.update(json.dumps([lab.latent, lab.latent_engine.state,
                              lab.anomaly, lab.telemetry, lab.karc_prediction]).encode())
times.sort()
print(json.dumps({'scope': 'Lab.step on ESP32-S3, deterministic synthetic sensor inputs, no sensor I/O',
                  'samples': len(times), 'median_us': (times[499]+times[500])/2,
                  'p99_us': times[989], 'max_us': times[-1],
                  'output_sha256': digest.digest().hex()}))
