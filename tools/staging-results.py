#!/usr/bin/env python3
"""Summarise completed full-frame samples, excluding warmup and failed flips.

Give one capture directory, or a DMA capture and a CPU capture to compare them.
"""
import pathlib
import re
import statistics
import sys

pattern = re.compile(r'staging-bench rows=(\d+) frame_bytes=(\d+) '
                     r'dma_bytes=(\d+) batches=(\d+) upload_us=(\d+) '
                     r'flip_us=(\d+) ok=(\d+)')
expected = {tuple(sorted(['4', '8', '16', '32', '64', '96', '128'] * 2)),
            ('cpu',) * 4}
groups = {}
invalid = not sys.argv[1:]
for directory in map(pathlib.Path, sys.argv[1:]):
    logs = sorted(directory.glob('phase-*.log'))
    if tuple(sorted(log.stem.split('-')[-1] for log in logs)) not in expected:
        print(f'UNVERIFIED: {directory}: missing or unexpected phases')
        invalid = True
    for log in logs:
        samples = [tuple(map(int, match.groups()))
                   for match in pattern.finditer(log.read_text())]
        label = log.stem.split('-')[-1]
        if label == 'cpu':
            valid = [s for s in samples if s[2] == 0 and s[3] == 0 and s[6] == 1]
        else:
            rows = int(label)
            valid = [s for s in samples if s[0] == rows and s[1] == s[2]
                     and s[6] == 1
                     and s[3] == (s[1] + rows * 4096 - 1) // (rows * 4096)]
        if len(valid) < 30 or any(s[6] != 1 for s in samples):
            print(f'UNVERIFIED: {log.name}: {len(valid)} complete frames; '
                  'need 30 and no failed flips')
            invalid = True
        else:
            groups.setdefault(label, []).append(valid[4:])
if invalid:
    sys.exit('No recommendation: incomplete or invalid capture.')
print('rows  frames  median upload ms  p95 upload ms  median flip ms  '
      'mean total ms  median upload by phase')
for label, runs in sorted(groups.items(), key=lambda g: (g[0] == 'cpu', len(g[0]), g[0])):
    samples = [s for run in runs for s in run]
    times = sorted(s[4] / 1000 for s in samples)
    p95 = times[min(len(times) - 1, int((len(times) - 1) * .95))]
    phases = '/'.join(f'{statistics.median(s[4] for s in run) / 1000:.3f}' for run in runs)
    print(f'{label:>4} {len(samples):7} {statistics.median(times):17.3f} '
          f'{p95:14.3f} {statistics.median(s[5] for s in samples) / 1000:15.3f} '
          f'{statistics.mean(s[4] + s[5] for s in samples) / 1000:14.3f}  {phases}')
print('Upload excludes the wait for the screen refresh; total includes it.')
