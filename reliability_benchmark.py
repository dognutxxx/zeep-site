"""Host evidence generator. Optional read-only replay of live board readings.

python reliability_benchmark.py --out results/reliability_host.json
python reliability_benchmark.py --live-url http://127.0.0.1:8765 --out results/reliability_live_replay.json
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import random
import statistics
import time
import tracemalloc
from urllib.request import urlopen

from lab import Lab
from latent_engine import Int8AssociativeLatentEngine, ModellessLatentEngine, reject_decision


def summary(values):
    values = sorted(values)
    return {"n": len(values), "median_us": statistics.median(values),
            "p99_us": values[math.ceil(.99*len(values))-1], "max_us": values[-1]}


def run(live_url=None):
    report = {"runtime": "CPython host", "energy": "not_measured",
              "scope": "engineering fixtures and boundedness; not field accuracy or MCU latency"}
    quality = []
    for mode in ('float', 'int8'):
        rng = random.Random(20260912)
        known_ok = unknown_ok = 0
        for i in range(200):
            label, t, h, _, _, _ = ModellessLatentEngine.ANCHORS[i % 4]
            engine = Int8AssociativeLatentEngine(state_alpha=0) if mode == 'int8' else ModellessLatentEngine(8, state_alpha=0)
            decision = reject_decision(engine.observe(t+rng.uniform(-.2,.2), h+rng.uniform(-.5,.5)), mode=='int8')
            known_ok += decision['label'] == label
            engine = Int8AssociativeLatentEngine() if mode == 'int8' else ModellessLatentEngine(8)
            decision = reject_decision(engine.observe(rng.uniform(-20,-10), rng.uniform(0,10)), mode=='int8')
            unknown_ok += decision['label'] == 'unknown'
        quality.append({"mode": mode, "known_correct": known_ok, "known_count": 200,
                        "cold_dry_unknown_rejected": unknown_ok, "unknown_count": 200})
    report['rejection_fixture'] = quality
    arms = []
    for reuse in (False, True):
        engine = Int8AssociativeLatentEngine()
        output = {} if reuse else None
        durations = []
        digest = hashlib.sha256()
        for i in range(3000):
            start = time.perf_counter_ns()
            result = engine.observe(27+(i%7)*.1, 55, output=output)
            durations.append((time.perf_counter_ns()-start)/1000)
            digest.update(json.dumps(result, sort_keys=True).encode())
        arms.append({"reuse": reuse, "timing": summary(durations), "digest": digest.hexdigest()})
    report['decision_buffer_ab'] = arms
    report['decision_buffer_equivalent'] = arms[0]['digest'] == arms[1]['digest']
    lab = Lab(dht_available=True, latent_mode='int8_associative')
    durations = []
    sensor = {"temperature_c": 27.0, "humidity_percent": 55.0}
    for i in range(3000):
        sensor['temperature_c'] = 27+(i%3)*.01
        start = time.perf_counter_ns()
        lab.step(sensor=sensor)
        durations.append((time.perf_counter_ns()-start)/1000)
    report['lab_step'] = summary(durations)
    tracemalloc.start()
    for i in range(3000):
        sensor['temperature_c'] = 27+(i%3)*.01
        lab.step(sensor=sensor)
    before = tracemalloc.get_traced_memory()[0]
    for i in range(3000):
        sensor['temperature_c'] = 27+(i%3)*.01
        lab.step(sensor=sensor)
    after, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    report['bounded_state'] = {"history_rows": len(lab.history), "retained_events": len(lab.events),
                               "retained_heap_growth_bytes": after-before, "traced_peak_bytes": peak,
                               "samples": lab.tick, "max_sampled_reconstruction_error": lab.max_error,
                               "logical_events": lab.event_sequence,
                               "ngram_entries": lab.sequence["entries"],
                               "ngram_decays": lab.ngram.decays,
                               "ngram_evictions": lab.ngram.evictions}
    if live_url:
        raw, replay = [], Lab(dht_available=True, latent_mode='int8_associative', latent_humidity_reference_percent=38)
        deadline = time.monotonic()+50
        previous = None
        while len(raw) < 20 and time.monotonic() < deadline:
            with urlopen(live_url+'/api/state', timeout=3) as response:
                state = json.load(response)
            if state.get('samples') != previous:
                if not state.get('on_device') or state.get('source') != 'dht11':
                    raise ValueError('live endpoint is not a physical DHT source')
                stamp = int(time.monotonic()*1000)
                replay.step(sensor=state['sensor'], timestamp_ms=stamp)
                raw.append({"host_received_ms": stamp, "board_samples": state['samples'],
                            "sensor": state['sensor'], "new_label": replay.latent['label'],
                            "new_safety_level": replay.safety.level})
                previous = state['samples']
            time.sleep(.3)
        report['live_replay'] = {"scope": "physical sensor readings replayed on CPython; running board firmware unchanged",
                                  "readings": raw, "count": len(raw)}
    files = ('core.py', 'lab.py', 'main.py', 'latent_engine.py', 'latent_snapshot.py',
             'runtime_policy.py', 'ngram_runtime.py', 'event_delivery.py', 'reliability_benchmark.py')
    report['source_sha256'] = {f: hashlib.sha256(Path(__file__).with_name(f).read_bytes()).hexdigest() for f in files}
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', required=True)
    parser.add_argument('--live-url')
    args = parser.parse_args()
    result = run(args.live_url)
    Path(args.out).write_text(json.dumps(result, indent=2)+'\n', encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k not in ('source_sha256', 'live_replay')}, indent=2))
    if 'live_replay' in result:
        print('Physical readings replayed on host:', result['live_replay']['count'])
