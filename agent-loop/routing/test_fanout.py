#!/usr/bin/env python3
"""`kc fanout` on a copy of a demo with 100-pin connectors of 0.4 mm pitch, in a KiCad without a window. A minute. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_fanout.py [--source KICAD_SOURCE_TREE]"""
import argparse
import collections
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--source', default=f'{ROOT}/kicad')
SOURCE = p.parse_args().source
TMP = tempfile.mkdtemp(prefix='kf-')
ENV = dict(os.environ, TMPDIR=TMP, KICAD_CONFIG_HOME=f'{TMP}/config', XDG_DATA_HOME=f'{TMP}/data', XDG_CACHE_HOME=f'{TMP}/cache', PYTHONDONTWRITEBYTECODE='1')
os.makedirs(ENV['KICAD_CONFIG_HOME'])
PART, PRO = 'Module301', f'{TMP}/board/CM5_MINIMA_3.kicad_pro'
failed = []

# What a person would have before the slow lines: ground, supplies and pairs lie, the other nets of the part have nothing
UNROUTE = '''
from kicad_agent.route import other_of_pair
api, part = pcb.api, next(p for p in pcb.parts() if p.ref == sys.argv[1])
zones, every = {z.net.name for z in api.get_zones() if z.net}, {n.name for n in api.get_nets()}
count = collections.Counter(p.net for q in pcb.parts() for p in q.pads)
nets = {p.net for p in part.pads if p.net and count[p.net] > 1 and p.net not in zones and not other_of_pair(p.net, every)}
api.remove_items([x for x in (*api.get_tracks(), *api.get_vias()) if x.net.name in nets])
pcb.refill()
print(json.dumps([p.number for p in part.pads if p.net in nets]))'''
# Pins from which tracks lead to a via, by the places of their ends alone; open lines of the ground
REACHED = '''
api, part = pcb.api, next(p for p in pcb.parts() if p.ref == sys.argv[1])
wanted, at = set(sys.argv[2:]), lambda q: (round(q.x / 1000), round(q.y / 1000))
tracks, vias, out = collections.defaultdict(list), {(v.net.name, *at(v.position)) for v in api.get_vias()}, []
for t in api.get_tracks():
    tracks[t.net.name].append((at(t.start), at(t.end)))
for p in part.pads:
    if p.number in wanted:
        x, y = (round(1000 * q) for q in p.at)
        seen = {q for t in tracks[p.net] for q in t if max(abs(q[0] - x), abs(q[1] - y)) < 360}
        while more := {q for t in tracks[p.net] if seen & set(t) for q in t} - seen:
            seen |= more
        if any((p.net, *q) in vias for q in seen):
            out.append(p.number)
from kicad_agent.boardio import ratsnest
print(json.dumps([out, sum(e.net.name == 'GND' for e in ratsnest(api))]))'''
# Ground vias 0.8 mm apart, as far as they fit, along both rows of pins
FENCE = '''
from kipy.board_types import Via
from kipy.geometry import Vector2
from kicad_agent.room import New, Room
api, part = pcb.api, next(p for p in pcb.parts() if p.ref == sys.argv[1])
room, net, n = Room(api, [p.item for p in pcb.parts()]), next(x for x in api.get_nets() if x.name == 'GND'), 0
x1, y1, x2, y2 = (f(p.at[k] for p in part.pads) for f, k in ((min, 0), (min, 1), (max, 0), (max, 1)))
long = x2 - x1 > y2 - y1
for k in range(int((x2 - x1 if long else y2 - y1) / 0.8)):
    for side in ((y1 - 0.9, y2 + 0.9) if long else (x1 - 0.9, x2 + 0.9)):
        v = Via()
        v.net, v.diameter, v.drill_diameter = net, 600000, 300000
        v.position = Vector2.from_xy(*(round(1e6 * q) for q in ((x1 + 0.8 * k, side) if long else (side, y1 + 0.8 * k))))
        if not room.objections(New(v, room.copper)):
            api.create_items([v])
            room.add(v)
            n += 1
pcb.refill()
print(n)'''

# A via of a differential pair within 1.4 mm of one of these vias: which
BESIDE = '''
from kipy.board_types import Via
from kipy.geometry import Vector2
from kicad_agent.room import New, Room
from kicad_agent.route import other_of_pair
api, found = pcb.api, None
nets, room = {n.name: n for n in api.get_nets()}, Room(api, [p.item for p in pcb.parts()])
net = next(n for name, n in sorted(nets.items()) if other_of_pair(name, nets))
for old in (v for v in api.get_vias() if v.id.value in sys.argv[1:]):
    v = Via()
    v.net, v.diameter, v.drill_diameter, v.is_free = net, 600000, 300000, True  # else KiCad gives it the net of the fill it stands in
    for dx, dy in ((x, y) for x in range(-13, 14) for y in range(-13, 14) if x * x + y * y < 190):
        v.position = Vector2.from_xy(old.position.x + 100000 * dx, old.position.y + 100000 * dy)
        if not room.objections(New(v, room.copper)):
            api.create_items([v])
            found = old.id.value
            break
    if found:
        break
print(json.dumps(found))'''


def check(what, ok, more=''):
    print(f'{"ok  " if ok else "FAIL"}  {what}' + (f'\n{more}' if not ok else ''), flush=True)
    if not ok:
        failed.append(what)


def kc(*arguments, text=None):
    done = subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', PRO, *arguments], input=text, capture_output=True, text=True, env=ENV, cwd=TMP)
    return done.returncode, done.stdout + done.stderr


def py(code, *arguments):
    code, out = kc('py', '-', *arguments, text='import collections, json, sys' + code)
    assert not code, out
    return json.loads(out.strip().split('\n')[-1])


def fanout(*arguments):
    """(what it told, plan.json, its directory)"""
    _, out = kc('fanout', PART, *arguments)
    d = next(iter(re.findall(r'^(/\S+)/plan\.png$', out, re.M)), None)
    return out, json.load(open(f'{d}/plan.json')) if d else None, d


def errors(pcb):
    """By KiCad's command line, zones filled anew"""
    out = f'{TMP}/drc.json'
    subprocess.run([f'{ENV["KICAD_AGENT_PREFIX"]}/bin/kicad-cli', 'pcb', 'drc', '--refill-zones', '--severity-error', '--format', 'json', '-o', out, pcb], env=ENV, capture_output=True, check=True)
    return collections.Counter(v['type'] for v in json.load(open(out))['violations'])


def main():
    shutil.copytree(f'{SOURCE}/demos/cm5_minima', f'{TMP}/board', ignore=shutil.ignore_patterns('*.kicad_sch', '*.step', '*.wrl', '*-backups'))
    kc('start', '--convert')
    pins = py(UNROUTE, PART)
    kc('save')
    before = errors(PRO.replace('.kicad_pro', '.kicad_pcb'))
    ground = py(REACHED, PART)[1]
    count = lambda out: tuple(map(int, re.search(r'(\d+) of (\d+) open pins led out', out).groups()))

    out, plan, d = fanout('--via', '0.2/0.1')
    check('sizes below the rules are refused, with what they ask for', plan is None and re.search(r'via \w+ 0\.\d+ mm: the rules ask for 0\.\d+ at least', out), out)
    out, plan, d = fanout('--nets', '*_GPIO1?')
    check('--nets: the pins of these only', plan and 0 < count(out)[1] < len(pins) and all('_GPIO1' in n for n in plan['names']), out)

    out, plan, d = fanout()
    check('all open pins of the part are led out', plan and count(out) == (len(pins), len(pins)), out)
    check('  KiCad\'s command line finds no new error', plan and not (new := errors(glob.glob(f'{d}/*.kicad_pcb')[0]) - before), f'{new}\n{out}')
    kc('route', '--apply', os.path.basename(d))
    check('  on the board each of them has tracks to a via', not (none := set(pins) - set(py(REACHED, PART, *pins)[0])), none)
    again, plan, _ = fanout()
    check('  pins that have copper are left alone', plan is None and 'nothing to lead out' in again, again)
    kc('stop', '--discard')  # without a window there is no undo
    kc('start')

    pairs = py(UNROUTE.replace('and not other_of_pair', 'and other_of_pair'), PART)
    out, plan, d = fanout()
    check('open pins of pairs get room, but nothing is laid for them', plan and count(out)[1] == len(pins) and re.search(rf'\d+ of {len(pairs)} open pins of differential pairs have room', out), f'{pairs}\n{out}')
    kc('stop', '--discard')
    kc('start')

    # Behind a fence of ground vias
    check('(a fence of ground vias)', (n := py(FENCE, PART)) > 20, n)
    kc('save')
    before = errors(PRO.replace('.kicad_pro', '.kicad_pcb'))
    out, plan, d = fanout()
    shut = count(out)
    check('pins that find no way are named, with what lies beside them', shut[0] < shut[1] and re.search(r'NO WAY OUT for \d+ \[.*Beside it: .*via \[.*\] at', out), out)
    out, plan, d = fanout('--may-move', 'GND')
    check('--may-move GND: more of them get out', plan and count(out)[0] > shut[0] and 'gave way' in out, f'{shut}\n{out}')
    check('  KiCad\'s command line finds no new error', plan and not (new := errors(glob.glob(f'{d}/*.kicad_pcb')[0]) - before), f'{new}\n{out}')
    place = py(BESIDE, *plan['removed'])
    check('(a via of a pair beside one that gave way)', place is not None, out)
    out, plan, d = fanout('--may-move', 'GND')
    check('  a via beside a pair\'s layer change stays', plan and place not in plan['removed'], f'{place}\n{out}')
    kc('route', '--apply', os.path.basename(d))
    check('  and no ground is open for it', py(REACHED, PART)[1] <= ground, out)


try:
    main()
finally:
    kc('stop', '--discard')
    shutil.rmtree(TMP)
print(f'{len(failed)} failed')
raise SystemExit(bool(failed))
