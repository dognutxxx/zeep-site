"""Record continuous raw windows from firmware or desktop; detect missing samples."""
import argparse
import csv
import json
import time
from urllib.request import urlopen


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--url', default='http://192.168.4.1')
    p.add_argument('--seconds', type=float, default=60)
    p.add_argument('--out', default='device_trace.csv')
    args = p.parse_args()
    if args.seconds <= 0:
        p.error('--seconds must be positive')
    last = None
    source_key = None
    missing = 0
    count = 0
    deadline = time.monotonic() + args.seconds
    # Exclusive creation prevents accidentally replacing an earlier experiment.
    with open(args.out, 'x', newline='', encoding='utf-8') as handle:
        writer = csv.writer(handle)
        writer.writerow(['runtime', 'source', 'scenario', 'sample', 'value',
                         'reconstructed', 'alarm', 'logical_send', 'received_unix_s'])
        while time.monotonic() < deadline:
            with urlopen(args.url.rstrip('/') + '/api/state', timeout=3) as response:
                state = json.load(response)
            key = (state['runtime'], state['source'], state['scenario'])
            if source_key is not None and key != source_key:
                raise RuntimeError('Source/scenario changed: start a new capture file')
            source_key = key
            if last is not None and state['samples'] <= last:
                raise RuntimeError('Experiment reset: start a new capture file')
            received = time.time()
            for row in state['history']:
                if last is not None and row[0] <= last:
                    continue
                if last is not None:
                    missing += row[0] - last - 1
                writer.writerow([*key, *row, received])
                last = row[0]
                count += 1
            handle.flush()
            time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    print(json.dumps({'rows': count, 'missing_samples_after_first_window': missing,
                      'file': args.out, 'complete': missing == 0}))
    if missing:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
