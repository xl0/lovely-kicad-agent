#!/usr/bin/env python3
"""`kc route` on copies of KiCad's demos, in KiCads without a window: what it promises. Two to three minutes. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_route.py [--source KICAD_SOURCE_TREE]"""
import argparse
import collections
import csv
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
p = argparse.ArgumentParser(description=__doc__)
SMALL = 'bundles', 'pockets', 'going_on', 'pushing', 'steering', 'wide_line', 'in_the_way', 'currents', 'balls', 'ways_out', 'on_time', 'not_asked', 'fanned', 'between_pads', 'behind_a_wall'  # each on boards of its own
p.add_argument('--source', default=f'{ROOT}/kicad')
p.add_argument('--part', choices=(*SMALL, 'demos'), action='append', help='only this; default: all, one after the other')
chosen = p.parse_args()
DEMOS = chosen.source + '/demos'
TMP = tempfile.mkdtemp(prefix='kr-')  # short: sockets are in there
ENV = dict(os.environ, TMPDIR=TMP, KICAD_CONFIG_HOME=f'{TMP}/config', XDG_DATA_HOME=f'{TMP}/data', XDG_CACHE_HOME=f'{TMP}/cache', PYTHONDONTWRITEBYTECODE='1')
os.makedirs(ENV['KICAD_CONFIG_HOME'])
PLANS = f'{TMP}/kicad-route-{os.getuid()}'
failed = []

STATE = '''
import hashlib, re
print(hashlib.sha1(re.sub(r'\\n\\t\\(property .*', '', pcb.api.get_as_string()).encode()).hexdigest())'''
UNROUTE = '''
import fnmatch
nets = sys.argv[1:]
items = [x for x in (*pcb.api.get_tracks(), *pcb.api.get_vias()) if any(fnmatch.fnmatchcase(x.net.name, n) for n in nets)]
pcb.api.remove_items(items)
pcb.refill()
print(len(items))'''
BY_API = '''
pads = pcb.routing(sys.argv[1])['pads']
with pcb.edit('By hand') as e:
    (x, y), (u, v) = pads[0].at, pads[-1].at
    e.track(str(pads[0]), (x + 2.54, y + 1.27), layer='B.Cu'), e.via((x + 2.54, y + 1.27), net=sys.argv[1])'''
VIAS_OF = '''
print(*[v.id.value for v in pcb.api.get_vias() if v.net.name == sys.argv[1]])'''
TOUCHED = '''
*ids, by = sys.argv[1:]
for v in pcb.api.get_vias():
    if v.id.value in ids:
        v.position = v.position + type(v.position).from_xy(round(float(by) * 1e6), 0)
        pcb.api.update_items([v])'''
ALIKE = '''
from kicad_agent.boardio import alike
all_ = [alike(x) for x in (*pcb.api.get_tracks(), *pcb.api.get_vias())]
print(len(all_) - len(set(all_)))'''
TWICE = '''
with pcb.edit('Twice') as e:
    e.track((20, 45), (25, 45), net='N0', width=0.2)
with pcb.edit('Twice') as e:
    e.track((25, 45), (20, 45), net='N0', width=0.2)
    e.track((25, 45), (25, 47), net='N0', width=0.2)'''
# Three times the same, one that lies in a longer and wider one, a via on another; and one that only overlaps, which stays
DOUBLED = '''
from kipy.board_types import Track, Via
from kicad_agent.boardio import ratsnest
t = next(t for t in pcb.api.get_tracks() if t.net.name == 'N0' and t.length() > 4e6)
def like(width, a=0, b=1):
    x, d = Track(), t.end - t.start
    x.net, x.layer, x.width = t.net, t.layer, width
    x.start, x.end = (type(t.start).from_xy(round(t.start.x + d.x * k), round(t.start.y + d.y * k)) for k in (a, b))
    return x
v = [Via(), Via()]
for x in v:
    x.net, x.position, x.diameter, x.drill_diameter = t.net, t.end, 600000, 300000
def state():
    return sorted(e.net.name for e in ratsnest(pcb.api))
pcb.api.create_items([like(t.width), like(t.width), like(150000, 0.2, 0.6), like(t.width + 100000, 0.5, 1), *v])
was, n = state(), len(pcb.api.get_tracks())
with pcb.edit('Clean') as e:
    e.remove_double()
print(state() == was, len(pcb.api.get_tracks()) == n - 3)'''
LOCK = '''
t = max((t for t in pcb.api.get_tracks() if t.net.name == sys.argv[1]), key=lambda t: t.length())
t.locked = True
pcb.api.update_items([t])
print(t.id.value)'''

GROUP = '''
from kipy.board_types import Group
g = Group()
g.items = [t for t in pcb.api.get_tracks() if t.net.name == sys.argv[1]]
pcb.api.create_items([g])'''

def check(what, ok, more=''):
    print(f'{"ok  " if ok else "FAIL"}  {what}' + (f'\n{more}' if not ok else ''), flush=True)
    if not ok:
        failed.append(what)


class Project:
    def __init__(self, demo, board=None):
        self.dir = f'{TMP}/{os.path.basename(demo)}'
        shutil.copytree(f'{DEMOS}/{demo}', self.dir, ignore=shutil.ignore_patterns('*.kicad_sch', '*.step', '*.wrl', '*-backups'))
        self.pro = glob.glob(f'{self.dir}/{board or "*"}.kicad_pro')[0]
        self.errors = errors(self.pro.replace('.kicad_pro', '.kicad_pcb'))[0]

    def kc(self, *arguments, text=None):
        done = subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', self.pro, *arguments], input=text, capture_output=True, text=True, env=ENV, cwd=TMP)
        return done.returncode, done.stdout + done.stderr

    def py(self, code, *arguments):
        code, out = self.kc('py', '-', *arguments, text='import sys' + code)
        assert not code, out
        return out.strip()

    def route(self, *arguments, checked=True):
        """(exit code, what it told, plan.json, its directory). checked: by KiCad's command line too"""
        code, out = self.kc('route', '--seconds', '9', *arguments)
        d = next(iter(re.findall(r'^(/\S+)/plan\.png$', out, re.M)), None)
        if d and checked:
            new = errors(glob.glob(f'{d}/*.kicad_pcb')[0])[0] - self.errors
            new.pop('starved_thermal', None)
            check(f'KiCad\'s command line finds no new error in: route {" ".join(arguments)}', not new, f'{new}\n{out}')
        return code, out, json.load(open(f'{d}/plan.json')) if d else None, d

    def files(self):
        return {f: open(f, 'rb').read() for f in glob.glob(f'{self.dir}/*') if os.path.isfile(f) and not f.endswith('.lck')}


def errors(pcb):
    """By KiCad's command line, not by the API"""
    subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-cli', 'pcb', 'drc', '--format', 'json', '--severity-error', '--refill-zones', '-o', f'{TMP}/drc.json', pcb],
                   env=ENV, check=True, capture_output=True)
    with open(f'{TMP}/drc.json') as f:
        report = json.load(f)
    return collections.Counter(v['type'] for v in report['violations']), len(report['unconnected_items'])


class Walled(Project):
    """Of walled.py: ground pads in the middle of their supply pads"""
    def __init__(self):
        self.dir = f'{TMP}/walled'
        subprocess.run([sys.executable, f'{ROOT}/agent-loop/routing/walled.py', self.dir, '--parts', '30', '--gap', '1.0'], check=True, capture_output=True)
        self.pro = f'{self.dir}/walled.kicad_pro'
        self.errors = errors(self.pro.replace('.kicad_pro', '.kicad_pcb'))[0]


GIVE = '''
import csv
from kipy.board_types import Pad
nets, new = {n.name: n for n in pcb.api.get_nets()}, {r['pad']: r['net'] for r in csv.DictReader(open(sys.argv[2]))}
part = pcb.part(sys.argv[1]).item
for p in part.definition.items:
    if isinstance(p, Pad) and p.number in new: p.net = nets[new[p.number]]
pcb.api.update_items([part])
'''


class Dense(Project):
    """Of synth.py: lines into a BGA"""
    def __init__(self, *more):
        self.dir = f'{TMP}/synth{"".join(more)}'
        subprocess.run([sys.executable, f'{ROOT}/agent-loop/routing/synth.py', self.dir, '--parts', '60', '--disc', '38', *more], check=True, capture_output=True)
        self.pro = f'{self.dir}/synth.kicad_pro'
        self.errors = errors(self.pro.replace('.kicad_pro', '.kicad_pcb'))[0]


NAMES = '''
import os, tempfile
from kicad_agent import route
every = {'/A/D[1]', '/A/D1', 'Net-(U1A--)'}
print([sorted(route.matching([p], every)) for p in ('D[1]', 'Net-(U1A--)', 'D*')])
root, real = tempfile.mkdtemp(), os.path.getmtime
os.makedirs(root + '/x-1/7')
def gone(p):  # another command takes the folder away between the two looks at it
    if p.endswith('/7/'): raise FileNotFoundError(p)
    return real(p)
os.path.getmtime = gone
print(os.path.isdir(route.plans('/x/y', root)))
'''
MANY_AT_ONCE = '''
import subprocess, tempfile
one = "import sys, time; from kicad_agent.route import new_plan; m = new_plan('/x/y.kicad_pro', sys.argv[1]); print(m.__enter__()[0], flush=True); time.sleep(3)"
d = tempfile.mkdtemp()
for p in [subprocess.Popen([sys.executable, '-P', '-c', one, d + '/plans'], stdout=subprocess.PIPE, text=True) for _ in range(16)]:
    print(p.communicate()[0].strip())
'''


class Small(Project):
    """A board written here. pads: {net: places}; tracks: (layer, start, end, net or None); inner: how many inner layers; side: the pads' layer;
    planes: {layer: net} of zones over all of the board; chip: nets whose first pad belongs to one part, U1; plug: whose second does to another, U2; pad: mm, a side;
    wide: {net: track width} of a class of its own, with a distance of 0.11 mm for all"""
    def __init__(self, name, pads, tracks, inner=0, side='F.Cu', planes={}, chip=(), plug=(), pad=1, wide={}):
        self.dir, self.errors = f'{TMP}/{name}', collections.Counter()
        self.pro = f'{self.dir}/{name}.kicad_pro'
        os.makedirs(self.dir)
        number = {n: i + 1 for i, n in enumerate(dict.fromkeys([*pads, *(t[3] for t in tracks if t[3]), *planes.values()]))}
        parts = [f'(footprint "x:P" (layer "{side}") (at {x} {y}) (property "Reference" "{n}{k}" (at 0 0) (layer "{side[0]}.Fab")) (attr smd) '
                 f'(pad "1" smd rect (at 0 0) (size {pad} {pad}) (layers "{side}" "{side[0]}.Mask") (net {number[n]} "{n}")))' for n, at in pads.items() for k, (x, y) in enumerate(at) if not (k == 0 and n in chip or k == 1 and n in plug)]
        for u, (of, nets) in enumerate(((0, chip), (1, plug)), 1):
            if not nets:
                continue
            parts.append(f'(footprint "x:U" (layer "{side}") (at 0 0) (property "Reference" "U{u}" (at 0 0) (layer "{side[0]}.Fab")) (attr smd) ' + ' '.join(
                f'(pad "{k + 1}" smd rect (at {pads[n][of][0]} {pads[n][of][1]}) (size {pad} {pad}) (layers "{side}" "{side[0]}.Mask") (net {number[n]} "{n}"))' for k, n in enumerate(nets)) + ')')
        corner = [(5, 5), (60, 5), (60, 50), (5, 50)]
        lines = [f'(segment (start {a:g} {b:g}) (end {c:g} {d:g}) (width 0.2) (layer "{layer}") (net {number.get(n, 0)}))' for layer, (a, b), (c, d), n in tracks]
        edge = [f'(gr_line (start {a} {b}) (end {c} {d}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))' for (a, b), (c, d) in zip(corner, corner[1:] + corner[:1])]
        edge += [f'(zone (net {number[n]}) (net_name "{n}") (layer "{layer}") (hatch edge 0.5) (connect_pads (clearance 0.2)) (min_thickness 0.2) (fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3)) '
                 f'(polygon (pts {" ".join(f"(xy {x} {y})" for x, y in corner)})))' for layer, n in planes.items()]
        copper = ' '.join(f'({k + 1} "In{k + 1}.Cu" signal)' for k in range(inner))
        with open(f'{self.dir}/{name}.kicad_pcb', 'w') as f:
            f.write(f'(kicad_pcb (version 20240108) (generator "test") (general (thickness 1.6)) (paper "A4") (layers (0 "F.Cu" signal) {copper} (31 "B.Cu" signal) (38 "B.Mask" user) (39 "F.Mask" user)'
                    ' (44 "Edge.Cuts" user) (48 "B.Fab" user) (49 "F.Fab" user)) (setup) (net 0 "") ' + '\n'.join([*(f'(net {i} "{n}")' for n, i in number.items()), *parts, *lines, *edge]) + ')\n')
        with open(self.pro, 'w') as f:
            sizes = dict(clearance=0.11, track_width=0.15, via_diameter=0.45, via_drill=0.25) if wide else dict(clearance=0.2, track_width=0.2, via_diameter=0.6, via_drill=0.3)
            json.dump({'net_settings': {'classes': [dict(name='Default', **sizes, priority=2147483647), *({**sizes, 'name': f'W{n}', 'track_width': w, 'priority': k} for k, (n, w) in enumerate(wide.items()))],
                                        'netclass_patterns': [dict(netclass=f'W{n}', pattern=n) for n in wide], 'meta': {'version': 4}},
                       'meta': {'filename': f'{name}.kicad_pro', 'version': 3}}, f)


class Fenced(Small):
    """OLD is whole and lies in a U round a pad of A, up to the edge; B lies elsewhere; a long wall between the pads of C. All on two layers"""
    def __init__(self):
        way = [(10, 6), (10, 30), (50, 30), (50, 6)]
        super().__init__('fenced', dict(OLD=((10, 6), (50, 6)), A=((30, 20), (30, 40)), B=((55, 20), (55, 40)), C=((56, 44), (56, 46))),
                         [*(('F.Cu', a, b, 'OLD') for a, b in zip(way, way[1:])), ('F.Cu', (28.5, 45), (59.3, 45), None),
                          *(('F.Cu', (6 + .7 * (k % 30), 42 + .7 * (k // 30)), (6.4 + .7 * (k % 30), 42 + .7 * (k // 30)), None) for k in range(300))])  # many, for how often they are read

    def torn(self, *arguments):
        return forgetful(self, 'OLD', 'A', 'B', '--may-move', 'OLD', *arguments)


def forgetful(board, net, *arguments):
    """`kc route` with a router that does not know of this net at first and brings it back open; NET!: that never hears of it"""
    done = subprocess.run([f'{ROOT}/skills/kicad/.venv/bin/python', f'{ROOT}/agent-loop/routing/torn_router.py', net, '--', '-p', board.pro, 'route', *arguments, '--seconds', '4'],
                          capture_output=True, text=True, env=ENV, cwd=TMP)
    d = next(iter(re.findall(r'^(/\S+)/plan\.png$', done.stdout, re.M)), None)
    return done.stdout + done.stderr, json.load(open(f'{d}/plan.json')) if d else None


def pockets():
    """A line that lies a long way round, and laid anew closes the pocket in which a ground pad has its fill"""
    pocket = [((28, 18), (28, 22)), ((28, 18), (33.6, 18)), ((28, 22), (33.6, 22))]
    around = [((34, 12), (40, 12)), ((40, 12), (40, 28)), ((40, 28), (34, 28))]
    for full in (False, True):
        lines = [*(('F.Cu', a, b, None) for a, b in pocket), *(('F.Cu', a, b, 'A') for a, b in around), *(('B.Cu', (27, 17 + k * .5), (35, 17 + k * .5), None) for k in range(13) if full)]
        board = Small(f'pocket{int(full)}', dict(A=((34, 12), (34, 28)), GND=((30, 20), (12, 12))), lines, planes={'F.Cu': 'GND', 'B.Cu': 'GND'})
        board.kc('start', '--convert')
        board.py("\nwith pcb.edit('joined') as e: e.via((15, 40), net='GND')")
        out, plan = forgetful(board, 'GND!', 'A', '--again', '--planes', 'B.Cu')
        if not full:
            check('a ground pad that loses its fill to a line laid anew gets a via, and the line stays', plan and plan['new'] and plan['removed'] and not plan['open'] and plan['nets'].get('GND', [0, 0])[1] == 0
                  and 'got a via of their own: GND (1)' in out, out)
        else:
            check('  no room for that via: the plan is offered, the pad named', plan and plan['new'] and plan['removed'] and plan['nets']['GND'] == [0, 1] and re.search(r'WORSE.*GND: GND0\.1', out), out)
            code, said = board.kc('route', '--apply', '1')
            check('  --apply does not do it unasked', code and '--anyway' in said, said)
        board.kc('stop', '--discard')


def going_on():
    """--from: four lines laid; then something lies in the way of one, and another cuts a supply that is to be spared"""
    board = Small('going', {'A': ((15, 40), (45, 40)), 'B': ((15, 44), (45, 44)), 'C': ((15, 35), (45, 35)), 'S': ((15, 20), (45, 20)), '5V': ((27, 17), (33, 23)), 'NEW': ((50, 10), (50, 45))}, [])
    board.kc('start', '--convert')
    board.py("\nwith pcb.edit('supply') as e: e.zone('5V', 'F.Cu', [(25, 15), (35, 15), (35, 25), (25, 25)])")
    code, out, first, d = board.route('A', 'B', 'C', 'S')
    check('four lines, one of them across a supply', not code and first and not first['open'] and re.search(r'CUTS FILLED COPPER OF SUPPLIES.*5V .*by S\)', out), out)
    board.py("\nwith pcb.edit('in the way') as e: e.zone(None, ['F.Cu', 'B.Cu'], [(29, 34), (31, 34), (31, 36), (29, 36)], keepout='tracks vias')")
    ways = lambda number: json.loads(board.py("""
import collections, json, os
from kipy.board_types import Via, unwrap
from kipy.proto.common.commands import editor_commands_pb2 as ec
with open(sys.argv[1] + '/edits.pb', 'rb') as f:
    items = [unwrap(x) for x in ec.ApplyEdits.FromString(f.read()).as_read[1].items]
out = collections.defaultdict(list)
for x in items: out[x.net.name].append(sorted([[p.x, p.y] for p in ((x.position,) if isinstance(x, Via) else (x.start, x.end))]))
print(json.dumps({n: sorted(v) for n, v in out.items()}))""", f'{os.path.dirname(d)}/{number}').split('\n')[-1])
    code, out, plan, _ = board.route('--from', '1', '--spare', '5V')
    was, now = ways(1), ways(2)
    check('--from: its nets without naming them; what fits stays to the nm, what does not is laid anew', not code and plan and not plan['open'] and was['A'] == now['A'] and was['B'] == now['B'] and was['C'] != now['C'], out)
    check('  a net that cuts what --spare names is laid anew, round it', was['S'] != now['S'] and 'CUTS' not in out and re.search(r'FROM PLAN 1: 3 of 4 nets.*anew.*: S', out), out)
    code, out = board.kc('route', '--from', '9')
    check('  no such plan: told', code and 'no such plan' in out, out)
    board.kc('stop', '--discard')
    # A lies in the middle of the only gap of a fence: B gets through if it moves, C is as the plan before had it
    board = Small('going2', {'A': ((15, 10), (45, 10)), 'B': ((15, 14), (45, 14)), 'C': ((15, 30), (15, 45))},
                  [*((layer, (30, a), (30, b), None) for layer, a, b in (('F.Cu', 5.7, 9.25), ('F.Cu', 10.75, 49.3), ('B.Cu', 5.7, 49.3))), ('F.Cu', (15, 10), (45, 10), 'A')])
    board.kc('start', '--convert')
    code, out, first, d = board.route('B', 'C', checked=False)
    was = laid(board, d)
    code, out, plan, d = board.route('--from', '1', '--may-move', 'A')
    check('  with --may-move: what lay there gives way, the rest stays as the plan had it', first and first['open'] == 1 and not code and plan and not plan['open'] and re.search(r'^moved to make room: A$', out, re.M)
          and [w for w in was if w[0] == 'C'] == [w for w in laid(board, d) if w[0] == 'C'], out)
    code, out, plan, then = board.route('--from', '2', '--may-move', 'A')
    check('  and from that plan on: what it moved begins where it put it', not code and plan and not plan['open'] and sorted(laid(board, d)) == sorted(laid(board, then)), f'{sorted(laid(board, d))}\n{sorted(laid(board, then))}\n{out}')
    board.kc('stop', '--discard')


def pushing():
    """A gap in a fence through whose middle a line goes. A second one has room only if that makes some"""
    fence = [(layer, (30, a), (30, b), None) for layer, a, b in (('F.Cu', 5.7, 9.25), ('F.Cu', 10.75, 49.3), ('B.Cu', 5.7, 49.3))]
    board = Small('push', {'A': ((15, 10), (45, 10)), 'B': ((15, 14), (45, 14))}, [*fence, ('F.Cu', (15, 10), (45, 10), 'A')])
    board.kc('start', '--convert')
    said = board.py("""
from kicad_agent import route
from kicad_agent.boardio import ratsnest
from kicad_agent.board import layer_name
api = pcb.api
line, = [e for e in ratsnest(api) if e.net.name == 'B']
was = {i: route.as_it_lies(x) for i, x in route.copper(api).items()}
done = route.pushed_through(api, line, [l for l in api.get_enabled_layers() if layer_name(l) == 'F.Cu'])
now = {i: route.as_it_lies(x) for i, x in route.copper(api).items() if x.net.name != 'B'}
print(done, len(ratsnest(api)), sorted(now.values()) != sorted(was.values()))""")
    check('KiCad\'s router lays a line where another has to be pushed aside', said.split('\n')[-1] == 'True 0 True', said)
    board.kc('stop', '--discard')
    board = Small('push2', {'A': ((15, 10), (45, 10)), 'B': ((15, 14), (45, 14))}, [*fence, ('F.Cu', (15, 10), (45, 10), 'A')])
    board.kc('start', '--convert')
    code, out, plan, _ = board.route('B', checked=False)
    check('  but `kc route` pushes nothing that is not of its plan', not code and plan and plan['open'] and not plan['removed'] and not plan['new'], out)
    code, out, plan, _ = board.route('B', '--may-move', 'A', checked=False)
    check('  with --may-move it does, or lays both anew', not code and plan and not plan['open'], out)
    board.kc('stop', '--discard')
    # A via that lies on the board already, as of a fanout, in the middle of a gap where two have room side by side
    board = Small('push3', {'A': ((15, 10), (45, 10)), 'B': ((15, 14), (45, 14))}, [('F.Cu', (15, 10), (30, 10), 'A')])
    board.kc('start', '--convert')
    board.py("""
with pcb.edit('a via between places for nothing') as e:
    e.via((30, 10), 'A')
    for layers, a, b in ((['F.Cu'], 5.2, 9.35), (['F.Cu'], 10.65, 49.8), (['B.Cu'], 5.2, 49.8)):
        e.zone(None, layers, [(29, a), (31, a), (31, b), (29, b)], keepout='tracks')""")
    place = "\nprint('via at', [(round(v.position.x / 1e6, 2), round(v.position.y / 1e6, 2)) for v in pcb.api.get_vias()])"
    was = board.py(place)
    code, out, plan, _ = board.route('A', 'B')
    check('a via of the plan that lay there already is pushed aside, too', not code and plan and not plan['open'] and len(plan['removed']) >= 1, out)
    code, out = board.kc('route', '--apply', '1')
    now, errors = board.py(place), board.kc('drc')[1]
    check('  and on the board it goes there with it', not code and 'NOT AS THE PLAN SAID' not in out and now != was and 'DRC: 0 errors' in errors, f'{was}, {now}: {out} {errors}')
    board.kc('stop', '--discard')


def laid(board, d):
    """[(net, x0, y0, x1, y1)] of what is new in a plan; a via begins and ends at its place"""
    return json.loads(board.py("""
import json
from kipy.board_types import Via, unwrap
from kipy.proto.common.commands import editor_commands_pb2 as ec
with open(sys.argv[1], 'rb') as f:
    items = [unwrap(x) for x in ec.ApplyEdits.FromString(f.read()).as_read[1].items]
print(json.dumps([(x.net.name, *(c / 1e6 for p in ((x.position,) * 2 if isinstance(x, Via) else (x.start, x.end)) for c in (p.x, p.y))) for x in items]))""", d + '/edits.pb').split('\n')[-1])


def steering():
    """Two nets that want the only gap for one line, one that likes to cross a place and one that likes to cross a supply: words to the search decide"""
    fence = [(layer, (30, a), (30, b), None) for layer, a, b in (('F.Cu', 5.7, 24.5), ('F.Cu', 25.5, 49.3), ('B.Cu', 5.7, 49.3))]
    board = Small('steer', {'A': ((22, 22), (38, 22)), 'B': ((22, 28), (38, 28)), 'C': ((8, 15), (25, 15)), 'S': ((8, 36), (25, 36)), '5V': ((15, 34), (18, 38))}, fence)
    board.kc('start', '--convert')
    board.py("\nwith pcb.edit('supply') as e: e.zone('5V', 'F.Cu', [(13, 32), (20, 32), (20, 40), (13, 40)])")
    check('no search: nothing to steer', 'no search is at work' in board.kc('steer', 'finish')[1])
    for n, (first, other) in enumerate(('AB', 'BA'), 1):
        began = time.time()
        with subprocess.Popen([f'{ROOT}/skills/kicad/scripts/kc', '-p', board.pro, 'route', 'A', 'B', 'C', 'S', '--planes', 'none', '--seconds', '150'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=ENV, cwd=TMP) as job:
            for _ in range(200):
                code, wrong = board.kc('steer', 'first NOSUCH')
                if 'no net' in wrong:
                    break
                time.sleep(0.2)
            check('a word about a net that is not there is refused', code and "no net 'NOSUCH'" in wrong, wrong)
            time.sleep(20)
            code, wrong = board.kc('steer', 'spare 5V=0.5')
            check('a price that would draw tracks into a supply is refused', code and 'would draw tracks into' in wrong, wrong)
            code, heard = board.kc('steer', f'first {first}', 'keep 14,13,19,17', 'spare 5V=20')
            time.sleep(3)
            board.kc('steer', 'finish')
            out = job.communicate(timeout=100)[0]
        check(f'two fight for one gap: the search tells of it, and {first} gets it on a word', not code and 'has heard it' in heard and re.search(r'NO ROOM FOR ALL round \d+,\d+: A B', out)
              and re.search(rf'^open: {other} ', out, re.M) and not re.search(rf'^open: {first} ', out, re.M), heard + out)
        check('  the plan tells what was said, and the search ends when told to', f'STEERED while it searched: first {first}; keep 14,13,19,17; spare 5V=20; finish' in out and time.time() - began < 90, out)
        d = re.search(r'^(/\S+)/plan\.png$', out, re.M)[1]
        said = board.py("\nimport glob\nfrom kicad_agent.steer import state\nfor f in glob.glob(sys.argv[1] + '/router*.log'): print(state(open(f).read()))", d)
        check('  the progress tells how many lines are open once it betters what is laid', re.search(r'^bettering what is laid, 1 lines open as yet', said, re.M), said)
        ways = laid(board, d)
        into = lambda net, x0, y0, x1, y1: [w for w in ways if w[0] == net and any(x0 < w[1] + (w[3] - w[1]) * k / 50 < x1 and y0 < w[2] + (w[4] - w[2]) * k / 50 < y1 for k in range(51))]
        check('  nothing in the place that was to be kept free, nor through the supply that was to be spared', not into('C', 14, 13, 19, 17) and not into('S', 13, 32, 20, 40), str(ways))
    board.kc('stop', '--discard')


def wide_line():
    """A supply of 1 mm across pairs of thin lines, with vias that cost next to nothing"""
    wide = {'classes': [dict(name='Default', clearance=0.2, track_width=0.2, via_diameter=0.6, via_drill=0.3, priority=2147483647),
                        dict(name='POWER', clearance=0.2, track_width=1, via_diameter=0.8, via_drill=0.4, priority=0)], 'netclass_patterns': [dict(netclass='POWER', pattern='VPP')], 'meta': {'version': 4}}

    class Supplied(Small):
        def __init__(self, name, *arguments):
            super().__init__(name, *arguments)
            with open(self.pro) as f:
                project = json.load(f)
            with open(self.pro, 'w') as f:
                json.dump({**project, 'net_settings': wide}, f)
    thin = {f'D{k}': ((x, 14), (x, 26)) for k, x in enumerate((18, 19.5, 26, 27.5, 34, 35.5))}
    board = Supplied('wide', dict(VPP=((12, 20), (42, 20)), **thin), [])
    board.kc('start', '--convert')
    code, out, plan, d = board.route('--all', '--cost', 'via=1')
    check('a wide line among thin ones: they give way, though vias are cheap', not code and plan and not plan['open'] and 'WIDE LINES' not in out
          and sum(w[0] == 'VPP' and w[1:3] == w[3:5] for w in laid(board, d)) == 0, out)
    board.kc('stop', '--discard')
    # The thin ones lie there already, on the wide one's layer: it has to step over each pair
    board = Supplied('wide2', dict(VPP=((12, 20), (42, 20)), **thin), [('F.Cu', (x, 5.6), (x, 49.4), n) for n, ((x, _), _) in thin.items()] + [('B.Cu', (x, 5.6), (x, 49.4), None) for x in (22.5, 31)])
    board.kc('start', '--convert')
    code, out, plan, _ = board.route('VPP')
    check('  where it has to hop: told, with the place', not code and plan and not plan['open'] and re.search(r'WIDE LINES THAT HOP.*VPP \(1 mm\): [456] vias in a row from 1\d\.\d,', out), out)
    board.kc('stop', '--discard')


def in_the_way():
    """What closes a pin in is named; what lies under a part that came later goes round it; a layer kept free of tracks, not of vias"""
    cage = [('F.Cu', a, b, 'CAGE') for a, b in (((18, 18), (22, 18)), ((22, 18), (22, 22)), ((22, 22), (18, 22)), ((18, 22), (18, 18)))]
    board = Small('cage', {'A': ((20, 20), (40, 20)), 'CAGE': ((22, 22), (22, 40)), 'FAR': ((50, 10), (50, 40))}, [*cage, ('F.Cu', (22, 22), (22, 40), 'CAGE'), ('F.Cu', (50, 10), (50, 40), 'FAR')])
    board.kc('start', '--convert')
    code, out, plan, _ = board.route('A', '--keep-off', '17,17,23,23:B.Cu')
    check('an open line: whose tracks close its pin in, ready for --may-move', not code and plan and plan['open'] == 1 and re.search(r'got stuck lie.*--may-move CAGE$', out, re.M), out)
    board.kc('stop', '--discard')

    board = Small('under', {'A': ((15, 20), (45, 20)), 'P': ((30, 20), (30, 35))}, [('F.Cu', (15, 20), (25, 20), 'A'), ('F.Cu', (25, 20), (35, 20), 'A'), ('F.Cu', (35, 20), (45, 20), 'A')])
    board.kc('start', '--convert')
    code, out, plan, _ = board.route('P', '--may-move', 'A')
    check('a part put on a track: the piece under it goes, and its net is joined round it', not code and plan and not plan['open'] and len(plan['removed']) == 1
          and 'lay on something else or too near to it: 1 tracks and vias of A' in out, out)
    board.kc('stop', '--discard')

    # Each net of --may-move that stays is told with its own reason
    lies = {'LOCKED': 22, 'GROUPED': 25, 'GRID': 28.013, 'KEPT': 31, 'NEAR': 34, 'FREE': 37}
    board = Small('stays', {'A': ((15, 12), (45, 12)), 'OPEN': ((15, 40), (45, 40)), **{n: ((15, y), (45, y)) for n, y in lies.items()}},
                  [('F.Cu', (15, y), (45, y), n) for n, y in lies.items() if n not in ('GRID', 'NEAR')] + [('F.Cu', (15, 40), (30, 40), 'OPEN')] + [('F.Cu', (x, lies[n]), (x + 10, lies[n]), n) for n in ('GRID', 'NEAR') for x in (15, 25, 35)])
    board.kc('start', '--convert')
    board.py(LOCK, 'LOCKED')
    board.py(GROUP, 'GROUPED')
    code, out, plan, _ = board.route('A', '--may-move', '*', '--leave', 'KEPT', '--keep-off', '20,33.5,24,34.5', checked=False)
    why = {n: line for line in re.findall(r'^could not be moved, .*', out, re.M) for n in re.findall(r'\b[A-Z]{4,}\b', line.partition(': ')[2])}
    says = {'LOCKED': 'locked', 'GROUPED': 'in a group', 'GRID': "not on the router's grid of 0.05 mm", 'KEPT': 'kept by --leave', 'NEAR': 'too near to something', 'OPEN': 'open themselves'}
    check('--may-move: which nets could not be moved, and for each of them why', not code and plan and set(why) == set(says) and all(what in why[n] for n, what in says.items()), out)
    check('  where, and what to do about it', 'LOCKED (30,22)' in why.get('LOCKED', '') and 'GRID (30,28.01)' in why.get('GRID', '') and '--again' in why.get('GRID', '') and re.search(r'NEAR \((19|2[34])(\.\d+)?,34\)', why.get('NEAR', '')), out)
    code, out, plan, _ = board.route('A', 'GRID', '--again', checked=False)
    check('  and that does it: named with --again it is laid anew', not code and plan and not plan['open'] and plan['removed'], out)
    board.kc('stop', '--discard')

    # F.Cu has a wall, so A has to go down and up again
    wall = [('F.Cu', (30, 5.7), (30, 49.3), None)]
    board = Small('through', {'A': ((20, 20), (40, 20))}, wall, 2)
    board.kc('start', '--convert')
    code, out, plan, _ = board.route('A', '--keep-off', '6,6,59,49:In1.Cu')
    check('--keep-off on an inner layer: no via there either', plan and plan['open'] == 1, out)
    code, out, plan, _ = board.route('A', '--keep-off', '6,6,59,49:In1.Cu:tracks')
    check('  but with :tracks vias pass', not code and plan and not plan['open'] and ', 2 vias' in out and 'In1.Cu' not in out.split('by layer:')[1].split('\n')[0], out)
    code, out, *_ = board.route('A', '--keep-off', '6,6,59,49:In1.Cu:vias')
    check('  another word there is refused', code and ':tracks' in out, out)
    board.kc('stop', '--discard')


def not_asked():
    """Nets that nobody named: a zone cut in two is joined again, and what was open before stays so. Zones fill a --keep-off. Lines too wide for their pads"""
    # The ring keeps P2 off the zone, and A cuts a corner off the rest of it, with P0
    ring = [(37.5, 32.5), (42.5, 32.5), (42.5, 37.5), (37.5, 37.5), (37.5, 32.5)]
    board = Small('cut', {'P': ((8.5, 8.5), (45, 20), (40, 35)), 'A': ((6.2, 14), (14, 6.2))}, [('F.Cu', a, b, None) for a, b in zip(ring, ring[1:])], planes={'F.Cu': 'P'})
    board.kc('start', '--convert')
    code, out, plan, d = board.route('A')
    there = [w for w in laid(board, d) if w[0] == 'P']
    check('a zone that the new line cuts is joined again', not code and plan and not plan['open'] and there and re.search(r'^also new, where the tracks cut zones apart: P \(', out, re.M), out)
    check('  what was open of that net before is not laid, but told', plan and plan['nets']['P'] == [1, 1] and 'before is not laid: P (1)' in out and 'WORSE' not in out, out)
    board.kc('stop', '--discard')

    # P0 hangs on the zone by a mouth in the box, P2 is open
    pocket = [(20, 17), (10, 17), (10, 23), (20, 23)]
    board = Small('mouth', {'P': ((15, 20), (45, 20), (40, 35))}, [('F.Cu', a, b, None) for a, b in (*zip(ring, ring[1:]), *zip(pocket, pocket[1:]))], planes={'F.Cu': 'P'})
    board.kc('start', '--convert')
    code, out, plan, d = board.route('P', '--keep-off', '18.5,15,23,25', checked=False)
    check('--keep-off: what a zone joins through the box is joined, so nothing is laid for it', not code and plan and not plan['open'] and not [w for w in laid(board, d) if min(float(w[1]), float(w[3])) < 30], out)
    board.kc('stop', '--discard')

    # From A0 a way between two tracks 0.8 mm apart: 1.2 mm do not pass, nor half of that
    cage = [(22, 19.6), (20.8, 19.6), (20.8, 19.2), (19.2, 19.2), (19.2, 20.8), (20.8, 20.8), (20.8, 20.4), (22, 20.4)]
    board = Small('neck', {'A': ((20, 20), (45, 20))}, [(layer, a, b, None) for layer in ('F.Cu', 'B.Cu') for a, b in zip(cage, cage[1:])], wide={'A': 0.2})
    board.kc('start', '--convert')
    code, out, plan, _ = board.route('A', '--width', 'A=1.2')
    check('--width: no way to a pad, also half as wide: told that a smaller one might do', not code and plan and plan['open'] == 1 and 'no way at all for a line of A: a smaller --width' in out, out)
    board.kc('stop', '--discard')


def fanned():
    """`kc fanout`: tracks from pin to pin of a net beside each other, wide ones, and what KiCad's check has against a pin"""
    # Pins 0.5 mm apart, two of a net each, with tracks of 0.4 mm: from pin to pin two such are 0.1 mm from each other, and 0.11 are asked
    row = [(net, 20 + 0.5 * k) for k, net in enumerate(n for n in ('VA', 'VB', 'VC', 'VD') for _ in range(2))]
    pins = {n: [(x, y) for y in (20, 25) for m, x in row if m == n] for n in dict(row)}
    board = Small('fanned', {**{f'{n}': [(40, 10 + 5 * k)] for k, n in enumerate(pins)}, 'S': [(40, 40)]}, [], pad=0.3, wide=dict.fromkeys(pins, 0.4))
    with open(board.pro.replace('.kicad_pro', '.kicad_pcb')) as f:
        text = f.read()
    number = dict((n, i) for i, n in re.findall(r'\(net (\d+) "(\w+)"\)\n', text))
    of = [(n, at) for n, places in pins.items() for at in places] + [('S', (30, 22))]
    part = ' '.join(f'(pad "{k + 1}" smd rect (at {x} {y}) (size 0.3 1) (layers "F.Cu" "F.Mask") (net {number[n]} "{n}"))' for k, (n, (x, y)) in enumerate(of))
    with open(board.pro.replace('.kicad_pro', '.kicad_pcb'), 'w') as f:
        f.write(text.rstrip()[:-1] + f'(footprint "x:U" (layer "F.Cu") (at 0 0) (property "Reference" "U1" (at 0 0) (layer "F.Fab")) (attr smd) {part}))\n')

    def fanout():
        code, out = board.kc('fanout', 'U1', '--seconds', '9')
        d = next(iter(re.findall(r'^(/\S+)/plan\.png$', out, re.M)), None)
        return out, json.load(open(f'{d}/plan.json')) if d else None, errors(glob.glob(f'{d}/*.kicad_pcb')[0])[0] if d else None
    board.kc('start', '--convert')
    out, plan, wrong = fanout()
    check('fanout: pins joined to the pin beside them, by tracks as wide as the pitch lets: no error', plan and '17 of 17 open pins led out' in out and 'to a pin beside them' in out and not wrong and not plan['errors'], f'{wrong}\n{out}')
    board.kc('stop', '--discard')
    # A rule that neither the router nor `Room` can go by
    with open(board.pro.replace('.kicad_pro', '.kicad_dru'), 'w') as f:
        f.write('(version 1)\n(rule none (condition "A.NetName == \'S\' && A.Type != \'Pad\'") (constraint assertion "A.Type == \'Pad\'"))\n')
    board.kc('start')
    out, plan, wrong = fanout()
    check('  what KiCad\'s check has something against is taken back, and told with the pin', plan and '16 of 17 open pins led out' in out and not wrong and not plan['errors'] and
          re.search(r'^NO WAY OUT for 17 \[S\]: what was found is taken back, as KiCad\'s rule check says: .* at \d+', out, re.M), f'{wrong}\n{out}')
    code, out, plan, _ = board.route('S', checked=False)
    check('a plan of `kc route` with errors of its own says so at once, and what to do', not code and plan and plan['errors'] and re.search(rf'^plan \d+: .*, {plan["errors"]} ERRORS OF ITS OWN, \d+ s', out, re.M)
          and re.search(r'^NOT TO BE APPLIED .*--from \d+ .*--keep-off (\d+\.\d+,?){4}', out, re.M) and 'WITH ITS ERRORS' in out, out)
    board.kc('stop', '--discard')


def between_pads():
    """Pads 0.3 mm wide and 0.3 apart that lie 0.02 beside the router's grid, with tracks as wide: none is left in the gap to the pad beside its own"""
    nets = [f'N{k}' for k in range(8)]
    pads = {n: ((20.02 + 0.6 * k, 20), (14 + 2.5 * k, 40)) for k, n in enumerate(nets)}

    def over(tracks):
        """mm that tracks of 0.3 mm stick out over the edge of their pad towards the one beside it"""
        off = [(n, a + (c - a) * k / 200 - pads[n][0][0]) for n, a, b, c, d in tracks if n in pads for k in range(201) if abs(b + (d - b) * k / 200 - 20) < 0.13]
        return max([0, *(x for n, x in off if n != nets[-1]), *(-x for n, x in off if n != nets[0])])
    board = Small('between', {**pads, 'NEW': ((50, 10), (50, 45))}, [], chip=nets, pad=0.3, wide=dict.fromkeys(nets, 0.3))
    board.kc('start', '--convert')
    code, out, plan, d = board.route('N?')
    check('route: tracks lead out over the ends of their pads, not through the gap to the next', not code and plan and not plan['open'] and re.search(r'tracks lay in the gap .*: (\d+) lead out over the end of the pad now$', out, re.M)
          and over(laid(board, d)) < 0.011, f'{over(laid(board, d))}\n{out}')
    board.kc('route', '--apply', '1')
    code, out, plan, d = board.route('NEW', '--may-move', 'N?')
    check('  and a later plan can move them, though they lie beside the grid there; what stays keeps its place', not code and plan and not plan['open'] and 'could not be moved' not in out and not plan['removed'], out)
    board.kc('stop', '--discard')
    lines = {'N1': [(20.62, 20), (20.62, 20.45), (16.5, 24.57), (16.5, 40)], 'N2': [(21.22, 20), (21.22, 20.45), (19, 22.67), (19, 40)], 'N3': [(21.82, 20), (21.82, 20.45), (21.5, 20.77), (21.5, 40)]}
    board = Small('between3', {**{n: pads[n] for n in lines}, 'NEW': ((50, 10), (50, 45))}, [('F.Cu', a, b, n) for n, line in lines.items() for a, b in zip(line, line[1:])], chip=list(lines), pad=0.3)
    board.kc('start', '--convert')
    code, out, plan, d = board.route('NEW', '--may-move', 'N?')
    check('  lines that lie 0.02 mm beside the grid and are in nobody\'s way stay there', not code and plan and not plan['open'] and 'could not be moved' not in out and not plan['removed'], out)
    board.kc('stop', '--discard')
    # Between A, as it lies on the grid, and the end of a fence NEW has just room at x = 20.35; to where A really is, 0.02 mm farther on, it is 0.10 mm then, and 0.11 are asked
    fences = [('F.Cu', (5.7, 20), (19.68, 20), None), ('F.Cu', (20.71, 20), (59.3, 20), None), ('B.Cu', (5.7, 20), (59.3, 20), None)]
    board = Small('between4', {'A': ((20.02, 10), (20, 40)), 'NEW': ((25, 12), (25, 28))}, [*fences, *(('F.Cu', a, b, 'A') for a, b in (((20.02, 10), (20.02, 29.98)), ((20.02, 29.98), (20, 30)), ((20, 30), (20, 40))))], wide={'NEW': 0.26})
    board.kc('start', '--convert')
    code, out, plan, d = board.route('NEW', '--may-move', 'A')
    check('  but one that is in the way by so much moves', not code and plan and not plan['open'] and not plan['errors'] and re.search('^moved to make room: A$', out, re.M), out)
    board.kc('stop', '--discard')
    board = Small('between2', pads, [], chip=nets, pad=0.3, wide=dict.fromkeys(nets, 0.3))
    board.kc('start', '--convert')
    code, out = board.kc('fanout', 'U1', '--seconds', '9')
    d = next(iter(re.findall(r'^(/\S+)/plan\.png$', out, re.M)), None)
    check('fanout: the same', d and '8 of 8 open pins led out' in out and '0 errors and 0 warnings' in out and over(laid(board, d)) < 0.011, f'{d and over(laid(board, d))}\n{out}')
    board.kc('stop', '--discard')


def on_time():
    """Far more lines than get through the gaps of two fences: the last ones are pushed for one by one, and all that has to end with the seconds asked for"""
    nets = {f'N{k}': ((8 + k % 3 * 1.5, 8 + k * 2), (57 - k % 3 * 1.5, 8 + (k * 7) % 20 * 2)) for k in range(20)}
    fences = [(layer, (x, a), (x, b), None) for x, gap in ((25, 15), (40, 35)) for layer in ('F.Cu', 'B.Cu') for a, b in ((5.7, gap), (gap + 3.2, 49.3))]
    board = Small('on_time', nets, fences)
    board.kc('start', '--convert')
    t = time.time()
    code, out, plan, _ = board.route('--all', '--seconds', '12', checked=False)
    took, said = time.time() - t, re.search(r'(\d+) s, (\d+) of them searching', out)
    check('--seconds holds for all searches together, and the answer tells how long they took', not code and plan and plan['open'] > 3 and said and 8 <= int(said[2]) <= 15 and took < 12 + 12, f'{took:.0f} s: {out}')
    board.kc('stop', '--discard')


def ways_out():
    """pcb.room_for: a place in a ring of track, where the part fits: no way out of it but by a via"""
    ring = [(32, 18.5), (35, 18.5), (35, 21.5), (32, 21.5), (32, 18.5)]
    ask = '''
import time
t = time.time()
for within in (6, 0.5):
    found = pcb.room_for('N0', near=(33.5, 20), within=within)
    print(within, [32 < p.x < 35 and 18.5 < p.y < 21.5 for p in found], [p.spot.shut for p in found], *found, sep=' | ')
with pcb.edit('There') as e: e.move('N0', near=(33.5, 20))
print('stands', 32 < pcb.part('N0').at[0] < 35)
print(f'took {time.time() - t:.1f} s')'''
    for name, below in (('ring', ()), ('ring2', [('B.Cu', (27, 14 + .7 * k), (40, 14 + .7 * k), None) for k in range(18)])):  # so near to each other that no via fits between
        board = Small(name, {'N': ((50, 40), (15, 20))}, [*(('F.Cu', a, b, None) for a, b in zip(ring, ring[1:])), *below])
        board.kc('start', '--convert')
        out = board.py(ask)
        far, near = (re.search(rf'^{w} \| (.*?) \| (.*?) \| (.*)', out, re.M) for w in (6, 0.5))
        if not below:
            check('room_for: a place in a ring of track is good if a via fits there', far and far[1].startswith('[True') and 'SHUT IN' not in out and 'stands True' in out, out)
        else:
            check('  if none does, others come first', far and far[1].startswith('[False') and far[2].startswith('[[]') and 'stands False' in out, out)
            check('  and where there is no other it is told, with the pad; all three in seconds', float(re.search(r'took (\S+) s', out)[1]) < 15 and near and 'False' not in near[1] and near[2].startswith("[['1']") and '[]' not in near[2] and 'SHUT IN: no track gets out of pad 1' in near[3], out)
        board.kc('stop', '--discard')


def currents():
    """PROJECT.power.toml: a supply that carries current is spared by itself, a line too thin for its own is told, and names that no longer fit"""
    ends = {'12V': ((12, 42), (48, 42)), 'GND': ((12, 46), (48, 46)), '5V': ((27, 17), (33, 23)), 'S': ((15, 20), (45, 20)), 'VM': ((12, 34), (48, 34))}
    board = Small('currents', ends, [], chip=('12V', 'GND', '5V', 'VM'), plug=('12V', 'GND', '5V', 'VM'))
    board.kc('start', '--convert')
    board.py("\nwith pcb.edit('supply') as e: e.zone('5V', 'F.Cu', [(25, 15), (35, 15), (35, 25), (25, 25)])")
    code, out, *_ = board.route('S', '12V')
    check('no list of currents: a line goes through the supply, as ever', not code and re.search('CUTS FILLED COPPER OF SUPPLIES.*5V', out) and 'power.toml' not in out and 'TOO THIN' not in out, out)
    file = board.pro.replace('.kicad_pro', '.power.toml')
    with open(file, 'w') as f:
        f.write('[path.12V]\nway = ["12V"]\nsource = "U1"\nloads = { U2 = 2.5 }\n[path.5V]\nway = ["5V"]\nsource = "U1"\nloads = { U2 = 2 }\n')
    code, out, plan, d = board.route('S', '12V')
    check('with one: the supply is spared by itself, and why', not code and plan and not plan['open'] and 'CUTS' not in out and re.search(r'^spared, as by currents.power.toml they carry current: 5V \(2 A\)', out, re.M), out)
    wide = re.search(r'^as wide as their current wants, by currents.power.toml: 12V (\d\.\d) mm \(2.5 A\)', out, re.M)
    check('  a line that carries current is laid as wide as that wants, and why', wide and 1 < float(wide[1]) < 3 and 'TOO THIN' not in out, out)
    check('  the board of the plan lies there for `kp power`', f'--board {d}/after.kicad_pcb' in out and '"12V"' in open(f'{d}/after.kicad_pcb').read(), out)
    code, out, *_ = board.route('12V', '--width', '12V=0.5')
    wide = re.search(r"TOO THIN FOR ITS CURRENT: 12V carries 2.5 A, which wants (\d\.\d+) mm on F.Cu, and has 0.5 mm.*--width '12V=(\d\.\d)'", out)
    check('  another width asked for is taken, and told as too thin, with the one to ask for', not code and 'as wide as' not in out and wide and 1 < float(wide[1]) <= float(wide[2]) < 3, out)
    with open(file, 'w') as f:
        f.write('[path.VM]\nway = ["VM"]\nsource = "U1"\nloads = { U2 = 7 }\n')
    code, out, *_ = board.route('VM')
    check('  one that so wide a track does not reach the pads of is not widened, only told', not code and 'as wide as' not in out and 'TOO THIN FOR ITS CURRENT: VM' in out, out)
    with open(file, 'a') as f:
        f.write('[path.gone]\nway = ["5V"]\nsource = "U1"\nloads = { U9 = 2 }\n')
    code, out, *_ = board.route('S')
    check('  a name that the board has not is told', not code and 'does not fit the board any more: gone: ' in out and 'U9' in out, out)
    with open(file, 'w') as f:
        f.write('[path.12V\n')
    code, out, *_ = board.route('S')
    check('  a file that can not be read is told, and the plan is made', not code and re.search("NOT LOOKED AT: .*currents.power.toml", out), out)
    board.kc('stop', '--discard')


def balls():
    """A chip with its pads in a grid so narrow that the via of the net class fits nowhere between them"""
    def chip(name, pitch):
        grid = {f'N{k}{j}': [(20 + pitch * k, 20 + pitch * j)] for k in range(6) for j in range(6)}
        grid['N22'].append((50, 40))
        board = Small(name, grid, [], chip=tuple(grid))
        board.kc('start', '--convert')
        return board
    board = chip('balls', 1.55)
    code, out, plan, _ = board.route('N22')
    check('a via that fits nowhere between the balls: said, with the size that would', not code and plan and plan['open'] and 'NO VIA FITS BETWEEN THE PADS OF U1, 1.55 mm apart and 1 wide: 1 of its lines ask for one of 0.6 mm, and 0.38 is the most with 0.2 mm' in out, out)
    board.kc('stop', '--discard')
    board = chip('balls2', 1.9)
    code, out, plan, _ = board.route('N22')
    check('  where it fits nothing is said, and the line is laid', not code and plan and not plan['open'] and 'NO VIA FITS' not in out, out)
    board.kc('stop', '--discard')


def servers():
    return subprocess.run(['pgrep', '-f', f'api-server --socket {PLANS}'], capture_output=True, text=True).stdout.split()


def bundles():
    """Seven lines of a bus between two chips of a demo, which are laid already"""
    bus = Project('interf_u')
    bus.kc('start', '--convert')
    bus.py(UNROUTE, *(f'/D{k}' for k in range(1, 8)))
    for what, why in ((('/D1',), 'two nets or more'), (('/D[1-4]', '/D[3-7]'), 'in two of them'), (('/D?', '--may-move', '/MA*'), 'goes with none of')):
        code, out = bus.kc('route', '--bundle', *what)
        check(f'--bundle {" ".join(what)}: refused', code and why in out, out)
    code, out, plan, _ = bus.route('--bundle', '/D[1-7]')
    m = re.search(r'bundle /D\[1-7\], U1 to U9: 7 of 7 lines side by side on F.Cu, ([\d.]+) to ([\d.]+) mm, half of the way ([\d.]+) mm apart or more, ([\d.]+) at the least', out)
    check('--bundle: all on one layer without a via, and told how long and how far apart', not code and m and plan and not plan['open'] and ', 0 vias' in out, out)
    code, out, plan, _ = bus.route('/D[1-7]', '--bundle', '/D[1-7]', '--gap', '0')
    near = re.search(r'half of the way ([\d.]+) mm', out)
    check('  --gap 0: as near as they come', not code and near and m and float(near[1]) <= float(m[3]) and not plan['open'], out)
    code, out, plan, _ = bus.route('/D[1-7]', '--cost', 'via=0.1', '--cost', 'F.Cu=5', checked=False)
    check('lines in the same order that come with vias or stay open: --bundle is named', not code and ('7 lines from U1 to U9 stand in the same order at both ends' in out) == (', 0 vias' not in out or '0 open' not in out), out)
    bus.kc('stop', '--discard')


def behind_a_wall():
    """What is said of the lines that stay open, or go a long way round, when they have a part in common"""
    # Three lines of one chip and one of another part, all behind a wall
    chip = Small('chip', {**{f'N{k}': ((15, 20 + 2 * k), (45, 20 + 2 * k)) for k in range(3)}, 'M': ((20, 35), (40, 35))}, [(x, (30, 5.7), (30, 49.3), None) for x in ('F.Cu', 'B.Cu')], chip=('N0', 'N1', 'N2'))
    chip.kc('start', '--convert')
    code, out, plan, _ = chip.route('N*', 'M')
    check('the part that most open lines end at is named', plan and plan['open'] == 4 and 'U1 has 3 of the 4 open lines, 30 mm as the crow flies on average; it is on 3 of the 4 nets of this plan. If it can' in out, out)
    chip.kc('stop', '--discard')
    # The same three behind a wall with a way round its lower end, 6 mm from the pads or 20. Farther down the outermost of them now and then is a detour, which stays open without --far
    for low, told in (40, True), (27, False):
        long = Small('long%d' % low, {f'N{k}': ((27, 20 + 2 * k), (33, 20 + 2 * k)) for k in range(3)}, [(x, (30, 5.7), (30, low), None) for x in ('F.Cu', 'B.Cu')], chip=('N0', 'N1', 'N2'))
        long.kc('start', '--convert')
        code, out, plan, _ = long.route('N*')
        check(f'lines that go {"a long way round: the part they have in common is named" if told else "a little way round: nothing said"}', plan and not plan['open'] and
              (re.search(r'^U1 has 3 of the 3 lines that go a long way round, 6 mm as the crow flies on average and \d\d mm as laid; it is on 3 of the 3 nets', out, re.M) is not None) == told, out)
        long.kc('stop', '--discard')


def demos():
    pic = Project('pic_programmer')
    pic.kc('start')
    said = pic.py(NAMES)
    check('a net name with brackets in it is found as it stands; a plan folder that goes meanwhile is no error', said.split('\n') == ["[['/A/D[1]'], ['Net-(U1A--)'], ['/A/D1', '/A/D[1]']]", 'True'], said)
    files = pic.files()
    code, out, *_ = pic.route('--all')
    check('nothing open: says so, no plan', not code and 'nothing to lay' in out and pic.kc('route', '--plans')[1].strip() == 'no plans', out)
    code, out, plan, _ = pic.route('VCC', '--again')
    check('an older format: the preview works and says what the plan needs', not code and plan and 'read-only' in out and 'converting' in out, out)
    check('its files are as they were', pic.files() == files)

    pic.kc('start', '--convert')
    pic.kc('save')
    original, files = errors(pic.pro.replace('.kicad_pro', '.kicad_pcb')), pic.files()
    locked = pic.py(LOCK, 'VCC')
    pic.py(UNROUTE, '/CLOCK-RB6', '/DATA-RB7')
    state = pic.py(STATE)
    code, out, plan, d = pic.route('CLOCK-RB6', 'DATA-RB7')
    text = out
    check('sees edits that are not saved, and lays what is open', not code and plan['new'] and not plan['open'] and not plan['removed'], out)
    check('the open board and the files are as they were', pic.py(STATE) == state and pic.files() == files)
    found = errors(glob.glob(f'{d}/*.kicad_pcb')[0]) if d else None
    check('KiCad\'s command line finds no error more in the plan, and nothing open', found and not found[0] - original[0] and found[1] == original[1], f'{original}\n{found}')
    check('a picture', os.path.getsize(f'{d}/plan.png') > 10000)
    code, out = pic.kc('route', '--apply', os.path.basename(d))
    there = json.loads(pic.py('\nimport json; print(json.dumps([i.id.value for i in (*pcb.api.get_tracks(), *pcb.api.get_vias())]))'))
    check('--apply without a window: on the board', not code and 'as the plan said' in out and set(plan['new']) <= set(there), out)
    others = set(json.loads(pic.py('\nimport json; print(json.dumps([i.net.name for i in (*pcb.api.get_tracks(), *pcb.api.get_vias()) if i.id.value in sys.argv[1:]]))',
                                   *plan['new']))) - {'/CLOCK-RB6', '/DATA-RB7'}
    told = re.search(r'^also new, .*', text, re.M)
    check('what is new in other nets is told', set(re.findall(r'(\S+) \(', told[0]) if told else []) == others, f'{others}\n{text}')
    pic.kc('save')
    found = errors(pic.pro.replace('.kicad_pro', '.kicad_pcb'))
    check('saved, KiCad\'s command line finds no error more on the board, and nothing open', not found[0] - original[0] and found[1] == original[1], f'{original}\n{found}')
    check('--apply a second time: refused', pic.kc('route', '--apply', os.path.basename(d))[0], '')
    pic.py(UNROUTE, '/CLOCK-RB6', '/DATA-RB7')
    pic.py(BY_API, '/CLOCK-RB6')
    code, out, plan, d = pic.route('CLOCK-RB6', '--again')
    ids = pic.py(VIAS_OF, '/CLOCK-RB6').split()
    check('a plan takes up a via that a client has made', not code and plan and ids and set(ids) <= set(plan['removed']), out)
    pic.py(TOUCHED, *ids, '0.1')
    code, out = pic.kc('route', '--apply', os.path.basename(d))
    check('  one that was moved since then: refused', code and 'nothing done' in out and 'position' in out, out)
    pic.py(TOUCHED, *ids, '-0.1')
    code, out = pic.kc('route', '--apply', os.path.basename(d))
    check('  as it was: --apply takes it', not code and 'as the plan said' in out, out)
    pic.py(UNROUTE, '/CLOCK-RB6', '/DATA-RB7')
    check('only this user can read plans', os.stat(PLANS).st_mode & 0o777 == 0o700 and os.stat(d).st_mode & 0o777 == 0o700)
    check('no KiCad of a plan is left', not servers())
    code, out, plan, _ = pic.route('VCC', '--again', '--width', 'VCC=0.9')
    check('--again takes up tracks but not the locked one', not code and plan['removed'] and locked not in plan['removed'], out)
    now, vias, was, old = map(int, re.search(r'0 open\. (\d+) mm, (\d+) vias[\s\S]*takes up \d+ tracks, (\d+) mm, and (\d+) vias', out).groups())
    check('  and says if that is longer than what was there', ('MORE THAN WAS THERE' in out) == (now - was >= 1 or vias > old) or abs(now - was) <= 1, out)
    code, out, plan, _ = pic.route('CLOCK-RB6', 'DATA-RB7', '--may-move', '*')
    check('--may-move: the locked net is not moved', not code and plan and locked not in plan['removed'] and re.search(r'could not be moved.*VCC', out), out)
    code, out, plan, _ = pic.route('CLOCK-RB6', '--width', 'CLOCK-RB6=0.01', '--width', 'DATA-RB7=0.5')  # the first is not forgotten
    check('a width that the rules forbid: nothing laid', code and 'do not allow' in out and not plan, out)
    code, out, plan, blank = pic.route('CLOCK-RB6', '--area', '10,10,11,11', '--inside')
    check('no room: nothing laid, nothing to put on the board', not code and plan and not plan['new'] and 'Nothing was laid' in out and '--apply' not in out, out)
    check('  and --apply refuses', 'laid nothing' in pic.kc('route', '--apply', os.path.basename(blank))[1])
    code, out, plan, _ = pic.route('NO_SUCH_NET')
    check('a net that is not there', code and 'no net' in out, out)

    before = set(glob.glob(f'{PLANS}/*/*/'))
    signal.signal(signal.SIGINT, signal.default_int_handler)  # what a script starts with & ignores it, and so would `kc`
    for how in (signal.SIGTERM, signal.SIGINT):
        run = subprocess.Popen([f'{ROOT}/skills/kicad/scripts/kc', '-p', pic.pro, 'route', '--all', '--again'], env=ENV, cwd=TMP, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        while not servers() and run.poll() is None:
            time.sleep(0.05)
        time.sleep(1)
        run.send_signal(how)
        run.wait()
        check(f'ended by {how.name}: no plan and no KiCad left', set(glob.glob(f'{PLANS}/*/*/')) == before and not servers(), str(set(glob.glob(f'{PLANS}/*/*/')) - before))
    os.utime(d, (0, 0))
    out = pic.kc('route', '--plans')[1]
    check('a plan past its time is gone, the others stay', not os.path.exists(d) and 'plan' in out, out)
    pic.kc('route', '--drop', 'all')
    check('--drop all', pic.kc('route', '--plans')[1].strip() == 'no plans')
    os.chmod(PLANS, 0o755)
    code, out = pic.kc('route', '--plans')
    check('refuses a directory that others can read', code and 'only you can read' in out, out)
    os.chmod(PLANS, 0o700)
    pic.kc('stop', '--discard')

    hub = Project('stickhub')
    hub.kc('start', '--convert')
    pair = hub.py("""
names = {n.name for n in pcb.api.get_nets()}
print(*next((n, n[:-1] + '-') for n in sorted(names) if n.endswith('+') and n[:-1] + '-' in names and pcb.routing(n)['length'] > 3))""").split()
    hub.py(UNROUTE, *pair)
    code, out, plan, _ = hub.route('--all')
    check('an open pair is named and left alone', not code and all(n in out for n in pair) and 'differential' in out and not plan, out)
    code, out, plan, _ = hub.route('U5D?', '--again')
    check('--again on a pair without --pairs: names it', not code and 'are whole' not in out and '/U5D+' in out and '--pairs' in out and not plan, out)
    code, out, plan, _ = hub.route('--all', '--single', *pair)
    check('--single lays it', not code and plan and plan['new'], out)
    if subprocess.run(['grep', '-rqs', 'RouteDiffPair', f'{os.environ["KICAD_AGENT_PREFIX"]}/python/kipy/proto/board'], check=False).returncode == 0:
        code, out, plan, _ = hub.route('--all', '--pairs')
        check('--pairs on a board that is full: laid, or told who is in the way', not code and plan and ('1 of 1 differential' in out or 'NO WAY FOUND' in out and 'not to be moved: tracks of' in out), out)
        hub.py(UNROUTE, '/U5D+', '/U5D-')  # one of the three that find a way between all the others
        code, out, plan, _ = hub.route('U5D?', '--pairs')
        check('--pairs lays it side by side', not code and plan and not plan['open'] and '1 of 1 differential pairs laid' in out, out)
        code, out, plan, _ = hub.route('LED[1-4]', '--again', '--match', 'LED[1-4]=1')
        check('--match: how many came to one length, and why the others did not', not code and plan and
              (m := re.search(r'(\d) of 4 nets of one length', out)) and out.count('NOT MATCHED') == 4 - int(m[1]), out)
    hub.kc('stop', '--discard')
    project = open(hub.pro).read()
    wide = json.loads(project)
    for c in wide['net_settings']['classes']:
        c.update(diff_pair_width=0.4, diff_pair_gap=1.5)
    with open(hub.pro, 'w') as f:
        json.dump(wide, f)
    hub.kc('start', '--convert')
    hub.py(UNROUTE, '/U5D+', '/U5D-')
    code, out, plan, _ = hub.route('U5D?', '--pairs', checked=False)
    check('--pairs with a pair wider than the pitch of its pads: says so', not code and 'WIDER than the pitch' in out and '1.90 from track to track' in out, out)
    hub.kc('stop', '--discard')
    with open(hub.pro, 'w') as f:
        f.write(project)
    with open(hub.pro.replace('.kicad_pro', '.kicad_dru'), 'w') as f:
        f.write("""(version 1)\n(rule none (condition "A.NetName == '/LED1'") (constraint disallow track))\n""")
    hub.kc('start')
    code, out, plan, d = hub.route('/LED1', '/LED2', '--again', checked=False)
    ids = hub.py('\nprint(*[t.id.value for t in (*pcb.api.get_tracks(), *pcb.api.get_vias()) if t.net.name == "/LED1"])').split()
    check('--again finds no new way: what was there stays', not code and ids and not set(ids) & set(plan['removed']) and 'left as they were: /LED1' in out and
          'a rule allows no tracks' in out and all(still <= was for was, still in plan['nets'].values()), out)
    code, out, plan, d = hub.route('/LED2', '--again', checked=False)
    plan['nets']['/LED2'] = [0, 1]
    json.dump(plan, open(f'{d}/plan.json', 'w'))
    code, out = hub.kc('route', '--apply', os.path.basename(d))
    check('--apply of a plan that opens what is joined: refused, names it', code and 'nothing done' in out and '/LED2 (1)' in out and '--anyway' in out, out)
    code, out = hub.kc('route', '--apply', os.path.basename(d), '--anyway')
    check('  with --anyway: on the board', 'is on the board' in out, out)
    code, out, plan, _ = hub.route('/LED3', '/LED4', '--again', '--pairs', checked=False)
    check('--pairs on what is no pair by its names: says so', not code and plan and 'no pairs by their names' in out, out)
    hub.kc('stop', '--discard')

    air = Project('openair-max', 'One-Air-Max')
    air.kc('start', '--convert')
    net = air.py("""
import collections
zones = {z.net.name for z in pcb.api.get_zones() if z.net}
print(max((t.length(), t.net.name) for t in pcb.api.get_tracks() if t.net.name not in zones and not t.net.name.endswith(('+', '-', 'P', 'N')))[1])""")
    air.py(UNROUTE, net)
    code, out, plan, _ = air.route(net)
    check('planes: no tracks there, and says so', not code and plan and re.search(r'no tracks on In1\.Cu \(declared a power plane\), In2\.Cu', out) and 'LEFT ALONE' not in out and not re.search(r'by layer:.*In\d', out), out)
    code, out, plan, _ = air.route(net, '--planes', 'none', '--cost', 'F.Cu=9', 'B.Cu=9')
    check('--planes none allows them', not code and plan and re.search(r'by layer:.*In\d', out), out)
    air.kc('stop', '--discard')

    fire = Project('kit-dev-coldfire-xilinx_5213')
    fire.kc('start', '--convert')
    net = '/CLKIN{slash}EXTAL'
    code, out, plan, _ = fire.route(net, '--again', '--width', f'{net}=0.524')
    check('--width: says where it is narrower, near a pad', not code and plan and (told := re.search(r'NARROWER.* 0\.262 mm for ([\d.]+) of ([\d.]+) mm', out)) and
          float(told[1]) < 5 < float(told[2]), out)
    fire.kc('stop', '--discard')

    dense = Dense()
    dense.kc('start', '--convert')
    code, out, plan, _ = dense.route('D1', 'D2', checked=False)
    check('a BGA that the usual grid fits: nothing is said of it', not code and plan and 'the grid is' not in out and 'places for a via' not in out, out)
    for angle, told in (45, 'laid through U1: it has 225 of the 225 places for a via'), (30, 'on the grid, as it is turned by 30 degrees'):
        dense.py(f"\nwith pcb.edit('Turn it') as e: e.move('U1', angle={angle})")
        dense.errors = errors(dense.pro.replace('.kicad_pro', '.kicad_pcb'))[0]
        code, out, plan, _ = dense.route('D?', 'D1?', checked=angle == 45)
        check(f'turned by {angle} degrees: a grid that goes between its pads, or that there is none', not code and plan and told in out, out)
        check('  and what is laid on it breaks no rule', plan and not plan['errors'], out)
    dense.kc('stop', '--discard')

    # Lines to a BGA in a random order, which may exchange their balls; four of the resistors in them stand beside the board
    any_order = Dense('--shuffle')
    any_order.kc('start', '--convert')
    any_order.py("\nwith pcb.edit('Aside') as e:\n    for k in range(4): e.move(f'RD{k}', to=(230 + 3 * k, 60))")
    lines = 'D*', 'CLK*', 'MCLK*'
    for what, why in (('U9',), "no part 'U9'"), (('U1:GND',), 'none of the nets to lay'), (('U1:D1=T99',), 'no pad T99'), (('U1:D1,D2=T1',), '2 nets for 1 pads'), (('U1:D1=G7',), 'not to be exchanged'), \
            (('U1:D*', '--series', 'C1'), 'not between'), (('U1:D*', '--again'), 'goes with none of'):
        code, out = any_order.kc('route', *lines, '--swap', *what)
        check(f'--swap {" ".join(what)}: refused', code and why in out, out)
    # Two ground balls have their via already, D17 a piece of track
    any_order.py('''
from kicad_agent.route import lattice
_, index, *_ = lattice(pcb.part('U1'))
corners = [(p, index[i + 1, j + 1]) for (i, j), p in index.items() if p.net == 'GND' and all((q := index.get((i + a, j + b))) and q.net in ('GND', '1V2', '3V3') for a in (0, 1) for b in (0, 1))]
d17 = next(p for p in index.values() if p.net == 'D17')
with pcb.edit('Begun') as e:
    for p, q in corners[:1] + corners[-1:]:
        middle = tuple((a + b) / 2 for a, b in zip(p.at, q.at))
        e.via(middle, net='GND')
        e.track(str(p), middle)
    e.track(str(d17), (d17.at[0], d17.at[1] + 0.3))''')
    code, out = any_order.kc('route', *lines, '--swap', 'U1:D*')
    check('--swap: a line with a piece of track at its ball is named', code and 'tracks lie at U1.' in out and '(D17)' in out, out)
    code, out, plan, d = any_order.route(*lines, '--seconds', '40', '--swap', 'U1:D*', '--fix', 'D29', 'D17', '--series', 'RD?')
    listed = {r['pad']: r['net'] for r in csv.DictReader(open(f'{d}/swap.csv'))} if d else {}
    check('--swap: every line, each on a pad of its own, and no error', not code and plan and not plan['open'] and not plan['errors'] and set(listed.values()) >= {f'D{k}' for k in range(29) if k != 17} and len(set(listed.values())) == len(listed), out)
    check('  --fix: that net has its pad still', listed.get(k29 := any_order.py('\nprint(next(p.number for p in pcb.part("U1").pads if p.net == "D29"))').split()[-1], 'D29') == 'D29', (k29, listed))
    supplies = re.search(r'U1, vias for .*: (\d+) pads have one each(?:, (\d+) pairs)?', out)
    check('  each supply ball that had no via has one, or shares it with a neighbour', supplies and int(supplies[1]) + 2 * int(supplies[2] or 0) == 98 and 'NO PLACE' not in out, out)
    where = f"\nprint({{p.ref: p.at for p in pcb.parts() if p.ref in {[f'RD{k}' for k in range(4)]}}})"
    aside = any_order.py(where)
    code, out = any_order.kc('route', '--apply', os.path.basename(d or '0'))
    check('  --apply before the pads have these nets: refused, and why', code and 'have not the nets yet' in out and any_order.py(where) == aside, out)
    any_order.py(GIVE, 'U1', f'{d}/swap.csv')
    code, out = any_order.kc('route', '--apply', os.path.basename(d or '0'))
    check('  then it goes on the board as planned, the resistors too', not code and 'as the plan said' in out and any_order.py(where) != aside, out)
    any_order.kc('stop', '--discard')
    fenced = Fenced()
    fenced.kc('start', '--convert')
    numbers = fenced.py(MANY_AT_ONCE)
    check('sixteen plans begun in the same moment: a number for each', sorted(map(int, numbers.split())) == list(range(1, 17)), numbers)
    code, out, plan, _ = fenced.route('A', 'B', '--may-move', 'OLD', '--planes', 'B.Cu')
    check('--may-move: a line that is in the way goes another way', not code and plan and not plan['open'] and plan['removed'], out)
    out, plan = fenced.torn('--planes', 'B.Cu')
    check('if the new way tears one that was whole: it stays, and only what would have cost it goes back, told by name', plan and not plan['removed'] and plan['nets']['A'] == [1, 1] and plan['nets']['B'] == [1, 0]
          and not plan['nets'].get('OLD', [0, 0])[1] and 'it would have cost OLD a line that is joined now' in out, out)
    times = re.search(r'asked for all tracks (\d+) times', out)
    check('  KiCad is asked for the tracks some times, not once for each of them', times and int(times[1]) < 60, out)
    out, plan = fenced.torn()
    check('  what went back is tried once more in the room that is left', plan and not plan['open'] and not plan['removed'] and not plan['errors'], out)
    code, out, plan, _ = fenced.route('C', '--planes', 'B.Cu')
    check('a line of 2 mm that would go more than 50 is left open and told', not code and plan and plan['nets']['C'] == [1, 1] and not plan['new'] and re.search(r'a detour: 5\d mm with 0 vias for 2.0 mm', out), out)
    code, out, plan, _ = fenced.route('C', '--planes', 'B.Cu', '--far')
    check('  --far lays it', not code and plan and not plan['open'] and plan['new'], out)
    fenced.kc('stop', '--discard')

    over = Small('over', dict(D5=((12, 20), (26, 20)), D7=((30, 12), (30, 28))), [('In2.Cu', (10, 20), (50, 20), 'D6')], 2, 'B.Cu')
    over.kc('start', '--convert')
    code, out, plan, _ = over.route('D5', 'D7', '--planes', 'F.Cu,In1.Cu,In2.Cu', '--cost', 'via=9')
    told = re.search(r'1 pairs of lines run over one another .*: D5 on B.Cu (\d+)[\d.]* mm over D6 on In2.Cu', out)
    check('a new line along another one on the next copper layer is told, one across it is not', not code and plan and told and int(told[1]) >= 3 and "D7 on" not in out, out)
    over.kc('stop', '--discard')

    # Ten plans one after the other, all with V, whose thin track lies in a lane too narrow for its 0.8 mm, and which always has a pad that is shut in
    ring = [((47, 37), (53, 37)), ((53, 37), (53, 43)), ((53, 43), (47, 43)), ((47, 43), (47, 37))]
    ten = Small('ten', {'V': ((30, 20), (50, 40)), **{f'N{k}': ((10 + 3 * k, 30), (10 + 3 * k, 34)) for k in range(10)}},
                [*((x, *ends, None) for x in ('F.Cu', 'B.Cu') for ends in (*ring, ((10, 19.4), (16, 19.4)), ((10, 20.6), (16, 20.6)))), ('F.Cu', (11.03, 20.02), (14, 20), 'V')])
    ten.kc('start', '--convert')
    alike, open_ = [], []
    for k in range(10):
        code, out, plan, d = ten.route('V', f'N{k}', '--width', 'V=0.8', '--seconds', '3', checked=k == 9)
        assert d, out
        ten.kc('route', '--apply', os.path.basename(d))
        alike.append(int(ten.py(ALIKE)))
        open_.append(plan['open'])
    check('ten plans one after the other: no piece lies there twice', alike == [0] * 10 and open_ == [1] * 10, f'{alike} {open_}\n{out}')
    code, out, plan, d = ten.route('N1', 'N2', '--again', '--may-move', 'N3', '--seconds', '3')
    ten.kc('route', '--apply', os.path.basename(d))
    check('  nor after --again and --may-move', ten.py(ALIKE) == '0', out)
    told = ten.py(TWICE)
    check('an edit lays no track that is there already, and says so', ten.py(ALIKE) == '0' and '1 of the new tracks and vias lie there already' in told, told)
    told = ten.py(DOUBLED)
    check('e.remove_double: takes what lies in others, and joins the same as before', ten.py(ALIKE) == '0' and '- 4 tracks and vias that lie in others' in told and told.endswith('True True'), told)
    ten.kc('stop', '--discard')

    # Three layers have a wall between the two pads, the fourth is a plane, though its type is `signal` as KiCad makes them
    plane = Small('plane', dict(A=((20, 20), (40, 20))), [(x, (30, 5.7), (30, 49.3), None) for x in ('F.Cu', 'In1.Cu', 'B.Cu')], 2, planes={'In2.Cu': 'GND'})
    plane.kc('start', '--convert')
    code, out, plan, _ = plane.route('A')
    check('no track goes into a plane by itself, whatever its type; told that lines stay open for it', not code and plan and plan['open'] == 1 and not plan['new'] and
          'no tracks on In2.Cu (a plane of GND): LEFT ALONE, THOUGH 1 LINE STAYS OPEN. --cost In2.Cu=3 opens' in out, out)
    for named in ('--cost', 'In2.Cu=3'), ('--planes', 'none'), ('--planes', 'In1.Cu'):
        code, out, plan, _ = plane.route('A', *named)
        check(f'  {" ".join(named)}: it does', not code and plan and not plan['open'] and re.search(r'In2.Cu \d+ mm', out) and 'LEFT ALONE' not in out, out)
        check('    and the answer says what it cuts, if that is not just a millimetre', re.search(r'In2.Cu [1-4] mm', out) or re.search(r'CUTS INTO THE PLANE of GND on In2.Cu: \d+ mm of tracks lie in it; the longest slot is \d+ mm across, x \d+..\d+, y \d+..\d+, of A; the plane stays in one piece', out), out)
    plane.kc('stop', '--discard')
    # Both halves of a plane hang on a neck 0.4 mm wide, and the only way for A leads through it
    neck = Small('neck', dict(A=((37, 15), (27, 40))), [*((x, (5.7, y), (59.3, y), None) for x in ('F.Cu', 'In1.Cu', 'B.Cu') for y in (22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32)), *((x, (32, a), (32, b), None) for x in ('F.Cu', 'In1.Cu', 'B.Cu') for a, b in ((5.7, 22), (32, 49.3))),
                 ('In2.Cu', (31.5, 5.7), (31.5, 30), None), ('In2.Cu', (32.5, 24), (32.5, 49.3), None)],
                 2, planes={'In2.Cu': 'GND'})
    neck.kc('start', '--convert')
    code, out, plan, _ = neck.route('A', '--cost', 'In2.Cu=3')
    check('a plane that a track cuts through: told, and into how many pieces', plan and not plan['open'] and 'the plane falls into 2 pieces, 1 before' in out, out)
    neck.kc('stop', '--discard')
    # With 5 m of tracks of another net on 25 cm2 the same layer is a signal layer with a pour
    pour = Small('pour', dict(A=((20, 20), (40, 20))), [*((x, (30, 5.7), (30, 49.3), None) for x in ('F.Cu', 'In1.Cu', 'B.Cu')), *(('In2.Cu', (7, 8 + k), (58, 8 + k), f'N{k % 5}') for k in range(0, 40, 2) if not 16 < 8 + k < 24)],
                 2, planes={'In2.Cu': 'GND'})
    pour.kc('start', '--convert')
    code, out, plan, _ = pour.route('A')
    check('a signal layer with a pour is used, and it is said what it is taken for', not code and plan and not plan['open'] and re.search(r'In2.Cu \(has 8\d\d mm of tracks of 5 nets in its GND and is taken for a signal layer; '
          r'if it is a plane: --planes In2.Cu\): [1-9]\d* mm went there', out), out)
    pour.kc('stop', '--discard')
    # Two zones of a net: the one beside the pads must not join them, the one on another layer joins only the pad with a hole
    ring = Small('ring', dict(GND=((20, 20), (40, 20))), [], 2, planes={'F.Cu': 'GND', 'In1.Cu': 'GND'})
    with open(ring.pro.replace('.kicad_pro', '.kicad_pcb')) as f:
        text = f.read().replace('(size 1 1) (layers', '(size 1 1) (zone_connect 0) (layers')
    text = text.rstrip()[:-1] + '(footprint "x:T" (layer "F.Cu") (at 30 35) (attr through_hole) (pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.8) (layers "*.Cu" "*.Mask") (net 1 "GND"))))'
    with open(ring.pro.replace('.kicad_pro', '.kicad_pcb'), 'w') as f:
        f.write(text)
    ring.kc('start', '--convert')
    code, out, plan, _ = ring.route('GND')
    check('pads that their zone must not join get a track to it', not code and plan and not plan['open'] and plan['new'] and 'does not take it for joined' not in out, out)
    ring.kc('stop', '--discard')
    # Pairs by other customs than KiCad's; the pads of SEL_H and SEL_L do not lie side by side
    nets = 'SEL_H', 'USB0_DP', 'USB0_DM', 'CAN_H', 'CAN_L', 'SEL_L', 'OK_P', 'OK_N'
    custom = Small('custom', {n: ((15, 12 + 3 * k), (45, 12 + 3 * k)) for k, n in enumerate(nets)}, [], chip=nets)
    custom.kc('start', '--convert')
    code, out, plan, _ = custom.route(*nets, '--pairs')
    check('names that look like a pair to people, but not to KiCad: told, with what renames them', not code and re.findall(r'^(\S+) and (\S+) look like .*: `(.*?)`', out, re.M) ==
          [('CAN_H', 'CAN_L', 'kc rename CAN_H CAN_P && kc rename CAN_L CAN_N'), ('USB0_DP', 'USB0_DM', 'kc rename USB0_DM USB0_DN')], out)
    code, out, plan, _ = custom.route('SEL_*', 'USB0_DP', '--single', 'USB0_DP')
    check('  not of nets that --single names', not code and 'look like' not in out, out)
    custom.kc('stop', '--discard')
    nets = 'RX0_P', 'RX0_N', 'RX1_P', 'RX1_N'
    lanes = Small('lanes', {n: ((15, 12 + 2 * k), (45, 12 + 2 * k)) for k, n in enumerate(nets)}, [], chip=nets, plug=nets)
    lanes.kc('start', '--convert')
    code, out, plan, _ = lanes.route('--bundle', 'RX*')
    check('--bundle takes nets that KiCad knows as pairs, as who names them wants it, and says so', not code and plan and not plan['open'] and 'laid as single lines of the bundle' in out, out)
    code, out, plan, _ = lanes.route('RX*', '--pairs', checked=False)
    check('  after --pairs no bundle of these is proposed', not code and '--bundle' not in out, out)
    lanes.kc('stop', '--discard')
    poured = Small('poured', {'S': ((15, 20), (45, 20)), '5V': ((15, 30), (45, 30)), 'GND': ((15, 35), (45, 35))}, [], planes={'F.Cu': '5V'})
    poured.kc('start', '--convert')
    code, out, plan, _ = poured.route('S', '--planes', 'none')
    check('a track across the copper of a supply: told, and what spares it', not code and re.search(r'CUTS FILLED COPPER OF SUPPLIES.*5V \d+ mm \(F\.Cu', out) and '--spare 5V' in out, out)
    code, out, plan, _ = poured.route('S', '--planes', 'none', '--spare', '5V')
    check('  --spare: laid on the other side, the copper whole', not code and plan and not plan['open'] and 'CUTS FILLED' not in out, out)
    code, out = poured.kc('route', 'S', '--spare', 'S')
    check('  --spare of a net without filled copper: refused', code and 'no filled copper' in out, out)
    poured.kc('stop', '--discard')
    around_ = Small('around', dict(A=((20, 20), (40, 20)), B=((20, 30), (40, 30))), [])
    around_.kc('start', '--convert')
    code, out, plan, _ = around_.route('A', 'B', '--keep-off', '28,15,32,25')
    check('--keep-off: nothing new in the box', plan and not plan['open'] and float(re.search(r' (\d+) mm \(straight 40', out)[1]) >= 42 and '0 errors' in out, out)
    code, out, plan, _ = around_.route('A', 'B', '--keep-off', '28,5,32,50:F.Cu')
    check('  on one layer: the other one is free', plan and not plan['open'] and re.search(r'B.Cu \d+ mm', out) and '4 vias' in out, out)
    code, out, plan, _ = around_.route('A', 'B', '--keep-off', '18,18,22,22')
    check('  a pad in it: its line is open, and told why', plan and plan['open'] == 1 and '1 of the open lines end in a --keep-off' in out, out)
    # What a plan has laid is known from what a hand has
    code, out, plan, d = around_.route('A', 'B', '--keep-off', '28,15,32,25')
    around_.kc('route', '--apply', os.path.basename(d))
    code, out, plan, _ = around_.route('A', '--again')
    check('--again on what a plan has laid says nothing of hands', plan and plan['removed'] and 'a hand has' not in out, out)
    check('the open board has got no area by --keep-off', around_.py('\nprint(len(pcb.api.get_zones()), len(pcb.api.get_tracks()) > 2)') == '0 True')
    around_.kc('stop', '--discard')
    hand = Small('hand', dict(A=((20, 20), (40, 20)), B=((20, 30), (40, 30))),
                 [('F.Cu', p, q, n) for n, y in (('A', 20), ('B', 30)) for p, q in (((20, y), (25, y + 5)), ((25, y + 5), (35, y + 6)), ((35, y + 6), (40, y)))])  # longer than need be, also from the box on
    hand.kc('start', '--convert')
    code, out, plan, _ = hand.route('A', 'B', '--again')
    check('--again on tracks laid by hand: how much of them it takes up, and how to spare them', plan and len(plan['removed']) == 6 and re.search(r'^50 mm and 0 vias of that no plan .* --leave', out, re.M), out)
    code, out, plan, _ = hand.route('A', 'B', '--again', '--leave', 'B')
    check('  --leave with a net: not that one', plan and len(plan['removed']) == 3 and re.search('takes up 3 tracks.* of A$', out, re.M), out)
    code, out, plan, _ = hand.route('A', 'B', '--again', '--leave', '18,18,24,36')
    check('  --leave with a box: not what reaches into it, and all is joined', plan and len(plan['removed']) == 4 and not plan['open'], out)
    hand.kc('stop', '--discard')

    walled = Walled()
    walled.kc('start', '--convert')
    code, out, plan, d = walled.route('VDD', 'CLK*', 'DATA*', '--seconds', '25')
    check('new lines that would close in ground pads leave them room, and it is told', not code and plan and not plan['open'] and 'lines of GND, still open, keep room for their vias' in out, out)
    check('  how long that took is told', re.search(r'\d+ s to lay these lines, \d+ s more .*--no-keep-room', out), out)
    _, quick, *_ = walled.route('VDD', 'CLK*', 'DATA*', '--seconds', '25', '--no-keep-room', checked=False)
    check('  --no-keep-room: it is not looked at', 'keep room' not in quick and 'CLOSES IN' not in quick, quick)
    walled.kc('route', '--apply', os.path.basename(d))
    check('  nothing of the ground is in that plan', walled.py("\nprint(sum(x.net.name == 'GND' for x in (*pcb.api.get_tracks(), *pcb.api.get_vias())))") == '0')
    code, out, plan, d = walled.route('GND', '--seconds', '25')
    check('  and then all of the ground is joined', not code and plan and not plan['open'], out)
    walled.kc('stop', '--discard')


try:
    for part in chosen.part or (*SMALL, 'demos'):
        globals()[part]()
finally:
    for project in glob.glob(f'{TMP}/*/*.kicad_pro'):
        subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', project, 'stop', '--discard'], env=ENV, capture_output=True)
    shutil.rmtree(TMP)
print(f'{len(failed)} failed')
raise SystemExit(bool(failed))
