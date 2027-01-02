#!/usr/bin/env python3
"""Redrawing over sheets (`e.new_sheet`, `e.to_sheet`, `e.sheet_pins`) on copies of KiCad's demos. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_sheets.py [--only demo|random|bed] [--out DIR]
    test_sheets.py --only random --demo video --seeds 1:300        by hand: other demos, more tries

demo: tiny_tapeout, one crowded sheet with 198 global labels, to six sheets with sheet pins: the same circuit, ERC, the board. bed: the same in a window,
undone and done again by the person. random: parts or areas at random go to a new sheet; the circuit is the judge."""
import argparse
import contextlib
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

import bed as beds

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('--only', choices=('demo', 'random', 'bed'))
p.add_argument('--out', help='pictures')
p.add_argument('--demo', help='for random: one of kicad/demos; default: pic_programmer and video')
p.add_argument('--seeds', default='1:26', help='FIRST:LAST+1')
args = p.parse_args()
OUT = args.out or tempfile.mkdtemp(prefix='sheets-')
os.makedirs(OUT, exist_ok=True)
failed = []

REDRAW = '''
frame = lambda *corners: tuple(v / 3.81 for v in corners)
with sch.edit('A sheet for each part of the board', sheet=1, same=True) as e:
    for name, at in dict(Input=(30.48, 20.32), Carrier=(101.6, 20.32), Connectors=(172.72, 20.32), Power=(30.48, 220.98), Display=(101.6, 200.66)).items():
        e.new_sheet(name, at)
    e.to_sheet(frame(353, 72, 1288, 368), 'Power')
    e.to_sheet(frame(58, 72, 340, 872), 'Input')
    e.to_sheet(frame(1146, 711, 1549, 871), 'Input')
    e.to_sheet(frame(353, 377, 741, 871), 'Carrier')
    e.to_sheet(frame(1330, 300, 1544, 701), 'Connectors')
    e.to_sheet(frame(58, 890, 620, 1075), 'Connectors')
    e.to_sheet(frame(633, 890, 1138, 1075), 'Connectors')
    e.to_sheet(frame(750, 711, 1133, 871), 'Display')
    e.sheet_pins()
'''
FACTS = '''
import json
from kipy.schematic_types import GlobalLabel
print(json.dumps({'ids': {f'{p.ref} {p.unit}': p.item.id.value for p in sch.parts()}, 'sheets': len(sch.sheets()),
                  'globals': sum(isinstance(l, GlobalLabel) for *_, s in sch.sheets() for l in sch.api.for_sheet(s).get_labels()),
                  'board': sorted((p.ref, p.item.id.value, *p.at, p.angle) for p in pcb.parts())}))
'''
STRAY = '''
import os
open(os.path.join(os.path.dirname(sch.session.project), 'stray.kicad_sch'), 'w').close()
with sch.edit('x', sheet=1) as e:
    e.new_sheet('Stray', at=(30.48, 20.32))
'''
TEXT = "print('\\n'.join(sch.api.for_sheet(s).get_as_string() for *_, s in sch.sheets()))"
TRIES = '''
import collections, contextlib, io, random, sys
first, last = map(int, sys.argv[1].split(':'))
if sch.modified(): sch.api.save()
count = collections.Counter()
for seed in range(first, last):
    r = random.Random(seed)
    files = collections.defaultdict(list)
    for *_, s in sch.sheets(): files[s.filename].append(s)
    sheet = r.choice([used[0] for used in files.values() if len(used) == 1])
    parts = sch.parts(sheet=sheet)
    if len(parts) < 4: continue
    kind, n, (x, y) = r.choice(['near', 'any', 'area']), r.randint(1, max(2, len(parts) // 2)), r.choice(parts).at
    w, h = r.uniform(20, 100), r.uniform(20, 75)
    some = sorted(parts, key=lambda p: abs(p.at[0] - x) + abs(p.at[1] - y))[:n] if kind == 'near' else r.sample(parts, n)
    what, was = (x - w, y - h, x + w, y + h) if kind == 'area' else sorted({p.ref for p in some}), sch.circuit()
    try:
        with contextlib.redirect_stdout(io.StringIO()), sch.edit('Try', sheet=sheet, same=True) as e:
            e.new_sheet('Other', at=(25.4, 25.4))
            e.to_sheet(what, 'Other')
            if r.random() < 0.6: e.sheet_pins()
        count['done'] += 1
    except Problem as problem:
        said = next((w for w in ('no room', 'no free place', 'nothing to take', 'would be parted') if w in str(problem)), None)
        count[said or 'WRONG'] += 1
        if not said: print('WRONG', seed, sheet.name, kind, what, problem)
    if left := sch.compare(was):
        count['NOT AS IT WAS'] += 1
        print('NOT AS IT WAS', seed, sheet.name, kind, what, left)
    sch.api.revert()
    sch._known, sch._nets = {}, None
print('tries', dict(count))
'''


def check(what, good, detail=''):
    print('ok  ' if good else 'FAIL', what, '' if good else f'\n{detail}'[:3000], flush=True)
    if not good:
        failed.append(what)


@contextlib.contextmanager
def project(name):
    """`kc` on a copy in a KiCad without a window"""
    directory = tempfile.mkdtemp(prefix='ks-')  # short: sockets are in there
    for d in ('tmp', 'data', 'cfg'):
        os.mkdir(f'{directory}/{d}')
    shutil.copytree(f'{ROOT}/kicad/demos/{name}', f'{directory}/{name}')
    env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
    env.update(TMPDIR=f'{directory}/tmp', KICAD_CONFIG_HOME=f'{directory}/cfg', XDG_DATA_HOME=f'{directory}/data')
    kc = commands(env, f'{directory}/{name}')
    try:
        kc('start', '--convert')
        yield kc
    finally:
        kc('stop', '--discard', code=None)
        shutil.rmtree(directory)


def commands(env, where):
    def kc(*arguments, stdin=None, code=0):
        r = subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', where, *arguments], input=stdin, capture_output=True, text=True, env=env)
        if code is not None and r.returncode != code:
            check(f'kc {" ".join(arguments)} ends with {code}', False, r.stdout + r.stderr)
        return r.stdout + r.stderr
    return kc


def errors(kc):
    return sorted(re.sub(r' (at|on) .*', '', l) for l in kc('erc', '--all', code=None).splitlines() if l.startswith('error'))


def redrawn(kc):
    """The demo redrawn, and all that has to stay as it was"""
    kc('sync', code=None)  # its board is a little behind
    was, faults, circuit = json.loads(kc('py', stdin=FACTS).splitlines()[-1]), errors(kc), f'{OUT}/circuit.json'
    with open(circuit, 'w') as f:
        f.write(kc('circuit'))
    said = kc('py', stdin=REDRAW)
    now = json.loads(kc('py', stdin=FACTS).splitlines()[-1])
    check('six sheets more or less at once, no global label left', now['sheets'] == was['sheets'] + 5 and was['globals'] == 198 and not now['globals'], (was['globals'], now['globals'], said))
    check('every part kept its id', was['ids'] == now['ids'])
    check('the same circuit', 'the same circuit' in kc('circuit', '--compare', circuit) and 'the same circuit' in said, said)
    check('the same errors of ERC', faults == errors(kc), (faults, errors(kc)))
    check('labels lie on nothing new', said.count('\n  ! ') <= 4, said)
    check('no new sheet on a file that nobody uses', 'no sheet uses it' in kc('py', stdin=STRAY, code=None))
    dry = kc('sync', '--dry', code=None)
    check('sync says that parts moved, not that they go', '120 parts are on another sheet now' in dry and 'Remove unused' not in dry, dry)
    kc('sync', code=None)
    after = json.loads(kc('py', stdin=FACTS).splitlines()[-1])
    kept = {tuple(f) for f in was['board']} <= {tuple(f) for f in after['board']}
    check('every footprint stayed, with its id and place', kept, [f for f in was['board'] if f not in after['board']])
    for i in range(1, 8):
        kc('look', '--sch', '--all', '--sheet', str(i), '-o', f'{OUT}/sheet{i}.png')


def demo():
    with project('tiny_tapeout') as kc:
        redrawn(kc)
        before = kc('py', stdin=TEXT)
        r = kc('py', code=1, stdin="with sch.edit('x', sheet='Power', same=True) as e: e.wire('U2.1', (152.4, 88.9), 'U2.3')")
        check('what would join others is taken back', 'nothing done, as pins would be joined otherwise' in r and before == kc('py', stdin=TEXT), r)


def random():
    for name in [args.demo] if args.demo else ['pic_programmer', 'video']:
        with project(name) as kc:
            said = kc('py', '--minutes', '60', '-', args.seeds, stdin=TRIES)
            check(f'{name}: {said.splitlines()[-1]}', 'WRONG' not in said and 'NOT AS' not in said and "'done'" in said, said)


def bed():
    b = beds.Bed.up(f'{ROOT}/kicad/demos/tiny_tapeout/tinytapeout-demo.kicad_pro', f'sheets-{os.getpid()}')
    kc = commands(b.env(), b.project)
    try:
        text = lambda: '\n'.join(l for l in kc('py', stdin=TEXT).splitlines() if l.strip() and 'meanwhile' not in l and 'the person' not in l and not l.startswith('(waiting for KiCad'))
        differs = lambda a, b: '\n'.join([l for l in difflib.unified_diff(a.splitlines(), b.splitlines(), 'wanted', 'there', lineterm='', n=0)][:12])
        before = text()
        b.click(950, 880, 'Schematic')  # else the canvas has not the keys: only the first one would do anything
        b.shot(f'{OUT}/window-before.png', 'Schematic')
        started = time.time()
        said = kc('py', stdin=REDRAW)
        print(f'{time.time() - started:.1f} s')
        after = text()
        check('redrawn in the window', 'the same circuit' in said and after != before, said)
        time.sleep(1)
        b.shot(f'{OUT}/window-after.png', 'Schematic')
        for key, wanted in ('ctrl+z', before), ('ctrl+y', after), ('ctrl+z', before):
            started = time.time()
            b.key(key, 'Schematic')
            time.sleep(0.5)
            while (now := text()) != wanted and time.time() < started + 40:
                time.sleep(1)
            check(f'{key} by the person, {time.time() - started:.0f} s', now == wanted, differs(wanted, now))
        kc('py', stdin=REDRAW)
        said, now = kc('undo'), text()
        check('`kc undo`', 'undone' in said and now == before, said + differs(before, now))
        redrawn(kc)
        b.shot(f'{OUT}/window-end.png', 'Schematic')
    finally:
        b.down()


for part in (demo, random, bed):
    if args.only in (None, part.__name__):
        print(f'== {part.__name__}', flush=True)
        part()
print(f'{len(failed)} failed; pictures in {OUT}' if failed else f'all passed; pictures in {OUT}')
sys.exit(bool(failed))
