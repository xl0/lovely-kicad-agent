#!/usr/bin/env python3
"""`pcb.edit(..., clean=True)` against KiCad's rule check. Random edits on demos: parts moved, tracks, vias, several of these in one block. Each is made with
`clean=True`; one that is refused is made without. Then the whole check, and the board is put back.
KEPT and the check finds an error that this edit made: missed. REFUSED and the check finds none at what it moved or made: a false alarm.

    KICAD_AGENT_PREFIX=dist/NAME test_clean.py [--boards BOARD ...] [--edits 40] [--seed 1] [--rules FILE.kicad_dru ...] [--own] [--source KICAD_SOURCE_TREE] [--show]

Ends with 1 if more than one of fifty kept edits has an error, or more than one of fifty refusals is a false alarm."""
import argparse
import collections
import concurrent.futures
import contextlib
import io
import math
import multiprocessing
import os
import shutil
import sys
import tempfile
import time

import lab
import test_room
from kicad_agent import route
from kicad_agent.board import Unclean
from kipy.proto.board import board_rules_pb2
from kipy.proto.common.types.base_types_pb2 import RuleSeverity

BOARDS = ['stickhub/StickHub', 'cm5_minima/CM5_MINIMA_3', 'royalblue54L_feather/RoyalBlue54L-Feather', 'openair-max/One-Air-Max', 'interf_u/interf_u', 'pic_programmer/pic_programmer',
          'kit-dev-coldfire-xilinx_5213/kit-dev-coldfire-xilinx_5213', 'tiny_tapeout/tinytapeout-demo', 'video/video']
KINDS = test_room.KINDS | {board_rules_pb2.DRCET_OVERLAPPING_FOOTPRINTS}
DRAWS = 12
TOLD = {}  # what KiCad says of a marker
ADVICE = {'paste'}  # reasons of kc's own, which no rule of KiCad's asks for


def markers(api):
    found = [m for m in api.run_drc(report_all_track_errors=True, poll_interval_seconds=0.02) if m.severity != RuleSeverity.RS_IGNORE]
    key = lambda m: (m.error_type, tuple(sorted(i.value for i in m.items)), m.layer)
    TOLD.update({key(m): m.description for m in found})
    return collections.Counter(map(key, found))


def random_edit(bed, parts, reach):
    """(in words, a function that makes it in a block)"""
    r, steps, words = bed.random, [], []
    near = lambda at, far: (round(at[0] + r.uniform(-far, far), 2), round(at[1] + r.uniform(-far, far), 2))
    for kind in r.choice((['move'], ['move'], ['track'], ['via'], ['track', 'via'], ['move', 'track'])):
        part = r.choice(parts)
        pads = [p for p in part.pads if p.net and p.number and '.' not in p.number and sum(q.number == p.number for q in part.pads) == 1]
        if kind == 'move' or not pads:
            to, angle = near(r.choice([part.at, part.at, bed.beside(1)]), r.choice((0.2, 1, 4))), r.choice((None, None, 90, 180, 270))
            steps.append(lambda e, p=part.ref, to=to, angle=angle: e.move(p, to=to, angle=angle))
            words.append(f'{part.ref} to {to[0]:g},{to[1]:g} {angle}')
            continue
        pad = r.choice(pads)
        same = [q.at for q in reach.get(pad.net, ()) if str(q) != str(pad) and math.dist(q.at, pad.at) < 6]
        to = r.choice(same) if same and r.random() < 0.6 else near(pad.at, 2.5)
        if kind == 'track':
            steps.append(lambda e, p=str(pad), to=to: e.track(p, to))
            words.append(f'track {pad} - {to[0]:g},{to[1]:g}')
        else:
            steps.append(lambda e, p=str(pad), to=to: e.track(p, e.via(to, net=e._pad(p).net)))
            words.append(f'via for {pad} at {to[0]:g},{to[1]:g}')
    return ', '.join(words), lambda e: [s(e) for s in steps]


def tried(name, rules, a):
    out, t = tempfile.mkdtemp(prefix='c', dir=lab.LAB), time.time()
    demo = f'{a.source}/demos/{name}.kicad_pro'
    shutil.copytree(os.path.dirname(demo), out, dirs_exist_ok=True, ignore=shutil.ignore_patterns('*-backups', '*.step', '*.wrl', '*.kicad_prl', '*.png', '.git'))
    project = f'{out}/{os.path.basename(name)}'
    if rules:
        shutil.copy(rules, project + '.kicad_dru')
    lab.cli('pcb', 'upgrade', project + '.kicad_pcb')
    count, why, others, lines = collections.Counter(), collections.Counter(), collections.Counter(), []
    with route.opened(project, tempfile.mkdtemp(dir=lab.LAB)) as s:
        api = s.pcb.api
        api.refill_zones(poll_interval_seconds=0.05)
        bed = test_room.Bed(api, a.seed)
        if a.own:  # as a person gives them to a fine-pitch part, or to one for high voltage
            some = [f for f in api.get_footprints() if bed.random.random() < 0.3]
            for f in some:
                f.proto.overrides.copper_clearance.value_nm = bed.random.choice((60000, 100000, 300000, 500000))
            api.update_items(some)
        silent = not api.get_design_rules().rules.proto.constraints.hole_clearance.value_nm  # then KiCad says nothing of copper in the hole of another
        before = markers(api)
        full = lambda found: {k for k, n in collections.Counter(k for k, *_ in found.elements()).items() if n >= test_room.LIMIT}  # KiCad tells no more of a kind
        parts = [p for p in s.pcb.parts() if p.pads and sum(q.ref == p.ref for q in s.pcb.parts()) == 1]
        reach = collections.defaultdict(list)
        for p in parts:
            for q in p.pads:
                reach[q.net].append(q)
        for k in range(a.edits):
            was = {x.id.value: x for x in api.get_footprints()}
            copper = {x.id.value: x.net.name for x in (*api.get_tracks(), *api.get_vias())}
            for _ in range(DRAWS if k % 2 else 1):  # every other one is drawn until it is clean: most are not
                words, make = random_edit(bed, parts, reach)
                refused = None
                with contextlib.redirect_stdout(io.StringIO()):
                    try:
                        e = s.pcb.edit('try', clean=True)
                        with e:
                            make(e)
                        break
                    except Unclean:
                        refused = e.against
            if refused is not None:
                with contextlib.redirect_stdout(io.StringIO()):
                    e = s.pcb.edit('try', clean=True, allow='*')
                    with e:
                        make(e)
            now = markers(api)
            made = {x.id.value: x for x in (*api.get_tracks(), *api.get_vias()) if x.id.value not in copper}
            moved = [f for f in was.values() if f.id.value in e._placed]
            mine = {*made, *(f.id.value for f in moved), *(i.id.value for f in moved for i in f.definition.items if hasattr(getattr(i, 'id', None), 'value'))}
            at_mine = lambda found: collections.Counter({k: n for k, n in found.items() if mine & set(k[1])})
            fresh = at_mine(now - before)
            errors, all_ = [k for k in fresh if k[0] in KINDS], [k for k in at_mine(now) if k[0] in KINDS]
            others.update({test_room.kind_name(k[0]) for k in fresh if k[0] not in KINDS | test_room.JOINING})
            nets = {i.net.name for i in e._drawn}
            lost = [x for x in made.values() if x.net.name not in nets]
            blind = full(now) & KINDS
            if refused is None:
                count['kept'] += 1
                if errors or lost:
                    count['MISSED'] += 1
                    lines.append(f'    MISSED {words}: {"; ".join(sorted({f"{test_room.kind_name(k[0])} {TOLD[k]}" for k in errors})[:3])}' + ', took another net' * bool(lost))
            else:
                real = [r for r in refused if r.kind not in ADVICE]
                count['refused' if real else 'refused by advice only'] += 1
                why.update({r.kind for r in refused})
                if real and not all_ and silent and any(p.number == '' or r.text.count('a hole of ') for r in real for f in moved for p in f.definition.items if hasattr(p, 'number')):
                    count['refused for a hole, KiCad silent'] += 1
                elif real and not all_ and not lost and not blind and not ({r.kind for r in real} <= {'layer'}):
                    count['FALSE'] += 1
                    lines.append(f'    FALSE {words}: {"; ".join(r.text for r in real[:3])}')
            if made:
                api.remove_items(list(made.values()))
            if moved:
                api.update_items(moved)
            api.refill_zones(poll_interval_seconds=0.05)
        if back := (markers(api) - before) + (before - markers(api)):
            lines.append(f'    the board is not as it was: {len(back)} markers differ, {dict(collections.Counter(test_room.kind_name(k[0]) for k in back))}')
    lines.insert(0, f'{time.time() - t:4.0f} s  {name}{" with " + os.path.basename(rules) if rules else ""}: {dict(count)}; reasons: {dict(why)}; what the check says else of these: {dict(others)}')
    return lines, count


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--boards', nargs='+', default=BOARDS)
    p.add_argument('--source', default=f'{lab.HERE}/../../kicad')
    p.add_argument('--seed', type=int, default=1)
    p.add_argument('--edits', type=int, default=40)
    p.add_argument('--rules', nargs='+', default=[None])
    p.add_argument('--own', action='store_true', help='with clearances of their own for a third of the parts')
    p.add_argument('--show', action='store_true')
    p.add_argument('--jobs', type=int, default=2)
    a = p.parse_args()
    whole = collections.Counter()
    with tempfile.TemporaryDirectory(prefix='kl-') as lab.LAB, concurrent.futures.ProcessPoolExecutor(a.jobs, multiprocessing.get_context('fork')) as pool:  # `route.opened` has a socket for each process
        for done in concurrent.futures.as_completed([pool.submit(tried, b, r, a) for b in a.boards for r in a.rules]):
            lines, count = done.result()
            print('\n'.join(lines), flush=True)
            whole += count
    print(f'{whole["kept"]} kept, {whole["MISSED"]} of them with an error of their own; {whole["refused"]} refused, {whole["FALSE"]} of them a false alarm')
    sys.exit(whole['MISSED'] > whole['kept'] / 50 or whole['FALSE'] > whole['refused'] / 50)


if __name__ == '__main__':
    main()
