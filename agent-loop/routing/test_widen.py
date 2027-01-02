#!/usr/bin/env python3
"""`kc widen`, `kc exits` and `kc teardrops` on small boards made here, in KiCads without a window: what it promises. A minute. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_widen.py [--source KICAD_SOURCE_TREE] [--part lines]"""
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
PARTS = 'lines', 'left_alone', 'fills', 'rules', 'joints', 'demo', 'exits', 'teardrops', 'pads_stay'  # each on a board of its own
p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--source', default=f'{ROOT}/kicad', help="KiCad's source tree, for a demo")
p.add_argument('--part', choices=PARTS, action='append', help='only this; default: all, one after the other')
chosen = p.parse_args()
TMP = tempfile.mkdtemp(prefix='kw-')  # short: sockets are in there
ENV = dict(os.environ, TMPDIR=TMP, KICAD_CONFIG_HOME=f'{TMP}/config', XDG_DATA_HOME=f'{TMP}/data', XDG_CACHE_HOME=f'{TMP}/cache', PYTHONDONTWRITEBYTECODE='1')
os.makedirs(ENV['KICAD_CONFIG_HOME'])
failed = []

TRACKS = '''
import json
from kipy.board_types import ArcTrack
from kicad_agent.boardio import ratsnest
print(json.dumps([[(t.net.name, t.width / 1e6, *(v / 1e6 for p in (t.start, t.end) for v in (p.x, p.y))) for t in pcb.api.get_tracks() if not isinstance(t, ArcTrack)], len(ratsnest(pcb.api))]))'''
TEARDROPS = ' (teardrops (best_length_ratio 0.5) (max_length 1) (best_width_ratio 1) (max_width 2) (curved_edges no) (filter_ratio 0.9) (enabled yes) (allow_two_segments yes) (prefer_zone_connections yes))'
STATE = '''
import hashlib, re
print(hashlib.sha1(re.sub(r'\\n\\t\\(property .*', '', pcb.api.get_as_string()).encode()).hexdigest())'''


DROPS = '''
import collections, json
from kicad_agent import teardrops
spots = teardrops.spots_of(pcb)
teardrops.found_on(pcb.api, spots)
print(json.dumps({s.name: [len(s.drops), s.item.proto.teardrop.mode == 2, s.item.proto.teardrop.best_length_ratio] for s in spots.values()}))'''


def check(what, ok, more=''):
    print(f'{"ok  " if ok else "FAIL"}  {what}' + (f'\n{more}' if not ok else ''), flush=True)
    if not ok:
        failed.append(what)


class Board:
    """pads: {net: places}, 1 x 1 mm on the front, or (x, y, size), or (x, y, width, height); lines: {net: corners}, 0.2 mm wide on the front; more: items in KiCad's words, NET for `(net 3)`; classes: {name: (settings, nets)};
    rules: a .kicad_dru; drops: nets whose pads have teardrops; zones: [(net, layer)] over all of the board"""
    def __init__(self, name, pads, lines, more='', classes={}, rules='', zones=(), drops=()):
        self.dir, self.pro, self.pcb = f'{TMP}/{name}', f'{TMP}/{name}/{name}.kicad_pro', f'{TMP}/{name}/{name}.kicad_pcb'
        os.makedirs(self.dir)
        number = {n: k + 1 for k, n in enumerate(dict.fromkeys([*pads, *lines, *(n for n, _ in zones)]))}
        parts = [f'(footprint "x:P" (layer "F.Cu") (at {x} {y}) (property "Reference" "P{number[n]}{k}" (at 0 0) (layer "F.Fab")) (attr smd) '
                 f'(pad "1" smd rect (at 0 0) (size {s[0] if s else 1} {s[-1] if s else 1}) (layers "F.Cu" "F.Mask") (net {number[n]} "{n}"){TEARDROPS * (n in drops)}))' for n, at in pads.items() for k, (x, y, *s) in enumerate(at)]
        tracks = [f'(segment (start {a} {b}) (end {c} {d}) (width 0.2) (layer "F.Cu") (net {number[n]}))' for n, line in lines.items() for (a, b), (c, d) in zip(line, line[1:])]
        corners = [(2, 2), (58, 2), (58, 48), (2, 48)]
        edge = [f'(gr_line (start {a} {b}) (end {c} {d}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))' for (a, b), (c, d) in zip(corners, corners[1:] + corners[:1])]
        edge += [f'(zone (net {number[n]}) (net_name "{n}") (layer "{layer}") (hatch edge 0.5) (connect_pads (clearance 0.2)) (min_thickness 0.2) (fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3)) '
                 f'(polygon (pts {" ".join(f"(xy {x} {y})" for x, y in corners)})))' for n, layer in zones]
        more = re.sub(r'NET:(\w+)', lambda m: f'(net {number[m[1]]})', more)
        with open(self.pcb, 'w') as f:
            f.write('(kicad_pcb (version 20240108) (generator "test") (general (thickness 1.6)) (paper "A4") (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (38 "B.Mask" user) (39 "F.Mask" user) '
                    '(44 "Edge.Cuts" user) (48 "B.Fab" user) (49 "F.Fab" user)) (setup) (net 0 "") ' + '\n'.join([*(f'(net {i} "{n}")' for n, i in number.items()), *parts, *tracks, *edge, more]) + ')\n')
        usual = dict(clearance=0.2, track_width=0.2, via_diameter=0.6, via_drill=0.3)
        with open(self.pro, 'w') as f:
            json.dump({'net_settings': {'classes': [dict(usual, name='Default', priority=2147483647), *(dict(usual, name=n, priority=k, **s) for k, (n, (s, _)) in enumerate(classes.items()))],
                                        'netclass_patterns': [dict(netclass=n, pattern=x) for n, (_, nets) in classes.items() for x in nets], 'meta': {'version': 4}}, 'meta': {'filename': f'{name}.kicad_pro', 'version': 3}}, f)
        if rules:
            with open(f'{self.dir}/{name}.kicad_dru', 'w') as f:
                f.write('(version 1)\n' + rules)
        self.kc('start', '--convert')
        self.kc('save')
        self.errors = errors(self.pcb)
        self.was = json.loads(self.py(TRACKS))[0]

    def kc(self, *arguments, text=None):
        done = subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', self.pro, *arguments], input=text, capture_output=True, text=True, env=ENV, cwd=TMP)
        return done.returncode, done.stdout + done.stderr

    def py(self, code, *arguments):
        code, out = self.kc('py', '-', *arguments, text='import sys' + code)
        assert not code, out
        return out.strip()

    def widen(self, *arguments, command='widen'):
        """(what it told, the number of the plan). Checked by KiCad's command line too"""
        code, out = self.kc(command, *arguments)
        d = next(iter(re.findall(r'^(/\S+)/plan\.png$', out, re.M)), None)
        if d:
            new = errors(glob.glob(f'{d}/*.kicad_pcb')[0]) - self.errors
            check(f'KiCad\'s command line finds nothing new in: {command} {" ".join(arguments)}', not code and not new and '0 errors and 0 warnings' in out, f'{new}\n{out}')
        return out, d and os.path.basename(d)

    def applied(self, *arguments, command='widen'):
        """(what the plan told, {net: its tracks (width, x, y, x, y)}, open lines) with the plan on the board, which is taken back after that"""
        out, number = self.widen(*arguments, command=command)
        before = self.py(STATE)
        code, told = self.kc('route', '--apply', str(number))
        check('  --apply: as the plan said', not code and 'as the plan said' in told, told)
        tracks, left = json.loads(self.py(TRACKS))
        self.kc('stop', '--discard')  # without a window there is no undo: test_apply.py has that
        self.kc('start')
        assert self.py(STATE) == before
        return out, by_net(tracks), left


def by_net(tracks):
    out = collections.defaultdict(list)
    for n, *t in tracks:
        out[n].append(t)
    return collections.defaultdict(list, {n: sorted(ts) for n, ts in out.items()})


def errors(pcb):
    """By KiCad's command line, not by the API"""
    subprocess.run([f'{os.environ["KICAD_AGENT_PREFIX"]}/bin/kicad-cli', 'pcb', 'drc', '--format', 'json', '--severity-all', '--refill-zones', '-o', f'{TMP}/drc.json', pcb], env=ENV, check=True, capture_output=True)
    with open(f'{TMP}/drc.json') as f:
        report = json.load(f)
    return collections.Counter(v['type'] for v in report['violations']) + collections.Counter(unconnected=len(report['unconnected_items']))


def long(tracks, least):
    """mm of these tracks that are so wide at least"""
    return sum(((c - a) ** 2 + (d - b) ** 2) ** 0.5 for w, a, b, c, d in tracks if w >= least - 1e-6)


def lines():
    # Three lines side by side, as near as allowed; one alone that passes between pads of another net
    b = Board('lines', dict(A=[(8, 12), (52, 12)], B=[(8, 26), (52, 26)], C=[(8, 32), (52, 32)], E=[(8, 40), (52, 40)], F=[(30, 39.15), (30, 36)]),
              dict(A=[(8, 12), (16, 20), (44, 20), (52, 12)], B=[(8, 26), (13.6, 20.4), (46.4, 20.4), (52, 26)], C=[(8, 32), (19.2, 20.8), (40.8, 20.8), (52, 32)], E=[(8, 40), (52, 40)], F=[(30, 39.15), (30, 36)]))
    state = b.py(STATE)
    out, now, left = b.applied('--apart', '0')
    check('lines that lie side by side slide apart and get twice as wide', all(long(now[n], 0.4) > 0.95 * long(by_net(b.was)[n], 0) for n in 'ABC') and 'pieces of track slid aside' in out, f'{dict(now)}\n{out}')
    check('  all is joined, all angles are as they were', not left and all(min(abs(c - a), abs(d - b_), abs(abs(c - a) - abs(d - b_))) < 2e-6 for ts in now.values() for _, a, b_, c, d in ts), dict(now))
    check('  a narrow place holds back only itself', 35 < long(now['E'], 0.4) < 43.5 and 0.2 < long(now['E'], 0) - long(now['E'], 0.4) < 3, now['E'])
    check('the open board has not changed for a plan', b.py(STATE) == state)
    out, still, _ = b.applied('--no-move', '--apart', '0')
    check('--no-move: nothing slides, less gets wider', {n: round(long(t, 0), 3) for n, t in still.items()} == {n: round(long(t, 0), 3) for n, t in by_net(b.was).items()} and long(still['B'], 0.3) < 24 and '0 pieces of track slid' in out, out)
    out, now, _ = b.applied()
    runs = sorted((y, w) for n in 'ABC' for w, x, y, u, v in now[n] if y == v and abs(u - x) > 15)
    check('without a word 0.1 mm more than the rules ask stays free', len(runs) == 3 and all(d - (v + w) / 2 >= 0.3 - 1e-6 for (y, v), (z, w) in zip(runs, runs[1:]) for d in [z - y]), runs)
    out, now, _ = b.applied('A', 'E', '--width', 'A=0.25', 'E=0.3,0.6')
    check('--width: these widths and no others; nets that are not named stay', {w for w, *_ in now['A']} <= {0.2, 0.25} and {w for w, *_ in now['E']} <= {0.2, 0.3, 0.6} and long(now['E'], 0.6) > 30 and now['B'] == by_net(b.was)['B'], dict(now))
    out, now, _ = b.applied('--max', '0.3')
    check('--max', max(w for ts in now.values() for w, *_ in ts) == 0.3, dict(now))
    # The person has changed one of its tracks since
    out, number = b.widen('E')
    b.py('''
t = next(t for t in pcb.api.get_tracks() if t.net.name == 'E')
t.width = 220000
pcb.api.update_items([t])''')
    code, told = b.kc('widen', '--apply', number)
    check('--apply when a track of the plan is another now: refused, and which', code and 'nothing done' in told and 'Track at 8, 40 mm is another now (width: 0.2 mm -> 0.22 mm)' in told, told)
    b.kc('stop', '--discard')


def left_alone():
    wave = [(8, 40), (12, 40)] + [p for k in range(6) for p in ((12 + k, 37 if k % 2 == 0 else 40), (13 + k, 37 if k % 2 == 0 else 40))] + [(52, 40)]
    straight = {n: [(8, y), (52, y)] for n, y in (('X_P', 6), ('X_N', 6.4), ('RFIN', 10), ('Z', 14), ('W', 18), ('L', 22), ('D1', 26), ('LOCK', 30), ('GRP', 33), ('FREE', 45))}
    b = Board('left', dict({n: [(*q, 0.3 if n != 'FREE' else 1) for q in line] for n, line in straight.items()}, D0=[(8, 40, 0.3), (52, 40, 0.3)]), {**{n: line for n, line in straight.items() if n not in ('LOCK', 'GRP')}, 'D0': wave},
              '(segment (start 8 30) (end 52 30) (width 0.2) (layer "F.Cu") (locked yes) NET:LOCK) (segment (start 8 33) (end 52 33) (width 0.2) (layer "F.Cu") NET:GRP (uuid "11111111-1111-4111-8111-111111111111")) '
              '(group "g" (uuid "22222222-2222-4222-8222-222222222222") (members "11111111-1111-4111-8111-111111111111"))',
              {'50ohm': ({}, ['Z']), 'wide': (dict(track_width=0.3), ['Z', 'FREE'])}, '(rule "same" (constraint length (max 60mm)) (condition "A.NetName == \'L\'"))\n(rule "thin" (constraint track_width (max 0.2mm)) (condition "A.NetName == \'W\'"))')
    out, now, _ = b.applied()
    was = by_net(b.was)
    check('pairs, an antenna, a class for an impedance, a rule for a width, one for lengths, meanders, their like, locked and grouped tracks stay as they are', all(now[n] == was[n] for n in was if n != 'FREE'), dict(now))
    check('  another net gets wider', long(now['FREE'], 0.6) > 40, now['FREE'])
    for why in ('differential pairs: X_N X_P', 'an antenna\'s, by the name: RFIN', 'of class 50ohm, for an impedance: Z', 'greatest width: W', 'by rule same: L', 'meanders.*: D0 D1', 'locked or in a group: 88 mm of GRP LOCK'):
        check(f'  told: {why}', re.search(why, out), out)
    out, now, _ = b.applied('--also', 'RFIN', '50ohm', '--leave', 'FREE')
    check('--also takes in what would be left out, --leave leaves out more', all(long(now[n], 0.3) > 40 for n in ('RFIN', 'Z')) and now['FREE'] == was['FREE'] and now['X_P'] == was['X_P'], dict(now))
    b.kc('stop', '--discard')


def fills():
    # The fill of the ground gets to a pad through two lanes between the lines A and B alone, 0.65 mm wide, 0.6 of it needed: wider lines would shut them
    b = Board('fills', dict(GND=[(30, 25), (50, 10)], A=[(18, 45), (42, 45)], B=[(23, 45), (37, 45)]),
              dict(A=[(18, 45), (20, 43), (20, 18), (40, 18), (40, 43), (42, 45)], B=[(23, 45), (23, 41.15), (20.85, 39), (20.85, 34), (39.15, 34), (39.15, 39), (37, 41.15), (37, 45)]), zones=[('GND', 'F.Cu')])
    check('as made: the ground is whole', not b.errors['unconnected'], b.errors)
    out, now, left = b.applied('A', 'B', '--no-move')
    check('no pad loses the fill of its zone, and what went back for that is told', not left and 'WORSE' not in out and re.search('taken back: .*the fill of GND', out), out)
    check('  the rest gets wider all the same', long(now['A'] + now['B'], 0.25) > 15, dict(now))
    b.kc('stop', '--discard')


def rules():
    """More room between two classes, and in a rule area; both only in the custom rules"""
    ends = {n: [(8, y), (52, y)] for n, y in (('HV1', 10), ('S1', 11.1), ('S2', 11.6), ('Q1', 30), ('Q2', 30.7))}
    area = '(zone (net 0) (net_name "") (layer "F.Cu") (name "calm") (hatch edge 0.5) (keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour allowed) (footprints allowed)) (polygon (pts (xy 25 28) (xy 35 28) (xy 35 33) (xy 25 33))))'
    b = Board('rules', {n: [(x, y, 0.3) for x, y in line] for n, line in ends.items()}, ends, area, {'hv': ({}, ['HV*'])},
              """(rule "hv" (constraint clearance (min 0.9mm)) (condition "A.hasNetclass('hv') && !B.hasNetclass('hv')"))\n(rule "calm" (constraint clearance (min 0.35mm)) (condition "A.intersectsArea('calm')"))""")
    out, now, left = b.applied('--apart', '0')
    check('a rule between classes and one for an area are kept to', long(now['HV1'] + now['S1'], 0.25) == 0 and long(now['S2'], 0.3) > 30 and not left, f'{dict(now)}\n{out}')
    # KiCad takes a track that reaches into the area as in it all along
    check('  in the area no more than it allows, 0.4 would do outside', {0.3} <= {w for w, *_ in now['Q1'] + now['Q2']} <= {0.2, 0.25, 0.3}, dict(now))
    b.kc('stop', '--discard')


def joints():
    """A via in the middle of a track, a branch, a pad on the way, an arc, a teardrop: what is joined there stays joined"""
    b = Board('joints', dict(V=[(8, 8), (52, 8)], T=[(8, 19), (52, 19), (30, 28)], N=[(8, 34), (52, 34)], R=[(8, 42), (52, 42)], X=[(24, 13.65, 0.3), (36, 13.65, 0.3)], Y=[(24, 23.45, 0.3), (28, 23.45, 0.3)]),
              dict(V=[(8, 8), (13, 13), (47, 13), (52, 8)], T=[(8, 19), (13, 24), (47, 24), (52, 19)], X=[(24, 13.65), (36, 13.65)], Y=[(24, 23.45), (28, 23.45)], N=[(8, 34), (52, 34)], R=[(8, 42), (20, 42)]),
              '(via (at 30 13) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") NET:V) (segment (start 30 13) (end 30 10) (width 0.2) (layer "B.Cu") NET:V) (segment (start 30 24.05) (end 30 28) (width 0.2) (layer "F.Cu") NET:T) '
              '(arc (start 20 42) (mid 30 44) (end 40 42) (width 0.2) (layer "F.Cu") NET:R) (segment (start 40 42) (end 52 42) (width 0.2) (layer "F.Cu") NET:R)', drops=['N'])
    out, now, left = b.applied()
    check('what is joined in the middle of a track stays joined, and the track in its place', not left and {y for n in 'VT' for w, a, y, c, d in now[n] if y == d and abs(c - a) > 1} == {13, 24}, f'{dict(now)}\n{out}')
    check('  they get wider all the same', long(now['V'], 0.25) > 40 and long(now['T'], 0.4) > 40, dict(now))
    check('a track with teardrops gets wider, as KiCad draws them anew; arcs stay as they are', long(now['N'], 0.4) > 42 and 'mm of arcs' in out, f'{now["N"]}\n{out}')
    b.kc('stop', '--discard')


def demo():
    """A real board whose ground is cut off far from the tracks that did it"""
    b = object.__new__(Board)
    b.dir = f'{TMP}/demo'
    shutil.copytree(f'{chosen.source}/demos/openair-max', b.dir, ignore=shutil.ignore_patterns('*.kicad_sch', '*.step', '*.wrl', '*-backups'))
    b.pro, b.pcb = (f'{b.dir}/One-Air-Max.{x}' for x in ('kicad_pro', 'kicad_pcb'))
    b.errors = errors(b.pcb)
    b.kc('start', '--convert')
    out, _, left = b.applied()
    check('a real board: nothing open that was not, what went back is told', not left and 'WORSE' not in out and 'the fill of GND' in out, out)
    b.kc('stop', '--discard')


def exits():
    """Pads of 1.475 x 0.3 mm, 0.5 apart, in threes: the track of the middle one is as each case has it, those beside it leave to the right"""
    x, w, h = 10.038, 1.475, 0.3
    ways = {  # y of the pad: its line from the pad on, and where it ends
        'OUT': (6, [(x, 6), (10, 5.95), (9.9, 5.85), (9.1, 5.85), (9, 5.95), (4.6, 5.95)]),  # the router's grid: it sticks out over the edge
        'RUN': (10, [(x, 10), (10.2, 9.75), (8.4, 9.75), (4.6, 9.75)]),  # it runs in the gap
        'SHUT': (14, [(x, 14), (10.2, 13.75), (8.4, 13.75), (4.6, 13.75)]),  # the ends are shut by others
        'KEPT': (18, []),
        'FAT': (22, [(x, 22), (4.6, 22)]),
        'TEE': (26, [(x, 26), (10, 25.95), (9.9, 25.85), (6, 25.85), (4.6, 25.85)]),
        'LONE': (30, [(x, 30), (10, 29.95), (9.9, 29.85), (9.1, 29.85), (9, 29.95), (4.6, 29.95)]),  # nothing beside it
        'X_P': (34, [(x, 34), (10, 33.95), (9.9, 33.9), (4.6, 33.9)]), 'X_N': (34.5, [(x, 34.5), (10, 34.45), (9.9, 34.4), (4.6, 34.4)]),
        'Y_P': (38, [(x, 38), (10, 37.95), (9.9, 37.9), (4.6, 37.9)]), 'Y_N': (38.5, [(x, 38.5), (4.6, 38.5)]),
        'SPAN': (42, [(x, 42), (10.2, 41.75), (8.4, 41.75), (6, 41.75), (6, 44)])}
    pads = {n: [(x, y, w, h), *([(*line[-1], 0.25)] if line else [])] for n, (y, line) in ways.items()}
    pads['TEE'].append((6, 24, 0.3))
    for n, (y, _) in ways.items():
        beside = {'X_P': [-0.5, 1], 'Y_P': [-0.5, 1], 'X_N': [], 'Y_N': [], 'LONE': []}.get(n, [-0.5, 0.5])
        for k, dy in enumerate(beside):
            pads[f'{n}{k}Z'] = [(x, y + dy, w, h)]
    pads |= {'WALL1': [(8.9, 14, 0.3)], 'WALL2': [(11.2, 14, 0.3)]}
    segment = '(segment (start {} {}) (end {} {}) (width {}) (layer "F.Cu") {}NET:{})'
    more = [segment.format(x, 18, 10, 17.85, 0.2, '(locked yes) ', 'KEPT'), segment.format(10, 17.85, 4.6, 17.85, 0.2, '(locked yes) ', 'KEPT'), segment.format(x, 22, 4.6, 22, 0.5, '', 'FAT'),
            segment.format(6, 24, 6, 25.85, 0.2, '', 'TEE')]
    pads['KEPT'].append((4.6, 17.85, 0.25))
    b = Board('exits', pads, {n: line for n, (_, line) in ways.items() if line and n != 'FAT'}, ' '.join(more), {'fine': (dict(clearance=0.1), ['*'])}, '(rule "same" (constraint length (max 60mm)) (condition "A.NetName == \'SPAN\'"))')

    def over(now, n):
        """mm that tracks of a net stick out over the long edges of its pad, as long as they are beside it"""
        y, worst = ways[n][0], 0
        for wide, a, c, u, v in now[n]:
            for k in range(1001):
                p, q = a + (u - a) * k / 1000, c + (v - c) * k / 1000
                if abs(p - x) < w / 2 - 0.02 and abs(q - y) < 0.4:
                    worst = max(worst, abs(q - y) + wide / 2 - h / 2)
        return worst
    state, was = b.py(STATE), by_net(b.was)
    check('as made: tracks lie beside their pads', all(over(was, n) > 0.03 for n in ways if n not in ('Y_N',)), {n: over(was, n) for n in ways})
    out, now, left = b.applied(command='exits')
    check('exits: a track that sticks out over the edge of its pad, or runs beside it, leaves over the end', all(over(now, n) < 0.011 for n in ('OUT', 'RUN', 'TEE', 'FAT')), f'{ {n: over(now, n) for n in ways} }\n{out}')
    check('  nothing is open, what joins it on the way stays joined', not left, out)
    check('  the pad at its other end keeps its place', all(any(ways[n][1][-1] in ((a, c), (u, v)) for _, a, c, u, v in now[n]) for n in ('OUT', 'RUN', 'TEE', 'FAT')), dict(now))
    check('  no piece lies within a pad alone', not [t for n in ('OUT', 'RUN', 'TEE') for t in now[n] if all(abs(p - x) < w / 2 and abs(q - ways[n][0]) < h / 2 for p, q in (t[1:3], t[3:]))], dict(now))
    check('  a track wider than its pad is as narrow as that beside it, and as wide as it was after it', {t[0] for t in now['FAT']} == {0.3, 0.5} and long(now['FAT'], 0.5) > 4, now['FAT'])
    check('  a pad with nothing beside it, one that is shut in, a locked track stay as they are, the last two with a word why', all(now[n] == was[n] for n in ('LONE', 'SHUT', 'KEPT')) and
          re.search('left, .* in the way: .*SHUT', out) and re.search('locked.*: 1: ', out), out)
    grown = {n: long(now[n], 0) - long(was[n], 0) for n in ways}
    check('  a pair moves alike', over(now, 'X_P') < 0.011 and over(now, 'X_N') < 0.011 and abs(grown['X_P'] - grown['X_N']) < 0.03, f'{grown}\n{out}')
    check('  or not at all', now['Y_P'] == was['Y_P'] and now['Y_N'] == was['Y_N'] and 'alike: 1' in out, out)
    check('  a net of a rule for lengths keeps its length', abs(grown['SPAN']) < 0.051, f'{grown}\n{out}')
    out, now, _ = b.applied('OUT', 'FAT', 'LONE')
    check('widen: no wider than the pad beside its neighbour, wide beyond that', long(now['OUT'], 0.4) > 3 and over(now, 'OUT') <= over(was, 'OUT') + 1e-6 and over(now, 'FAT') <= over(was, 'FAT') + 1e-6, f'{now["OUT"]}\n{out}')
    check('the open board has not changed for a plan', b.py(STATE) == state)
    out, now, _ = b.applied('RUN', 'P1*', command='exits')
    check('with nets or parts named only these', over(now, 'RUN') < 0.011 and over(now, 'OUT') < 0.011 and now['TEE'] == was['TEE'], out)
    b.kc('stop', '--discard')


def teardrops():
    # K: a keep-out beside its track, S: its teardrop would take the third last spoke of GND's pad, BIG: a track nearly as wide as its pad
    balls = ' '.join(f'(pad "{k}" smd circle (at {k % 3 * 0.8} {k // 3 * 0.8}) (size 0.4 0.4) (layers "F.Cu" "F.Mask") (net 1 "BALL"))' for k in range(9))
    b = Board('drops', dict(BALL=[(48, 40, 0.5)], A=[(8, 8), (20, 8)], K=[(14, 12.9, 0.5)], GND=[(30, 30), (50, 30)], S=[(31.5, 20, 0.6)], W=[(29.2, 35, 0.3)], BIG=[(8, 40), (20, 40)], ANT1=[(8, 44), (20, 44)]),
              dict(A=[(8, 8), (20, 8)], K=[(8, 12.9), (14, 12.9)], S=[(31.5, 31.1), (31.5, 20)], W=[(29.2, 35), (29.2, 29.2), (30.35, 29.2)], ANT1=[(8, 44), (20, 44)], BALL=[(44, 40), (48, 40)]),
              '(via (at 8 12.9) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") NET:K) (via (at 31.5 31.1) (size 1.6) (drill 0.6) (layers "F.Cu" "B.Cu") NET:S) (segment (start 8 40) (end 20 40) (width 0.95) (layer "F.Cu") NET:BIG) '
              '(segment (start 50 30) (end 54 30) (width 0.3) (layer "F.Cu") NET:GND) (via (at 8 18) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") NET:A) '
              '(zone (net 0) (net_name "") (layer "F.Cu") (name "calm") (hatch edge 0.5) (keepout (tracks not_allowed) (vias allowed) (pads allowed) (copperpour allowed) (footprints allowed)) (polygon (pts (xy 8.35 12) (xy 9 12) (xy 9 12.78) (xy 8.35 12.78)))) '
              f'(footprint "x:BGA" (layer "F.Cu") (at 44 40) (property "Reference" "U1" (at 0 0) (layer "F.Fab")) (attr smd) {balls})', zones=[('GND', 'F.Cu')])
    was, state, errors_ = json.loads(b.py(DROPS)), b.py(STATE), b.errors
    check('as made: the pad has its spokes, nothing is in the keep-out, no teardrops', not errors_['starved_thermal'] and not errors_['items_not_allowed'] and not any(n for n, *_ in was.values()), errors_)
    ref = {n: f'P{k + 1}' for k, n in enumerate(('BALL', 'A', 'K', 'GND', 'S', 'W', 'BIG', 'ANT1'))}

    def planned(*arguments):
        """(what it told, {name: [teardrops, whether it has the setting, length]} with the plan on the board, what --apply told)"""
        out, n = b.widen(*arguments, command='teardrops')
        code, told = b.kc('teardrops', '--apply', str(n))
        check('  --apply: as the plan said', not code and 'as the plan said' in told and 'pads changed' in told, told)
        return out, json.loads(b.py(DROPS)), told

    def anew():
        b.kc('stop', '--discard')
        b.kc('start')
        assert b.py(STATE) == state
    out, now, told = planned()
    has = lambda n, k=0: now[f'{ref[n]}{k}.1']
    check('teardrops on pads, one at each track', has('A')[:2] == [1, True] and has('A', 1)[:2] == [1, True] and '0 vias and pads had teardrops before' in out, f'{now}\n{out}')
    check('  the via whose teardrop would reach into a keep-out stays without, and is named with why', now['via 8.00,12.90'] == was['via 8.00,12.90'] and re.search(r'left as they were.*(allowed_items|items_not_allowed): via 8.00,12.90 \(K\)', out), out)
    check('  so does the one that would take a spoke from the pad beside it', now['via 31.50,31.10'] == was['via 31.50,31.10'] and re.search(r'^2 left as they were.*starved_thermal: via 31.50,31.10 \(S\)', out, re.M), out)
    check('  the other ends of these tracks have theirs', has('K')[0] == has('S')[0] == 1, now)
    check('  who gets none is counted by why', has('BIG') == [0, True, 0.5] and re.search('no track at it: [1-9]', out) and re.search(r'nearly: 2\n', out) and re.search(r'its zone joins it: 1, P41.1', out), out)
    check('  an antenna and pads for solder balls are left out', not has('ANT1')[1] and not any(now[f'U1.{k}'][1] for k in range(9)) and 'antenna\'s by the name: ANT1' in out and '9 of U1' in out, out)
    code, out = b.kc('teardrops', '--apply', re.search(r'plan (\d+) ', told)[1])
    check('a second time: refused', code and 'nothing done' in out, out)
    out = b.kc('teardrops', 'A')[1]
    check('what has some keeps them: nothing to do', 'nothing to do' in out and 'had teardrops before' in out, out)
    out, now, _ = planned('A', '--size', '40,80', '--curved')
    check('--size is for those that have some, too', has('A')[2] == 0.4 and has('W')[2] == 0.5, now)
    under = 'A', '--again', '--keep-off', '12,0,16,60:F.Cu'  # A has to go to the back and up again
    check('`kc route` tells of new vias without teardrops on a board that has some', re.search('[1-9] of these vias have no teardrops', out := b.kc('route', *under)[1]), out)
    out, now, _ = planned('--off', '--leave', 'A')
    check('--off takes them off, --leave not those', [k for k, (n, *_) in now.items() if n] == [f'{ref["A"]}0.1', f'{ref["A"]}1.1'], now)
    out, now, _ = planned('--off')
    check('  all: no teardrop is left', not any(n or on for n, on, _ in now.values()), now)
    anew()
    check('  on one without it does not', ' 2 vias' in (out := b.kc('route', *under)[1]) and 'teardrops' not in out, out)
    area = '''
with pcb.edit('area') as e:
    e.zone(None, [sys.argv[3]], [(x, y) for x, y in zip(*[iter(map(float, sys.argv[1].split(',')))] * 2)], keepout='teardrops', name=sys.argv[2] or None)'''
    b.py(area, '6,6,10,6,10,10,6,10', '', 'F.Cu')
    b.py(area, '7,17,9,17,9,19,7,19', 'here', 'B.Cu')
    out, now, _ = planned()
    check('a rule area named `no teardrops` keeps them out, on its layers', has('A')[:2] == [0, False] and has('A', 1)[:2] == [1, True] and not now['via 8.00,18.00'][1] and
          '`no teardrops`: 1 vias, 1 SMD pads' in out and 'come off' not in out, f'{now}\n{out}')
    b.py(area, '19,7,21,7,21,9,19,9', '', 'B.Cu')
    check('  not on another layer', '`no teardrops`: 1 vias, 1 SMD pads\n' in (out := b.kc('teardrops')[1]), out)
    b.py(area, '20.4,7,21,7,21,9,20.4,9', 'No Teardrops!', 'F.Cu')
    out, now, _ = planned()
    check('  one drawn later takes them off what it touches', has('A', 1)[:2] == [0, False] and '1 of them had the setting, which comes off' in out and 'come off 1 SMD pads' in out, f'{now}\n{out}')
    anew()
    _, now, _ = planned('U1', 'ANT1', '8,12.9', '--leave', '20,44')
    check('parts, nets and places can be named, also what is left out by itself', [k for k, (_, on, _) in now.items() if on] == [f'{ref["ANT1"]}0.1', *(f'U1.{k}' for k in range(9))] or {k for k, (_, on, _) in now.items() if on} == {f'{ref["ANT1"]}0.1', *(f'U1.{k}' for k in range(9))}, now)
    anew()
    _, now, _ = planned('--area', '5,5,25,20', '--only', 'smd')
    check('--area and --only', {k for k, (_, on, _) in now.items() if on} == {f'{ref["A"]}0.1', f'{ref["A"]}1.1', f'{ref["K"]}0.1'}, now)
    anew()
    # The person has been at it since
    n = b.widen(command='teardrops')[1]
    b.py('''
fs = {f.reference_field.text.value: f for f in pcb.api.get_footprints()}
moved, other, gone = fs['P20'], fs['P60'], fs['P10']
moved.position = moved.position + type(moved.position).from_xy(0, 1000000)
net = other.definition.pads[0].net
net.name = 'GND'
other.definition.pads[0].net = net
pcb.api.update_items([moved, other])
pcb.api.remove_items([gone])''')
    code, out = b.kc('teardrops', '--apply', n)
    now = json.loads(b.py(DROPS))
    check('--apply on a board that has changed: what is gone or of another net is left out and named', not code and f'left out, gone: {ref["BALL"]}0.1' in out and f'of GND now: {ref["W"]}0.1' in out and has('A')[1] and not has('W')[1], out)
    check('  what the person moved stays there', b.py('\nprint([p.at for p in pcb.parts() if p.ref == "P20"])') == '[(8.0, 9.0)]', out)
    b.kc('stop', '--discard')


def pads_stay():
    """A real board, parts turned by all angles on both sides: but for teardrops its file says the same afterwards"""
    b = object.__new__(Board)
    b.dir = f'{TMP}/stay'
    shutil.copytree(f'{chosen.source}/demos/stickhub', b.dir, ignore=shutil.ignore_patterns('*.kicad_sch', '*.step', '*.wrl', '*-backups'))
    b.pro, b.pcb = (f'{b.dir}/StickHub.{x}' for x in ('kicad_pro', 'kicad_pcb'))
    b.kc('start', '--convert')
    b.kc('save')
    b.kc('refill')
    b.errors = errors(b.pcb)
    b.py('''
fs = pcb.api.get_footprints()
for k, f in enumerate(fs[::7]):
    f.orientation = type(f.orientation).from_degrees(f.orientation.degrees + 7.3 * (k + 1))
pcb.api.update_items(fs[::7])''')

    def bare():
        """The board's text without teardrops, their settings and fills"""
        b.py(f"\nopen({TMP + '/stay.txt'!r}, 'w').write(pcb.api.get_as_string())")
        stack = [[]]
        with open(f'{TMP}/stay.txt') as f:
            for t in re.findall(r'"(?:[^"\\\\]|\\\\.)*"|[()]|[^\s()]+', f.read()):
                if t == '(':
                    stack.append([])
                elif t != ')':
                    stack[-1].append(t)
                elif (x := stack.pop()) and x[0] not in ('teardrops', 'filled_polygon', 'filled_areas_thickness', 'zone_layer_connections') and not (x[0] == 'zone' and any(y[0] == 'attr' for y in x if type(y) is list)):
                    stack[-1].append(x)
        return stack[0][0]
    was = bare()
    turned = sum(float(y[1]) % 90 != 0 for x in was if x[0] == 'footprint' for t in x if t[0] == 'transform' for y in t if y[0] == 'rotate')
    sides_ = {next(y[1] for y in x if y[0] == 'layer') for x in was if x[0] == 'footprint'}
    check('as made: parts on both sides, many turned oddly', turned > 20 and len(sides_) == 2, f'{turned} {sides_}')
    out, n = b.kc('teardrops')[1], None
    code, told = b.kc('teardrops', '--apply', re.search(r'^plan (\d+):', out, re.M)[1])
    check('teardrops on a real board', not code and sum(n for n, *_ in json.loads(b.py(DROPS)).values()) > 100, f'{out}\n{told}')
    now = bare()
    check('  nothing else of its file is another: places, angles, shapes, nets of all pads', was == now, [(x[:3], y[:3]) for x, y in zip(was, now) if x != y][:5])
    b.kc('stop', '--discard')


try:
    for part in chosen.part or PARTS:
        globals()[part]()
finally:
    for project in glob.glob(f'{TMP}/*/*.kicad_pro'):
        subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', project, 'stop', '--discard'], env=ENV, capture_output=True)
    shutil.rmtree(TMP)
print(f'{len(failed)} failed')
raise SystemExit(bool(failed))
