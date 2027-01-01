"""Files made from the open documents, unsaved edits included."""
import os
import re
import shutil
import zipfile

from kipy.board_jobs import Export3DSettings, PlotSettings, PositionExportSettings
from kipy.proto.board.board_commands_pb2 import BoardOriginType
from kipy.proto.board.board_jobs_pb2 import Board3DFormat, PositionFormat, PositionSide
from kipy.proto.common.types.enums_pb2 import Units
from kipy.proto.common.types.jobs_pb2 import JobStatus
from kipy.schematic_jobs import BOMField, BOMFieldSettings, PlotSettings as SheetPlotSettings

from .board import layer_name
from .facts import names
from .look import on_copy
from .schematic import mm, natural, sheet_key
from .session import DEFAULT, Problem

FAB = ('F.Paste', 'B.Paste', 'F.SilkS', 'B.SilkS', 'F.Mask', 'B.Mask', 'Edge.Cuts')
OF_BOARD = ('gerbers', 'pos', 'step', 'glb', 'assembly')
FIELDS = ('Reference', 'Value', 'Footprint', '${QUANTITY}')
KINDS = ('pdf', 'gerbers', 'pos', 'bom', 'step', 'glb', 'assembly', 'netlist')


def pick_variant(session, kinds, asked):
    """The design variant to export, by the name that jobs take, and a line that tells it: none in a project without variants.
    Looks first: KiCad refuses a name it does not know, but does not tell which there are."""
    documents = session.documents()
    known = {d.name: [v.name for v in d.api.get_variants()] for d in documents}
    every = sorted({n for of in known.values() for n in of})
    if not every and asked in (None, 'default'):
        return DEFAULT, []
    told = 'there are ' + ', '.join(map(repr, every)) + ' and default' if every else 'the project has none'
    if asked is None:
        shown = {d.name: d.variant() for d in documents}
        if len(set(shown.values())) > 1:
            raise Problem('which design variant? ' + ', '.join(
                f'the {d} shows {"the default one" if v == DEFAULT else repr(v)}' for d, v in shown.items()) + f'. Say --variant NAME: {told}')
        variant = shown[documents[0].name]
    else:
        variant = DEFAULT if asked == 'default' and asked not in every else asked
    for d in ('schematic', 'board'):
        if variant != DEFAULT and variant not in known.get(d, []) and any((k in OF_BOARD) == (d == 'board') for k in kinds):
            raise Problem(f'the {d} has no design variant {variant!r}' + (
                ', the schematic has: `kc sync` is due' if variant in known.get('schematic', []) else f'; {told}'))
    return variant, [f'design variant: {"the default one" if variant == DEFAULT else repr(variant)}' + (', as shown' if asked is None else '') +
                     ('; the netlist has all of them' if 'netlist' in kinds else '')]


def in_variant(item, variant):
    """What a symbol, sheet or footprint has in a design variant: its record of it, or itself if it has none."""
    return next((v for v in item.variants if v.name == variant), item)


def fitted_on_board(session, variant):
    """{reference: whether it is fitted}. Several footprints of one reference, for a variant with another one: any of them."""
    found = {}
    for p in session.pcb.parts():
        own = in_variant(p.item, variant)
        found[p.ref] = found.get(p.ref, False) or not (p.item.attributes if own is p.item else own).do_not_populate
    return found


def contradictions(session, variant):
    """How the bill of materials (from the schematic) and the placement file (from the board) disagree on what is fitted, in words.
    A part that is meant for one of them only is none: no footprint, not in BOM, not on board, not in schematic."""
    board, above, schematic, due = fitted_on_board(session, variant), session.sch.above(), {}, set()
    for p in session.sch.parts():
        own, sheets = in_variant(p.item, variant).attributes, above.get(sheet_key(p.sheet), [])
        own_sheets = [in_variant(y, variant) for y in sheets]
        fitted = not (own.do_not_populate or any(y.dnp for y in own_sheets))
        schematic[p.ref] = schematic.get(p.ref, False) or fitted
        if fitted and p.footprint and not (own.exclude_from_bill_of_materials or any(y.exclude_from_bom for y in own_sheets) or
                                           p.item.attributes.exclude_from_board or any(y.exclude_from_board for y in sheets)):
            due.add(p.ref)
    marked = {p.ref for p in session.pcb.parts() if p.item.attributes.not_in_schematic or p.item.attributes.exclude_from_position_files}
    both = schematic.keys() & board.keys()
    found = (('fitted by the schematic, DNP on the board', {r for r in both if schematic[r] and not board[r]}),
             ('fitted by the board, DNP in the schematic', {r for r in both if board[r] and not schematic[r]}),
             ('missing on the board', due - board.keys()),
             ('missing in the schematic', {r for r, fitted in board.items() if fitted} - schematic.keys() - marked))
    return '; '.join(f'{what}: {names(sorted(refs, key=natural), 8)}' for what, refs in found if refs)


def export(session, kinds, out, fields=FIELDS, variant=None):
    """Writes `kinds` into the directory `out`; returns the paths, which design variant it was if there are any, and what the placement
    file leaves out. `gerbers` brings the drill files and a zip of both. `fields`: the bill of materials' columns; parts alike in all
    but the reference share a line. `variant`: a name or 'default'; None: the one that is shown. A named one is in the files' names."""
    variant, told = pick_variant(session, kinds, variant)
    if {'bom', 'pos'} & {*kinds} and len(session.documents()) == 2 and (differ := contradictions(session, variant)):
        if {'bom', 'pos'} <= {*kinds}:
            raise Problem(f'nothing written: BOM and placement file would contradict each other. {differ}. `kc sync` is due (first --dry: '
                          'it removes what is missing in the schematic, unless marked "not in schematic")')
        told.append(f'WARNING: schematic and board disagree, `kc sync` is due: {differ}')
    project = os.path.basename(session.project)
    suffix = '' if variant == DEFAULT else '-' + re.sub(r'[\\/:*?"<>|]', '_', variant)
    name = project + suffix
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    made = []

    def done(result, path):
        if result.proto.status == JobStatus.JS_ERROR or not os.path.exists(path):
            raise Problem(f'{path}: {result.proto.message or "KiCad made no file"}')
        made.append(path)

    for kind in kinds:
        if kind == 'pdf':
            settings = SheetPlotSettings()
            settings.variant = variant
            settings.plot_drawing_sheet = True
            settings.plot_all = True  # KiCad's default is the current sheet alone
            done(session.sch.api.export_pdf(f'{out}/{name}.pdf', settings), f'{out}/{name}.pdf')
            told.append('the pdf is of the schematic, all its sheets; the board is in the gerbers and `kc look --all`')
        elif kind == 'netlist':
            done(session.sch.api.export_netlist(f'{out}/{project}.net', variant_name=variant), f'{out}/{project}.net')
        elif kind == 'bom':
            settings = BOMFieldSettings()
            columns = []
            for f in fields:
                column = BOMField()
                column.proto.name, column.proto.label = f, f.strip('${}').title() if f.startswith('$') else f
                column.proto.group_by = f not in ('Reference', '${QUANTITY}')
                columns.append(column)
            settings.fields = columns
            done(session.sch.api.export_bom(f'{out}/{name}-bom.csv', settings, exclude_dnp=True, group_symbols=True, variant_name=variant),
                 f'{out}/{name}-bom.csv')
            q = "'"  # the shell would take ${QUANTITY} for a variable
            more = sorted({k for p in session.sch.parts() for k, v in p.fields().items() if v} - {*fields})
            if more and list(fields) == list(FIELDS):
                told.append(f'bill of materials columns: {", ".join(f.strip("${}").title() if f.startswith("$") else f for f in fields)}. '
                            f'The parts also have {", ".join(more)}: for order numbers (LCSC, MPN, ...) name them, `--fields {q}Reference,Value,Footprint,{more[0]},${{QUANTITY}}{q}`')
        elif kind == 'pos':
            settings = PositionExportSettings()
            settings.side = PositionSide.PS_BOTH
            settings.format = PositionFormat.PF_CSV
            settings.units = Units.U_MM
            settings.single_file = settings.naked_filename = True
            settings.variant = variant
            settings.exclude_dnp = True  # as in the bill of materials
            done(session.pcb.api.export_position(f'{out}/{name}-pos.csv', settings), f'{out}/{name}-pos.csv')
            origin = mm(session.pcb.api.get_origin(BoardOriginType.BOT_DRILL))
            told.append('position file: millimetres, ' + (f'from the drill/place origin ({origin[0]:g},{origin[1]:g} on the page), as the person set it; the '
                                                         'gerbers and drill files are in page coordinates' if any(origin) else 'in page coordinates (no drill/place origin set)'))
            absent = sorted((r for r, fitted in fitted_on_board(session, variant).items() if not fitted), key=natural)
            if absent:
                told.append(f'not fitted, so not in the placement file: {len(absent)} ({" ".join(absent[:8])}{" ..." * (len(absent) > 8)})')
        elif kind == 'step':
            settings = Export3DSettings()
            settings.format = Board3DFormat.B3D_STEP
            settings.export_board_body = settings.export_components = True
            settings.include_unspecified = settings.substitute_models = settings.overwrite = True
            settings.variant = variant
            path = f'{out}/{name}.step'
            if os.path.exists(path):
                os.remove(path)  # so that it is known whether there is a new one: KiCad calls it a failure if it lacks a single 3D model
            result = session.pcb.api.export_3d(path, settings)
            lost = [a or b for a, b in re.findall(r'^Could not add 3D model for (.+)\.$|^Adding component (.+)\.\nCannot use VRML', result.proto.message, re.M)]
            if not (lost and os.path.exists(path)):
                done(result, path)
            else:
                made.append(path)
                told.append(f'NOT IN THE STEP FILE, as their 3D models were not found, or are no STEP models: {names(sorted(set(lost), key=natural), 12)}')
        elif kind == 'glb':  # for pictures, so with all that is seen; takes a minute on a large board, so not in the person's KiCad
            bare = on_copy(session.pcb, ['export', 'glb', '--force', '--subst-models', '--include-tracks', '--include-pads', '--include-zones', '--include-silkscreen', '--include-soldermask',
                                  *(['--variant', variant] if variant != DEFAULT else [])], f'{out}/{name}.glb')
            made.append(f'{out}/{name}.glb')
            told += [f'NOT IN THE GLB, as their 3D models were not found, or could not be read: {names(sorted(set(bare), key=natural), 12)}'] * bool(bare)
        elif kind == 'assembly':  # for the person who fits the parts: outlines and pads, the names in them, what is not fitted crossed out
            for side, letter in (('front', 'F'), ('back', 'B')):
                parts = [p for p in session.pcb.parts() if p.side == side]
                if not parts:
                    continue
                file = f'{out}/{name}-assembly-{side}.pdf'
                on_copy(session.pcb, ['export', 'pdf', '--mode-single', '--layers', f'{letter}.Fab,Edge.Cuts', *(['--mirror'] if side == 'back' else []), '--sketch-pads-on-fab-layers',
                                      '--crossout-DNP-footprints-on-fab-layers', '--exclude-value', '--black-and-white', '--scale', '0', '--drill-shape-opt', '0',
                                      *(['--variant', variant] if variant != DEFAULT else [])], file)
                made.append(file)
                fab = lambda x: layer_name(getattr(x, 'layer', 0)) == f'{letter}.Fab' and isinstance(getattr(x, 'value', None), str)
                if nameless := [p.ref for p in parts if not any(fab(x) and ('${REFERENCE}' in x.value or x.value == p.ref) for x in p.item.definition.items)
                                and not (p.item.reference_field.visible and layer_name(p.item.reference_field.layer) == f'{letter}.Fab')]:
                    told.append(f'without a name on the drawing of the {side}, as their footprints have none on {letter}.Fab: {names(sorted(nameless, key=natural), 12)}')
        elif kind == 'gerbers':
            told += session.pcb.fill_first()
            d = f'{out}/gerbers{suffix}'
            if os.path.exists(d):  # a layer that is gone must not stay in the zip
                shutil.rmtree(d)
            os.makedirs(d)
            enabled = session.pcb.api.get_enabled_layers()
            settings = PlotSettings()
            settings.layers = [l for l in enabled if layer_name(l).endswith('.Cu') or layer_name(l) in FAB]
            settings.scale = 1
            settings.plot_reference_designators = True
            settings.subtract_solder_mask_from_silk = True
            settings.variant = variant
            done(session.pcb.api.export_gerbers(d + '/', settings), d)
            session.pcb.api.export_drill_excellon(d + '/', units=Units.U_MM, combine_pth_npth=False)  # as the gerbers and the placement file
            told.append('drill files: Excellon, millimetres, page coordinates like the gerbers, plated and not plated apart')
            with zipfile.ZipFile(f'{out}/{name}-gerbers.zip', 'w', zipfile.ZIP_DEFLATED) as z:
                for f in sorted(os.listdir(d)):
                    z.write(f'{d}/{f}', f)
            made.append(f'{out}/{name}-gerbers.zip')
    return made + told
