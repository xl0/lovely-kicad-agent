# Run by `kp power --draft` as `kc py netlist.py OUT.json`: the schematic open in KiCad, with those of dump.py's things that a draft needs. Reads only.
#   pads     [{ref, num, net, pin}] and parts {ref: {value, footprint, about, dnp}}, as there; nets: all of class Default; zones, sizes: empty
#   missing  [ref] of the parts that the board lacks though it should have them; null: there is no board
# Without a schematic nothing is written.
import json
import sys

from kicad_agent.schematic import pads_of, sheet_key
from kipy.proto.common.types.base_types_pb2 import ElectricalPinType

documents = [d.name for d in session.documents()]
if 'schematic' in documents:
    sch.nets(fresh=True)
    pads, parts, due, set_on, above = {}, {}, set(), sch.on_sheets(), sch.above()
    for p in sch.parts():
        a = p.item.attributes
        parts[p.ref] = {'value': p.value, 'footprint': p.footprint.split(':')[-1], 'about': p.item.description_field.text.value or p.item.definition.description_field.text.value,
                        'dnp': a.do_not_populate or 'DNP' in set_on[sheet_key(p.sheet)]}
        if p.pins and not a.exclude_from_board and not any(y.exclude_from_board for y in above.get(sheet_key(p.sheet), [])):
            due.add(p.ref)
        for q in p.pins:
            for number in pads_of(q.number):
                pads[p.ref, number] = {'ref': p.ref, 'num': number, 'net': q.net or '', 'pin': (ElectricalPinType.Value(f'EPT_{q.type.upper()}'), q.name)}
    missing = sorted(due - {f.reference_field.text.value for f in pcb.api.get_footprints()}) if 'board' in documents else None
    json.dump({'project': session.project + '.kicad_pro', 'pads': list(pads.values()), 'parts': parts, 'zones': [], 'sizes': {},
               'nets': {q['net']: {'class': 'Default', 'profile': None} for q in pads.values() if q['net']}, 'missing': missing}, open(sys.argv[1], 'w'))
