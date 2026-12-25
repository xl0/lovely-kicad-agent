#!/usr/bin/env python3
"""Writes a board that no demo is like: many easy nets over a long way into a dense escape.

    synth.py OUT_DIR [--parts 200] [--disc 65] [--shuffle] [--seed 1]

Four layers, parts on the back. A disc of small 5-pad parts at odd angles, each with a capacitor and a round keep-out at its
hole. Two neighbours share a data line, which goes through a 0402 to a ball of a 256-ball 0.8 mm BGA beside the disc; four
share a clock, from one of 13 buffers through a 0402. In1 is ground, In2 has the supplies. Balls and resistors are given out in
the order the lines arrive in; --shuffle gives them out at random, as when the pinout is fixed."""
import argparse
import json
import math
import os
import random
import uuid

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('out')
p.add_argument('--parts', type=int, default=200)
p.add_argument('--disc', type=float, default=65, help='its radius')
p.add_argument('--shuffle', action='store_true')
p.add_argument('--seed', type=int, default=1)
a = p.parse_args()
rnd = random.Random(a.seed)
CX, CY, RD = 100, 100, a.disc
BX, BY = CX + RD + 20, CY
nets, footprints, taken = {'': 0}, [], []


def net(name):
    return nets.setdefault(name, len(nets))


def turned(x, y, angle):
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return x * c + y * s, -x * s + y * c


def place(ref, x, y, angle, pads, body, hole=None):
    """pads: (number, x, y, w, h, shape, net) as seen on the board, before turning"""
    out = [f'(footprint "synth:{ref.rstrip("0123456789")}" (layer "B.Cu") (uuid "{uuid.UUID(int=rnd.getrandbits(128))}") (at {x:.4f} {y:.4f} {angle:.2f})',
           f'(property "Reference" "{ref}" (at 0 0 {angle:.2f}) (layer "B.Fab") (effects (font (size 0.5 0.5) (thickness 0.08)) (justify mirror)))',
           '(attr smd)', f'(fp_rect (start {-body[0] / 2} {-body[1] / 2}) (end {body[0] / 2} {body[1] / 2}) (stroke (width 0.05) (type solid)) (fill no) (layer "B.CrtYd"))']
    where = {}
    for number, px, py, w, h, shape, name in pads:
        tie = f'(net {net(name)} "{name}")' if name else ''
        out.append(f'(pad "{number}" smd {shape} (at {px} {py} {angle:.2f}) (size {w} {h}) (layers "B.Cu" "B.Mask" "B.Paste") (roundrect_rratio 0.2) {tie})')
        dx, dy = turned(px, py, angle)
        where[number] = (x + dx, y + dy)
    if hole:
        dx, dy = turned(*hole, angle)
        ring = ' '.join(f'(xy {x + dx + 0.4 * math.cos(k * math.pi / 12):.4f} {y + dy + 0.4 * math.sin(k * math.pi / 12):.4f})' for k in range(24))
        out.append(f'(zone (net 0) (net_name "") (layers "*.Cu") (uuid "{uuid.UUID(int=rnd.getrandbits(128))}") (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.1)'
                   f' (keepout (tracks not_allowed) (vias not_allowed) (pads allowed) (copperpour allowed) (footprints allowed)) (fill) (polygon (pts {ring})))')
    footprints.append('\n  '.join(out) + ')')
    return where


def free(x, y, r):
    return math.hypot(x - CX, y - CY) + r < RD - 0.6 and all(math.hypot(x - u, y - v) > r + s for u, v, s in taken)


def near(x, y, r):
    """The closest free place for something of radius r"""
    for k in range(4000):
        d, t = 0.02 * k, k * 2.39996
        if free(x + d * math.cos(t), y + d * math.sin(t), r):
            taken.append((x + d * math.cos(t), y + d * math.sin(t), r))
            return taken[-1][:2]
    raise SystemExit('no room')


def two(ref, x, y, angle, one, other):
    return place(ref, x, y, angle, [('1', -0.48, 0, 0.56, 0.62, 'roundrect', one), ('2', 0.48, 0, 0.56, 0.62, 'roundrect', other)], (1.8, 0.9))


spots = []
for k in range(a.parts):
    r, t = (RD - 5) * math.sqrt((k + 0.5) / a.parts), k * 2.39996
    if a.seed > 1:  # another board: shifted and turned at random
        r, t = min(RD - 4, r + rnd.uniform(-0.7, 0.7)), t + a.seed + rnd.uniform(-0.7, 0.7) / max(r, 5)
    spots.append((CX + r * math.cos(t), CY + r * math.sin(t), math.degrees(t) * 1.7 % 360 if a.seed == 1 else rnd.uniform(0, 360)))
    taken.append((*spots[-1][:2], 2.3))


def groups(n):
    """Of neighbours, from the rim inwards"""
    left, out = list(range(a.parts)), []
    left.sort(key=lambda i: -math.hypot(spots[i][0] - CX, spots[i][1] - CY))
    while left:
        i = left.pop(0)
        near_ = sorted(left, key=lambda j: math.dist(spots[i][:2], spots[j][:2]))[:n - 1]
        out.append([i, *near_])
        left = [j for j in left if j not in near_]
    return out


data, clocks = groups(2), groups(4)
line = {i: f'DATA{k}' for k, g in enumerate(data) for i in g}
clock = {i: f'CLK{k}' for k, g in enumerate(clocks) for i in g}
for i, (x, y, angle) in enumerate(spots):
    place(f'M{i}', x, y, angle, [('1', -1.2, -0.8, 0.7, 0.6, 'roundrect', line[i]), ('2', -1.2, 0.8, 0.7, 0.6, 'roundrect', 'GND' if data[int(line[i][4:])][0] == i else '3V3'),
                                 ('3', 0.45, 0.95, 0.9, 0.5, 'roundrect', 'GND'), ('4', 1.25, -0.8, 0.6, 0.6, 'roundrect', clock[i]), ('5', 0.1, -0.9, 0.7, 0.5, 'roundrect', '3V3')],
          (3.6, 2.8), hole=(0.4, 0.1))
    dx, dy = turned(0.1, -2.4, angle)
    cx_, cy_ = near(x + dx, y + dy, 0.95)
    two(f'C{i}', cx_, cy_, angle, '3V3', 'GND')


def middle(g):
    return sum(spots[i][0] for i in g) / len(g), sum(spots[i][1] for i in g) / len(g)


left, buffers = list(range(len(clocks))), []
while left:
    i = left.pop(0)
    more = sorted(left, key=lambda j: math.dist(middle(clocks[i]), middle(clocks[j])))[:3]
    buffers.append([i, *more])
    left = [j for j in left if j not in more]
for k, b in enumerate(buffers):
    x, y = near(*[sum(middle(clocks[i])[c] for i in b) / len(b) for c in (0, 1)], 1.6)
    names = [f'CLKR{i}' for i in b] + [''] * (4 - len(b))
    pads = [(str(j + 1), -0.95, -0.75 + 0.5 * j, 0.6, 0.28, 'roundrect', n) for j, n in enumerate([f'MCLK{k // 5}', 'GND', names[0], names[1]])]
    pads += [(str(j + 5), 0.95, 0.75 - 0.5 * j, 0.6, 0.28, 'roundrect', n) for j, n in enumerate([names[2], names[3], '3V3', 'GND'])]
    at = place(f'B{k}', x, y, 0, pads, (2.6, 2.2))
    for j, i in enumerate(b):
        px, py = at[str([3, 4, 5, 6][j])]
        rx, ry = near(px + (-1.6 if j < 2 else 1.6), py, 0.95)
        two(f'RC{i}', rx, ry, 180 if j < 2 else 0, f'CLKR{i}', f'CLK{i}')
    cx_, cy_ = near(x, y + 2, 0.95)
    two(f'CB{k}', cx_, cy_, 0, '3V3', 'GND')

# The BGA: signals on the outer three rings, supplies inside
rings = {(i, j): min(i, j, 15 - i, 15 - j) for i in range(16) for j in range(16)}
ball = lambda i, j: (BX - 6 + 0.8 * i, BY - 6 + 0.8 * j)  # noqa: E731


def around(x, y):
    """Position along the way round the BGA, from the side away from the disc"""
    return math.atan2(y - BY, x - BX) % (2 * math.pi)


order = sorted(range(len(data)), key=lambda k: (lambda m: math.atan2(m[1] - BY, m[0] - (BX + 0)) % (2 * math.pi))(middle(data[k])))
rows = []
n = len(data)
side = n // 5
for k in range(side):
    rows.append((BX + 6 - 0.65 * k, BY + 10.5 + 2.2 * (k % 2), 90))
for k in range(n - 2 * side):
    rows.append((BX - 10.5 - 2.4 * (k % 2), BY + 16.5 - 33 * k / (n - 2 * side), 0))
for k in range(side):
    rows.append((BX + 6 - 0.65 * (side - 1 - k), BY - 10.5 - 2.2 * (k % 2), 270))
rows.sort(key=lambda r: around(*r[:2]))
free_balls = sorted((b for b, r in rings.items() if r < 3), key=lambda b: (rings[b], around(*ball(*b))))
chosen = sorted(free_balls[:n + 3 + 9][3:3 + n] if n + 12 <= len(free_balls) else free_balls[:n], key=lambda b: around(*ball(*b)))
if a.shuffle:
    rnd.shuffle(chosen)
names = {b: f'D{k}' for b, k in zip(chosen, order)}
rest = [b for b in free_balls if b not in names]
for k in range((len(buffers) + 4) // 5):
    names[rest.pop(0)] = f'MCLK{k}'
for b, r in rings.items():
    if r >= 3 and b not in names:
        names[b] = ('GND', '1V2', 'GND', '3V3')[(b[0] + 2 * b[1]) % 4]
place('U1', BX, BY, 0, [(f'{"ABCDEFGHJKLMNPRT"[j]}{i + 1}', round(0.8 * i - 6, 3), round(0.8 * j - 6, 3), 0.4, 0.4, 'circle', names.get((i, j), '')) for i in range(16) for j in range(16)], (14, 14))
for (x, y, angle), k in zip(rows, order):
    two(f'RD{k}', x, y, angle, f'DATA{k}', f'D{k}')
for k in range(12):
    two(f'CU{k}', BX + 10 + 2 * (k % 3), BY - 6 + 4 * (k // 3), 90, '3V3' if k % 2 else '1V2', 'GND')
place('J1', BX + 17, BY, 0, [(str(k + 1), 0, -5 + 2 * k, 3, 1.2, 'roundrect', n) for k, n in enumerate(['GND', '3V3', '1V2', 'GND', '3V3', 'GND'])], (3.4, 14))

# Outline: the disc and a tab
half, right = 21, BX + 20
t = math.asin(half / RD)
x0 = CX + RD * math.cos(t)
outline = [f'(gr_arc (start {x0:.4f} {CY + half}) (mid {CX - RD} {CY}) (end {x0:.4f} {CY - half}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))']
for (x1, y1), (x2, y2) in (((x0, CY - half), (right, CY - half)), ((right, CY - half), (right, CY + half)), ((right, CY + half), (x0, CY + half))):
    outline.append(f'(gr_line (start {x1:.4f} {y1}) (end {x2:.4f} {y2}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))')
rim = [(CX + (RD - 0.3) * math.cos(math.radians(k)), CY + (RD - 0.3) * math.sin(math.radians(k))) for k in range(20, 341, 4)]
rim += [(right - 0.3, CY - half + 0.3), (right - 0.3, CY + half - 0.3)]


def zone(name, layer, points, priority):
    return (f'(zone (net {net(name)}) (net_name "{name}") (layer "{layer}") (uuid "{uuid.UUID(int=rnd.getrandbits(128))}") (hatch edge 0.5) (priority {priority})'
            f' (connect_pads (clearance 0.13)) (min_thickness 0.13) (fill yes (thermal_gap 0.2) (thermal_bridge_width 0.2))'
            f' (polygon (pts {" ".join(f"(xy {x:.4f} {y:.4f})" for x, y in points)})))')


zones = [zone('GND', 'In1.Cu', rim, 0), zone('3V3', 'In2.Cu', rim, 0),
         zone('1V2', 'In2.Cu', [(BX - 5, BY - 6.5), (BX + 18.5, BY - 6.5), (BX + 18.5, BY + 6.5), (BX - 5, BY + 6.5)], 1)]
os.makedirs(a.out)
name = 'synth'
with open(f'{a.out}/{name}.kicad_pcb', 'w') as f:
    f.write('(kicad_pcb (version 20240108) (generator "synth") (generator_version "8.0") (general (thickness 1.6)) (paper "A3")\n'
            '(layers (0 "F.Cu" signal) (1 "In1.Cu" power) (2 "In2.Cu" power) (31 "B.Cu" signal) (34 "B.Paste" user) (35 "F.Paste" user) (36 "B.SilkS" user) (37 "F.SilkS" user)'
            ' (38 "B.Mask" user) (39 "F.Mask" user) (44 "Edge.Cuts" user) (46 "B.CrtYd" user) (47 "F.CrtYd" user) (48 "B.Fab" user) (49 "F.Fab" user))\n(setup)\n')
    f.write('\n'.join(f'(net {i} "{n}")' for n, i in nets.items()) + '\n' + '\n'.join(footprints + outline + zones) + '\n)\n')
cls = lambda n, **k: dict(name=n, clearance=0.13, track_width=0.13, via_diameter=0.4, via_drill=0.2, diff_pair_gap=0.13, diff_pair_width=0.13, diff_pair_via_gap=0.25,  # noqa: E731
                          microvia_diameter=0.3, microvia_drill=0.1, wire_width=6, bus_width=12, line_style=0, pcb_color='rgba(0, 0, 0, 0.000)', schematic_color='rgba(0, 0, 0, 0.000)', **k)
json.dump({'board': {'design_settings': {'rules': dict(min_clearance=0.1, min_track_width=0.1, min_via_diameter=0.4, min_through_hole_diameter=0.2, min_hole_to_hole=0.2, min_hole_clearance=0.15,
                                                       min_copper_edge_clearance=0.3, min_via_annular_width=0.1)}},
           'net_settings': {'classes': [cls('Default', priority=2147483647), cls('clk', priority=0), cls('data', priority=1), cls('power', priority=2)], 'meta': {'version': 4},
                            'netclass_patterns': [dict(netclass='clk', pattern='*CLK*'), dict(netclass='data', pattern='D*'), dict(netclass='power', pattern='GND'), dict(netclass='power', pattern='?V*')]},
           'meta': {'filename': f'{name}.kicad_pro', 'version': 3}}, open(f'{a.out}/{name}.kicad_pro', 'w'), indent=1)
print(f'{len(footprints)} parts, {len(nets) - 1} nets, {len(data)} data lines, {len(clocks)} clocks, {len(buffers)} buffers')
