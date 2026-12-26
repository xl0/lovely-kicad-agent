#!/usr/bin/env python3
"""Writes a board whose ground pads can be walled in: many small parts, each with a ground pad in the middle of its four supply pads.

    walled.py OUT_DIR [--parts 48] [--gap 1.6] [--seed 1] [--layers 4] [--drill 0.2]

Parts of 3 x 3 round pads of 0.4 mm, 1 mm apart, on the back at odd angles, `--gap` mm from each other. Ground has the inner layers as planes, the supply none:
its tracks from pad to pad go round the ground pad, which has room for one via between them. Two parts share a data line, four a clock, all to a
connector at the edge. Nothing but the ground needs the planes: laid with the rest or before it, all of it can be joined."""
import argparse
import json
import math
import os
import random
import uuid

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('out')
p.add_argument('--parts', type=int, default=48)
p.add_argument('--gap', type=float, default=1.6)
p.add_argument('--seed', type=int, default=1)
p.add_argument('--drill', type=float, default=0.2, help='of the vias, 0.4 mm wide: 0.3 leaves a thin ring')
p.add_argument('--layers', type=int, default=4, choices=(2, 4))
a = p.parse_args()
rnd = random.Random(a.seed)
ident = lambda: uuid.UUID(int=rnd.getrandbits(128))  # noqa: E731
nets = {'': 0}
net = lambda n: nets.setdefault(n, len(nets))  # noqa: E731
columns = math.ceil(math.sqrt(a.parts * 1.5))
pitch, rows = 2.8 + a.gap, math.ceil(a.parts / columns)
wide, high = columns * pitch + 9, rows * pitch + 3


def part(ref, x, y, angle, pads, body):
    out = [f'(footprint "walled:{ref.rstrip("0123456789")}" (layer "B.Cu") (uuid "{ident()}") (at {x:.4f} {y:.4f} {angle:.2f})',
           f'(property "Reference" "{ref}" (at 0 0 {angle:.2f}) (layer "B.Fab") (effects (font (size 0.5 0.5) (thickness 0.08)) (justify mirror)))', '(attr smd)',
           f'(fp_rect (start {-body[0] / 2} {-body[1] / 2}) (end {body[0] / 2} {body[1] / 2}) (stroke (width 0.05) (type solid)) (fill no) (layer "B.CrtYd"))']
    out += [f'(pad "{number}" smd {shape} (at {u} {v} {angle:.2f}) (size {w} {h}) (layers "B.Cu" "B.Mask" "B.Paste") (net {net(name)} "{name}"))' for number, u, v, w, h, shape, name in pads]
    return '\n  '.join(out) + ')'


footprints, lines = [], {}
for k in range(a.parts):
    column, row = k % columns, k // columns
    x, y = 100 + 2 + pitch * (column + 0.5), 100 + 1.5 + pitch * (row + 0.5)
    names = {(0, 0): 'GND', (0, -1): 'VDD', (1, 0): 'VDD', (0, 1): 'VDD', (-1, 0): 'VDD', (-1, -1): f'DATA{k // 2}', (1, -1): f'CLK{k // 4}', (1, 1): 'GND' if k % 2 else 'VDD', (-1, 1): 'GND'}
    lines.update(dict.fromkeys(n for n in names.values() if n[0] in 'DC'))
    footprints.append(part(f'M{k}', x, y, rnd.uniform(0, 360), [(str(i + 1), u, v, 0.4, 0.4, 'circle', n) for i, ((u, v), n) in enumerate(names.items())], (2.6, 2.6)))
pins = [*lines, 'VDD', 'VDD', 'GND', 'GND']
step = min(0.8, (high - 3) / len(pins))
footprints.append(part('J1', 100 + wide - 3, 100 + high / 2, 0, [(str(i + 1), 0, (i - (len(pins) - 1) / 2) * step, 1.5, step * 0.55, 'rect', n) for i, n in enumerate(pins)], (2, high - 2)))
corner = [(100, 100), (100 + wide, 100), (100 + wide, 100 + high), (100, 100 + high)]
edges = [f'(gr_line (start {q[0]} {q[1]:.4f}) (end {r[0]:.4f} {r[1]:.4f}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts") (uuid "{ident()}"))' for q, r in zip(corner, corner[1:] + corner[:1])]
inset = [(100.4, 100.4), (99.6 + wide, 100.4), (99.6 + wide, 99.6 + high), (100.4, 99.6 + high)]
planes = ['In1.Cu', 'In2.Cu'] if a.layers == 4 else ['F.Cu']
zones = [f'(zone (net {net("GND")}) (net_name "GND") (layer "{x}") (uuid "{ident()}") (hatch edge 0.5) (connect_pads (clearance 0.13)) (min_thickness 0.13)'
         f' (fill yes (thermal_gap 0.2) (thermal_bridge_width 0.2)) (polygon (pts {" ".join(f"(xy {u:.4f} {v:.4f})" for u, v in inset)})))' for x in planes]
inner = '(1 "In1.Cu" power) (2 "In2.Cu" power) ' if a.layers == 4 else ''
os.makedirs(a.out, exist_ok=True)
with open(f'{a.out}/walled.kicad_pcb', 'w') as f:
    f.write('(kicad_pcb (version 20240108) (generator "walled") (generator_version "8.0") (general (thickness 1.6)) (paper "A3")\n'
            f'(layers (0 "F.Cu" signal) {inner}(31 "B.Cu" signal) (34 "B.Paste" user) (35 "F.Paste" user) (36 "B.SilkS" user) (37 "F.SilkS" user)'
            ' (38 "B.Mask" user) (39 "F.Mask" user) (44 "Edge.Cuts" user) (46 "B.CrtYd" user) (47 "F.CrtYd" user) (48 "B.Fab" user) (49 "F.Fab" user))\n(setup)\n')
    f.write('\n'.join(f'(net {i} "{n}")' for n, i in nets.items()) + '\n' + '\n'.join(footprints + edges + zones) + '\n)\n')
default = dict(name='Default', clearance=0.13, track_width=0.13, via_diameter=0.4, via_drill=a.drill, diff_pair_gap=0.13, diff_pair_width=0.13, diff_pair_via_gap=0.25, microvia_diameter=0.3,
               microvia_drill=0.1, wire_width=6, bus_width=12, line_style=0, pcb_color='rgba(0, 0, 0, 0.000)', schematic_color='rgba(0, 0, 0, 0.000)', priority=2147483647)
with open(f'{a.out}/walled.kicad_pro', 'w') as f:
    json.dump({'board': {'design_settings': {'rules': dict(min_clearance=0.1, min_track_width=0.1, min_via_diameter=0.4, min_through_hole_diameter=0.2, min_hole_to_hole=0.2, min_hole_clearance=0.13,
                                                           min_copper_edge_clearance=0.3, min_via_annular_width=0.05)}},
               'net_settings': {'classes': [default], 'meta': {'version': 4}}, 'meta': {'filename': 'walled.kicad_pro', 'version': 3}}, f, indent=1)
print(f'{len(footprints)} parts, {len(nets) - 1} nets, {wide:.0f} x {high:.0f} mm')
