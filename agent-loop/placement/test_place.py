#!/usr/bin/env python3
"""`kc place` on copies of KiCad's demos: what it promises. Five minutes. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_place.py [--source KICAD_SOURCE_TREE] [--only paste|slot|crystal|straps|sensors|plans|person|boards|steps|window|hold|copper|shorted|where|ends|bed]

In KiCads without a window; bed: with a window, in a bed: one undo step"""
import argparse
import collections
import glob
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('--source', default=f'{ROOT}/kicad')
p.add_argument('--only', choices=('paste', 'slot', 'crystal', 'straps', 'sensors', 'plans', 'person', 'boards', 'steps', 'window', 'hold', 'copper', 'shorted', 'accepted', 'where', 'ends', 'bed'))
args = p.parse_args()
TMP = tempfile.mkdtemp(prefix='kp-')  # short: sockets are in there
ENV = dict(os.environ, TMPDIR=TMP, KICAD_CONFIG_HOME=f'{TMP}/config', XDG_DATA_HOME=f'{TMP}/data', XDG_CACHE_HOME=f'{TMP}/cache', PYTHONDONTWRITEBYTECODE='1')
os.makedirs(ENV['KICAD_CONFIG_HOME'])
KC = f'{ROOT}/skills/kicad/scripts/kc'
SMALL = ['C*', 'R*', '--unroute', '--seconds', '6', '--routing', '5']
failed, opened = [], []

STATE = '''
print(json.dumps({'parts': {p.ref: (*p.at, p.angle, p.side) for p in pcb.parts()}, 'texts': {p.ref: p.text_at for p in pcb.parts()},
                  'copper': sorted(x.id.value for x in (*pcb.api.get_tracks(), *pcb.api.get_vias())),
                  'ends': {x.id.value: [(v.x / 1e6, v.y / 1e6) for v in ((x.start, x.end) if hasattr(x, 'start') else (x.position,))] for x in (*pcb.api.get_tracks(), *pcb.api.get_vias())}}))'''
SOLDER = '''
import math
out = []
holes = [(v.position.x / 1e6, v.position.y / 1e6, v.drill_diameter / 2e6) for v in pcb.api.get_vias()]
for p in pcb.parts():
    for q in p.pads:
        layers = [str(x) for x in q.item.padstack.layers]
        size, shape = q.item.padstack.copper_layers[0].size, q.item.padstack.copper_layers[0]
        if p.ref not in sys.argv[1:] or q.item.padstack.drill.diameter.x:
            continue
        a = math.radians(p.angle + q.item.padstack.angle.degrees)
        for x, y, r in holes:
            dx, dy = x - q.at[0], y - q.at[1]
            u, v = abs(dx * math.cos(a) - dy * math.sin(a)) - size.x / 2e6, abs(dx * math.sin(a) + dy * math.cos(a)) - size.y / 2e6
            if (max(u, v) if u < 0 and v < 0 else math.hypot(max(u, 0), max(v, 0))) - r < 0.09:
                out.append(f'{q} {x:.2f},{y:.2f}')
print(json.dumps(out))'''
TEXTS = '''
from kicad_agent.placeio import Part, in_board
from kicad_agent.board import crossing
out, parts = [], [p for p in map(Part, pcb.api.get_footprints()) if p.body]
mine = [p for p in parts if p.ref in sys.argv[1:] and p.item.reference_field.visible]
for p, b in zip(mine, pcb.api.get_item_bounding_box([p.item.reference_field.text for p in mine])):
    x0, y0, x1, y1 = b.pos.x / 1e6, b.pos.y / 1e6, (b.pos.x + b.size.x) / 1e6, (b.pos.y + b.size.y) / 1e6
    out += [f'{p.ref} on {q.ref}' for q in parts if q is not p and q.side == p.side and crossing([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], in_board(q.item, q.body))]
print(json.dumps(out))'''
COVERED = '''
from kicad_agent.placeio import Part, in_board
from kicad_agent.board import crossing
out, parts = [], [p for p in map(Part, pcb.api.get_footprints()) if p.body]
others = [p for p in parts if p.ref not in sys.argv[1:] and p.item.reference_field.visible]
for p, b in zip(others, pcb.api.get_item_bounding_box([p.item.reference_field.text for p in others])):
    x0, y0, x1, y1 = b.pos.x / 1e6, b.pos.y / 1e6, (b.pos.x + b.size.x) / 1e6, (b.pos.y + b.size.y) / 1e6
    out += [f'{q.ref} on the text of {p.ref}' for q in parts if q.ref in sys.argv[1:] and q.side == p.side and crossing([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], in_board(q.item, q.body))]
print(json.dumps(out))'''
BODIES = '''
from kicad_agent.placeio import Part, in_board
from kicad_agent.board import crossing
parts = [p for p in map(Part, pcb.api.get_footprints()) if p.body]
at = [in_board(p.item, p.body) for p in parts]
print(json.dumps([f'{p.ref} {q.ref}' for i, p in enumerate(parts) for j, q in enumerate(parts[:i]) if p.side == q.side and crossing(at[i], at[j])]))'''


def check(what, ok, more=''):
    print(f'{"ok  " if ok else "FAIL"}  {what}' + (f'\n{more}' if not ok else ''), flush=True)
    if not ok:
        failed.append(what)


class Project:
    def __init__(self, demo, env=ENV):
        self.env, self.dir = env, os.path.join(TMP, demo)
        opened.append(self)
        if not os.path.exists(self.dir):
            shutil.copytree(f'{args.source}/demos/{demo}', self.dir, ignore=shutil.ignore_patterns('*.step', '*.wrl', '*-backups'))
        self.pro = glob.glob(f'{self.dir}/*.kicad_pro')[0]

    def kc(self, *arguments, text=None):
        done = subprocess.run([KC, '-p', self.pro, *arguments], input=text, capture_output=True, text=True, env=self.env, cwd=TMP)
        return done.returncode, done.stdout + done.stderr

    def py(self, code, *arguments):
        code, out = self.kc('py', '-', *arguments, text='import json, sys' + code)
        assert not code, out
        return out.strip()

    def edit(self, line):
        self.py(f"\nwith pcb.edit('x') as e:\n    {line}")

    def state(self):
        return json.loads(self.py(STATE).split('\n')[-1])

    def fresh(self):
        """The project as it was saved: without a window there is no undo"""
        self.kc('stop', '--discard')
        self.kc('start')

    def place(self, *arguments):
        """(exit code, what it told, plan.json, its directory)"""
        code, out = self.kc('place', *arguments)
        n = re.search(r'^plan (\d+): ', out)
        d = n and glob.glob(f'{TMP}/kicad-place-*/{os.path.basename(self.pro)[:-10]}-*/{n[1]}')[0]
        return code, out, json.load(open(f'{d}/plan.json')) if d else None, d


def errors(pcb):
    """By KiCad's command line, not by the API; the silkscreen aside"""
    subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-cli', 'pcb', 'drc', '--format', 'json', '--severity-error', '--refill-zones', '-o', f'{TMP}/drc.json', pcb],
                   env=ENV, check=True, capture_output=True)
    with open(f'{TMP}/drc.json') as f:
        return collections.Counter(v['type'] for v in json.load(f)['violations'] if not v['type'].startswith('silk'))


def plans():
    pic = Project('pic_programmer')
    code, out = pic.kc('start', '--convert')
    assert not code, out
    pic.kc('save')
    pcb, before = pic.pro[:-3] + 'pcb', pic.state()
    was = errors(pcb)
    code, out, *_ = pic.place()
    check('without parts named: says what to name', code and '--new' in out, out)
    code, out, *_ = pic.place('C99')
    check('a part that is not there: refused by name', code and "'C99'" in out, out)
    code, out, *_ = pic.place('C*')
    check('parts with tracks: refused, and says how', code and '--unroute' in out, out)

    pic.edit("p = pcb.part('C2'); p.item.locked = True; e.update(p.item)")
    before, stays = pic.state(), 'R7'
    code, out, made, d = pic.place(*SMALL, '--anew', '--fix', stays, '--near', 'C3=U4.5')
    check('a plan', not code and made and os.path.getsize(f'{d}/plan.png') > 10000, out)
    check('the open board is as it was', pic.state() == before)
    names = set(made['asked'])
    check('what is locked or named with --fix stays', 'C2' not in names and stays not in names and 'locked, so they stay: C2' in out and {'C1', 'R1'} <= names, out)
    check('--near is what the part is taken for', 'C3: near U4.5, as you said' in out, out)
    check('a line for each that moves: from where to where', all(re.search(rf'^  {p["ref"]}: .*(->|by its lines)', out, re.M) for p in made['parts']), out)
    check('each part has half a line', all(re.search(rf'^  {ref}: ', out, re.M) for ref in names), out)
    check('the router was asked, on the board as it is too', re.search(r'routed as a proof, .*; as the parts lie now: ', out), out)
    code, told = pic.kc('place', '--show', d.split('/')[-1])
    check('--show: a line for each that moves', not code and all(re.search(rf'^  {ref}: from .* to ', told, re.M) for ref in (p['ref'] for p in made['parts'])), told)
    code, told = pic.kc('place', '--apply', d.split('/')[-1])
    after = pic.state()
    to = {p['ref']: p['to'] for p in made['parts']}
    check('--apply: they are where the plan has them', not code and all(max(abs(a - b) for a, b in zip(after['parts'][r][:2], to[r][:2])) < 1e-3 for r in to), told)
    check('all others are where they were', all(after['parts'][r] == v for r, v in before['parts'].items() if r not in to))
    check('what the plan takes up is gone, nothing else', set(before['copper']) - set(after['copper']) == set(made['removed']) and set(after['copper']) <= set(before['copper']))
    check('a second time: refused', pic.kc('place', '--apply', d.split('/')[-1])[0])
    code, told = pic.kc('undo')
    check('undo without a window: says that --back is the way', code and '--back' in told, told)
    code, told = pic.kc('place', '--back', d.split('/')[-1])
    now = pic.state()
    check('--back: parts, texts and copper as they were', not code and now['parts'] == before['parts'] and now['texts'] == before['texts'] and
          sorted(map(str, now['ends'].values())) == sorted(map(str, before['ends'].values())), told)
    check('--back a second time: refused', pic.kc('place', '--back', d.split('/')[-1])[0])
    one = made['parts'][0]['ref']
    code, told = pic.kc('place', '--apply', d.split('/')[-1], '--but', 'R99')
    check('--but what the plan does not move: refused', code and pic.state()['parts'] == before['parts'], told)
    code, told = pic.kc('place', '--apply', d.split('/')[-1], '--but', one)
    now = pic.state()
    check('--but one: all others go, or it says what would be in the way', now['parts'][one] == before['parts'][one] and (
        not code and all(math.dist(now['parts'][r][:2], to[r][:2]) < 1e-3 for r in to if r != one) or code and 'would now make errors' in told and now['parts'] == before['parts']), told)
    pic.kc('save')
    now = errors(pcb)
    check('KiCad\'s command line finds no new error', not now - was, f'{was}\n{now}')

    # A piece of a board
    pic.fresh()
    area = 80, 42, 160, 134
    code, out, made, d = pic.place('--area', ','.join(map(str, area)), '--unroute', '--anew', '--seconds', '5', '--routing', '4')
    check('--area: the parts in there, and they stay in there', not code and made['parts'] and all(
        area[0] <= p['to'][0] <= area[2] and area[1] <= p['to'][1] <= area[3] and area[0] <= p['was'][0] <= area[2] for p in made['parts']), out)
    # Parts beside the board, and those of a chip
    pic.fresh()
    pic.edit("[e.move(r, by=(300, 0), stubs=True) for r in ('R1', 'R3', 'D9', 'R14')]")
    code, out, made, d = pic.place('--new', '--unroute', '--seconds', '4', '--routing', '4')
    x1, y1, x2, y2 = json.loads(pic.py('\nprint(json.dumps(pcb.outline()))'))
    check('--new: those beside the board, and they come onto it', not code and {p['ref'] for p in made['parts']} == {'R1', 'R3', 'D9', 'R14'} and all(
        x1 < p['to'][0] < x2 and y1 < p['to'][1] < y2 for p in made['parts']) and 'beside the board' in out, out)
    shutil.copytree(f'{args.source}/demos/pic_programmer', f'{TMP}/untouched', ignore=shutil.ignore_patterns('*-backups'))
    whole = Project(f'{TMP}/untouched')
    whole.kc('start', '--convert')
    code, out, made, d = whole.place('--at', 'U5', '--unroute', '--seconds', '4', '--routing', '4')
    why = next((p['why'] for p in made['parts'] if p['ref'] == 'C6'), '') if made else ''
    check('--at: brings what belongs to the chip, also if the lines get longer', not code and len(made['asked']) < 8 and '->' in why and float(why.split()[-3]) < 6, out)
    # Silkscreen errors that the plan told of itself do not keep it off the board
    pic.fresh()
    pic.py('''
from kipy.geometry import Vector2
with pcb.edit('large') as e:
    for p in pcb.parts():
        p.item.reference_field.text.attributes.size = Vector2.from_xy(5000000, 5000000)
        e.update(p.item)''')
    code, out, made, d = pic.place('C*', 'R*', '--unroute', '--anew', '--seconds', '4', '--routing', '4')
    pic.edit("e.note('hello', (10, 10))")  # so that the plan is tried on the board once more
    failed_, told = pic.kc('place', '--apply', d.split('/')[-1])
    check('silkscreen errors that the plan told of: applied', 'silkscreen only' in out and not failed_, told + out)
    check('and it says of which parts', re.search(r'silkscreen only.*\n  [A-Z]+\d+( and [A-Z]+\d+)? \(\d+\)', out), out)
    # Those that keep a point and turn
    pic.fresh()
    pads = "\nprint(json.dumps([pcb.part('U5').at, pcb.pad('U1.3').at, pcb.part('U5').angle % 90, pcb.part('U1').angle % 45]))"
    before = json.loads(pic.py(pads))
    code, out, made, d = pic.place('C6', 'C7', '--turn', 'U5', 'U1.3=45', '--unroute', '--seconds', '4', '--routing', '4')
    check('--turn: says which angles', not code and len(made['asked']) == 4 and 'turned about their origin' in out and 'turned about their pad 3' in out, out)
    told = pic.kc('place', '--apply', d.split('/')[-1])[1]
    after = json.loads(pic.py(pads))
    check('they keep their origin, or the pad named, and lie at a multiple of the step', all(
        abs(a - b) < 1e-6 for one, other in zip(before[:2], after[:2]) for a, b in zip(one, other)) and not any(after[2:]), f'{before}\n{after}\n{told}')
    check('no KiCad of a plan is left', not subprocess.run(['pgrep', '-f', f'api-server --socket {TMP}/kicad-route'], capture_output=True, text=True).stdout)


def paste():
    """The placer alone: a capacitor belongs to a chip's pad, and just there is a via of the same net"""
    d = tempfile.mkdtemp(dir=TMP)
    edges = [(0, 0), (20, 0), (20, 20), (0, 20), (0, 0)]
    for drill in (False, True):
        lines = ['placement 7', 'layer 0 F 1', 'layer 1 B 1', *(f'edge {a[0]} {a[1]} {b[0]} {b[1]}' for a, b in zip(edges, edges[1:])),
                 'net 1 0 0.2 0.2 0.6 0.3 0.25 A', 'part 0 0 0 10 10 0 U1 0 0', 'yard 0 0 4 -1 -1 1 -1 1 1 -1 1', 'pad 0 1 1 0.7 0 0.2 0.2 0 0 1',
                 'part 1 0 1 16 10 0 C1 1 1', 'yard 1 0 4 -1 -0.5 1 -0.5 1 0.5 -1 0.5', 'pad 1 1 1 -0.6 0 0.3 0.4 0 0 1', 'pad 1 0 1 0.6 0 0.3 0.4 0 0 1',
                 'copper 1 3 0.3 11.5 10 11.5 10', *(['drill 11.5 10 0.15'] if drill else []), 'term 4 1 0 0 0 0']
        with open(f'{d}/board', 'w') as f:
            f.write('\n'.join(lines) + '\n')
        done = subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-placer', f'{d}/board', f'{d}/out', 'seeds=1', 'threads=1'], capture_output=True, text=True)
        x, y, a = map(float, next(w for w in map(str.split, open(f'{d}/out')) if w[0] == 'part')[2:5])
        far = []
        for px in (-0.6, 0.6):
            c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
            dx, dy = 11.5 - (x + px * c), 10 - (y - px * s)
            u, v = abs(dx * c - dy * s) - 0.3, abs(dx * s + dy * c) - 0.4
            far.append((max(u, v) if u < 0 and v < 0 else math.hypot(max(u, 0), max(v, 0))) - 0.15)
        near = math.dist((x - 0.6 * c, y + 0.6 * s), (10.7, 10))
        if drill:
            check('a pad with paste keeps off the hole of a via of its own net, and still lies near its pin', min(far) > 0.095 and near < 3, f'{x} {y} {a}: {far}, {near:.2f} mm\n{done.stderr}')
        else:
            check('(without the hole told it would lie there: the case is one)', min(far) < 0.095, f'{x} {y} {a}: {far}')


def slot():
    """The placer alone: at the pin is room for one part. A capacitor that should be within 3 mm of it gets that, not the resistor that is drawn there more; where
    both should be, the one that counts more"""
    d = tempfile.mkdtemp(dir=TMP)
    edges = [(0, 0), (40, 0), (40, 20), (0, 20), (0, 0)]
    full = [(2, 2, 24, 9.2), (2, 10.8, 24, 18), (13.8, 9.2, 24, 10.8), (2, 9.2, 8.6, 10.8)]  # no parts there: only a slot east of the chip is left, and the rest of the board
    for limit, grave in ((0, 1), (3, 1), (3, 4)):
        lines = ['placement 7', 'layer 0 F 1', 'layer 1 B 1', *(f'edge {a[0]} {a[1]} {b[0]} {b[1]}' for a, b in zip(edges, edges[1:])),
                 'net 1 0 0.2 0.2 0.6 0.3 0.25 A', 'part 0 0 0 10 10 0 U1 0 0', 'yard 0 0 4 -1 -0.7 1 -0.7 1 0.7 -1 0.7', 'pad 0 1 1 0.7 0 0.2 0.2 0 0 1']
        for i, name in ((1, 'C1'), (2, 'R1')):
            lines += [f'part {i} 0 1 {28 + 4 * i} 10 0 {name} {i} {i}', f'yard {i} 0 4 -1 -0.5 1 -0.5 1 0.5 -1 0.5', f'pad {i} 1 1 -0.6 0 0.3 0.4 0 0 1', f'pad {i} 0 1 0.6 0 0.3 0.4 0 0 1']
        lines += [f'keep -1 p 3 4 {a} {b} {c} {b} {c} {e} {a} {e}' for a, b, c, e in full] + [f'term 1 1 0 0 0 {grave} {limit}', f'term 4 2 0 0 0 1 {3 if grave > 1 else 0}']
        with open(f'{d}/board', 'w') as f:
            f.write('\n'.join(lines) + '\n')
        done = subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-placer', f'{d}/board', f'{d}/out', 'seeds=1', 'threads=1'], capture_output=True, text=True)
        far = {w[5]: math.dist(map(float, w[2:4]), (10.7, 10)) for w in map(str.split, open(f'{d}/out')) if w[0] == 'part'}
        if limit:
            check('of two that have to be near a pin the graver one gets the room' if grave > 1 else 'what has to be near its pin gets the room there, and the other goes elsewhere', far['C1'] < 3 < far['R1'], f'{far}\n{done.stderr}')
        else:
            check('(without the limit the other part would lie there: the case is one)', far['R1'] < 3 < far['C1'], f'{far}')


def crystal():
    """The placer alone: the only room at the pins is a strip that takes a crystal, or the four resistors that are to be there as well"""
    d = tempfile.mkdtemp(dir=TMP)
    box = lambda x, y: f'4 {-x} {-y} {x} {-y} {x} {y} {-x} {y}'
    full = [(2, 2, 24, 8.6), (2, 11.4, 24, 18), (13.8, 8.6, 24, 11.4), (2, 8.6, 8.6, 11.4)]
    far = {}
    for grave in (1, 4):
        lines = ['placement 7', 'layer 0 F 1', 'layer 1 B 1', 'edge 0 0 40 0', 'edge 40 0 40 20', 'edge 40 20 0 20', 'edge 0 20 0 0', 'net 1 0 0.2 0.2 0.6 0.3 0.25 A',
                 'part 0 0 0 10 10 0 U1 0 0', f'yard 0 0 {box(1, 1.3)}', 'pad 0 1 1 0.7 0 0.2 0.2 0 0 1', 'part 1 0 1 32 5 0 Y1 1 1', f'yard 1 0 {box(1.3, 1.3)}', 'pad 1 1 1 -0.8 0 0.3 0.4 0 0 1']
        for i in range(2, 6):
            lines += [f'part {i} 0 1 {26 + 2 * i} 10 0 R{i} 2 2', f'yard {i} 0 {box(0.6, 0.6)}', f'pad {i} 1 1 -0.3 0 0.2 0.3 0 0 1']
        lines += [f'keep -1 p 3 {4} {a} {b} {c} {b} {c} {e} {a} {e}' for a, b, c, e in full] + [f'term 1 1 0 0 0 {grave} 3', *(f'term 4 {i} 0 0 0 1 3' for i in range(2, 6))]
        with open(f'{d}/board', 'w') as f:
            f.write('\n'.join(lines) + '\n')
        done = subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-placer', f'{d}/board', f'{d}/out', 'seeds=6', 'threads=3', 'seconds=4'], capture_output=True, text=True)
        far[grave] = [math.dist(map(float, w[2:4]), (10.7, 10)) for n in range(1, 7) for w in map(str.split, open(f'{d}/out.{n}')) if w[0] == 'part' and w[5] == 'Y1']
    check('a crystal gets the room at its pins from resistors that want it too, in six tries of six', len(far[4]) == 6 and max(far[4]) < 4, f'{far}\n{done.stderr}')
    check('(were it no more than they it would not: the case is one)', max(far[1]) > 4, str(far))


def straps():
    """The placer alone: a crystal and ten resistors to ground hang on one edge of a chip. They lie in the order of the pins, no line over another, the crystal near"""
    d = tempfile.mkdtemp(dir=TMP)
    box = lambda x, y: f'4 {-x} {-y} {x} {-y} {x} {y} {-x} {y}'
    lines = ['placement 7', 'layer 0 F 1', 'layer 1 GND 0', 'layer 2 B 1', *(f'edge {a} {b} {c} {e}' for a, b, c, e in ((0, 0, 40, 0), (40, 0, 40, 40), (40, 40, 0, 40), (0, 40, 0, 0)))]
    lines += [*(f'net {k + 1} 0 0.15 0.15 0.5 0.3 0.25 N{k}' for k in range(12)), 'net 20 1 0.15 0.15 0.5 0.3 0.25 GND', 'part 0 0 0 20 20 0 U1 0 0', f'yard 0 0 {box(3.8, 3.8)}']
    lines += [f'pad 0 {k + 1} 1 {-2.75 + 0.5 * k} 3.4 0.12 0.4 0 0 1' for k in range(12)]
    crystal, others = (5, 6), [k for k in range(12) if k not in (5, 6)]
    lines += ['part 1 0 1 5 5 0 Y1 1 1', f'yard 1 0 {box(1.8, 1.4)}', *(f'pad 1 {n} 1 {x} {y} 0.6 0.5 0 0 1' for n, x, y in ((6, -1.1, 0.8), (20, 1.1, 0.8), (7, 1.1, -0.8), (20, -1.1, -0.8)))]
    for i, k in enumerate(others, 2):
        lines += [f'part {i} 0 1 {3 * i} 5 0 R{k} 2 2', f'yard {i} 0 {box(0.9, 0.45)}', f'pad {i} {k + 1} 1 -0.48 0 0.28 0.31 0 0 1', f'pad {i} 20 1 0.48 0 0.28 0.31 0 0 1']
    ends = [(1, 0, crystal[0]), (1, 2, crystal[1]), *((i, 0, k) for i, k in enumerate(others, 2))]
    lines += [f'term {10 if i == 1 else 1} {i} {j} 0 {k} {'4 4' if i == 1 else '1 5'}' for i, j, k in ends]
    with open(f'{d}/board', 'w') as f:
        f.write('\n'.join(lines) + '\n')
    side = lambda a, b, c: (b[0] - a[0]) * (c[1] - a[1]) > (b[1] - a[1]) * (c[0] - a[0])

    def line(places, i, j, k):
        (x, y, a), q = places[i], ([(-1.1, 0.8), 0, (1.1, -0.8)] if i == 1 else [(-0.48, 0)])[j]
        c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
        return (x + q[0] * c + q[1] * s, y - q[0] * s + q[1] * c), (17.25 + 0.5 * k, 23.4)
    for knot in (0, 10):
        done = subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-placer', f'{d}/board', f'{d}/out', 'seeds=8', 'threads=2', 'seconds=10', f'knot={knot}'], capture_output=True, text=True)
        over, far = 0, []
        for n in range(1, 9):
            with open(f'{d}/out.{n}') as f:
                places = {int(w[1]): tuple(map(float, w[2:5])) for w in map(str.split, f) if w[0] == 'part'}
            lines = [line(places, *x) for x in ends]
            over += sum(side(a, b, c) != side(a, b, e) and side(c, e, a) != side(c, e, b) for m, (a, b) in enumerate(lines) for c, e in lines[:m])
            far.append((max(math.dist(*x) for x in lines[:2]), max(math.dist(*x) for x in lines[2:])))
        if knot:
            check('straps and a crystal at one edge: in the order of the pins, no line over another in eight tries', over == 0, f'{over}\n{done.stderr}')
            check('  the crystal within 4.3 mm of its pins, the straps within 5.3', all(a < 4.3 and b < 5.3 for a, b in far), str(far))
        else:
            check('(without a price for that some would cross: the case is one)', over > 0, str(over))


def sensors():
    """A board of sensors at fixed points, buffers that drive them through resistors, all but the sensors beside the board: the buffers alone first"""
    d = f'{TMP}/sensors'
    subprocess.run([sys.executable, f'{ROOT}/agent-loop/routing/synth.py', d, '--parts', '24', '--disc', '27'], check=True, capture_output=True)
    board = Project(d)
    board.kc('start', '--convert')
    board.py("""
import re
pcb.api.remove_items([*pcb.api.get_tracks(), *pcb.api.get_vias()])
with pcb.edit('aside') as e:
    for q in pcb.parts():
        if not re.fullmatch(r'M\\d+|U1|J1', q.ref):
            e.move(q, by=(300, 0), angle=0)""")
    code, out, made, _ = board.place('B[0-9]*', '--seconds', '6', '--routing', '4')
    middle = json.loads(board.py("""
import re
parts = {p.ref: p for p in pcb.parts()}
nets = lambda r: {q.net for q in parts[r].pads if q.net}
out = {}
for b in (r for r in parts if re.fullmatch(r'B\\d+', r)):
    lines = {n for r in parts if r.startswith('RC') and nets(r) & nets(b) for n in nets(r)}
    of = [parts[r].at for r in parts if re.fullmatch(r'M\\d+', r) and nets(r) & lines]
    out[b] = [sum(at[k] for at in of) / len(of) for k in (0, 1)]
print(json.dumps(out))""").split('\n')[-1])
    far = {p['ref']: math.dist(p['to'][:2], middle[p['ref']]) for p in made['parts']} if made else {}
    check('a buffer goes amid the sensors that it drives through resistors not placed yet', not code and len(far) == 2 and max(far.values()) < 25, f'{far}\n{out}')
    check('and the answer says through which', re.search('lines go on through RC', out), out)
    told = json.loads(board.py("""
from kicad_agent import placeio
parts = sorted((placeio.Part(f) for f in pcb.api.get_footprints()), key=lambda p: (p.ref, p.id))
for p in parts:
    if p.is_c:
        p.value = '10uF'  # so all are large ones
terms, told = placeio.roles(parts, {}, {})
i = next(i for i, r in told.items() if r.what == 'decouples' and r.of == 'B0')
print(json.dumps([told[i].within, max(t[0] for t in terms if t[1] == i)]))""").split('\n')[-1])
    check('the only capacitor of a chip belongs near its pin, also a large one', told[0] >= 3 and told[1] >= 3, f'{told}')


def person():
    """The person goes on between a plan and --apply"""
    demo = Project('multichannel')
    demo.kc('start', '--convert')
    demo.kc('save')
    code, out, made, d = demo.place(*SMALL, '--anew')
    check('a second board: a plan', not code, out)
    if code:
        return
    number, one = d.split('/')[-1], made['parts'][0]
    others = [r for r in demo.state()['parts'] if r not in {p['ref'] for p in made['parts']}]
    demo.edit("e.note('hello', (10, 10))")
    code, told = demo.kc('place', '--apply', number)
    check('something harmless changed: applied', not code, told)
    demo.fresh()
    demo.edit(f"e.move('{one['ref']}', by=(1, 0))")
    before = demo.state()
    code, told = demo.kc('place', '--apply', number)
    check('one of its parts was moved: refused, and named', code and f'{one["ref"]} was moved' in told and 'Make the plan anew' in told and demo.state() == before, told)
    demo.fresh()
    demo.edit(f"e.move('{others[0]}', to=({one['to'][0]}, {one['to'][1]}))")
    before = demo.state()
    code, told = demo.kc('place', '--apply', number)
    check('another part lies where one is to go: refused', code and 'would now make errors' in told and demo.state() == before, told)
    demo.fresh()
    demo.edit(f"p = pcb.part('{one['ref']}'); p.item.locked = True; e.update(p.item)")
    code, told = demo.kc('place', '--apply', number)
    check('one of its parts was locked: refused', code and 'is locked now' in told, told)


def boards():
    # A board whose footprints have no courtyard: KiCad's check does not see a capacitor inside a coil
    air = Project('openair-max')
    air.kc('start', '--convert')
    air.kc('save')
    before, on_others = air.state(), air.py(BODIES)
    code, out, made, d = air.place(*(f'C{n}' for n in (23, 26, 27, 28, 29, 30, 31, *range(33, 42))), '--unroute', '--anew', '--seconds', '10', '--routing', '6')
    check('no courtyards: the answer says so', not code and 'have no courtyard' in out, out)
    if not code:
        check('no false alarm about what was always there', 'ERRORS THAT WERE NOT' not in out, out)
        code, told = air.kc('place', '--apply', d.split('/')[-1])
        after = air.state()
        check('no part lies on the body of another', not code and set(json.loads(air.py(BODIES))) <= set(json.loads(on_others)), told + air.py(BODIES))
        refs = [p['ref'] for p in made['parts']]
        solder = json.loads(air.py(SOLDER, *refs))
        check('no solder pad on the hole of a via, or the answer says where', not solder or 'SOLDER WOULD RUN' in out, f'{solder}\n{out}')
        crowded = re.search(r'for the text of (.*): move or hide', out)
        on = [x for x in json.loads(air.py(TEXTS, *refs)) if x.split()[0] not in (crowded[1].split() if crowded else ())]
        check('no reference on the body of another part, but those told', not on, f'{on}\n{out}')
        on = json.loads(air.py(COVERED, *refs))
        check('no part on the reference of another, but those told', not [x for x in on if x.split()[-1] not in (crowded[1].split() if crowded else ())], f'{on}\n{out}')
        far = [x for x in made['removed'] if all(at[0] < 160 or at[1] > 80 for at in before['ends'][x])]
        check('copper elsewhere stays', made['removed'] and len(made['removed']) < 200 and not far, f'{len(made["removed"])} go, {len(far)} of them far off')

    # What of a poured net only the moved parts used goes too; zones and all others stay joined
    hub = Project('stickhub')
    hub.kc('start', '--convert')
    hub.kc('save')
    code, out, made, d = hub.place('C*', 'R*', '--unroute', '--seconds', '4', '--routing', '4')
    figures = [tuple(map(int, x)) for x in re.findall(r'(\d+) open, \d+ mm, (\d+) vias', out)]
    check('a full board that somebody placed well is not made worse', not code and len(figures) == 2 and figures[0][0] <= figures[1][0] and len(made['parts']) < 20, out)
    x0, y0, x1, y1 = json.loads(hub.py("\nprint(list(pcb.part('U2').box()))"))
    code, out, *_ = hub.place('C2*', 'C3*', '--area', f'{x0 - 1},{y0 - 1},{x1 + 1},{y1 + 1}', '--unroute', '--anew', '--seconds', '2', '--routing', '2')
    check('an area too small for its parts, and who can not get to its pin from there: both told', not code and all(x in '\n'.join(out.split('\nplan ')[-1].split('\n')[1:4]) for x in ('THE --area IS TOO SMALL', 'THEIR PIN LIES OUTSIDE --area')), out)
    code, out, made, d = hub.place('C*', 'R*', '--unroute', '--anew', '--seconds', '4', '--routing', '4')
    gone = set(made['removed'])
    moved = {p['ref'] for p in made['parts']}
    joined = '''
from kicad_agent.boardio import ratsnest
gone, moved = set(GONE), set(MOVED)
def open_lines():
    pcb.refill()
    return sum(e.net.name == 'GND' for e in ratsnest(pcb.api, ['GND']))
with pcb.edit('aside') as e:
    for r in moved: e.move(r, by=(700, 0))
there = {x.id.value: x for x in (*pcb.api.get_tracks(), *pcb.api.get_vias())}
stubs = [x for i, x in there.items() if i in gone and x.net.name != 'GND']
pcb.api.remove_items(stubs)
was = open_lines()
ground = [x for i, x in there.items() if i in gone and x.net.name == 'GND']
pcb.api.remove_items(ground)
print(json.dumps([len(ground), was, open_lines()]))'''.replace('GONE', repr(sorted(gone))).replace('MOVED', repr(sorted(moved)))
    ground, was, now = json.loads(hub.py(joined).split('\n')[-1])
    check('ground vias and tracks that only these parts used go, and nothing else comes off', ground and now <= was, f'{ground} gone, open {was} -> {now}\n{out}')


def bed():
    script = f'{ROOT}/agent-loop/bed.py'
    source = Project('multichannel')
    out = subprocess.run([script, 'up', source.pro, '--name', 'place'], capture_output=True, text=True)
    try:
        copy = re.search(r'(/\S+\.kicad_pro)', out.stdout)[1]
        kc = lambda *a, text=None: subprocess.run([script, 'run', 'place', KC, '-p', copy, *a], input=text, capture_output=True, text=True)
        state = lambda: json.loads(kc('py', '-', text='import json, sys' + STATE).stdout.strip().split('\n')[-1])
        before = state()
        told = kc('place', *SMALL, '--anew').stdout
        number = re.search(r'plan (\d+):', told)[1]
        done = kc('place', '--apply', number)
        check('with a window: applied', not done.returncode and state() != before, done.stdout + done.stderr)
        kc('undo')
        check('one undo step: all is as it was', state() == before)
    finally:
        subprocess.run([script, 'down', 'place'], capture_output=True)


def steps():
    """--steps, beside a person: each group an undo step, stopped by what they do, gone on from there; at the end the board is as if all had gone at once"""
    script = f'{ROOT}/agent-loop/bed.py'
    source = Project('pic_programmer')
    out = subprocess.run([script, 'up', source.pro, '--name', 'steps'], capture_output=True, text=True)
    bed_ = lambda *a: subprocess.run([script, *a], capture_output=True, text=True)
    try:
        copy = re.search(r'(/\S+\.kicad_pro)', out.stdout)[1]
        run = lambda *a: [script, 'run', 'steps', KC, '-p', copy, *a]

        def kc(*a, text=None):
            done = subprocess.run(run(*a), input=text, capture_output=True, text=True)
            return done.returncode, done.stdout + done.stderr
        state = lambda: json.loads(re.findall(r'^\{.*\}$', kc('py', '-', text='import json, sys' + STATE)[1], re.M)[-1])
        other = lambda a, b: [f'{k} {r}: {a[k][r]} {b[k][r]}' for k in ('parts', 'texts') for r in a[k] if a[k][r] != b[k][r]] + sorted({*map(str, a['ends'].values())} ^ {*map(str, b['ends'].values())})
        same = lambda a, b: not other(a, b)
        before = state()
        code, told = kc('place', 'C[0-9]*', 'R[0-9]*', 'U*', 'Q*', '--unroute', '--anew', '--seconds', '10', '--routing', '5')
        number = re.search(r'plan (\d+):', told)[1]
        kc('place', '--apply', number)
        whole = state()
        kc('undo')
        check('all in one: one undo step', whole['parts'] != before['parts'] and same(state(), before))
        code, told = kc('place', '--apply', number, '--steps', '0.2', '--follow')
        names = re.findall(r'^board: Place (.*)', told, re.M)
        check(f'--steps: {len(names)} steps, by chips, and the board is as after one', not code and len(names) > 2 and any(' and its ' in x for x in names) and same(state(), whole), told)
        code, told = kc('undo')
        now = state()
        check('kc undo takes back the last step only', not code and names[-1] in told and not same(now, whole) and not same(now, before), told)
        code, told = kc('place', '--apply', number, '--steps')
        check('--steps then: that was undone, so it is left alone, and how to place it is told', code and 'undone, so left alone' in told and 'without --steps' in told and same(state(), now), told)
        code, told = kc('place', '--apply', number)
        check('without --steps: the rest, all as in the plan', not code and same(state(), whole), f'{told}\n{other(state(), whole)}')
        code, told = kc('place', '--back', number)
        check('--back: all steps', not code and same(state(), before), f'{told}\n{other(state(), before)}')

        def beside(act, after=2):
            """What --steps told, and its exit code, if a person does this after so many steps"""
            p = subprocess.Popen(run('place', '--apply', number, '--steps', '4'), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            lines, seen = [], 0
            for line in p.stdout:
                lines.append(line)
                if line.startswith('board: Place '):
                    seen += 1
                    if seen == after:
                        time.sleep(1)
                        act()
            return p.wait(), ''.join(lines)
        code, told = beside(lambda: bed_('key', 'steps', 'ctrl+z', '--window', 'PCB Editor'))
        check('the person undoes a step: it stops, and says so, what is placed and what is not', code == 1 and 'STOPPED after 2 of' in told and 'the person undid your' in told
              and f'placed: {names[0]}; {names[1]}' in told and names[2] in told.split('NOT placed:')[1], told)
        now = state()
        code, told = kc('place', '--apply', number, '--steps', '0')
        again = re.findall(r'^board: Place (.*)', told, re.M)
        check('  gone on from there: all others, not what they undid', not code and again and names[1] not in again and names[0] not in again, told)
        code, told = kc('place', '--apply', number)
        check('  and that without --steps', same(state(), whole), f'{told}\n{other(state(), whole)}')
        kc('place', '--back', number)

        def begins():
            bed_('click', 'steps', '900', '600', '--window', 'PCB Editor')
            bed_('key', 'steps', 'x', '--window', 'PCB Editor')
            bed_('click', 'steps', '900', '600', '--window', 'PCB Editor')
        code, told = beside(begins, 1)
        check('the person begins a track: it stops before the next step', code == 1 and 'STOPPED after 1 of' in told and 'begun' in told, told)
        bed_('key', 'steps', 'Escape', '--window', 'PCB Editor')
        bed_('key', 'steps', 'Escape', '--window', 'PCB Editor')
        moved_ = next(r for r in sorted(whole['parts']) if whole['parts'][r] != before['parts'][r] and state()['parts'][r] == before['parts'][r])
        kc('py', '-', text=f"with pcb.edit('by hand') as e:\n    e.move({moved_!r}, by=(0.5, 0))")
        code, told = kc('place', '--apply', number, '--steps', '0')
        now, blocked = state(), next(iter(re.findall(r'^and with them .*: (.*)', told, re.M)), '').split()
        check(f'gone on after {moved_} was moved by hand: that one is left alone, with those that would lie on it', now['parts'][moved_][0] - before['parts'][moved_][0] > 0.4 and (
            not code and f'left alone: {moved_}' in told and all(now['parts'][r] == (before if r in blocked else whole)['parts'][r] for r in whole['parts'] if r != moved_)), told)
    finally:
        bed_('down', 'steps')


def window():
    """A few parts of a large board: only the piece round them is looked at, and what is planned there holds on all of it"""
    p = Project('video')
    p.kc('start', '--convert')
    p.kc('save')
    before = errors(p.pro.replace('_pro', '_pcb'))
    six = ['R19', 'C5', 'C66', 'C65', 'C10', 'C7']
    code, out, made, d = p.place(*six, '--unroute', '--anew', '--seconds', '15')
    seen = re.search(r'looked at x (\d+)\.\.(\d+), y (\d+)\.\.(\d+) only', out)
    check('six of 189 parts: the window is told', not code and seen, out)
    x0, x1, y0, y1 = map(int, seen.groups())
    check('  they stay in it', made['parts'] and all(x0 - 1 < x['to'][0] < x1 + 1 and y0 - 1 < x['to'][1] < y1 + 1 for x in made['parts']), out)
    check('  they can be routed, as they could be before', '0 open' in out and 'as the parts lie now: 0 open' in out, out)
    parts = p.state()['parts']
    code, out = p.kc('place', '--apply', os.path.basename(d))
    after = p.state()['parts']
    check('  applied: these move, all others are there and where they were', not code and {r for r in parts if parts[r] != after.get(r)} == {x['ref'] for x in made['parts']}, out)
    p.kc('save')
    check('  no new error on all of the board', not errors(p.pro.replace('_pro', '_pcb')) - before, str(errors(p.pro.replace('_pro', '_pcb')) - before))
    code, out, *_ = p.place('C*', 'R*', '--unroute', '--seconds', '3', '--routing', '3')
    check('most of its parts: all of the board is looked at', not code and 'looked at' not in out, out)


def hold():
    """What belongs to a pin is there, a strip stays free, and nothing lies on the way of a pair"""
    # Full: all of its small parts from nothing. Its rules let courtyards overlap, and capacitors lie behind its plugs
    hub = Project('stickhub')
    hub.kc('start', '--convert')
    code, out, made, d = hub.place('C*', 'R*', 'D*', 'Y*', '--unroute', '--seconds', '10', '--routing', '10')
    check('as somebody packed it: mended, not placed anew, though parts lie under one that stays', not code and len(made['parts']) < 15 and 'as the parts lie now: 0 open' in out, out)
    code, out, made, d = hub.place('C*', 'R*', 'D*', 'Y*', '--anew', '--unroute', '--seconds', '40', '--routing', '5')
    none = next(iter(re.findall(r'^NO FREE PLACE FOUND: (.*)', out, re.M)), '').split()
    far = re.findall(r'^FAR FROM ITS PIN.*found: (\w+),', out, re.M)
    check('a board that is packed full, from nothing: nearly all find a place', not code and len(none) <= 3, out)
    check('  and are at their pins', len(far) <= 4, out)
    check('  a capacitor that hangs over the edge stays', 'C38' not in made['asked'] and 'so they stay: C38' in out, out)

    # Two pairs between parts that stay, no track of them yet
    radio = Project('royalblue54L_feather')
    radio.kc('start', '--convert')
    radio.py('\npcb.api.remove_items([*pcb.api.get_tracks(), *pcb.api.get_vias()])')
    code, out, *_ = radio.place('C*', 'R*', 'L*', 'D*', 'Y*', '--anew', '--seconds', '15', '--routing', '5')
    check('at most one part, of 36, lies on the straight way of a pair', not code and sum(len(x.split()) for x in re.findall(r'^IN THE WAY OF A PAIR.*?: (.*?), on the', out, re.M)) < 2, out)
    check('the ground before an edge that many lines leave by is told', 'the ground was left to lines' in out and 'edge of U1 (' in out, out)
    # Where there is no other place it is told: the way is as narrow as the area that the part has to stay in
    code, out, *_ = radio.place('C1', '--area', '129,104.6,137,105.8', '--anew', '--seconds', '3', '--routing', '3')
    check('  what has no other place is told', not code and re.search(r'IN THE WAY OF A PAIR.*: C1, on the way of the pair /Debugger/D', out), out)

    # A strip for a run of tracks
    pic = Project('pic_programmer')
    pic.kc('start', '--convert')
    strip = 100, 60, 125, 130
    for how in (), ('--anew',):
        parts = pic.state()['parts']
        inside = lambda x, y: strip[0] < x < strip[2] and strip[1] < y < strip[3]
        there = {r for r, p in parts.items() if inside(*p[:2]) and re.fullmatch(r'[CRDQ]\d+', r)}
        code, out, made, d = pic.place('C[0-9]*', 'R[0-9]*', 'D*', 'Q*', '--unroute', '--keep-free', ','.join(map(str, strip)), '--seconds', '10', '--routing', '5', *how)
        now = {p['ref']: p['to'] for p in made['parts']}
        check(f'--keep-free {" ".join(how)}: none of the {len(there)} parts that lie there stays, none goes there', not code and there and there & set(made['asked']) <= set(now) and not any(inside(*to[:2]) for to in now.values()), f'{there - set(now)} {[r for r, to in now.items() if inside(*to[:2])]}\n{out}')
    code, out, *_ = pic.place('C*', '--unroute', '--keep-free', '1,2,3')
    check('--keep-free that is no box: refused', code and '--keep-free x1' in out, out)


def copper():
    """A capacitor near its pin that the copper reaches by a long way round is told, by the length of that way; from its new place the proof's way counts"""
    pic = Project('pic_programmer')
    pic.kc('start', '--convert')
    long_ = float(pic.py("""
from kipy.board_types import Track, BoardLayer
from kipy.geometry import Vector2
import math
a, b = ([q for q in pcb.part(ref).pads if q.net == 'Net-(U4-Vc)'][0] for ref in ('U4', 'C4'))
pcb.api.remove_items([t for t in (*pcb.api.get_tracks(), *pcb.api.get_vias()) if t.net.name == a.net])
way = [a.at, (a.at[0], a.at[1] - 17), (b.at[0], a.at[1] - 17), b.at]
for p, q in zip(way, way[1:]):
    if p != q:
        t = Track()
        t.net, t.layer, t.width = a.item.net, BoardLayer.BL_B_Cu, 250000
        t.start, t.end = (Vector2.from_xy(round(x * 1e6), round(y * 1e6)) for x, y in (p, q))
        pcb.api.create_items(t)
print(sum(math.dist(p, q) for p, q in zip(way, way[1:])))""").split('\n')[-1])
    code, out, *_ = pic.place('R[0-9]*', '--fix', 'C4', '--unroute', '--seconds', '3', '--routing', '3')
    told = re.search(r'FAR ALONG THE COPPER, and they stay where they are: .*?C4, at U4\.1 .*?, ([\d.]+) mm straight, ([\d.]+) along it', out)
    check('--fix: a capacitor with a long way round to its pin is told, with both figures', not code and told and float(told[1]) < 10 < 30 < float(told[2]) and abs(float(told[2]) - long_) < 1, f'{long_}\n{out}')
    code, out, *_ = pic.place('C4', '--unroute', '--anew', '--seconds', '5', '--routing', '5')
    told = re.search(r'^  C4: at U4\.1 .*: ([\d.]+) \[([\d.]+)\] -> ([\d.]+) \[([\d.]+)\] mm', out, re.M)
    check('placed anew: the way there is, and that of the proof', not code and told and abs(float(told[2]) - long_) < 1 and float(told[3]) - 2 < float(told[4]) < 2 * float(told[3]) + 2, out)
    pic.py("\npcb.api.remove_items([t for t in pcb.api.get_tracks() if t.net.name == 'Net-(U4-Vc)'])")
    code, out, *_ = pic.place('R[0-9]*', '--fix', 'C4', '--unroute', '--seconds', '3', '--routing', '3')
    check('no copper there: no word about its length', not code and 'C4, at U4.1' not in out, out)


def shorted():
    """A part that lies on copper of others is told first and leaves, though the lines gain nothing by it; where nothing can be gained the answer is short"""
    cm5 = Project('cm5_minima')
    cm5.kc('start', '--convert')
    code, out, *_ = cm5.place('C503')
    check('a part that lies well: nothing to gain, and no picture of that', not code and 'NOTHING TO GAIN' in out and 'plan.png' not in out and 'LIES ON COPPER' not in out, out)
    was = cm5.state()['parts']
    cm5.edit("e.move('D502', by=(0.9, -0.9))")
    code, out, made, _ = cm5.place('D502')
    first = out.split('\n')[0]
    check('on tracks of others: said first, with their nets', not code and re.search(r'^plan \d+: D502 LIES ON COPPER OF OTHERS NOW .*track /IO/SCL.* The plan ends that', first), out)
    check('and it leaves', made and [x['ref'] for x in made['parts']] == ['D502'], out)
    check('no word of nothing to gain', 'NOTHING TO GAIN' not in out and 'AS IT LIES' not in out, out)
    cm5.kc('place', '--apply', first.split()[1].rstrip(':'))
    told = cm5.kc('drc')[1]
    check('KiCad finds none of it any more', not re.search(r'(shorting_items|clearance|tracks_crossing).*D502', told), told)
    cm5.edit(f"e.move('D502', to={was['D502'][:2]}, angle={was['D502'][2]}); e.move('J502', by=(1, 0))")
    code, out, made, _ = cm5.place('J502')
    check('no room for it round there: said too', not code and re.search(r'^plan \d+: J502 LIES ON COPPER .*NO FREE PLACE FOUND', out) and 'NOTHING TO GAIN' not in out, out)


def accepted():
    """What the person has accepted in the rule check is as little a new error of a plan as what was open before, wherever its parts go together; another of the same two parts is"""
    cm5 = Project('cm5_minima')
    cm5.kc('stop', '--discard')
    cm5.kc('start', '--convert')
    out = cm5.py("""
from kicad_agent.route import judged
from kicad_agent.place import fresh_errors
from kipy.geometry import Vector2
parts = [pcb.part(r).item for r in ('J1', 'J601')]
ours = {p.id.value for p in parts}
both = tuple(sorted(ours))
def moved(items, x, y):
    for p in items: p.position = p.position + Vector2.from_xy(round(x * 1e6), round(y * 1e6))
    pcb.api.update_items(items)
    pcb.api.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=300)
told = lambda now: sum(tuple(sorted(i.value for i in m.items)) == both for m in fresh_errors(now, base, ours))
pcb.refill()
base = judged(pcb, True)
print('there', [k[1] for k in base if k[2] == both], told(base))
moved(parts, 0.2, 0)
now = judged(pcb, True)
print('moved', [k[1] for k in now if k[2] == both], told(now))
k, ms = next((k, ms) for k, ms in now.items() if k[2] == both)
print('one more', told({**base, k: ms}))""")
    check('an accepted overlap of two parts that go elsewhere together is none of the plan', 'there [3] 0' in out and 'moved [2] 0' in out, out)
    check('a second one of the two is', 'one more 1' in out, out)


def where():
    """--measure and --where: a part that stands badly is named, its old place offered, the lengths told are those that come true, and nothing changes by asking"""
    cm5 = Project('cm5_minima')
    cm5.kc('start', '--convert')
    mm = lambda out: float(re.search(r' lines, (\d+) mm', out.split('\n')[0])[1])
    go = lambda at: cm5.py(f"\nfrom kicad_agent.where import go\ngo(pcb, 'D402', {at})")
    was, (code, out) = cm5.state(), cm5.kc('place', '--measure')
    check('a board that somebody placed well: no chip stands badly', not code and 'STANDS BADLY' not in out, out)
    check('a plug that would gain is told apart, as the person decides', re.search(r'BOUND(.*\n)+  J503 \(a plug or module\): 7 lines', out), out)
    code, told = cm5.kc('place', '--measure', '--fix', 'J503')
    check('--fix: it is to stay', not code and 'J503 (to stay)' in told, told)
    go('122, 43, 90')
    code, out = cm5.kc('place', '--measure')
    check('moved away: named first', not code and re.search(r'STANDS BADLY.*\n  D402: ', out), out)
    before, (code, out) = cm5.state(), cm5.kc('place', '--where', 'D402')
    offers = [(float(a), float(b), int(turn or 0), float(c), what) for a, b, turn, c, what in re.findall(r'^  \d\. ([\d.]+),([\d.]+)(?: turned by (\d+))?, beside \w+: (\d+) mm (.*)', out, re.M)]
    old = was['parts']['D402'][:2]
    check('three places and more, the shortest lines first, none near another', not code and len(offers) > 2 and offers == sorted(offers, key=lambda x: x[3]) and all(math.dist(p[:2], q[:2]) >= 8 for p in offers for q in offers if p != q), out)
    check('one is where it stood', any(math.dist(p[:2], old) < 3 for p in offers), f'{old}\n{out}')
    check('asking changes nothing', cm5.state() == before)
    x, y, turn, long_, _ = next(p for p in offers if 'give way' not in p[4])
    said = go(f'{x}, {y}, {(90 + turn) % 360}')
    code, out = cm5.kc('place', '--where', 'D402')
    check('put there its lines are as long as was told, and it lies on no other part', not code and abs(mm(out) - long_) <= 1 and 'overlap' not in said, f'{said}\n{out}')
    code, out = cm5.kc('place', '--where', 'J701')
    places = re.findall(r'^  \d\. ([\d.]+),([\d.]+)', out, re.M)
    x, y, *_ = was['parts']['J701']
    check('a plug at the upper edge: along the edge only, as far out as it was', not code and 'stands at the edge' in out and any(abs(float(q) - y) < 0.01 for _, q in places), out)
    cm5.edit("p = pcb.part('D402').item; p.locked = True; e.update(p)")
    check('locked: said', 'D402 is locked' in cm5.kc('place', '--where', 'D402')[1])
    code, out = cm5.kc('place', '--where', 'C503')
    check('a part without a line but supplies: says so', code and 'nothing here says where' in out, out)
    code, out = cm5.kc('place', '--where', 'J503', '--picture')
    picture = re.search(r'^(/.*/where\.png)$', out, re.M)
    check('a picture on request', not code and picture and os.path.getsize(picture[1]) > 20000, out)


def ends():
    """What `kc place` and `kc route` start goes with them, however they end; also the KiCad that a copy is open in"""
    def below(pid):
        """{pid: name} of all that a process started, and what these started"""
        every, out, todo = [], {}, [pid]
        for d in glob.glob('/proc/[0-9]*'):
            try:
                with open(f'{d}/stat') as f:
                    head, tail = f.read().rsplit(')', 1)
            except OSError:
                continue
            every.append((int(tail.split()[1]), int(head.split()[0]), head.split('(', 1)[1]))
        while todo:
            up = todo.pop()
            for _, child, name in (x for x in every if x[0] == up):
                out[child] = name
                todo.append(child)
        return out

    def there(pid):
        try:
            with open(f'/proc/{pid}/stat') as f:
                return f.read().rsplit(')', 1)[1].split()[0] != 'Z'
        except OSError:
            return False

    def seen(told, seconds=60):
        until = time.time() + seconds
        while not (x := told()) and time.time() < until:
            time.sleep(0.02)
        return x

    p = Project('multichannel')
    p.kc('start', '--convert')
    commands = {'kicad-placer': ['place', 'C*', 'R*', '--unroute', '--anew', '--seconds', '40'], 'kicad-router': ['route', '--all', '--seconds', '40'], 'kicad-cli': ['route', '--all', '--seconds', '40']}
    p.py('\nx = pcb.api\nx.remove_items([*x.get_tracks(), *x.get_vias()])')  # for the router to have work
    for program, command in commands.items():
        plans_ = lambda: glob.glob(f'{TMP}/kicad-{command[0]}-*/multichannel*/[0-9]*')
        for d in plans_():  # of the tests before
            shutil.rmtree(d)
        for how in ('TERM', 'INT', 'HUP', 'KILL', 'the shell gone', 'in the background'):
            with open(f'{TMP}/ends.txt', 'w') as log:
                line = shlex.join([KC, '-p', p.pro, *command])
                shell = subprocess.Popen(['bash', '-c', f'{line} & wait' if how == 'in the background' else f'{line}; exit'], env=p.env, cwd=TMP, stdout=log, stderr=log, start_new_session=True)
            started = seen(lambda: (x := below(shell.pid)) and program in x.values() and x)
            if not started:
                check(f'{program}, {how}: it ran', False, open(f'{TMP}/ends.txt').read())
                continue
            time.sleep(0.3)
            started = below(shell.pid)
            kc = next(i for i, name in started.items() if name.startswith('python'))
            if how in ('the shell gone', 'in the background'):
                shell.kill()
            else:
                os.kill(kc, getattr(signal, f'SIG{how}'))
            t0 = time.time()
            if how == 'in the background':
                time.sleep(1)
                # its programs come one after another: the one seen may have done its work
                check(f'{program}, {how}: goes on without the shell', there(kc) and seen(lambda: below(kc), 10), str(started))
                started |= below(kc)
                os.kill(kc, signal.SIGTERM)
            left = seen(lambda: not any(map(there, started)), 8)
            check(f'{program}, {how}: all gone in {time.time() - t0:.1f} s', left, str({i: n for i, n in started.items() if there(i)}))
            for i in (i for i in started if there(i)):
                os.kill(i, signal.SIGKILL)
            shell.wait()
            if how != 'KILL':
                check(f'{program}, {how}: nothing of the plan is left', not plans_(), str(plans_()))
            for d in plans_():
                shutil.rmtree(d)
    code, out = p.kc('py', '-', text='print(len(pcb.parts()))')
    check('the KiCad that has the project open is not among them', not code, out)


try:
    for part in (paste, slot, crystal, straps, sensors, plans, person, boards, steps, window, hold, copper, shorted, accepted, where, ends, bed):
        if args.only in (None, part.__name__):
            part()
finally:
    for x in opened:
        x.kc('stop', '--discard')
    shutil.rmtree(TMP, ignore_errors=True)
print(f'{len(failed)} failed' if failed else 'all passed')
sys.exit(bool(failed))
