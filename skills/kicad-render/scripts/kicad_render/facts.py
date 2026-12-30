# Run by `kv` as `kc py facts.py OUT.json`: what a picture needs of the open board beside its GLB. Reads only. mm, y down.
#   project; variant; key: changes when the board, its variant, its 3D models or the KiCad that exports them do; finish: as the stackup names it, or None
#   named: references whose footprint names a 3D model; bare: those that name none, but stand for a part (not left out of the parts list or the placement file,
#   of a mounting type, more than one pad: no holes, jumpers, test points, marks); dnp: references not fitted in this variant; places: {reference: [x, y, 'top' or 'bottom']}
import hashlib
import json
import os
import re
import sys
import tempfile

from kicad_agent.export import fitted_on_board
from kicad_agent.schematic import mm
from kicad_agent.session import PREFIX
from kipy.board_types import BoardLayer
from kipy.proto.board.board_types_pb2 import FootprintMountingStyle
from kipy.proto.common.types.enums_pb2 import PathType

project = os.path.realpath(pcb.session.project)
variant = pcb.variant()
with tempfile.TemporaryDirectory() as tmp:
    pcb.api.save_as(f'{tmp}/board.kicad_pcb')
    with open(f'{tmp}/board.kicad_pcb') as f:
        text = f.read()
stamp = lambda path: f'{path} {os.stat(path).st_size} {os.stat(path).st_mtime_ns}' if os.path.exists(path) else f'{path} is not there'
stock = pcb.session.client.get_paths()[PathType.PATH_STOCK_3DMODELS]


def folder(m):
    if m[1] == 'KIPRJMOD':
        return os.path.dirname(project)
    return os.environ.get(m[1]) or (stock if re.fullmatch(r'KICAD\d*_3DMODEL_DIR|KISYS3DMOD', m[1]) else m[0])


# what the GLB hangs on beside the board: the 3D models, whether they are there, and who writes it
beside = [os.path.join(os.path.dirname(project), re.sub(r'\$[{(](\w+)[})]', folder, name)) for name in sorted(set(re.findall(r'\(model\s+"([^"]+)"', text)))]
key = hashlib.sha256('\n'.join([text, str(variant), *map(stamp, [*beside, f'{PREFIX}/bin/_pcbnew.kiface', *(sys.modules[f'kicad_agent.{m}'].__file__ for m in ('look', 'export'))])]).encode())


def stands_for_part(p):
    a = p.item.attributes
    return len(p.pads) > 1 and a.mounting_style in (FootprintMountingStyle.FMS_THROUGH_HOLE, FootprintMountingStyle.FMS_SMD) and not (
        a.not_in_schematic or a.exclude_from_bill_of_materials or a.exclude_from_position_files)


finish = re.search(r'\(copper_finish "([^"]*)"\)', text)
with open(sys.argv[1], 'w') as f:
    json.dump({'project': project, 'variant': str(variant), 'key': key.hexdigest()[:16], 'finish': finish and finish[1],
               'dnp': sorted(r for r, fitted in fitted_on_board(session, variant).items() if not fitted),
               'named': sorted({p.ref for p in pcb.parts() if p.ref and p.item.definition.models}),
               'bare': sorted({p.ref for p in pcb.parts() if p.ref and not p.item.definition.models and stands_for_part(p)}),
               'places': {p.ref: [*mm(p.item.position), 'bottom' if p.item.layer == BoardLayer.BL_B_Cu else 'top'] for p in pcb.parts() if p.ref}}, f)
