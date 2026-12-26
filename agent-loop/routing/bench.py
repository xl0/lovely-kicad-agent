#!/usr/bin/env python3
"""Routers side by side on the same text, without KiCad: open lines, length and vias, and when each part of the work ended. Chance decides about
the last lines: take four seeds, and several boards. The routers run one after the other, so that both have the machine to themselves.

    bench.py [--seconds 40] [--seeds 4] [--threads 2] [--jobs 4] ROUTER [ROUTER ...] -- SNAPSHOT ...

SNAPSHOT: `kc route` leaves one in the directory of each plan, `snapshot0`, beside the picture. ROUTER: g++ -O2 -fopenmp -std=c++20 -o ROUTER router/router.cpp"""
import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import time


def run(router, snapshot, seed, a):
    """(open, of these no-time, mm, vias, seconds to read, to the end of the rounds, till all is legal, till polished, in all)"""
    with tempfile.NamedTemporaryFile() as out:
        t = time.time()
        done = subprocess.run([router, snapshot, out.name, f'seed={seed}', f'threads={a.threads}', f'seconds={0.7 * a.seconds}', f'tidy={0.2 * a.seconds}'], stderr=subprocess.PIPE, text=True)
        t = time.time() - t
        if done.returncode:
            sys.exit(f'{router} {snapshot}: exit code {done.returncode}\n{done.stderr[-500:]}')
        late = sum(int(w[2]) for w in map(str.split, out.read().decode().split('\n')) if w and w[0] == 'open' and w[3] == 'no-time')
    last = lambda pattern: float((re.findall(pattern, done.stderr) or [0])[-1])
    left, mm, vias = re.search(r'polished: (\d+) open, \d+ starved, ([\d.e+]+) mm, (\d+) vias', done.stderr).groups()
    return int(left), late, float(mm), int(vias), last(r'([\d.e+-]+) s to set up'), last(r'round \d+: .* places, ([\d.e+]+) s'), last(r'legal: .* ([\d.e+]+) s'), last(r'polished: .* vias, ([\d.e+]+) s'), t


if '--' not in sys.argv:
    sys.exit(__doc__)
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('routers', nargs='+')
for name, default in ('seconds', 40), ('seeds', 4), ('threads', 2), ('jobs', 4):
    p.add_argument(f'--{name}', type=int, default=default)
a = p.parse_args(sys.argv[1:sys.argv.index('--')])
snapshots, total = sys.argv[sys.argv.index('--') + 1:], dict.fromkeys(a.routers, 0)
for snapshot in snapshots:
    print(snapshot)
    for router in a.routers:
        with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
            found = list(pool.map(lambda seed: run(router, snapshot, seed, a), range(1, a.seeds + 1)))
        mean = [sum(x) / len(found) for x in zip(*found)]
        total[router] += sum(x[0] for x in found)
        print(f'  {os.path.basename(router):20} open {"/".join(str(x[0]) for x in found):16}' + f' ({sum(x[1] for x in found)} for want of time)' * any(x[1] for x in found) +
              ' {:.0f} mm, {:.0f} vias; read {:.1f} s, rounds {:.1f}, legal {:.1f}, polished {:.1f}, end {:.1f}'.format(*mean[2:]), flush=True)
print('open in all:', ', '.join(f'{os.path.basename(r)} {n}' for r, n in total.items()))
