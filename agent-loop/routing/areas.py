#!/usr/bin/env python3
"""Puts three rule areas, and rules that hold there, on the demo interf_u as `lab.py strip` leaves it: areas.py DIR/bare

They reach what touches them, what is all inside, and one layer only; and ask for clearance, width and the size of vias. The same on
DIR/original, for `judge --original`. A result laid without the rules has 380 errors, one that heeds them none."""
import glob
import sys

RULES = '''(version 1)
(rule fine (constraint clearance (min 0.15mm)) (constraint track_width (min 0.2mm) (opt 0.25mm) (max 2mm)) (constraint via_diameter (min 0.9mm) (opt 0.9mm) (max 2mm)) (condition "A.intersectsArea('fine')"))
(rule all_in (constraint clearance (min 0.3mm)) (constraint track_width (min 0.41mm) (opt 0.42mm) (max 2mm)) (condition "A.enclosedByArea('all_in')"))
(rule strict (constraint clearance (min 0.35mm)) (condition "A.intersectsArea('strict')"))
'''


def area(number, name, layers, x1, y1, x2, y2):
    corners = (x1, y1), (x2, y1 + 3), (x2, y2), (x1, y2)
    return f'''	(zone (net "") (layers {layers}) (uuid "00000000-0000-4000-8000-0000000000{number:02}") (name "{name}") (hatch edge 0.5)
		(connect_pads (clearance 0)) (min_thickness 0.25)
		(keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour allowed) (footprints allowed))
		(fill (thermal_gap 0.5) (thermal_bridge_width 0.5))
		(polygon (pts {' '.join(f'(xy {x} {y})' for x, y in corners)})))
'''


pcb = glob.glob(sys.argv[1] + '/*.kicad_pcb')[0]
with open(pcb) as f:
    text = f.read().rstrip()
both = '"F.Cu" "B.Cu"'
with open(pcb, 'w') as f:
    f.write(text[:-1] + area(1, 'fine', both, 100, 50, 140, 90) + area(2, 'all_in', both, 140, 60, 185, 105) + area(3, 'strict', '"F.Cu"', 90, 100, 135, 125) + ')\n')
with open(pcb.replace('.kicad_pcb', '.kicad_dru'), 'w') as f:
    f.write(RULES)
