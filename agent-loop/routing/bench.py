#!/usr/bin/env python3
"""Routers side by side on the same text, without KiCad: open lines, length and vias, when each part of the work ended, and the cells looked at.
Chance decides about the last lines: take four seeds, and several boards.

    bench.py [--seconds 40] [--seeds 4] [--threads 2] [--jobs 4] [--cpus 0-15] ROUTER[,key=value ...] ... -- SNAPSHOT ...

SNAPSHOT: `kc route` leaves one in the directory of each plan, `snapshot0`, beside the picture. ROUTER: g++ -O2 -fopenmp -std=c++20 -o ROUTER router/router.cpp,
with options of its own if need be: `./new,iters=20,seconds=900,tidy=0` for the time that so many rounds take.
All runs go into one queue, routers in turn, so that they slow each other alike; --cpus: each run has `threads` of these to itself. The numbers are
means of the seeds, `left` the places in conflict after the rounds."""
import argparse
import concurrent.futures
import os
import queue
import re
import subprocess
import sys
import tempfile

NAMES = 'late', 'left', 'mm', 'vias', 'read', 'rounds', 'to round', 'legal', 'polished', 'Mcells', 'MB'


def run(router, snapshot, seed, a, free):
    """(open, *NAMES): late: open for want of time; Mcells and MB: the search's, and memory at most; the rest seconds, reading apart"""
    router, *options = router.split(',')
    cpus = [free.get() for _ in range(a.threads)] if a.cpus else []
    with tempfile.NamedTemporaryFile() as out, tempfile.TemporaryFile('w+') as told:
        ran = subprocess.Popen([*(['taskset', '-c', ','.join(map(str, cpus))] if cpus else []), router, snapshot, out.name, f'seed={seed}', f'threads={a.threads}',
                                f'seconds={0.7 * a.seconds}', f'tidy={0.2 * a.seconds}', *options], stderr=told)
        _, code, used = os.wait4(ran.pid, 0)
        told.seek(0)
        told = told.read()
        for c in cpus:
            free.put(c)
        if code:
            sys.exit(f'{router} {snapshot}: exit code {code}\n{told[-500:]}')
        late = sum(int(w[2]) for w in map(str.split, out.read().decode().split('\n')) if w and w[0] == 'open' and w[3] == 'no-time')
    last = lambda pattern: float((re.findall(pattern, told) or [0])[-1])
    left, mm, vias = re.search(r'polished: (\d+) open, \d+ starved, ([\d.e+]+) mm, (\d+) vias', told).groups()
    read, at = last(r'([\d.e+-]+) s to set up'), lambda what: last(what + r' ([\d.e+]+) s') - read
    return (int(left), late, last(r'conflict at (\d+) places'), float(mm), int(vias), read, last(r'round (\d+):'), at(r'round \d+: .* places,'), at(r'legal: .*'),
            at(r'polished: .* vias,'), last(r' (\d+) M cells'), used.ru_maxrss / 1e3)


if '--' not in sys.argv:
    sys.exit(__doc__)
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('routers', nargs='+')
for name, default in ('seconds', 40), ('seeds', 4), ('threads', 2), ('jobs', 4):
    p.add_argument(f'--{name}', type=int, default=default)
p.add_argument('--cpus')
a = p.parse_args(sys.argv[1:sys.argv.index('--')])
snapshots, total, free = sys.argv[sys.argv.index('--') + 1:], dict.fromkeys(a.routers, 0), queue.SimpleQueue()
for part in (a.cpus or '').split(',') if a.cpus else []:
    for c in range(int(part.split('-')[0]), int(part.split('-')[-1]) + 1):
        free.put(c)
a.jobs = free.qsize() // a.threads or a.jobs
with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
    runs = {(s, r, seed): pool.submit(run, r, s, seed, a, free) for s in snapshots for seed in range(1, a.seeds + 1) for r in a.routers}
    for s in snapshots:
        print(f'{os.path.basename(s):{26 + 4 * a.seeds}}' + ''.join(f'{n:>9}' for n in NAMES))
        for r in a.routers:
            found = [runs[s, r, seed].result() for seed in range(1, a.seeds + 1)]
            total[r] += sum(x[0] for x in found)
            print(f'  {os.path.basename(r)[:23]:24}{"/".join(str(x[0]) for x in found):{4 * a.seeds}}' + ''.join(f'{sum(x) / len(x):9.{0 if max(x) >= 1000 else 1}f}' for x in list(zip(*found))[1:]), flush=True)
print('open in all:', ', '.join(f'{os.path.basename(r)} {n}' for r, n in total.items()))
