"""What a case needs to know about the board KiCad has open. Run by `kc py` (skills/kicad), which gives `pcb`:

    kc -p PROJECT py board_facts.py OUTDIR

writes OUTDIR/board.step (the board with its parts), OUTDIR/REF.step for each part at the board's edge, and OUTDIR/facts.json.
All in the STEP's frame: x as in KiCad, y = -KiCad y, z = 0 at the board's bottom face; mm.

facts.json:
  board  {x0, y0, x1, y1}: the box around Edge.Cuts; thickness
  holes  [{ref, x, y, d, slot}]: mounting holes (footprints of the MountingHole library, or of one pad with a drill of
         2.5 mm or more); d: the drill (a slot's width), slot: [length, angle] for an oval drill, else null
  parts  {ref: {x, y, angle, layer (top, bottom), lib, value, box: [x0, y0, x1, y1], models: [3D model files],
          dnp: do not populate (the case leaves it out)}};
         box: around the courtyard. A part without a reference gets "NOREF1" ... (and "ref": "")
  edge   {ref: {side, step}}: parts whose box comes within 3 mm of the outline's box or goes past it: left, right, front
         (low y), back (high y); step: their own STEP file, for their real extents, or null: KiCad exported no 3D model
         for it (none, or VRML only)
"""
import json, os, sys

from kipy.board_types import Pad
from kipy.board_jobs import Export3DSettings
from kipy.proto.board.board_jobs_pb2 import Board3DFormat
from kipy.geometry import Vector2

out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "board-facts")
os.makedirs(out, exist_ok=True)


def flip(box):
    x0, y0, x1, y1 = box
    return [round(x0, 3), round(-y1, 3), round(x1, 3), round(-y0, 3)]


x0, y0, x1, y1 = pcb.outline()
outline = flip((x0, y0, x1, y1))
thickness = sum(l.thickness for l in pcb.api.get_stackup().layers) / 1e6
assert thickness > 0, "the board has no stackup thickness"
holes, parts, edge = [], {}, {}
unnamed = 0
for p in pcb.parts():
    lib = p.lib
    ref = p.ref.strip()
    if not ref:
        unnamed += 1
        ref = "NOREF%d" % unnamed
    pads = [i for i in p.item.definition.items if isinstance(i, Pad)]
    # a round drill may come with y = 0
    drills = [(d.x / 1e6, (d.y or d.x) / 1e6) for d in (i.padstack.drill.diameter for i in pads)]
    box = flip(p.box())
    parts[ref] = dict(ref=p.ref, x=round(p.at[0], 3), y=round(-p.at[1], 3), angle=p.angle, layer='top' if p.side == 'front' else 'bottom', lib=lib, value=p.value,
                        box=box, models=[m.filename for m in p.item.definition.models], dnp=bool(p.item.attributes.do_not_populate))
    if lib.startswith("MountingHole:") or (len(pads) == 1 and drills and min(drills[0]) >= 2.5):
        dx, dy = max(drills, key=min, default=(0, 0))
        slot = [round(max(dx, dy), 3), round(p.angle + (90 if dy > dx else 0), 1)] if abs(dx - dy) > 0.01 else None
        holes.append(dict(ref=ref, x=round(p.at[0], 3), y=round(-p.at[1], 3), d=round(min(dx, dy), 3), slot=slot))
        continue
    near = {"left": box[0] - outline[0], "right": outline[2] - box[2], "front": box[1] - outline[1], "back": outline[3] - box[3]}
    side = min(near, key=near.get)
    if near[side] < 3.0:
        edge[ref] = dict(side=side, step=ref + ".step" if p.ref.strip() else None)


def export(path, refs=None, board=True):
    s = Export3DSettings()
    s.format = Board3DFormat.B3D_STEP
    s.export_board_body = board
    s.export_components = True
    s.include_unspecified = s.substitute_models = s.overwrite = True
    s.origin = Vector2.from_xy(0, 0)          # page coordinates: the frame of facts.json
    if refs:
        s.component_filter = refs
    pcb.api.export_3d(path, s)


export(os.path.join(out, "board.step"))
for ref, e in edge.items():
    if not e["step"]:
        continue                       # no reference to filter by
    path = os.path.join(out, e["step"])
    if os.path.exists(path):
        os.unlink(path)
    export(path, ref, board=False)
    if not os.path.exists(path):
        e["step"] = None
json.dump(dict(board=dict(x0=outline[0], y0=outline[1], x1=outline[2], y1=outline[3], thickness=round(thickness, 3)),
               holes=sorted(holes, key=lambda h: h["ref"]), parts=parts, edge=edge),
          open(os.path.join(out, "facts.json"), "w"), indent=1)
print("%s: board %.1f x %.1f x %.2f mm, %d holes, %d parts, at the edge: %s" % (
    out, outline[2] - outline[0], outline[3] - outline[1], thickness, len(holes), len(parts),
    ", ".join("%s (%s%s)" % (r, e["side"], "" if e["step"] else ", no 3D model") for r, e in sorted(edge.items())) or "none"))
