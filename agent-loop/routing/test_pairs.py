#!/usr/bin/env python3
"""Differential pairs and the rest of a demo, laid from nothing: is the way back of kicad_agent/pairs.py worth it? For each seed what is
open when the pairs are laid first, what after the rounds, and what KiCad's rule check has against it that it did not have before. How it goes is told on stderr.

    KICAD_AGENT_PREFIX=dist/NAME test_pairs.py [--source KICAD_SOURCE_TREE] [--seeds 2] [--seconds 6] [--rounds 4] [PROJECT ...]"""
import argparse
import collections
import concurrent.futures
import os
import subprocess
import sys
import tempfile
import time

import lab
from kicad_agent import pairs
from kicad_agent.boardio import Rules, bare_places, ratsnest, refill, snapshot
from kicad_agent.route import judged, other_of_pair
from kipy.proto.board import board_rules_pb2, board_types_pb2 as bt
from test_legal import Judged


def tried(bare, seed, a):
    out, lines, began = lab.copy_of(bare, f'{os.path.dirname(bare)}/seed{seed}'), [], time.time()
    with lab.opened(out, save=True) as board:
        refill(board)
        before = judged(Judged(board))
        every = {n.name for n in board.get_nets() if n.name}
        twins = [(n, other_of_pair(n, every)) for n in sorted(every) if other_of_pair(n, every) and n.rstrip('0123456789_')[-1:] in 'P+']
        rest = every - {n for p in twins for n in p}
        layers = [x for x in board.get_enabled_layers() if bt.BoardLayer.Name(x).endswith('_Cu')]
        rules = Rules(board, sorted(layers, key=lambda x: (x == bt.BL_B_Cu, x)))
        d = os.path.dirname(out)

        def route(gone, laid, k, soft):
            text, numbers, _ = snapshot(board, a.step, only=rest, gone=gone, laid=laid, rules=rules, soft=soft)
            with open(f'{d}/snapshot{k}', 'w') as f:
                f.write(text)
            done = subprocess.run([lab.ROUTER, f'{d}/snapshot{k}', f'{d}/result{k}', f'seed={seed}', f'seconds={a.seconds}', 'tidy=1', 'threads=4'], capture_output=True, text=True)
            assert not done.returncode, done.stderr
            return f'{d}/result{k}', numbers

        def tell(s):
            print(f'seed {seed} {time.time() - began:4.0f} s  {s}', file=sys.stderr, flush=True)
        zones = lambda: sorted((z.id.value, z.net.name if z.net else '', z.priority, str(z.proto.outline), str(z.proto.copper_settings)) for z in board.get_zones())
        zones_before = zones()
        broken, left, _ = pairs.lay_all(board, twins, route, lambda: judged(Judged(board)), bare_places(board, {n for p in twins for n in p}), tell, a.rounds)
        assert zones() == zones_before, 'the zones are not what they were'
        new = [m for key, ms in judged(Judged(board)).items() for m in ms[len(before.get(key, ())):]]
        found = collections.Counter(board_rules_pb2.DrcErrorType.Name(m.error_type)[6:].lower() for m in new)
        named = {x.id.value: f'{type(x).__name__} {x.net.name}' for x in (*board.get_tracks(), *board.get_vias(), *board.get_pads())}
        named |= {z.id.value: f'zone {z.net.name}' for z in board.get_zones() if z.net}
        lines += [f'  {m.position.x_nm / 1e6:.2f},{m.position.y_nm / 1e6:.2f} {m.description}: {", ".join(named.get(i.value, "?") for i in m.items)}'
                  for m in new if m.error_type in pairs.DISTANCES]
        still = len(ratsnest(board))
        if still != left:
            lines.append(f'  after going back {still} open, not {left}: {collections.Counter(e.net.name for e in ratsnest(board))}')
    return [f'{os.path.basename(out)}, seed {seed}: {len(twins) - len(broken)} of {len(twins)} pairs whole, {left} lines open, new in the DRC: {dict(found) or "nothing"}', *lines]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('projects', nargs='*', default=['stickhub/StickHub'], help='in the demos, or a path to a .kicad_pro')
    p.add_argument('--source', default=f'{lab.HERE}/../../kicad')
    p.add_argument('--seeds', type=int, default=2)
    p.add_argument('--seconds', type=float, default=6, help='for each run of the router')
    p.add_argument('--rounds', type=int, default=pairs.ROUNDS)
    p.add_argument('--step', type=float, default=0.1)
    p.add_argument('--keep', action='store_true', help='leave the boards, and say where')
    a = p.parse_args()
    with tempfile.TemporaryDirectory(prefix='kp-', delete=not a.keep) as lab.LAB, concurrent.futures.ThreadPoolExecutor(2) as pool:  # two KiCads at once
        if a.keep:
            print(lab.LAB)
        jobs = []
        for project in a.projects:
            out = f'{lab.LAB}/{os.path.basename(project)}'
            lab.strip(project if os.path.exists(project) else f'{a.source}/demos/{project}.kicad_pro', out)
            jobs += [pool.submit(tried, f'{out}/bare', seed, a) for seed in range(1, a.seeds + 1)]
        for job in jobs:
            print('\n'.join(job.result()), flush=True)


if __name__ == '__main__':
    main()
