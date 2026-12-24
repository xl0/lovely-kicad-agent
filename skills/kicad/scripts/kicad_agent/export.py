"""Files made from the open documents, unsaved edits included."""
import os
import shutil
import zipfile

from kipy.board_jobs import Export3DSettings, PlotSettings, PositionExportSettings
from kipy.proto.board.board_jobs_pb2 import Board3DFormat, PositionFormat, PositionSide
from kipy.proto.common.types.enums_pb2 import Units
from kipy.proto.common.types.jobs_pb2 import JobStatus
from kipy.schematic_jobs import BOMField, BOMFieldSettings

from .board import layer_name
from .session import Problem

FAB = ('F.Paste', 'B.Paste', 'F.SilkS', 'B.SilkS', 'F.Mask', 'B.Mask', 'Edge.Cuts')
KINDS = ('pdf', 'gerbers', 'pos', 'bom', 'step', 'netlist')


def export(session, kinds, out, fields=('Reference', 'Value', 'Footprint', '${QUANTITY}')):
    """Writes `kinds` into the directory `out`; returns the paths. `gerbers` brings the drill files and a zip of both.
    `fields`: the bill of materials' columns; parts alike in all but the reference share a line."""
    name = os.path.basename(session.project)
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    made = []

    def done(result, path):
        if result.proto.status == JobStatus.JS_ERROR or not os.path.exists(path):
            raise Problem(f'{path}: {result.proto.message or "KiCad made no file"}')
        made.append(path)

    for kind in kinds:
        if kind == 'pdf':
            done(session.sch.for_jobs().export_pdf(f'{out}/{name}.pdf'), f'{out}/{name}.pdf')
        elif kind == 'netlist':
            done(session.sch.for_jobs().export_netlist(f'{out}/{name}.net'), f'{out}/{name}.net')
        elif kind == 'bom':
            settings = BOMFieldSettings()
            columns = []
            for f in fields:
                column = BOMField()
                column.proto.name, column.proto.label = f, f.strip('${}').title() if f.startswith('$') else f
                column.proto.group_by = f not in ('Reference', '${QUANTITY}')
                columns.append(column)
            settings.fields = columns
            done(session.sch.for_jobs().export_bom(f'{out}/{name}-bom.csv', settings, exclude_dnp=True, group_symbols=True), f'{out}/{name}-bom.csv')
        elif kind == 'pos':
            settings = PositionExportSettings()
            settings.side = PositionSide.PS_BOTH
            settings.format = PositionFormat.PF_CSV
            settings.units = Units.U_MM
            settings.single_file = settings.naked_filename = True
            done(session.pcb.for_jobs().export_position(f'{out}/{name}-pos.csv', settings), f'{out}/{name}-pos.csv')
        elif kind == 'step':
            settings = Export3DSettings()
            settings.format = Board3DFormat.B3D_STEP
            settings.export_board_body = settings.export_components = True
            settings.include_unspecified = settings.substitute_models = settings.overwrite = True
            done(session.pcb.for_jobs().export_3d(f'{out}/{name}.step', settings), f'{out}/{name}.step')
        elif kind == 'gerbers':
            d = f'{out}/gerbers'
            if os.path.exists(d):  # a layer that is gone must not stay in the zip
                shutil.rmtree(d)
            os.makedirs(d)
            enabled = session.pcb.api.get_enabled_layers()
            settings = PlotSettings()
            settings.layers = [l for l in enabled if layer_name(l).endswith('.Cu') or layer_name(l) in FAB]
            settings.scale = 1
            settings.plot_reference_designators = True
            settings.subtract_solder_mask_from_silk = True
            done(session.pcb.for_jobs().export_gerbers(d + '/', settings), d)
            session.pcb.api.export_drill_excellon(d + '/', combine_pth_npth=False)
            with zipfile.ZipFile(f'{out}/{name}-gerbers.zip', 'w', zipfile.ZIP_DEFLATED) as z:
                for f in sorted(os.listdir(d)):
                    z.write(f'{d}/{f}', f)
            made.append(f'{out}/{name}-gerbers.zip')
    return made
