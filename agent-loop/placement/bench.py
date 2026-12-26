#!/usr/bin/env python3
"""Lifts the small parts off boards with good placements, puts them back with the placer, and routes both with the same router. README.md.

    bench.py strip BOARD.kicad_pro OUT [--ics] [--fix REF...] [--free REF...]   OUT/bare: no tracks, only the large zones; OUT/board: for the placer
    bench.py place OUT NAME [key=value ...]                      OUT/NAME.1, .2 ...: results of the placer; its figures
    bench.py judge OUT RESULT... [--seconds 30] [--seeds 4]      routes `bare` as it is and with each result; a line each, pictures

Run it with the skill's Python: skills/kicad/.venv/bin/python."""
import argparse
import collections
import concurrent.futures
import fnmatch
import json
import math
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, f'{HERE}/../routing')
import lab as routing  # noqa: E402  (finds KiCad's bindings)
from kipy.board_types import Zone  # noqa: E402
from kicad_agent import placeio  # noqa: E402
from kicad_agent.boardio import MM, flat, lay, ratsnest, refill, snapshot  # noqa: E402

PLACER = os.environ.get('PLACER', f'{routing.KICAD}/bin/kicad-placer')
opened, pcb_of = routing.opened, routing.pcb_of
STAYS = ('J', 'P', 'CN', 'H', 'MH', 'USB', 'SW', 'S', 'BT', 'BAT', 'FID', 'LOGO', 'G', 'X', 'TP', 'ANT', 'AE', 'KEY', 'MK')


def small(part):
    """Two or three pads, up to 4 mm: what is put around the rest"""
    return part.letters in ('C', 'R', 'L', 'D', 'FB', 'Y', 'Q', 'F', 'RN', 'RV') and len(part.pads) <= 8 and max((math.hypot(p.position.x, p.position.y) for p in part.pads), default=0) < 4 * MM


def choice(ics, fixed, freed=()):
    """Which parts the lab lifts off"""
    def free(part):
        if part.locked or any(fnmatch.fnmatchcase(part.ref, x) for x in fixed) or not part.pads or not any(part.nets):
            return False
        return small(part) or any(fnmatch.fnmatchcase(part.ref, x) for x in freed) or ics and part.letters not in STAYS and max(math.hypot(p.position.x, p.position.y) for p in part.pads) < 9 * MM
    return free


def strip(project, out, ics=False, fixed=(), freed=()):
    os.makedirs(out)
    routing.strip(project, f'{out}/x')
    shutil.move(f'{out}/x/bare', f'{out}/bare')
    shutil.move(f'{out}/x/original', f'{out}/original')
    os.rmdir(f'{out}/x')
    with opened(pcb_of(f'{out}/bare'), save=True) as board:
        # Pours made for the old places say nothing about the new ones: those stay that fill much of the board
        outline = placeio.outline_area(board, board.get_footprints())
        gone = [z for z in board.get_zones() if not z.is_rule_area() and sum(placeio.size(flat(q.outline)) for q in z.proto.outline.polygons) < placeio.PLANE * outline]
        if gone:
            board.remove_items(gone)
        refill(board)
    write(out, ics, fixed, freed)


def text_of(out, board):
    how = json.load(open(f'{out}/lab.json'))
    loose = json.load(open(pcb_of(f'{out}/bare')[:-3] + 'pro'))['board']['design_settings'].get('rule_severities', {}).get('courtyards_overlap') == 'ignore'
    return placeio.placement(board, choice(how['ics'], how['fixed'], how['freed']), taken=power(out), loose=loose)


def write(out, ics=False, fixed=(), freed=()):
    json.dump({'ics': ics, 'fixed': list(fixed), 'freed': list(freed)}, open(f'{out}/lab.json', 'w'))
    with opened(pcb_of(f'{out}/bare')) as board:
        text, parts, told = text_of(out, board)
        open(f'{out}/board', 'w').write(text)
        for i, what in ((i, str(r)) for i, r in told.items()):
            print(f'  {parts[i].ref} {parts[i].value}: {what}')


def power(out):
    """Inner layers that are planes by the board's word or by what fills them: no tracks there"""
    head = open(pcb_of(f'{out}/bare')).read(20000)
    return {m[1] for m in re.finditer(r'\(\d+ "(In\d+)\.Cu" power\b', head)} | set(json.load(open(f'{out}/lab.json')).get('taken', []) if os.path.exists(f'{out}/lab.json') else [])


def place(out, name, options):
    r = subprocess.run([PLACER, f'{out}/board', f'{out}/{name}', *options], stderr=subprocess.PIPE, text=True)
    print(r.stderr, end='', flush=True)
    r.check_returncode()


def loops_of(board, parts):
    """For each supply pin of a chip that has a capacitor within reach of its net: mm round the loop over the nearest one"""
    where = {p.id.value: (p.position.x / MM, p.position.y / MM) for p in board.get_pads()}
    at = lambda p, k: where[p.pads[k].id.value]
    ground = lambda n: placeio.GROUND.search(n)
    caps, out = collections.defaultdict(list), []
    for p in parts:
        if p.letters.startswith('C') and len(p.pads) == 2 and sum(map(bool, map(ground, p.nets))) == 1:
            k = 0 if ground(p.nets[1]) else 1
            caps[p.nets[k]].append((at(p, k), at(p, 1 - k)))
    for p in parts:
        grounds = [at(p, k) for k, n in enumerate(p.nets) if ground(n)]
        for net in set(p.nets) & set(caps) if len(p.pads) > 2 and grounds and not p.letters.startswith(('J', 'P', 'C')) else ():
            # as many pins as there are capacitors for them, the best served first
            reach = sorted(min(math.dist(at(p, k), c) + math.dist(c, g) + min(math.dist(g, x) for x in grounds) for c, g in caps[net]) for k, n in enumerate(p.nets) if n == net)
            out += reach[:1]
    return out


def judged(out, result, seconds, seeds, step, quick=False, threads=2):
    """Routes one placement; `bare`: the one that was there"""
    d = f'{out}/r-{result}'
    pcb = routing.copy_of(f'{out}/bare', d)
    r = {'name': result}
    with opened(pcb, save=True) as board:
        text, parts, told = text_of(out, board)
        if result != 'bare':
            placeio.put(board, placeio.result_of(f'{out}/{result}')[0], parts)
            refill(board)
            text, parts, told = text_of(out, board)
        open(f'{d}/board', 'w').write(text)
        subprocess.run([PLACER, f'{d}/board', f'{d}/figures', 'moves=0'], check=True, stderr=subprocess.DEVNULL)
        r.update(placeio.result_of(f'{d}/figures')[1])
        if result != 'bare':
            r.update({k: v for k, v in placeio.result_of(f'{out}/{result}')[1].items() if k in ('kinds', 'single')})
        w = loops_of(board, parts)
        r['loops'] = f'{sum(w) / len(w):.1f}/{max(w):.1f}' if w else '-'
        planes = power(out)
        for k in range(2):  # what the filled zones lose to the tracks is laid in the next round
            text, names, connections = snapshot(board, step, planes)
            r.setdefault('lines', connections)
            if not connections:
                break
            open(f'{d}/snapshot{k}', 'w').write(text)
            runs = [subprocess.Popen(['nice', '-n', '5', routing.ROUTER, f'{d}/snapshot{k}', f'{d}/result{k}.{s}', f'seed={s}', f'threads={threads}', f'seconds={seconds}', f'tidy={seconds // 3}'],
                                     stderr=open(f'{d}/log{k}.{s}', 'w')) for s in range(1, seeds + 1)]
            assert not any([x.wait() for x in runs]), f'{d}: the router failed'
            logs = [re.search(r'polished: (\d+) open, (\d+) starved, ([\d.e+]+) mm, (\d+) vias', open(f'{d}/log{k}.{s}').read()) for s in range(1, seeds + 1)]
            opens = [int(m[1]) for m in logs]
            r.setdefault('seeds', opens)
            best = min(range(seeds), key=lambda s: (opens[s], int(logs[s][2]), float(logs[s][3]) + 4 * int(logs[s][4])))
            r['quick'] = [f'{m[1]}/{float(m[3]):.0f}/{m[4]}' for m in logs]
            if quick:
                return r
            lay(board, f'{d}/result{k}.{best + 1}', names)
        r['open'] = len(ratsnest(board))
        r['routed'] = round(sum(t.length() for t in board.get_tracks()) / MM)
        r['routed vias'] = len(board.get_vias())
    drc, _ = routing.violations(d)
    r['drc'] = {k: v for k, v in drc.items() if k in (*routing.SERIOUS, 'courtyards_overlap', 'pth_inside_courtyard') and v}
    json.dump(r, open(f'{d}/judged.json', 'w'))
    return r


def line(r):
    short = lambda v: str(v).split()[0]
    placer = (f"loops {r['loops']} | lines {short(r['wire'])}, crossings {r['crossings']}; ways {short(r['length'])}, vias {r['vias']}, shared {r['shared']}, walls {r['walls']}, "
              f"walled {r['walled']}, lying {short(r['lying'])}, cost {r['cost']}; kinds {r.get('kinds')}, single {r.get('single')}")
    if 'open' not in r:
        return f"{r['name']:8} {' '.join(r['quick']):40} | {placer}"
    return f"{r['name']:8} open {r['open']:3} {r.get('seeds', '')} of {r['lines']}, {r['routed']} mm, {r['routed vias']} vias | {placer} | {r['drc']}"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='what', required=True)
    s = sub.add_parser('strip'); s.add_argument('project'); s.add_argument('out'); s.add_argument('--ics', action='store_true'); s.add_argument('--fix', nargs='*', default=[]); s.add_argument('--free', nargs='*', default=[])
    s = sub.add_parser('write'); s.add_argument('out'); s.add_argument('--ics', action='store_true'); s.add_argument('--fix', nargs='*', default=[]); s.add_argument('--free', nargs='*', default=[])
    s = sub.add_parser('place'); s.add_argument('out'); s.add_argument('name'); s.add_argument('options', nargs='*')
    s = sub.add_parser('judge'); s.add_argument('out'); s.add_argument('results', nargs='+'); s.add_argument('--seconds', type=int, default=30)
    s.add_argument('--seeds', type=int, default=4); s.add_argument('--step', type=float, default=0.1); s.add_argument('--jobs', type=int, default=3)
    s.add_argument('--threads', type=int, default=2, help='of each router')
    s.add_argument('--quick', action='store_true', help='the router alone: open/mm/vias of each seed')
    a = p.parse_args()
    if a.what == 'strip':
        strip(a.project, a.out, a.ics, a.fix, a.free)
    elif a.what == 'write':
        write(a.out, a.ics, a.fix, a.free)
    elif a.what == 'place':
        place(a.out, a.name, a.options)
    else:
        with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
            for r in pool.map(lambda x: judged(a.out, x, a.seconds, a.seeds, a.step, a.quick, a.threads), a.results):
                print(line(r), flush=True)
        for x in a.results if not a.quick else ():
            routing.picture(f'{a.out}/r-{x}', f'{a.out}/r-{x}.png')


if __name__ == '__main__':
    main()
