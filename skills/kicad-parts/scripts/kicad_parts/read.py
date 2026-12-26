# Run by `kb check` as `kc py read.py OUT.json`: what has to be bought, as the design is open in KiCad. Reads only.
#   project  path without extension
#   parts    {ref: {value, footprint, datasheet, fields: {name: text}, dnp, no_bom, nets: [net names], pins: [[net, pin type]], pads,
#                  board: {name: text}, copper: its pads have neither paste nor holes, so nothing is soldered on,
#                  land: [[number, x, y, width, height]] of the numbered pads, mm, in the footprint's own unturned frame,
#                  fab: [width, height] of what is drawn on its Fab layer, in that frame, or null}}
# `board`: the fields of the footprint, where they may say something else than the symbol's.
# `footprint` and `pads` (distinct pad numbers, 0: not on the board) are the board's where the board has the part: that is what gets
# assembled; `drawn` is the schematic's footprint where it is another.
import json
import sys

from kipy.board_types import Field, Pad
from kipy.proto.board.board_types_pb2 import BoardLayer
from kicad_agent.boardio import shape_lines
from kicad_agent.schematic import mm

out = {'project': session.project, 'parts': {}}
documents = [d.name for d in session.documents()]
if 'schematic' in documents:
    sch.nets(fresh=True)
    set_on = sch.on_sheets()
    from kicad_agent.schematic import sheet_key
    for p in sch.parts():
        q = out['parts'].get(p.ref)
        if q is None:
            a = p.item.attributes
            on = set_on[sheet_key(p.sheet)]
            q = out['parts'][p.ref] = {
                'value': p.value, 'footprint': p.footprint, 'datasheet': p.item.datasheet_field.text.value,
                'fields': {k: v for k, v in p.fields().items() if v}, 'dnp': a.do_not_populate or 'DNP' in on,
                'no_bom': a.exclude_from_bill_of_materials or 'not in BOM' in on, 'nets': [], 'pins': [], 'pads': 0}
        for i in p.pins:
            if i.net and not i.net.startswith('unconnected-'):
                q['pins'].append([i.net, i.type])
                if i.net not in q['nets']:
                    q['nets'].append(i.net)
if 'board' in documents:
    for f in pcb.parts():
        q = out['parts'].get(f.ref)
        lib = f.lib
        if q is None:
            if 'schematic' in documents:
                continue  # logos, holes and the like that only the board has
            q = out['parts'][f.ref] = {'value': f.item.value_field.text.value, 'footprint': lib, 'datasheet': '', 'fields': {},
                                       'dnp': f.item.attributes.do_not_populate, 'no_bom': f.item.attributes.exclude_from_bill_of_materials,
                                       'nets': list(dict.fromkeys(d.net for d in f.pads if d.net and not d.net.startswith('unconnected-')))}
        if q['footprint'].split(':')[-1] != lib.split(':')[-1]:
            q['drawn'] = q['footprint']
            q['footprint'] = lib
        q['pads'] = len({d.number for d in f.pads if d.number})
        pads = [i for i in f.item.definition.items if isinstance(i, Pad)]
        q['copper'] = bool(pads) and not any(d.padstack.drill.diameter.x or {BoardLayer.BL_F_Paste, BoardLayer.BL_B_Paste} & set(d.padstack.layers) for d in pads)
        drawn = [xy for i in f.item.definition.items if getattr(i, 'layer', None) in (BoardLayer.BL_F_Fab, BoardLayer.BL_B_Fab) and hasattr(i.proto, 'shape')
                 for line in shape_lines(i.proto.shape) for xy in line]
        q['fab'] = [round(max(v) - min(v), 3) for v in zip(*drawn)] if drawn else None
        q['land'] = []
        for d in pads:
            if d.number and d.padstack.copper_layers:
                (x, y), (w, h) = mm(d.position), max((mm(l.size) for l in d.padstack.copper_layers), key=max)
                if 45 < d.padstack.angle.degrees % 180 < 135:
                    w, h = h, w
                q['land'].append([d.number, x, y, w, h])
        q['board'] = {i.name: i.text.value for i in f.item.definition.items if isinstance(i, Field) and i.text.value}

with open(sys.argv[1], 'w') as f:
    json.dump(out, f)
