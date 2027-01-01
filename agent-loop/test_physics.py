"""Known answers for skills/kicad-physics, in parts that run side by side:
  solver       the field solver against exact formulas (Cohn's striplines, Hammerstad-Jensen microstrip)
  board        the impedance check on synthetic boards whose answers are known
  drop         kp drop: strip, corner, disc, via against closed forms
  review-z     cases of an independent review of kp impedance, with its expected values (open-region FEM of its own)
  review-drop  likewise for kp drop (finite differences of its own, closed forms)
  use          what the command says to nonsense, to missing things, to doubtful input
  power-file   the reader of PROJECT.power.toml, what it says of names that no longer fit, first widths, the draft; without numpy
  power        kp power on an invented motor board: chains, return, cases, peaks, lone vias, diodes, against sums by hand
  calc         kp calc and kp drop --dt against worked examples, tables and measurements of others (references/calc.md)
  demo         both commands through kc on a copy of KiCad's cm5_minima (only with --demo, or --part demo)

    skills/kicad-physics/.venv/bin/python agent-loop/test_physics.py [--demo] [--part NAME] [--jobs N]
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

import numpy as np
from scipy.special import ellipk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, 'skills', 'kicad-physics')
sys.path.insert(0, os.path.join(SKILL, 'scripts'))
from kicad_physics import board as kboard, calc as kcalc, drop, field2d as f2, impedance, power, powerfile, report, sums, supplies  # noqa: E402

failed = []
JOBS = int(os.environ.get('KP_JOBS', 2))
ONLY = None      # one case of a part: --part NAME:K


def check(name, ok, detail):
    print(f"{'ok  ' if ok else 'FAIL'} {name}: {detail}", flush=True)
    if not ok:
        failed.append(name)


def cohn(w, s, b, er):
    """Zero-thickness strips centred between planes b apart (Cohn 1954/55, conformal mapping, exact): Z single, or Zeven, Zodd"""
    K = lambda k: ellipk(k * k) / ellipk(1 - k * k)
    if s is None:
        return 30 * np.pi / np.sqrt(er) * K(1 / np.cosh(np.pi * w / (2 * b)))
    a, c = np.tanh(np.pi * w / (2 * b)), np.pi * (w + s) / (2 * b)
    return 30 * np.pi / np.sqrt(er) / K(a * np.tanh(c)), 30 * np.pi / np.sqrt(er) / K(a / np.tanh(c))


def stripline(w, s, b=1.0, er=4.0):
    xs = [(-w / 2, w / 2)] if s is None else [(-s / 2 - w, -s / 2), (s / 2, s / 2 + w)]
    return f2.Section(10, b, [(-5, 5, 0, b, er)], [(x0, x1, b / 2, b / 2) for x0, x1 in xs])


def solver():
    for w in (0.2, 1.0):
        v = f2.value([f2.z_single(c, c0) for c, c0 in f2.levels(stripline(w, None), 3, 0.01)])
        exact = cohn(w, None, 1.0, 4.0)
        check(f'stripline w {w}', abs(v.v - exact) / exact < 0.004 and abs(v.v - exact) <= v.err,
              f'{v.v:.3f} Ω, exact {exact:.3f}: {100 * (v.v - exact) / exact:+.3f} %, its own estimate ±{v.err:.3f}')
    for w, s in ((0.3, 0.2), (0.2, 1.0)):
        ms = f2.levels(stripline(w, s), 3, 0.01)
        ze, zo = cohn(w, s, 1.0, 4.0)
        v = f2.value([f2.z_diff(c, c0) for c, c0 in ms])
        check(f'coupled stripline {w}/{s}', abs(v.v - 2 * zo) / (2 * zo) < 0.004 and abs(v.v - 2 * zo) <= v.err,
              f'Zdiff {v.v:.3f} Ω, exact {2 * zo:.3f}: {100 * (v.v - 2 * zo) / (2 * zo):+.3f} %, its own estimate ±{v.err:.3f}')
        kb = f2.value([f2.crosstalk(c, c0, [1], 0)[0] for c, c0 in ms])
        kf = max(abs(f2.crosstalk(c, c0, [1], 0)[1]) for c, c0 in ms)
        exact = (ze - zo) / (2 * (ze + zo))
        check(f'crosstalk {w}/{s}', abs(kb.v - exact) / exact < 0.01 and kf < 0.005,
              f'near-end {kb.v:.5f}, exact {exact:.5f}: {100 * (kb.v - exact) / exact:+.2f} %; far-end {kf:.1e} ps/mm, exact 0 (a microstrip pair has some 0.3)')
    # microstrip with thickness: Hammerstad & Jensen 1980, which claims 0.2 % for this range
    w, h, t, er = 0.18, 0.0994, 0.035, 4.45
    u, th = w / h, t / h
    z01 = lambda u: 60 * np.log((6 + (2 * np.pi - 6) * np.exp(-(30.666 / u) ** 0.7528)) / u + np.sqrt(1 + (2 / u) ** 2))
    a = 1 + np.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + np.log(1 + (u / 18.1) ** 3) / 18.7
    du1 = th / np.pi * np.log(1 + 4 * np.e / (th / np.tanh(np.sqrt(6.517 * u)) ** 2))
    ur = u + 0.5 * (1 + 1 / np.cosh(np.sqrt(er - 1))) * du1
    a = 1 + np.log((ur ** 4 + (ur / 52) ** 2) / (ur ** 4 + 0.432)) / 49 + np.log(1 + (ur / 18.1) ** 3) / 18.7
    ee = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / ur) ** (-a * 0.564 * ((er - 0.9) / (er + 3)) ** 0.053)
    hj = z01(ur) / np.sqrt(ee)
    sec = f2.Section(3.0, h + t + 2.0, [(-1.5, 1.5, 0, h, er)], [(-w / 2, w / 2, h, h + t)])
    v = f2.value([f2.z_single(c, c0) for c, c0 in f2.levels(sec, 3)])
    check('microstrip 0.18 on 0.0994 mm, 35 µm', abs(v.v - hj) / hj < 0.006,
          f'{v.v:.2f} Ω ±{v.err:.2f}, Hammerstad-Jensen {hj:.2f}: {100 * (v.v - hj) / hj:+.2f} %')


# ---- synthetic boards, in dump.py's format: a pair on F.Cu of a 4-layer board ----
W, S, H, T, ER, MT, MER = 0.13, 0.25, 0.0994, 0.035, 4.45, 0.01, 3.3


def board(pour=False, slot=False, change=None, width_rule=None):
    rect = lambda x0, y0, x1, y1: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    st = [{'kind': 'mask', 'layer': 'F.Mask', 't': MT, 'er': MER}, {'kind': 'copper', 'layer': 'F.Cu', 't': T},
          {'kind': 'dielectric', 't': H, 'sub': [{'t': H, 'er': ER, 'tand': 0.02, 'material': '2116', 'freq': 1e9}]},
          {'kind': 'copper', 'layer': 'In1.Cu', 't': 0.0152},
          {'kind': 'dielectric', 't': 1.2, 'sub': [{'t': 1.2, 'er': 4.6, 'tand': 0.02, 'material': 'core', 'freq': 1e9}]},
          {'kind': 'copper', 'layer': 'In2.Cu', 't': 0.0152},
          {'kind': 'dielectric', 't': H, 'sub': [{'t': H, 'er': ER, 'tand': 0.02, 'material': '2116', 'freq': 1e9}]},
          {'kind': 'copper', 'layer': 'B.Cu', 't': T}, {'kind': 'mask', 'layer': 'B.Mask', 't': MT, 'er': MER}]
    yP, yN = -(S + W) / 2, (S + W) / 2
    tracks = [{'net': 'D_P', 'layer': 'F.Cu', 'w': W, 'a': [0, yP], 'b': [10, yP]},
              {'net': 'D_N', 'layer': 'F.Cu', 'w': W, 'a': [0, yN], 'b': [10, yN]}]
    vias = []
    if change is not None:   # the pair goes on on B.Cu from x 10; a GND via `change` mm from the P via, or none if 0
        tracks += [{'net': 'D_P', 'layer': 'B.Cu', 'w': W, 'a': [10, yP], 'b': [20, yP]},
                   {'net': 'D_N', 'layer': 'B.Cu', 'w': W, 'a': [10, yN], 'b': [20, yN]}]
        vias += [{'net': n, 'at': [10, y], 'd': 0.3, 'layers': ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu']} for n, y in (('D_P', yP), ('D_N', yN))]
        if change > 0:
            vias.append({'net': 'GND', 'at': [10, yP - change], 'd': 0.3, 'layers': ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu']})
    zones = [{'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -5, 4.5, 5), 'holes': []},
             {'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(5.5, -5, 25, 5), 'holes': []}] if slot else \
            [{'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -5, 25, 5), 'holes': []}]
    zones.append({'net': 'GND', 'layer': 'In2.Cu', 'outline': rect(-5, -5, 25, 5), 'holes': []})
    if pour:
        zones += [{'net': 'GND', 'layer': 'F.Cu', 'outline': rect(-5, yN + W / 2 + 0.2, 25, 5), 'holes': []},
                  {'net': 'GND', 'layer': 'F.Cu', 'outline': rect(-5, -5, 25, yP - W / 2 - 0.2), 'holes': []}]
    sizes = {n: {l: [0.1, width_rule or W, 1.0, 0.1, S, 1.0] for l in ('F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu')} for n in ('D_P', 'D_N')}
    return {'board': 'synthetic', 'project': '', 'stackup': st, 'profiles': [], 'sizes': sizes, 'pads': [], 'vias': vias,
            'nets': {'D_P': {'class': '100ohm', 'profile': None}, 'D_N': {'class': '100ohm', 'profile': None},
                     'GND': {'class': 'Default', 'profile': None}}, 'tracks': tracks, 'zones': zones}


def direct(pour):
    """The same cross-section built by hand"""
    secs = [(-1.5, 1.5, 0, H, ER), (-1.5, 1.5, H, H + MT, MER)] + \
           [(x0 - MT, x1 + MT, H, H + T + MT, MER) for x0, x1 in ((-S / 2 - W, -S / 2), (S / 2, S / 2 + W))]
    sec = f2.Section(3.0, H + T + 2.0, secs, [(-S / 2 - W, -S / 2, H, H + T), (S / 2, S / 2 + W, H, H + T)])
    if pour:
        x = S / 2 + W + 0.2
        sec.grounds = [(x, 1.5, H, H + T), (-1.5, -x, H, H + T)]
        sec.dielectrics += [(x - MT, 1.5, H, H + T + MT, MER), (-1.5, -x + MT, H, H + T + MT, MER)]
    return f2.value([f2.z_diff(c, c0) for c, c0 in f2.levels(sec, 3)])


def odd_names():
    nets = {'/USB_DP', '/USB_DM', '/D_DP', '/D_DN', '/D_DM', '/CAN1_H', '/CAN1_L', '/GATE_H', '/GATE_L', '/CAN/X_H', '/CAN/X_L'}
    found = {n for n, (_, positive) in impedance.odd_pairs(nets).items() if positive}
    check('pairs by other names than KiCad knows: USB and CAN, no gates', found == {'/USB_DP', '/CAN1_H'}, str(found))


def pair_gap():
    # a pair 0.292 mm wide, 0.1 mm apart, on 1.51 mm: the gap is finer than the cells a sixth of the width gave (independent FEM
    # extrapolated: 95.84 Ω; it read 94.48 ±0.93 on three grids)
    w, g, h = 0.292, 0.1, 1.51
    W = 2 * max(2.0, 10 * h + 2 * (w + g / 2))
    s = f2.Section(W, h + T + W / 2, [(-W / 2, W / 2, 0, h, 4.3)], [(-g / 2 - w, -g / 2, h, h + T), (g / 2, g / 2 + w, h, h + T)])
    for n in (2, 3):
        z = f2.value([f2.z_diff(c, c0) for c, c0 in f2.levels(s, n)])
        within(f'a pair whose gap is finer than its width ({n} grids)', z.v, z.err, 95.84)


def boards():
    for pour in (False, True):
        r = impedance.check(board(pour=pour), jobs=JOBS)
        zs = [s['z'].v for s in r['samples'] if s.get('z')]
        ref = direct(pour)
        dev = 100 * (np.median(zs) - ref.v) / ref.v
        check(f"pair over a plane{' with a pour beside' if pour else ''}", abs(dev) < 0.5 and max(zs) - min(zs) < 0.01 * ref.v,
              f'{min(zs):.2f}..{max(zs):.2f} Ω along it, the section by hand {ref.v:.2f} ±{ref.err:.2f}: {dev:+.2f} %')
    d = board()                          # pads of another net whose edges lie on a cut and at its far end: they change nothing
    yP, e = -(S + W) / 2, kboard.Board(board()).half
    d['pads'] = [{'ref': 'U1', 'num': '1', 'net': 'X', 'at': [5.4, yP + e + 0.15], 'shapes': {'F.Cu': [[5.25, yP + e], [5.55, yP + e],
                  [5.55, yP + e + 0.3], [5.25, yP + e + 0.3]]}},
                 {'ref': 'U1', 'num': '2', 'net': 'X', 'at': [4.75, yP + e + 0.15], 'shapes': {'F.Cu': [[4.6, yP + e], [4.9, yP + e],
                  [4.9, yP + e + 0.3], [4.6, yP + e + 0.3]]}}]
    for t in d['tracks']:                # drawn from right to left: the cuts start on the far side of the pad's edge
        t['a'], t['b'] = t['b'], t['a']
    zs = [s['z'].v for s in impedance.check(d, jobs=JOBS)['samples'] if s.get('z')]
    check('pads on the edge of a cut', max(zs) - min(zs) < 0.01, f'{min(zs):.2f}..{max(zs):.2f} Ω')
    r = impedance.check(board(slot=True), jobs=JOBS)
    found = report.findings(r, board(slot=True), 10)
    hit = [f for f in found if 'a slot in GND' in f[1]]
    check('a slot under the pair, with its width and its lines', len(hit) == 1 and hit[0][1].startswith('D_P / D_N on F.Cu cross a slot in GND on In1.Cu')
          and '1.0 mm wide' in hit[0][1], hit[0][1] if hit else [f[1][:200] for f in found])
    # a via of another net beside the pair, its clearance hole under the P line: no line of its own; a 1.5 mm slot: one
    d = board()
    d['zones'][0]['holes'] = [[[6 + 0.45 * np.cos(a), -0.45 + 0.45 * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 32, endpoint=False)]]
    d['vias'].append({'net': 'OTHER', 'at': [6, -0.45], 'd': 0.45, 'drill': 0.2, 'layers': ['F.Cu', 'B.Cu']})
    d['nets']['OTHER'] = {'class': 'Default', 'profile': None}
    found = report.findings(impedance.check(d, rise=0.1, jobs=JOBS), d, 10)
    check('a clearance hole beside the track: summed up, no line of its own', not any('Gaps in the plane' in f[1] for f in found)
          and any('clearance holes' in f[1] and 'no fault' in f[1] for f in found), '; '.join(f[1][:90] for f in found))
    d['zones'][0]['holes'] = [[[2, -5], [3.5, -5], [3.5, 5], [2, 5]]]
    found = report.findings(impedance.check(d, rise=0.1, jobs=JOBS), d, 10)
    hit = [f[1] for f in found if 'a slot in GND' in f[1]]
    check('a 1.5 mm slot: a line of its own', len(hit) == 1 and '1.5 mm wide' in hit[0] and 'x 2.8..2.8' not in hit[0], hit[0][:200] if hit else 'none')
    # a slot in GND with a second GND plane under it: a via on each side is the way across
    d = board()
    d['zones'][0]['holes'] = [[[2, -5], [3.5, -5], [3.5, 5], [2, 5]]]
    d['zones'].append({'net': 'GND', 'layer': 'B.Cu', 'outline': [[-5, -5], [25, -5], [25, 5], [-5, 5]], 'holes': []})
    d['vias'] += [{'net': 'GND', 'at': [x, -1.5], 'd': 0.45, 'drill': 0.2, 'layers': ['F.Cu', 'In1.Cu', 'B.Cu']} for x in (1.0, 5.0)]
    hit = [f[1] for f in report.findings(impedance.check(d, jobs=JOBS), d, 10) if 'slot in' in f[1]]
    check('a way across a slot, by vias to another plane', len(hit) == 1 and 'nearest way across: vias on both sides to B.Cu' in hit[0], hit)
    # a planted split: the plane's layer goes from GND to 3V3 under the pair, 0.3 mm between the fills
    for cap in (None, 4.1, 9.0):
        d = board()
        d['zones'][:1] = [{'net': net, 'layer': 'In1.Cu', 'outline': [[x0, -5], [x1, -5], [x1, 5], [x0, 5]], 'holes': []}
                          for net, x0, x1 in (('GND', -5, 7), ('3V3', 7.3, 25))]
        if cap:
            d['pads'] = [{'ref': 'C12', 'num': num, 'net': net, 'at': [7.15, -0.19 - cap + dy], 'power': False, 'shapes': {}}
                         for num, net, dy in (('1', 'GND', -0.5), ('2', '3V3', 0.5))]
        found = report.findings(impedance.check(d, jobs=JOBS), d, 10)
        hit = [f for f in found if 'split plane' in f[1]]
        want = {None: 'no capacitor between them within 5 mm', 4.1: 'nearest capacitor between them: C12, 4.1 mm',
                9.0: 'no capacitor between them within 5 mm (nearest: C12, 9.0 mm)'}[cap]
        check(f"a split in the plane, capacitor {cap or 'none'}", len(hit) == 1 and not any('slot in' in f[1] for f in found)
              and hit[0][1].startswith('D_P / D_N on F.Cu cross the border GND/3V3 of a split plane on In1.Cu at (7.15, -0.19); ')
              and hit[0][1].endswith(want) and (hit[0][0] > 1) == (cap != 4.1), hit[0] if hit else [f[1][:200] for f in found])
    d['tracks'] += [dict(t, net='CLK', a=[0, 3], b=[10, 3]) for t in d['tracks'][:1]]
    d['nets']['CLK'] = {'class': '50ohm', 'profile': None}
    r = impedance.check(d, jobs=JOBS)
    hit = [f[1] for f in report.findings(r, d, 10) if 'split plane' in f[1]]
    check('lines over one border: one finding, the farthest named', len(hit) == 1
          and hit[0].startswith('3 lines cross the border GND/3V3 of a split plane on In1.Cu along x 7.2 (y -0.2..3.0): CLK, D_N, D_P; the farthest from a way across: CLK;'), hit)
    each = [f[1] for f in report.findings(r, d, 10, True) if 'split plane' in f[1]]
    check('each of them with --all', '. Each: CLK on F.Cu at (7.15, 3.00): ' in each[0] and 'D_P / D_N on F.Cu at (7.15, -0.19): 9.0 mm' in each[0], each)
    # two splits 0.5 mm apart are two borders
    d = board()
    d['zones'][:1] = [{'net': net, 'layer': 'In1.Cu', 'outline': [[x0, -5], [x1, -5], [x1, 5], [x0, 5]], 'holes': []}
                      for net, x0, x1 in (('GND', -5, 7), ('3V3', 7.2, 7.5), ('1V8', 7.7, 25))]
    hit = [f[1] for f in report.findings(impedance.check(d, jobs=JOBS), d, 10) if 'split plane' in f[1]]
    check('two splits close by', len(hit) == 2, hit)
    # a small foreign fill under the track, 0.6 mm of it: a few samples over it make no plane of it, which would leave all
    # the rest of the track a gap; and no split, the plane goes on round it
    d = board()
    d['zones'][:1] = [{'net': 'GND', 'layer': 'In1.Cu', 'outline': [[-5, -5], [25, -5], [25, 5], [-5, 5]],
                       'holes': [[[6.8, -1], [7.8, -1], [7.8, 1], [6.8, 1]]]},
                      {'net': '3V3', 'layer': 'In1.Cu', 'outline': [[7, -0.8], [7.6, -0.8], [7.6, 0.8], [7, 0.8]], 'holes': []}]
    found = report.findings(impedance.check(d, jobs=JOBS), d, 10)
    hit = [f[1] for f in found if 'Gaps in the plane' in f[1]]
    check('a small foreign fill: its two slits, no split, no long gap', not any('split plane' in f[1] for f in found) and len(hit) == 1
          and re.findall(r'F\.Cu ([\d.]+) mm', hit[0]) == ['0.2', '0.2'], hit[0][-300:] if hit else 'none')
    # longest first, whatever the order of the nets
    d = board()
    d['tracks'] = [{'net': n, 'layer': 'F.Cu', 'w': W, 'a': [0, y], 'b': [10, y]} for n, y in (('A', 0), ('B', 3))]
    d['nets'] = {n: {'class': 'Default', 'profile': None} for n in ('A', 'B')}
    d['zones'][0]['holes'] = [[[x0, y - 0.5], [x1, y - 0.5], [x1, y + 0.5], [x0, y + 0.5]] for x0, x1, y in ((4, 5, 0), (6, 8, 3))]
    found = report.findings(impedance.check(d, ['A=50', 'B=50'], jobs=JOBS), d, 10)
    hit = [f[1] for f in found if 'slot in' in f[1]]
    check('two slots far enough apart for one border: one finding', len(hit) == 1 and 'up to 2.0 mm' in hit[0] and hit[0].startswith('2 lines cross a slot in GND'), hit)
    for dist, named in ((0, True), (0.5, False), (2.0, True)):
        d = board(change=dist)
        r = impedance.check(d, jobs=JOBS)
        hit = [f[1] for f in report.findings(r, d, 10) if 'via within' in f[1]]
        check(f'layer change, GND via {dist or "none"}', bool(hit) == named and (not hit or "e.return_vias('D_N', 'D_P')" in hit[0]), hit[0] if hit else 'not named')
    d = board(change=0)                 # a plated hole of the plane's net joins the planes as a via does
    d['pads'] = [{'ref': 'J1', 'num': '1', 'net': 'GND', 'at': [10, -(S + W) / 2 - 0.5], 'power': False, 'drill': 0.3, 'shapes': {}}]
    hit = [f[1] for f in report.findings(impedance.check(d, jobs=JOBS), d, 10) if 'via within' in f[1]]
    check('layer change beside a plated GND hole', not hit, hit[0] if hit else 'not named')
    d = board(width_rule=0.2)            # rules ask 0.2 mm, tracks are 0.13: within target, so only the rule is named
    hit = [f[1] for f in report.findings(impedance.check(d, jobs=JOBS), d, 10) if 'the rules ask' in f[1]]
    check('width against the rules', bool(hit), hit[0] if hit else 'not named')
    d = board()                          # a single-ended clock with a data line 0.13 mm beside it: crosstalk as by hand
    d['tracks'] = [{'net': 'CLK', 'layer': 'F.Cu', 'w': W, 'a': [0, 0], 'b': [10, 0]},
                   {'net': 'DATA', 'layer': 'F.Cu', 'w': W, 'a': [0, W + 0.13], 'b': [10, W + 0.13]}]
    d['nets'] = {'CLK': {'class': '50ohm', 'profile': None}, 'DATA': {'class': 'Default', 'profile': None}}
    r = impedance.check(d, jobs=JOBS)
    xt = report.crosstalk(r).get(('CLK', 'DATA', None))
    boxes = [(-W / 2, W / 2), (W / 2 + 0.13, 1.5 * W + 0.13)]
    hand = f2.Section(3.0, H + T + 2.0, [(-1.5, 1.5, 0, H, ER), (-1.5, 1.5, H, H + MT, MER)] +
                      [(x0 - MT, x1 + MT, H, H + T + MT, MER) for x0, x1 in boxes], [(x0, x1, H, H + T) for x0, x1 in boxes])
    kb = f2.value([f2.crosstalk(c, c0, [0], 1)[0] for c, c0 in f2.levels(hand, 3)])
    check('crosstalk on the board', xt is not None and abs(xt['kb'] - kb.v) < 0.02 * kb.v and abs(xt['length'] - 10) < 0.6,
          f"near-end {100 * xt['kb']:.2f} % along {xt['length']:.1f} mm, by hand {100 * kb.v:.2f} %" if xt else 'not found')
    d['tracks'][1]['net'] = '+3V3'      # the same beside a supply: no aggressor
    d['nets']['+3V3'] = d['nets'].pop('DATA')
    xt = report.crosstalk(impedance.check(d, jobs=JOBS))
    check('a supply is no aggressor', not xt, f'crosstalk named: {list(xt)}' if xt else 'none named')
    for rise, matters in ((0.03, True), (1.0, False)):    # 100 Ω where 80 is wanted, 10 mm: in proportion to the rise time
        d = board()
        r = impedance.check(d, wanted=['100ohm=80d'], rise=rise, jobs=JOBS)
        off = report.off_target(r, d, 10)
        check(f'off target at a {rise:g} ns rise', len(off) == 1 and (off[0][0] > 1) == matters, off[0][1] if off else 'nothing named')
    for want in (85, 115, 20, 200):        # a mend moves the right way and lands on the target, checked by hand; or says why not
        d = board(pour=want == 20)         # 20 Ω: a pour 0.2 mm beside leaves no room to widen
        r = impedance.check(d, wanted=[f'100ohm={want}d'], jobs=JOBS)
        m = r['mend'].get(('D_P', 'F.Cu'))
        if m is None:
            check(f'mend for {want} Ω', False, 'none given')
        elif 'reason' in m:
            check(f'mend for {want} Ω', want in (20, 200), f"no width: {m['reason']}")
        else:
            hand = f2.Section(20.0, H + T + 5.0, [(-10, 10, 0, H, ER), (-10, 10, H, H + MT, MER)] +
                              [(x0 - MT, x1 + MT, H, H + T + MT, MER) for x0, x1 in ((-S / 2 - W, -S / 2), (S / 2, S / 2 + W))],
                              [(-S / 2 - m['w'], -S / 2, H, H + T), (S / 2, S / 2 + m['w'], H, H + T)])
            z = f2.value([f2.z_diff(c, c0) for c, c0 in f2.levels(hand, 3)])
            right = (m['w'] > W) == (want < m['z0'])
            check(f'mend for {want} Ω', want in (85, 115) and right and abs(z.v - want) < 0.02 * want,
                  f"{m['w']:.3f} mm ({'wider' if m['w'] > W else 'narrower'} than {W}) gives {z.v:.1f} Ω ±{z.err:.1f} by hand")

    # a clock on B.Cu exactly under a data line on In2 for 5.5 mm of its 10, 0.099 mm of laminate and no plane between
    def stacked(data_layer='In2.Cu', aside=0.0, crossing=False, planes=('In1.Cu',)):
        d = board()
        d['tracks'] = [{'net': 'CLK', 'layer': 'B.Cu', 'w': W, 'a': [0, 0], 'b': [10, 0]},
                       {'net': 'DATA', 'layer': data_layer, 'w': W, 'a': [2, aside], 'b': [7.5, aside]} if not crossing else
                       {'net': 'DATA', 'layer': data_layer, 'w': W, 'a': [5, -3], 'b': [5, 3]}]
        d['nets'] = {'CLK': {'class': '50ohm', 'profile': None}, 'DATA': {'class': 'Default', 'profile': None}}
        d['zones'] = [dict(d['zones'][0], layer=l) for l in planes]
        return d, impedance.check(d, ['CLK=50'], jobs=JOBS)

    d, r = stacked()
    xt = report.crosstalk(r).get(('CLK', 'DATA', 'In2.Cu'))
    hit = [f[1] for f in report.findings(r, d, 10) if 'one over the other' in f[1]]
    check('a line over another on the next layer: told, with length and distance', len(hit) == 1 and xt and abs(xt['length'] - 5.5) < 0.3
          and 'DATA on In2.Cu 0.099 mm above (at' in hit[0] and 'near-end' in hit[0], hit[0] if hit else 'none')
    # as by hand: B.Cu under its plane two dielectrics up, the other track on the layer between
    core = 1.2 + 0.0152
    hand = f2.Section(3.0, 2.0 + T + MT + H + 0.0152 + core, [], [])
    y = 2.0 + MT                                   # B.Cu's foot above the floor
    hand.dielectrics = [(-1.5, 1.5, y + T, y + T + H, ER), (-1.5, 1.5, y + T + H, y + T + H + 0.0152, ER),
                        (-1.5, 1.5, y + T + H + 0.0152, y + T + H + 0.0152 + 1.2, 4.6), (-1.5, 1.5, y - MT, y, MER),
                        (-W / 2 - MT, W / 2 + MT, y - MT, y + T, MER)]
    hand.conductors = [(-W / 2, W / 2, y, y + T), (-W / 2, W / 2, y + T + H, y + T + H + 0.0152)]
    hand.height = y + T + H + 0.0152 + 1.2
    kb = f2.value([f2.crosstalk(c, c0, [0], 1)[0] for c, c0 in f2.levels(hand, 3)])
    check('and how much couples, as by hand', xt and abs(xt['kb'] - kb.v) < 0.03 * kb.v,
          f"near-end {100 * xt['kb'] if xt else 0:.2f} %, the section by hand {100 * kb.v:.2f} %")
    for what, kw in (('a plane between them', {'data_layer': 'F.Cu', 'planes': ('In1.Cu', 'In2.Cu')}), ('a track that only crosses', {'crossing': True})):
        d, r = stacked(**kw)
        found = list(report.crosstalk(r))
        check(f'{what}: no neighbour', not found, found)
    d, r = stacked(aside=3.0)
    xt = report.crosstalk(r).get(('CLK', 'DATA', 'In2.Cu'))
    check('3 mm to the side: weak, and no line', xt and abs(xt['spacing'] - (3.0 - W)) < 0.01 and xt['kb'] < 0.05
          and not any('one over the other' in f[1] for f in report.findings(r, d, 10)), (xt['spacing'], xt['kb']) if xt else 'none')



# ---- kp drop: known answers (dump format, net N, 35 µm copper, 1 A) ----

def dboard():
    return {'board': 'synthetic', 'stackup': [{'kind': 'copper', 'layer': 'F.Cu', 't': T}, {'kind': 'dielectric', 't': 1.51, 'sub': []},
                                              {'kind': 'copper', 'layer': 'B.Cu', 't': T}], 'tracks': [], 'vias': [], 'zones': [], 'pads': []}


def dpad(ref, x, y, s, layer='F.Cu', drill=0):
    ring = lambda r: [[x + r * np.cos(a), y + r * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 32, endpoint=False)]
    return {'ref': ref, 'num': '1', 'net': 'N', 'at': [x, y], 'power': False, 'drill': drill,
            'shapes': {l: ring(s / 2) for l in ('F.Cu', 'B.Cu')} if drill else
                      {layer: [[x - s / 2, y - s / 2], [x + s / 2, y - s / 2], [x + s / 2, y + s / 2], [x - s / 2, y + s / 2]]}}


def drops():
    circle = lambda R: [[R * np.cos(a), R * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 720, endpoint=False)]
    rim = lambda p, layer='F.Cu': [dpad(f'{p}{k}', 14.4 * np.cos(2 * np.pi * k / 24), 14.4 * np.sin(2 * np.pi * k / 24), 1.0, layer)
                                   for k in range(24)]
    d = dboard()     # strip 50 x 2 mm, current between 2 mm pads at its ends: pad to pad 23 squares, probes 30 mm apart 15
    d['zones'] = [{'net': 'N', 'layer': 'F.Cu', 'outline': [[0, -1], [50, -1], [50, 1], [0, 1]], 'holes': []}]
    d['pads'] = [dpad('TP1', 1, 0, 2), dpad('TP2', 49, 0, 2), dpad('P1', 10, 0, 0.3), dpad('P2', 40, 0, 0.3)]
    for cell in (0.1, 0.05):
        r = drop.solve(d, 'N', ['TP1'], [('TP2', ['TP2'], 1.0)], sense=['P1', 'P2'], cell=cell)
        rs = r['rho'] / T
        got, exact = r['drop']['TP2'], rs * 23
        check(f'strip, pad to pad, cell {cell}', abs(got - exact) / exact < 0.005 and abs(got - exact) <= r['err']['TP2'],
              f"{got * 1e3:.4f} mV, exact {exact * 1e3:.4f}: {100 * (got - exact) / exact:+.3f} %, its own estimate "
              f"±{100 * r['err']['TP2'] / exact:.3f} % (a pad as a point reads 6-9 % high, and more on finer meshes)")
    got = r['sense']['P2.1'] - r['sense']['P1.1']
    check('strip, probes 30 mm apart', abs(got / (rs * 15) - 1) < 1e-4, f'{100 * (got / (rs * 15) - 1):+.4f} %')
    d['pads'] += [dpad('TP2', 49, 0, 0.6), dpad('TP2', 45, 0, 0.6)]     # a part with a pad within its pad, and another
    r = drop.solve(d, 'N', ['TP1'], [('TP2', ['TP2'], 1.0)], cell=0.1)
    check('a pad that lies in another of its part', r['split']['TP2'][0] == 'TP2.1' and r['split']['TP2'][1] > r['drop']['TP2'], str(r['split']))


def drops_shapes():
    circle = lambda R: [[R * np.cos(a), R * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 720, endpoint=False)]
    rim = lambda p, layer='F.Cu': [dpad(f'{p}{k}', 14.4 * np.cos(2 * np.pi * k / 24), 14.4 * np.sin(2 * np.pi * k / 24), 1.0, layer)
                                   for k in range(24)]
    d = dboard()
    d['zones'] = [{'net': 'N', 'layer': 'F.Cu', 'outline': [[0, -1], [30, -1], [30, 30], [28, 30], [28, 1], [0, 1]], 'holes': []}]
    d['pads'] = [dpad('TP1', 1, 0, 2), dpad('TP2', 29, 29, 2), dpad('P1', 18, 0, 0.3), dpad('P2', 29, 11, 0.3)]
    r = drop.solve(d, 'N', ['TP1'], [('TP2', ['TP2'], 1.0)], sense=['P1', 'P2'], cell=0.05)
    got, exact = r['sense']['P2.1'] - r['sense']['P1.1'], r['rho'] / T * (5 + 5 + 0.5587)
    check('L-bend, corner 0.5587 squares (conformal map)', abs(got / exact - 1) < 0.002, f'{100 * (got / exact - 1):+.3f} %')
    d = dboard()     # a disc fed by a plated hole in its centre, drawn off at 24 pads on its rim: Rs / 2 pi ln(r2 / r1)
    d['zones'] = [{'net': 'N', 'layer': 'F.Cu', 'outline': circle(15), 'holes': []}]
    d['pads'] = [dpad('TP1', 0, 0, 1.4, drill=0.8)] + rim('R') + [dpad('P1', 3, 0, 0.3), dpad('P2', 9, 0, 0.3)]
    r = drop.solve(d, 'N', ['TP1'], [('rim', [f'R{k}' for k in range(24)], 1.0)], sense=['P1', 'P2'], cell=0.05)
    got, exact = r['sense']['P2.1'] - r['sense']['P1.1'], r['rho'] / T / (2 * np.pi) * np.log(3)
    err = r['sense_err']['P1.1'] + r['sense_err']['P2.1']
    check('disc, radial', abs(got - exact) <= err and abs(got / exact - 1) < 0.01,
          f'{100 * (got / exact - 1):+.3f} %, its own estimate ±{100 * err / exact:.2f} %')


def drops_via():
    circle = lambda R: [[R * np.cos(a), R * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 720, endpoint=False)]
    rim = lambda p, layer='F.Cu': [dpad(f'{p}{k}', 14.4 * np.cos(2 * np.pi * k / 24), 14.4 * np.sin(2 * np.pi * k / 24), 1.0, layer)
                                   for k in range(24)]
    d = dboard()     # two discs joined by one via (drill 0.3, plating 25 µm): barrel and spreading on both
    d['zones'] = [{'net': 'N', 'layer': l, 'outline': circle(15), 'holes': []} for l in ('F.Cu', 'B.Cu')]
    d['vias'] = [{'net': 'N', 'at': [0, 0], 'd': 0.6, 'drill': 0.3, 'layers': ['F.Cu', 'B.Cu']}]
    d['pads'] = rim('F') + rim('B', 'B.Cu') + [dpad('PF', 5, 0, 0.3), dpad('PB', 5, 0, 0.3, 'B.Cu')]
    r = drop.solve(d, 'N', [f'F{k}' for k in range(24)], [('B', [f'B{k}' for k in range(24)], 1.0)], sense=['PF', 'PB'], cell=0.05)
    rho = r['rho']
    exact = (1.51 + T) * rho / (np.pi * (0.175 ** 2 - 0.15 ** 2)) + rho / T / np.pi * np.log(5 / 0.15)
    got = r['sense']['PB.1'] - r['sense']['PF.1']
    check('via between two discs', abs(got / exact - 1) < 0.005, f'{100 * (got / exact - 1):+.3f} %')
    d['vias'] = []
    try:
        drop.solve(d, 'N', ['F0'], [('B', ['B0'], 1.0)], cell=0.2)
        check('no path from source to load', False, 'solved anyway')
    except drop.Problem as e:
        check('no path from source to load', 'no copper' in str(e), str(e))


def demo():
    """kp on a copy of KiCad's cm5_minima through kc, in a KiCad without a window: 18 pairs, the medians on their classes"""
    kc = os.path.join(ROOT, 'skills', 'kicad', 'scripts', 'kc')
    kp = os.path.join(SKILL, 'scripts', 'kp')
    tmp = tempfile.mkdtemp(prefix='kp-')
    env = dict(os.environ, TMPDIR=tmp)
    try:
        shutil.copytree(os.path.join(os.environ.get('KICAD_DEMOS', os.path.join(ROOT, 'kicad', 'demos')), 'cm5_minima'), os.path.join(tmp, 'cm5'))
        project = os.path.join(tmp, 'cm5', 'CM5_MINIMA_3.kicad_pro')
        subprocess.run([kc, '-p', project, 'start'], env=env, check=True, capture_output=True)
        t = time.time()
        out = subprocess.run([kp, '-p', project, 'impedance', '-o', os.path.join(tmp, 'impedance')], env=env, capture_output=True, text=True)
        print(out.stdout)
        check('cm5_minima end to end', out.returncode == 0 and '18 pairs' in out.stdout and 'Median: 90.' in out.stdout
              and '100.' in out.stdout.split('Median:')[1][:60] and os.path.exists(os.path.join(tmp, 'impedance', 'impedance.png')) and '](impedance.png)' in open(os.path.join(tmp, 'impedance', 'impedance.md')).read(),
              f'{time.time() - t:.0f} s' + ('' if out.returncode == 0 else out.stderr[-500:]))
        # M2_3V3 from the buck's inductor to the M.2 connector, 2.5 A: the trial's own solver had 27.5 mV at 5.95e4 S/mm, which is
        # 28.7 mV with this copper (25 °C); padne, with pads as points, 29.5-30.3
        t = time.time()
        out = subprocess.run([kp, 'drop', '-p', project, 'M2_3V3', '--source', 'L701.2', '--load', 'J701=2.5', '--sense', 'R705.1',
                              '-o', os.path.join(tmp, 'drop')], env=env, capture_output=True, text=True)
        print(out.stdout)
        mv = float(out.stdout.split('J701 (2.5 A): ')[1].split(' mV')[0]) if 'J701 (2.5 A): ' in out.stdout else None
        check('cm5_minima drop end to end', mv is not None and 28.0 < mv < 29.5 and sorted(os.listdir(os.path.join(tmp, 'drop'))) == ['density.png', 'drop.json', 'drop.md', 'drop.png'],
              f'{mv} mV, {time.time() - t:.0f} s' + ('' if out.returncode == 0 else out.stderr[-500:]))
        n = json.load(open(os.path.join(tmp, 'drop', 'drop.json')))
        said = open(os.path.join(tmp, 'drop', 'drop.md')).read()
        check('its numbers in drop.json and drop.md are those of the words', f"{n['loads'][0]['drop_mV']:.2f}" == f'{mv:.2f}' and f'| J701 | 2.5 | {mv:.2f} |' in said
              and abs(n['picture']['drop_mV'][1] - mv) < 0.5 and n['vias'][0]['amps'] >= n['vias'][-1]['amps'] > 0 and 'ASSUMED' in said, str(n['picture']))
        # the draft of the same board, with the amps of that one path filled in: on its net what kp drop says; read from a copy of the file
        t = time.time()
        draft = subprocess.run([kp, 'power', '-p', project, '--draft'], env=env, capture_output=True, text=True).stdout
        path = os.path.join(tmp, 'cm5', 'CM5_MINIMA_3.power.toml')
        open(path, 'w').write(draft)
        run = lambda *more: subprocess.run([kp, 'power', '-o', os.path.join(tmp, 'power'), *more], env=env, capture_output=True, text=True)
        out = run('-p', project)
        check('kp power on its own draft: valid, nothing broken, every ampere asked for', 'BROKEN' not in out.stdout and 'QUESTION for the person: M2_3V3: how many amps do' in out.stdout, out.stdout[:300] + out.stderr[-300:])
        open(path, 'w').write(draft.replace('J701 = "?"', 'J701 = 2.5'))
        out = run('M2_3V3', '-p', project, '--board', project.replace('.kicad_pro', '.kicad_pcb'))
        there = json.load(open(os.path.join(tmp, 'power', 'power.json')))['drops'] if 'kp power' in out.stdout else []
        check('its M2_3V3, from the .kicad_pcb', there and abs(there[0]['nets']['M2_3V3'] - mv) < 0.5 and there[0]['nets']['GND'] > 0, f"{there[0]['nets'] if there else out.stderr[-500:]}, {time.time() - t:.0f} s")
        # the draft before all is on the board: without U702 and L701 there, and without a board
        ways = lambda text: {n: (p['way'], set(p['loads'])) for n, p in tomllib.loads(text)['path'].items()}
        with open(project.replace('.kicad_pro', '.kicad_pcb')) as f:
            board = f.read()
        less = re.sub(r'\n\t\(footprint .*?\n\t\)', lambda m: '' if re.search(r'"Reference" "(U702|L701)"', m[0]) else m[0], board, flags=re.S)
        for name, text, says in (('the board lacks two parts', less, '# From the schematic: the board lacks 2 of its parts (L701, U702).'), ('there is no board', None, '# From the schematic, there is no board yet')):
            subprocess.run([kc, '-p', project, 'stop', '--discard'], env=env, capture_output=True)
            os.remove(project.replace('.kicad_pro', '.kicad_pcb'))
            if text:
                with open(project.replace('.kicad_pro', '.kicad_pcb'), 'w') as f:
                    f.write(text)
            subprocess.run([kc, '-p', project, 'start'], env=env, capture_output=True)
            out = subprocess.run([kp, 'power', '-p', project, '--draft'], env=env, capture_output=True, text=True)
            mine, full = ways(out.stdout) if out.returncode == 0 else {}, ways(draft)
            check(f'the draft where {name}: from the schematic', says in out.stdout and mine.keys() == full.keys() and mine['M2_3V3'] == full['M2_3V3'] == (['M2_LX', 'L701', 'M2_3V3'], {'U703', 'J701'}), f'{mine} {out.stderr[-500:]}')
    finally:
        subprocess.run([kc, '-p', os.path.join(tmp, 'cm5'), 'stop', '--discard'], env=env, capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)


# ---- an independent review's cases; expected values are the review's own (open-region FEM, finite differences on 2.5-10 µm
# grids, closed forms), never this solver's ----

def dump(layers, tracks, zones=(), pads=(), vias=(), cls='100ohm', nets=None):
    """A board in dump.py's form. layers: ('mask', t, er) | ('cu', name, t) | ('d', t, er), top to bottom"""
    st = []
    for l in layers:
        st.append({'kind': 'mask', 'layer': 'M', 't': l[1], 'er': l[2]} if l[0] == 'mask' else
                  {'kind': 'copper', 'layer': l[1], 't': l[2]} if l[0] == 'cu' else
                  {'kind': 'dielectric', 't': l[1], 'sub': [{'t': l[1], 'er': l[2], 'tand': 0.02, 'material': 'x', 'freq': 1e9}]})
    names = {t['net'] for t in tracks} | {z['net'] for z in zones} | {p['net'] for p in pads}
    cu = [x['layer'] for x in st if x['kind'] == 'copper']
    return {'board': 'synthetic', 'project': '', 'stackup': st, 'profiles': [], 'pads': list(pads), 'vias': list(vias),
            'sizes': {n: {l: [0.1, 0.2, 1, 0.1, 0.2, 1] for l in cu} for n in names}, 'tracks': list(tracks), 'zones': list(zones),
            'nets': nets or {n: {'class': cls, 'profile': None} for n in names}}


rect = lambda x0, y0, x1, y1: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def within(name, value, err, expected, extra=''):
    check(name, abs(value - expected) <= err, f'{value:.3f} ±{err:.3f}, expected {expected:.3f}: {100 * (value - expected) / expected:+.2f} %{extra}')


def review_z():
    # what a class's name says of an impedance: a usual value alone counts for pairs only; of several classes each can be named
    for cls, p, s in (('90ohm', 90, 90), ('USB_90', 90, None), ('PCIE_CLK_100+FAST', 100, None), ('ETH_100M', None, None), ('RATE_480', None, None)):
        d = dump([('cu', 'F.Cu', 0.035)], [{'net': n, 'layer': 'F.Cu', 'w': 0.1, 'a': [0, 0], 'b': [1, 0]} for n in ('D_P', 'D_N')], cls=cls)
        one = dump([('cu', 'F.Cu', 0.035)], [{'net': 'EN1', 'layer': 'F.Cu', 'w': 0.1, 'a': [0, 0], 'b': [1, 0]}], cls=cls)
        got = [next((v[0] for v in impedance.targets(x, [], [])[0].values()), None) for x in (d, one)]
        check(f'class {cls}: its impedance', got == [p, s], f'pair {got[0]}, single {got[1]}; expected {p}, {s}')
    got = impedance.targets(dump([('cu', 'F.Cu', 0.035)], d['tracks'], cls='A+B'), ['B=85d'], [])[0]
    check('--target names one of several classes', {v[0] for v in got.values()} == {85}, str(got))
    # a microstrip on a two-layer 1.6 mm board: the walls and lid of the cut must not count (it read 54.5 for 71)
    for w, z in ((1.5, 71.29), (2.9, 50.50)):
        d = dump([('cu', 'F.Cu', 0.035), ('d', 1.6, 4.5), ('cu', 'B.Cu', 0.035)], [{'net': 'S', 'layer': 'F.Cu', 'w': w, 'a': [0, 0], 'b': [12, 0]}],
                 [{'net': 'GND', 'layer': 'B.Cu', 'outline': rect(-5, -10, 20, 10), 'holes': []}])
        r = impedance.check(d, wanted=['100ohm=50s'], jobs=JOBS)
        zs = [x['z'] for x in r['samples'] if x.get('z')]
        within(f'1.6 mm board, track {w} mm', np.median([x.v for x in zs]), np.median([x.err for x in zs]), z)
    m = r['mend'].get(('S', 'F.Cu')) if False else None
    d['tracks'][0]['w'] = 1.5
    r = impedance.check(d, wanted=['100ohm=50s'], rise=0.5, jobs=JOBS)
    m = r['mend'][('S', 'F.Cu')]
    # the open-region FEM gives 56.23 at 2.4 and 50.50 at 2.9 mm: 50 Ω at 2.944 mm (between them, nearly linear)
    check('its mend, 50 Ω', 'w' in m and abs(m['w'] - 2.944) < 0.05, f"{m.get('w', 0):.3f} mm, expected 2.944 ±0.05")
    # a narrow slot in the plane under the track (it was taken for whole)
    T, H, ER = 0.035, 0.1, 4.2
    for slot, z in ((0.08, 66.39), (0.14, 69.80)):
        d = dump([('cu', 'F.Cu', T), ('d', H, ER), ('cu', 'In1.Cu', 0.0152), ('d', 1.0, ER), ('cu', 'In2.Cu', 0.0152), ('d', H, ER), ('cu', 'B.Cu', T)],
                 [{'net': 'S', 'layer': 'F.Cu', 'w': 0.1, 'a': [0, 0], 'b': [12, 0]}],
                 [{'net': 'GND', 'layer': 'In2.Cu', 'outline': rect(-5, -10, 20, 10), 'holes': []},
                  {'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -10, 20, -slot / 2), 'holes': []},
                  {'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, slot / 2, 20, 10), 'holes': []}])
        zs = [x['z'] for x in impedance.check(d, wanted=['100ohm=50s'], jobs=JOBS)['samples'] if x.get('z')]
        within(f'slot {slot} mm in the plane under the track', np.median([x.v for x in zs]), np.median([x.err for x in zs]), z)
    # a pair of unequal widths (it was left out without a word); the differential impedance by a differential current
    S_ = 0.15
    for w1, w2, z in ((0.1, 0.2, 96.91), (0.08, 0.25, 97.71)):
        d = dump([('cu', 'F.Cu', T), ('d', H, ER), ('cu', 'In1.Cu', 0.0152), ('d', 1.0, ER), ('cu', 'B.Cu', T)],
                 [{'net': 'D_P', 'layer': 'F.Cu', 'w': w1, 'a': [0, -(S_ / 2 + w1 / 2)], 'b': [12, -(S_ / 2 + w1 / 2)]},
                  {'net': 'D_N', 'layer': 'F.Cu', 'w': w2, 'a': [0, S_ / 2 + w2 / 2], 'b': [12, S_ / 2 + w2 / 2]}],
                 [{'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -10, 20, 10), 'holes': []}])
        zs = [x['z'] for x in impedance.check(d, wanted=['100ohm=100d'], jobs=JOBS)['samples'] if x.get('z') and x['kind'] == 'pair']
        if zs:
            within(f'pair of widths {w1} and {w2}', np.median([x.v for x in zs]), np.median([x.err for x in zs]), z)
        else:
            check(f'pair of widths {w1} and {w2}', False, 'not checked')
    # a clock among pairs held to 85 Ω is pointed out; at 100 Ω, or alone, it is not
    pair = lambda name, y: [{'net': name + end, 'layer': 'F.Cu', 'w': 0.1, 'a': [0, y + side], 'b': [4, y + side]} for end, side in (('_P', 0), ('_N', 0.25))]
    ground = [{'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -10, 20, 10), 'holes': []}]
    for data, z, told in ((['D'], 85, True), (['D'], 100, False), ([], 85, False)):
        d = dump([('cu', 'F.Cu', T), ('d', H, ER), ('cu', 'In1.Cu', 0.0152), ('d', 1.0, ER), ('cu', 'B.Cu', T)],
                 [t for i, name in enumerate(['REFCLK', *data]) for t in pair(name, 2 * i)], ground)
        said = report.text(impedance.check(d, wanted=[f'100ohm={z}d'], jobs=JOBS), d, 10, False, False, None)
        check(f'the clock hint at {z} Ω with {len(data)} data pairs', ('REFCLK is held to' in said) == told, said[:600])
    # far-end crosstalk: the linear estimate holds while the modes drift apart less than the rise; beyond, it says so
    # (the review's simulation: 0.231 of the step at 100 mm and 150 ps, 0.50 at 300 mm and 50 ps; Kf -0.3374 ps/mm)
    x = {'fext': 0.3374 * 100, 'length': 100, 'spacing': 0.1, 'kb': 0.097, 'next': 0.097, 'at': {'at': [0, 0]}, 'layer': 'F.Cu', 'pair': None,
         'rise': (150, 'given', True)}
    t = report.xt_text(('A', 'B', None), x, None)
    check('far-end 100 mm, 150 ps', '22.5 %' in t, t[t.index('far-end'):][:40])
    x.update(fext=0.3374 * 300, length=300, rise=(50, 'given', True))
    t = report.xt_text(('A', 'B', None), x, None)
    check('far-end 300 mm, 50 ps: beyond the estimate', 'beyond' in t and '%' not in t.split('far-end')[1][:30], t[t.index('far-end'):][:70])


def review_drop_slots():
    from_rects = lambda rects, layer='F.Cu': [{'net': 'N', 'layer': layer, 'outline': rect(*r), 'holes': []} for r in rects]
    rho = drop.RHO_20 * (1 + drop.ALPHA * 5)
    import math
    # a slot through a plate, one 0.6 mm bridge over it: finite differences on a 10 µm grid (slots under a cell leaked)
    for sl, ex in ((0.5, 2.662), (0.2, 2.368), (0.1, 2.265), (0.06, 2.222)):
        d = dboard()
        d['zones'] = from_rects([(0, 0, 3 - sl / 2, 6), (3 + sl / 2, 0, 6, 6), (3 - sl / 2, 5.4, 3 + sl / 2, 6)])
        d['pads'] = [dpad('S', 1.5, 1.5, 1.0), dpad('L', 4.5, 1.5, 1.0)]
        r = drop.solve(d, 'N', ['S'], [('L', ['L'], 1.0)])
        within(f'slot {sl} mm with a bridge', r['drop']['L'] * 1e3, r['err']['L'] * 1e3, ex, f", cells {r['cell']:.4f} mm")


def review_drop_necks():
    from_rects = lambda rects, layer='F.Cu': [{'net': 'N', 'layer': layer, 'outline': rect(*r), 'holes': []} for r in rects]
    rho = drop.RHO_20 * (1 + drop.ALPHA * 5)
    import math
    # a neck between two plates: finite differences on a 2.5 µm grid
    for k, (wn, ex) in enumerate(((0.4, 4.6490), (0.12, 13.7999), (0.04, 39.2095))):
        if ONLY is not None and k != ONLY:
            continue
        d = dboard()
        d['zones'] = from_rects([(0, 0, 3, 3), (3, 1.5 - wn / 2, 6, 1.5 + wn / 2), (6, 0, 9, 3)])
        d['pads'] = [dpad('S', 1.5, 1.5, 1.0), dpad('L', 7.5, 1.5, 1.0)]
        r = drop.solve(d, 'N', ['S'], [('L', ['L'], 1.0)])
        within(f'neck {wn} mm', r['drop']['L'] * 1e3, r['err']['L'] * 1e3, ex, f", cells {r['cell']:.4f} mm")


def review_drop_tracks():
    from_rects = lambda rects, layer='F.Cu': [{'net': 'N', 'layer': layer, 'outline': rect(*r), 'holes': []} for r in rects]
    rho = drop.RHO_20 * (1 + drop.ALPHA * 5)
    import math
    # one track of 150 mm and a pad far off: exactly Rs length / width (the cells used to coarsen in silence)
    for w, bx, by in ((0.2, 100, 80), (0.15, 250, 150)):
        d = dboard()
        d['tracks'] = [{'net': 'N', 'layer': 'F.Cu', 'w': w, 'a': [2, 5.013], 'b': [152, 5.013]}]
        sq = lambda ref, x, y=5.013: {'ref': ref, 'num': '1', 'net': 'N', 'at': [x, y], 'power': False, 'drill': 0,
                                      'shapes': {'F.Cu': rect(x - w / 2, y - w / 2, x + w / 2, y + w / 2)}}
        d['pads'] = [sq('S', 10), sq('L', 140), sq('Z', bx, by)]
        r = drop.solve(d, 'N', ['S'], [('L', ['L'], 1.0)])
        within(f'track {w} mm, board {bx} x {by} mm', r['drop']['L'] * 1e3, max(r['err']['L'], 1e-6) * 1e3, rho / T * (130 - w) / w * 1e3)
    # several loads on a strip, and one load of two pads far apart (finite differences, 20 µm)
    d = dboard()
    d['zones'] = from_rects([(0, 0, 40, 2)])
    d['pads'] = [dpad('S', 1, 1, 1.8)] + [dpad(f'L{k}', x, 1, 1.8) for k, x in enumerate((10, 20, 35))]
    r = drop.solve(d, 'N', ['S'], [(f'L{k}', [f'L{k}'], a) for k, a in enumerate((1.0, 2.0, 0.5))])
    for k, ex in enumerate((6.338, 11.491, 13.148)):
        within(f'strip, load {k} of three', r['drop'][f'L{k}'] * 1e3, r['err'][f'L{k}'] * 1e3, ex)
    d['pads'] = [dpad('S', 1, 1, 1.8), dpad('L0', 10, 1, 1.8), dpad('L1', 38, 1, 1.8)]
    r = drop.solve(d, 'N', ['S'], [('L', ['L0', 'L1'], 1.0)])
    within('a load of two pads, as one potential', r['drop']['L'] * 1e3, r['err']['L'] * 1e3, 1.811)
    pad, v = r['split']['L']
    check('the same split evenly: the far pad', pad == 'L1.1' and abs(v * 1e3 - 5.096) <= 0.05 * 5.096, f'{pad} {v * 1e3:.3f} mV, expected L1.1 5.096')


def review_drop_relief():
    from_rects = lambda rects, layer='F.Cu': [{'net': 'N', 'layer': layer, 'outline': rect(*r), 'holes': []} for r in rects]
    rho = drop.RHO_20 * (1 + drop.ALPHA * 5)
    import math
    # a plated hole with a four-spoke thermal relief in two planes (finite differences, 10 µm, the drill as electrode)
    ri, ro = 0.9, 1.5
    for k, (spoke, ex) in enumerate(((0.25, 0.5942), (0.15, 0.7187))):
        if ONLY is not None and k != ONLY:
            continue
        holes = []
        for k in range(4):
            c = k * math.pi / 2 + math.pi / 4
            hi, ho = math.pi / 4 - math.asin(spoke / 2 / ri), math.pi / 4 - math.asin(spoke / 2 / ro)
            holes.append([[5 + ro * math.cos(c + t), 10 + ro * math.sin(c + t)] for t in np.linspace(-ho, ho, 24)] +
                         [[5 + ri * math.cos(c + t), 10 + ri * math.sin(c + t)] for t in np.linspace(hi, -hi, 24)])
        d = dboard()
        d['zones'] = [{'net': 'N', 'layer': l, 'outline': rect(0, 0, 30, 20), 'holes': holes} for l in ('F.Cu', 'B.Cu')]
        circ = lambda x, y, r_: [[x + r_ * math.cos(a), y + r_ * math.sin(a)] for a in np.linspace(0, 2 * math.pi, 96, endpoint=False)]
        d['pads'] = [{'ref': ref, 'num': '1', 'net': 'N', 'at': [x, 10], 'power': False, 'drill': 0.5, 'shapes': {l: circ(x, 10, 0.9) for l in ('F.Cu', 'B.Cu')}}
                     for ref, x in (('S', 5), ('L', 20))]
        r = drop.solve(d, 'N', ['S'], [('L', ['L'], 1.0)])
        # the review's electrode is the drill plus one grid step: up to 1 % below a drill wall
        within(f'thermal relief, spokes {spoke} mm', r['drop']['L'] * 1e3, r['err']['L'] * 1e3 + 0.01 * ex, ex)
    # a 45° track: Rs length / width exactly
    d = dboard()
    a_, b_ = np.array([0.0, 0.0]), np.array([60.0, 60.0]) / math.sqrt(2)
    d['tracks'] = [{'net': 'N', 'layer': 'F.Cu', 'w': 0.3, 'a': list(a_), 'b': list(b_)}]
    u = (b_ - a_) / 60
    sq = lambda ref, c: {'ref': ref, 'num': '1', 'net': 'N', 'at': list(c), 'power': False, 'drill': 0,
                         'shapes': {'F.Cu': [list(c + 0.15 * (k * u + m_ * np.array([-u[1], u[0]]))) for k, m_ in ((-1, -1), (1, -1), (1, 1), (-1, 1))]}}
    d['pads'] = [sq('S', a_ + 5 * u), sq('L', a_ + 55 * u)]
    r = drop.solve(d, 'N', ['S'], [('L', ['L'], 1.0)])
    within('track at 45°', r['drop']['L'] * 1e3, r['err']['L'] * 1e3, rho / T * (50 - 0.3) / 0.3 * 1e3)
    # two squares that touch only at a corner are not joined; zones that abut are
    d = dboard()
    d['zones'] = from_rects([(0, 0, 4, 4), (4.013, 4.013, 8, 8)])
    d['pads'] = [dpad('S', 2, 2, 1.0), dpad('L', 6, 6, 1.0)]
    try:
        drop.solve(d, 'N', ['S'], [('L', ['L'], 1.0)])
        check('squares 13 µm apart at a corner', False, 'solved as joined')
    except drop.Problem as e:
        check('squares 13 µm apart at a corner', 'no copper' in str(e) or 'gap' in str(e), str(e))


def use():
    kp = [sys.executable, '-P', '-m', 'kicad_physics']
    env = dict(os.environ, PYTHONPATH=os.path.join(SKILL, 'scripts'), OMP_NUM_THREADS='1')
    tmp = tempfile.mkdtemp(prefix='kp-use-')
    path = os.path.join(tmp, 'b.json')
    json.dump(board(), open(path, 'w'))

    def run(*args):
        r = subprocess.run(kp + list(args) + ['--board', path], capture_output=True, text=True, env=env, cwd=tmp)
        return r.returncode, (r.stdout + r.stderr).strip()

    for args, words in ((('impedance', '--target', 'abc'), 'CLASS_OR_NET=OHMS'), (('impedance', '--target', 'X=-50'), 'CLASS_OR_NET=OHMS'),
                        (('impedance', '--target', 'X=1000000'), 'between 10 and 500'), (('impedance', '--tol', '-5'), 'percentage'),
                        (('impedance', '--rise', '0'), 'above 0'), (('impedance', 'NOPE'), 'no net matches NOPE'),
                        (('impedance', '--target', 'USB=90d'), 'matches no net class and no net'),
                        (('drop', 'N', '--source', 'TP1', '--load', 'TP2=0'), 'above 0'), (('drop', 'N', '--source', 'TP1', '--load', 'TP2=abc'), 'above 0'),
                        (('drop', 'N', '--source', 'TP1', '--load=TP2=-0.5'), 'above 0'),
                        (('drop', 'N', '--source', 'TP1', '--load', 'TP2=0', '--load', 'TP2=1'), 'above 0'),   # the first is not forgotten
                        (('drop', 'N', '--source', 'TP1', '--load', 'TP2=1', '--dt', '0'), 'between 2 and 100'), (('drop', 'GND', '--source', 'NOPE', '--load', 'TP2=1'), 'no pad NOPE'),
                        (('drop', 'N', '--source', ',', '--load', 'TP2=1'), 'no pad named')):
        code, out = run(*args)
        check(f"kp {' '.join(args)}", code == 1 and words in out and 'Traceback' not in out and len(out.splitlines()) == 1, out[:120])
    helped = subprocess.run(kp + ['drop', '-h'], capture_output=True, text=True, env=env, cwd=tmp).stdout
    check('kp drop -h tells --cell, --drill, --long', all(x in helped for x in ('--cell', '--drill', '--long')), '')
    code, out = run('drop', 'N', '--source', 'TP1', '--load', 'TP2=1', '--drill', '0.001')
    from kicad_physics import picture
    ways = {shape: picture.arranged(*shape) for shape in ((1, 100, 100), (2, 100, 300), (2, 600, 60), (5, 100, 100), (6, 600, 60))}
    check('maps arranged by their shape: tall ones beside each other, long ones below, all on the page', [w[0] for w in ways.values()] == [1, 2, 1, 3, 1]
          and all(k * s * w <= 960 and -(-n // k) * s * h <= 760 for (n, w, h), (k, s) in ways.items()), str(ways))
    steps = [picture.round_steps(v) for v in (0.13, 1, 28.6, 33.6, 99, 1234)]
    check('the numbers at a colour bar: round, four to nine, up to the top', all(4 <= len(s) <= 9 and s[0] == 0 and s[-1] <= v * 1.001 and v - s[-1] <= s[1] for s, v in zip(steps, (0.13, 1, 28.6, 33.6, 99, 1234))), str(steps))
    check('kp drop --drill 0.001', code == 1 and 'between 0.05 and 1' in out and len(out.splitlines()) == 1, out[:100])
    # kc takes the only project open when none is named or near: kp then names it first
    from kicad_physics.__main__ import taken
    import argparse
    bare = tempfile.mkdtemp(prefix='kp-bare-')
    ns = lambda **k: argparse.Namespace(**{'project': None, 'board': None} | k)
    saved = os.environ.pop('KICAD_PROJECT', None)
    t1, t2 = taken(ns(), bare), taken(ns(project='x.kicad_pro'), bare)
    open(os.path.join(bare, 'p.kicad_pro'), 'w').close()
    os.makedirs(os.path.join(bare, 'sub'))
    t3 = taken(ns(), os.path.join(bare, 'sub'))
    if saved is not None:
        os.environ['KICAD_PROJECT'] = saved
    shutil.rmtree(bare, ignore_errors=True)
    check('no project named or near: it says which it read', t1 and not t2 and not t3, f'{t1} {t2} {t3}')
    # pairs that exist but were not looked at are named
    d = board()
    d['tracks'] += [{'net': 'USB_P', 'layer': 'F.Cu', 'w': W, 'a': [0, 3], 'b': [10, 3]}, {'net': 'USB_N', 'layer': 'F.Cu', 'w': W, 'a': [0, 3.4], 'b': [10, 3.4]}]
    d['nets'].update({'USB_P': {'class': 'USB_DIFF', 'profile': None}, 'USB_N': {'class': 'USB_DIFF', 'profile': None}})
    json.dump(d, open(path, 'w'))
    code, out = run('impedance', 'D_*')
    check('pairs left out are named', 'Pairs not checked: USB_P / USB_N (class USB_DIFF)' in out, [l for l in out.splitlines() if 'Pairs' in l][:1])
    # a single-ended target for a pair: done as asked, with the differential value too
    code, out = run('impedance', '--target', '100ohm=50s')
    check('single-ended target on a pair', 'are a pair by their names' in out and 'differential impedance is' in out,
          [l for l in out.splitlines() if 'pair by' in l][:1])
    # a source whose pin takes current in: asked about, with the likelier ones
    d = dboard()
    d['zones'] = [{'net': 'N', 'layer': 'F.Cu', 'outline': rect(0, 0, 20, 2), 'holes': []}]
    d['pads'] = [dict(dpad('U2', 1, 1, 1.0), pin=(8, 'VDDIO')), dict(dpad('U5', 10, 1, 1.0), pin=(9, 'VOUT')), dict(dpad('U6', 19, 1, 1.0), pin=(8, 'VDD'))]
    d['nets'] = {'N': {'class': 'Default', 'profile': None}}
    json.dump(d, open(path, 'w'))
    code, out = run('drop', 'N', '--source', 'U2', '--load', 'U6=0.1')
    check('a source that is an input', code == 0 and 'QUESTION' in out and 'U5.1 (VOUT)' in out, out.splitlines()[0][:160])
    # pads listed with commas, as source, sense and load: as if each were given by itself
    numbers = lambda *args: [l for l in run('drop', 'N', *args)[1].splitlines() if 'mV' in l]
    apart = numbers('--source', 'U5', 'U2', '--sense', 'U6', 'U2', '--load', 'U6=0.1')
    listed = numbers('--source', 'U5.1, U2', '--sense', 'U6,U2.1', '--load', 'U6=0.1')
    check('a list of pads with commas', bool(apart) and len(apart) == len(listed) and apart[0] == listed[0], listed[:1] or run(
        'drop', 'N', '--source', 'U5.1,U2', '--load', 'U6=0.1')[1][:120])
    # the same twice: the same numbers
    a1, a2 = run('drop', 'N', '--source', 'U5', '--load', 'U6=0.1')[1], run('drop', 'N', '--source', 'U5', '--load', 'U6=0.1')[1]
    strip_time = lambda t: [l for l in t.splitlines() if 'mV' in l]
    check('the same twice', strip_time(a1) == strip_time(a2), strip_time(a1)[:1])
    shutil.rmtree(tmp, ignore_errors=True)


# ---- the review's second round; expected values from its own FEM (open region, the board in free space), its line
# simulation, closed forms ----

def zmed(r, kind=None):
    zs = [x['z'] for x in r['samples'] if x.get('z') and (kind is None or x['kind'] == kind)]
    return float(np.median([x.v for x in zs])), float(np.median([x.err for x in zs]))


def review2_z():
    # a plane strip narrower than the field (no plane spans the cut): the board in free space, FEM 56.77 / 52.38 / 51.25
    for Wp, truth in ((0.5, 56.77), (1.0, 52.38), (40, 51.25)):
        d = dump([('cu', 'F.Cu', T), ('d', 0.2, 4.2), ('cu', 'B.Cu', T)], [{'net': 'S', 'layer': 'F.Cu', 'w': 0.35, 'a': [0, 0], 'b': [12, 0]}],
                 [{'net': 'GND', 'layer': 'B.Cu', 'outline': rect(-5, -Wp / 2, 20, Wp / 2), 'holes': []}])
        within(f'plane strip {Wp} mm under the track', *zmed(impedance.check(d, wanted=['100ohm=50s'], jobs=JOBS)), truth)
    # wide tracks: the first cut was narrower than the track and the window with it (FEM 25.47 / 12.01)
    for w, truth in ((8.0, 25.47), (20.0, 12.01)):
        d = dump([('cu', 'F.Cu', T), ('d', 1.6, 4.5), ('cu', 'B.Cu', T)], [{'net': 'S', 'layer': 'F.Cu', 'w': w, 'a': [0, 0], 'b': [12, 0]}],
                 [{'net': 'GND', 'layer': 'B.Cu', 'outline': rect(-5, -300, 20, 300), 'holes': []}])
        within(f'microstrip {w} mm wide', *zmed(impedance.check(d, wanted=['100ohm=50s'], jobs=JOBS)), truth)
    # the board's edge 0.2 / 0.5 mm beside the track: laminate and plane end there (FEM 54.87 / 53.51; it read 50.48)
    for e, truth in ((0.2, 54.87), (0.5, 53.51)):
        w, ye = 2.9, 2.9 / 2 + e
        d = dump([('cu', 'F.Cu', T), ('d', 1.6, 4.5), ('cu', 'B.Cu', T)], [{'net': 'S', 'layer': 'F.Cu', 'w': w, 'a': [0, 0], 'b': [12, 0]}],
                 [{'net': 'GND', 'layer': 'B.Cu', 'outline': rect(-5, -300, 20, ye), 'holes': []}])
        d['edges'] = [[(-5, -300), (20, -300), (20, ye), (-5, ye), (-5, -300)]]
        within(f'board edge {e} mm beside the track', *zmed(impedance.check(d, wanted=['100ohm=50s'], jobs=JOBS)), truth)
    # a pair 1 and 2 mm apart: the differential impedance all the same (FEM 106.83 / 107.41)
    for gap, truth in ((1.0, 106.83), (2.0, 107.41)):
        w = 0.15
        d = dump([('cu', 'F.Cu', T), ('d', 0.1, 4.2), ('cu', 'In1.Cu', 0.0152), ('d', 1.0, 4.2), ('cu', 'B.Cu', T)],
                 [{'net': 'D_P', 'layer': 'F.Cu', 'w': w, 'a': [0, -(gap / 2 + w / 2)], 'b': [12, -(gap / 2 + w / 2)]},
                  {'net': 'D_N', 'layer': 'F.Cu', 'w': w, 'a': [0, gap / 2 + w / 2], 'b': [12, gap / 2 + w / 2]}],
                 [{'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -300, 20, 300), 'holes': []}])
        r = impedance.check(d, wanted=['100ohm=100d'], jobs=JOBS)
        t = next((f[1] for f in report.findings(r, d, 10) if 'runs apart' in f[1]), '')
        m = re.search(r'there it is (\d+) Ω differential \(±([\d.]+)', t)
        check(f'pair {gap} mm apart: its Zdiff', bool(m) and abs(float(m.group(1)) - truth) <= float(m.group(2)) + 0.5, t[-90:])
    # "it matters" by the reflection: the last stretch of a 60 mm line wider (34.6 Ω where 47.4 is wanted); the review's line
    # simulation: 1.23 and 1.18 of the limit (matters), 0.43 and 0.79 (no fault)
    for tr, last, matters in ((100, 3.0, True), (1000, 30.0, True), (100, 1.0, False), (500, 10.0, False)):
        d = dump([('cu', 'F.Cu', T), ('d', 0.1, 4.2), ('cu', 'In1.Cu', 0.0152), ('d', 1.0, 4.2), ('cu', 'B.Cu', T)],
                 [{'net': 'S', 'layer': 'F.Cu', 'w': 0.19, 'a': [0, 0], 'b': [60, 0]}, {'net': 'S', 'layer': 'F.Cu', 'w': 0.32, 'a': [60, 0], 'b': [60 + last, 0]}],
                 [{'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -30, 65 + last, 30), 'holes': []}])
        r = impedance.check(d, wanted=['100ohm=50s'], rise=tr / 1000, jobs=JOBS)
        za = float(np.median([x['z'].v for x in r['samples'] if x.get('z') and x['at'][0] < 58]))
        r = impedance.check(d, wanted=[f'100ohm={za:.2f}s'], rise=tr / 1000, jobs=JOBS)
        off = report.off_target(r, d, 10)
        wgt = off[0][0] if off else 0
        check(f'last {last} mm off at {tr} ps: {"matters" if matters else "no fault"}', (wgt > 1) == matters,
              f'weight {wgt:.2f}; ' + (off[0][1].split(':')[1][:60] if off else ''))
    # a mend where the plane is the cause: under 6 of 16 mm no plane near; and the same answer whatever else is asked
    d = dump([('cu', 'F.Cu', T), ('d', 0.2, 4.3), ('cu', 'In1.Cu', T), ('d', 1.0, 4.3), ('cu', 'In2.Cu', T), ('d', 0.2, 4.3), ('cu', 'B.Cu', T)],
             [{'net': '/CLKIN{slash}EXTAL', 'layer': 'F.Cu', 'w': 0.254, 'a': [0, 0], 'b': [10, 0]},
              {'net': '/CLKIN{slash}EXTAL', 'layer': 'F.Cu', 'w': 0.381, 'a': [10, 0], 'b': [16, 0]},
              {'net': 'OTHER', 'layer': 'F.Cu', 'w': 0.2, 'a': [0, 5], 'b': [16, 5]}],
             [{'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -20, 9.5, 20), 'holes': []},
              {'net': 'GND', 'layer': 'B.Cu', 'outline': rect(-5, -20, 25, 20), 'holes': []}], cls='Default')
    texts = []
    for want in (['CLKIN/EXTAL=50s'], ['/CLKIN/EXTAL=50s', 'OTHER=70s']):
        r = impedance.check(d, wanted=want, rise=0.1, jobs=JOBS)
        texts.append(next(t for _, t, _ in report.off_target(r, d, 10, full=True) if t.startswith('CLKIN')))
    t = texts[0]
    check('a mend by width where the plane is missing: none', 'mend the plane first, not the width' in t and 'kc route' not in t,
          t.splitlines()[2][:200])
    check('the mend is the net\'s own', texts[0].splitlines()[2:] == texts[1].splitlines()[2:], 'same words both times')
    check('all its widths told (--all)', '0.254 mm (10.0 mm), 0.381 mm (6.0 mm)' in t, t[t.find('tracks'):][:60])
    check('three short lines, the details under --all', all(len(x) < 250 for x in report.off_target(r, d, 10)[0][1].splitlines())
          and len(report.off_target(r, d, 10)[0][1].splitlines()) == 3, '')
    # a mend that holds: told with how to lay it
    d = dump([('cu', 'F.Cu', T), ('d', 0.2, 4.3), ('cu', 'In1.Cu', T), ('d', 1.0, 4.3), ('cu', 'B.Cu', T)],
             [{'net': 'CLK', 'layer': 'F.Cu', 'w': 0.2, 'a': [0, 0], 'b': [16, 0]}],
             [{'net': 'GND', 'layer': 'In1.Cu', 'outline': rect(-5, -20, 25, 20), 'holes': []}], cls='Default')
    r = impedance.check(d, wanted=['CLK=50s'], rise=0.1, jobs=JOBS)
    t = report.off_target(r, d, 10)[0][1]
    check('a mend that holds says how to lay it', "kc route 'CLK' --again --width 'CLK=0." in t, t.splitlines()[-1][:200])
    # the same net also on B.Cu, on target there (0.357 mm over its own plane): kc route --width would widen that too
    d = dump([('cu', 'F.Cu', T), ('d', 0.2, 4.3), ('cu', 'In1.Cu', T), ('d', 1.0, 4.3), ('cu', 'In2.Cu', T), ('d', 0.2, 4.3), ('cu', 'B.Cu', T)],
             [{'net': 'CLK', 'layer': 'F.Cu', 'w': 0.2, 'a': [0, 0], 'b': [16, 0]}, {'net': 'CLK', 'layer': 'B.Cu', 'w': 0.357, 'a': [0, 3], 'b': [10, 3]}],
             [{'net': 'GND', 'layer': l, 'outline': rect(-5, -20, 25, 20), 'holes': []} for l in ('In1.Cu', 'In2.Cu')], cls='Default')
    r = impedance.check(d, wanted=['CLK=50s'], rise=0.1, jobs=JOBS)
    t = report.off_target(r, d, 10)[0][1]
    check('a width right on one layer only: no command', 'to lay it' not in t and 'no command does it' in t and 'on F.Cu 0.3' in t,
          t.splitlines()[-1][:200])


def review2_drop():
    rho = drop.RHO_20 * (1 + drop.ALPHA * 5)
    # a slit 30 µm wide and 20 mm long along the 50 x 2 mm strip, finer than the cells and running with the current: answered,
    # solved joined and cut there, the truth between; 20 mm of the strip 1.97 mm wide instead of 2 (its ends add next to nothing)
    d = dboard()
    slit = [[15, 0.43], [35, 0.43], [35, 0.46], [15, 0.46]]
    d['zones'] = [{'net': 'N', 'layer': 'F.Cu', 'outline': [[0, -1], [50, -1], [50, 1], [0, 1]], 'holes': [slit]}]
    d['pads'] = [dpad('TP1', 1, 0, 2), dpad('TP2', 49, 0, 2)]
    r = drop.solve(d, 'N', ['TP1'], [('TP2', ['TP2'], 1.0)])
    exact = rho / T * (23 + 20 / 1.97 - 20 / 2)
    within('a 30 µm slit along the current, finer than the cells', r['drop']['TP2'] * 1e3, r['err']['TP2'] * 1e3, exact * 1e3,
           f", cells {r['cell']:.4f} mm, {len(r['gaps'])} hold it")
    check('  ... bounded, not refused', bool(r.get('gapped')), str(r.get('gapped')))
    # a via KiCad gives a drill of 0.00001 mm: solved as 0.1, and said so
    circle = lambda R: [[R * np.cos(a), R * np.sin(a)] for a in np.linspace(0, 2 * np.pi, 720, endpoint=False)]
    rim = lambda p, layer='F.Cu': [dpad(f'{p}{k}', 14.4 * np.cos(2 * np.pi * k / 24), 14.4 * np.sin(2 * np.pi * k / 24), 1.0, layer)
                                   for k in range(24)]
    d = dboard()
    d['zones'] = [{'net': 'N', 'layer': l, 'outline': circle(15), 'holes': []} for l in ('F.Cu', 'B.Cu')]
    d['vias'] = [{'net': 'N', 'at': [0, 0], 'd': 0.45, 'drill': 1e-5, 'layers': ['F.Cu', 'B.Cu']}]
    d['pads'] = rim('F') + rim('B', 'B.Cu') + [dpad('PF', 5, 0, 0.3), dpad('PB', 5, 0, 0.3, 'B.Cu')]
    r = drop.solve(d, 'N', [f'F{k}' for k in range(24)], [('B', [f'B{k}' for k in range(24)], 1.0)], sense=['PF', 'PB'], cell=0.05)
    exact = (1.51 + T) * rho / (np.pi * (0.075 ** 2 - 0.05 ** 2)) + rho / T / np.pi * np.log(5 / 0.05)
    got = r['sense']['PB.1'] - r['sense']['PF.1']
    words = drop.text(r, dict(d, board='b'), 'N', ['F0'], [('B', ['B0'], 1.0)], ['PF', 'PB'], set())[0]
    check('a via drilled 0.00001 mm: 0.1 assumed, said', abs(got / exact - 1) < 0.01 and 'drilled 0.1 mm' in words,
          f'{100 * (got / exact - 1):+.2f} % against 0.1 mm; ' + words[words.find('vias whose'):][:80])
    # a time limit: three cell sizes, then it stops with what it has and says so
    old, drop.LONG = drop.LONG, 0.5
    d = dboard()
    d['zones'] = [{'net': 'N', 'layer': 'F.Cu', 'outline': rect(0, 0, 3, 3) + [], 'holes': []},
                  {'net': 'N', 'layer': 'F.Cu', 'outline': rect(3, 1.5 - 0.02, 6, 1.5 + 0.02), 'holes': []},
                  {'net': 'N', 'layer': 'F.Cu', 'outline': rect(6, 0, 9, 3), 'holes': []}]
    d['pads'] = [dpad('S', 1.5, 1.5, 1.0), dpad('L', 7.5, 1.5, 1.0)]
    t0 = time.time()
    r = drop.solve(d, 'N', ['S'], [('L', ['L'], 1.0)])
    drop.LONG = old
    check('a time limit: stops, says so', bool(r['note']) and 'take about' in r['note'] and time.time() - t0 < 60,
          f"{time.time() - t0:.0f} s: {r['note']}")


# ---- kp calc: expected values from the sources in references/calc.md, never from the command itself ----

def calc():
    mil, near = 0.0254, lambda name, v, want, rel, unit='': check(name, abs(v - want) <= rel * want, f'{v:.4g}{unit}, source {want:g}: {100 * (v - want) / want:+.1f} %')
    # current: the fits' own examples, simulations and measurements by Brooks and Adam, examples of IPC-2221
    near('2152, universal chart: 10 A, 20 K (smps.us)', kcalc.area_2152(10, 20) / mil ** 2, 513.1, 0.001, ' sq mil')
    near('and back', kcalc.amps_2152(513.1 * mil ** 2, 20), 10, 0.001, ' A')
    for w, th, amps, dt in ((200, 2.7, 12, 24.9), (5, 1.35, 1, 25), (5, 1.35, 2, 100)):
        near(f'2152, Brooks-Adam: {w} mil, {th} mil thick, +{dt} K (their simulation)', kcalc.amps_brooks(w * mil, dt, th * mil), amps, 0.03, ' A')
        near('and back', kcalc.width_brooks(kcalc.amps_brooks(w * mil, dt, th * mil), dt, th * mil), w * mil, 1e-6, ' mm')
    near('2221 outer: 2 A, 10 K (Circuit Digest)', kcalc.area_2221(2, 10, False) / mil ** 2, 42.2, 0.01, ' sq mil')
    near('2221 inner: 5 A, 10 K (Jouppi)', kcalc.area_2221(5, 10, True) / mil ** 2, 390, 0.005, ' sq mil')
    near('2221 there and back', kcalc.amps_2221(kcalc.area_2221(5, 10, True), 10, True), 5, 1e-6, ' A')
    near('a contact at 0.4 V (Falcon): 1320 K from 290 K', kcalc.own_heat(0.4, 290) + 290, 1320, 0.01, ' K')
    # vias: Johnson's measurements of a 0.010 in via, planes 0.040 in apart, return via at s; LaMeres' simulated capacitances
    for s, nh in ((0.017, 0.46), (0.02, 0.54), (0.03, 0.76), (0.06, 1.07), (0.09, 1.25), (0.12, 1.41)):
        near(f'via inductance, return {s} in away (measured)', kcalc.via_nh(0.040 * 25.4, 0.010 * 25.4, s * 25.4), nh, 0.11, ' nH')
    parts = [c / kcalc.via_pf(44 * mil, 2 * pad * mil, 2 * gnd * mil, 4.3) for gnd, pad, c in
             ((23, 10, 0.233), (23, 15, 0.265), (23, 20, 0.311), (18, 10, 0.212), (18, 14, 0.243), (14, 10, 0.193))]
    lo, hi = kcalc.C_RANGE
    check('via capacitance: six simulated ones in the range told', all(lo <= x <= hi for x in parts) and lo > 0.8 * min(parts) and hi < 1.1 * max(parts),
          ', '.join(f'{x:.2f}' for x in parts) + f' of the formula, told {lo}-{hi}')
    near('via resistance: 0.3 mm, 25 µm, 1.6 mm (by hand: 1.72e-8 x 1.6e-3 / 2.5525e-8, +1.97 % at 25 °C)',
         kcalc.RHO_25 * 1.6 / kcalc.barrel(0.3, 0.025) * 1000, 1.0994, 0.001, ' mΩ')
    # spacing: the whole table, row by row as the sources print it (B: Altair, Altium; C: Altium, KiCad)
    volts = (15, 30, 50, 100, 150, 170, 250, 300, 500)
    old = '''0.05 0.1 0.1 0.05 0.13 0.13 0.13 | 0.05 0.1 0.1 0.05 0.13 0.25 0.13 | 0.1 0.6 0.6 0.13 0.13 0.4 0.13 | 0.1 0.6 1.5 0.13 0.13 0.5 0.13
        | 0.2 0.6 3.2 0.4 0.4 0.8 0.4 | 0.2 1.25 3.2 0.4 0.4 0.8 0.4 | 0.2 1.25 6.4 0.4 0.4 0.8 0.4 | 0.2 1.25 12.5 0.4 0.4 0.8 0.8 | 0.25 2.5 12.5 0.8 0.8 1.5 0.8'''
    new = '''0.05 0.1 0.1 0.075 0.075 0.13 0.13 0.13 | 0.05 0.1 0.1 0.075 0.075 0.13 0.25 0.25 | 0.1 0.64 0.64 0.3 0.13 0.13 0.4 0.8
        | 0.1 0.64 1.5 0.3 0.13 0.13 0.5 1 | 0.2 0.64 3.2 0.8 0.4 0.4 0.8 1.6 | 0.2 1.25 3.2 0.8 0.4 0.4 0.8 1.6 | 0.2 1.25 6.4 0.8 0.4 0.4 0.8 1.6
        | 0.2 1.25 12.5 0.8 0.4 0.4 0.8 1.6 | 0.25 2.5 12.5 1.6 0.8 0.8 1.5 3'''
    for name, table, text, per in (('B', kcalc.TABLE_B, old, (0.0025, 0.005, 0.025, 0.00305, 0.00305, 0.00305, 0.00305)),
                                   ('C', kcalc.TABLE_C, new, (0.0025, 0.005, 0.025, 0.00305, 0.00305, 0.00305, 0.00305, 0.0061))):
        cols = sorted(table, key=lambda k: table[k][0][1])
        rows = [[float(x) for x in row.split()] for row in text.split('|')]
        wrong = [(table[k][0], v) for v, row in zip(volts, rows) for k, want in zip(cols, row) for x in (v, v - 0.5) if kcalc.spacing_mm(table, k, x) != want]
        wrong += [(table[k][0], 1500) for k, last, p in zip(cols, rows[-1], per) if abs(kcalc.spacing_mm(table, k, 1500) - last - 1000 * p) > 1e-9]
        check(f'IPC-2221{name}, table 6-1', len(cols) == len(per) and not wrong, f'{len(cols)} columns; differing: {wrong}')
    near('2221C: 580 V inner (Altium)', kcalc.spacing_mm(kcalc.TABLE_C, kcalc.INNER, 580), 0.45, 1e-6, ' mm')
    # impedance: a review's open-region FEM; Cohn's exact striplines; delays
    copper, lam = lambda n, t: {'kind': 'copper', 'layer': n, 't': t}, lambda t, er: {'kind': 'dielectric', 't': t, 'sub': [{'t': t, 'er': er}]}
    w, _ = kcalc.width_for(([copper('F', 0.035), lam(1.6, 4.5), copper('B', 0.035)], 'F', ['B'], None, 50))
    near('50 Ω on 1.6 mm (FEM)', w, 2.944, 0.01, ' mm')
    thin = [copper('A', 0.035), lam(0.5, 4.0), copper('S', 1e-6), lam(0.5, 4.0), copper('B', 0.035)]
    w, _ = kcalc.width_for((thin, 'S', ['A', 'B'], 0.2, 2 * cohn(0.3, 0.2, 1.0, 4.0)[1]))
    near('width of a stripline pair (Cohn, exact)', w, 0.3, 0.01, ' mm')
    near('its delay (exact: √εr / c)', kcalc.solved(thin, 'S', ['A', 'B'], 0.3, 0.2)[1], 6.6713, 0.001, ' ps/mm')
    # Hammerstad and Jensen's effective permittivity of a thin microstrip, u = 2, εr 4.45
    u, er = 2.0, 4.45
    a = 1 + np.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + np.log(1 + (u / 18.1) ** 3) / 18.7
    ee = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * 0.564 * ((er - 0.9) / (er + 3)) ** 0.053)
    near('delay of a microstrip (Hammerstad-Jensen)', kcalc.solved([copper('S', 1e-6), lam(0.2, er), copper('B', 0.035)], 'S', ['B'], 0.4, None)[1],
         float(np.sqrt(ee)) / 0.299792458, 0.003, ' ps/mm')
    a0, a1 = kcalc.lengths(1.0, 165 / 25.4)
    near('a sixth of 1 ns at 165 ps/inch', a0, 25.4 * 1000 / 165 / 6, 1e-6, ' mm')
    near('its whole mismatch: as kp impedance has it', a1, report.short_below([{'rise': (1000, '', True), 'delay': 165 / 25.4}])[0], 1e-6, ' mm')
    # kp drop --dt: a strip 1 mm wide and 30 mm long between two plates; a short one; layers joined by one via
    def plates(w, long, amps, turn=0.0):
        ring = [[0, -5], [10, -5], [10, -w / 2], [10 + long, -w / 2], [10 + long, -5], [20 + long, -5], [20 + long, 5], [10 + long, 5], [10 + long, w / 2], [10, w / 2], [10, 5], [0, 5]]
        c, s = np.cos(turn), np.sin(turn)
        move = lambda x, y: [c * x - s * y, s * x + c * y]
        d = dboard()
        d['zones'] = [{'net': 'N', 'layer': 'F.Cu', 'outline': [move(*q) for q in ring], 'holes': []}]
        d['pads'] = [dpad('S', *move(3, 0), 2.0), dpad('L', *move(17 + long, 0), 2.0)]
        return d, drop.solve(d, 'N', ['S'], [('L', ['L'], amps)])
    def own(long, w, amps, feed):
        """The hottest of a bar whose resistance grows with its heat, over ends at `feed`: k y'' = -J² ρ (1 + a y), solved by hand;
        k = L T / ρ by Wiedemann and Franz"""
        rho, a = 1.754e-8, 0.00393 / 1.01965
        m = amps / (w * T * 1e-6) * np.sqrt(rho * a / (2.45e-8 * 298 / rho))
        return (1 / a + feed) / np.cos(m * long * 1e-3 / 2) - 1 / a - feed

    for turn in (0.0, np.pi / 4, 0.3):
        d, r = plates(1.0, 30, 4.0, turn)
        f = kcalc.narrow(r, d, 'N', 20)
        x = f['narrow'][0] if f['narrow'] else {'w': 0, 'amps': 0, 'length': 0, 'heat': 0}
        by_hand = own(30, 1.0, 4.0, x.get('feed', 0))
        check(f'a strip 1 x 30 mm, 4 A, turned {np.degrees(turn):.0f}°', len(f['narrow']) == 1 and abs(x['w'] - 1) < 0.02 and abs(x['amps'] - 4) < 0.12 and
              abs(x['length'] - 30) < 1.5 and abs(x['heat'] - by_hand) < 0.06 * by_hand,
              f"{len(f['narrow'])} place: {x['w']:.3f} mm, {x['amps']:.2f} A, {x['length']:.1f} mm long, {x['heat']:.1f} K by itself (by hand {by_hand:.1f})")
    d, r = plates(1.0, 30, 2.0)      # 2152 lets 1 mm carry 2.8 A at 20 K
    f = kcalc.narrow(r, d, 'N', 20)
    check('the same at 2 A: enough', not f['narrow'] and not f['short'] and abs(f['tightest']['w'] - 1) < 0.02, f"{100 * f['tightest']['load']:.0f} % of its limit")
    d, r = plates(1.0, 2, 4.0)
    f = kcalc.narrow(r, d, 'N', 20)
    check('a neck 2 mm long: no fault', not f['narrow'] and len(f['short']) == 1 and abs(f['short'][0]['length'] - 2) < 0.4 and
          abs(f['short'][0]['heat'] - own(2, 1.0, 4.0, 0)) < 0.05, ', '.join(f"{x['length']:.1f} mm, {x['heat']:.2f} K by itself (by hand 0.27)" for x in f['short'])[:160])
    # a neck 0.3 x 6 mm behind a track of 2.2 mm (its own rise at 3 A by the chart 9.5 K): under 20 K by itself, over with what feeds it;
    # behind 1.9 mm: only the neck is too narrow, not the track; behind 1.0 mm (3 A want 1.13): both
    def behind(w, neck=0.3, long=6, amps=3.0, layer2=False):
        d = dboard()
        d['zones'] = [{'net': 'N', 'layer': 'F.Cu', 'outline': q, 'holes': []} for q in
                      (rect(0, -w / 2, 40, w / 2), rect(40, -neck / 2, 40 + long, neck / 2), rect(40 + long, -4, 52 + long, 4))]
        d['pads'] = [dpad('S', 1, 0, 0.8 * w), dpad('L', 48 + long, 0, 2.0)]
        if layer2:       # the neck fed through a via from the track on the other layer
            d['zones'][0].update(layer='B.Cu', outline=rect(0, -w / 2, 40.6, w / 2))
            d['zones'].append({'net': 'N', 'layer': 'F.Cu', 'outline': rect(39.4, -3, 40, 3), 'holes': []})
            d['vias'] = [{'net': 'N', 'at': [39.8, 0], 'd': 0.7, 'drill': 0.4, 'layers': ['F.Cu', 'B.Cu']}]
            d['pads'][0] = dpad('S', 1, 0, 0.8 * w, layer='B.Cu')
        f = kcalc.narrow(r := drop.solve(d, 'N', ['S'], [('L', ['L'], amps)]), d, 'N', 20, amps)
        return f, kcalc.narrow_text(r, d, 'N', 20, amps)
    for layer2 in (False, True):
        f, text = behind(2.2, layer2=layer2)
        x = (f['narrow'] or f['short'])[0]
        check(f"a neck fed by a warm track{' through a via' if layer2 else ''}", len(f['narrow']) == 1 and abs(x['feed'] - 9.5) < 0.8 and abs(x['heat'] - own(6, 0.3, 3.0, 9.5)) < 1.5
              and abs(x['length'] - 6) < 0.6 and 'at its ends +' in text, f"{x['feed']:.1f} K (source 9.5) + {x['heat']:.1f} K (by hand {own(6, 0.3, 3.0, 9.5):.1f})")
    f, text = behind(8.0)
    check('the same neck between wide copper: no fault', not f['narrow'] and len(f['short']) == 1 and f['short'][0]['feed'] < 3.5, text.splitlines()[1][:200])
    f, text = behind(1.9)
    check('behind a track within its limit: only the neck', len(f['narrow']) == 1 and abs(f['narrow'][0]['length'] - 6) < 0.6, text.splitlines()[1][:200])
    f, text = behind(1.0)
    check('behind a track over its limit: both, no neck', len(f['narrow']) == 1 and f['narrow'][0]['length'] > 40 and not f['narrow'][0]['enough'] and 'make it 1.13 mm' in text,
          text.splitlines()[1][:200])
    # what a short neck needs: 0.5 x 8 mm at 5 A; the width told, put in the closed form, gives the rise asked
    f, text = behind(12.0, neck=0.5, long=8, amps=5.0)
    x = f['narrow'][0]
    got = x['feed'] + own(8, x['enough'], 5.0, x['feed'])
    check('the width a short neck needs', abs(got - 20) < 1.2 and x['enough'] < 0.3 * x['want'][1] and 'will do' in text,
          f"{x['enough']:.2f} mm: {got:.1f} K by hand, 20 asked; a long track {x['want'][1]:.2f}")
    d = dboard()
    d['tracks'] = [{'net': 'N', 'layer': 'F.Cu', 'w': 3.0, 'a': [0, 0], 'b': [15, 0]}, {'net': 'N', 'layer': 'B.Cu', 'w': 3.0, 'a': [15, 0], 'b': [30, 0]}]
    d['vias'] = [{'net': 'N', 'at': [15, 0], 'd': 0.6, 'drill': 0.3, 'layers': ['F.Cu', 'B.Cu']}]
    d['pads'] = [dpad('S', 0, 0, 2.0), dpad('L', 30, 0, 2.0, layer='B.Cu')]
    f = [kcalc.narrow(drop.solve(d, 'N', ['S'], [('L', ['L'], i)]), d, 'N', 20) for i in (4.0, 1.5)]
    check('one via at 4 A over the cautious limit, at 1.5 A not', len(f[0]['vias']) == 1 and abs(f[0]['vias'][0][0] - 4) < 0.01 and not f[0]['narrow'] and not f[1]['vias'],
          str(f[0]['vias']))
    # what it refuses, each in one line; and that an answer names its assumptions
    kp = [sys.executable, '-P', '-m', 'kicad_physics', 'calc']
    env = dict(os.environ, PYTHONPATH=os.path.join(SKILL, 'scripts'), OMP_NUM_THREADS='1')
    for args, words in (('current 40', 'charts end there'), ('current 3 --dt 200', 'between 2 and 100'), ('current', 'give amperes'), ('via --drill 300', 'between 0.05 and 6'),
                        ('via --drill 0.3 --return 0.2', 'more than the via'), ('impedance 200 --h 0.1', 'at 0.075 mm it is'), ('impedance 50 --er 4.2', '--h MM too'),
                        ('impedance 50 --width 0.2 --h 0.1', 'leave out'), ('spacing 9000', 'and 5000'), ('current --width -1', 'between 0.02'), ('current 0', 'A between'), ('current 3 --dt 0', 'between 2'),
                        ('current 3 --cu 0', 'between 0.009'), ('via --drill 0.3 --plating 0', '--plating 0'), ('via --drill 0.3 --length 0', '--length 0'),
                        ('via --drill 0.3 --return 0', '--return 0'), ('via --drill 0.3 --pad 0.6 --clear 0.9 --er 0', '--er 0'), ('via --drill 0.3 --count 0', '--count 0'),
                        ('via --drill 0.3 --pad 0.6', 'go together'), ('impedance 50 --h 0.2 --er 0', '--er 0'), ('impedance 50 --h 0', '--h 0'), ('impedance 0 --h 0.2', '0: Ω'),
                        ('impedance 50 --h 0.2 --h2 0', '--h2 0'), ('impedance 50 --h 0.2 --rise 0', '--rise 0'), ('impedance 90 --pair --gap 0 --h 0.2', '--gap 0'),
                        ('impedance 50 --h 0.2 --h2 0.2 --mask 0.02', 'outer layer'), ('spacing 48 --altitude -50', '--altitude -50'), ('spacing 0', 'V between'),
                        ('impedance 50 --board /no/such.json', 'No such file')):
        r = subprocess.run(kp + args.split(), capture_output=True, text=True, env=env)
        out = (r.stdout + r.stderr).strip()
        check(f'kp calc {args}', r.returncode == 1 and words in out and len(out.splitlines()) == 1, out[:140])
    for args, words in (('current 3', ('ASSUMED', '20 K', '35 µm', 'IPC-2221', 'not read', 'polyimide')), ('spacing 230 --rms', ('325.3 V', 'NO SAFETY STANDARD', '62368')),
                        ('current 25', ('EXTRAPOLATED',)), ('via --drill 0.3 --pad 0.9 --clear 0.8', ('no formula',))):
        out = subprocess.run(kp + args.split(), capture_output=True, text=True, env=env).stdout
        check(f'kp calc {args}: says', all(x in out for x in words) and len(out.splitlines()) <= 7, out.splitlines()[0][:140])


# ---- kp power: an invented motor board; what is expected are sums by hand (squares of copper x sheet resistance), never the command's own ----

MOTOR = """
[limits]
rise = 10
[path.logic]                 # flows in every case
way = ["VBAT", "F1", "VB"]
source = "J1"
loads = { U2 = "2 A, 5 A for 10 ms" }
volts = 12
[path.drive]
case = "drive"
way = ["VBAT", "F1", "VB", "Q1", "PH"]
back = ["LS", "R1", "GND"]
source = "J1"
loads = { J2 = "1 A" }
returns = { J2 = "Q2" }
volts = 12
[path.brake]
case = "brake"
way = ["PH", "Q1", "VB"]
back = ["GND", "R1", "LS"]
source = "J2"
loads = { U2 = "3 A" }
returns = { J2 = "Q2" }
volts = 12
"""


def motor():
    """Strips of copper 2 mm wide between pads as wide, so that a current goes through whole squares; {net: squares between its pads}
      VBAT: J1.1 23 F1.1    VB: F1.2 23 Q1.D 23 U2.1    PH: Q1.S 23 J2.1    LS: Q2.S 23 R1.1    GND: R1.2 23 U2.2 23 J1.2, all on F.Cu"""
    pads, zones = [], []

    def strip(net, y, *ends, layer='F.Cu'):
        zones.append({'net': net, 'layer': layer, 'outline': rect(0, y - 1, 48 * (len(ends) - 1) + 2, y + 1), 'holes': []})
        pads.extend(pad(end, net, 1 + 48 * k, y, 2, layer) for k, end in enumerate(ends))
    strip('VBAT', 0, 'J1.1', 'F1.1')
    strip('VB', 10, 'F1.2', 'Q1.3', 'U2.1')
    strip('PH', 20, 'Q1.2', 'J2.1')
    strip('LS', 30, 'Q2.2', 'R1.1')
    strip('GND', 40, 'R1.2', 'U2.2', 'J1.2')
    pads += [pad('Q1.1', 'GATE', 60, 60, 1), pad('Q2.3', 'PH2', 70, 60, 1)]
    return dump([('cu', 'F.Cu', T), ('d', 1.5, 4.3), ('cu', 'B.Cu', T)], [], zones, pads) | {'parts': {p['ref']: {'value': '', 'footprint': '', 'about': '', 'dnp': False} for p in pads}}


def pad(end, net, x, y, s, layer='F.Cu', kind=5, name='', drill=0):
    ref, num = end.split('.')
    p = dpad(ref, x, y, s, layer, drill) | {'num': num, 'net': net}
    return p | {'pin': [kind, name or {'Q1': 'GSD', 'Q2': 'GSD'}.get(ref, '   ')[int(num) - 1].strip()]}


def powered(text, d, **more):
    """kp power's answer for a file of this text, and its folder"""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'x.power.toml')
        open(path, 'w').write(text)
        a = power.check(d, powerfile.read(path), tmp, jobs=JOBS, **more)
        power.written(a, path, tmp)
        return a, power.text(a, path, tmp), sorted(os.listdir(tmp)), json.load(open(os.path.join(tmp, 'power.json')))


def power_file():
    skill = os.path.join(SKILL, 'scripts')
    r = subprocess.run([sys.executable, '-S', '-c', f"import sys; sys.path.insert(0, {skill!r}); from kicad_physics import powerfile, supplies; print('numpy' in sys.modules)"], capture_output=True, text=True)
    check('the reader needs the standard library only', r.stdout.strip() == 'False', r.stdout + r.stderr[-300:])
    d = motor()

    def bound(text, pads=None):
        with tempfile.NamedTemporaryFile('w', suffix='.power.toml') as f:
            f.write(text)
            f.flush()
            return powerfile.bind(powerfile.read(f.name), pads or d['pads'])

    def refuses(name, text, words):
        try:
            bound(text)
            check(name, False, 'taken')
        except powerfile.Problem as e:
            check(name, words in str(e), str(e))
    one = lambda more: '[path.a]\nway = "VB"\nsource = "F1"\nloads = { U2 = 1 }\n' + more
    refuses('a misspelt word', one('soruce = "J1"'), 'source?')
    refuses('a bare ?', '[path.a]\nway = "VB"\nsource = ?', 'quotes')
    refuses('a peak without its time', '[path.a]\nway = "VB"\nsource = "F1"\nloads = { U2 = "1 A, 3 A" }', 'how long')
    refuses('a way that ends at a part', '[path.a]\nway = ["VB", "F1"]\nsource = "F1"\nloads = { U2 = 1 }', 'the part between each two')
    refuses('two parts as one load', '[path.a]\nway = "VB"\nsource = "F1"\nloads = { "U2,U3" = 1 }', 'pads of one part')

    with open(os.path.join(SKILL, 'references', 'power.md')) as f:
        example = f.read().split('```toml\n')[1].split('```')[0]
    b = bound(example)
    check('the example of references/power.md is a valid file', len(b.broken) == 5 and b.cases == ['drive', 'brake'], str(b.broken[:1]))
    b = bound(MOTOR)
    flows = {x.path.name: {net: {d['pads'][c[0]]['ref']: a.peak for c, a in ends.items()} for net, ends in x.nets.items()} for x in b.drawn}
    check('a chain through fuse, MOSFET and shunt, there and back', not b.broken and not b.questions and flows['drive'] ==
          {'VBAT': {'J1': 1, 'F1': -1}, 'VB': {'F1': 1, 'Q1': -1}, 'PH': {'Q1': 1, 'J2': -1}, 'LS': {'Q2': 1, 'R1': -1}, 'GND': {'R1': 1, 'J1': -1}}, str(flows['drive']))

    def told(name, words, change=None, text=MOTOR, what='broken'):
        pads = [dict(p) for p in d['pads']]
        for p in pads:
            (change or (lambda p: None))(p)
        got = getattr(bound(text, pads), what)
        check(name, any(words in why for _, why in got), str(got))
    told('a net renamed', 'VB is gone; F1 and Q1 are on VMOT now', lambda p: p['net'] == 'VB' and p.update(net='VMOT'))
    told('a pad that went to another net', 'U2.1 is on EN, the file says VB', lambda p: (p['ref'], p['num']) == ('U2', '1') and p.update(net='EN'), one('').replace('U2 =', '"U2.1" ='))
    told('a part that is gone', 'no part F1', lambda p: p['ref'] == 'F1' and p.update(ref='F2'))
    told('a MOSFET whose gate and drain have changed places', 'by its gate only', lambda p: p['ref'] == 'Q1' and p['num'] in '13' and p.update(net={'1': 'VB', '3': 'GATE'}[p['num']]))
    told('amps that are open', 'how many amps does U2 draw', text=one('').replace('= 1 ', '= "?" '), what='questions')
    told('a source without a ground pad', 'F1 is on no ground net', text=one(''), what='questions')
    told('a load without one', 'where does the current of J2 go on', text=MOTOR.replace('returns = { J2 = "Q2" }', ''), what='questions')

    n = powerfile.needs(b, d['pads'], copper=(T, T / 2))
    w = max(sums.area_2152(3, 10) / T, sums.width_brooks(3, 10, T))
    check('needs: the case with the most', n['VBAT']['cont'] == 3 and n['VBAT']['peak'] == 6 and n['PH']['cont'] == 3 and abs(n['VBAT']['width'][0] - w) < 1e-9 and
          n['VBAT']['vias'] == int(np.ceil(3 / sums.amps_2152(sums.barrel(0.3, 0.025), 10))), str({k: v for k, v in n['VBAT'].items() if k != 'ends'}))
    ends = {e['part']: e for e in n['VB']['ends']}
    check('needs: a branch has its own amps and width', ends['Q1']['cont'] == 3 and ends['U2']['cont'] == 5 and ends['Q1']['width'][0] < ends['U2']['width'][0], str(ends['Q1']))
    # Onderdonk's own form: I = A sqrt(log10(1 + dT / (234 + Ta)) / (33 t)), A in circular mils
    circ = 1 / (np.pi / 4 * sums.MIL2)
    own = sums.pulse_density(100, 0.01)
    check("a short pulse, against Onderdonk's constants of 1928", abs(own / (circ * np.sqrt(np.log10(1 + 100 / 259) / 0.33)) - 1) < 0.03, f'{own:.0f} A/mm² for 10 ms and 100 K')
    check('and back', abs(sums.pulse_heat(own, 0.01) - 100) < 1e-6, '')

    # a linear regulator taken for a load: the current comes back from what it feeds
    d3 = motor()
    d3['pads'] = [pad('J1.1', '+5V', 0, 0, 1), pad('J1.2', 'GND', 0, 3, 1), pad('U1.1', '+5V', 5, 0, 1, kind=8, name='VIN'), pad('U1.2', 'GND', 5, 3, 1, kind=8, name='GND'),
                  pad('U1.3', '+3V3', 9, 0, 1, kind=9, name='VOUT'), pad('U2.1', '+3V3', 15, 0, 1, kind=8, name='VDD'), pad('U2.2', 'GND', 15, 3, 1, kind=8, name='VSS')]
    d3.update(zones=[], tracks=[], nets={p['net']: {'class': 'Default', 'profile': None} for p in d3['pads']}, parts={p['ref']: {'value': '', 'about': 'LDO', 'footprint': '', 'dnp': False} for p in d3['pads']})
    names = supplies.Netlist(d3)
    b = bound('[path.a]\nway = "+5V"\nsource = "J1"\nloads = { U1 = 1 }\n', d3['pads'])
    asked = list(names.misread(b.drawn[0].path))
    b = bound(names.draft(), d3['pads'])
    check('a linear regulator is a part of the way', len(asked) == 1 and '"+5V", "U1", "+3V3"' in asked[0] and [x.path.way for x in b.drawn] == [('+5V', ('U1',), '+3V3')] and not list(names.misread(b.drawn[0].path)), str(asked))

    # the draft of a buck behind a fuse
    d2 = motor()
    d2['pads'] = [pad('J1.1', 'VIN', 0, 0, 1), pad('J1.2', 'GND', 0, 3, 1), pad('F1.1', 'VIN', 5, 0, 1), pad('F1.2', 'VIN_F', 9, 0, 1), pad('U1.1', 'VIN_F', 15, 0, 1, kind=8, name='VIN_1'),
                  pad('U1.2', 'SW', 18, 0, 1, kind=9, name='SW_2'), pad('U1.3', 'GND', 15, 3, 1, kind=8, name='GND_3'), pad('L1.1', 'SW', 22, 0, 1), pad('L1.2', '+5V', 26, 0, 1),
                  pad('U3.1', '+5V', 33, 0, 1, kind=8, name='VDD'), pad('U3.2', 'GND', 33, 3, 1, kind=8, name='VSS'), pad('C1.1', '+5V', 30, 0, 1), pad('C1.2', 'GND', 30, 3, 1),
                  pad('Q9.1', '+3V3', 40, 0, 1), pad('U4.1', '+3V3', 44, 0, 1, kind=8, name='VDD')]
    d2.update(zones=[], tracks=[], nets={p['net']: {'class': 'Default', 'profile': None} for p in d2['pads']}, parts={p['ref']: {'value': '', 'about': '', 'footprint': '', 'dnp': False} for p in d2['pads']})
    names = supplies.Netlist(d2)
    draft = names.draft()
    b = bound(draft, d2['pads'])
    ways = {x.path.name: (x.path.way, x.path.source.part, [e.part for e, _ in x.path.loads]) for x in b.drawn}
    check('the draft: a fuse and a buck converter found, and no amps', ways == {'VIN_F': (('VIN', ('F1',), 'VIN_F'), 'J1', ['U1']), '5V': (('SW', ('L1',), '+5V'), 'U1', ['U3'])}
          and all(a == (None, None, 0) for p in b.drawn for _, a in p.path.loads) and any('which part feeds +3V3' in q for _, q in b.questions) and not b.broken, str(ways))


def power_behind():
    """Copper behind a part that passes current on, of which the file says nothing: J1 feeds U1 from +5V, and F16 (or another part) goes on from there to the plug J5"""
    FILE = '[path.5V]\nway = "+5V"\nsource = "J1"\nloads = { U1 = 0.5 }\n'

    def sense(width, part='F16', value='0.5A PTC', text=FILE, about='', stub=None):
        """5V_SENS: 30 mm of track from the part to J5, and as much to the test point TP1, 0.1 mm wide, which no current takes"""
        x = motor()
        x['zones'] = [{'net': '+5V', 'layer': 'F.Cu', 'outline': rect(0, -2, 20, 2), 'holes': []}, {'net': 'GND', 'layer': 'B.Cu', 'outline': rect(0, -2, 60, 12), 'holes': []}]
        x['tracks'] = [{'net': '5V_SENS', 'layer': 'F.Cu', 'w': width, 'a': [24, 0], 'b': [54, 0]}, {'net': '5V_SENS', 'layer': 'F.Cu', 'w': 0.1, 'a': [24, 0], 'b': [24, 30]}]
        x['pads'] = [pad('J1.1', '+5V', 1, 0, 2), pad('J1.2', 'GND', 1, 6, 2, drill=1.0), pad('U1.1', '+5V', 10, 0, 2, kind=8, name='VDD'), pad('U1.2', 'GND', 10, 6, 2, kind=8, name='VSS', drill=1.0),
                     pad(f'{part}.1', '+5V', 19, 0, 2), pad(f'{part}.2', '5V_SENS', 24, 0, 2), pad('J5.1', '5V_SENS', 54, 0, 2), pad('J5.2', 'GND', 54, 6, 2, drill=1.0), pad('TP1.1', '5V_SENS', 24, 30, 1)]
        if stub:
            x['zones'][0]['outline'] = rect(0, -2, 11, 2)
            x['tracks'] = [{'net': '+5V', 'layer': 'F.Cu', 'w': stub, 'a': [10, 0], 'b': [41, 0]}, {'net': '5V_SENS', 'layer': 'F.Cu', 'w': width, 'a': [45, 0], 'b': [54, 0]}]
            x['pads'][4:6] = [pad(f'{part}.1', '+5V', 41, 0, 2), pad(f'{part}.2', '5V_SENS', 45, 0, 2)]
        x['vias'] = []
        x['parts'] = {r: {'value': '', 'about': '', 'footprint': '', 'dnp': False} for r in ('J1', 'U1', 'J5', 'TP1')} | {part: {'value': value, 'about': about, 'footprint': '', 'dnp': False}}
        x['nets'] = {n: {'class': 'Default', 'profile': None} for n in ('+5V', 'GND', '5V_SENS')}
        return x, text and powered(text, x)
    asks = lambda r: [l for l in r[1].splitlines() if l.startswith('QUESTION')]
    kelvin = lambda text: float(re.search(r'\+(\d+) K, limit 100', text)[1])

    # 4 A for 0.2 s through 0.25 mm x 35 µm: J = 4 / 0.00875 = 457 A/mm²; x = 0.00393 x 1.72e-5 x 457² x 0.2 / 3.45e-3 = 0.819;
    # (1 / 0.00393 + 5) (e^0.819 - 1) = 259.5 x 1.268 = 329 K. Its 30 mm are too long for the ends to cool it, and no chart has 4 A there under 100 K
    r = sense(0.25, text=FILE + '[protect]\nF16 = "4 A for 0.2 s"\n')[1]
    f = [f for f in r[3]['faults'] if f['net'] == '5V_SENS']
    check('a thin line behind a PTC to a plug: its heat until the PTC trips', len(f) == 1 and f[0]['paths'][0]['path'] == 'F16' and 'a short at J5, 4 A for 0.2 s until F16 trips' in f[0]['text'] and abs(kelvin(f[0]['text']) / 329 - 1) < 0.02
          and r[3]['fuses']['F16']['state'] == 'fails', f[0]['text'] if f else r[1])
    check('and that the net is in no path, with its thinnest copper on the way to the plug', len(asks(r)) == 1 and 'F16 passes the current of +5V on to 5V_SENS, which is in no path. It goes to J5' in asks(r)[0] and '0.25 mm on F.Cu' in asks(r)[0], str(asks(r)))
    r = sense(3, text=FILE + '[protect]\nF16 = "4 A for 0.2 s"\n', stub=0.25)[1]
    check('the thin line before the PTC, which the same current heats', [f['net'] for f in r[3]['faults']] == ['+5V'] and abs(kelvin(r[3]['faults'][0]['text']) / 329 - 1) < 0.02, r[1])
    # typical of 0.5 A: 8 A for 0.15 s. 0.5 mm: J = 457, x = 0.614, 259.5 x 0.848 = 220 K
    r = sense(0.5)[1]
    check('nobody has said what the PTC lets through: a question, with the heat by typical data', not r[3]['faults'] and len(asks(r)) == 2 and '"8 A for 0.15 s"' in asks(r)[0] and 'typical of a PTC of 0.5 A' in asks(r)[0]
          and abs(kelvin(asks(r)[0]) / 220 - 1) < 0.02 and r[3]['fuses']['F16']['state'] == 'open' and '1 fuse before a plug: 0 FAIL, 1 open, 1 hold' in r[1], r[1])
    file = '[path.5V]\nway = ["+5V", "F16", "5V_SENS"]\nsource = "J1"\nloads = { J5 = 0.01 }\n'
    r = sense(2, text=file)[1]
    check('the same wide enough, on a path: silent', not r[3]['faults'] and not asks(r) and r[3]['fuses']['F16']['state'] == 'holds', r[1])
    r = sense(0.25, text=file)[1]
    check('thin and on a path: a load of 10 mA does not make it safe', len(asks(r)) == 1 and 'what does F16 let through in a short at J5' in asks(r)[0], str(asks(r)))
    r = sense(0.25, text=FILE + '[skip]\n"5V_SENS" = "1 mA"\n[protect]\nF16 = "4 A for 0.2 s"\n')[1]
    check('in [skip]: nothing asked, the short is told all the same', not asks(r) and len(r[3]['faults']) == 1, r[1])
    r = sense(0.25, text=FILE.replace('U1 = 0.5', 'F16 = 0.01').replace('\nloads', '\nreturns = { F16 = "J5" }\nloads'))[1]
    check('a path that ends at the fuse, as its load', any('F16 passes the current' in q for q in asks(r)), str(asks(r)))
    for value in ('10k', '33R', '33'):
        r = sense(0.25, 'R7', value)[1]
        check(f'a line behind {value} is no path', not asks(r) and not r[3]['faults'], str(asks(r)))
    r = sense(0.25, 'R7', '0R')[1]
    check('0 ohm to a plug, without a fuse: one question', len(asks(r)) == 1 and 'R7 passes' in asks(r)[0] and not r[3]['fuses'], str(asks(r)))
    d = sense(0.25, 'R7', '0R', None)[0]
    d['pads'], d['parts'] = [p | {'ref': 'PM1'} if p['ref'] == 'J5' else p for p in d['pads']], d['parts'] | {'PM1': {'value': 'HC-1.25', 'about': '', 'footprint': 'CONN-SMD_8P-P1.25', 'dnp': False}}
    check('a plug by its footprint, whatever its reference', 'It goes to PM1' in str(asks((0, powered(FILE, d)[1]))), '')
    # a fuse of 2 A: 5 A for 5 s. Heat leaves in that time, so the chart's width for 100 K is enough: (117.555 x 100^-0.913 + 1.15) x 5^(0.84 x 100^-0.108 + 1.159) = 2.905 x 14.69 = 42.7 mil² = 0.0275 mm²
    r = sense(0.25, value='2A')[1]
    check('a fuse that takes seconds', 'typical of a fuse of 2 A' in asks(r)[0] and 'over +100 K, limit 100: make it 0.79 mm' in asks(r)[0], asks(r)[0])
    r = sense(0.85, value='2A')[1]
    check('and the width it wants is enough', r[3]['fuses']['F16']['state'] == 'holds', r[1].splitlines()[1])
    typical = lambda part, value, about='': supplies.Netlist(sense(1, part, value, None, about)[0]).fuse(part)
    check('what a value says of a fuse', [typical(*x)[0] and typical(*x)[0][:2] for x in (('F1', '1206L150'), ('F1', 'MF-MSMF110/16'), ('F1', '750mA', 'Resettable fuse'), ('F1', '2A'), ('F1', 'Fuse'), ('F1', 'Polyfuse'))]
          == [(8, 1.5), (8, 0.5), (8, 0.2), (5, 5), None, (8, 0.15)], '')
    d = sense(0.25, text=None)[0]
    draft = supplies.Netlist(d).draft()
    r = powered(draft, d)
    check('the draft has the way through the PTC and asks what it lets through', 'way = ["+5V", "F16", "5V_SENS"]' in draft and '[protect]\nF16 = "?"' in draft and not r[3]['gaps'] and not r[3]['broken'], draft)


def power_board():
    d = motor()
    rs = drop.RHO_20 * (1 + drop.ALPHA * 5) / T
    a, words, files, j = powered(MOTOR, d)
    got = {(x['path'], x['case']): x for x in j['drops']}
    # logic at 5 A: VBAT 23 squares and VB 46 with what the case adds, GND 23. drive adds 1 A to VBAT, to the first half of VB and to GND.
    # brake: 3 A come in at Q1 and go on to U2, 3 A come back from U2 to R1: against the logic's, on another part of GND
    # through U2's own pad nothing is lost: the strips are cut there into halves of 23 squares
    near = lambda name, mv, squares: check(name, abs(mv / (rs * squares * 1000) - 1) < 0.006, f'{mv:.2f} mV, by hand {rs * squares * 1000:.2f}')
    near('logic with the motor driving', got['logic', 'drive']['mV'], 6 * 23 + 6 * 23 + 5 * 23 + 6 * 23)
    near('logic while braking', got['logic', 'brake']['mV'], 5 * 23 + 5 * 23 + 8 * 23 + 5 * 23)
    near('the motor, through fuse, MOSFET and shunt and back', got['drive', 'drive']['mV'], 6 * 23 + 6 * 23 + 23 + 23 + 23 + 6 * 23)
    near('braking', got['brake', 'brake']['mV'], 3 * 23 + 8 * 23 + 3 * 23 + 3 * 23)
    # 3 % of 12 V are 360 mV; 2 mm carry 2.9 A at +10 K: 5 A in VB while braking are too much, by hand
    want = max(sums.area_2152(5, 10) / T, sums.width_brooks(5, 10, T))
    hot = [f for f in j['faults'] if f['kind'] == 'track' and f['net'] == 'VB']
    check('its hot track, with the case and the width', hot and hot[0]['case'] == 'brake' and f'2.00 mm carries 5.00 A, make it {want:.2f} mm' in hot[0]['text'] and
          {p['path'] for p in hot[0]['paths']} == {'logic', 'brake'}, hot[0]['text'] if hot else words)
    check('a picture of what fails, none of what holds', 'VB-brake-current.png' in files and not any(f.startswith('VBAT') and 'drop' in f for f in files), str(files))
    a, words, files, j = powered(MOTOR.replace('volts = 12', 'volts = 6'), d)
    f = [f for f in j['faults'] if f['kind'] == 'drop' and f['paths'][0]['path'] == 'logic']
    check('a drop over its limit, by its worst case', len(f) == 1 and f[0]['case'] == 'drive' and 'limit 180 mV (3 %)' in f[0]['text'], f[0]['text'] if f else words)
    lines = powered(MOTOR.replace('U2 = "3 A"', 'U2 = "?"').replace('volts = 12\n[path.drive]', 'volts = 6\n[path.drive]') + '[path.gone]\nway = "VX"\nsource = "J1"\nloads = { U2 = 1 }\n', d)[1].splitlines()
    order = [l.split()[0] for l in lines[1:] if l.split()[0] in ('FAIL', 'BROKEN', 'QUESTION', 'ASSUMED')]
    check('first what fails, then what is broken, then questions', order == sorted(order, key=['FAIL', 'BROKEN', 'QUESTION', 'ASSUMED'].index) and set(order) == {'FAIL', 'BROKEN', 'QUESTION', 'ASSUMED'}
          and any('Open' in l and 'brake' in l for l in lines), ' '.join(order))

    # ground by a via: 1.4 A of U3 through one, two far apart in parallel, and with a second path beside
    def lone(vias, amps='1.4', more='', loads=1, width=None):
        x = motor()
        x['zones'] = [{'net': '+12V', 'layer': 'F.Cu', 'outline': rect(0, -1, 50, 1), 'holes': []}, {'net': 'GND', 'layer': 'B.Cu', 'outline': rect(0, 5, 50, 25), 'holes': []},
                      {'net': 'GND', 'layer': 'F.Cu', 'outline': rect(0, 13, 4, 17), 'holes': []}, {'net': 'GND', 'layer': 'F.Cu', 'outline': rect(42, 11, 50, 19), 'holes': []}]
        x['tracks'] = []
        if width:
            x['zones'][0]['outline'] = rect(0, -1, 5, 1)
            x['zones'].append({'net': '+12V', 'layer': 'F.Cu', 'outline': rect(45, -1, 50, 1), 'holes': []})
            x['tracks'] = [{'net': '+12V', 'layer': 'F.Cu', 'w': width, 'a': [4, 0], 'b': [46, 0]}]
        x['pads'] = [pad('J1.1', '+12V', 1, 0, 2), pad('J1.2', 'GND', 2, 15, 2), pad('U3.1', '+12V', 49, 0, 2), pad('U3.2', 'GND', 48, 15, 2)]
        x['vias'] = [{'net': 'GND', 'at': list(at), 'd': 0.6, 'drill': 0.3, 'layers': ['F.Cu', 'B.Cu']} for at in [(0.5, 13.5), (0.5, 16.5), (3.5, 13.5), (3.5, 16.5), *vias]]
        x['parts'] = {r: {'value': '', 'about': '', 'footprint': '', 'dnp': False} for r in ('J1', 'U3')}
        x['nets'] = {n: {'class': 'Default', 'profile': None} for n in ('+12V', 'GND')}
        return powered(f'[path.12V]\nway = "+12V"\nsource = "J1"\nloads = {{ U3 = {amps} }}\n{more}', x)
    faults = lambda r: [(f['kind'], f['net']) for f in r[3]['faults']]
    r = lone([(44, 15)])
    check('1.4 A of ground through one via: told without being asked, with its place', faults(r) == [('alone', 'GND')] and '1.4 A at (44.00, 15.00) by U3.2: 1 more beside it' in r[1], r[1].splitlines()[1])
    r = lone([(44, 14), (44, 16)])
    check('through two: holds', faults(r) == [] and 'Holds; the drop there and back: 12V' in r[1], r[1].splitlines()[0])
    check('a limit of its own', faults(lone([(44, 15)], more='alone = 2')) == [], '')
    r = lone([(44, 15)], amps='9')
    may = sums.amps_2152(sums.barrel(0.3, 0.025), 10)
    f = next((f for f in r[3]['faults'] if f['net'] == 'GND' and f['kind'] == 'via'), {'text': ''})
    check('9 A through one via: how many more', f'9 A through one via at (44.00, 15.00) by U3.2, limit {may:.2g} A' in f['text'] and f"{int(np.ceil(9 / may)) - 1} more vias beside it" in f['text'], f['text'])
    r = lone([(44, 14), (44, 16)], width=0.3)
    want = max(sums.area_2152(1.4, 10) / T, sums.width_brooks(1.4, 10, T))
    check('1.4 A in a track of 0.3 mm', ('track', '+12V') in faults(r) and f'0.30 mm carries 1.40 A, make it {want:.2f} mm' in r[1], r[1].splitlines()[1])
    r = lone([(44, 14), (44, 16)], width=0.3, amps='"0.5 A, 20 A for 10 ms"', more='drop = "9000 mV"')
    heat = sums.pulse_heat(20 / (0.3 * T), 0.01)
    f = next((f for f in r[3]['faults'] if f['kind'] == 'pulse'), {'text': ''})
    check('a peak, by what it does to copper in its time', '20.00 A for 10 ms' in f['text'] and abs(float(f['text'].split('+')[1].split(' K')[0]) / heat - 1) < 0.05, f"{f['text']}; by hand {heat:.0f} K")

    # a diode at the plug: its ground by one via or two
    def diode(vias, surge=''):
        x = motor()
        x['zones'] = [{'net': 'GND', 'layer': 'B.Cu', 'outline': rect(0, 0, 40, 20), 'holes': []}, {'net': 'GND', 'layer': 'F.Cu', 'outline': rect(18, 13, 24, 17), 'holes': []}]
        x['tracks'] = [{'net': 'LINE', 'layer': 'F.Cu', 'w': 0.5, 'a': [2, 5], 'b': [21, 5]}, {'net': 'LINE', 'layer': 'F.Cu', 'w': 0.5, 'a': [21, 5], 'b': [21, 9]}]
        x['pads'] = [pad('J5.1', 'LINE', 2, 5, 1), pad('J5.2', 'GND', 2, 10, 2, drill=1.0), pad('D1.1', 'LINE', 21, 9, 1.5), pad('D1.2', 'GND', 21, 15, 1.5)]
        x['vias'] = [{'net': 'GND', 'at': list(at), 'd': 0.6, 'drill': 0.3, 'layers': ['F.Cu', 'B.Cu']} for at in vias]
        x['parts'] = {'J5': {'value': '', 'about': '', 'footprint': '', 'dnp': False}, 'D1': {'value': 'SMBJ24A', 'about': '', 'footprint': '', 'dnp': False}}
        x['nets'] = {n: {'class': 'Default', 'profile': None} for n in ('LINE', 'GND')}
        return powered(f'[protect]\n{surge}\n', x)
    r = diode([(23, 15)])
    check('a diode whose ground hangs on one via, found by itself: told, as its line is no supply', r[3]['diodes'] == {'D1': 'holds'} and 'hangs on one via (enough if it is right at the pad, two are better): D1 (23.00, 15.00)' in r[1], r[1].splitlines()[1])
    r = diode([(23, 15)], 'D1 = "?"')
    check('and a fault if the file names it', r[3]['diodes'] == {'D1': 'fails'} and 'the way to ground hangs on one via at (23.00, 15.00)' in r[1], r[1].splitlines()[1])
    r = diode([(23, 14), (23, 16)])
    check('on two', r[3]['diodes'] == {'D1': 'holds'} and next(p for p in r[3]['protection'] if p['way'] == 'back')['vias'] == 2, r[1].splitlines()[0])
    r = diode([(23, 14), (23, 16)], 'D1 = "400 A 10/1000"')
    seconds = 1e-3 / (2 * np.log(2))
    heat = sums.pulse_heat(400 / (0.5 * T), seconds)
    check('a surge too large for its line', any(f['kind'] == 'pulse' and f['net'] == 'LINE' for f in r[3]['faults']) and heat > 100, f'by hand +{heat:.0f} K')

    x = motor()
    x['zones'] = [z for z in x['zones'] if z['net'] != 'GND'] + [{'net': 'GND', 'layer': 'F.Cu', 'outline': rect(0, 39, 60, 41), 'holes': []}]
    r = powered(MOTOR, x)
    check('copper that is not laid yet', any(f['kind'] == 'open' and 'no copper joins' in f['text'] for f in r[3]['faults']) and r[3]['paths']['logic']['state'] == 'fails', r[1].splitlines()[1])


PARTS = {'solver': lambda: (solver(), pair_gap(), odd_names()), 'board': boards, 'drop-strip': drops, 'drop-shapes': drops_shapes, 'drop-via': drops_via,
         'review-z': review_z, 'review-drop-slots': review_drop_slots, 'review-drop-necks': review_drop_necks,
         'review-drop-tracks': review_drop_tracks, 'review-drop-relief': review_drop_relief, 'use': use, 'demo': demo,
         'review2-z': review2_z, 'review2-drop': review2_drop, 'calc': calc, 'power-file': power_file, 'power': power_board, 'power-behind': power_behind}

# The parts as they run side by side, the longest first (agent-loop/all.sh reads this list)
SIDE_BY_SIDE = ['review-drop-relief:0', 'review-drop-relief:1', 'review-drop-necks:2', 'review-drop-necks:1', 'review-drop-necks:0',
                'review2-z', 'review2-drop', 'review-drop-slots', 'drop-via', 'drop-shapes', 'review-drop-tracks', 'drop-strip',
                'review-z', 'calc', 'power', 'power-behind', 'power-file', 'use', 'board', 'solver']

if __name__ == '__main__':
    t0 = time.time()
    if '--part' in sys.argv:
        for name in sys.argv[sys.argv.index('--part') + 1].split(','):
            name, _, k = name.partition(':')
            ONLY = int(k) if k else None
            PARTS[name]()
        print(f"{'FAILED: ' + ', '.join(failed) if failed else 'all passed'} ({time.time() - t0:.0f} s)")
        sys.exit(1 if failed else 0)
    # every part in a process of its own, side by side; the longest first
    names = SIDE_BY_SIDE + (['demo'] if '--demo' in sys.argv else [])
    jobs = int(sys.argv[sys.argv.index('--jobs') + 1]) if '--jobs' in sys.argv else len(os.sched_getaffinity(0))
    env = dict(os.environ, KP_JOBS=str(max(1, jobs // len(names))))
    procs = {n: subprocess.Popen([sys.executable, __file__, '--part', n], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
             for n in names}
    bad = []
    for n, pr in procs.items():
        out = pr.communicate()[0]
        print(f'## {n}\n' + ''.join(l + '\n' for l in out.splitlines() if not l.endswith('processes')), end='', flush=True)
        if pr.returncode:
            bad.append(n)
    print(f"{'FAILED: ' + ', '.join(bad) if bad else 'all passed'} ({time.time() - t0:.0f} s)")
    sys.exit(1 if bad else 0)
