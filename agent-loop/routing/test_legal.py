#!/usr/bin/env python3
"""The router takes its own work for legal; here KiCad judges it. Demos without their tracks are routed with several seeds, and the
rule check with the zones filled anew may find nothing that was not there before. About a minute. Ends with 1 if it does.

    KICAD_AGENT_PREFIX=dist/NAME test_legal.py [--source KICAD_SOURCE_TREE] [--seeds N] [BOARD ...]     BATCH: another router

pic_programmer: wide tracks beside a zone that pads and tracks cut into small patches. StickHub: mask openings around pads, on both
grids. cm5_minima: pads that share an id,
six layers. interf_u: with rule areas, see areas.py. BLEMISHES are only counted."""
import argparse
import collections
import concurrent.futures
import os
import subprocess
import sys
import tempfile

import lab
from kicad_agent.boardio import lay, ratsnest, refill, snapshot
from kicad_agent.route import judged
from kipy.proto.board import board_rules_pb2

BOARDS = {  # directory of the demos/project, grid, seconds for the rounds, seeds, rule areas
    'pic': ('pic_programmer/pic_programmer', 0.1, 10, 3, False),
    'stick': ('stickhub/StickHub', 0.1, 5, 3, False),
    'stick-fine': ('stickhub/StickHub', 0.05, 5, 1, False),
    'multi': ('multichannel/multichannel_mixer', 0.1, 5, 2, False),
    'complex': ('complex_hierarchy/complex_hierarchy', 0.1, 5, 1, False),
    'fine': ('royalblue54L_feather/RoyalBlue54L-Feather', 0.05, 15, 1, False),
    'one-id': ('cm5_minima/CM5_MINIMA_3', 0.1, 10, 1, False),
    'areas': ('interf_u/interf_u', 0.1, 10, 1, True),
}
# Not errors in a distance: a pad that its zone reaches by too few spokes, a thin neck or an island of a fill, and a track's end that lies on
# another of its net, which KiCad takes for loose if the piece is shorter than wide
BLEMISHES = {getattr(board_rules_pb2, f'DRCET_{x}') for x in ('STARVED_THERMAL', 'CONNECTION_WIDTH', 'DANGLING_TRACK', 'ISOLATED_COPPER')}


class Judged:  # what `judged` wants
    def __init__(self, api):
        self.api = api


def tried(name, source, seeds, threads):
    """Lines to tell, and the number of errors"""
    demo, step, seconds, few, areas = BOARDS[name]
    seeds = range(1, (seeds or few) + 1)
    out, lines, wrong = f'{lab.LAB}/{name}', [], 0
    lab.strip(f'{source}/demos/{demo}.kicad_pro', out)
    if areas:
        subprocess.run([sys.executable, f'{lab.HERE}/areas.py', f'{out}/bare'], check=True)
    with lab.opened(lab.pcb_of(f'{out}/bare')) as board:
        refill(board)
        before, own = judged(Judged(board)), {x.id.value for x in (*board.get_tracks(), *board.get_vias())}
        text, numbers, lines_open = snapshot(board, step)
        with open(f'{out}/snapshot', 'w') as f:
            f.write(text)

        def route(seed):
            done = subprocess.run([lab.ROUTER, f'{out}/snapshot', f'{out}/result{seed}', f'seed={seed}', f'threads={threads}', f'seconds={seconds}', 'tidy=2'],
                                  capture_output=True, text=True)
            assert not done.returncode, done.stderr
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            list(pool.map(route, seeds))
        for seed in seeds:
            lay(board, f'{out}/result{seed}', numbers)
            still = len(ratsnest(board))
            new = {key: ms[len(before.get(key, ())):] for key, ms in judged(Judged(board)).items()}
            new = [m for ms in new.values() for m in ms]
            found = [m for m in new if m.error_type not in BLEMISHES]
            wrong += len(found)
            lines.append(f'{"FAIL" if found else "ok  "}  {name}, seed {seed}: {len(found)} new, {lines_open - still} of {lines_open} lines laid, {len(new) - len(found)} blemishes')
            lines += [f'      {board_rules_pb2.DrcErrorType.Name(m.error_type)[6:].lower()} at {m.position.x_nm / 1e6:.2f},{m.position.y_nm / 1e6:.2f}: {m.description}' for m in found[:5]]
            board.remove_items([x for x in (*board.get_tracks(), *board.get_vias()) if x.id.value not in own])
            refill(board)
    return lines, wrong


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('boards', nargs='*', default=list(BOARDS))
    p.add_argument('--source', default=f'{lab.HERE}/../../kicad')
    p.add_argument('--seeds', type=int, help='instead of 1 to 3, by board')
    a = p.parse_args()
    wrong = 0
    with tempfile.TemporaryDirectory(prefix='kl-') as lab.LAB, concurrent.futures.ThreadPoolExecutor(2) as pool:  # two KiCads at once
        for lines, n in pool.map(lambda b: tried(b, a.source, a.seeds, max(1, len(os.sched_getaffinity(0)) // 4)), a.boards):
            print('\n'.join(lines), flush=True)
            wrong += n
    print(f'{wrong} errors that the router made')
    sys.exit(bool(wrong))


if __name__ == '__main__':
    main()
