"""Checks of a KiCad without a window. Each takes the path of a project (.kicad_pro) and picks its parts by their shape."""
import copy
import glob
import json
import os
import re
import shutil
import subprocess
import uuid
from collections import Counter

from support import (REPO, ApiError, Headless, Scratch, bed, convert, differences, netlist, note, ok, own_library, part,  # first: it finds kipy
                     read, refused, same, write)

from changes import BoardChanges, GeneratorChanges, SheetChanges, contents, create_in, dropped, new_sheet
from everything import KINDS, SUBSHEET, items, make, name_of
from kipy import KiCad, kicad
from kipy.board import BoardStackup
from kipy.common_types import LibraryTableEntry
from kipy.board_types import BoardText, Footprint, Group, Pad, Track, Via
from kipy.geometry import Angle, Vector2
from google.protobuf.any_pb2 import Any
from google.protobuf.empty_pb2 import Empty
from kipy.proto.board import board_pb2, board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2 as commands, project_commands_pb2 as project_commands
from kipy.proto.common.types import KIID, DocumentType, FrameType, library_types_pb2 as library_types
from kipy.proto.common.types.enums_pb2 import KiCadObjectType
from kipy.schematic_types import Group as SheetGroup, SchematicPin, SchematicText

MM = 1000000


def rectangles(data):
    """Each rectangle's corners in one order: files written by older bindings have them swapped, KiCad puts them right"""
    def sort(m):
        x1, y1, x2, y2 = sorted((m[2], m[4]), key=float) + sorted((m[3], m[5]), key=float)
        return b'%b (start %b %b) (end %b %b)' % (m[1], x1, x2, y1, y2)
    n = rb'(-?[\d.]+)'
    return re.sub(rb'(\(fp_rect|\(table_cell "[^"\n]*")\s+\(start ' + n + b' ' + n + rb'\)\s+\(end ' + n + b' ' + n + rb'\)', sort, data)


def pads(footprint):
    return len(footprint.definition.pads)


def largest(board):
    return max(board.get_footprints(), key=lambda f: (pads(f), f.id.value))


def by_id(board, item):
    return next(f for f in board.get_footprints() if f.id.value == item.id.value)


def at(item, dx=0):
    return Vector2.from_xy(item.position.x + dx, item.position.y)


def near(a, b, tolerance=2):
    return abs(a.x - b.x) <= tolerance and abs(a.y - b.y) <= tolerance


def unchanged(project, turned):
    """Every footprint sent back as it was read: the saved file must be the one of a plain save, byte for byte.
    `turned`: with every part at an odd angle and a third of them on the other side."""
    with Headless(project, 'board') as h:
        b = h.kicad.get_board()

        def reload():
            b.revert()
            return h.kicad.get_board()

        def saved():
            b.save()
            return read(h.board)

        if turned:
            b.flip_items(b.get_footprints()[::3])
            footprints = b.get_footprints()
            for i, f in enumerate(footprints):
                f.orientation = Angle.from_degrees((i * 37.77 + 13.31) % 360)
            b.update_items(footprints)
        b.refill_zones()  # a save after an edit refills them: compare with a fresh fill
        plain, first = saved(), contents(b)
        b = reload()
        second = contents(b)  # a save would leave the file alone
        same('saved and opened again: same board', rectangles(first), rectangles(second))
        b = reload()
        same('  and once more', second, contents(b))
        footprints = b.get_footprints()
        odd = sum(1 for f in footprints if f.orientation.degrees % 90)
        note(f'{len(footprints)} footprints, {odd} at odd angles, {sum(1 for f in footprints if f.layer == bt.BL_B_Cu)} on the back')
        b.update_items(footprints)
        updated = saved()
        same('every footprint updated unchanged: same file', rectangles(plain), rectangles(updated))
        for _ in range(4):
            b.update_items(b.get_footprints())
        same('  five times', updated, saved())


def sheets(project):
    """New sheets: on the file of a sheet that is there already they show it, and never write another content over it"""
    with Headless(project, 'schematic', malloc=True) as h:
        s = h.kicad.get_schematic()
        child = h.subsheet()
        if not child:
            note('no sheet below the root: left out')
            return

        def counts():
            return [len(s.for_sheet(i).get_symbols()) for i in s.iter_sheets()]

        s.save()
        plain, before = h.sheets(), counts()
        file = os.path.basename(child)
        parts = len(re.findall(rb'^\t\(symbol$', read(child), re.M))
        c = s.begin_commit()
        s.create_items(new_sheet('DROPPED', file, 500))
        s.drop_commit(c)
        s.save()
        same('a sheet on a file already used, dropped: same files', plain, h.sheets())
        s.create_items(new_sheet('AGAIN', file, 500))
        now = counts()
        ok('created: it shows the items of the others', len(now) > len(before) and sum(now) >= sum(before) + parts, f'{before} {now}')
        s.save()
        ok('  saved: the file keeps them', len(re.findall(rb'^\t\(symbol$', read(child), re.M)) == parts)
        s.revert()
        s = h.kicad.get_schematic()
        ok('  opened again: as before', sorted(counts()) == sorted(now), f'{now} {counts()}')

        inside = s.for_sheet(next(i for i in s.iter_sheets() if i.name == 'AGAIN'))
        plain = h.sheets()
        for label in inside.get_items(types=[KiCadObjectType.KOT_SCH_HIER_LABEL])[:1]:
            label.proto.shape = 3 - label.proto.shape if label.proto.shape in (1, 2) else 1  # SLSH_INPUT, SLSH_OUTPUT
            c = s.begin_commit()
            inside.update_items(label)
            s.drop_commit(c)
            s.save()
            same("a label's shape changed, dropped: the pins of its name keep theirs", plain, h.sheets())

        def shown(name):
            return len(s.for_sheet(next(i for i in s.iter_sheets() if i.name == name)).get_symbols())

        stranger = f'{h.dir}/stranger.kicad_sch'
        write(stranger, read(child))
        s.create_items(new_sheet('STRANGER', 'stranger.kicad_sch', 540))
        ok('a sheet on a file that was no part of the schematic: it shows what is there', shown('STRANGER') == shown('AGAIN'), (shown('STRANGER'), shown('AGAIN')))
        s.save()
        ok('  saved: the file keeps it', len(re.findall(rb'^\t\(symbol$', read(stranger), re.M)) == parts)
        inside = s.for_sheet(next(i for i in s.iter_sheets() if i.name == 'AGAIN'))
        refused('a sheet on the file it is in', lambda: inside.create_items(new_sheet('LOOP', file, 540)))
        refused('a sheet on the root file', lambda: inside.create_items(new_sheet('LOOP', os.path.basename(h.schematic), 540)))
        sheet = next(x for x in s.get_sheet_symbols() if x.proto.filename_field.text.text == file)
        sheet.proto.filename_field.text.text = 'other.kicad_sch'
        c = s.begin_commit()
        refused('a sheet given another file, in a commit', lambda: s.update_items(sheet))
        s.drop_commit(c)
        name = sheet.proto.name_field.text.text
        s.update_items(sheet)
        files = [x.proto.filename_field.text.text for x in s.get_sheet_symbols() if x.proto.name_field.text.text == name]
        ok('  without one: a new file takes the content along', shown(name) == shown('AGAIN') and files == ['other.kicad_sch'], (shown(name), files))
        sheet.proto.filename_field.text.text = file
        s.update_items(sheet)
        ok('  and its own again', shown(name) == shown('AGAIN'), (shown(name), shown('AGAIN')))

        def in_each_other():
            s.create_items([new_sheet('X', 'x.kicad_sch', 540), new_sheet('Y', 'y.kicad_sch', 540, 500)])
            x, y = (s.for_sheet(next(i for i in s.iter_sheets() if i.name == name)) for name in 'XY')
            c = s.begin_commit()
            x.create_items(new_sheet('YinX', 'y.kicad_sch', 50, 50))
            refused('two sheets that would contain each other, in one commit', lambda: y.create_items(new_sheet('XinY', 'x.kicad_sch', 50, 50)))
            s.push_commit(c, 'x')
            ok('  the first one is there', [i.name for i in s.iter_sheets()].count('YinX') == 1)
            other = KiCad(socket_path=f'ipc://{h.scratch}/api.sock', client_name='other').get_schematic()
            s.create_items([new_sheet('V', 'v.kicad_sch', 540, 1000), new_sheet('W', 'w.kicad_sch', 540, 1500)])
            v, w = (d.for_sheet(next(i for i in d.iter_sheets() if i.name == name)) for name, d in (('V', s), ('W', other)))
            c, d = s.begin_commit(), other.begin_commit()
            v.create_items(new_sheet('WinV', 'w.kicad_sch', 50, 50))
            refused('  and in the commits of two clients', lambda: w.create_items(new_sheet('VinW', 'v.kicad_sch', 50, 50)))
            other.push_commit(d, 'x')
            s.push_commit(c, 'x')
            ok('  the first one is there', [i.name for i in s.iter_sheets()].count('WinV') == 1)

        part(in_each_other)

        def turned_round():
            x, y = (s.for_sheet(next(i for i in s.iter_sheets() if i.name == name)) for name in 'XY')
            before = contents(s), sorted(i.name for i in s.iter_sheets())
            for end in s.drop_commit, s.push_commit:
                c = s.begin_commit()
                x.remove_items([sheet for sheet in x.get_sheet_symbols() if sheet.proto.name_field.text.text == 'YinX'])
                y.create_items(new_sheet('XinY', 'x.kicad_sch', 50, 50))
                refused('one sheet in another taken out and the other put into it: no more than that',
                        lambda: x.create_items(new_sheet('YinX', 'y.kicad_sch', 50, 50)))
                end(c)
                if end == s.drop_commit:
                    ok('  dropped: as before', before == (contents(s), sorted(i.name for i in s.iter_sheets())))
            names = [i.name for i in s.iter_sheets()]
            ok('  pushed: there', 'XinY' in names and 'YinX' not in names, names)

        part(turned_round)

        def members_in_one_request():
            text = SchematicText()
            text.value, text.position = 'member', Vector2.from_xy_mm(50, 50)
            text.proto.id.value, inner, outer = str(uuid.uuid4()), SheetGroup(), SheetGroup()
            inner.name, outer.name = 'in', 'out'
            inner.proto.id.value = str(uuid.uuid4())
            inner.item_ids, outer.item_ids = [text.id], [inner.id]
            made = s.create_items([outer, inner, text])
            ok('a group, a group in it and its text in one request, the text last: all are members, answers in order',
               [getattr(m, 'name', m.id.value) for m in made] == ['out', 'in', text.id.value]
               and {g.name: [i.value for i in g.item_ids] for g in s.get_groups()} == {'in': [text.id.value], 'out': [inner.id.value]})
            outer, inner, _ = made
            inner.item_ids = [text.id, outer.id]
            refused('a group that would contain itself', lambda: s.update_items(inner))
            inner.item_ids = [text.id, KIID(value=str(uuid.uuid4()))]
            packed = Any()
            packed.Pack(inner.proto)
            command = commands.UpdateItems(items=[packed])
            command.header.document.CopyFrom(s._doc)
            status = s.client.send(command, commands.UpdateItemsResponse).updated_items[0].status
            ok('a member that is not there: left out, and the status says so',
               status.code == commands.ISC_OK and inner.item_ids[1].value in status.error_message, status)
            s.remove_items(made)

        part(members_in_one_request)
        s.create_items([new_sheet('NEW1', 'new.kicad_sch', 580), new_sheet('NEW2', 'new.kicad_sch', 620)])
        inside = next(i for i in s.iter_sheets() if i.name == 'NEW1')
        text = s.get_items(types=[KiCadObjectType.KOT_SCH_TEXT]) or None
        if text:
            s.for_sheet(inside).create_items(text[0])
        s.save()
        ok('two sheets on one new file: one content', all(len(s.for_sheet(i).get_items(types=[KiCadObjectType.KOT_SCH_TEXT])) == bool(text)
           for i in s.iter_sheets() if i.name in ('NEW1', 'NEW2')) and os.path.exists(f'{h.dir}/new.kicad_sch'))


def every_item(project, made):
    """Every item of every kind sent back in one request as it was read, raw: the saved file must stay as it was.
    `made`: in a board and a schematic that have (nearly) everything the format has, else in the project's own"""
    for kind in ('board', 'schematic'):
        lacks = []

        def prepare(h):
            text, missing = make(kind)
            lacks.extend(missing)
            write(getattr(h, kind), text.encode())
            for f in glob.glob(f'{os.path.dirname(KINDS[kind][0])}/{SUBSHEET}'):
                shutil.copy(f, h.dir)
            convert(getattr(h, kind))

        with Headless(project, kind, prepare=prepare if made else None) as h:
            d = h.kicad.get_board() if kind == 'board' else h.kicad.get_schematic()

            def saved():
                d.save()
                files = h.sheets() if kind == 'schematic' else {'board': rectangles(read(h.board)), 'open': rectangles(contents(d))}
                return {name: re.sub(rb'(?m)^\t\t\(net_tie_pad_groups .*', lambda m: m[0].replace(b', ', b','), data)
                        for name, data in files.items()}

            saved()  # merges wires that lie in one line
            if kind == 'board':
                text = BoardText()  # a save after an edit does more than one without: fills, teardrops
                text.value, text.layer = 'x', bt.BL_F_SilkS
                d.remove_items(d.create_items(text))
                d.refill_zones()
            saved()
            before = saved()
            counts, refusals = Counter(), []
            for document in [d.for_sheet(p)._doc for p in d.iter_sheets()] if kind == 'schematic' else [d._doc]:
                get, update = commands.GetItems(), commands.UpdateItems()
                get.header.document.CopyFrom(document)
                update.header.document.CopyFrom(document)
                prefix = {'board': 'KOT_PCB_', 'schematic': 'KOT_SCH_'}[kind]
                get.types.extend(v for n, v in KiCadObjectType.items() if n.startswith(prefix) and 'MARKER' not in n)
                items = d.client.send(get, commands.GetItemsResponse).items
                # Footprints last: a child sent alone comes back up to 1 nm off if its footprint stands at an odd angle
                update.items.extend(sorted(items, key=lambda i: i.type_url.endswith('.FootprintInstance')))
                counts.update(i.type_url.rsplit('.')[-1] for i in items)
                if items:
                    refusals += [i.status.error_message for i in d.client.send(update, commands.UpdateItemsResponse).updated_items
                                 if i.status.code != commands.ISC_OK]
            note(f'{kind}: ' + ', '.join(f'{n} {name}' for name, n in sorted(counts.items())))
            if made:
                note('not in it: ' + ' '.join(lacks))
            ok('  all taken', not refusals, refusals)
            same('  same file', before, saved())
            if made:
                d.revert()
                d = h.kicad.get_board() if kind == 'board' else h.kicad.get_schematic()
                same('  opened and saved again: same file', before, saved())


def edits(project):
    """Footprints and their children edited alone and several times in one commit, under heap checks"""
    with Headless(project, 'board', malloc=True) as h:
        b = h.kicad.get_board()
        big = largest(b)
        count = len(b.get_footprints())
        small = min((f for f in b.get_footprints() if f.id.value != big.id.value), key=lambda f: (pads(f), f.id.value))

        def field_alone():
            nonlocal b
            text = big.reference_field.text
            field = b.get_items_by_id(text.id)[0]
            was = at(field.text)
            again = b.update_items(field)[0]
            ok('a field updated unchanged stays', near(again.text.position, was), f'{was} {again.text.position}')
            field.text.position = Vector2.from_xy(was.x + MM, was.y)
            field.text.attributes.angle = 45
            b.update_items(field)
            b.save()
            b.revert()
            b = h.kicad.get_board()
            field = b.get_items_by_id(text.id)[0].text
            ok('  moved and turned, survives a reload',
               near(field.position, Vector2.from_xy(was.x + MM, was.y)) and abs(field.attributes.angle - 45) < 0.01,
               f'{field.position} {field.attributes.angle}')

        def pad_alone():
            id = big.definition.pads[0].id
            pad = b.get_items_by_id(id)[0]
            was, n = at(pad), len(b.get_pads())
            again = b.update_items(pad)[0]
            ok('a pad updated unchanged stays', near(again.position, was), f'{was} {again.position}')
            pad.pad_to_die_length = 1234567
            b.update_items(pad)
            ok('  edited', b.get_items_by_id(id)[0].pad_to_die_length == 1234567 and len(b.get_pads()) == n)

        def polygons():
            asked = right = 0
            some = b.get_pads()[::max(1, len(b.get_pads()) // 60)]
            for pad in some:
                for layer in (bt.BL_F_Cu, bt.BL_B_Cu):
                    on = pad.padstack.type != bt.PST_NORMAL or layer in pad.padstack.layers
                    asked += 1
                    right += (b.get_pad_shapes_as_polygons(pad, layer) is not None) == on
            ok('a pad has a polygon on its own layers only', asked == right, f'{right} of {asked}')
            refused('  and none on a layer that is none', lambda: b.get_pad_shapes_as_polygons(some[0], bt.BL_UNKNOWN))

        def commits():
            x, side = by_id(b, big).position.x, by_id(b, big).layer

            def moved(dx):
                f = by_id(b, big)
                f.position = Vector2.from_xy(x + dx, f.position.y)
                return f

            c = b.begin_commit()
            f = moved(MM)
            b.update_items(f)
            f.position = at(f, MM)
            b.update_items(f)
            b.push_commit(c, 'twice')
            ids = [f.id.value for f in b.get_footprints()]
            ok('updated twice in one commit: one footprint', len(ids) == len(set(ids)) == count, f'{len(ids)}, {count} before')
            ok('  at the second place', by_id(b, big).position.x == x + 2 * MM)
            c = b.begin_commit()
            f = moved(0)
            b.update_items(f)
            b.flip_items([f])
            b.push_commit(c, 'move and flip')
            f = by_id(b, big)
            ok('moved and flipped in one commit', len(b.get_footprints()) == count and f.layer != side and f.position.x == x)
            b.flip_items([f])
            c = b.begin_commit()
            b.update_items(moved(MM))
            b.drop_commit(c)
            ok('a dropped commit leaves it', by_id(b, big).position.x == x and len(b.get_footprints()) == count)
            c = b.begin_commit()
            f = by_id(b, big)
            b.update_items(f)
            pad = b.get_items_by_id(f.definition.pads[0].id)[0]
            pad.pad_to_die_length = 777
            b.update_items(pad)
            b.push_commit(c, 'footprint, then its pad')
            ok('a pad edited after its footprint in one commit', by_id(b, big).definition.pads[0].pad_to_die_length == 777)
            group = Group()
            group.item_ids = [big.id]
            c = b.begin_commit()
            b.update_items(by_id(b, big))
            made = b.create_items(group)[0]
            b.push_commit(c, 'update, then group')
            group = next(g for g in b.get_groups() if g.id.value == made.id.value)
            ok('grouped after an update in one commit', big.id.value in [i.value for i in group.item_ids])
            b.remove_items([group])
            c = b.begin_commit()
            f = by_id(b, small)
            b.update_items(f)
            b.update_items(f)
            b.remove_items([f])
            b.push_commit(c, 'update twice, delete')
            ok('updated twice and deleted in one commit', len(b.get_footprints()) == count - 1)

        def again_and_again():
            for _ in range(4):
                f = by_id(b, big)
                f.position = at(f, 10000)
                b.update_items(f)
                if b.get_zones():
                    b.update_items(b.get_zones())
            b.save()
            ids = [f.id.value for f in b.get_footprints()]
            ok('zones and a footprint updated in turns: every id once', len(ids) == len(set(ids)))

        for p in (field_alone, pad_alone, polygons, commits, again_and_again):
            part(p)


def drops(project):
    """Commits that are dropped leave the document as it was, also groups, and nothing that points at freed items"""
    with Headless(project, 'board', malloc=True) as h:
        b = h.kicad.get_board()
        changes = BoardChanges(b)
        dropped(b, changes)
        before = len(changes.footprint(5).definition.shapes)
        changes.shape_made_in_footprint()
        ok('a shape made in a footprint is there', len(changes.footprint(5).definition.shapes) == before + 1)

        def pushed():
            shapes = lambda: [x.id.value for x in changes.footprint(5).definition.shapes]
            old = changes.footprint(5)
            shape = b.get_items_by_id(old.definition.shapes[0].id)[0]
            c = b.begin_commit()
            b.remove_items([shape])
            refused('a shape deleted, then updated in the same commit', lambda: b.update_items(shape))
            changes.edit_field(5)
            b.push_commit(c, 'x')
            ok('  its footprint edited too: the shape is gone, the edit there',
               shape.id.value not in shapes() and changes.footprint(5).reference_field.text.value == 'ZZ9')
            count = len(b.get_footprints())
            for change, i in (changes.field_then_refused_request, 5), (changes.member_then_refused_request, 0):
                c = b.begin_commit()
                change()
                b.push_commit(c, 'x')
                ok(f'{change.__name__.replace("_", " ")}, pushed: the edit is there, nothing else',
                   len(b.get_footprints()) == count and changes.footprint(i).reference_field.text.value == 'ZZ9'
                   and all(near(changes.footprint(j).position, places[j]) for j in (0, 1)))

        def regrouped():
            c = b.begin_commit()
            changes.member_deleted_and_group_flipped()
            b.push_commit(c, 'x')
            ok('a member deleted, its group flipped: it is gone',
               changes.ids[0].value not in [f.id.value for f in b.get_footprints()] + [i.value for i in changes.group().item_ids])
            c = b.begin_commit()
            changes.regroup('two', changes.ids[1:4])
            changes.delete_group()
            b.push_commit(c, 'x')
            b.remove_items([changes.footprint(1)])
            b.save()
            ok('a member moved, its old group deleted, then itself: its new group forgets it',
               sorted(i.value for i in changes.group('two').item_ids) == sorted(i.value for i in changes.ids[2:4]))

        places = [changes.footprint(j).position for j in (0, 1)]
        part(pushed)
        def deleted_group():
            b.remove_items([changes.group()])
            for _ in range(4):
                changes.member()
                b.save()
            ok('a group deleted, a member of it edited, saved', 'one' not in [g.name for g in b.get_groups()])

        part(deleted_group)
        b.create_items(changes.new_group('one', changes.ids[:2]))
        part(regrouped)
    with Headless(project, 'schematic', malloc=True) as h:
        s = h.kicad.get_schematic()
        s.save()  # merges wires that lie in one line
        changes = SheetChanges(s)
        dropped(s, changes)
        s.remove_items([changes.group()])
        for _ in range(4):
            changes.member()
            s.save()
        ok('a group deleted, a member of it edited, saved', [g.name for g in s.get_groups()].count('one') == 0)
        s.create_items(changes.new_group('one', changes.ids[:2]))

        def regrouped():
            c = s.begin_commit()
            changes.regroup_member_and_delete_group()
            s.push_commit(c, 'x')
            s.remove_items([changes.symbol(0)])
            s.save()
            ok('a member moved, its old group deleted, then itself: its new group forgets it',
               sorted(i.value for i in changes.group('two').item_ids) == sorted(i.value for i in changes.ids[2:4]))

        part(regrouped)


def generators(project):
    """A tuning pattern and an area of stitching vias, updated and deleted in one commit: dropped without a trace, pushed
    without copper too many. A pattern can't be deleted by the commit that changed it."""
    for name, kind in ('tuning_generators_load_save', bt.TuningPattern), ('issue25303', bt.ViaStitchArea):
        def prepare(h):
            shutil.copy(f'{REPO}/kicad/qa/data/pcbnew/{name}.kicad_pcb', h.board)
            convert(h.board)

        with Headless(project, 'board', malloc=True, prepare=prepare) as h:
            b = h.kicad.get_board()
            changes = GeneratorChanges(b, kind)
            update, delete = changes.update, changes.delete

            def copper():
                return sorted((t.start.x, t.start.y, t.end.x, t.end.y) for t in b.get_tracks()) + sorted(
                    (v.position.x, v.position.y) for v in b.get_vias())

            before, left = contents(b), {}
            for steps in (update,), (update, update), (delete,), (update, delete), (update, update, delete):
                what = f'{kind.DESCRIPTOR.name}: ' + ', '.join(s.__name__ for s in steps)

                def run():
                    steps[0]()
                    for step in steps[1:]:
                        if kind is bt.TuningPattern and step == delete:
                            refused(f'{what}: {step.__name__}', step)
                        else:
                            step()

                c = b.begin_commit()
                run()
                b.drop_commit(c)
                same(f'{what}, dropped', before, contents(b))
                c = b.begin_commit()
                run()
                b.push_commit(c, what)
                left[steps] = copper()
                note(f'{len(left[steps])} tracks and vias')
                ok('  pushed: nothing lies twice', len(set(left[steps])) == len(left[steps]))
                b.revert()
                b = changes.b = h.kicad.get_board()
                before = contents(b)
            for step in update, delete:
                c = b.begin_commit()
                tracks = b.get_tracks()
                for t in tracks:
                    t.width += 100000
                b.update_items(tracks)
                step()
                b.drop_commit(c)
                # The neighbors, too: a tuning pattern takes them along
                same(f'{kind.DESCRIPTOR.name}: every track widened, then {step.__name__}, dropped', before, contents(b))
            if kind is bt.TuningPattern:
                ok('the second update was taken', left[(update, update)] != left[(update,)])
                ok('the refused deletion left the copper of the updates', left[(update, delete)] == left[(update,)] and left[(update, update, delete)] == left[(update, update)])
            else:
                ok('updated and then deleted leaves what deleted alone does', left[(update, delete)] == left[(update, update, delete)] == left[(delete,)])
            update()
            update()
            delete()
            ok('in commits of their own all are taken', copper() == left[(delete,)], (len(copper()), len(left[(delete,)])))


def refusals(project):
    """A request that is refused leaves no commit behind, which would hold up the others' requests"""
    with Headless(project, 'board') as h:
        b = h.kicad.get_board()
        before = contents(b)

        def malformed(kind):
            command = getattr(commands, kind)()
            command.header.document.CopyFrom(b._doc)
            command.items.add(type_url='type.googleapis.com/kiapi.board.types.Track', value=b'\xff\xff\xff')
            return b.client.send(command, getattr(commands, kind + 'Response'))

        refused('an update that cannot be read', lambda: malformed('UpdateItems'))
        other = KiCad(socket_path=f'ipc://{h.scratch}/api.sock', timeout_ms=60000).get_board()
        part(lambda: ok("  another client's stackup update goes through", other.update_stackup(other.get_stackup()) is not None))
        refused('a new item that cannot be read', lambda: malformed('CreateItems'))
        part(lambda: ok('  another client reverts', other.revert() is None))
        same('  nothing changed', before, contents(h.kicad.get_board()))


def inside(polygon, x, y):
    """Even-odd rule over the outline's corners"""
    nodes = [n.point for n in polygon.outline.nodes if n.has_point]
    odd = False
    for p, q in zip(nodes, nodes[1:] + nodes[:1]):
        if (p.y > y) != (q.y > y) and x < (q.x - p.x) * (y - p.y) / (q.y - p.y) + p.x:
            odd = not odd
    return odd


def in_copper(zone, taken, room=MM // 2):
    """Places inside the fill of `zone` with `room` around them, away from the places `taken`"""
    box = zone.bounding_box()
    fills = [p for polygons in zone.filled_polygons.values() for p in polygons]
    for j in range(1, 40):
        for i in range(1, 40):
            x, y = box.pos.x + box.size.x * i // 40, box.pos.y + box.size.y * j // 40
            if all(any(inside(p, x + dx, y + dy) for p in fills) for dx in (-room, room) for dy in (-room, room)) \
                    and all(abs(x - t.x) > 2 * MM or abs(y - t.y) > 2 * MM for t in taken):
                yield Vector2.from_xy(x, y)


def zones(project):
    """After an edit the fills in the saved file are those of a fresh fill"""
    with Headless(project, 'board') as h:
        b = h.kicad.get_board()
        b.refill_zones()
        filled = [z for z in b.get_zones() if z.filled and z.net and z.net.name and z.filled_polygons]
        if not filled:
            return note('no filled zone: left out')
        zone = max(filled, key=lambda z: z.bounding_box().size.x * z.bounding_box().size.y)
        net = next(p.net for p in b.get_pads() if p.net.name and p.net.name != zone.net.name)
        taken = [p.position for p in b.get_pads()] + [v.position for v in b.get_vias()]
        for how in ('save', 'save_as'):
            via = Via()
            via.position = next(in_copper(zone, taken))
            via.diameter, via.drill_diameter, via.net = 600000, 300000, net
            taken.append(via.position)
            b.create_items(via)
            path = h.board
            if how == 'save':
                b.save()
            else:
                path = f'{h.dir}/copy.kicad_pcb'
                b.save_as(path, overwrite=True, include_project=True)
            saved = read(path)
            h.cli('pcb', 'drc', '--refill-zones', '--save-board', '-o', f'{h.scratch}/drc.rpt', path)
            same(f'a via of another net set into a zone, {how}: the zone makes room for it', saved, read(path))

        def saved_as_filled(what):
            b.save()
            saved = read(h.board)
            h.cli('pcb', 'drc', '--refill-zones', '--save-board', '-o', f'{h.scratch}/drc.rpt', h.board)
            same(what, saved, read(h.board))

        c = b.begin_commit()
        via = b.get_vias()[-1]
        via.position = next(in_copper(zone, taken))
        b.update_items(via)
        b.refill_zones()
        b.drop_commit(c)
        saved_as_filled('a via moved, zones filled, all dropped: the zone has its hole where the via is')

        zone = next(z for z in b.get_zones() if z.id == zone.id)
        zone.proto.copper_settings.connection.zone_connection = bt.ZCS_UNKNOWN
        b.update_items(zone)
        b.refill_zones()
        saved_as_filled('a zone sent without a pad connection: thermal reliefs, as when its file is read again')

        def netlist_import():
            path = f'{h.scratch}/swapped.net'
            h.cli('sch', 'export', 'netlist', '-o', path, h.schematic)
            data = read(path).decode()
            a, z = (f'(name "{n.name}")' for n in (net, zone.net))
            write(path, data.replace(a, '(name "@")').replace(z, a).replace('(name "@")', z).encode())
            b.import_netlist(path, delete_extra_footprints=False, update_footprints=False)
            ok('a netlist import that swaps two nets', b.is_document_modified())
            saved_as_filled('  the zone makes room for the pads that left its net')

        part(netlist_import)


def stackup(project):
    """The board's stackup changed, and refused without a trace"""
    with Headless(project, 'board') as h:
        b = h.kicad.get_board()
        b.update_stackup(b.get_stackup())  # a board without one of its own gets it now
        b.save()
        plain, text = read(h.board), contents(b)  # a save leaves the file alone if the board is not marked modified

        def dielectric(s):
            return next(l for l in s.layers if l.type == board_pb2.BSLT_DIELECTRIC)

        b.update_stackup(b.get_stackup())
        b.save()
        same('sent back as read: same file', plain, read(h.board))
        same('  and same board', text, contents(b))
        thin = copy.deepcopy(b.get_stackup().proto)
        left_out = (board_pb2.BSLT_SILKSCREEN, board_pb2.BSLT_SOLDERMASK, board_pb2.BSLT_SOLDERPASTE)
        kept = [l for l in thin.layers if l.type not in left_out]
        del thin.layers[:]
        thin.layers.extend(kept)
        b.update_stackup(BoardStackup(thin))
        b.save()
        same('without silkscreen, mask and paste: same file', plain, read(h.board))
        same('  and same board', text, contents(b))
        s = b.get_stackup()
        thicker = dielectric(s).thickness + 10000
        dielectric(s).thickness = dielectric(s).dielectric.layers[0].thickness = thicker
        ok('a dielectric 10 um thicker', dielectric(b.update_stackup(s)).thickness == thicker)
        b.save()
        b.revert()
        b = h.kicad.get_board()
        ok('  survives a reload', dielectric(b.get_stackup()).thickness == thicker)
        text = contents(b)
        s = b.get_stackup()
        dielectric(s).thickness = 5
        refused('a thickness that contradicts its sub-layers', lambda: b.update_stackup(s))
        s = b.get_stackup()
        c = b.begin_commit()
        refused('while a commit is open', lambda: b.update_stackup(s))
        b.drop_commit(c)
        s = copy.deepcopy(b.get_stackup().proto)
        copper = [l for l in s.layers if l.type == board_pb2.BSLT_COPPER]
        copper[1].user_name = copper[0].user_name
        refused('two layers of one name', lambda: b.update_stackup(BoardStackup(s)))
        refused('no layers', lambda: b.update_stackup(BoardStackup(board_pb2.BoardStackup())))
        same('  the refused ones changed nothing', text, contents(b))
        b.revert()
        b = h.kicad.get_board()
        b.update_stackup(b.get_stackup())
        ok('sent back as read: the board is not modified', not b.is_document_modified())

        def left_out(layer):
            s = copy.deepcopy(b.get_stackup().proto)
            kept = [l for l in s.layers if l.layer != layer]
            del s.layers[:]
            s.layers.extend(kept)
            b.update_stackup(BoardStackup(s))
            ok(f'without {bt.BoardLayer.Name(layer)[3:]} only: kept', not b.is_document_modified())

        for layer in (bt.BL_F_Mask, bt.BL_F_Paste, bt.BL_B_Paste, bt.BL_B_SilkS):
            part(left_out, layer)

        def more_layers():
            count = b.get_copper_layer_count() + 2
            b.set_enabled_layers(count, b.get_enabled_layers())
            track = Track()
            track.layer = getattr(bt, f'BL_In{count - 2}_Cu')
            track.start, track.end, track.width = Vector2.from_xy(0, 0), Vector2.from_xy(MM, 0), 200000
            id = b.create_items(track)[0].id
            s = b.get_stackup()
            ok('two copper layers more: the stackup has them', sum(l.type == board_pb2.BSLT_COPPER for l in s.layers) == count)
            b.update_stackup(s)
            ok('  sent back, a track on the new one stays', len(b.get_items_by_id(id)) == 1 and b.get_copper_layer_count() == count)
            fewer = copy.deepcopy(s.proto)
            inner = [i for i, l in enumerate(fewer.layers) if l.type == board_pb2.BSLT_COPPER][-3:-1]
            for i in reversed(range(inner[0], inner[1] + 2)):
                del fewer.layers[i]
            refused('a stackup without the layer the track is on', lambda: b.update_stackup(BoardStackup(fewer)))
            ok('  the track stays', len(b.get_items_by_id(id)) == 1)
            b.update_stackup(BoardStackup(fewer), delete_items=True)
            ok('  goes when told to', b.get_copper_layer_count() == count - 2 and id.value not in [t.id.value for t in b.get_tracks()])

        part(more_layers)


def requests(project):
    """Guarded revert, the project's path, checks, and what needs a window"""
    with Headless(project, 'board') as h:
        k = h.kicad
        b = k.get_board()
        ok('a freshly opened board is unmodified', not b.is_document_modified())
        document = b._doc
        for path in (h.dir, h.dir + '/'):
            b._doc = copy.deepcopy(document)
            b._doc.project.path = path
            part(lambda: ok(f'project path {"with" if path[-1] == "/" else "without"} its last /', b.get_origin(1) is not None))
        b._doc = document
        part(lambda: ok('DRC', b.run_drc() is not None))
        b.revert(only_if_unmodified=True)
        b = k.get_board()
        f = b.get_footprints()[0]
        f.locked = not f.locked
        b.update_items(f)
        refused('a guarded revert with unsaved edits', lambda: b.revert(only_if_unmodified=True))
        refused('OpenEditor without a window', lambda: k.open_editor(FrameType.FT_PCB_EDITOR))


def views(schematic):
    """The schematic seen from each of its sheets"""
    return [schematic.for_sheet(s) for s in schematic.iter_sheets()]


def view_of(schematic, symbol):
    return next(v for v in views(schematic) if any(x.id.value == symbol.id.value for x in v.get_symbols()))


def symbols(project):
    """Symbols sent back as read, with another's definition, with several body styles"""
    with Headless(project, 'schematic', malloc=True) as h:
        k = h.kicad
        s = k.get_schematic()
        ok('a freshly opened schematic is unmodified', not s.is_document_modified())
        s.save()  # merges wires that lie in one line, and writes an older format in today's
        s.revert()
        s = k.get_schematic()
        s.save()
        plain, erc = h.sheets(), h.report('erc', h.schematic)

        def as_read():
            n = 0
            for times in ('', ', twice'):
                for v in views(s):
                    if found := v.get_symbols():
                        v.update_items(found)
                        n += len(found)
                s.save()
                same(f'every symbol updated unchanged{times}: same files', plain, h.sheets())
            note(f'{n // 2} symbols in {len(views(s))} sheets')
            now = h.report('erc', h.schematic)
            ok('  same ERC', now == erc, f'{erc} {now}')
            ok('  they name their library', all(x.proto.lib_id.entry_name for v in views(s) for x in v.get_symbols()))

        def another_definition():
            found = {}
            for x in (x for v in views(s) for x in v.get_symbols()):
                found.setdefault((x.definition.id.name, len(x.definition.pins)), {})[x.id.value] = x
            one, other = next(list(g.values())[:2] for (_, n), g in found.items() if n > 1 and len(g) > 1)
            ids = sorted(p.id.value for p in other.definition.pins)
            other.definition.proto.CopyFrom(one.definition.proto)
            view_of(s, other).update_items(other)
            now = view_of(s, other).get_items_by_id(other.id)[0]
            ok("a symbol given another's definition keeps its own pins' ids", sorted(p.id.value for p in now.definition.pins) == ids)
            s.save()

        def guarded():
            symbol = views(s)[0].get_symbols()[0]
            symbol.value = 'EDITED'
            s.update_items(symbol)
            refused('a guarded revert with unsaved edits', lambda: s.revert(only_if_unmodified=True))
            ok('  the edit is still there', s.get_items_by_id(symbol.id)[0].value == 'EDITED')
            s.revert()

        def de_morgan():
            k.load_all_libraries()
            k.wait_for_libraries()
            now = k.get_schematic()
            gate = now.place_symbol_from_library('74xx:74LS00', Vector2.from_xy(50800000, 50800000), reference='U900')
            before = h.report('erc', h.schematic).get('lib_symbol_mismatch', 0)
            for _ in range(2):
                now.update_items(now.get_items_by_id(gate.id)[0])
            now.save()
            after = h.report('erc', h.schematic).get('lib_symbol_mismatch', 0)
            ok('a gate with a De Morgan style, updated: still as in its library', after == before, f'{before} {after}')

        def netlist_kept():
            before = netlist(h, h.schematic)
            for v in views(s):
                if found := v.get_symbols():
                    v.update_items(found)
            s.save()
            same('the netlist is the same after an update of every symbol', before, netlist(h, h.schematic))

        def one_number_twice():
            symbol = next(x for v in views(s) for x in v.get_symbols() if len(x.definition.pins) > 2)
            pins = symbol.definition.pins
            pins[1].number = pins[0].number
            view_of(s, symbol).update_items(symbol)
            first = [(p.id.value, p.number, p.name) for p in view_of(s, symbol).get_items_by_id(symbol.id)[0].definition.pins]
            view_of(s, symbol).update_items(view_of(s, symbol).get_items_by_id(symbol.id)[0])
            again = [(p.id.value, p.number, p.name) for p in view_of(s, symbol).get_items_by_id(symbol.id)[0].definition.pins]
            ok('two pins of one number: updated unchanged, both stay as they are', first == again and len({i for i, _, _ in first}) == len(first),
               f'{sorted(set(first) ^ set(again))}')
            s.revert()

        part(netlist_kept)
        part(one_number_twice)
        s = k.get_schematic()

        for p in (as_read, another_definition, guarded, de_morgan):
            part(p)


def library_warnings(project):
    """The rule checks say nothing of libraries that are as they should be: a symbol like its library after an update, footprints of the
    project's libraries after its table got another row. A row that is turned off, and one whose files are missing, they do tell"""
    with Headless(project, 'schematic') as h:
        k = h.kicad
        s = k.get_schematic()
        found = own_library(h.dir)
        if found:
            symbol = k.get_library_symbol(str(k.get_library_symbols([found[0]])[0]))
            symbol.proto.id.entry_name = 'NEW'
            children = list(symbol.items)
            for child in children:  # what a client that draws a symbol of its own leaves out
                if isinstance(child.item, SchematicPin):
                    pin = child.item
                    pin.proto.ClearField('number_display')
                    child.item = pin
            symbol.items = children
            k.save_library_symbol(symbol)
            root = s.for_sheet(next(iter(s.iter_sheets())))
            told = lambda: [line.strip() for v in s.run_erc() for line in str(v).splitlines() if 'match copy' in line and 'NEW' in line]
            placed = root.place_symbol_from_library(f'{found[0]}:NEW', Vector2.from_xy(254000000, 254000000), reference='U900')
            ok('a new symbol, saved to a library and placed: like the library', not told(), told())
            root.update_items(root.get_items_by_id(placed.id)[0])
            ok('  updated unchanged', not told(), told())
    with Headless(project, 'board') as h:
        k = h.kicad
        b = k.get_board()

        def told(word):
            return Counter(m[1] for v in b.run_drc() for m in re.finditer(r"footprint library \\*'([^'\\\\]+)\\*' " + word, str(v)))

        rows = {r.nickname for r in k.get_library_table(library_types.LT_FOOTPRINT, library_types.LTS_PROJECT).rows}
        used = {str(f.definition.id).split(':')[0] for f in b.get_footprints()} & rows
        ok('the first DRC: every library in the tables is taken for enabled', not told('is not enabled'), told('is not enabled'))
        row = LibraryTableEntry()
        row.nickname, row.uri, row.type = 'another', '${KIPRJMOD}/another.pretty', library_types.LT_FOOTPRINT
        k.add_library_table_entry(row, library_types.LTS_PROJECT)
        ok('  also after the table got another row', not told('is not enabled'), told('is not enabled'))
        for name in sorted(used)[:1]:
            off = next(r for r in k.get_library_table(library_types.LT_FOOTPRINT, library_types.LTS_PROJECT).rows if r.nickname == name)
            off.disabled = True
            k.update_library_table_entry(off, library_types.LTS_PROJECT)
            ok(f'  {name} turned off: that is told, of it alone', set(told('is not enabled')) == {name}, told('is not enabled'))


def cut(h):
    """Ends the file of a sheet in its middle"""
    if h.subsheet():
        data = read(h.subsheet())
        write(h.subsheet(), data[:len(data) * 3 // 5])


def damaged(project):
    """A sheet that cannot be read must not be written: a save writes every sheet"""
    with Headless(project, None, prepare=cut) as h:
        if not h.subsheet():
            return note('one sheet: left out')
        data = read(h.subsheet())
        refused('opening a schematic with a damaged sheet', lambda: h.kicad.open_document(h.schematic, DocumentType.DOCTYPE_SCHEMATIC))
        same('  the sheet is as it was', data, read(h.subsheet()))
    with Headless(project, 'schematic') as h:
        s = h.kicad.get_schematic()
        s.save()
        good = read(h.subsheet())
        cut(h)
        refused('reverting to one', lambda: s.revert())
        part(lambda: ok('  the open one still works', s.run_erc() is not None))
        s = h.kicad.get_schematic()
        bad = read(h.subsheet())
        refused('  saving over what another program has written', lambda: s.save())
        same('  the sheet is as that one left it', bad, read(h.subsheet()))
        write(h.subsheet(), good)
        s.save()
        same('  and once it is back, the sheet is whole', good, read(h.subsheet()))


def upgrade(project):
    """kicad-cli sch upgrade: every sheet, nothing lost, nothing half"""
    with Scratch(project) as h:
        before = netlist(h, h.schematic)
        h.cli('sch', 'upgrade', '--force', h.schematic)
        formats = {re.search(rb'\(version (\d+)\)', data)[1] for name, data in h.sheets().items()
                   if name == os.path.basename(h.schematic) or f'"{name}"'.encode() in read(h.schematic)}
        ok('every sheet has the new format', len(formats) == 1, formats)
        same('  same netlist', before, netlist(h, h.schematic))
        files = h.sheets()
        h.cli('sch', 'upgrade', '--force', h.schematic)
        same('  a second time: same files', files, h.sheets())
        os.remove(h.project)
        h.cli('sch', 'upgrade', '--force', h.schematic)
        same('  without a project file: same files', files, h.sheets())
        if h.subsheet():
            cut(h)
            files = h.sheets()
            r = h.cli('sch', 'upgrade', '--force', h.schematic)
            ok('a damaged sheet: an error', r.returncode != 0, r.stdout + r.stderr)
            same('  nothing written', files, h.sheets())


def upgrade_at_once(project):
    """sch upgrade writes all sheets or none, and a schematic's bus aliases, which moved to the project's file, with them"""
    with Scratch(project) as h:
        name = os.path.basename(h.subsheet())
        os.mkdir(f'{h.dir}/closed')
        sub = shutil.move(h.subsheet(), f'{h.dir}/closed')
        write(h.schematic, read(h.schematic).replace(f'"Sheetfile" "{name}"'.encode(), f'"Sheetfile" "closed/{name}"'.encode()))
        before = netlist(h, h.schematic)
        aliases = any(b'(bus_alias ' in data for data in h.sheets().values())
        files, project_file = h.sheets() | {'closed': read(sub)}, read(h.project)
        os.chmod(os.path.dirname(sub), 0o555)
        r = h.cli('sch', 'upgrade', '--force', h.schematic)
        os.chmod(os.path.dirname(sub), 0o755)
        ok('a sheet that cannot be written: an error', r.returncode != 0, r.stdout + r.stderr)
        same('  no sheet written', files, h.sheets() | {'closed': read(sub)})
        same('  nor the project', project_file, read(h.project))
        if aliases:
            os.rename(h.project, h.project + '.away')
            r = h.cli('sch', 'upgrade', '--force', h.schematic)
            ok('bus aliases, no project file to keep them: an error', r.returncode != 0, r.stdout + r.stderr)
            same('  no sheet written', files, h.sheets() | {'closed': read(sub)})
            os.rename(h.project + '.away', h.project)
        r = h.cli('sch', 'upgrade', '--force', h.schematic)
        ok('upgraded', r.returncode == 0, r.stdout + r.stderr)
        same('  same netlist', before, netlist(h, h.schematic))
        if not shutil.which('strace'):
            note('no strace to stop an upgrade half way: left out')
            return
        root, strays = read(h.schematic), lambda: glob.glob(f'{glob.escape(h.dir)}/**/*.kicad-save-*', recursive=True)
        write(h.schematic, root + b'\n')  # else the upgrade leaves it the same
        write(f'{h.schematic}.kicad-save-1-0', b'(kicad_sch what an editor had not finished')
        killed = subprocess.run(['strace', '-f', '-o', '/dev/null', '-e', 'trace=rename,renameat,renameat2',
                                 '-e', 'inject=rename,renameat,renameat2:signal=KILL:when=2',
                                 f'{bed.PREFIX}/bin/kicad-cli', 'sch', 'upgrade', '--force', h.schematic], env=h.env, capture_output=True)
        ok('killed between two sheets: the root, which older versions keep the others\' data in, is still the old one',
           killed.returncode != 0 and len(strays()) > 1 and read(h.schematic) == root + b'\n', (killed.returncode, strays()))
        h.cli('sch', 'upgrade', '--force', h.schematic)
        ok('  again: done, and nothing left of the first run, but what is not its own', read(h.schematic) == root and
           [os.path.basename(f) for f in strays()] == [f'{os.path.basename(h.schematic)}.kicad-save-1-0'], strays())
        same('  same netlist', before, netlist(h, h.schematic))


def upgrade_many(project):
    """sch upgrade of more sheets than files may be open at once. `project` is only for the settings"""
    with Scratch(project) as h:
        before = os.listdir(h.dir)
        plain = read(f'{REPO}/kicad/qa/data/eeschema/issue6588.kicad_sch').decode()
        count, limit = 300, 256  # macOS' limit
        version = re.search(r'\(version \d+\)', plain)[0]
        head = '(kicad_sch %s (generator "eeschema") (uuid "%s") (paper "A4") (lib_symbols)'
        uuid = '00000000-0000-4000-8000-%012d'
        sheets = ''.join(f"""
  (sheet (at {10 + i % 20 * 12} {10 + i // 20 * 12}) (size 10 10) (stroke (width 0) (type solid)) (fill (color 0 0 0 0))
    (uuid "{uuid % (1000 + i)}") (property "Sheetname" "S{i}" (at 0 0 0)) (property "Sheetfile" "s{i}.kicad_sch" (at 0 0 0)))"""
                         for i in range(count))
        write(h.schematic, (head % (version, uuid % 1) + sheets + ')\n').encode())
        for i in range(count):
            write(f'{h.dir}/s{i}.kicad_sch', (head % (version, uuid % (2000 + i)) + ')\n').encode())
        r = h.cli('sch', 'upgrade', '--force', h.schematic, files=limit)
        ok(f'{count} sheets, {limit} open files: upgraded', r.returncode == 0, r.stdout + r.stderr)
        formats = Counter(re.search(rb'\(version (\d+)\)', data)[1] for name, data in h.sheets().items()
                          if name == os.path.basename(h.schematic) or re.fullmatch(r's\d+\.kicad_sch', name))
        ok('  every sheet has the new format', len(formats) == 1 and formats.total() == count + 1 and formats[re.search(r'\d+', version)[0].encode()] == 0, formats)
        ok('  no temporary file is left', all(f.endswith(('.kicad_sch', '.kicad_pro', '.kicad_prl', '.kicad_pcb', '-lib-table', '.kicad_sym')) or
                                                f in before for f in os.listdir(h.dir)), sorted(os.listdir(h.dir))[:20])


def upgrade_old(project):
    """Files of KiCad 6, which kept the references of all sheets in the root: `project` is only for the settings"""
    data = f'{REPO}/kicad/qa/data/eeschema'
    with Scratch(project) as h:
        for name in ('issue11926', 'issue6588', 'erc_pin_not_connected_basic'):
            os.mkdir(f'{h.scratch}/{name}')
            for f in glob.glob(f'{data}/{name}.*'):
                shutil.copy(f, f'{h.scratch}/{name}')
            path = f'{h.scratch}/{name}/{name}.kicad_sch'
            before = netlist(h, path)
            h.cli('sch', 'upgrade', path)
            d = differences(before, netlist(h, path))
            ok(f'{name}: same netlist', not d, d)


def libraries(project):
    """Symbols saved to and deleted from the project's library"""
    with Headless(project, 'schematic', malloc=True) as h:
        k = h.kicad
        own = own_library(h.dir)
        if not own:
            return
        library, path = own
        k.load_all_libraries()
        k.wait_for_libraries()
        document = k.get_schematic().document
        names = [str(n) for n in k.get_library_symbols([library])]
        symbol = k.get_library_symbol(names[0], document)
        k.save_library_symbol(symbol)
        plain = read(path)
        for n in names:
            k.save_library_symbol(k.get_library_symbol(n, document))
        same(f'every symbol saved over itself ({len(names)}): same file', plain, read(path))
        symbol.proto.id.entry_name = 'COPY'
        k.save_library_symbol(symbol)
        back = k.get_library_symbol(f'{library}:COPY', document)
        ok('saved under a new name, reads back', len(back.pins) == len(symbol.pins))
        refused('saved again without `overwrite`', lambda: k.save_library_symbol(symbol, overwrite=False))
        k.delete_library_symbol(f'{library}:COPY')
        same('deleted: the file as before', plain, read(path))
        refused('deleted again', lambda: k.delete_library_symbol(f'{library}:COPY'))
        symbol.proto.id.library_nickname = 'Device'
        refused('a library that cannot be written', lambda: k.save_library_symbol(symbol))
        symbol.proto.id.library_nickname = library
        os.chmod(os.path.dirname(path), 0o555)
        refused('  one that cannot at the moment', lambda: k.save_library_symbol(symbol))
        os.chmod(os.path.dirname(path), 0o755)
        ok('  is still as its file', not any('COPY' in str(n) for n in k.get_library_symbols([library])) and read(path) == plain)

        def damaged_library():
            write(path, plain[:plain.rindex(b'\n\t(symbol "') + 60])
            os.utime(path, (1, 1))
            k.reload_library(kicad.LibraryType.LT_SYMBOL, kicad.LibraryTableScope.LTS_PROJECT, [library])
            k.wait_for_libraries()
            broken = read(path)
            for times in ('', ' again'):
                refused(f'a library that ends in the middle of a symbol, saved to{times}', lambda: k.save_library_symbol(symbol))
                refused(f'  deleted from{times}', lambda: k.delete_library_symbol(f'{library}:{names[0]}'))
            same('  the file is as it was', broken, read(path))

        part(damaged_library)


# Stock footprints of every kind a library holds, and what each has
STOCK = os.environ.get('KICAD_LIBRARY_DATA', '/usr/share/kicad-nightly') + '/footprints'
STOCK_FOOTPRINTS = {
    'Resistor_SMD/R_0603_1608Metric': 'SMD',
    'Connector_AMASS/AMASS_XT60IPW-M_1x03_P7.20mm_Horizontal': 'through holes, slots',
    'RF_GPS/OriginGPS_ORG1510': 'custom pads',
    'Connector_RJ/RJ45_Molex_9346520x_Horizontal': 'zones, rule areas',
    'Module/RaspberryPi_Pico_Common_Unspecified': 'seven 3D models',
    'Package_DFN_QFN/EPC_QFN-13-3EP_3.5x5mm_P0.5mm': 'net ties',
    'RF_Module/Raytac_MDBT42Q': 'a text box',
    'Symbol/Smolhaj_Scale_0.1': 'private layers, units, a dimension',
    'Package_DIP/DIP-24_18.0mmx34.29mm_W15.24mm_Socket_LongPads': 'groups',
    'Package_LGA/Nordic_nRF9151-LAxx_LGA-80-33EP_12.1x11.1mm_P0.5mm': 'chamfered pads',
    'Package_BGA/NXP_VFBGA-42_2.6x3mm_Layout6x7_P0.4mm': 'solder mask margins',
    'Connector_RJ/RJ45_Wuerth_7499010211A_Horizontal': 'clearances',
    'Symbol/Symbol_GNU-GPL_CopperTop_Small': 'not in the BOM, no courtyard',
    'MountingHole/MountingHole_5.5mm_Pad_TopOnly': 'zone connection',
    'Inductor_SMD/L_Bourns_SDR0604': 'die length',
}


def footprint_sources(h, names):
    """src.pretty in the project, of footprints of every kind, and native.pretty in the scratch directory: as KiCad saves them
    itself. own.pretty, empty. `names`: {name: what it has}"""
    src, own, native = f'{h.dir}/src.pretty', f'{h.dir}/own.pretty', f'{h.scratch}/native.pretty'
    os.makedirs(src)
    os.makedirs(own)
    for path, kind in STOCK_FOOTPRINTS.items():
        names[os.path.basename(path)] = kind
        shutil.copy(f'{STOCK}/{path.replace("/", ".pretty/")}.kicad_mod', src)
    xt60 = read(f'{src}/AMASS_XT60IPW-M_1x03_P7.20mm_Horizontal.kicad_mod').decode()
    write(f'{src}/castellated.kicad_mod', re.sub(r'(\(pad "\d+" thru_hole [^\n]*\n)', r'\1\t\t(property pad_prop_castellated)\n',
                                                 xt60.replace('(footprint "AMASS_XT60IPW-M_1x03_P7.20mm_Horizontal"',
                                                              '(footprint "castellated"\n\t(locked yes)')).encode())
    names['castellated'] = 'castellated pads, locked'
    # Those of a board with nearly everything, as a library has them: at the origin, on the front
    text, _ = make('board')
    for i, item in enumerate(i for i in items(text) if name_of(i) == 'footprint'):
        if not re.search(r'(?m)^\t\t\(layer "F.Cu"\)$', item):
            continue
        name = f'board{i}'
        item = re.sub(r'^\t\(footprint "[^"]*"', f'(footprint "{name}"', item)
        item = re.sub(r'(?m)^\t\t\(at [^\n]*\n|^\t\t\(transform\n(\t\t\t[^\n]*\n)*\t\t\)\n', '', item)
        write(f'{src}/{name}.kicad_mod', item.encode())
        names[name] = 'of a board with nearly everything'
    ours = glob.glob(f'{h.dir}/libs/*.pretty/*.kicad_mod')
    for path in ours:
        shutil.copy(path, src)
        names[os.path.basename(path).removesuffix('.kicad_mod')] = "the project's own"
    os.makedirs(native)
    for name in list(names):
        one = f'{h.scratch}/one/{name}.pretty'
        os.makedirs(one)
        shutil.copy(f'{src}/{name}.kicad_mod', one)
        if h.cli('fp', 'upgrade', '--force', one).returncode == 0:
            shutil.move(f'{one}/{name}.kicad_mod', native)
        elif (kind := names.pop(name)) == 'of a board with nearly everything':  # what a footprint on a board may have, a library one not
            os.remove(f'{src}/{name}.kicad_mod')
        else:
            ok(f'KiCad reads {name} ({kind})', False)
    table = read(f'{h.dir}/fp-lib-table').decode()
    rows = ''.join(f'\t(lib (name "{n}") (type "KiCad") (uri "${{KIPRJMOD}}/{n}.pretty") (options "") (descr ""))\n'
                   for n in ('src', 'own'))
    write(f'{h.dir}/fp-lib-table', table.replace('(version 7)\n', '(version 7)\n' + rows).encode())


def library_footprints(project):
    """Footprints saved to and deleted from the project's library. One of each kind, read and saved again, is the file
    that KiCad itself writes of it: stock ones, the project's own, and those of a board with nearly everything"""
    names = {}

    def prepare(h):
        footprint_sources(h, names)

    with Headless(project, 'board', malloc=True, prepare=prepare) as h:
        k = h.kicad
        document = k.get_board().document
        own, native = f'{h.dir}/own.pretty', f'{h.scratch}/native.pretty'
        listed = {n.name for n in k.get_library_footprints(['src'])}
        ok(f'all {len(names)} listed', listed == set(names), set(names) ^ listed)
        lost = []
        for name, kind in sorted(names.items()):
            footprint = k.get_library_footprint(f'src:{name}', document)
            footprint.proto.id.library_nickname = 'own'
            k.save_library_footprint(footprint)
            mine, theirs = read(f'{own}/{name}.kicad_mod'), read(f'{native}/{name}.kicad_mod')
            # What every_item lets pass too: the corners of rectangles and the spaces in net ties are put in one order
            mine, theirs = (re.sub(rb'(?m)^\t+\(net_tie_pad_groups .*', lambda m: m[0].replace(b', ', b','), rectangles(data))
                            for data in (mine, theirs))
            # Those the file lacks KiCad makes anew on every read
            given = set(re.findall(rb'\(uuid "([^"]*)"\)', read(f'{h.dir}/src.pretty/{name}.kicad_mod')))
            mine, theirs = (re.sub(rb'\(uuid "([^"]*)"\)', lambda m: m[0] if m[1] in given else b'(uuid)', data)
                            for data in (mine, theirs))
            if mine != theirs:
                lost.append(f'{name} ({kind}): {differences(theirs, mine)}')
        ok(f'every footprint read and saved: the file KiCad writes ({len(names) - len(lost)} of {len(names)})', not lost,
           '\n'.join(lost))
        for line in lost:
            note(line[:600])

        smd = k.get_library_footprint('src:R_0603_1608Metric', document)
        smd.proto.id.library_nickname, smd.proto.id.entry_name = 'own', 'R_wide'
        smd.pads[0].padstack.copper_layers[0].size.x += 300000
        k.save_library_footprint(smd)
        back = k.get_library_footprint('own:R_wide', document)
        ok('changed and saved under a new name: read back as changed, without a reload',
           back.pads[0].padstack.copper_layers[0].size.x == smd.pads[0].padstack.copper_layers[0].size.x
           and 'R_wide' in {n.name for n in k.get_library_footprints(['own'])})
        refused('saved again without `overwrite`', lambda: k.save_library_footprint(smd, overwrite=False))

        new = Footprint()
        new.proto.id.library_nickname, new.proto.id.entry_name = 'own', 'NEW'
        pad = Pad()
        pad.number = '1'
        pad.pad_type = bt.PT_SMD
        pad.padstack.type = bt.PST_NORMAL
        pad.padstack.layers = [bt.BL_F_Cu, bt.BL_F_Paste, bt.BL_F_Mask]
        pad.padstack.copper_layers[0].shape = bt.PSS_RECTANGLE
        pad.padstack.copper_layers[0].size = Vector2.from_xy(MM, 2 * MM)
        new.add_item(pad)
        k.save_library_footprint(new)
        text = read(f'{own}/NEW.kicad_mod').decode()
        ok('made anew: saved with its pad, the reference REF** and its name as the value',
           '(pad "1" smd rect' in text and '(property "Reference" "REF**"' in text and '(property "Value" "NEW"' in text, text[:500])

        k.delete_library_footprint('own:R_wide')
        ok('deleted: its file is gone, and it is not listed',
           not os.path.exists(f'{own}/R_wide.kicad_mod') and 'R_wide' not in {n.name for n in k.get_library_footprints(['own'])})
        refused('deleted again', lambda: k.delete_library_footprint('own:R_wide'))
        smd.proto.id.library_nickname = 'Resistor_SMD'
        refused('a library that cannot be written', lambda: k.save_library_footprint(smd))
        smd.proto.id.library_nickname = 'own'
        os.chmod(own, 0o555)
        refused('  one that cannot at the moment', lambda: k.save_library_footprint(smd))
        os.chmod(own, 0o755)
        ok('  is still as its files', 'R_wide' not in {n.name for n in k.get_library_footprints(['own'])}
           and not os.path.exists(f'{own}/R_wide.kicad_mod'))
        refused('a library that is not there', lambda: k.delete_library_footprint('nothing:R_wide'))


def first_library_requests(project):
    """Each library request, of either kind, as the first one after the start: with the project open and no document of it, and
    with both"""
    lib, project_scope = kicad.LibraryType, kicad.LibraryTableScope.LTS_PROJECT

    def prepare(h):
        for kind, uri in (('sym', 'made.kicad_sym'), ('fp', 'made.pretty')):
            table = read(f'{h.dir}/{kind}-lib-table').decode()
            row = f'\t(lib (name "made") (type "KiCad") (uri "${{KIPRJMOD}}/{uri}") (options "") (descr ""))\n'
            write(f'{h.dir}/{kind}-lib-table', table.replace('(version 7)\n', '(version 7)\n' + row).encode())

    def copies(h):
        """What the deletions delete"""
        fp = glob.glob(f'{h.dir}/libs/pic_programmer_fp.pretty/*.kicad_mod')[0]
        write(f'{h.dir}/libs/pic_programmer_fp.pretty/COPY.kicad_mod', re.sub(rb'^\(footprint "[^"]*"', b'(footprint "COPY"', read(fp)))
        path = own_library(h.dir)[1]
        text = read(path).decode()
        first = re.search(r'\n\t\(symbol "([^"]+)"', text)[1]
        whole = re.search(r'\n\t\(symbol "' + re.escape(first) + r'".*?\n\t\)', text, re.S)[0]
        write(path, text.replace(whole, whole + re.sub(rf'"{re.escape(first)}(_\d_\d)?"', r'"COPY\1"', whole), 1).encode())

    with Headless(project, 'board', prepare=prepare) as h:
        symbols = own_library(h.dir)[0]
        h.kicad.open_document(h.schematic, DocumentType.DOCTYPE_SCHEMATIC)
        document = h.kicad.get_board().document
        symbol_name = str(h.kicad.get_library_symbols([symbols])[0])
        footprint_name = str(h.kicad.get_library_footprints(['footprints'])[0])
        symbol = h.kicad.get_library_symbol(symbol_name, document)
        footprint = h.kicad.get_library_footprint(footprint_name, document)
    symbol.proto.id.entry_name = footprint.proto.id.entry_name = 'COPY'
    requests = {
        'get_library_symbols': lambda k: len(k.get_library_symbols([symbols])) > 0,
        'get_library_footprints': lambda k: len(k.get_library_footprints(['footprints'])) > 0,
        'get_library_symbol': lambda k: bool(k.get_library_symbol(symbol_name)),
        'get_library_footprint': lambda k: bool(k.get_library_footprint(footprint_name)),
        'reload_library symbols': lambda k: k.reload_library(lib.LT_SYMBOL, project_scope, [symbols]) or True,
        'reload_library footprints': lambda k: k.reload_library(lib.LT_FOOTPRINT, project_scope, ['footprints']) or True,
        'create_library symbols': lambda k: k.create_library(lib.LT_SYMBOL, project_scope, 'made') or True,
        'create_library footprints': lambda k: k.create_library(lib.LT_FOOTPRINT, project_scope, 'made') or True,
        'save_library_symbol': lambda k: k.save_library_symbol(symbol) or True,
        'save_library_footprint': lambda k: k.save_library_footprint(footprint) or True,
        'delete_library_symbol': lambda k: k.delete_library_symbol(f'{symbols}:COPY') or True,
        'delete_library_footprint': lambda k: k.delete_library_footprint('footprints:COPY') or True,
    }
    for opened in (False, True):
        for name, request in requests.items():
            what = f'{"both documents open" if opened else "the project alone open"}: {name}, the first library request'
            with Headless(project, 'board' if opened else None, prepare=prepare) as h:
                if opened:
                    h.kicad.open_document(h.schematic, DocumentType.DOCTYPE_SCHEMATIC)
                else:
                    h.kicad.open_document(h.project, DocumentType.DOCTYPE_PROJECT)
                copies(h)
                try:
                    ok(what, request(h.kicad))
                except ApiError as e:
                    ok(what, False, e)


def new_project(project):
    """A document of another project while one is open: refused, and KiCad goes on. After closing all, a new project"""
    with Headless(project, 'board', malloc=True) as h:
        k = h.kicad
        k.open_document(h.schematic, DocumentType.DOCTYPE_SCHEMATIC)
        os.makedirs(f'{h.scratch}/new')
        for path, kind in ((f'{h.scratch}/new/tile.kicad_sch', DocumentType.DOCTYPE_SCHEMATIC),
                           (f'{h.scratch}/new/tile.kicad_pcb', DocumentType.DOCTYPE_PCB),
                           (f'{h.dir}/other.kicad_sch', DocumentType.DOCTYPE_SCHEMATIC)):
            try:
                ok(f'create_document {os.path.relpath(path, h.scratch)} while {os.path.basename(h.project)} is open: refused',
                   False, k.create_document(path, kind))
            except ApiError as e:
                ok(f'create_document {os.path.relpath(path, h.scratch)} while {os.path.basename(h.project)} is open: refused, '
                   'saying what to do', 'CloseAllDocuments' in str(e), e)
        before = read(h.schematic)
        refused('create_document of the open schematic, which is there', lambda: k.create_document(h.schematic, DocumentType.DOCTYPE_SCHEMATIC))
        k.get_schematic().save()
        ok('  it is as it was', read(h.schematic) == before)
        ok('  the board and the schematic still answer', k.get_board().get_footprints() and k.get_schematic().get_symbols())
        ok('  still open', [len(k.get_open_documents(t)) for t in (DocumentType.DOCTYPE_PCB, DocumentType.DOCTYPE_SCHEMATIC)] == [1, 1])
        k._client.send(project_commands.CloseAllDocuments(), Empty)
        kinds = (DocumentType.DOCTYPE_PCB, DocumentType.DOCTYPE_SCHEMATIC, DocumentType.DOCTYPE_FOOTPRINT, DocumentType.DOCTYPE_SYMBOL)
        try:
            ok('all closed: no document of any kind open', all(not k.get_open_documents(t) for t in kinds))
        except ApiError as e:
            ok('all closed: no document of any kind open', False, e)
        for path, kind in ((f'{h.scratch}/new/tile.kicad_sch', DocumentType.DOCTYPE_SCHEMATIC),
                           (f'{h.scratch}/new/tile.kicad_pcb', DocumentType.DOCTYPE_PCB)):
            made = k.create_document(path, kind)
            ok(f'all closed: create_document {os.path.relpath(path, h.scratch)}', made.project.name == 'tile', made)
        k.get_board().save()
        k.get_schematic().save()
        ok('  both saved, and the project file', all(os.path.exists(f'{h.scratch}/new/tile.{e}') for e in ('kicad_sch', 'kicad_pcb', 'kicad_pro')),
           os.listdir(f'{h.scratch}/new'))
        s = k.get_schematic()
        s.create_items(new_sheet('PART', 'part.kicad_sch', 100, 100))
        inside = s.for_sheet(next(i for i in s.iter_sheets() if i.name == 'PART'))
        text = SchematicText()
        text.value = 'INSIDE'
        inside.create_items(text)
        s.save()
        ok('a new sheet on a new file in the new project: saved', b'INSIDE' in read(f'{h.scratch}/new/part.kicad_sch')
           if os.path.exists(f'{h.scratch}/new/part.kicad_sch') else False, os.listdir(f'{h.scratch}/new'))
        k._client.send(project_commands.CloseAllDocuments(), Empty)
        k.open_document(f'{h.scratch}/new/tile.kicad_sch', DocumentType.DOCTYPE_SCHEMATIC)
        ok('  opened again: the sheet is there', [i.name for i in k.get_schematic().iter_sheets()][1:] == ['PART'],
           [i.name for i in k.get_schematic().iter_sheets()])

        # Libraries of its own: a table, a library made, a footprint saved into it
        for kind, uri in ((kicad.LibraryType.LT_FOOTPRINT, '${KIPRJMOD}/tile.pretty'), (kicad.LibraryType.LT_SYMBOL, '${KIPRJMOD}/tile.kicad_sym')):
            entry = library_types.LibraryTableEntry(nickname='tile', uri=uri, type=kind, plugin_type='KiCad')
            k.add_library_table_entry(entry, kicad.LibraryTableScope.LTS_PROJECT)
            k.create_library(kind, kicad.LibraryTableScope.LTS_PROJECT, 'tile')
        footprint = k.get_library_footprint('Resistor_SMD:R_0603_1608Metric')
        footprint.proto.id.library_nickname, footprint.proto.id.entry_name = 'tile', 'R_mine'
        k.save_library_footprint(footprint)
        ok('  libraries of its own made, a footprint saved into one', os.path.exists(f'{h.scratch}/new/tile.kicad_sym')
           and os.path.exists(f'{h.scratch}/new/tile.pretty/R_mine.kicad_mod'), os.listdir(f'{h.scratch}/new'))
        k._client.send(project_commands.CloseAllDocuments(), Empty)
        k.open_document('Resistor_SMD:R_0603_1608Metric', DocumentType.DOCTYPE_FOOTPRINT)
        refused('a footprint open without a project: a board of a project refused', lambda: k.open_document(h.board, DocumentType.DOCTYPE_PCB))
        refused('  a new board too', lambda: k.create_document(f'{h.scratch}/new/tile.kicad_pcb', DocumentType.DOCTYPE_PCB))
        ok('  the footprint still answers', len(k.get_open_documents(DocumentType.DOCTYPE_FOOTPRINT)) == 1)
        k._client.send(project_commands.CloseAllDocuments(), Empty)
        k.open_document(h.board, DocumentType.DOCTYPE_PCB)
        ok('  all closed: the board opens', len(k.get_board().get_footprints()) > 0)


def copy_apart(document, path, scratch):
    """A copy with its project, while the project's settings are changed and not saved: it has them as they are in memory, a second one over it too. No file of the
    project is touched, and the settings are still there to be saved"""
    directory, kind = os.path.split(path)[0], path.rsplit('.', 1)[1]
    target, pro = f'{scratch}/apart.{kind}', glob.glob(f'{directory}/*.kicad_pro')[0]
    settings = document.get_project()

    def files():
        return {f: (read(f), os.stat(f).st_mtime_ns, os.stat(f).st_ino) for d, _, names in os.walk(directory) for f in (f'{d}/{n}' for n in names)}

    def clearance(path):
        return next(c['clearance'] for c in json.loads(read(path))['net_settings']['classes'] if c['name'] == 'Default')

    document.save()
    was = clearance(pro)
    for n, more in enumerate((0.05, 0.07), 1):
        c = next(c for c in settings.get_net_classes() if c.name == 'Default')
        c.clearance = round((was + more) * MM)
        settings.set_net_classes([c])
        variables = settings.get_text_variables()
        variables['COPIED'] = f'{kind} {n}'
        settings.set_text_variables(variables)
        before = files()
        command = commands.SaveCopyOfDocument(path=target, options=commands.SaveOptions(overwrite=True, include_project=True))
        command.document.CopyFrom(document.document)
        document.client.send(command, Empty)
        after = files()
        ok(f'{kind}, copy {n} with a net class changed and not saved: no file of the project is touched', before == after, [f for f in before.keys() | after if before.get(f) != after.get(f)])
        copied = clearance(f'{scratch}/apart.kicad_pro')
        ok('  the copy has the class as it is in memory', abs(copied - was - more) < 1e-6, f'{was} on disk, {was + more} in memory, {copied} in the copy')
    document.save()
    ok('  saved then: the project has it', abs(clearance(pro) - was - more) < 1e-6, f'{clearance(pro)}, not {was + more}')
    variable = json.loads(read(pro))['text_variables'].get('COPIED')
    ok('  and the text variable', variable == f'{kind} {n}', variable)


def copies(project):
    """A copy saved elsewhere: whole, and the open document stays the one it was"""
    for kind in ('board', 'schematic'):
        with Headless(project, kind) as h:
            document = h.kicad.get_board() if kind == 'board' else h.kicad.get_schematic()
            path = getattr(h, kind)
            document.save()
            plain, files = read(path), set(os.listdir(h.dir))
            item = document.get_footprints()[0] if kind == 'board' else document.get_symbols()[0]
            item.locked = not item.locked
            document.update_items(item)
            target = f'{h.scratch}/copy.{path.rsplit(".", 1)[1]}'
            command = commands.SaveCopyOfDocument()
            command.document.CopyFrom(document._doc)
            command.path = target
            document.client.send(command, Empty)
            same(f'a copy of the {kind}: the open one is not written', plain, read(path))
            ok('  still modified, under its own name', document.is_document_modified())
            ok('  no other file next to it', set(os.listdir(h.dir)) == files, set(os.listdir(h.dir)) - files)
            document.save()
            same('  the copy is what a save writes', read(path), read(target))
            copy_apart(document, path, h.scratch)
