#!/usr/bin/env python3
"""What `e.wire`, `e.label`, `e.no_connect` and `e.move` join and say, on an empty sheet in a KiCad without a window, a minute. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_wires.py [--only cases|random|moves] [--seeds 1:300]

cases: labels, pins and open ends of wires on the way between two pins, labels on stubs that meet. random: resistors, labels and wires at random, in three blocks;
what is joined afterwards must be what was asked for, or the answer has said what else. moves: a part goes elsewhere with what hangs on it (`e.hanging`), as drawn
and at random: no wire's end is left loose that was not, or the answer has said it."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

import bed as beds

CASES = r'''
import contextlib, io
from kicad_agent.schematic import mm
K, failed, rows = 1.27, 0, [0]

def check(what, ok, detail=''):
    global failed
    print('ok  ' if ok else 'FAIL', what)
    if not ok:
        failed += 1
        print('        ' + str(detail).replace('\n', '\n        '))

def case(what, setup, act, joined, *says, never=()):
    """Resistors a and b lie in line, 20 steps of the grid between a.2, which is P(0), and b.1. `setup` draws what is there before, `act` is judged:
    `joined`, whether each of the pins it returns is on one net with a.2 then; `says`, `never`: words of its answer"""
    column, line = divmod(rows[0], 9)
    rows[0] += 1
    P = lambda i, j=0: (round((23 + column * 95 + i) * K, 4), round((20 + 16 * line + j) * K, 4))
    answer = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), sch.edit('Before', sheet=1) as e:
        a, b = (e.place('Device:R', at=P(x), angle=90, value='1k').ref for x in (-3, 23))
        other = setup(e, P, f'{a}.2', f'{b}.1')
    try:
        with contextlib.redirect_stdout(answer), sch.edit(what, sheet=1) as e: act(e, P, f'{a}.2', f'{b}.1')
    except Exception as x:
        answer.write(f'{type(x).__name__}: {x}')
    answer = answer.getvalue()
    net = {p: n for n, pins in enumerate(sch.circuit()) for p in pins}
    is_joined = [net[f'{a}.2'] == net[p] for p in (f'{b}.1', *([other.ref + '.1'] if other else []))]
    check(what, is_joined == joined and all(w in answer for w in says) and not any(w in answer for w in never), f'joined {is_joined}, wanted {joined}; wanted {says}, not {never} in:\n{answer}')

def third(e, P, i, label=None):
    """A standing resistor, its pin 1 at P(i)"""
    c = e.place('Device:R', at=P(i, 3), value='1k')
    if label: e.label(label, c.pin(1), stub=0)
    return c

none = lambda *_: None
wire = lambda e, P, a, b: e.wire(a, b)
loose = lambda name, i: lambda e, P, a, b: e.label(name, P(i), stub=0) and None
both = lambda *calls: lambda *args: [c(*args) for c in calls][-1]
case('a label on the way, placed before', loose('L1', 8), wire, [True], "it meets on the way: label 'L1'", never=['!'])
case('a label on the way, in the same block', none, both(loose('L2', 8), wire), [True], "it meets on the way: label 'L2'", never=['!'])
case('and placed after the wire', none, both(wire, loose('L3', 8)), [True], "it meets on the way: label 'L3'", never=['!'])
case('a label of the same net on the way', both(lambda e, P, a, b: e.label('L4', a, stub=0), loose('L4', 8)), wire, [True], "it meets on the way: label 'L4'")
case('a label at the pin', lambda e, P, a, b: e.label('L5', a, stub=0) and None, wire, [True], never=['!'])
case('a label at the end of the pin\'s stub', lambda e, P, a, b: e.label('L6', a) and None, wire, [True], "it meets on the way: label 'L6'")
case('a label on the way whose net has another pin: led round, and told', both(loose('L7', 8), lambda e, P, a, b: third(e, P, 3, 'L7')), wire, [True, False], "NOT joined: label 'L7'")
case('two labels of different names on the way: which is meant?', both(loose('L8', 5), loose('L9', 9)), wire, [True], "NOT joined: label 'L8'", "label 'L9'")
case('a label on the way beside a supply', both(lambda e, P, a, b: e.power('GND', a), loose('L10', 9)), wire, [True], "NOT joined: label 'L10'")
case('a label where the wire has a corner to choose', loose('L11', 6), lambda e, P, a, b: e.wire(a, third(e, P, 12).pin(2)), [False], "NOT joined: label 'L11'")
case('an open pin in line: led round, and told', lambda e, P, a, b: third(e, P, 8), wire, [True, False], 'NOT joined: R')
case('a pin in line of the same net', both(lambda e, P, a, b: e.label('L12', a, stub=0), lambda e, P, a, b: third(e, P, 8, 'L12')), wire, [True, True], 'it meets on the way')
case('a pin in line of another net', lambda e, P, a, b: third(e, P, 8, 'L13'), wire, [True, False], never=['!'])
case('an open end, and a pin of another net behind it', both(lambda e, P, a, b: e.wire(P(5), P(5, 4)), lambda e, P, a, b: third(e, P, 10, 'L14')), wire, [True, False], 'NOT joined: open end')
case('a wire by places joins what it runs over, and says so', lambda e, P, a, b: third(e, P, 10, 'L15'), lambda e, P, a, b: e.wire(a, P(3), b), [True, True], '! the wire', 'also joins', "label 'L15'")
case('stubs of two names that meet', none, lambda e, P, a, b: (e.label('L16', a), e.label('L17', e.place('Device:R', at=P(7), angle=90, value='1k').pin(1))), [False], '! the wire', 'also joins', "'L16' and label 'L17'")
case('two labels at the end of a stub', none, lambda e, P, a, b: (e.label('L21', a), e.label('L22', P(2), stub=0)), [False], '! the wire', "'L21' and label 'L22'")
case('a stub that ends at a pin', lambda e, P, a, b: third(e, P, 2), lambda e, P, a, b: e.label('L18', a), [False, True], '! the wire', 'also joins')
case('a move in the same block', loose('L19', 5), lambda e, P, a, b: (e.move(b.partition('.')[0], by=(2.54, 0)), e.wire(a, b)), [True], "NOT joined: label 'L19'")
case('a label on nothing', none, loose('L20', 8), [False], "label 'L20' at", 'is on no wire or pin')
with sch.edit('A cross', sheet=1) as e: e.no_connect(sch.part('R1').pin(1))
check('a no-connect has the size that KiCad gives it', [i.proto.size.value_nm for i in sch.api.for_sheet(sch.sheet(1)).get_items() if type(i).__name__ == 'NoConnectMarker'] == [1219200])
'''

RANDOM = r'''
import contextlib, io, random, sys
from kicad_agent.circuit import touches
from kicad_agent.schematic import mm, sheet_key
K, failed, told_of = 1.27, 0, 0

class Nets(dict):
    def of(self, k):
        while self.get(k, k) != k: k = self[k]
        return k
    def join(self, a, b): self[self.of(a)] = self.of(b)

for seed in SEEDS:
    r, spots, used, at, loose, asked, text = random.Random(seed), set(), set(), {}, {}, Nets(), ''
    with contextlib.redirect_stdout(io.StringIO()), sch.edit('Wipe', sheet=1) as e: e.remove(e.scope.get_items())
    for block in range(3):
        before, answer, made = (Nets(asked), set(used), dict(loose), dict(at)), io.StringIO(), {}
        try:
            with contextlib.redirect_stdout(answer), sch.edit(f'Block {block}', sheet=1) as e:
                drawn = [(mm(w.start), mm(w.end)) for w in e.scope.get_lines()]
                clear = lambda p: p not in loose and not any(touches(p, a, b) for a, b in drawn)
                for _ in range(r.randrange(2, 6)):
                    x, y, lies = r.randrange(22, 58), r.randrange(24, 46), r.random() < 0.5
                    cells = {(round((x + i * lies) * K, 4), round((y + i * (not lies)) * K, 4)) for i in range(-4, 5)}
                    if cells & spots or not all(map(clear, cells)): continue
                    spots |= cells
                    part = e.place('Device:R', at=(x * K, y * K), angle=90 * lies, value='1k')
                    made.update({str(q): q for q in part.pins})
                    at.update({str(q): q.at for q in part.pins})
                pins = sorted(at)
                free = [p for p in pins if p not in used]
                r.shuffle(free)
                for p in free[:r.randrange(4)]:
                    name = r.choice('ABCDE')
                    e.label(name, made.get(p, p), stub=r.choice([0, 2.54, 2.54, 5.08]))
                    used.add(p)
                    asked.join(p, name)
                for _ in range(r.randrange(3)):
                    q = r.randrange(20, 60) * K, r.randrange(20, 50) * K
                    if at and r.random() < 0.7:  # in line with a pin
                        to = at[r.choice(pins)]
                        q = (q[0], to[1]) if r.random() < 0.5 else (to[0], q[1])
                    q = round(q[0], 4), round(q[1], 4)
                    if q not in at.values() and clear(q):
                        loose[q] = r.choice('ABCDEFGH')
                        e.label(loose[q], q, stub=0)
                for _ in range(r.randrange(5) if len(pins) > 1 else 0):
                    p, q = r.sample(pins, 2)
                    line = [s for s in pins if s != p and (at[s][0] == at[p][0] or at[s][1] == at[p][1])]
                    if line and r.random() < 0.6: q = r.choice(line)
                    e.wire(made.get(p, p), made.get(q, q))
                    asked.join(p, q)
        except Exception as x:
            if 'KiCad finds no good way' not in str(x): raise
            asked, used, loose, at = before
            continue
        answer = answer.getvalue()
        text += answer
        if 'also joins' in answer or 'are NOT joined' in answer:  # it has said so
            told_of += 1
            break
        want = {}
        for p in at: want.setdefault(asked.of(p), set()).add(p)
        have = [set(pins) for pins in sch.circuit()]
        apart = [w for w in want.values() if not any(w <= h for h in have)]
        more = [h for h in have if not any(h <= w for w in want.values())]
        if apart or more and 'it meets on the way' not in answer:
            failed += 1
            print(f'FAIL seed {seed}, block {block}: apart {apart}, joined besides {more}\n{text}')
            break
        for first, *rest in map(sorted, have):
            for p in rest: asked.join(p, first)
        nets, sheet = sch.nets(), sch.sheet(1)
        names = {nets.get((sheet_key(sheet), i.id.value)): i.text.value for i in sch.api.for_sheet(sheet).get_labels() if mm(i.position) in loose}
        for p in at:  # a loose label that was met has named the net
            if (net := sch.pin(p).net) in names: asked.join(p, names[net])
print('ok  ' if not failed else 'FAIL', f'{len(SEEDS)} drawings at random join what was asked for, in {told_of} the answer has said what else')
'''

MOVES = r'''
import collections, contextlib, io, random
from kicad_agent.circuit import touches
from kicad_agent.schematic import mm
K, failed, count = 1.27, 0, collections.Counter()
P = lambda i, j: (round((60 + i) * K, 4), round((60 + j) * K, 4))

def read():
    """(the wires, the ends of them that hang on nothing, {label or power symbol: its places})"""
    scope = sch.api.for_sheet(sch.sheet(1))
    wires, names = [(mm(i.start), mm(i.end)) for i in scope.get_lines()], collections.defaultdict(list)
    for l in scope.get_labels(): names[l.text.value].append(mm(l.position))
    pins = [q.at for p in sch.parts(power=True) for q in p.pins]
    for p in sch.parts(power=True):
        if p.power: names[p.value].append(p.at)
    held = {*pins, *(p for some in names.values() for p in some)}
    return wires, [e for k, w in enumerate(wires) for e in w if e not in held and not any(j != k and touches(e, *o) for j, o in enumerate(wires))], names

def moved(what, setup, by, *says):
    """R1 with what `setup` draws at its pins, P(0, -3) and P(0, 3), is moved with what hangs there. No more ends may be loose than before, or it is told"""
    global failed
    with contextlib.redirect_stdout(io.StringIO()), sch.edit('Wipe', sheet=1) as e: e.remove(e.scope.get_items())
    with contextlib.redirect_stdout(io.StringIO()), sch.edit('Before', sheet=1) as e: setup(e, e.place('Device:R', at=P(0, 0), value='1k', ref='R1'))
    before, circuit, answer = read(), sch.circuit(), io.StringIO()
    try:
        with contextlib.redirect_stdout(answer), sch.edit('Move', sheet=1) as e: e.move(['R1', *e.hanging('R1.1', 'R1.2')], by=(by[0] * K, by[1] * K))
    except Exception as x:
        if 'would change what is connected' not in str(x): raise
        count['refused'] += 1
        return None
    after, answer = read(), answer.getvalue()
    told = 'the move has left the end of a wire open' in answer
    if (len(after[1]) > len(before[1])) != told or sch.compare(circuit) or not all(w in answer for w in says):
        failed += 1
        print(f'FAIL {what}, moved by {by}: loose before {before[1]}, after {after[1]}; wanted {says}\n  wires {before[0]}\n  now {after[0]}\n{answer}')
    count['told' if told else 'whole'] += 1
    return after

def chain(e, r, *names):
    """From pin 1 up, a corner, to the left, a corner, up, with names at the second corner and at the end"""
    e.wire(r.pin(1), P(0, -5), P(-2, -5), P(-2, -7))
    for name, p in zip(names, (P(-2, -5), P(-2, -7))): e.power(name, p) if name == 'GND' else e.label(name, p, stub=0)

def branches(e, r):
    e.wire(r.pin(2), P(0, 6), P(0, 9))
    e.wire(P(0, 6), P(-2, 6))
    e.label('B', P(-2, 6), stub=0)

after = moved('two names on a way: the wire to the first is drawn along', lambda e, r: chain(e, r, 'GND', 'A'), (-20, 0), 'is not moved but drawn along')
if not after or after[2]['GND'] != [P(-2, -5)] or after[2]['A'] != [P(-2, -7)]: failed += 1; print('FAIL what stays is elsewhere', after)
after = moved('one name twice on a way: all of it goes along', lambda e, r: chain(e, r, 'A', 'A'), (-20, 0))
if not after or sorted(after[2]['A']) != sorted([P(-22, -5), P(-22, -7)]) or len(after[0]) != 3: failed += 1; print('FAIL not all went along', after)
after = moved('branches with a junction', branches, (4, 0))
if not after or len(after[0]) != 3 or after[2]['B'] != [P(2, 6)]: failed += 1; print('FAIL the branches are not as they were', after)

for seed in SEEDS:
    rnd = random.Random(seed)
    def drawing(e, r):
        ends = []
        for pin, down in (1, -1), (2, 1):
            p, way = (0, 3 * down), (0, down)
            path = [p]
            for _ in range(rnd.randrange(1, 4)):
                n = rnd.choice([1, 2, 2, 3, 4])
                p = p[0] + way[0] * n, p[1] + way[1] * n
                path.append(p)
                way = rnd.choice([(1, 0), (-1, 0)]) if not way[0] else (0, down)
            e.wire(r.pin(pin), *(P(*q) for q in path[1:]))
            ends += path[1:]
            if rnd.random() < 0.4:
                q, n = rnd.choice(path[1:]), rnd.choice([-3, -2, 2, 3])
                ends.append((q[0] + n, q[1]) if rnd.random() < 0.7 else (q[0], q[1] + down * abs(n)))
                e.wire(P(*q), P(*ends[-1]))
        for q in dict.fromkeys(ends):
            x, down = rnd.random(), q[1] > 0
            if x < 0.45: e.label('AB'[down], P(*q), stub=0)
            elif x < 0.55: e.power('GND' if down else 'VCC', P(*q))
            elif x < 0.62: e.place('Device:R', at=P(q[0], q[1] + (3 if down else -3)), value='2k')
    by = rnd.choice([-20, -4, -2, 2, 4, 20, 0]), rnd.choice([0, 0, -2, 2, 20])
    moved(f'seed {seed}', drawing, by if any(by) else (2, 0))
if count['told'] > len(SEEDS) // 20 or count['refused'] > len(SEEDS) // 10: failed += 1
print('ok  ' if not failed else 'FAIL', f'{sum(count.values())} parts moved with what hangs on them, no end of a wire left loose:', dict(count))
'''

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('--only', choices=('cases', 'random', 'moves'))
p.add_argument('--seeds', default='1:41', help='FIRST:LAST+1')
args = p.parse_args()
directory = tempfile.mkdtemp(prefix='kc-')
env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
for name, d in dict(TMPDIR='tmp', KICAD_CONFIG_HOME='cfg', XDG_DATA_HOME='data', XDG_CACHE_HOME='cache').items():
    os.mkdir(f'{directory}/{d}')
    env[name] = f'{directory}/{d}'
project, ended = f'{directory}/wires/wires', []
try:
    subprocess.run([beds.SKILL, 'start', '--new', project], env=env, check=True)
    seeds = f'SEEDS = range({args.seeds.replace(":", ", ")})\n'
    for name, script in ('cases', CASES), ('random', seeds + RANDOM), ('moves', seeds + MOVES):
        if args.only in (None, name):
            ended.append(subprocess.run([beds.SKILL, '-p', project, 'py'], env=env, input=script + '\nsys = __import__("sys"); sys.exit(bool(failed))', text=True).returncode)
finally:
    subprocess.run([beds.SKILL, '-p', project, 'stop', '--discard'], env=env, capture_output=True)
    shutil.rmtree(directory)
sys.exit(any(ended))
