#!/usr/bin/env python3
"""What `kc widen` gains with and without moving tracks: mm that get wider, how far the resistance falls, change of length, how much lies near
others (0.1 mm more than the rules ask, or less), seconds, and KiCad's command line
on the board before and after. Boards are KiCad's demos, or your own.

    KICAD_AGENT_PREFIX=dist/NAME bench_widen.py [--routed] [--exits | --teardrops] [--jobs 4] [--keep DIR] [BOARD ...] [-- ARGUMENTS OF kc widen]

--routed: all tracks are taken up first and laid by `kc route`, as near to each other as the rules allow. --exits: what `kc exits` finds and mends, in its own words; --teardrops: `kc teardrops` likewise. BOARD: a project, or one below the demos (stickhub/StickHub)."""
import argparse
import collections
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BOARDS = ['video/video', 'vme-wren/vme-wren', 'cm5_minima/CM5_MINIMA_3', 'openair-max/One-Air-Max', 'tiny_tapeout/tinytapeout-demo', 'stickhub/StickHub', 'interf_u/interf_u']
TOLD = 'exits', 'teardrops'  # what is shown in its own words
BARE = 'pcb.api.remove_items([*pcb.api.get_tracks(), *pcb.api.get_vias()])\npcb.refill()'


def judged(pcb, tmp, env):
    """What KiCad's command line has against it, by kind, and its open lines"""
    subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-cli', 'pcb', 'drc', '--format', 'json', '--severity-all', '--refill-zones', '-o', f'{tmp}/drc.json', pcb], env=env, check=True, capture_output=True)
    with open(f'{tmp}/drc.json') as f:
        report = json.load(f)
    return collections.Counter(v['type'] for v in report['violations'] if not v['type'].startswith('lib_')) + collections.Counter(open=len(report['unconnected_items']))


def run(board, way, a, more):
    tmp = tempfile.mkdtemp(prefix='kw-')  # short: sockets are in there
    env = dict(os.environ, TMPDIR=tmp, KICAD_CONFIG_HOME=f'{tmp}/c', XDG_DATA_HOME=f'{tmp}/d', XDG_CACHE_HOME=f'{tmp}/x', KC_LOG='0', KC_AGENT='bench')
    os.makedirs(env['KICAD_CONFIG_HOME'])
    source = board if board.endswith('.kicad_pro') else f'{a.source}/demos/{board}.kicad_pro'
    shutil.copytree(os.path.dirname(source), f'{tmp}/p', ignore=shutil.ignore_patterns('*.kicad_sch', '*.step', '*.wrl', '*-backups'))
    project, name = f'{tmp}/p/{os.path.basename(source)}', os.path.basename(source)[:-10]

    def kc(*arguments, text=None):
        done = subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', project, *arguments], input=text, capture_output=True, text=True, env=env, cwd=tmp)
        if done.returncode:
            raise RuntimeError(f'kc {" ".join(arguments)}: {done.stdout}{done.stderr}')
        return done.stdout
    try:
        kc('start', '--convert')
        if a.routed:
            kc('py', text=BARE)
            told = kc('route', '--all', '--no-keep-room', '--seconds', str(a.seconds), '--planes', 'none', '--threads', '4')
            kc('route', '--apply', '1', '--anyway')
        kc('save')
        shutil.copytree(f'{tmp}/p', f'{tmp}/start', ignore=shutil.ignore_patterns('.history', '*.lck'))
        before, t = judged(f'{project[:-4]}_pcb', tmp, env), time.time()
        told = kc(way, *more) if way in TOLD else kc('widen', *more, *(['--no-move'] if way == 'stay' else []))
        t = time.time() - t
        d = re.search(r'^(/\S+)/plan\.png$', told, re.M)
        if not d:
            return f'{name:18} {way:5} {told.strip()[:1500 if way in TOLD else 200]}'
        after = judged(f'{d[1]}/{name}.kicad_pcb', tmp, env)
        if way in TOLD:
            differs = {k: f'{before[k]} -> {after[k]}' for k in before | after if before[k] != after[k]}
            return f'{name}: {told[:told.index(d[1])]}  {t:.0f} s; rule check {differs or "as before"}'
        got, of, slid, grown, less = re.search(r': (\d+) of (\d+) mm .*?; (\d+) pieces .*? ([+-][\d.]+) mm in all.* by (\d+) %', told).groups()
        close = re.search(r'the rules ask: (\d+) mm of them before, (\d+) mm now', told).groups()
        applied = re.search(r'on the board, in ([\d.]+) s', kc('route', '--apply', os.path.basename(d[1])))[1]
        if a.keep:
            shutil.copytree(d[1], f'{a.keep}/{name}-{way}', dirs_exist_ok=True)
            with open(f'{a.keep}/{name}-{way}/told', 'w') as f:
                f.write(told)
            shutil.copytree(f'{tmp}/start', f'{a.keep}/{name}-{way}/start', dirs_exist_ok=True)
        differs = {k: f'{before[k]} -> {after[k]}' for k in before | after if before[k] != after[k]}
        return f'{name:18} {way:5} {got:>6} of {of:>6} mm wider, resistance -{less} %, {slid:>5} pieces slid, {float(grown):+7.1f} mm, {close[0]:>5} -> {close[1]:>5} mm near others, {t:4.0f} s, KiCad stands still for {applied} s; rule check {differs or "as before"}'
    finally:
        subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', project, 'stop', '--discard'], env=env, capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('boards', nargs='*', default=BOARDS)
p.add_argument('--source', default=f'{ROOT}/kicad')
p.add_argument('--routed', action='store_true')
p.add_argument('--exits', action='store_true')
p.add_argument('--teardrops', action='store_true')
p.add_argument('--seconds', type=int, default=60, help='for kc route')
p.add_argument('--jobs', type=int, default=4)
p.add_argument('--keep', help='the plans go there, and in start/ the boards they are made for')
cut = sys.argv.index('--') if '--' in sys.argv else len(sys.argv)
a, more = p.parse_args(sys.argv[1:cut]), sys.argv[cut + 1:]
with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
    for x in [pool.submit(run, b, way, a, more) for b in a.boards for way in (('exits',) if a.exits else ('teardrops',) if a.teardrops else ('move', 'stay'))]:
        try:
            print(x.result(), flush=True)
        except RuntimeError as e:
            print(e)
