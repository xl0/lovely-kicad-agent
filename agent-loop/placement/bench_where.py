#!/usr/bin/env python3
"""Does `kc place --measure` find a part that stands badly, and does `--where` find a good place for it? One plug or chip at a time is put, with its small parts, to a random
free place where the lines are longer by 1.5 % of all; then the board is asked. README.md.

    bench_where.py ask BOARD.kicad_pro ... [--parts 20] [--verbose]    how often it is named, how early, and whether its old place or one as good is offered
    bench_where.py names BOARD.kicad_pro ...                           what is named on boards as they are
    bench_where.py route BOARD.kicad_pro OUT WHAT ... [--seconds 40] [--seeds 3]    the router's word, all lines from nothing: open/mm/vias of each seed. WHAT: `as-is`, `bad:U3`: put
                                                                       to a bad place, `mended:U3`: from there to the first place offered, `moved:U3`: from where it lies to that

ROUTING_LAB and KICAD_AGENT_PREFIX as in routing/README.md. Run it with the skill's Python."""
import argparse
import copy
import os
import random
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, f'{HERE}/../routing']
import bench  # noqa: E402  (finds KiCad's bindings)
import lab  # noqa: E402
from kicad_agent import placeio, where  # noqa: E402
from kicad_agent.boardio import refill, snapshot  # noqa: E402

WORSE = 0.015  # of all lines


def poses(lie, group, place):
    """{part: (x, y, angle)} with the group's head at a place, the others as they lie to it"""
    head, out = lie.parts[group.head], {}
    for i in group.all:
        p = lie.parts[i]
        u, v = where.turned((p.x - head.x, p.y - head.y), place.angle - head.angle)
        out[i] = place.x + u, place.y + v, (p.angle + place.angle - head.angle) % 360
    return out


def moved(read, to):
    """The same board with these parts elsewhere, without KiCad"""
    text, parts, told, silent = read
    parts, lines = [copy.copy(p) for p in parts], text.split('\n')
    for i, (x, y, angle) in to.items():
        parts[i].x, parts[i].y, parts[i].angle = x, y, angle
    for k, line in enumerate(lines):
        if line.startswith('part ') and int((w := line.split())[1]) in to:
            lines[k] = ' '.join([*w[:4], *map(str, to[int(w[1])]), *w[7:]])
    return '\n'.join(lines), parts, told, silent


def bad(lie, group):
    """A place, free for all of the group, where its lines are longer; None if there is none"""
    worse = [p for p in lie.places(group, 300, soft=False) if p.how == 0 and p.mm > lie.now(group) + WORSE * lie.length]
    return random.Random(lie.parts[group.head].ref).choice(worse) if worse else None


def ask(read, group, old):
    """Of a board on which this group was moved: (its place among all that are named, among those of its kind, None if it isn't; whether its old place, or one as good, is offered; Place)"""
    lie = where.Lie(*read)
    mine = next(g for g in lie.groups if g.head == group.head)
    kinds = where.badly(lie)
    rank = lambda of: next((k for k, x in enumerate(sorted(of, key=lambda x: -x[0]), 1) if x[1].head == group.head), None)
    offered = lie.places(mine)
    at, mm = old
    near = [p for p in offered if (p.x - at[0]) ** 2 + (p.y - at[1]) ** 2 < 8 ** 2]
    good = [p for p in offered if p.mm < 1.03 * mm + 2]
    return rank(sum(kinds, [])), rank(kinds[0]) or rank(kinds[1]), bool(near), bool(good), offered


def read_of(project):
    with lab.opened(project[:-3] + 'pcb') as board:
        return where.read(board)


def asked(projects, n, verbose):
    every = []
    for project in projects:
        read = read_of(project)
        lie, out = where.Lie(*read), []
        groups = [g for g in lie.groups if len(lie.pulls(g, 0)) > 1]
        random.Random(1).shuffle(groups)
        for g in groups:
            if len(out) < n and (to := bad(lie, g)):
                p = lie.parts[g.head]
                out.append(ask(moved(read, poses(lie, g, to)), g, ((p.x, p.y), lie.now(g))))
                if verbose:
                    print(f'  {p.ref}: {lie.now(g):.0f} -> {to.mm:.0f} mm; named {out[-1][0]}, of its kind {out[-1][1]}; old place {out[-1][2]}, as good {out[-1][3]}', flush=True)
        every += out
        print(told(os.path.basename(project)[:-10], out), flush=True)
    print(told('all', every))


def told(name, out):
    count = lambda k, most: sum(x[k] is not None and x[k] <= most for x in out)
    return (f'{name:30} {len(out):3} moved; named {count(0, 999):3}, first {count(0, 1):3}, among three {count(0, 3):3}; of its kind first {count(1, 1):3}, among three {count(1, 3):3}; '
            f'old place offered {sum(x[2] for x in out):3}, that or one as good {sum(x[2] or x[3] for x in out):3}')


def names(projects):
    for project in projects:
        lie = where.Lie(*read_of(project))
        print(os.path.basename(project)[:-10], f'{lie.length:.0f} mm')
        for title, of in zip(('stands badly', 'bound'), where.badly(lie)):
            for gain, g, now, place, why in of:
                print(f'  {title}: {lie.parts[g.head].ref} {why}, {len(lie.pulls(g, 0))} lines, {now:.0f} -> {place.mm:.0f}, {gain / lie.length:.1%}, how {place.how}')


def routed(project, out, what, seconds, seeds):
    if not os.path.exists(f'{out}/bare'):
        bench.strip(project, out)
    for one in what:
        kind, _, ref = one.partition(':')
        d = f'{out}/{one.replace(":", "-")}'
        with lab.opened(lab.copy_of(f'{out}/bare', d)) as board:
            read = where.read(board)
            lie, to = where.Lie(*read), {}
            before = lie.length
            if ref:
                g = next(g for g in lie.groups if lie.parts[g.head].ref == ref)
                if kind != 'moved':
                    place = bad(lie, g)
                    to = poses(lie, g, place)
                if kind != 'bad':
                    there = where.Lie(*moved(read, to))
                    g = next(x for x in there.groups if x.head == g.head)
                    place = next(p for p in there.places(g) if p.how == 0)
                    to.update(poses(there, g, place))
                lie = where.Lie(*moved(read, to))
                placeio.put(board, to, read[1])
                refill(board)
            every = [x for v in lie.trees.values() for x in v]
            text, _, lines = snapshot(board, 0.1, bench.power(out))
        with open(f'{d}/snapshot', 'w') as f:
            f.write(text)
        said = []
        for seed in range(1, seeds + 1):
            log = subprocess.run([lab.ROUTER, f'{d}/snapshot', f'{d}/result.{seed}', f'seed={seed}', 'threads=2', f'seconds={seconds}', f'tidy={seconds // 4}'], stderr=subprocess.PIPE, text=True, check=True).stderr
            m = re.search(r'polished: (\d+) open, (\d+) starved, ([\d.e+]+) mm, (\d+) vias', log)
            said.append(f'{m[1]}/{float(m[3]):.0f}/{m[4]}')
        print(f'{os.path.basename(project)[:-10]} {one}: {" ".join(said)} of {lines} lines; half perimeters {before:.0f} -> {lie.length:.0f} mm, crossings {where.crossings(every, every) // 2}', flush=True)
        shutil.rmtree(d)


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
sub = p.add_subparsers(dest='do', required=True)
s = sub.add_parser('ask'); s.add_argument('boards', nargs='+'); s.add_argument('--parts', type=int, default=20); s.add_argument('--verbose', action='store_true')
s = sub.add_parser('names'); s.add_argument('boards', nargs='+')
s = sub.add_parser('route'); s.add_argument('board'); s.add_argument('out'); s.add_argument('what', nargs='+'); s.add_argument('--seconds', type=int, default=40); s.add_argument('--seeds', type=int, default=3)
a = p.parse_args()
if a.do == 'ask':
    asked(a.boards, a.parts, a.verbose)
elif a.do == 'names':
    names(a.boards)
else:
    routed(a.board, a.out, a.what, a.seconds, a.seeds)
