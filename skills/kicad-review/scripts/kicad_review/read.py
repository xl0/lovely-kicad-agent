# Run by `kr` as `kc py read.py OUT.json`: the whole design as it is open in KiCad, unsaved edits too. Reads only. mm, y down.
#   project  path without extension;  documents: ['schematic', 'board']
#   sheets   [{path, name, page, texts: [what is written on the sheet]}]
#   parts    {ref: {value, lib, footprint, sheet, dnp, no_bom, variants, datasheet, description, fields: {name: text}, units,
#            pins: [{num, name, type, net, nc}]}}; net None: joined to nothing; nc: it carries a no-connect mark
#   board    {outline: [x1, y1, x2, y2], copper: [{layer, t}], thickness,
#             classes: {net: name}, sizes: {class: {track, clearance}},
#             footprints: {ref: {lib, value, at, angle, side, mount: 'smd', 'th' or '', dnp, no_bom, no_pos (left out of the position file),
#                                middles: {body, courtyard, pads: [x, y] from the footprint's origin}, spans: {the same: [width, height]}, silk: [polyline], texts,
#                                pads: [{num, net, at, size, pin, type, hole, and of `making` below: copper, paste, via, ground, heat}]}}
#             (pads and silk: `at` on the board; silk only of footprints with two pads)
#             screws: the mounting holes with the copper near them, see `screws` below; plugging: the connectors and what stands before them, see `plugging`; ways: from pins to capacitors along the copper, see `ways`; currents,
#             grounds: the copper that carries a supply's current, and the ground ends of small capacitors, see there; rings: {net: [[mm all round, layer, from, to]]} of tracks of signals
#             tracks: {net: {layer: {width: length}}}, vias: {net: [[drill, count]]}, zones: {net: {layer: filled area}}}
import copy
import glob
import json
import math
import os
import re
import sys

from kicad_agent import along, mating, plugs
from kicad_agent.boardio import MM, arc_line, flat, in_board as on_board, shape_lines
from kicad_agent.board import PadOf, in_board, layer_name
from kicad_agent.schematic import mm, natural, sheet_key
from kipy.board_types import BoardLayer, BoardText, Footprint3DModel, Pad
from kipy.proto.board import board_pb2, board_types_pb2
from kipy.proto.common.types.base_types_pb2 import GFT_FILLED

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(sys.argv[0]))))
from kicad_review import checks, design, geometry  # noqa: E402
from kicad_review.design import is_ground  # noqa: E402

out = {'project': session.project, 'documents': [d.name for d in session.documents()], 'sheets': [], 'parts': {}}
if 'schematic' in out['documents']:
    sch.nets(fresh=True)
    set_on = sch.on_sheets()
    marks = {}
    for page, name, path, s in sch.sheets():
        scope = sch.api.for_sheet(s)
        marks[sheet_key(s)] = {mm(n.position) for n in scope.get_no_connects()}
        texts = [t.value if hasattr(t, 'value') else getattr(t, 'text', '') for t in scope.get_text()]
        out['sheets'].append({'path': path, 'name': name, 'page': page, 'texts': [t for t in texts if isinstance(t, str) and t.strip()]})
    pages = {sheet_key(s): path for _, _, path, s in sch.sheets()}
    for p in sch.parts():
        q = out['parts'].get(p.ref)
        if q is None:
            a = p.item.attributes
            q = out['parts'][p.ref] = {
                'value': p.value, 'lib': p.lib, 'footprint': p.footprint, 'sheet': pages[sheet_key(p.sheet)],
                'dnp': a.do_not_populate or 'DNP' in set_on[sheet_key(p.sheet)], 'no_bom': a.exclude_from_bill_of_materials,
                'variants': p.variants(), 'datasheet': p.item.datasheet_field.text.value,
                'description': p.item.description_field.text.value or p.item.definition.description_field.text.value,
                'fields': {k: v for k, v in p.fields().items() if v}, 'units': 0, 'pins': []}
        q['units'] += 1
        seen = {(i['num'], i['net']) for i in q['pins']}
        for i in p.pins:
            net = i.net
            if net and net.startswith('unconnected-'):
                net = None
            if (i.number, net) not in seen:
                q['pins'].append({'num': i.number, 'name': i.name, 'type': i.type, 'net': net, 'nc': i.at in marks[sheet_key(p.sheet)]})

FRAMES = {BoardLayer.BL_F_Fab: 'body', BoardLayer.BL_B_Fab: 'body', BoardLayer.BL_F_CrtYd: 'courtyard', BoardLayer.BL_B_CrtYd: 'courtyard'}


def screws(b, parts):
    """[{ref, value, lib, at, hole: mm, net, near: {layer: {net: mm from the hole's middle to its nearest copper}}, bodies: {layer: {ref: the same of
    other parts}}}] of the mounting holes; copper of other nets and bodies up to 6 mm away, on the outer layers"""
    found, zones = [], []
    outer = {BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu}
    for f in parts:
        drilled = [p for p in f.held if (drill := p.item.proto.pad_stack.drill.diameter).x_nm and drill.x_nm == drill.y_nm]  # no slots
        if drilled and (re.search(r'(mounting|screw|fixing).?hole(?!s)', f.lib, re.I) or re.fullmatch(r'(H|MH|HOLE)\d+', f.ref) and len({p.number for p in f.held if p.number}) < 2):
            p = max(drilled, key=lambda p: p.item.proto.pad_stack.drill.diameter.x_nm)
            found.append(({'ref': f.ref, 'value': f.value, 'lib': f.lib, 'at': p.at, 'hole': p.item.proto.pad_stack.drill.diameter.x_nm / MM, 'net': p.net or '', 'near': {}, 'bodies': {}}, f))
    if not found:
        return []
    tracks = [(t.layer, t.net.name, [mm(q) for q in ((t.start, t.mid, t.end) if hasattr(t, 'mid') else (t.start, t.end))], t.width / MM) for t in b.get_tracks() if t.layer in outer]
    vias = [(v.net.name, mm(v.position), v.diameter / MM) for v in b.get_vias()]
    for z in b.get_zones():
        if not z.is_rule_area():
            zones += [(layer, z.net.name if z.net else '', points, geometry.box([(points, None)])) for layer, polys in z.filled_polygons.items() if layer in outer
                      for points in [flat(p.outline.proto) for p in polys]]
    pads = [(f, p) for f in parts for p in f.held]
    shapes = {l: b.get_pad_shapes_as_polygons([p.item for _, p in pads], l) for l in outer}
    for hole, own in found:
        def near(layer, net, mm_away):
            if mm_away < 6 and net != hole['net']:
                nets = hole['near'].setdefault(layer_name(layer), {})
                nets[net] = round(min(max(mm_away, 0), nets.get(net, 9)), 2)
        for layer, net, points, width in tracks:
            near(layer, net, geometry.distance([(points, width)], hole['at']))
        for net, at, size in vias:
            for layer in outer:
                near(layer, net, math.dist(at, hole['at']) - size / 2)
        for layer, net, points, (x0, y0, x1, y1) in zones:
            if x0 - 6 < hole['at'][0] < x1 + 6 and y0 - 6 < hole['at'][1] < y1 + 6:
                near(layer, net, geometry.distance([(points, None)], hole['at']))
        for layer in outer:
            for (f, p), shape in zip(pads, shapes[layer]):
                if f is not own and shape is not None and math.dist(p.at, hole['at']) < 20:
                    near(layer, p.net or '', geometry.distance([(flat(shape.proto.outline), None)], hole['at']))
        for f in parts:
            if f is not own and math.dist(f.at, hole['at']) < 60:
                lines = [on_board(f.item, line) for i in f.items if FRAMES.get(getattr(i, 'layer', None)) == 'body' and hasattr(i.proto, 'shape') for line in shape_lines(i.proto.shape)]
                if lines and (off := geometry.distance([(line, 0) for line in lines], hole['at'])) < 6:
                    hole['bodies'].setdefault('B.Cu' if f.side == 'back' else 'F.Cu', {})[f.ref] = round(off, 2)
    return [hole for hole, _ in found]


def nets_of(b, parts, depths, thick):
    """{net: along.Net}: the copper of all nets with pads"""
    pads = {}
    for f in parts:
        for p in f.held:
            if p.net and p.number:
                pads.setdefault(p.net, []).append((f, p))
    nets = {n: along.Net(depths, thick) for n in sorted(pads)}
    for t in b.get_tracks():
        if n := nets.get(t.net.name):
            n.track(t.layer, arc_line(mm(t.start), mm(t.mid), mm(t.end)) if hasattr(t, 'mid') else [mm(t.start), mm(t.end)], t.width / MM)
    for v in b.get_vias():
        if n := nets.get(v.net.name):
            n.via(mm(v.position), v.diameter / MM, set(v.padstack.layers), v.drill_diameter / MM if v.drill_diameter >= 0.05 * MM else 0)  # `checks.drills` tells of those without
    for z in b.get_zones():
        if not z.is_rule_area() and z.net and (n := nets.get(z.net.name)):
            for layer, polys in z.filled_polygons.items():
                for p in polys:
                    n.fill(layer, flat(p.outline.proto), z.id.value)
    every = [(n, f, p) for n in nets for f, p in pads[n]]
    outlines = {}
    for l in depths:
        for (n, f, p), shape in zip(every, b.get_pad_shapes_as_polygons([p.item for *_, p in every], l) if every else []):
            if shape is not None:
                outlines.setdefault(p.id, {})[l] = flat(shape.proto.outline)
    for n, f, p in every:
        nets[n].pad(f'{f.ref}.{p.number}', p.at, outlines.get(p.id, {}))
    return nets


def ways(parts, nets):
    """{'U1.5': {'C3': [mm along the copper, vias, [layers of filled areas on the way]]}} from the pads of chips and modules to the capacitors on their nets, not for ground.
    Of each pad the twelve nearest that way, and the four that are nearest in a straight line."""
    kind = lambda f: re.match(r'[A-Za-z]*', f.ref)[0].upper()
    chip = lambda f: len(f.held) > 3 and kind(f) not in ('J', 'P', 'CN', 'C', 'R', 'RN', 'L', 'FB', 'D', 'H', 'TP', 'SW')
    pads, out = {}, {}
    for f in parts:
        for p in f.held:
            if p.net in nets and p.number and not is_ground(p.net):
                pads.setdefault(p.net, []).append((f, p))
    for n in sorted(pads):
        net, held = nets[n], [(f.ref, p.at) for f, p in pads[n] if kind(f) == 'C']
        if not held:
            continue
        for f, p in pads[n]:
            if chip(f) and (name := f'{f.ref}.{p.number}') not in out:
                to = {}
                for other, way in net.ways(name).items():
                    if (ref := other.rpartition('.')[0]) in {r for r, _ in held}:
                        to.setdefault(ref, way)
                straight = [r for r, _ in sorted(held, key=lambda h: math.dist(h[1], p.at))[:4]]
                keep = {*sorted(to, key=lambda r: to[r].mm)[:12], *straight}
                out[name] = {r: [w.mm, w.vias, [layer_name(a) for a in w.areas]] for r, w in to.items() if r in keep}
    return out


def currents(d, nets):
    """[{ref, net, own: mm of width that its pads have, least: mm² of copper that all its current goes through, cut: where that is, tracks: mm² if vias were no
    limit, via: [x, y, drill] if it all goes through that one}] of the parts that a supply's current goes through (`checks.carriers`)"""
    out, passes = [], {ref for ref, p in d.parts.items() if not checks.takes(d, p)}
    for ref, on in checks.carriers(d).items():
        for name in sorted(on & set(nets)):
            net = nets[name]
            pads = {n.rpartition('.')[2]: i for i, (n, _, outlines) in enumerate(net.pads) if n.rpartition('.')[0] == ref and outlines}
            others = {n.rpartition('.')[0] for n, *_ in net.pads} - {ref} - passes
            least, cut = net.narrowest(ref, others)
            if not pads or not least:
                continue
            vias, one = net.narrowest(ref, others, 'vias')
            v = net.joins[one[0]][2][1] if vias == 1 else None
            told = []
            for what in cut:
                kind = 'pad' if isinstance(what, tuple) else net.joins[what][2][0]
                if kind == 'pad':
                    told.append(['pad', net.pads[what[1]][0]])
                elif kind == 'track':
                    layer, points, r = net.tracks[net.joins[what][2][1]]
                    told.append(['track', round(2 * r, 3), layer_name(layer), points[0], points[-1]])
                elif kind == 'via':
                    told.append(['via', net.vias[net.joins[what][2][1]][3], net.vias[net.joins[what][2][1]][0]])
                else:
                    told.append(['spokes', net.pads[next(n for n in net.joins[what][:2] if n[0] == 'pad')[1]][0]])
            out.append({'ref': ref, 'net': name, 'own': round(sum(map(net.width, pads.values())), 3), 'least': round(least, 5), 'cut': told,
                        'tracks': round(net.narrowest(ref, others, 'tracks')[0], 5), 'via': [*net.vias[v][0], net.vias[v][3]] if v is not None else None})
    return out


def grounds(d, footprints, nets):
    """{capacitor of 22 nF to 1 uF on a supply: [mm from the edge of its ground pad through the copper of its side to the next via, or to a ground pad of a chip on
    that supply, 'via', 'pad' or null: none within 8 mm]}"""
    out = {}
    for c, supply, ground in checks.small(d):
        if c in out or c not in footprints or ground not in nets:
            continue
        layer = BoardLayer.BL_B_Cu if footprints[c]['side'] == 'back' else BoardLayer.BL_F_Cu
        pad = next((name for name, _, outlines in nets[ground].pads if name.rpartition('.')[0] == c and layer in outlines), None)
        if pad:
            out[c] = nets[ground].hole(pad, layer, {r for r, _ in d.nets[supply] if d.parts[r]['kind'] in checks.CHIP})
    return out


def model_file(name, project):
    """The STEP file of a footprint's model, or None: KiCad's own library has one beside each VRML file"""
    found = re.match(r'\$\{(\w+)\}[/\\]?(.*)', name)
    rest = found[2] if found else name
    if found and found[1] == 'KIPRJMOD' or not found and not os.path.isabs(name):
        places = [os.path.dirname(project)]
    elif found:
        places = [os.environ.get(found[1], ''), os.path.join(os.environ.get('KICAD_LIBRARY_DATA', ''), '3dmodels'), *sorted(glob.glob('/usr/share/kicad*/3dmodels'), reverse=True)]
    else:
        places = ['']
    stem = os.path.splitext(rest)[0]
    return next((f for p in places for end in ('.step', '.stp', '.STEP', '.STP') if os.path.isfile(f := os.path.join(p, stem + end))), None)


def tall(f, project):
    """(mm above the board or None, where that is from)"""
    v = lambda p: (p.x, p.y, p.z)
    for m in (i for i in f.items if isinstance(i, Footprint3DModel)):
        path = m.visible and model_file(m.filename, project)
        if path and (mm_ := plugs.model_height(path, v(m.offset), v(m.rotation), v(m.scale))):
            return mm_, 'by its 3D model'
    return plugs.about('testpoint' if re.match(r'TP\d', f.ref) else plugs.kind(f.ref, f.lib, f.value)[0], f.lib)


def plugging(b, parts, project, screws_):
    """[{ref, kind: side, upright or unsure, ways: [[x, y]] out of the mouth, signs, flat, high, plug: {name, w, h} or null, edge: mm of board before the mouth,
    ahead: [{way, mm, aside, what, high, why, room, hit}], nail, round: [[mm, what, high]]}] of the connectors, as `kicad_agent/mating.py` sees them"""
    edges = []
    for owner, items in ((None, b.get_shapes()), *((f, f.items) for f in parts)):
        for i in items:
            if getattr(i, 'layer', None) == BoardLayer.BL_Edge_Cuts and hasattr(i.proto, 'shape'):
                for line in shape_lines(i.proto.shape):
                    line = on_board(owner.item, line) if owner else line
                    edges += zip(line, line[1:])
    boxes, sides = {}, {'front': [], 'back': []}
    for f in parts:
        drawn = [q for i in f.items if FRAMES.get(getattr(i, 'layer', None)) == 'body' and hasattr(i.proto, 'shape') for line in shape_lines(i.proto.shape) for q in line]
        laid = []
        for i in f.items:
            if isinstance(i, Pad):
                (x, y), size = mm(i.position), max((mm(l.size) for l in i.padstack.copper_layers), default=(0, 0))
                a = i.proto.pad_stack.angle.value_degrees % 180
                w, h = size[::-1] if 45 < a < 135 else size
                laid += [(x - w / 2, y - h / 2), (x + w / 2, y + h / 2)]
        points = drawn or laid
        if not points:
            continue
        x0, y0, x1, y1 = geometry.box([(points, None)])
        boxes[id(f)] = (x0, y0, x1, y1), on_board(f.item, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
        if not f.proto.attributes.do_not_populate and f.ref not in {s['ref'] for s in screws_}:
            sides[f.side if f.side in sides else 'front'].append((f, mating.Part(f.ref, boxes[id(f)][1], *tall(f, project))))
    for s in screws_:  # the heads of screws, on both sides
        if size := checks.screw_of(s):
            r, (x, y) = checks.HEADS[size][0] / 2, s['at']
            for some in sides.values():
                some.append((None, mating.Part(f"the head of the screw at {s['ref']}", [(x - r, y - r), (x + r, y - r), (x + r, y + r), (x - r, y + r)], size, f'an M{size:g} socket head')))
    out, rows = [], {'front': [], 'back': []}
    for f in parts:
        what, plug = plugs.kind(f.ref, f.lib, f.value)
        name = f'{f.lib.split(":")[-1]} {f.value}'
        if what not in ('connector', 'header') or id(f) not in boxes or f.proto.attributes.do_not_populate or len(f.held) < 2 or mating.NO_PLUG.search(name):
            continue
        box, corners = boxes[id(f)]
        side = f.side if f.side in sides else 'front'
        at, others = f.at, [p for g, p in sides[side] if g is not f]
        m = mating.mouth(name, at, f.angle, [(i.number, mm(i.position)) for i in f.items if isinstance(i, Pad)], box, edges)
        flat, high = bool(mating.FLEX.search(name)), next((p.height for g, p in sides[side] if g is f), None)
        size = (plug or {}).get('w') or None, (plug or {}).get('h') or None
        row = {'ref': f.ref, 'kind': m.kind, 'ways': m.ways, 'signs': m.signs, 'flat': flat, 'high': high, 'plug': plug and {'name': plug['name'], 'w': size[0], 'h': size[1]}, 'edge': None, 'ahead': []}
        for way in m.ways:
            row['ahead'] += [{'way': way, 'mm': d, 'aside': aside, 'what': p.ref, 'high': p.height, 'why': p.why, 'room': room, 'hit': hit}
                             for d, aside, p, room, hit in mating.ahead(corners, way, others, flat, high, size)]
        if len(m.ways) == 1:
            row['edge'] = mating.off_edge(mating.face_of(corners, m.ways[0])[0], m.ways[0], edges)
        near = mating.around(corners, others, high, mating.NAIL if flat else mating.BESIDE) if flat or m.kind == 'upright' else []
        row['round'] = [[d, p.ref, p.height] for d, p in near]
        if m.kind == 'side':
            rows[side].append((f.ref, corners, m.ways[0], size[0]))
        out.append(row)
    return {'each': out, 'rows': [r for some in rows.values() for r in mating.beside(some)], 'reach': [mating.AHEAD, mating.FLAT, mating.NAIL, mating.BESIDE]}


def making(b, parts):
    """{pad id: {copper, paste: mm² (of pads soldered with paste); via: [mm from the mask opening to the hole of the nearest via, x, y, what
    covers it], where under 0.5; ground: mm to the nearest via or plated hole that it reaches on its side, where the net is ground; heat: of a large
    pad in the middle of its footprint {within, beside: plated holes of its net in it and up to 1 mm from it, drills: their sizes, planes: {layer: mm² of
    the filled area they reach on other layers}, side: mm² of the one on its own, tracks: ends in it}}}. Paste and mask as the
    pad, the footprint and the board set them; custom rules are not asked."""
    rules = b.get_design_rules().proto.rules
    board, tents = rules.solder_mask_paste, rules.via_protection
    F, B = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu
    sides = {F: (BoardLayer.BL_F_Mask, BoardLayer.BL_F_Paste, 'front_outer_layers'), B: (BoardLayer.BL_B_Mask, BoardLayer.BL_B_Paste, 'back_outer_layers')}
    pads = [(f, p, p.item.proto) for f in parts for p in f.held]
    of = {}  # {id of a footprint: the places of its pads in `pads`}
    for k, (f, *_) in enumerate(pads):
        of.setdefault(id(f), []).append(k)
    outlines = {l: b.get_pad_shapes_as_polygons([p.item for _, p, _ in pads], l) for s, (m, q, _) in sides.items() for l in (s, q)}
    vias, holes = {}, {}
    for v in b.get_vias():
        x, y = mm(v.position)
        vias.setdefault((int(x), int(y)), []).append((x, y, v.drill_diameter / MM, v))
        holes.setdefault(v.net.name, []).append((x, y))
    for _, p, q in pads:
        if q.pad_stack.drill.diameter.x_nm and p.net:
            holes.setdefault(p.net, []).append(p.at)

    def given(name, *places, default):
        return next((getattr(s, name) for s in places if s.HasField(name)), default)

    def drawn(f, shape, place=lambda ps: ps):
        w = shape.attributes.stroke.width.value_nm / MM
        lines = [on_board(f.item, place(l)) for l in shape_lines(shape)]
        full = shape.attributes.fill.fill_type == GFT_FILLED
        return [s for l in lines for s in ([(l, None)] * full + [(l, w)] * (w > 0 or not full))]

    def copper_of(f, p, q, side, i):
        s = q.pad_stack.copper_layers[0]
        if s.shape == board_types_pb2.PSS_CUSTOM and any(  # a pad with a hole in it: KiCad gives only the outer outline
                c.shape.WhichOneof('geometry') != 'segment' and c.shape.attributes.fill.fill_type != GFT_FILLED for c in s.custom_shapes):
            x0, y0, a = q.position.x_nm / MM, q.position.y_nm / MM, math.radians(q.pad_stack.angle.value_degrees)
            place = lambda ps: [(x0 + x * math.cos(a) + y * math.sin(a), y0 - x * math.sin(a) + y * math.cos(a)) for x, y in ps]
            return [d for c in s.custom_shapes for d in drawn(f, c.shape, place)] + [([p.at], min(s.size.x_nm, s.size.y_nm) / MM)]
        return [([(round(x, 4), round(y, 4)) for x, y in flat(outlines[side][i].proto.outline)], None)]
    def stencil(f, paste):
        """[(shapes, a point on them)]: openings of their own in a footprint's paste layer: pads that are no opening of the mask, and drawings"""
        own = [([(flat(outlines[paste][k].proto.outline), None)], pads[k][1].at) for k in of[id(f)]
               if outlines[paste][k] is not None and not any(mask in pads[k][2].pad_stack.layers for mask, *_ in sides.values())]
        for d in f.items:
            if getattr(d, 'layer', None) == paste and hasattr(d.proto, 'shape') and (shapes := drawn(f, d.proto.shape)):
                own.append((shapes, shapes[0][0][len(shapes[0][0]) // 2]))
        return own
    grounds, tracks, places = {}, {}, {}  # places: of the tracks' ends, by squares of 2 mm
    for t in b.get_tracks():
        if is_ground(t.net.name):
            tracks.setdefault((t.net.name, t.layer), []).append((mm(t.start), mm(t.end)))
    fills = {}
    for z in b.get_zones():
        if not z.is_rule_area() and z.net and is_ground(z.net.name):
            for layer, polys in z.filled_polygons.items():
                fills.setdefault((z.net.name, layer), []).extend(along.Fill(flat(p.outline.proto)) for p in polys)

    def to_plane(p, side, outline):
        """mm from a pad to the nearest via or plated hole that it reaches through the copper of its own side; where no way is found (a track that
        ends on the middle of another, or none at all), to the nearest one of the net"""
        net = p.net, side
        if net not in grounds:
            pieces = grounds[net] = geometry.Pieces()
            for k, fill in enumerate(fills.get(net, [])):
                for h in holes.get(p.net, []):
                    if fill.has(h):
                        pieces.join(('fill', k), h)
                for ends in tracks.get(net, []):
                    for e in ends:
                        if fill.has(e):
                            pieces.join(('fill', k), e)
            for one, two in tracks.get(net, []):
                pieces.join(one, two)
        pieces = grounds[net]
        for k, fill in enumerate(fills.get(net, [])):
            if fill.touches(outline):
                pieces.join(('fill', k), p.id)
        if net not in places:
            places[net] = {}
            for e in {e for ends in tracks.get(net, []) for e in ends}:
                places[net].setdefault((int(e[0]) // 2, int(e[1]) // 2), []).append(e)
        x0, y0, x1, y1 = geometry.box([(outline, None)])
        for cx in range(int(x0) // 2 - 1, int(x1) // 2 + 2):
            for cy in range(int(y0) // 2 - 1, int(y1) // 2 + 2):
                for e in places[net].get((cx, cy), []):
                    if geometry.inside(outline, e):
                        pieces.join(e, p.id)
        mine, (x, y) = pieces.of(p.id), p.at
        near = [((h[0] - x) ** 2 + (h[1] - y) ** 2, h) for h in holes.get(p.net, [])]
        at = min((d for d, h in near if pieces.of(h) == mine), default=None) or min((d for d, _ in near), default=None)
        return round(math.sqrt(at), 2) if at is not None else -1
    found, alike, openings, areas = {}, {}, {}, {}
    for i, (f, p, q) in enumerate(pads):
        side = B if f.side == 'back' else F
        mask, paste, outer = sides[side]
        if is_ground(p.net) and side in q.pad_stack.layers and outlines[side][i] is not None:
            found[p.id] = {'ground': to_plane(p, side, flat(outlines[side][i].proto.outline))}
        if q.type != board_types_pb2.PT_SMD or outlines[side][i] is None or mask not in q.pad_stack.layers:
            continue
        own = getattr(q.pad_stack, outer)
        copper = copper_of(f, p, q, side, i)
        over = f.proto.overrides
        grow = 0  # of the paste over the copper; what the pad sets goes before the footprint, that before the board
        if paste in q.pad_stack.layers:
            grow = given('solder_paste_margin', own.solder_paste_settings, over.solder_paste, default=board.paste_margin).value_nm / MM
            ratio = given('solder_paste_margin_ratio', own.solder_paste_settings, over.solder_paste, default=None)
            grow += (ratio.value if ratio else board.paste_margin_ratio) * min(mm(p.item.padstack.copper_layers[0].size))
        size = q.pad_stack.copper_layers[0].size
        key = f.lib, p.number, i - of[id(f)][0], len(of[id(f)]), size.x_nm, size.y_nm, grow  # one footprint many times is worked out once
        if key not in alike:
            put = geometry.area(copper, grow) if paste in q.pad_stack.layers else 0
            if id(f) not in openings:
                openings[id(f)] = stencil(f, paste)
            x0, y0, x1, y1 = geometry.box(copper)
            for k, (shapes, (x, y)) in enumerate(openings[id(f)]):
                if x0 - 0.02 <= x <= x1 + 0.02 and y0 - 0.02 <= y <= y1 + 0.02 and geometry.distance(copper, (x, y)) <= 0.02:
                    if (f.lib, k) not in areas:
                        areas[f.lib, k] = geometry.area(shapes)
                    put += areas[f.lib, k]
            alike[key] = round(geometry.area(copper), 4), round(put, 4)
        entry = found.setdefault(p.id, {})
        entry['copper'], entry['paste'] = alike[key]
        if not entry['paste']:
            continue
        opening = given('solder_mask_margin', own.solder_mask_settings, over.solder_mask, default=board.mask_expansion).value_nm / MM
        x0, y0, x1, y1 = geometry.box(copper)
        near = [(geometry.distance(copper, (x, y)) - opening - hole / 2, x, y, v) for gx in range(int(x0) - 1, int(x1) + 2) for gy in range(int(y0) - 1, int(y1) + 2)
                for x, y, hole, v in vias.get((gx, gy), []) if side in v.padstack.layers]
        if near and (n := min(near, key=lambda n: n[0]))[0] < 0.5:
            stack = n[3].proto.pad_stack
            tent, fill, cap = getattr(stack, outer).solder_mask_mode, stack.drill.filled, stack.drill.capped
            filled = fill == board_types_pb2.VDFM_FILLED or cap == board_types_pb2.VDCM_CAPPED or (tents.fill or tents.cap) and fill in (0, board_types_pb2.VDFM_FROM_DESIGN_RULES)
            tented = tent == board_types_pb2.SMM_MASKED or tent in (0, board_types_pb2.SMM_FROM_DESIGN_RULES) and (tents.tent_back if side == B else tents.tent_front)
            entry['via'] = [round(n[0], 3), n[1], n[2], 'filled' if filled else 'tented' if tented else 'open']

    # Large pads in the middle, for heat
    middle = []    # [(pad, side, its outline, all pads of its number)]
    for f in parts:
        own = [(pads[k][1], k) for k in of.get(id(f), []) if 'copper' in found.get(pads[k][1].id, {}) and pads[k][1].number]
        if len(own) < 5:
            continue
        side = B if f.side == 'back' else F
        usual = sorted(found[p.id]['copper'] for p, _ in own)[len(own) // 2]
        x0, y0, x1, y1 = geometry.box([([p.at for p, _ in own], None)])
        numbers = {}
        for p, k in sorted(own, key=lambda o: -found[o[0].id]['copper']):
            line = flat(outlines[side][k].proto.outline)
            u0, v0, u1, v1 = geometry.box([(line, None)])
            if p.number in numbers or found[p.id]['copper'] > 4 * usual and math.dist(p.at, ((x0 + x1) / 2, (y0 + y1) / 2)) <= max(u1 - u0, v1 - v0) / 2 + 0.1:
                numbers.setdefault(p.number, []).append((p, line))
        middle += [(same[0][0], side, same[0][1], same) for same in numbers.values()]
    nets = {p.net for p, *_ in middle if p.net}
    drilled, filled, ends = {}, {}, {}
    for v in b.get_vias():
        if v.net.name in nets:
            drilled.setdefault(v.net.name, []).append((mm(v.position), v.drill_diameter / MM, v.diameter / MM, set(v.padstack.layers)))
    for _, p, q in pads:
        if p.net in nets and (drill := q.pad_stack.drill.diameter.x_nm):
            drilled.setdefault(p.net, []).append((p.at, drill / MM, max(drill, *(l.size.x_nm for l in q.pad_stack.copper_layers)) / MM, None))
    for z in b.get_zones():
        if not z.is_rule_area() and z.net and z.net.name in nets:
            filled.setdefault(z.net.name, []).extend((layer, points, along.Fill(points)) for layer, polys in z.filled_polygons.items() for points in [flat(p.outline.proto) for p in polys])
    for t in b.get_tracks():
        if t.net.name in nets:
            ends.setdefault((t.net.name, t.layer), []).extend((mm(t.start), mm(t.end)))
    for p, side, line, same in middle:
        near = [(d, h) for h in drilled.get(p.net, []) if math.dist(h[0], p.at) < 20 and (d := geometry.distance([(l, None) for _, l in same], h[0]) - h[1] / 2) <= 1]
        planes, own_side = {}, 0
        for layer, points, fill in filled.get(p.net, []):
            if layer == side:
                own_side += geometry.area([(points, None)]) if fill.touches(line) else 0
            elif any((layers is None or layer in layers) and fill.touches([(x - r, y - r), (x + r, y - r), (x + r, y + r), (x - r, y + r)])
                     for _, ((x, y), _, size, layers) in near for r in [size / 2]):
                planes[layer_name(layer)] = planes.get(layer_name(layer), 0) + round(geometry.area([(points, None)]))
        found[p.id]['heat'] = {'within': sum(d <= 0 for d, _ in near), 'beside': sum(d > 0 for d, _ in near), 'drills': sorted({round(h[1], 2) for _, h in near}), 'planes': planes,
                               'side': round(own_side), 'tracks': sum(geometry.inside(line, e) for e in ends.get((p.net, side), []))}
    return found


if 'board' in out['documents']:
    b = pcb.api
    copper, thickness, depths = [], 0, {}
    for l in (l.proto for l in b.get_stackup().layers):
        if l.enabled:
            thickness += l.thickness.value_nm / MM
            if l.type == board_pb2.BSLT_COPPER:
                depths[l.layer] = thickness
                copper.append({'layer': l.user_name, 't': l.thickness.value_nm / MM})
    nets = [n for n in b.get_nets() if n.name]
    classes, sizes = {}, {}
    for net, c in b.get_netclass_for_nets(nets).items():
        name = '+'.join(n for n in c.proto.constituents if n != 'Default') or 'Default'
        classes[net] = name
        k = c.proto.board
        sizes[name] = {'track': k.track_width.value_nm / MM, 'clearance': k.clearance.value_nm / MM}
    silk = {BoardLayer.BL_F_SilkS, BoardLayer.BL_B_SilkS}
    board_parts = pcb.parts()
    for f in board_parts:  # each asked for once: kicad-python unpacks and packs a footprint anew every time
        f.items, f.proto = list(f.item.definition.items), f.item.proto
        f.held = sorted((PadOf(f, i) for i in f.items if isinstance(i, Pad)), key=lambda p: natural(p.number))
    footprints, laid = {}, making(b, board_parts)
    for f in board_parts:
        pads = [{'num': p.number, 'net': p.net, 'at': p.at, 'size': max((mm(l.size) for l in p.item.padstack.copper_layers), default=(0, 0)),
                 'pin': p.item.proto.symbol_pin.name, 'type': p.item.proto.symbol_pin.type,
                 'hole': p.item.proto.pad_stack.drill.diameter.x_nm / MM, **laid.get(p.id, {})} for p in f.held]
        lines, texts, extent = [], [], {}
        two = len({p['num'] for p in pads if p['num']}) == 2
        for i in f.items:
            layer = getattr(i, 'layer', None)
            if layer in FRAMES and hasattr(i.proto, 'shape'):  # in the footprint's own frame, whose origin is what a position file gives
                extent.setdefault(FRAMES[layer], []).extend(q for line in shape_lines(i.proto.shape) for q in line)
            if two and layer in silk:
                if hasattr(i.proto, 'shape'):
                    lines += [[(round(x, 3), round(y, 3)) for x, y in on_board(f.item, line)] for line in shape_lines(i.proto.shape)]
                elif isinstance(i, BoardText):
                    texts.append([i.value, in_board(f.item, i.position)])
        for i in f.items:
            if isinstance(i, Pad) and i.number:
                (x, y), (w, h) = mm(i.position), max((mm(l.size) for l in i.padstack.copper_layers), default=(0, 0))
                a = i.proto.pad_stack.angle.value_degrees % 180
                w, h = (h, w) if 45 < a < 135 else (w, h)
                extent.setdefault('pads', []).extend([(x - w / 2, y - h / 2), (x + w / 2, y + h / 2)])
        a = f.proto.attributes
        footprints.setdefault(f.ref, {
            'lib': f.lib, 'value': f.value, 'at': f.at, 'angle': f.angle, 'side': f.side, 'pads': pads, 'silk': lines, 'texts': texts,
            'spans': {k: [round(max(v) - min(v), 2) for v in zip(*ps)] for k, ps in extent.items()},
            'middles': {k: [round((min(v) + max(v)) / 2, 3) for v in zip(*ps)] for k, ps in extent.items()},
            'mount': {board_types_pb2.FMS_SMD: 'smd', board_types_pb2.FMS_THROUGH_HOLE: 'th'}.get(a.mounting_style, ''),
            'dnp': a.do_not_populate, 'no_bom': a.exclude_from_bill_of_materials, 'no_pos': a.exclude_from_position_files})
    tracks, vias, zones = {}, {}, {}
    alike = {}  # {what a track is: how many times it is there}; its length counts once
    for t in b.get_tracks():
        this = t.net.name, layer_name(t.layer), t.width, *sorted((mm(t.start), mm(t.end))), mm(t.mid) if hasattr(t, 'mid') else None
        alike[this] = alike.get(this, 0) + 1
        if alike[this] > 1:
            continue
        layer = tracks.setdefault(t.net.name, {}).setdefault(layer_name(t.layer), {})
        w = f'{t.width / MM:g}'
        layer[w] = layer.get(w, 0) + t.length() / MM
    for v in b.get_vias():
        d = vias.setdefault(v.net.name, {})
        k = f'{v.drill_diameter / MM:g}'
        d[k] = d.get(k, 0) + 1

    def area(line):
        ps = [mm(n.point) for n in line.nodes if n.has_point]
        return abs(sum(a[0] * c[1] - c[0] * a[1] for a, c in zip(ps, ps[1:] + ps[:1]))) / 2
    for z in b.get_zones():
        if z.is_rule_area() or not z.net:
            continue
        for layer, polys in z.filled_polygons.items():
            d = zones.setdefault(z.net.name, {})
            d[layer_name(layer)] = d.get(layer_name(layer), 0) + sum(area(p.outline) - sum(map(area, p.holes)) for p in polys)
    d = design.Design(copy.deepcopy({k: out[k] for k in ('project', 'parts')}))
    nets = nets_of(b, board_parts, depths, {l: t for l, t in zip(depths, (c['t'] for c in copper))})
    carried = currents(d, nets)
    # a second way is meant for a supply, known as one or not
    quiet = {c['net'] for c in carried} | set(zones) | {n for n in d.nets if is_ground(n) or d.supply(n) or any((v or 0) > 9e-9 and end and is_ground(end) for _, v, end in d.capacitors(n))}
    out['board'] = {'outline': pcb.outline(), 'copper': copper, 'thickness': thickness, 'classes': classes, 'sizes': sizes,
                    'footprints': footprints, 'screws': (holes := screws(b, board_parts)), 'plugging': plugging(b, board_parts, session.project, holes), 'ways': ways(board_parts, nets),
                    'currents': carried, 'grounds': grounds(d, footprints, nets), 'rings': {n: [[mm_, layer_name(l), *ends] for mm_, l, *ends in r] for n, net in nets.items() if n not in quiet and (r := net.rings())}, 'tracks': tracks, 'doubled': [[*k[:2], *k[3:5], n] for k, n in alike.items() if n > 1], 'vias': vias, 'zones': zones}
json.dump(out, open(sys.argv[1], 'w'))
