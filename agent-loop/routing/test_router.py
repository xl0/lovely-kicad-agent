#!/usr/bin/env python3
"""The router alone, on small texts made here: no KiCad needed, half a minute. Ends with 1 if something failed.

    test_router.py [ROUTER]     default: that of $KICAD_AGENT_PREFIX

parked: a pad outside the outline, as of a part beside the board, is told as open and spoils nothing else.
laid: a line that lies already stays as it is, also with a hop on an inner layer.
paste: a via's hole stays off a pad with solder paste, if there is room; if not, the line is laid all the same.
time: on a large board it ends when it is to, also with many pads that are shut in; what is not looked for is told as that."""
import math
import os
import subprocess
import sys
import tempfile
import time

ROUTER = sys.argv[1] if len(sys.argv) > 1 else f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-router'
failed = 0


def check(what, ok, more=''):
    global failed
    failed += not ok
    print(f'{"ok  " if ok else "FAIL"}  {what}' + (f': {more}' if more else ''), flush=True)


def head(size, layers):
    """A square board, a class of tracks and a narrower one for the way to pads"""
    clear = [f'clr {a} {b} 0.2 0.2 0.2 0.2' for a, b in ((0, 0), (0, 1), (1, 1))]
    return ['snapshot 3', f'grid 0.1 0 0 {size} {size}', *(f'layer L{i} 1 1 -' for i in range(layers)), 'class 0 0.2 0.6 0.3', 'class 1 0.1 0.6 0.3', 'neck 0 1', 'h2h 0.25', *clear]


def pad(net, cluster, x, y):
    return f'term {net} {cluster} 1 {x} {y} 4 {x - .3} {y - .3} {x + .3} {y - .3} {x + .3} {y + .3} {x - .3} {y + .3}'


def run(lines, *options, limit=100):
    """(exit code, seconds, the result's lines, what it told)"""
    with tempfile.TemporaryDirectory() as d:
        with open(f'{d}/in', 'w') as f:
            f.write('\n'.join(lines) + '\n')
        t = time.time()
        try:
            done = subprocess.run([ROUTER, f'{d}/in', f'{d}/out', 'threads=1', *options], capture_output=True, text=True, timeout=limit)
        except subprocess.TimeoutExpired:
            return 'none', limit, [], ''
        return done.returncode, time.time() - t, [line.split() for line in open(f'{d}/out')] if not done.returncode else [], done.stderr


def parked():
    for x, y in ((15, 15), (15, 25), (15, 5000), (15, -5000), (-5000, 15), (5000, 15)):
        code, _, lines, _ = run([*head(20, 2), 'net 1 0 ONE', 'net 2 0 TWO', pad(1, 1, 5, 5), pad(1, 2, 15, 5), pad(2, 1, 5, 15), pad(2, 2, x, y)], 'seconds=2', 'tidy=0')
        laid, still = {w[1] for w in lines if w[0] == 'track'}, {w[1] for w in lines if w[0] == 'open'}
        there = 0 <= x <= 20 and 0 <= y <= 20
        check(f'a pad at {x},{y}', not code and laid == ({'1', '2'} if there else {'1'}) and still == (set() if there else {'2'}), f'exit code {code}, laid {sorted(laid)}, open {sorted(still)}')


def off_the_paste():
    thin = [line.replace('0.6 0.3', '0.4 0.3') for line in head(20, 2)]  # vias with a ring of 0.05 mm
    # A pad on one side of the board and one on the other, right behind it: one via, as close as can be. Fences leave one place, at 5.5,5.5
    fences = [f'obs 0 3 v 0 0 4 {x} {y} {u} {y} {u} {v} {x} {v}' for x, y, u, v in ((0, 0, 5.28, 20), (5.72, 0, 20, 20), (0, 0, 20, 5.28), (0, 5.72, 20, 20))]
    for what, at, more, least, most in ('room all round', 4.98, [], 0.149, 9), ('room for 0.1 mm only', 4.95, fences, 0.099, 0.101), ('no such room', 4.98, fences, 0.069, 0.071):
        both = [pad(1, 1, at, 5.5), pad(1, 2, at, 5.5).replace('term 1 2 1', 'term 1 2 2')]
        shapes = [p.split(' ', 6)[6] for p in both]
        code, _, lines, _ = run([*thin, 'net 1 0 ONE', *both, *(f'paste 0 {p}' for p in shapes), *(f'obs 0 3 v 0 0 {p}' for p in shapes), *more], 'seconds=1', 'tidy=1')
        vias = [(float(w[4]), float(w[5])) for w in lines if w[0] == 'via']
        hole = [math.hypot(max(abs(x - at) - .3, 0), max(abs(y - 5.5) - .3, 0)) - .15 for x, y in vias]
        check(f'the hole of a via beside a pad with paste, {what}', not code and len(vias) == 1 and least <= hole[0] <= most and not any(w[0] == 'open' for w in lines), f'{[round(h, 3) for h in hole]} mm from it')


def laid_already():
    way = [(4, 5, 0, 8, 5, 0), (8, 5, 0, 8, 5, 3), (8, 5, 1, 8, 9, 1), (8, 9, 1, 12, 9, 1), (12, 9, 0, 12, 9, 3), (12, 9, 0, 16, 9, 0)]  # x, y, layer: not the shortest
    text = [*head(20, 4), 'net 1 0 ONE', 'net 2 0 TWO', pad(1, 1, 4, 5), pad(1, 2, 16, 9), pad(2, 1, 4, 14), pad(2, 2, 16, 14)]
    text += ['laid 1 2 ' + ' '.join(str(v if k % 3 == 2 else v * 10) for k, v in enumerate(w)) for w in way]
    code, _, _, told = run(text, 'gentle=1', 'seconds=0', 'tidy=0', 'polish=0')
    check('a line that hops over an inner layer is whole: it stays', not code and '1 nets stay as they were, 1 to lay' in told, told)
    code, _, result, _ = run([x for x in text if not x.startswith('laid 1 2 80 50 1')], 'gentle=1', 'seconds=0', 'tidy=0', 'polish=0')
    check('  one that lacks a piece is told, and as open if there is no time for it', not code and {w[1] for w in result if w[0] == 'open'} == {'1', '2'} and ['unfit', '1'] in result, result)


def in_time():
    size, nets = 150, range(1, 25)
    lines = [*head(size, 6), *(f'net {n} 0 N{n}' for n in nets)]
    for n in nets:
        x, y = 5 + 5.5 * n, 75
        lines += [pad(n, 1, x, 10), pad(n, 2, x, y)]
        if n % 2:  # shut in: a ring on its layer, and no via inside
            ring = [(x - 1.5, y - 1.5), (x + 1.5, y - 1.5), (x + 1.5, y + 1.5), (x - 1.5, y + 1.5)]
            lines += [f'obs 0 1 b 0 0.2 2 {a} {b} {c} {d}' for (a, b), (c, d) in zip(ring, ring[1:] + ring[:1])]
            lines.append(f'obs 0 63 v 0 0 4 {" ".join(f"{a} {b}" for a, b in ring)}')
    reads = run(lines, 'seconds=0', 'tidy=0')
    late = [w for w in reads[2] if w[0] == 'open' and w[3] == 'no-time']
    check('no time at all: every net is told as not looked for', not reads[0] and len(late) == len(nets) and not any(w[0] == 'track' for w in reads[2]), f'{len(late)} of {len(nets)}')
    code, seconds, result, told = run(lines, 'seconds=6', 'tidy=3')
    laid, still = {int(w[1]) for w in result if w[0] == 'track'}, {int(w[1]): w[3] for w in result if w[0] == 'open'}
    check('12 pads that are shut in on a board of 13 million cells: ends in its time', not code and seconds < reads[1] + 12, f'exit code {code}, {seconds:.0f} s, of it {reads[1]:.0f} for reading, 10 to search')
    check('  and all others are laid, these told as without a way', laid == {n for n in nets if not n % 2} and still == {n: 'no-way' for n in nets if n % 2}, f'laid {sorted(laid)}, open {still}')


parked()
off_the_paste()
laid_already()
in_time()
print(f'{failed} failed')
sys.exit(bool(failed))
