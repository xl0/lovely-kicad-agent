#!/usr/bin/env python3
"""`kp power` on KiCad's demos: each board's own draft, as it is and with 0.5 A for every ampere that it leaves open (made up: it is
about crashes, time and memory, not about these boards). A line for each: paths, nets, seconds, the largest net, faults by kind.

    agent-loop/power_demos.py [--out DIR] [--jobs N] [NAME...]        NAME: part of a board's path; KICAD_DEMOS as in the other tests"""
import argparse
import collections
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KP = f'{ROOT}/skills/kicad-physics/scripts/kp'
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('names', nargs='*')
p.add_argument('--out')
p.add_argument('--jobs', default='8')
a = p.parse_args()
demos = os.environ.get('KICAD_DEMOS', f'{ROOT}/kicad/demos')
out = a.out or tempfile.mkdtemp(prefix='kp-demos-')
bad = 0
for board in sorted(glob.glob(f'{demos}/**/*.kicad_pcb', recursive=True)):
    name = os.path.relpath(board, demos)[:-10].replace('/', '-').replace(' ', '_')
    if a.names and not any(n in name for n in a.names):
        continue
    folder = f'{out}/{name}'
    os.makedirs(folder, exist_ok=True)
    kp = lambda *more: subprocess.run([KP, 'power', '--board', board, *more], capture_output=True, text=True)
    draft = kp('--draft')
    file = f'{folder}/draft.power.toml'
    open(file, 'w').write(draft.stdout)
    open(f'{folder}/half.power.toml', 'w').write(re.sub(r'^(?!source|(?:F|FU|PF|PTC)\d)(\S+) = "\?"', lambda m: f"{m[1]} = {12 if m[1] == 'volts' else 0.5}", draft.stdout, flags=re.M))
    said = []
    for f in (file, f'{folder}/half.power.toml'):
        t = time.time()
        r = kp('--file', f, '-o', f'{folder}/{os.path.basename(f)[:4]}', '--jobs', a.jobs)
        open(f'{f}.txt', 'w').write(r.stdout + r.stderr)
        ok = r.returncode in (0, 1) and r.stdout.startswith('kp power') and '\nBROKEN' not in r.stdout
        bad += not ok
        if not ok:
            said.append(f'BAD {(draft.stderr + r.stderr + r.stdout)[-400:]}')
            continue
        j = json.load(open(f'{folder}/{os.path.basename(f)[:4]}/power.json'))
        top = max(j['nets'], key=lambda n: n['seconds'], default=None)
        said.append(f"{len(j['paths'])} paths, {len(j['diodes'])} diodes, {len(j['nets'])} nets, {time.time() - t:.0f} s" + (f" ({top['net']} {top['seconds']:.0f} s)" if top else '')
                    + f", {dict(collections.Counter(x['kind'] for x in j['faults']))}" + (f", unsolved {[(n['net'], n['problem'][:120]) for n in j['nets'] if n['problem']]}" if any(n['problem'] for n in j['nets']) else ''))
    print(f'{name}: ' + ' | '.join(said), flush=True)
print(f'in {out}')
sys.exit(1 if bad else 0)
