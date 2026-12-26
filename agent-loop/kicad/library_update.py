"""Parts brought up to the version in their libraries (UpdateSymbolsFromLibrary, UpdateFootprintsFromLibrary): a library changes after its
parts were placed, and the update takes that, all of that and nothing else."""
import os
import re
import time
import types

from support import Headless, netlist, note, ok, read, refused, same, write  # first: it finds kipy

from changes import contents
from transactions import FAILED, OK, bad, raw, status
from kipy.board_types import Group
from kipy.geometry import Angle, Vector2
from kipy.proto.board.board_commands_pb2 import UpdateFootprintsFromLibrary, UpdateFootprintsFromLibraryResponse
from kipy.proto.common.commands import library_commands_pb2 as library
from kipy.proto.common.types.base_types_pb2 import LockedState
from kipy.proto.schematic.schematic_editing_pb2 import MS_NETS_WOULD_CHANGE, MS_OK, UpdateSymbolsFromLibrary, UpdateSymbolsFromLibraryResponse

NAME = 'complex_hierarchy'  # the demo, whose one library of each kind is its own, and whose one sheet is used twice
AMP, RESISTOR, DIP = 'LM358N', 'R_Axial_DIN0204_L3.6mm_D1.6mm_P7.62mm_Horizontal', 'DIP-8_W7.62mm_LongPads'
LINK = 'https://example.com/r.pdf'
later = [0]


def change(path, *edits, within=None):
    """Another program writes the library: each (old, new) once, in the entry `within`. KiCad's time stamps count seconds"""
    text = read(path).decode()
    start = text.index(f'(symbol "{within}"\n') if within else 0
    head, text = text[:start], text[start:]
    for old, new in edits:
        assert old in text, old
        text = text.replace(old, new, 1)
    write(path, (head + text).encode())
    later[0] += 10
    os.utime(path, (time.time() + later[0],) * 2)


def symbols(d, items=(), dry=False, anyway=False, send=True, **options):
    r = UpdateSymbolsFromLibrary(symbols=[i.id for i in items], dry_run=dry, allow_net_changes=anyway, options=options)
    r.header.document.CopyFrom(d._doc)
    return d.client.send(r, UpdateSymbolsFromLibraryResponse) if send else r


def footprints(d, items=(), dry=False, send=True, **options):
    r = UpdateFootprintsFromLibrary(footprints=[i.id for i in items], dry_run=dry, options=options)
    r.header.document.CopyFrom(d._doc)
    return d.client.send(r, UpdateFootprintsFromLibraryResponse) if send else r


def every(s):
    """{(reference, unit): symbol} on every sheet"""
    return {(p.reference, p.unit): p for path in s.iter_sheets() for p in s.for_sheet(path).get_symbols()}


def nets(h):
    """The nets of the saved schematic, each with its pins, without what a library says of a pin"""
    text = netlist(h, h.schematic)
    return re.sub(rb'\s*\((pinfunction|pintype) "[^"]*"\)', b'', text[text.index(b'(nets'):])


def names(results, kind='updated'):
    return sorted(w for r in results if r.status == getattr(library, f'LUS_{kind.upper()}') for w in r.reference.split())


def first_other(told, done):
    return next((f'{a} -> {b}' for a, b in zip(told, done) if a != b), f'{len(told)}, {len(done)}')


def texts(results):
    return {(r.symbol.value, f.field): (f.old_text, f.new_text) for r in results for f in r.fields}


def symbol_library(h):
    return f'{h.dir}/{NAME}.kicad_sym'


def new_resistor(h):
    change(symbol_library(h), ('(property "Footprint" ""', '(property "Footprint" "lib:R_NEW"'), ('(property "Datasheet" ""', f'(property "Datasheet" "{LINK}"'),
           ('(property "ki_fp_filters"', '(property "Maker" "ACME"\n\t\t\t(at 0 0 0)\n\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t)\n\t\t\t\t(hide yes)\n'
            '\t\t\t)\n\t\t)\n\t\t(property "ki_fp_filters"'), within='R')


def updated_symbols(project):
    """Another default footprint, data sheet and a new field: all resistors get them but where the text was changed here. ERC's mismatches
    go, nets, values and variants stay, and a dry run says beforehand just what happens"""
    with Headless(project, 'schematic', malloc=True) as h:
        s = h.kicad.get_schematic()
        symbols(s)  # what the demo itself is behind
        s.save()
        ok('all as in the library: ERC finds none different', not h.report('erc', h.schematic).get('lib_symbol_mismatch'), h.report('erc', h.schematic))
        answer = symbols(s)
        ok('  and there is nothing to update', not answer.symbols, answer)
        resistors = [k for k, p in every(s).items() if p.proto.lib_id.entry_name == 'R']
        mine = every(s)[resistors[0]]
        sheet = next(s.for_sheet(p) for p in s.iter_sheets() if any(q.id == mine.id for q in s.for_sheet(p).get_symbols()))
        mine.datasheet_field.text.value = 'my own.pdf'
        sheet.update_items(mine)
        s.save()
        before, was, own = nets(h), every(s), raw(s)

        new_resistor(h)
        found = h.report('erc', h.schematic).get('lib_symbol_mismatch', 0)
        ok('the library changes: ERC finds the resistors different', found == len(resistors), f'{found} of {len(resistors)}')
        dry = symbols(s, dry=True)
        same('a dry run changes nothing', own, raw(s))
        ok('  and names the same', names(dry.symbols) == sorted(r for r, _ in resistors), names(dry.symbols))
        ok('  with what each field gets', texts(dry.symbols)[mine.id.value, 'Maker'] == ('', 'ACME') and
           (mine.id.value, 'Datasheet') not in texts(dry.symbols) and LINK in str(texts(dry.symbols)), texts(dry.symbols))
        kept = {(r.symbol.value, f.field, f.old_text, f.new_text) for r in dry.symbols for f in r.kept_fields}
        ok('  and what stays as it was changed here', (mine.id.value, 'Datasheet', 'my own.pdf', LINK) in kept, kept)
        footprint_kept = {k[0] for k in kept if k[1] == 'Footprint'}
        ok('  the footprints that were chosen here among it', footprint_kept, kept)

        answer = s.apply_edits([symbols(s, send=False), bad(s)], 'x')
        ok('with an edit that fails behind it: refused', answer.status == FAILED and answer.failed_edit == 1, answer.message)
        same('  nothing changed', own, raw(s))
        answer = symbols(s)
        ok('updated as the dry run said', answer.status == MS_OK and answer.symbols == dry.symbols, first_other(dry.symbols, answer.symbols))
        s.save()
        ok('ERC finds none different', not h.report('erc', h.schematic).get('lib_symbol_mismatch'), h.report('erc', h.schematic))
        same('the nets are the same', before, nets(h))
        now = every(s)
        ok('the same symbols, by their ids, at their places, with their values', {k: (p.id.value, p.position, p.value, p.unit) for k, p in was.items()} ==
           {k: (p.id.value, p.position, p.value, p.unit) for k, p in now.items()})
        ok('the pins too', {k: sorted(q.id.value for q in p.definition.pins) for k, p in was.items()} == {k: sorted(q.id.value for q in p.definition.pins) for k, p in now.items()})
        ok('the text of its own is there', now[resistors[0]].datasheet_field.text.value == 'my own.pdf', now[resistors[0]].datasheet_field.text.value)
        ok('the others have the new link', all(now[k].datasheet_field.text.value == LINK for k in resistors if now[k].id != mine.id))
        ok('texts stay where they were', all(was[k].reference_field.text.position == now[k].reference_field.text.position for k in was))
        ok('one name for it in the file', b'lib_name' not in b''.join(h.sheets().values()))
        symbols(s, [mine], reset_fields=['Datasheet'])
        ok('named, the field gets the text of the library', every(s)[resistors[0]].datasheet_field.text.value == LINK)
        ok('one named that is as in the library', symbols(s, [mine]).symbols[0].status == library.LUS_UNCHANGED)
        gone = type(mine)()
        gone.proto.CopyFrom(mine.proto)
        gone.proto.id.value = '11111111-2222-3333-4444-555555555555'
        refused('one that is not there', lambda: symbols(s, [gone]))


def moved_pin(project):
    """A pin elsewhere, one that is new, one gone: told beforehand, done only if asked for, and all units on all sheets together"""
    with Headless(project, 'schematic', malloc=True) as h:
        s = h.kicad.get_schematic()
        symbols(s)
        s.save()
        start = raw(s)
        amps = {k: p for k, p in every(s).items() if p.proto.lib_id.entry_name == AMP}
        one = next(iter(amps.values()))
        note(f'{AMP}: {sorted(amps)}')
        change(symbol_library(h), ('(at -12.7 2.54 0)', '(at -12.7 5.08 0)'), within=AMP)  # pin 3, of unit 1
        new_resistor(h)
        dry = symbols(s, [one], dry=True)
        same('a dry run changes nothing', start, raw(s))
        ok('one unit named: all go, on both uses of the sheet', names(dry.symbols) == sorted(r for r, _ in amps), names(dry.symbols))
        pins = [(p.number, p.kind, p.old_net, p.new_net) for r in dry.symbols for p in r.pins]
        ok('it says which pin moves, and that it comes off its net', len(pins) == 1 and pins[0][:2] == ('3', library.PCHK_MOVED) and pins[0][2] and not pins[0][3], pins)
        ok('  on every sheet', len({c.path.SerializeToString() for c in dry.net_changes}) == 2, dry.net_changes)
        answer = symbols(s, [one])
        ok('not done unasked', answer.status == MS_NETS_WOULD_CHANGE and answer.message, answer.message)
        note(answer.message)
        same('  nothing changed', start, raw(s))
        answer = s.apply_edits([symbols(s, [one], send=False)], 'x')
        ok('  nor in a transaction', answer.status == FAILED and 'cut off' in answer.message, f'{status(answer.status)} {answer.message}')
        same('  nothing changed', start, raw(s))
        answer = symbols(s, [one], anyway=True)
        ok('done if asked for', answer.status == MS_OK and answer.net_changes)
        ok('  the resistors, which nobody named, stay', LINK not in raw(s).decode())
        pin = lambda p: next(str(q.position) for q in p.definition.pins if q.number == '3')
        ok('  the pin is elsewhere in every one', all(pin(p) != pin(amps[k]) for k, p in every(s).items() if k in amps and k[1] == 1))

        text = read(symbol_library(h)).decode()
        at = text.index(f'(symbol "{AMP}_2_1"')
        change(symbol_library(h), (text[at:at + 200], text[at:at + 200].replace('(pin input line', '(pin passive line', 1)))
        dry = symbols(s, [one], dry=True)
        ok('another type of a pin: told, and no net changes', [p.kind for r in dry.symbols for p in r.pins] == [library.PCHK_CHANGED] and not dry.net_changes, dry)
        ok('  done without asking', symbols(s, [one]).status == MS_OK)
        text = read(symbol_library(h)).decode()
        cut = text.index(f'(symbol "{AMP}_2_1"')
        end = text.index('(embedded_fonts', cut)
        write(symbol_library(h), (text[:cut] + text[end:]).replace(f'{AMP}_2_1', '').encode())
        later[0] += 10
        os.utime(symbol_library(h), (time.time() + later[0],) * 2)
        before = raw(s)
        answer = symbols(s)
        few = [r for r in answer.symbols if r.status == library.LUS_DOES_NOT_FIT]
        ok('the library has fewer units: both are left alone, and it is said why', {r.unit for r in few} == {1, 2} and all(r.message for r in few), answer.symbols)
        write(symbol_library(h), b'(kicad_symbol_lib (version 20241209) (generator "x"))\n')
        later[0] += 10
        os.utime(symbol_library(h), (time.time() + later[0],) * 2)
        before = raw(s)
        answer = symbols(s)
        ok('nothing in the library any more: said of each', answer.symbols and {r.status for r in answer.symbols} == {library.LUS_NOT_FOUND}, len(answer.symbols))
        same('  nothing changed', before, raw(s))
        answer = s.apply_edits([symbols(s, [one], send=False)], 'x')
        ok('  one that is named fails a transaction', answer.status == FAILED and AMP in answer.message, answer.message)


def variants(project):
    """What design variants and the uses of a sheet have of their own stays; a locked symbol goes only by its name"""
    with Headless(project, 'schematic', malloc=True) as h:
        s = h.kicad.get_schematic()
        symbols(s)
        s.add_variant('Lite')
        for path in s.iter_sheets():
            d = s.for_sheet(path)
            for p in d.get_symbols():
                if p.reference.startswith('R'):
                    lite = p.proto.variants.variants.add(name='Lite', attributes=p.proto.attributes)
                    lite.attributes.do_not_populate = True
                    lite.fields['Value'] = f'{p.reference} lite'
                    d.update_items(p)
        kept = next(p for (ref, _), p in every(s).items() if ref == 'R201')
        sheet = next(d for d in map(s.for_sheet, s.iter_sheets()) if any(p.reference == 'R201' for p in d.get_symbols()))
        kept.proto.locked = LockedState.LS_LOCKED
        sheet.update_items(kept)
        told = lambda: {k: str(p.proto.variants) for k, p in every(s).items() if p.proto.lib_id.entry_name == 'R'}
        before = told()
        ok('each resistor has a value of its own in the variant', all(f'{ref} lite' in v for (ref, _), v in before.items()), before)
        new_resistor(h)
        answer = symbols(s)
        ok('a locked one is left alone, and told', names(answer.symbols, 'locked') == ['R201', 'R301'] and len(names(answer.symbols)) == len(before) - 2, names(answer.symbols, 'locked'))
        ok('named, it goes too, and stays locked', names(symbols(s, [kept]).symbols) == ['R201', 'R301'] and every(s)['R201', 1].proto.locked == LockedState.LS_LOCKED)
        ok('the variants are as they were', (now := told()) == before, next((f'{before[k]} -> {now[k]}' for k in before if before[k] != now.get(k)), ''))


def copper(b):
    """{id: (net, start, end)} of tracks and vias, and {(part, pad): net}"""
    return ({t.id.value: (t.net.name, str(t.proto)) for t in [*b.get_tracks(), *b.get_vias()]},
            {(f.reference_field.text.value, p.number): p.net.name for f in b.get_footprints() for p in f.definition.pads})


def places(b):
    return {f.id.value: (f.reference_field.text.value, f.value_field.text.value, f.position.x, f.position.y, f.orientation.degrees, f.layer, f.locked, str(f.proto.symbol_path)) for f in b.get_footprints()}


def footprint_path(h, name):
    return f'{h.dir}/{NAME}.pretty/{name}.kicad_mod'


def updated_footprints(project):
    """Bigger pads, a line, another 3D model: all that use it get them, on both sides and at any angle, and keep place, nets, ids, group and
    tracks. DRC's mismatches go; a locked one goes only by its name"""
    with Headless(project, 'board', malloc=True) as h:
        b = h.kicad.get_board()
        footprints(b)
        b.save()
        ok('all as in the library: DRC finds none different', not h.report('drc', h.board).get('lib_footprint_mismatch'), h.report('drc', h.board))
        ok('  and there is nothing to update', not footprints(b).footprints, footprints(b).footprints)
        of = lambda name: sorted((f for f in b.get_footprints() if str(f.definition.id).endswith(':' + name)), key=lambda f: f.id.value)
        turned, flipped, locked, grouped, *rest = of(RESISTOR)
        turned.orientation = Angle.from_degrees(37)
        locked.locked = True
        mine = rest[1]  # what the person has set on the board
        mine.proto.overrides.copper_clearance.value_nm = 123000
        mine.attributes.do_not_populate = True
        mine.reference_field.text.position += Vector2.from_xy(0, 3000000)
        text_at = str(mine.reference_field.text.position)
        b.update_items([turned, locked, mine])
        b.flip_items([flipped])
        group = Group()
        group.proto.name, group.item_ids = 'G', [i.id for i in (grouped, rest[0], b.get_tracks()[0])]
        b.create_items([group])
        b.save()
        ok('  nor turned, on the back, locked or in a group', not footprints(b).footprints, footprints(b).footprints)
        before, was, own, drc = copper(b), places(b), raw(b), h.report('drc', h.board)

        model = '${KICAD9_3DMODEL_DIR}/Resistor_THT.3dshapes/OTHER.step'
        text = read(footprint_path(h, RESISTOR)).decode()
        old_model = re.search(r'\(model "([^"]+)"', text)
        size = re.search(r'\(size (\S+) (\S+)\)(?=[^)]*\)?\s*\(drill)', text)
        change(footprint_path(h, RESISTOR), *([(size[0], '(size 1.7 1.7)')] * 2), ('(fp_line', '(fp_line\n\t\t(start 0 1.5)\n\t\t(end 7.62 1.5)\n\t\t(stroke\n\t\t\t(width 0.12)\n'
               '\t\t\t(type solid)\n\t\t)\n\t\t(layer "F.Fab")\n\t\t(uuid "0b6ac12f-0000-443c-9e9e-eb42abd3d0e1")\n\t)\n\t(fp_line'), *([(old_model[1], model)] if old_model else []))
        found = h.report('drc', h.board).get('lib_footprint_mismatch', 0)
        ok('the library changes: DRC finds them different', found == len(of(RESISTOR)), f'{found} of {len(of(RESISTOR))}')
        dry = footprints(b, dry=True)
        same('a dry run changes nothing', own, raw(b))
        locked_ref = locked.reference_field.text.value
        ok('  and names all but the locked one, which it tells', names(dry.footprints, 'locked') == [locked_ref] and len(names(dry.footprints)) == found - 1, names(dry.footprints, 'locked'))
        ok('  no track comes off', not any(r.loose_ends or r.pads for r in dry.footprints), dry.footprints[0])
        note('; '.join(dry.footprints[0].differences))
        ok('  what is told includes size, line' + ' and model' * bool(old_model), all(any(w in d for d in dry.footprints[0].differences) for w in ['size', 'count'] + ['OTHER'] * bool(old_model)),
           dry.footprints[0].differences)
        answer = b.apply_edits([footprints(b, send=False), bad(b)], 'x')
        ok('with an edit that fails behind it: refused', answer.status == FAILED and answer.failed_edit == 1, answer.message)
        same('  nothing changed', own, raw(b))
        answer = footprints(b)
        ok('updated as the dry run said', answer.footprints == dry.footprints, first_other(dry.footprints, answer.footprints))
        after = copper(b)
        ok('tracks, vias and the nets of pads are the same', after == before, [k for k in before[1] if before[1][k] != after[1].get(k)][:5])
        ok('so are ids, references, values, places, sides, locks and the links to the schematic', places(b) == was)
        ids = {i.id.value for g in b.get_groups() for i in g.items}
        ok('the group has them', {grouped.id.value, rest[0].id.value} <= ids, ids)
        b.save()
        left = h.report('drc', h.board)
        ok('DRC finds only the locked one different', left.pop('lib_footprint_mismatch', 0) == 1, left)
        ok('  and nothing else new', left == drc, f'{drc} -> {left}')
        footprints(b, [locked])
        b.save()
        now = b.get_items_by_id([mine.id])[0]
        ok('clearance, DNP and the place of a text on the board stay', now.proto.overrides.copper_clearance.value_nm == 123000 and now.attributes.do_not_populate and
           str(now.reference_field.text.position) == text_at)
        kept = next(r.kept for r in dry.footprints if r.footprint.value == mine.id.value)
        ok('  and are told', any('clearance' in k.lower() for k in kept) and any('populate' in k.lower() for k in kept), kept)
        footprints(b, [mine], reset_clearance_overrides=True)
        now = b.get_items_by_id([mine.id])[0]
        ok('  the clearance goes if asked for, that alone', not now.proto.overrides.copper_clearance.value_nm and now.attributes.do_not_populate)
        ok('named, the locked one goes too, and stays locked', not h.report('drc', h.board).get('lib_footprint_mismatch') and places(b) == was)


def moved_pad(project):
    """Pads elsewhere: which track ends come off is told beforehand. An anchor elsewhere: the part moves, the pads stay. What the board has of its own stays"""
    with Headless(project, 'board', malloc=True) as h:
        b = h.kicad.get_board()
        footprints(b)
        dips = sorted((f for f in b.get_footprints() if str(f.definition.id).endswith(':' + DIP)), key=lambda f: f.id.value)
        b.save()
        pads = lambda: {(f.id.value, p.id.value): (p.number, p.net.name) for f in b.get_footprints() if str(f.definition.id).endswith(':' + DIP) for p in f.definition.pads}
        before, start = pads(), raw(b)
        text = read(footprint_path(h, DIP)).decode()
        eight = re.search(r'\(pad "8"[^\n]*\n\s*\(at (\S+) (\S+)([^)]*)\)', text)
        moved = eight[0].replace(f'(at {eight[1]} {eight[2]}', f'(at {float(eight[1]) + 5:g} {eight[2]}')
        change(footprint_path(h, DIP), (eight[0], moved))
        dry = footprints(b, dry=True)
        same('a dry run changes nothing', start, raw(b))
        told = [[(p.number, p.kind) for p in r.pads] for r in dry.footprints]
        ok('one pad moves in each', told == [[('8', library.PCHK_MOVED)]] * len(dips), told)
        ends = [e for r in dry.footprints for e in r.loose_ends]
        ok('  and the tracks that come off are told, with place and net', ends and all(e.pad_number == '8' and e.net and e.position.x_nm for e in ends), ends[:1])
        footprints(b)
        ok('  the pads keep ids and nets', pads() == before)
        b.save()
        ok('  DRC finds none different', not h.report('drc', h.board).get('lib_footprint_mismatch'))
        change(footprint_path(h, DIP), (moved, eight[0]))
        footprints(b)

        there = spots(h, b)
        text = read(footprint_path(h, DIP)).decode()
        write(footprint_path(h, DIP), re.sub(r'\((start|end|at|xy|center|mid) (-?[\d.]+) (-?[\d.]+)', lambda m: f'({m[1]} {float(m[2]) + 2:g} {m[3]}', text[:text.index('(model')] if '(model' in text else text).encode()
              + (text[text.index('(model'):].encode() if '(model' in text else b''))
        later[0] += 10
        os.utime(footprint_path(h, DIP), (time.time() + later[0],) * 2)
        dry = footprints(b, dry=True)
        ok('the anchor elsewhere: each moves, no pad does', dry.footprints and all(r.shifted and not r.pads and not r.loose_ends for r in dry.footprints), dry.footprints[:1])
        footprints(b)
        ok('  the pads are where they were', there and spots(h, b) == there)
        b.save()
        ok('  DRC finds none different', not h.report('drc', h.board).get('lib_footprint_mismatch'))

        text = read(footprint_path(h, DIP)).decode()
        eight = re.search(r'\t\(pad "8".*?\n\t\)\n', text, re.S)[0]
        again = re.sub(r'\(at (\S+) ', lambda m: f'(at {float(m[1]) + 5:g} ', re.sub(r'\(uuid "[^"]+"\)', '(uuid "0b6ac12f-0001-443c-9e9e-eb42abd3d0e1")', eight), count=1)
        change(footprint_path(h, DIP), (eight, eight + again))
        dry = footprints(b, dry=True)
        nets_8 = {r.reference: {n for (f, _), (number, n) in pads().items() if f == r.footprint.value and number == '8'} for r in dry.footprints}
        ok('one more pad 8: on the net of the other', all([(p.kind, p.number, {p.new_net}) for p in r.pads] == [(library.PCHK_ADDED, '8', nets_8[r.reference])] for r in dry.footprints),
           [r.pads for r in dry.footprints])
        footprints(b)
        ok('  it is', all(len({n for (g, _), (number, n) in pads().items() if g == f.id.value and number == '8'}) == 1 for f in dips))
        os.remove(footprint_path(h, DIP))
        answer = footprints(b)
        ok('gone from the library: said of each', len(answer.footprints) == len(dips) and {r.status for r in answer.footprints} == {library.LUS_NOT_FOUND}, answer.footprints)


def spots(h, b):
    """Every pad with its net and place, as KiCad writes them for the test of bare boards"""
    b.save()
    h.cli('pcb', 'export', 'ipcd356', '-o', f'{h.scratch}/spots', h.board)
    return sorted(l for l in read(f'{h.scratch}/spots').decode().splitlines() if l.startswith('3'))


def update_window(project):
    """Beside a person: one undo step each, which gives back what was there byte for byte, also after a redo; what they have selected stays selected"""
    from windows import PCB, SCH, window
    with window(project, PCB, SCH) as w:
        b, s = w.kicad.get_board(), w.kicad.get_schematic()
        files = types.SimpleNamespace(dir=os.path.dirname(w.project))
        symbols(s)
        footprints(b)
        s.save()
        b.save()
        new_resistor(files)
        change(symbol_library(files), ('(at -12.7 2.54 0)', '(at -12.7 5.08 0)'), within=AMP)
        text = read(footprint_path(files, RESISTOR)).decode()
        size = re.search(r'\(size (\S+) (\S+)\)(?=[^)]*\)?\s*\(drill)', text)
        change(footprint_path(files, RESISTOR), *([(size[0], '(size 1.7 1.7)')] * 2))
        chosen = sorted((f for f in b.get_footprints() if str(f.definition.id).endswith(RESISTOR)), key=lambda f: f.id.value)[:2]
        group = Group()
        group.proto.name, group.item_ids = 'G', [i.id for i in chosen]
        b.create_items([group])
        for title, d, request, get in (('Schematic Editor', s, lambda: symbols(s, anyway=True, send=False), raw), ('PCB Editor', b, lambda: footprints(b, send=False), contents)):
            start = get(d)
            text = raw(d)
            if d is b:
                b.clear_selection()
                b.add_to_selection(chosen[1:])
            dry = symbols(s, dry=True) if d is s else footprints(b, dry=True)
            same(f'{title}: a dry run changes nothing', text, raw(d))
            ok('  nor is anything unsaved after it', d is b or not d.get_unsaved_changes().changes, d.get_unsaved_changes())
            ok('  and names some', len(dry.symbols if d is s else dry.footprints) > 5)
            answer = d.apply_edits([request()], 'Update from library')
            after = get(d)
            ok(f'{title}: updated', answer.status == OK and answer.changed and after != start, f'{status(answer.status)} {answer.message}')
            if d is b:
                ok('  what was selected is', [i.id.value for i in b.get_selection()] == [chosen[1].id.value], [i.id.value for i in b.get_selection()])
            for what, redo, wanted in ('undone', False, start), ('done again', True, after), ('undone', False, start), ('done again', True, after):
                w.undo(title, redo=redo)
                same(f'  {what}', wanted, get(d))
            d.save()
        ok('nothing is left to update, but a locked part of the demo', not symbols(s).symbols and all(r.status == library.LUS_LOCKED for r in footprints(b).footprints), footprints(b).footprints)
        ok('one name for each symbol in the files', all(b'lib_name' not in read(f'{files.dir}/{f}') for f in os.listdir(files.dir) if f.endswith('.kicad_sch')))
