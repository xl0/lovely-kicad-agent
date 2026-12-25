#!/usr/bin/python3
"""ApplyEdits: several edits in one request, all or none, refused if what they rely on has changed since it was read.

    transactions.py [NAME...] [--project PRO]    all checks here, or these; on KiCad's demos unless a project is named
    transactions.py windows                      those beside a person
"""
import argparse
import collections
import contextlib
import glob
import os
import random
import re
import shutil
import sys
import time
import uuid

if 'MALLOC' in os.environ:  # as race.py: a dangling pointer is to end KiCad here, not to pass
    os.environ |= {'GLIBC_TUNABLES': 'glibc.malloc.check=3:glibc.malloc.perturb=165', 'LD_PRELOAD': 'libc_malloc_debug.so.0'}

from support import REPO, ApiError, Headless, convert, note, ok, part, refused, same, write  # first: it finds kipy

from changes import MM, BoardChanges, GeneratorChanges, SheetChanges, contents, create_in, new_sheet, shifted
from google.protobuf.any_pb2 import Any
from kipy import KiCad
from kipy.board_types import BoardText, FootprintInstance, Group, Net, Track, Via, Zone
from kipy.geometry import Angle, PolygonWithHoles, PolyLine, PolyLineNode, Vector2
from kipy.proto.board import board_commands_pb2, board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2 as commands
from kipy.proto.common.types.base_types_pb2 import KIID
from kipy.proto.common.types.enums_pb2 import KiCadObjectType
from kipy.schematic_types import SchematicLine, SchematicSymbolInstance, SchematicText, SheetSymbol
from kipy.util.proto import pack_any, unpack_any

DEMOS = f'{REPO}/kicad/demos'
OK, AGAIN, CHANGED, FAILED, NO_NET = (getattr(commands, f'AES_{n}') for n in ('OK', 'ALREADY_APPLIED', 'ITEMS_CHANGED', 'EDIT_FAILED',
                                                                              'UNKNOWN_NETS'))
status = commands.ApplyEditsStatus.Name


def new_id():
    return KIID(value=str(uuid.uuid4()))


@contextlib.contextmanager
def recorded(document):
    """The edits that are sent in it, as [message]. New items get their ids here, as one that edits by ApplyEdits needs them"""
    sent, send = [], document.client.send

    def record(command, response_type):
        edit = type(command).__name__ in ('CreateItems', 'UpdateItems', 'DeleteItems', 'FlipItems', 'MoveItems', 'ConnectPins', 'AutoplaceFields')
        if isinstance(command, commands.CreateItems):
            for packed in command.items:
                item = unpack_any(packed)
                if not item.id.value:
                    item.id.CopyFrom(new_id())
                    packed.Pack(item)
        answer = send(command, response_type)
        if edit:
            sent.append(command)
        return answer

    document.client.send = record
    try:
        yield sent
    finally:
        document.client.send = send


def raw(document):
    """The document as text; of a schematic all sheets, as an edit of one reaches into those below it"""
    if not hasattr(document, 'iter_sheets'):
        return document.get_as_string().encode()
    return '\n'.join(document.for_sheet(p).get_as_string() for p in document.iter_sheets()).encode()


def bad(document):
    """An edit that fails: it deletes what isn't there"""
    return document.remove_command([new_id()])


def items_of(document, kind):
    """[(the document or a sheet of it, its items as they are)]"""
    prefix = {'board': 'KOT_PCB_', 'schematic': 'KOT_SCH_'}[kind]
    found = []
    for scope in [document.for_sheet(p) for p in document.iter_sheets()] if kind == 'schematic' else [document]:
        get = commands.GetItems(types=[v for n, v in KiCadObjectType.items() if n.startswith(prefix) and 'MARKER' not in n])
        get.header.document.CopyFrom(scope._doc)
        found.append((scope, list(document.client.send(get, commands.GetItemsResponse).items)))
    return found


def as_read(found):
    out = []
    for scope, items in found:
        message = commands.ItemsAsRead(items=items)
        message.header.document.CopyFrom(scope._doc)
        out.append(message)
    return out


def told(answer):
    return '; '.join(f'{c.description}: ' + ('gone' if c.deleted else ', '.join(f'{f.field} {f.as_read!r} -> {f.now!r}' for f in c.fields))
                     for c in answer.changed_items[:3]) or answer.message


def every_edit(project):
    """Each kind of edit gives what the same edits give in a commit; with one that fails among them, at each place, the document
    stays as it was, byte for byte"""
    for kind, changes_of in ('board', BoardChanges), ('schematic', SheetChanges):
        with Headless(project, kind) as h, Headless(project, kind) as other:
            get = (lambda k: k.kicad.get_board()) if kind == 'board' else (lambda k: k.kicad.get_schematic())
            d = get(h)
            changes = changes_of(d)
            d.save()
            for file in glob.glob(f'{h.dir}/*.kicad_{"pcb" if kind == "board" else "sch"}'):  # the same groups there
                shutil.copy(file, other.dir)
            e = get(other)
            e.revert()
            e = get(other)
            count = 0

            def case(change):
                nonlocal d, e, count
                name = f'{kind}, {change.__name__.replace("_", " ")}'
                before = raw(d)
                commit = d.begin_commit()
                with recorded(d) as edits:
                    change(changes)
                d.push_commit(commit, name)
                wanted = contents(d)
                for edit in edits:  # the other KiCad has the project in a folder of its own
                    edit.header.document.project.CopyFrom(e._doc.project)
                start = raw(e)
                # A commit leaves such a member out and says so; nothing is left out of a transaction
                partly = 'another sheet' in name
                for n in range(len(edits) + (not partly)):
                    answer = e.apply_edits([*edits[:n], bad(e), *edits[n:]], name)
                    if answer.status != FAILED or answer.failed_edit != n or 'exist' not in answer.message:
                        ok(f'{name}: a bad edit in place {n} fails them all', False, f'{status(answer.status)} {answer.failed_edit} {answer.message}')
                    if raw(e) != start:
                        same(f'{name}: a bad edit in place {n}, the document is as it was', start, raw(e))
                    count += 1
                answer = e.apply_edits(edits, name)
                if partly:
                    ok(f'{name}: refused', answer.status == FAILED and 'not in the document' in answer.message, f'{status(answer.status)} {answer.message}')
                    same('  nothing changed', start, raw(e))
                else:
                    ok(f'{name}: made', answer.status == OK and answer.changed and len(answer.responses) == len(edits),
                       f'{status(answer.status)} {answer.failed_edit} {answer.message}')
                    same('  as in a commit', wanted, contents(e))
                for k, document in (h, d), (other, e):
                    document.revert()
                d, e = get(h), get(other)
                changes.b = changes.s = d
                same('  opened again: as at the start', before, raw(d))

            for change in changes.ALL:
                part(case, change)
            note(f'{kind}: {count} times refused with one bad edit among them')


def schematic_edits(project):
    """What only schematics have: moves with wires, wires between pins, also those of a symbol made in the same request"""
    with Headless(project, 'schematic', malloc=True) as h:
        s = h.kicad.get_schematic()
        s = s.for_sheet(next(iter(s.iter_sheets())))
        parts = sorted((p for p in s.get_symbols() if len(p.definition.pins) == 2 and not p.reference.startswith('#')), key=lambda p: p.id.value)
        start = raw(s)

        def copy(source, dx, dy):
            n = SchematicSymbolInstance()
            n.proto.CopyFrom(source.proto)
            n.proto.id.CopyFrom(new_id())
            by = Vector2.from_xy(dx, dy)
            n.position += by
            for f in [n.reference_field, n.value_field, n.footprint_field, n.datasheet_field, n.description_field, *n.user_fields]:
                f.text.position += by
            n.reference = f'{re.sub("[0-9]+$", "", source.reference)}{900 + random.randint(0, 99)}'
            return n

        far = round(max(p.position.x for p in parts) / 2540000) * 2540000 + 40 * 2540000
        a = copy(parts[0], far - round(parts[0].position.x / 1270000) * 1270000, 0)
        b = copy(parts[0], far - round(parts[0].position.x / 1270000) * 1270000 + 20 * 1270000, 0)
        create, number = s.create_command([a, b]), parts[0].definition.pins[0].number
        connect = s.connect_command([((a, number), (b, number))])
        for edits, at in ([create, connect, bad(s)], 2), ([create, bad(s), connect], 1):
            answer = s.apply_edits(edits, 'x')
            ok('two symbols and a wire between them, one bad edit', answer.status == FAILED and answer.failed_edit == at, f'{status(answer.status)} {answer.message}')
            same('  nothing of it is there', start, raw(s))
        answer = s.apply_edits([create, connect, s.autoplace_command([a])], 'x')
        ok('a wire between the pins of two new symbols', answer.status == OK, answer.message)
        there = s.get_items_by_id([a.id, b.id])
        nets = {i.value: n.name for n in s.get_netlist() for sheet in n.sheets for i in sheet.items}
        ends = [next(nets.get(p.id.value) for p in i.definition.pins if p.number == number) for i in there]
        ok('  they are on one net', ends[0] == ends[1] is not None, ends)
        now = raw(s)

        answer = s.apply_edits([s.move_command(there[0], Vector2.from_xy(0, -1270000)), s.connect_command([((a, 'nothing'), (b, number))])], 'x')
        ok('a pin that is not there: refused', answer.status == FAILED and answer.failed_edit == 1, answer.message)
        same('  and the move before it is taken back', now, raw(s))

        for p in parts:  # one whose move would connect others is refused, with what it would do
            for d in (2540000, 0), (0, 2540000), (-2540000, 0), (0, -2540000):
                answer = s.apply_edits([s.move_command(p, Vector2.from_xy(*d))], 'x')
                if answer.status != FAILED:
                    continue
                from kipy.proto.schematic.schematic_editing_pb2 import MS_NETS_WOULD_CHANGE, MoveItemsResponse
                result = MoveItemsResponse.FromString(answer.responses[-1].value) if answer.responses else None
                ok('a move that would change nets: refused, its response says which', result and result.status == MS_NETS_WOULD_CHANGE and
                   result.net_changes and answer.message == result.message, answer.message)
                return
            s.revert()
            s = h.kicad.get_schematic()
            s = s.for_sheet(next(iter(s.iter_sheets())))
        note('no part here can be moved so that nets change')


def stale(project):
    """Refused if an item is another than it was read, or gone, in words; not if it is as it was read again"""
    for kind in 'board', 'schematic':
        with Headless(project, kind) as h:
            get = h.kicad.get_board if kind == 'board' else h.kicad.get_schematic
            d, other = get(), KiCad(socket_path=f'ipc://{h.scratch}/api.sock', client_name='other', timeout_ms=60000)
            other = other.get_board() if kind == 'board' else other.get_schematic()
            parts = lambda x: sorted(x.get_footprints() if kind == 'board' else x.get_symbols(), key=lambda p: p.id.value)
            name = lambda p: p.reference_field.text.value
            one, two = parts(d)[:2]
            was = name(one)

            def renamed(p, text):
                p.value_field.text.value = text
                return p

            def send(what, change, *items, **more):
                before = raw(d)
                answer = d.apply_edits([d.update_command([change])], 'x', [d.as_read(items)], **more)
                if answer.status != OK:
                    same(f'{what}: the document is as it was', before, raw(d))
                return answer

            old = one.value_field.text.value
            other.update_items(renamed(parts(other)[0], 'THEIRS'))
            answer = send(f'{kind}, changed', renamed(one, 'OURS'), one)
            change = answer.changed_items[0] if answer.changed_items else None
            ok('  refused, and says what', answer.status == CHANGED and len(answer.changed_items) == 1 and was in change.description and
               [(f.as_read, f.now) for f in change.fields] == [(old, 'THEIRS')], f'{status(answer.status)} {told(answer)}')
            note(told(answer))
            answer = send(f'{kind}, relied on', renamed(two, 'OURS'), one, two)
            ok('  refused for an item it only relies on', answer.status == CHANGED and [c.item.value for c in answer.changed_items] == [one.id.value], told(answer))
            other.update_items(renamed(parts(other)[0], old))
            answer = send(f'{kind}, changed and changed back', renamed(one, 'OURS'), one, two)
            ok('  not refused', answer.status == OK, f'{status(answer.status)} {told(answer)}')
            answer = send(f'{kind}, a second time from the same reading', renamed(one, 'OURS 2'), one)
            ok('  refused: our own edit was a change, too', answer.status == CHANGED, status(answer.status))

            one, two = parts(d)[:2]
            other.remove_items([parts(other)[0]])
            answer = send(f'{kind}, deleted', renamed(two, 'OURS'), one)
            ok('  refused, and says that', answer.status == CHANGED and answer.changed_items[0].deleted, told(answer))
            d.revert()
            d = get()
            fresh = parts(d)[0]
            answer = d.apply_edits([d.update_command([renamed(fresh, 'AFTER')])], 'x', [d.as_read([one])])
            ok(f'{kind}, opened again with the file as it was read: changed since', answer.status in (OK, CHANGED), status(answer.status))
            note(f'read, opened again: {status(answer.status)} {told(answer)}')

            commit = other.begin_commit()
            refused(f"{kind}: another's commit is open", lambda: d.apply_edits([d.update_command([renamed(two, 'X')])], 'x'))
            other.drop_commit(commit)
            commit = d.begin_commit()
            refused(f'{kind}: its own commit is open', lambda: d.apply_edits([d.update_command([renamed(two, 'X')])], 'x'))
            d.drop_commit(commit)
            refused(f'{kind}: a request that is no edit', lambda: d.apply_edits([commands.GetItems()], 'x'))
            refused(f'{kind}: no id', lambda: d.apply_edits([], 'x', id=KIID()))


def again(project):
    """The same id a second time: not made twice, and the answer of the first time"""
    with Headless(project, 'board') as h:
        b = h.kicad.get_board()
        text = BoardText()
        text.value, text.layer = 'ONCE', bt.BL_F_SilkS
        step, edit = new_id(), b.create_command([text])
        first = b.apply_edits([edit], 'x', id=step)
        after = raw(b)
        second = b.apply_edits([edit], 'x', id=step)
        ok('the second is not made', first.status == OK and second.status == AGAIN and list(first.responses) == list(second.responses) and
           first.responses and second.changed, status(second.status))
        same('  nothing changed', after, raw(b))
        failing = new_id()
        for _ in range(2):
            ok('one that failed is tried again', b.apply_edits([edit, bad(b)], 'x', id=failing).status == FAILED)
        nothing = b.apply_edits([], 'x')
        ok('nothing to do: no undo step', nothing.status == OK and not nothing.changed)
        answer = b.apply_edits([b.update_command(b.get_footprints()), b.update_command([b.get_tracks()[0]])], 'x')
        ok('items sent back as they are: nothing changed', answer.status == OK and not answer.changed and len(answer.responses) == 2, status(answer.status))
        answer = b.apply_edits([b.update_command([b.get_footprints()[0]]), b.update_command([shifted(b.get_footprints()[1])])], 'x')
        ok('the same with a real change behind it: changed', answer.status == OK and answer.changed, status(answer.status))
    for kind in 'board', 'schematic':
        with Headless(project, kind) as h:
            get = h.kicad.get_board if kind == 'board' else h.kicad.get_schematic
            d = get()
            step, item = new_id(), (d.get_footprints() if kind == 'board' else d.get_symbols())[0]
            item.value_field.text.value = 'ONCE'
            edit, start = [d.update_command([item])], raw(d)
            d.apply_edits(edit, 'x', id=step)
            d.revert()
            d = get()
            same(f'{kind}, reverted: the edit is gone', start, raw(d))
            answer = d.apply_edits(edit, 'x', id=step)
            ok('  the same request again: made', answer.status == OK and answer.changed, status(answer.status))
            item = d.get_items_by_id([item.id])[0]
            ok('  it is there', item.value_field.text.value == 'ONCE', item.value_field.text.value)


def made_before(project):
    """An edit finds what one before it in the same request made, and a copy that is updated keeps its own ids"""
    for kind in 'board', 'schematic':
        with Headless(project, kind, malloc=True) as h:
            d = h.kicad.get_board() if kind == 'board' else h.kicad.get_schematic()
            away = 50 * MM

            def copies():
                """[(a name, a new item, the same with a change)]"""
                if kind == 'board':
                    sources = d.get_tracks()[0], d.get_footprints()[0]
                else:
                    line, text = SchematicLine(), SchematicText()
                    line.start, line.end = Vector2.from_xy(2540000, 2540000), Vector2.from_xy(25400000, 2540000)
                    text.value, text.position = 'hello', Vector2.from_xy(2540000, 5080000)
                    sources = line, text, d.get_symbols()[0], next(i for i in d.get_items() if isinstance(i, SheetSymbol))
                for source in sources:
                    item, changed = type(source)(), type(source)()
                    item.proto.CopyFrom(source.proto)
                    item.proto.id.CopyFrom(new_id())
                    if isinstance(item, FootprintInstance):
                        item = shifted(item, away)
                    elif isinstance(item, SheetSymbol):
                        item.proto.filename_field.text.text = f'{item.id.value}.kicad_sch'
                        by = Vector2.from_xy(0, 127000000)
                        item.position += by
                        for pin in item.pins:
                            pin.position += by
                    elif isinstance(item, SchematicSymbolInstance):
                        item.reference = 'R999'
                    changed.proto.CopyFrom(item.proto)
                    if isinstance(item, FootprintInstance) or isinstance(item, SchematicSymbolInstance):
                        changed.value_field.text.value = 'LATER'
                    elif isinstance(item, SheetSymbol):
                        changed.proto.name_field.text.text = 'later'
                    elif isinstance(item, SchematicText):
                        changed.value = 'later'
                    elif isinstance(item, SchematicLine):
                        changed.end = Vector2.from_xy(50800000, 2540000)
                    else:
                        changed.width = item.width * 2
                    yield type(item).__name__, item, changed

            if kind == 'schematic':
                d = d.for_sheet(next(iter(d.iter_sheets())))
            twice = lambda: {i for i, n in collections.Counter(
                p.id.value for i in (d.get_footprints() if kind == 'board' else [x for x in d.get_items() if isinstance(x, SheetSymbol)])
                for p in (i.definition.pads if kind == 'board' else i.pins)).items() if n > 1}
            shared = twice()
            for name, item, changed in copies():
                start = raw(d)
                answer = d.apply_edits([d.create_command([item]), d.update_command([changed]), bad(d)], 'x')
                ok(f'{name}: made and updated, then a bad edit', answer.status == FAILED and answer.failed_edit == 2, f'{status(answer.status)} {answer.message}')
                same('  nothing changed', start, raw(d))
                answer = d.apply_edits([d.create_command([item]), d.remove_command([item.id])], 'x')
                ok(f'{name}: made and deleted', answer.status == OK, f'{status(answer.status)} {answer.message}')
                same('  nothing changed', start, raw(d))
                then = d.flip_command([item.id]) if kind == 'board' else d.move_command([item], Vector2.from_xy(0, 2540000), allow_net_changes=True)
                if name != 'Track':  # can't be flipped alone
                    answer = d.apply_edits([d.create_command([item]), then, bad(d)], 'x')
                    ok(f'{name}: made and flipped or moved', answer.failed_edit == 2, f'{status(answer.status)} {answer.message}')
                answer = d.apply_edits([d.create_command([item]), d.update_command([changed])], 'x')
                there = d.get_items_by_id([item.id])
                ok(f'{name}: made and updated', answer.status == OK and len(there) == 1, f'{status(answer.status)} {answer.message}')
                ok('  it is as it was updated', [str(f(there[0])) for f in (lambda i: getattr(i, 'width', 0), lambda i: getattr(i, 'end', 0), lambda i: getattr(i, 'value', 0))] ==
                   [str(f(changed)) for f in (lambda i: getattr(i, 'width', 0), lambda i: getattr(i, 'end', 0), lambda i: getattr(i, 'value', 0))])
                ok('  no pad or pin has the id of another', twice() == shared, twice() - shared)


def inner_sheet(project):
    """A new sheet on a file in use that has a sheet of its own. Refused: no sheet has changed, nor has a file after the next save"""
    def touch(s):
        line = SchematicLine()
        line.start, line.end = Vector2.from_xy(0, 0), Vector2.from_xy(2540000, 0)
        for path in s.iter_sheets():
            sheet = s.for_sheet(path)
            sheet.remove_items(sheet.create_items(line))
        s.save()

    with Headless(project, 'schematic', malloc=True) as h:
        s = h.kicad.get_schematic()
        used = s.for_sheet(list(s.iter_sheets())[1])
        inner = new_sheet('inner', 'inner.kicad_sch', 300, 400)
        inner.proto.id.CopyFrom(new_id())
        ok('a sheet with a sheet of its own', used.apply_edits([used.create_command([inner])], 'x').status == OK)
        touch(s)
        s.revert()
        s = h.kicad.get_schematic()
        touch(s)
        files, start = h.sheets(), raw(s)
        root = s.for_sheet(next(iter(s.iter_sheets())))
        sheet = new_sheet('again', next(f for f in files if f not in ('inner.kicad_sch', os.path.basename(h.schematic))), 300, 400)
        sheet.proto.id.CopyFrom(new_id())
        for _ in range(2):
            answer = root.apply_edits([root.create_command([sheet]), bad(root)], 'x')
            ok('its file used once more, then a bad edit', answer.status == FAILED and answer.failed_edit == 1, f'{status(answer.status)} {answer.message}')
            same('  no sheet has changed', start, raw(s))
        delete = used.remove_command([next(i for i in used.get_items() if isinstance(i, SheetSymbol)).id, used.get_symbols()[0].id])
        answer = root.apply_edits([delete, root.create_command([sheet]), bad(root)], 'x')
        ok('the same after a sheet and a symbol in that file were deleted', answer.status == FAILED and answer.failed_edit == 2, f'{status(answer.status)} {answer.message}')
        same('  no sheet has changed', start, raw(s))
        touch(s)
        same('  nor has a file after the next save', files, h.sheets())
        answer = root.apply_edits([root.create_command([sheet])], 'x')
        ok('without the bad edit: made', answer.status == OK and len(list(s.iter_sheets())) == 5, f'{status(answer.status)} {answer.message}')


def sheets_in_one(project):
    """A sheet that one edit makes or deletes, and later ones of the same request that are about something in it"""
    def inside(root_path, sheet):
        path = type(root_path.path.proto)()
        path.CopyFrom(root_path.path.proto)
        path.path.add().CopyFrom(sheet.id)
        return s.for_sheet(type(root_path.path)(path))

    def opened():
        nonlocal s, paths, root
        s = h.kicad.get_schematic()
        paths = list(s.iter_sheets())
        root = s.for_sheet(paths[0])

    s = paths = root = None
    for what in ('a wire', 1), ('symbols and a wire between them', 2), ('a wire, moved', 1), ('a wire, deleted', 0):
        for in_use in False, True:
            with Headless(project, 'schematic', malloc=True) as h:
                opened()
                s.save()
                used = next(f for f in h.sheets() if f != os.path.basename(h.schematic))
                sheet = new_sheet('again', used if in_use else 'fresh.kicad_sch', 300, 400)
                sheet.proto.id.CopyFrom(new_id())
                create, below, start = root.create_command([sheet]), inside(paths[0], sheet), raw(s)
                line, symbols = SchematicLine(), []
                line.proto.id.CopyFrom(new_id())
                line.start, line.end = Vector2.from_xy(0, 0), Vector2.from_xy(2540000, 0)
                source = next(p for p in root.get_symbols() if len(p.definition.pins) == 2 and not p.reference.startswith('#'))
                for n in 1, 2:
                    symbols.append(SchematicSymbolInstance())
                    symbols[-1].proto.CopyFrom(source.proto)
                    symbols[-1].proto.id.CopyFrom(new_id())
                    symbols[-1].proto.ClearField('path')
                    symbols[-1].reference = f'R90{n}'
                    symbols[-1].position += Vector2.from_xy(508000000, 25400000 * n)
                name, count = what
                edits = {'a wire': [below.create_command([line])],
                         'symbols and a wire between them': [below.create_command(symbols),
                                                             below.connect_command([tuple((p, p.definition.pins[0].number) for p in symbols)])],
                         'a wire, moved': [below.create_command([line]), below.move_command([line], Vector2.from_xy(0, 2540000), allow_net_changes=True)],
                         'a wire, deleted': [below.create_command([line]), below.remove_command([line.id])]}[name]
                name = f'{"a sheet on a file in use" if in_use else "a new sheet"} and in it {name}'
                answer = root.apply_edits([create, *edits, bad(root)], 'x')
                ok(f'{name}, then a bad edit', answer.status == FAILED and answer.failed_edit == len(edits) + 1, f'{answer.failed_edit} {answer.message}')
                same('  nothing changed', start, raw(s))
                answer = root.apply_edits([create, *edits], 'x')
                ok(f'{name}: made', answer.status == OK, f'{answer.failed_edit} {answer.message}')
                ids = {line.id.value, *(p.id.value for p in symbols)}
                there = lambda: sum(i.id.value in ids for i in inside(paths[0], sheet).get_items() if hasattr(i, 'id'))
                ok('  it is there', there() == count, there())
                s.save()
                s.revert()
                opened()
                ok('  also when saved and opened again', there() == count, there())

    with Headless(project, 'schematic', malloc=True) as h:
        opened()
        s.save()
        start, used = raw(s), next(f for f in h.sheets() if f != os.path.basename(h.schematic))
        for how in 'one request', 'a commit':
            sheet = new_sheet('again', used, 300, 400)
            sheet.proto.id.CopyFrom(new_id())
            create, delete = root.create_command([sheet]), root.remove_command([sheet.id])
            if how == 'one request':
                answer = root.apply_edits([create, delete], 'x')
                ok('a sheet on a file in use, made and deleted in one request', answer.status == OK, answer.message)
            else:
                commit = root.begin_commit()
                root.create_items(sheet)
                root.remove_items(sheet)
                root.push_commit(commit, 'x')
            same(f'  {how}: nothing of it is left', start, raw(s))

        gone, under = paths[1].path.path[-1], s.for_sheet(paths[1])
        first, second = [p for p in under.get_symbols() if len(p.definition.pins) >= 2][:2]
        first.value_field.text.value = 'ZZ'
        line = SchematicLine()
        line.proto.id.CopyFrom(new_id())
        line.start, line.end = Vector2.from_xy(0, 0), Vector2.from_xy(2540000, 0)
        for name, edit in {'a wire made': under.create_command([line]), 'a symbol changed': under.update_command([first]),
                           'deleted': under.remove_command([first.id]), 'moved': under.move_command([second], Vector2.from_xy(2540000, 0), allow_net_changes=True),
                           'joined': under.connect_command([tuple((p, p.definition.pins[0].number) for p in (first, second))]),
                           'its fields placed': under.autoplace_command([second])}.items():
            answer = root.apply_edits([root.remove_command([gone]), edit], 'x')
            ok(f'a sheet deleted, then in it {name}: refused with the reason', answer.status == FAILED and answer.failed_edit == 1 and 'sheet' in answer.message, answer.message)
            same('  nothing changed', start, raw(s))


def id_again(project):
    """Deleted and made again with the same id, in one request and in a commit"""
    for kind in 'board', 'schematic':
        with Headless(project, kind, malloc=True) as h:
            whole = h.kicad.get_board() if kind == 'board' else h.kicad.get_schematic()
            whole.save()
            d = whole if kind == 'board' else whole.for_sheet(next(iter(whole.iter_sheets())))
            if kind == 'schematic':  # not saved yet: it must not be lost with the sheet
                below = whole.for_sheet(list(whole.iter_sheets())[1])
                text = SchematicText()
                text.value, text.position = 'not saved', Vector2.from_xy(2540000, 5080000)
                below.create_items(text)
            items = [d.get_tracks()[0], d.get_footprints()[0]] if kind == 'board' else [d.get_lines()[0], d.get_symbols()[0], next(i for i in d.get_items() if isinstance(i, SheetSymbol))]
            for item in items:
                name, start, was = type(item).__name__, raw(whole), contents(whole)
                delete, create = d.remove_command([item.id]), d.create_command([item])
                for more in [], [d.update_command([item])], [d.remove_command([item.id])], [d.remove_command([item.id]), create]:
                    answer = d.apply_edits([delete, create, *more, bad(d)], 'x')
                    ok(f'{name}, {len(more)} more edits of it, then a bad one', answer.status == FAILED and answer.failed_edit == 2 + len(more), f'{answer.failed_edit} {answer.message}')
                    same('  nothing changed', start, raw(whole))
                answer = d.apply_edits([delete, create], 'x')
                ok(f'{name}: made again', answer.status == OK and len(d.get_items_by_id([item.id])) == 1, answer.message)
                if isinstance(item, SheetSymbol):
                    ok('  what was not saved is still in it', b'"not saved"' in raw(whole))
                note('the document is ' + ('as it was' if contents(whole) == was else 'another: ids of pads and pins are new'))
                commit = d.begin_commit()
                d.remove_items(item)
                ok('  in a commit, too', len(d.create_items(item)) == 1)
                d.push_commit(commit, 'x')
                ok('  it is there once', len(d.get_items_by_id([item.id])) == 1)
                d.apply_edits([d.update_command(d.get_items_by_id([item.id]))], 'x')


def laid(board):
    """The tracks, arcs and vias as they are, but without their ids and the board's"""
    out = []
    for item in [*board.get_tracks(), *board.get_vias()]:
        copy = type(item.proto)()
        copy.CopyFrom(item.proto)
        copy.ClearField('id')
        copy.ClearField('parent')
        out.append(str(copy))
    return sorted(out)


def tuned(board):
    """{id: the tuning pattern}"""
    get = commands.GetItems(types=[KiCadObjectType.KOT_PCB_GENERATOR])
    get.header.document.CopyFrom(board._doc)
    found = {}
    for item in board.client.send(get, commands.GetItemsResponse).items:
        pattern = bt.TuningPattern()
        if item.Unpack(pattern):
            found[pattern.id.value] = pattern
    return found


def many_patterns(project):
    """All tuning patterns of a board, changed in one request: each is laid as if they came one after another. (On a demo that has
    some, unless a project is named: with the hundreds of others it takes minutes)"""
    with Headless(f'{DEMOS}/cm5_minima/CM5_MINIMA_3.kicad_pro' if project == PIC else project, 'board', malloc=True) as h:
        h.kicad = KiCad(socket_path=f'ipc://{h.scratch}/api.sock', timeout_ms=900000)
        results, refused_ = [], set()
        for together in False, True:
            b = h.kicad.get_board()
            start, commands_, ids = raw(b), [], [i for i in tuned(b) if i not in refused_]
            for pattern in map(tuned(b).get, ids):
                pattern.settings.min_spacing.value_nm += 20000
                command = commands.UpdateItems()
                command.header.document.CopyFrom(b._doc)
                command.items.add().Pack(pattern)
                commands_.append(command)
            if together:
                answer = b.apply_edits([*commands_, bad(b)], 'x')
                ok('then an edit that fails', answer.status == FAILED and answer.failed_edit == len(commands_), f'{status(answer.status)} {answer.failed_edit} {answer.message}')
                same('  nothing changed', start, raw(b))
            answers = [b.apply_edits(edits, 'x') for edits in ([commands_] if together else [[c] for c in commands_])]
            if not together:
                refused_ = {i for i, a in zip(ids, answers) if a.status != OK}
                answers = [a for a in answers if a.status == OK]
                note(f'{len(refused_)} are refused alone, too, and left out')
            ok(f'{len(commands_)} patterns, {"in one request" if together else "one at a time"}', len(commands_) > 10 and all(a.status == OK for a in answers),
               {a.message for a in answers})
            results.append((laid(b), {i: (p.state.status, p.state.tuning_value, len(p.members)) for i, p in tuned(b).items()}))
            b.revert()
        ok('  the same tracks', results[0][0] == results[1][0], f'{len(results[0][0])} {len(results[1][0])} {len(set(results[0][0]) ^ set(results[1][0]))}')
        ok('  tuned to the same', results[0][1] == results[1][1], [(a, results[1][1].get(i)) for i, a in results[0][1].items() if a != results[1][1].get(i)][:3])


def patterns(project):
    """A tuning pattern is laid on what the board will have: also what the same request adds and deletes; refused where no track is"""
    def prepare(h):
        shutil.copy(f'{REPO}/kicad/qa/data/pcbnew/tuning_generators_load_save.kicad_pcb', h.board)
        convert(h.board)

    with Headless(project, 'board', malloc=True, prepare=prepare) as h:
        b = h.kicad.get_board()
        old = GeneratorChanges(b, bt.TuningPattern).read()

        def request(kind, *patterns_):
            command = kind()
            command.header.document.CopyFrom(b._doc)
            for pattern in patterns_:
                command.items.add().Pack(pattern)
            return command

        def lane(n):
            """(a track, a pattern on it)"""
            y = old.origin.y_nm + (60 + 20 * n) * MM
            track, pattern = Track(), bt.TuningPattern()
            track.proto.id.CopyFrom(new_id())
            net = Net()
            net.name = f'LANE{n}'
            track.layer, track.width, track.net = bt.BL_F_Cu, 200000, net
            track.start, track.end = Vector2.from_xy(old.origin.x_nm - 5 * MM, y), Vector2.from_xy(old.end.x_nm + 25 * MM, y)
            pattern.CopyFrom(old)
            pattern.id.CopyFrom(new_id())
            pattern.ClearField('members')
            pattern.ClearField('state')
            pattern.origin.y_nm = pattern.end.y_nm = y
            pattern.end.x_nm += 10 * MM
            return track, pattern

        def thick(track):
            other = Track(track.proto)
            other.proto.id.CopyFrom(new_id())
            other.width = track.width * 3 // 2
            return other

        (one, on_one), (two, on_two) = lane(0), lane(1)
        start, first = raw(b), laid(b)
        further, wider = bt.TuningPattern(), bt.TuningPattern()  # another on the first track, behind the first; the first with a change
        further.CopyFrom(on_one)
        further.id.CopyFrom(new_id())
        further.origin.x_nm, further.end.x_nm = on_one.end.x_nm + 3 * MM, on_one.end.x_nm + 13 * MM
        wider.CopyFrom(on_one)
        wider.settings.min_spacing.value_nm += 100000
        make, change = (lambda *p: request(commands.CreateItems, *p)), (lambda *p: request(commands.UpdateItems, *p))
        tracks = b.create_command([one, two])
        via = Via()  # the length goes through the board there
        via.proto.id.CopyFrom(new_id())
        via.position, via.net = one.end, one.net
        behind = Track(one.proto)
        behind.proto.id.CopyFrom(new_id())
        behind.layer, behind.start, behind.end = bt.BL_B_Cu, one.end, Vector2.from_xy(one.end.x, one.end.y + 5 * MM)
        below = Track(two.proto)
        below.proto.id.CopyFrom(new_id())
        below.layer, below.start, below.end = bt.BL_B_Cu, Vector2.from_xy(on_one.origin.x_nm, on_one.origin.y_nm - 5 * MM), Vector2.from_xy(on_one.end.x_nm, on_one.origin.y_nm + 5 * MM)
        for name, edits in {'on a track of the same request': [tracks, make(on_one)],
                            'two on two tracks': [tracks, make(on_one, on_two)],
                            'two on one track': [tracks, make(on_one), make(further)],
                            'one, then a change of it': [tracks, make(on_one), change(wider)],
                            'two on one track, then a change of the first': [tracks, make(on_one), make(further), change(wider)],
                            'on a track that goes on through a via': [b.create_command([one, via, behind]), make(on_one)],
                            'with a track across it on the other side': [tracks, b.create_command([below]), make(on_one)],
                            'on a track that is replaced by a wider one': [tracks, b.remove_command([one.id]), b.create_command([thick(one)]), make(on_one)]}.items():
            results = []
            for steps in [[e] for e in edits], [edits]:
                answers = [b.apply_edits(step, 'x', allow_new_nets=True) for step in steps]
                ok(f'{name}, {"in one request" if len(steps) == 1 else "one request each"}', all(a.status == OK for a in answers), [a.message for a in answers])
                results.append((laid(b), sorted((p.origin.x_nm, p.origin.y_nm, p.state.status, p.state.tuning_value, len(p.members)) for p in tuned(b).values())))
                note(str([p[2:] for p in results[-1][1]]))
                b.revert()
                b = h.kicad.get_board()
            ok('  the same', results[0] == results[1], f'{len(set(results[0][0]) ^ set(results[1][0]))} tracks differ, {results[0][1]} {results[1][1]}')
            answer = b.apply_edits([*edits, bad(b)], 'x', allow_new_nets=True)
            ok('  with a bad edit at the end', answer.status == FAILED and answer.failed_edit == len(edits), answer.message)
            same('  nothing changed', start, raw(b))
        answer = b.apply_edits([tracks, make(on_one), b.remove_command([on_one.id])], 'x', allow_new_nets=True)
        ok('made and deleted: a straight track is there', answer.status == OK and len(laid(b)) == len(first) + 2 and len(tuned(b)) == 1, f'{answer.message} {len(laid(b)) - len(first)}')
        b.revert()
        b = h.kicad.get_board()
        slower = bt.TuningPattern()
        slower.CopyFrom(old)
        slower.settings.min_spacing.value_nm += 100000
        answer = b.apply_edits([change(slower), b.remove_command([old.id])], 'x')
        ok('one that is there, changed and deleted: refused with the reason', answer.status == FAILED and answer.failed_edit == 1 and 'changed it' in answer.message, answer.message)
        same('  nothing changed', start, raw(b))
        answer = b.apply_edits([request(commands.CreateItems, on_one)], 'x')
        ok('where no track is: refused', answer.status == FAILED, f'{status(answer.status)} {answer.message}')
        same('  nothing changed', start, raw(b))
        result = b.client.send(request(commands.CreateItems, on_one), commands.CreateItemsResponse).created_items[0].status
        ok('  alone, too', result.code != commands.ISC_OK, result)
        same('  nothing changed', start, raw(b))
        for what in 'moved off its track', 'made one for a pair, which its track is not in':
            other = bt.TuningPattern()
            other.CopyFrom(old)
            if 'pair' in what:
                other.mode = bt.TPM_DIFF_PAIR
            else:
                other.origin.y_nm += 60 * MM
                other.end.y_nm += 60 * MM
            answer = b.apply_edits([request(commands.UpdateItems, other)], 'x')
            ok(f'one that is there, {what}: refused', answer.status == FAILED, f'{status(answer.status)} {answer.message}')
            same('  nothing changed', start, raw(b))
            result = b.client.send(request(commands.UpdateItems, other), commands.UpdateItemsResponse).updated_items[0].status
            ok('  alone, too', result.code != commands.ISC_OK, result)
            same('  nothing changed', start, raw(b))
        ok('the tracks alone', b.apply_edits([b.create_command([one, two])], 'x', allow_new_nets=True).status == OK)
        answer = b.apply_edits([request(commands.CreateItems, on_one, on_two)], 'x')
        ok('then two patterns in one request', answer.status == OK, answer.message)
        for made in commands.CreateItemsResponse.FromString(answer.responses[0].value).created_items if answer.responses else ():
            pattern = bt.TuningPattern()
            made.item.Unpack(pattern)
            ok('  it has its meanders', len(pattern.members) > 10, len(pattern.members))


def same_ids(project):
    """Some files have several items with one id: none of them counts as changed, unless it is"""
    def one_id(h):
        text = open(h.board).read()
        ids = re.findall(r'\n\t\(segment\n.*?\(uuid "([^"]+)"\)', text, re.S)[:2]
        write(h.board, text.replace(ids[1], ids[0]).encode())

    # A schematic with two such wires gives one of them a new id when it is opened
    with Headless(project, 'board', prepare=one_id) as h:
        b = h.kicad.get_board()
        found = b.get_tracks()
        ids = collections.Counter(i.id.value for i in found)
        pair = [i for i in found if ids[i.id.value] > 1]
        answer = b.apply_edits([], 'x', [b.as_read(pair)])
        ok('two tracks with one id, as read', len(pair) == 2 and answer.status == OK, f'{len(pair)} {told(answer)}')
        other = pair[0]
        other.start = Vector2.from_xy(other.start.x + 2540000, other.start.y)
        answer = b.apply_edits([], 'x', as_read([(b, [pack_any(pair[1].proto)]), (b, [pack_any(other.proto)])]))
        ok('  one that is like neither: refused', answer.status == CHANGED and [c.as_read for c in answer.changed_items] == [1], told(answer))


def nets(project):
    """A net the board doesn't have is refused by name, or made if that is wanted; and gone again if a later edit fails"""
    with Headless(project, 'board') as h:
        b = h.kicad.get_board()
        start, had = raw(b), {n.name for n in b.get_nets()}
        track, net = b.get_tracks()[0], Net()
        net.name = 'BRAND/NEW'
        track.net = net
        edit = b.update_command([track])
        answer = b.apply_edits([edit], 'x')
        ok('an unknown net: refused by name', answer.status == NO_NET and list(answer.unknown_nets) == ['BRAND/NEW'], f'{status(answer.status)} {answer.message}')
        same('  nothing changed', start, raw(b))
        ok('  the net is not there', {n.name for n in b.get_nets()} == had)
        answer = b.apply_edits([edit, bad(b)], 'x', allow_new_nets=True)
        ok('allowed, but a later edit fails: the net is not there', answer.status == FAILED and {n.name for n in b.get_nets()} == had)
        same('  nothing changed', start, raw(b))
        answer = b.apply_edits([edit], 'x', allow_new_nets=True)
        ok('allowed: made', answer.status == OK and {n.name for n in b.get_nets()} - had == {'BRAND/NEW'}, answer.message)
        footprint = b.get_footprints()[0]
        footprint.definition.pads[0].net = net
        net.name = 'NEWER'
        footprint.definition.pads[0].net = net
        answer = b.apply_edits([b.update_command([footprint])], 'x')
        ok('a pad of a footprint with an unknown net: refused', answer.status == NO_NET, f'{status(answer.status)} {answer.message}')
        b.revert()
        b = h.kicad.get_board()
        track = b.get_tracks()[0]
        net.name, was, track.net = 'LEFT', track.net, net
        b.apply_edits([b.update_command([track])], 'x', allow_new_nets=True)
        track.net = was
        b.apply_edits([b.update_command([track])], 'x')
        ok('a net that nothing is on any more is still there', 'LEFT' in {n.name for n in b.get_nets()})
        track.net = net
        start = raw(b)
        answer = b.apply_edits([b.update_command([track])], 'x')
        ok('  it counts as unknown', answer.status == NO_NET and list(answer.unknown_nets) == ['LEFT'], f'{status(answer.status)} {answer.message}')
        answer = b.apply_edits([b.update_command([track]), bad(b)], 'x', allow_new_nets=True)
        ok('  allowed, but a later edit fails: it is still there, as before', answer.status == FAILED and 'LEFT' in {n.name for n in b.get_nets()})
        same('  nothing changed', start, raw(b))


def revision(project):
    """`unchanged_since`: any change of the board refuses, wherever it is; reading and saving is none"""
    with Headless(project, 'board') as h:
        b = h.kicad.get_board()
        tracks, project_ = b.get_tracks(), b.get_project()
        edit = lambda: [b.update_command([shifted(b.get_footprints()[0])])]
        since = b.revision()
        items_of(b, 'board'), raw(b), b.get_nets(), project_.get_net_classes(), b.get_design_rules(), b.get_custom_design_rules()
        ok('reading changes nothing', since and b.revision() == since)

        def wider(of):
            of.clearance = (of.clearance or 0) + 10000
            return of

        def another():
            track = Track(tracks[0].proto)
            track.proto.id.value = str(uuid.uuid4())
            b.create_items(track)

        def rules():
            found = b.get_design_rules().rules
            found.constraints.min_clearance += 10000
            b.set_design_rules(found)

        for name, change in (('a new track', another),
                             ('a changed one', lambda: b.update_items(tracks[0])),
                             ('one deleted', lambda: b.remove_items([tracks[-1]])),
                             ('the clearance of a net class', lambda: project_.set_net_classes([wider(c) for c in project_.get_net_classes()])),
                             ('the design rules', rules),
                             ('the custom rules', lambda: b.set_custom_design_rules([])),
                             ('a commit that is dropped', lambda: (k := b.begin_commit(), b.update_items(tracks[0]), b.drop_commit(k)))):
            since, edits = b.revision(), edit()
            change()
            start = raw(b)
            answer = b.apply_edits(edits, 'x', unchanged_since=since)
            ok(f'{name}: refused', answer.status == commands.AES_DOCUMENT_CHANGED, f'{status(answer.status)} {answer.message}')
            same('  nothing changed', start, raw(b))
        answer = b.apply_edits(edit(), 'x', unchanged_since=b.revision())
        ok('since then nothing: made', answer.status == OK and answer.changed, f'{status(answer.status)} {answer.message}')
        b.save()
        since = b.revision()
        b.revert()
        b = h.kicad.get_board()
        answer = b.apply_edits(edit(), 'x', unchanged_since=since)
        ok('opened again: refused', answer.status == commands.AES_DOCUMENT_CHANGED, f'{status(answer.status)} {answer.message}')
    with Headless(project, 'schematic') as h:
        s = h.kicad.get_schematic()
        refused('schematic: not there', lambda: s.apply_edits([], 'x', unchanged_since='x'))
        refused('and without a window no list of what others changed', s.get_changes_since)


def loads(project):
    """The same file opened twice, saved, and opened again: nothing that was read counts as changed"""
    for kind in 'board', 'schematic':
        if not os.path.exists(project.removesuffix('pro') + kind_suffix(kind)):
            continue
        with Headless(project, kind, prepare=lambda h: open(h.board, 'a').close()) as h:  # Headless asks for the size of the board
            compare_loads(h, kind)


def kind_suffix(kind):
    return {'board': 'pcb', 'schematic': 'sch'}[kind]


def compare_loads(h, kind):
    get = h.kicad.get_board if kind == 'board' else h.kicad.get_schematic
    d = get()
    was = items_of(d, kind)
    name = os.path.basename(h.project).removesuffix('.kicad_pro')
    for _, items in was:  # some files have pads of a footprint with one ID in common: KiCad finds the first of them only
        ids = [getattr(getattr(unpack_any(i), 'id', None), 'value', '') for i in items]
        shared = {i for i, n in collections.Counter(ids).items() if n > 1 and i}
        items[:] = [item for item, i in zip(items, ids) if i and i not in shared]  # fields have none
        if shared:
            note(f'{name}, {kind}: {len(shared)} IDs are shared, left out')

    def check(what):
        answer = d.apply_edits([], 'x', as_read(was))
        ok(f'{name}, {kind}, {sum(len(i) for _, i in was)} items: {what}', answer.status == OK, f'{len(answer.changed_items)}: {told(answer)}')

    check('as read')
    d.revert()
    d = get()
    check('opened again')
    # An edit, or a save would leave the file alone. It is taken back in the text, not in what is compared
    if kind == 'board':
        text = BoardText()
        text.value, text.layer = 'x', bt.BL_F_SilkS
        d.remove_items(d.create_items(text))
        d.refill_zones()
    else:
        line = SchematicLine()
        line.start, line.end = Vector2.from_xy(0, 0), Vector2.from_xy(2540000, 0)
        root = d.for_sheet(next(iter(d.iter_sheets())))
        root.remove_items(root.create_items(line))
    d.save()
    check('saved')
    d.revert()
    d = get()
    check('saved and opened again')


def everything(project):
    """The same with one board and one schematic that have every kind of item"""
    from everything import KINDS, SUBSHEET, make
    for kind in 'board', 'schematic':
        def prepare(h):
            write(getattr(h, kind), make(kind)[0].encode())
            for f in glob.glob(f'{os.path.dirname(KINDS[kind][0])}/{SUBSHEET}'):
                shutil.copy(f, h.dir)
            convert(getattr(h, kind))

        with Headless(project, kind, prepare=prepare) as h:
            compare_loads(h, kind)


def malformed(project):
    """A keepout that the router can't handle: a client gets the reason, nobody a dialog, and nothing is done"""
    def prepare(h):
        shutil.copy(f'{REPO}/kicad/qa/data/pcbnew/tuning_generators_load_save.kicad_pcb', h.board)
        convert(h.board)

    with Headless(project, 'board', malloc=True, prepare=prepare) as h:
        b = h.kicad.get_board()
        changes = GeneratorChanges(b, bt.TuningPattern)
        zone, outline = Zone(), PolyLine()
        for x, y in (300, 100), (305, 100), (310, 100):  # without an area: one that crosses itself is fine
            outline.append(PolyLineNode.from_xy(x * MM, y * MM))
        zone.proto.type = bt.ZT_RULE_AREA
        zone.outline = PolygonWithHoles()
        zone.outline.outline = outline
        zone.proto.rule_area_settings.keepout_tracks = True
        zone.layers = [bt.BL_F_Cu]
        b.create_items(zone)
        start = raw(b)
        pattern = changes.read()
        pattern.settings.max_amplitude.value_nm = pattern.settings.max_amplitude.value_nm * 3 // 4
        update = commands.UpdateItems()
        update.header.document.CopyFrom(b._doc)
        update.items.add().Pack(pattern)
        answer = b.apply_edits([update], 'x')
        ok('ApplyEdits: refused with the reason', answer.status == FAILED and 'malformed' in answer.message, f'{status(answer.status)} {answer.message}')
        note(answer.message.replace('\n', ' '))
        same('  nothing changed', start, raw(b))
        result = b.client.send(update, commands.UpdateItemsResponse).updated_items[0].status
        ok('alone: refused with the reason, too', result.code != commands.ISC_OK and 'malformed' in result.error_message, result)
        same('  nothing changed', start, raw(b))


CHECKS = {f.__name__: f for f in (every_edit, schematic_edits, made_before, inner_sheet, stale, same_ids, again, nets, revision, loads,
                                      everything, malformed, patterns, many_patterns, sheets_in_one, id_again)}
PIC = f'{DEMOS}/pic_programmer/pic_programmer.kicad_pro'


def window_checks():
    import transactions_window
    return transactions_window.CHECKS


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('names', nargs='*')
    p.add_argument('--project')
    a = p.parse_args()
    if any(n.startswith('window') for n in a.names):
        CHECKS.update(window_checks())
    if a.names == ['windows']:
        a.names = window_checks()
    for name in a.names or CHECKS:
        projects = [a.project] if a.project else [PIC]
        if name == 'loads' and not a.project:
            projects = [f for f in sorted(glob.glob(f'{DEMOS}/**/*.kicad_pro', recursive=True)) if glob.glob(f[:-3] + '[ps]c[bh]')]
        for project in projects:
            print(f'== {name}, {os.path.basename(project)}', flush=True)
            started = time.time()
            part(CHECKS[name], os.path.abspath(project))
            note(f'{time.time() - started:.0f} s')
    from support import failed
    print(f'{len(failed)} failed' if failed else 'all passed')
    sys.exit(bool(failed))


if __name__ == '__main__':
    main()
