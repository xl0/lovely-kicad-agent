#!/usr/bin/env python3
"""`kc route` on a bare board as an agent does it: some nets, on the board with them, then the next. What is open after each, and what it took.

    stages.py [--source KICAD_SOURCE_TREE] [--seconds 20] [--skill KC] BOARD [STAGE ...]

BOARD: a project, or one below the demos (stickhub/StickHub); its tracks and vias go first. STAGE: arguments of `kc route` in one word ('CLK* DATA*');
'signals' stands for all nets without a zone, a number for so many of them, 'planes' for those with one. By default 'signals', 'planes', and on another copy '--all'."""
import argparse
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BARE = '''
pcb.api.remove_items([*pcb.api.get_tracks(), *pcb.api.get_vias()])
pcb.refill()
zones = {z.net.name for z in pcb.api.get_zones() if z.net and z.net.name}
from kicad_agent.boardio import ratsnest
left = {e.net.name for e in ratsnest(pcb.api)}
print('NETS', *sorted(left - zones), '|', *sorted(left & zones), sep='\\t')'''
STATE = '''
import collections
from kicad_agent.boardio import ratsnest
from kicad_agent.route import judged
from kipy.proto.common.types.base_types_pb2 import RuleSeverity
pcb.refill()
left = collections.Counter(e.net.name for e in ratsnest(pcb.api))
bad = collections.Counter(k[0] for k, ms in judged(pcb).items() for m in ms if m.severity == RuleSeverity.RS_ERROR)
zones = {z.net.name for z in pcb.api.get_zones() if z.net and z.net.name}
t, v = pcb.api.get_tracks(), pcb.api.get_vias()
for name, mine in ('signals', lambda n: n not in zones), ('planes', lambda n: n in zones):
    print('STATE', name, sum(n for k, n in left.items() if mine(k)), sum(mine(x.net.name) for x in v), round(sum(x.length() for x in t if mine(x.net.name)) / 1e6), sep='\\t')
print('ERRORS', sum(bad.values()), sep='\\t')'''


def run(board, stages, a):
    tmp = tempfile.mkdtemp(prefix='ks-')  # short: sockets are in there
    env = dict(os.environ, TMPDIR=tmp, KICAD_CONFIG_HOME=f'{tmp}/config', XDG_DATA_HOME=f'{tmp}/data', XDG_CACHE_HOME=f'{tmp}/cache', PYTHONDONTWRITEBYTECODE='1')
    os.makedirs(f'{tmp}/config')
    try:
        source = board if board.endswith('.kicad_pro') else f'{a.source}/demos/{board}.kicad_pro'
        shutil.copytree(os.path.dirname(source), f'{tmp}/b', ignore=shutil.ignore_patterns('*.kicad_sch', '*.step', '*.wrl', '*-backups'))
        project = f'{tmp}/b/{os.path.basename(source)}'

        def kc(*arguments, text=None):
            done = subprocess.run([a.skill, '-p', project, *arguments], input=text, capture_output=True, text=True, env=env, cwd=tmp)
            return done.stdout + done.stderr
        kc('start', '--convert')
        out = kc('py', text=BARE)
        signals, planes = (x.strip('\t').split('\t') for x in re.search('NETS\t(.*)', out)[1].split('|'))
        for stage in stages:
            t = time.time()
            words = signals[:int(stage)] if stage.isdigit() else signals if stage == 'signals' else planes if stage == 'planes' else shlex.split(stage)
            words = [re.sub(r'([\[*?])', r'[\1]', w) for w in words] if stage in ('signals', 'planes') or stage.isdigit() else words
            out = kc('route', *filter(None, words), *(['--single', '*'] if stage != 'planes' else []), '--seconds', str(a.seconds), *a.more.split())
            if a.show:
                print(out[:3000])
            if plan := re.search(r'--apply (\d+)', out):
                applied = kc('route', '--apply', plan[1], '--anyway')
                if 'is on the board' not in applied:
                    print('NOT APPLIED', applied[-600:])
            elif 'nothing to lay' not in out:
                print('NO PLAN', out[-600:])
            out = kc('py', text=STATE)
            now = [f'{name}: {left:>3} open, {vias:>4} vias, {mm:>5} mm' for name, left, vias, mm in re.findall(r'STATE\t(.*)\t(.*)\t(.*)\t(.*)', out)]
            print(f'{a.label}{os.path.basename(project)[:-10]:26} {stage:8} {"; ".join(now)}; {re.search("ERRORS.(.*)", out)[1]} errors, {time.time() - t:.0f} s' if now else out[-600:], flush=True)
        if a.keep:
            kc('save')
            shutil.copytree(f'{tmp}/b', a.keep, dirs_exist_ok=True)
        kc('stop', '--discard')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('board')
p.add_argument('stages', nargs='*')
p.add_argument('--source', default=f'{ROOT}/kicad')
p.add_argument('--seconds', type=int, default=20)
p.add_argument('--skill', default=f'{ROOT}/skills/kicad/scripts/kc', help='another kc, to compare')
p.add_argument('--more', default='', help='arguments for every kc route')
p.add_argument('--label', default='')
p.add_argument('--show', action='store_true')
p.add_argument('--keep', help='a directory for the board as it is in the end')
a = p.parse_args()
for stages in [a.stages] if a.stages else (['signals', 'planes'], ['--all']):
    run(a.board, stages, a)
