#!/usr/bin/env python3
"""A pad outside the outline, as of a part parked beside the board, is told as open and spoils nothing else. No KiCad needed, a second.

    test_parked.py [ROUTER]     default: that of $KICAD_AGENT_PREFIX"""
import os
import subprocess
import sys
import tempfile

ROUTER = sys.argv[1] if len(sys.argv) > 1 else f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-router'


def board(x, y):
    """Net 1 between two pads on the board, net 2 between one there and one at x, y; a narrower class for the way to pads"""
    pad = lambda net, cluster, x, y: f'term {net} {cluster} 1 {x} {y} 4 {x - .3} {y - .3} {x + .3} {y - .3} {x + .3} {y + .3} {x - .3} {y + .3}'
    clear = [f'clr {a} {b} 0.2 0.2 0.2 0.2' for a, b in ((0, 0), (0, 1), (1, 1))]
    return '\n'.join(['snapshot 2', 'grid 0.1 0 0 20 20', 'layer F 1 1 -', 'layer B 1 1 -', 'class 0 0.2 0.6 0.3', 'class 1 0.1 0.6 0.3', 'neck 0 1', 'h2h 0.25', *clear,
                      'net 1 0 ONE', 'net 2 0 TWO', pad(1, 1, 5, 5), pad(1, 2, 15, 5), pad(2, 1, 5, 15), pad(2, 2, x, y)]) + '\n'


failed = 0
with tempfile.TemporaryDirectory() as d:
    for x, y in ((15, 15), (15, 25), (15, 5000), (15, -5000), (-5000, 15), (5000, 15)):
        with open(f'{d}/in', 'w') as f:
            f.write(board(x, y))
        done = subprocess.run([ROUTER, f'{d}/in', f'{d}/out', 'seconds=2', 'tidy=0', 'threads=1'], capture_output=True, text=True)
        lines = [line.split() for line in open(f'{d}/out')] if not done.returncode else []
        laid, still = {w[1] for w in lines if w[0] == 'track'}, {w[1] for w in lines if w[0] == 'open'}
        there = 0 <= x <= 20 and 0 <= y <= 20
        ok = not done.returncode and laid == ({'1', '2'} if there else {'1'}) and still == (set() if there else {'2'})
        failed += not ok
        print(f'{"ok  " if ok else "FAIL"}  a pad at {x},{y}: exit code {done.returncode}, laid {sorted(laid)}, open {sorted(still)}')
sys.exit(bool(failed))
