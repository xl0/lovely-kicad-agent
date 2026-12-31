#!/usr/bin/env python3
"""The router alone, on small texts made here: no KiCad needed, half a minute. Ends with 1 if something failed.

    test_router.py [ROUTER]     default: that of $KICAD_AGENT_PREFIX

parked: a pad outside the outline, as of a part beside the board, is told as open and spoils nothing else.
laid: a line that lies already stays as it is, also with a hop on an inner layer.
going on: five more lines among forty that lie there: most of those stay as they are, and all are laid.
first: nets that are to go first are laid, also where they are in each other's way.
worse: going on from a plan with lines open never leaves more open than it had.
paste: a via's hole stays off a pad with solder paste, if there is room; if not, the line is laid all the same.
swap: nets that may choose their pad take one each, in the order they come in, and pass no other.
bundle: lines side by side in a given order, where the shortest way of one would close in its neighbour.
far: a line that goes many times its straight way is left open, what else its net has stays.
wide: a track wider than its via changes layers only where it has room itself.
twice: what a net has, thin pieces too that its own width does not reach, is not written once more by the next runs.
time: on a large board it ends when it is to, also with many pads that are shut in; what is not looked for is told as that."""
import math
import os
import random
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


def swapped():
    def passes(result, pads, at, radius):
        """Places on tracks that are too near to another of these pads than the net's own"""
        return [(w[1], p) for w in result if w[0] == 'track' for p in pads if p != at[w[1]] for k in range(41)
                if math.dist(p, [float(a) + (float(b) - float(a)) * k / 40 for a, b in zip(w[4:6], w[6:8])]) < radius + 0.2 + 0.1 - 0.01]
    # Four lines to a row of pads: each takes one
    pads = [(15, y) for y in (6, 8, 10, 12)]
    nets = [f'net {90 + k} 0 pad{k}' for k in range(4)]
    lines = [*head(20, 1), *nets, *(f'net {n} 0 N{n}' for n in range(1, 5)), *(f'obs {90 + k} 1 b t 0.2 1 {x} {y}' for k, (x, y) in enumerate(pads))]
    for n in range(1, 5):
        lines += [pad(n, 1, 3, 2 + 3 * n), f'swap {n} 90 93', *(f'term {n} 2 1 {x} {y} 0' for x, y in pads)]
    code, _, result, _ = run(lines, 'seconds=3', 'tidy=1')
    ends = {str(n): {p for w in result if w[0] == 'track' and w[1] == str(n) for p in pads for q in (w[4:6], w[6:8]) if math.dist(p, map(float, q)) < 0.05} for n in range(1, 5)}
    check('nets that may choose take a pad each', not code and not any(w[0] == 'open' for w in result) and all(len(e) == 1 for e in ends.values()) and len(set.union(*ends.values())) == 4, ends)
    # Two pads through the board and two lines, on a layer each: not both to the nearer one
    pads = [(12, 10), (16, 10)]
    code, _, result, _ = run([*head(20, 2), *nets, *(f'obs {90 + k} 3 b t 0.4 1 {x} {y}' for k, (x, y) in enumerate(pads)),
                              *(x for n in (1, 2) for x in (f'net {n} 0 N{n}', pad(n, 1, 3, 10).replace(f'term {n} 1 1', f'term {n} 1 {n}'), f'swap {n} 90 91', *(f'term {n} 2 3 {x} {y} 0' for x, y in pads)))], 'seconds=2', 'tidy=1')
    ends = [{p for w in result if w[0] == 'track' and w[1] == str(n) for p in pads for q in (w[4:6], w[6:8]) if math.dist(p, map(float, q)) < 0.05} for n in (1, 2)]
    check('  a pad through the board is one on all layers', not code and not any(w[0] == 'open' for w in result) and sorted(map(len, ends)) == [1, 1] and ends[0] != ends[1], ends)
    # Two pads one right behind the other, what is around them touches; walls leave no way but past the first one, 0.5 mm from its middle: 0.1 too near
    pads, walls = [(12, 10), (12.7, 10)], [f'obs 0 1 b 0 0 4 11 {a} 20 {a} 20 {b} 11 {b}' for a, b in ((0, 9.8), (10.66, 20))]
    two = [x for n in (1, 2) for x in (f'net {n} 0 N{n}', pad(n, 1, 3, 7 + 2 * n), f'swap {n} 90 93', *(f'term {n} 2 1 {x} {y} 0' for x, y in pads[:n]))]
    for what, there, still in ('a way round', [], 0), ('none', walls, 1):
        code, _, result, _ = run([*head(20, 1), *nets, *(f'obs {90 + k} 1 b t 0.3 1 {x} {y}' for k, (x, y) in enumerate(pads)), *two, *there], 'seconds=2', 'tidy=1')
        at = {str(n): next((p for w in result if w[0] == 'track' and w[1] == str(n) for p in pads for q in (w[4:6], w[6:8]) if math.dist(p, map(float, q)) < 0.05), None) for n in (1, 2)}
        check(f'  and none passes over another pad to its own: {what}', not code and sum(w[0] == 'open' for w in result) == still and not (near := passes(result, pads, at, 0.3)), (at, near, [w[2:] for w in result if w[0] == 'laid']))


def laid_already():
    way = [(4, 5, 0, 8, 5, 0), (8, 5, 0, 8, 5, 3), (8, 5, 1, 8, 9, 1), (8, 9, 1, 12, 9, 1), (12, 9, 0, 12, 9, 3), (12, 9, 0, 16, 9, 0)]  # x, y, layer: not the shortest
    text = [*head(20, 4), 'net 1 0 ONE', 'net 2 0 TWO', pad(1, 1, 4, 5), pad(1, 2, 16, 9), pad(2, 1, 4, 14), pad(2, 2, 16, 14)]
    text += ['laid 1 2 ' + ' '.join(str(v if k % 3 == 2 else v * 10) for k, v in enumerate(w)) for w in way]
    code, _, _, told = run(text, 'gentle=1', 'seconds=0', 'tidy=0', 'polish=0')
    check('a line that hops over an inner layer is whole: it stays', not code and '1 nets stay as they were, 1 to lay' in told, told)
    code, _, result, _ = run([x for x in text if not x.startswith('laid 1 2 80 50 1')], 'gentle=1', 'seconds=0', 'tidy=0', 'polish=0')
    check('  one that lacks a piece is told, and as open if there is no time for it', not code and {w[1] for w in result if w[0] == 'open'} == {'1', '2'} and ['unfit', '1'] in result, result)
    code, _, result, _ = run([*text, 'obs 0 2 t 0 0.5 1 8 7'], 'gentle=1', 'seconds=0', 'tidy=0', 'polish=0')
    at = next((list(map(float, w[2:])) for w in result if w[:2] == ['unfit', '1']), None)
    check('  one with something in its way is told with the place', not code and at and at[0] == 8 and 5.8 < at[1] < 7, result)


def going_on():
    for seed in (1, 2, 3):
        spots = [(1 + 1.6 * i, 1 + 1.6 * j) for i in range(14) for j in range(14)]
        random.Random(seed).shuffle(spots)
        text = lambda n: [*head(24, 2), *(f'net {i} 0 N{i}' for i in range(1, n + 1)), *(pad(i, k, *spots[2 * i + k]) for i in range(1, n + 1) for k in (1, 2))]

        def laid(result):
            return {n: {tuple(w[2:]) for w in result if w[0] == 'laid' and w[1] == n} for n in {w[1] for w in result if w[0] == 'laid'}}
        first = run(text(40), 'seconds=4', 'tidy=1')[2]
        code, _, result, _ = run([*text(45), *(' '.join(w) for w in first if w[0] == 'laid')], 'seconds=4', 'tidy=0', 'polish=0')
        was, now = laid(first), laid(result)
        stay = sum(was[n] == now.get(n) for n in was)
        still = sorted(w[1] for w in result if w[0] == 'open')
        check('five lines more among forty: most of these stay as they lie, and none is open', not code and len(was) == 40 and stay >= 26 and not still, f'{stay} of {len(was)} stay, open {still}')


def crowd(seed, count):
    """A board of 24 mm so full that lines stay open"""
    spots = [(1 + 1.6 * i, 1 + 1.6 * j) for i in range(14) for j in range(14)]
    random.Random(seed).shuffle(spots)
    return [*head(24, 2), *(f'net {i} 0 N{i}' for i in range(1, count + 1)), *(pad(i, k, *spots[2 * i + k - 3]) for i in range(1, count + 1) for k in (1, 2))]


def said_first():
    still = lambda result: {w[1] for w in result if w[0] == 'open'}
    lost = []
    for seed in (1, 3, 5, 7, 8):
        text = crowd(seed, 80)
        first = sorted(still(run(text, 'seconds=2', 'tidy=1')[2]), key=int)[:6]
        with tempfile.NamedTemporaryFile('w') as f:
            f.write(''.join(f'first {n}\n' for n in first))
            f.flush()
            code, _, result, _ = run(text, 'seconds=2', 'tidy=1', f'steer={f.name}')
        lost.append(len(still(result) & set(first)) if not code and len(first) == 6 else 99)
    check('six nets that a search left open, now first, on five boards: laid, but for two of the thirty at most', sum(lost) <= 2, f'open {lost}')


def never_worse():
    count = lambda result: sum(int(w[2]) for w in result if w[0] == 'open')
    for seed in (4, 5, 7):
        text = crowd(seed, 90)
        was = run(text, 'seconds=4', 'tidy=2')[2]
        code, _, result, told = run([*text, *(' '.join(w) for w in was if w[0] == 'laid')], 'seconds=1', 'tidy=0', 'polish=0')
        check('going on from a plan with open lines, with little time: no more are open', not code and 0 < count(was) >= count(result), f'{count(was)} before, {count(result)} after, {told[-200:]}')


def side_by_side():
    # From two rows of balls round a corner to the far side of a row of pins, so that the outermost at one end is the innermost at the other.
    # Ball 2 stands in the second row: its shortest way takes the gap that its neighbour needs
    balls, pins = [(5, 10), (5.8, 10.8), (5, 11.6), (5.8, 12.4), (5.8, 13.2), (5.8, 14)], [(16 - .8 * k, 4) for k in range(6)]
    fine = [x.replace('0.2 0.2 0.2 0.2', '0.15 0.15 0.15 0.15').replace('class 0 0.2', 'class 0 0.15') for x in head(20, 1)]
    nets, body = [f'net {k + 1} 0 N{k + 1}' for k in range(6)], ['obs 0 1 b 0 0 4 11 4.6 17 4.6 17 9 11 9', 'obs 0 1 b 0 0 4 1 9 4.6 9 4.6 15 1 15']
    ends = [f'term {k + 1} {end} 1 {x} {y} 0' for end, row in ((1, balls), (2, pins)) for k, (x, y) in enumerate(row)]
    there = [f'obs {k + 1} 1 b t 0.2 1 {x} {y}' for row in (balls, pins) for k, (x, y) in enumerate(row)]
    order = lambda gap: f'bundle {gap} ' + ' '.join(f'{k + 1} {a} {b} {c} {d}' for k, ((a, b), (c, d)) in enumerate(zip(balls, pins)))
    options = 'seconds=5', 'tidy=0', 'polish=0', 'gentle=1'

    def nearest(result):
        """Between tracks of two nets, from edge to edge; and which share of their length is nearer to one another than 0.6 mm"""
        ends = [(w[1], tuple(map(float, w[4:6])), tuple(map(float, w[6:8]))) for w in result if w[0] == 'track']
        places = [(n, tuple(x + (y - x) * k / many for x, y in zip(a, b))) for n, a, b in ends for many in [math.ceil(math.dist(a, b) / 0.05)] for k in range(many + 1)]  # a long piece counts for more
        near = [min(math.dist(p, q) for m, q in places if m != n) - 0.15 for n, p in places]
        return min(near), sum(x < 0.6 for x in near) / len(near)
    code, _, result, told = run([*fine, *nets, *body, *there, *ends, order(0)], *options)
    laid = {w[1] for w in result if w[0] == 'track'}
    check('a bundle round a corner: all of it on one layer', not code and len(laid) == 6 and not any(w[0] in ('via', 'open', 'aside') for w in result) and nearest(result)[0] > 0.149, (sorted(laid), nearest(result), told[-600:]))
    close = nearest(result)[1]
    code, _, result, _ = run([*fine, *nets, *body, *there, *ends, order(0.8)], *options)
    check('  and apart where there is room', not code and len({w[1] for w in result if w[0] == 'track'}) == 6 and nearest(result)[1] < 0.7 * close and nearest(result)[0] > 0.149, (close, nearest(result)))
    wall = ['obs 0 1 b 0 0 4 8 0 8.2 0 8.2 1.5 8 1.5', 'obs 0 1 b 0 0 4 8 2.5 8.2 2.5 8.2 20 8 20']  # room for three
    code, _, result, _ = run([*fine, *nets, *body, *there, *ends, *wall, order(0)], *options)
    laid, aside = {w[1] for w in result if w[0] == 'track'}, {w[1] for w in result if w[0] == 'aside'}
    check('  if there is room for some only: as many as go, the others are told', not code and len(laid) == 3 and len(aside) == 3 and not laid & aside, (laid, aside))


def detours():
    # Two pads 2 mm apart, a wall between them: 50 mm round it. A third pad of the net hangs on the first
    text = [*head(40, 1), 'net 1 0 ONE', 'net 2 0 TWO', pad(1, 1, 19, 5), pad(1, 2, 21, 5), pad(1, 3, 15, 5), pad(2, 1, 5, 35), pad(2, 2, 35, 35), 'obs 0 1 b 0 0 4 19.9 0 20.1 0 20.1 28 19.9 28']
    for far, still in (0, 0), (10, 1):
        code, _, result, told = run(text, 'seconds=2', 'tidy=1', f'far={far}')
        one = [w for w in result if w[0] == 'track' and w[1] == '1']
        found = [w for w in result if w[0] == 'far']
        check(f'a line of 2 mm that goes 50 round a wall, far={far}', not code and sum(int(w[2]) for w in result if w[0] == 'open') == still and len(found) == still and f'{still} open' in told.split('polished: ')[1] and
              (not still or max(float(w[k]) for w in one for k in (4, 6)) < 20 and one and float(found[0][2]) > 40), (found, one[:3]))


def nothing_twice():
    """Runs one after the other, each with what the ones before have laid"""
    # A net of 0.8 mm with a thin piece in a lane that is too narrow for more, out of which two other pads are to be reached; and one line of another net each time
    walls = [f'obs 0 1 b 0 0.1 2 3 {y} 6.5 {y}' for y in (4.6, 5.4)] + ['obs 0 1 b 0 0.1 2 3 4.6 3 5.4']
    top = [line.replace('class 0 0.2', 'class 0 0.8').replace('class 1 0.1', 'class 1 0.4') for line in head(20, 1)] + ['class 2 0.2 0.6 0.3', *(f'clr {a} 2 0.2 0.2 0.2 0.2' for a in range(3))]
    have, found = [(1, 0.4, (4.03, 5.02), (5, 5))], []
    ends = lambda p: (p[0], *sorted(p[2:]))
    for k in range(6):
        lines = [*top, *walls, 'net 1 0 WIDE', 'net 2 2 OTHER', *(pad(1, c, *at) for c, at in ((8, (15, 5)), (9, (15, 9))) if not k), pad(2, 1, 3 + 2 * k, 15), pad(2, 2, 3 + 2 * k, 18)]
        for n, w, a, b in have:
            lines += [f'obs {n} 1 b 0 {w / 2} 2 {a[0]} {a[1]} {b[0]} {b[1]}', *(f'term {n} 5 1 {x} {y} 0' for x, y in (a, b) if n == 1)]
        code, _, result, _ = run(lines, 'seconds=1', 'tidy=0.5')
        new = [(int(w[1]), float(w[3]), (float(w[4]), float(w[5])), (float(w[6]), float(w[7]))) for w in result if w[0] == 'track']
        found.append((code, sum(w[0] == 'open' for w in result), len(new) - len({ends(p) for p in new}), len({ends(p) for p in new} & {ends(p) for p in have}), sum(p[0] == 1 for p in new)))
        have += new
    check('a net with a piece that its own width does not reach: joined, and nothing is written twice', found[0][:4] == (0, 0, 0, 0) and found[0][4] > 1, f'{found[0]}')
    check('  nor again by the next runs, which lay other lines', all(f == (0, 0, 0, 0, 0) for f in found[1:]), f'exit code, open, alike, there already, of this net: {found[1:]}')


def wider_than_its_via():
    # One layer is shut from x = 10.05 on, the other up to `left`: vias of 0.4 fit from left + 0.4 to 9.6, tracks of 1 mm end from left + 0.7 to 9.35
    wide = [line.replace('0.2 0.6 0.3', '1 0.4 0.2').replace('0.1 0.6 0.3', '0.5 0.4 0.2') for line in head(20, 2)]
    for what, left, fits in ('room for it', 8.25, True), ('room for the via only', 8.65, False):
        shut = [(0, 10.05, 20.0), (1, 0.0, left)]
        code, _, result, _ = run([*wide, 'net 1 0 ONE', pad(1, 1, 5, 10), pad(1, 2, 15, 10).replace('term 1 2 1', 'term 1 2 2'),
                                  *(f'obs 0 {1 << l} b t 0 4 {a} 0 {b} 0 {b} 20 {a} 20' for l, a, b in shut)], 'seconds=2', 'tidy=0.5')
        near = [w for w in result if w[0] == 'track' for l, a, b in shut if w[2] == f'L{l}' and max(max(a - float(x), float(x) - b) for x in (w[4], w[6])) >= 0
                and min(max(a - float(x), float(x) - b) for x in (w[4], w[6])) < float(w[3]) / 2 + 0.2 - 1e-6]
        still = any(w[0] == 'open' for w in result)
        check(f'a wide track to a smaller via, {what}: ' + ('laid' if fits else 'left open') + ', and nowhere too near', not code and not near and still != fits, f'open: {still}, too near: {near}')


def without_rules():
    code, _, result, _ = run([*head(20, 1), 'net 1 0 ONE', pad(1, 1, 5, 5), pad(1, 2, 15, 5), 'obs 0 1 b 7 0.1 2 10 0 10 20'], 'seconds=1', 'tidy=0')
    check('an obstacle with rules that ask nothing of anybody is none', not code and any(w[0] == 'track' for w in result), f'exit code {code}')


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
swapped()
laid_already()
going_on()
said_first()
never_worse()
side_by_side()
detours()
nothing_twice()
wider_than_its_via()
without_rules()
in_time()
print(f'{failed} failed')
sys.exit(bool(failed))
