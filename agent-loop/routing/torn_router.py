#!/usr/bin/env python3
"""`kc` with a router that comes back with one line torn that was whole: what does a plan do then?

    torn_router.py NET -- kc's arguments     NET!: in every round, as where the router takes for joined what KiCad's filling does not
        in the environment of `kc` (KICAD_AGENT_PREFIX, the skill's Python)

In the end it tells how often KiCad was asked for all tracks: on a large board that is what a plan takes its time for.
As the router itself (called with a snapshot): the real one's result, but in the first round without NET, whose room others may take."""
import atexit
import os
import runpy
import subprocess
import sys

if sys.argv[2:3] == ['--']:
    prefix = os.environ['KICAD_AGENT_PREFIX']
    os.environ['TORN'] = sys.argv[1]
    sys.path[:0] = [f'{os.path.dirname(os.path.abspath(__file__))}/../../skills/kicad/scripts', f'{prefix}/python']
    from kicad_agent import route
    route.ROUTER = os.path.abspath(__file__)
    from kipy.board import Board
    asked, tracks = [], Board.get_tracks
    Board.get_tracks = lambda board: asked.append(1) or tracks(board)
    atexit.register(lambda: print(f'asked for all tracks {len(asked)} times'))
    sys.argv = ['kc', *sys.argv[3:]]
    runpy.run_module('kicad_agent', run_name='__main__', alter_sys=True)
else:
    text, result = sys.argv[1:3]
    number = None
    name, always = os.environ['TORN'].rstrip('!'), os.environ['TORN'].endswith('!')
    if always or os.path.basename(text) == 'snapshot0':  # it does not know of the line, so others may take its room
        with open(text) as f:
            rows = f.readlines()
        number = next((w[1] for w in map(str.split, rows) if w[:1] == ['net'] and w[3] == name), None)
        text = f'{result}.text'  # several tries read the same one
        with open(text, 'w') as f:
            f.writelines(r for r in rows if r.split()[:2] not in (['term', number], ['laid', number]))
    code = subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-router', text, result, *sys.argv[3:]]).returncode
    if number and not code and not always:
        with open(result, 'a') as f:
            f.write(f'open {number} 1 no-room\n')
    sys.exit(code)
