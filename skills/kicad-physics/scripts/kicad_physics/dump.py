# Run by `kp` as `kc py dump.py OUT.json`: what the checks need of the open board, in mm, as KiCad has it now (no file is read
# but the project's tuning profiles, which the API doesn't give). Reads only.
#   stackup  [{kind: copper|dielectric|mask, layer, t, (sub: [{t, er, tand, material, freq}]), (er)}], top to bottom
#   nets     {name: {class, profile}}
#   sizes    {net: {layer: [w_min, w_opt, w_max, gap_min, gap_opt, gap_max]}}: what the rules ask of new tracks (GetRoutingRules)
#   profiles [tuning profiles of the project file, as KiCad writes them]
#   tracks   [{net, layer, w, a, b, (mid)}]; vias [{net, at, d, drill, layers}]; pads [{ref, num, net, at, power, drill, shapes: {layer: polygon}}]
#            (power: the symbol's pin is a power input or output; pin: its electrical type (KiCad's EPT_ number) and name;
#            drill: of a plated hole, else 0)
#   zones    [{net, layer, outline, holes, narrow}]: filled copper; narrow: its thermal spokes' width, the narrowest copper it
#            surely has (its minimum width is only a floor)
#   parts    {ref: {value, footprint, about (its description), dnp}}
#   edges    [polyline]: the lines of Edge.Cuts (the board's outline and cut-outs), footprints' included
import json
import os
import sys

from kicad_agent.boardio import MM, Rules, flat, in_board, shape_lines
from kipy.board_types import ArcTrack
from kipy.board_types import BoardLayer
from kipy.proto.board import board_pb2

if 'board' not in [d.name for d in session.documents()]:
    sys.exit('This project has no board yet. From the schematic alone: `kp power --draft`, and the sums of `kp calc`')
b = pcb.api
names, stack = {}, []
for l in b.get_stackup().layers:
    p = l.proto
    if not p.enabled:
        continue
    if p.type == board_pb2.BSLT_COPPER:
        names[p.layer] = p.user_name
        stack.append({'kind': 'copper', 'layer': p.user_name, 't': p.thickness.value_nm / MM})
    elif p.type == board_pb2.BSLT_DIELECTRIC:
        stack.append({'kind': 'dielectric', 't': p.thickness.value_nm / MM, 'sub': [
            {'t': s.thickness.value_nm / MM, 'er': s.epsilon_r, 'tand': s.loss_tangent, 'material': s.material_name,
             'freq': s.spec_frequency if s.HasField('spec_frequency') else None} for s in p.dielectric.layer]})
    elif p.type == board_pb2.BSLT_SOLDERMASK:
        stack.append({'kind': 'mask', 'layer': p.user_name, 't': (p.soldermask.thickness.value_nm or p.thickness.value_nm) / MM,
                      'er': p.soldermask.epsilon_r or None})
copper = list(names)

nets = [n for n in b.get_nets() if n.name]
classes = b.get_netclass_for_nets(nets)
rules = Rules(b, copper)
sizes = {}
for n in nets:
    g = rules.group.get(n.name)
    if g is not None:
        sizes[n.name] = {names[l]: [getattr(getattr(s, k), m) / MM if s.HasField(k) and getattr(s, k).HasField(m) else None
                                    for k in ('track_width', 'pair_gap') for m in ('min', 'opt', 'max')]
                         for l in copper if (s := rules.size(g, l))}

P = lambda v: [v.x / MM, v.y / MM]
tracks = []
for t in b.get_tracks():
    if t.layer in names:
        tracks.append({'net': t.net.name, 'layer': names[t.layer], 'w': t.width / MM, 'a': P(t.start), 'b': P(t.end)}
                      | ({'mid': P(t.mid)} if isinstance(t, ArcTrack) else {}))
vias = [{'net': v.net.name, 'at': P(v.position), 'd': v.diameter / MM if v.diameter else None, 'drill': v.drill_diameter / MM,
         'layers': [names[x] for x in v.padstack.layers if x in names]} for v in b.get_vias()]
pads = b.get_pads()
shapes = {l: b.get_pad_shapes_as_polygons(pads, l) for l in copper}
refs = {p.id.value: f.reference_field.text.value for f in b.get_footprints() for p in f.definition.pads}
POWER = (8, 9)    # EPT_POWER_INPUT, EPT_POWER_OUTPUT: the symbol's pin
pad_list = [{'ref': refs.get(p.id.value, ''), 'num': p.number, 'net': p.net.name if p.net else '', 'at': P(p.position),
             'power': p.proto.symbol_pin.type in POWER, 'pin': (p.proto.symbol_pin.type, p.proto.symbol_pin.name),
             'drill': p.proto.pad_stack.drill.diameter.x_nm / MM if p.proto.type == 1 else 0,    # PT_PTH
             'shapes': {names[l]: [P(n.point) for n in s[i].outline.nodes if n.has_point] for l, s in shapes.items() if s[i]}}
            for i, p in enumerate(pads)]
parts = {f.reference_field.text.value: {'value': f.value_field.text.value, 'footprint': str(f.definition.id).split(':')[-1], 'about': f.description_field.text.value,
                                        'dnp': f.attributes.do_not_populate} for f in b.get_footprints()}
zones = []
for z in b.get_zones():
    if z.is_rule_area():
        continue
    spoke = z.proto.copper_settings.connection.thermal_spokes.width.value_nm / MM or None
    for layer, polys in z.filled_polygons.items():
        if layer in names:
            zones += [{'net': z.net.name if z.net else '', 'layer': names[layer], 'outline': flat(q.proto.outline),
                       'holes': [flat(h) for h in q.proto.holes], 'narrow': spoke} for q in polys]

edges = [line for s in b.get_shapes() if s.layer == BoardLayer.BL_Edge_Cuts for line in shape_lines(s.proto.shape)]
edges += [in_board(f, line) for f in b.get_footprints() for s in f.definition.items
          if getattr(s, 'layer', None) == BoardLayer.BL_Edge_Cuts and hasattr(s.proto, 'shape') for line in shape_lines(s.proto.shape)]

project = b.get_project()
pro = os.path.join(project.path, project.name + '.kicad_pro')
profiles = json.load(open(pro)).get('tuning_profiles', {}).get('tuning_profiles_impedance_geometric', []) if os.path.exists(pro) else []
json.dump({'board': b.name, 'project': pro, 'stackup': stack, 'profiles': profiles,
           # KiCad merges a net's classes into one "Effective for net: ...": the names of those it is made of
           'nets': {n: {'class': '+'.join(x for x in c.proto.constituents if x != 'Default') or 'Default', 'profile': c.proto.board.tuning_profile or None}
                    for n, c in classes.items()},
           'sizes': sizes, 'tracks': tracks, 'vias': vias, 'pads': pad_list, 'zones': zones, 'parts': parts, 'edges': edges}, open(sys.argv[1], 'w'))
