"""Edits made in one commit, that must leave no trace once dropped (headless.py) or undone (windows.py)."""
import re

from support import ApiError, ok, same  # first: it finds kipy

from kipy.board_types import Group, Track
from kipy.geometry import Vector2
from kipy.proto.board import board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2 as commands
from kipy.proto.common.types.enums_pb2 import KiCadObjectType
from kipy.schematic_types import Group as SheetGroup, SheetSymbol

MM = 1000000


def contents(document):
    """The open document as text, its items in a fixed order: undo puts some back at another place in the file"""
    return '\n'.join(sorted(re.split(r'\n(?=\t\()', re.sub(r'\n\)\s*$', '\n', document.get_as_string())))).encode()


def refused_update(document, *items):
    """UpdateItems with an item after the others that cannot be read: refused, and what the commit had stays"""
    from google.protobuf.any_pb2 import Any
    command = commands.UpdateItems()
    command.header.document.CopyFrom(document._doc)
    for item in items:
        packed = Any()
        packed.Pack(item.proto)
        command.items.append(packed)
    command.items.add(type_url=re.sub('[A-Za-z]+$', 'Group', command.items[0].type_url), value=b'\xff\xff\xff')
    try:
        document.client.send(command, commands.UpdateItemsResponse)
    except ApiError:
        return
    raise RuntimeError('not refused')


def shifted(item, dx=MM):
    item.position = Vector2.from_xy(item.position.x + dx, item.position.y)
    return item


class BoardChanges:
    """Two groups of two footprints each and one within another, and what can be done to them"""

    def __init__(self, board):
        self.b = b = board
        footprints = sorted((f for f in b.get_footprints() if f.definition.shapes), key=lambda f: f.id.value)
        self.ids = [f.id for f in footprints[:8]]
        start = Vector2.from_xy(footprints[0].position.x, footprints[0].position.y)
        track = Track()
        track.start, track.end, track.width, track.layer = start, Vector2.from_xy(start.x + MM, start.y), 200000, bt.BL_F_Cu
        self.track = b.create_items(track)[0].id
        for name, members in ('one', self.ids[:2]), ('two', self.ids[2:4]):
            b.create_items(self.new_group(name, members))
        inner = b.create_items(self.new_group('inner', self.ids[6:7]))[0].id
        b.create_items(self.new_group('outer', [self.ids[7], inner]))

    def new_group(self, name, members):
        group = Group()
        group.proto.name = name
        group.item_ids = members
        return group

    def footprint(self, i=0):
        return self.b.get_items_by_id(self.ids[i])[0]

    def group(self, name='one'):
        return next(g for g in self.b.get_groups() if g.name == name)

    def member(self):
        self.b.update_items(shifted(self.footprint()))

    def member_three_times(self):
        for _ in range(3):
            self.member()

    def rename_group(self):
        group = self.group()
        group.proto.name = 'renamed'
        self.b.update_items(group)

    def swap_members(self):
        group = self.group()
        group.item_ids = [self.ids[0], self.ids[2], self.ids[4]]
        self.b.update_items(group)

    def regroup(self, name, members):
        group = self.group(name)
        group.item_ids = members
        self.b.update_items(group)

    def members_to_the_inner_group(self):
        outer = self.group('outer')
        outer.proto.name = 'renamed'
        self.b.update_items(outer)
        self.regroup('inner', [self.ids[7]])

    def nesting_turned_round(self):
        outer, inner = self.group('outer'), self.group('inner')
        self.regroup('outer', [self.ids[7]])
        self.regroup('inner', [self.ids[6], outer.id])

    def nesting_turned_round_at_once(self):
        """In one request, and in the order that would have each contain the other for a moment"""
        outer, inner = self.group('outer'), self.group('inner')
        inner.item_ids = [self.ids[6], outer.id]
        outer.item_ids = [self.ids[7]]
        self.b.update_items([inner, outer])

    def delete_group_and_regroup_member(self):
        self.delete_group()
        self.regroup('two', self.ids[2:4] + self.ids[:1])

    def regroup_member_and_delete_group(self):
        self.regroup('two', self.ids[2:4] + self.ids[:1])
        self.delete_group()

    def group_anew(self):
        self.made = self.b.create_items(self.new_group('three', [self.ids[0], self.ids[2]]))[0].id

    def flip_group(self):
        self.b.flip_items([self.group()])

    def update_and_flip_group(self):
        self.b.update_items(self.group())
        self.flip_group()

    def update_members_and_flip_group(self):
        self.b.update_items([shifted(self.footprint(i)) for i in range(2)])
        self.flip_group()

    def group_anew_and_flip(self):
        self.group_anew()
        self.b.flip_items_by_id(self.made)

    def delete_group(self):
        self.b.remove_items([self.group()])

    def delete_group_and_members(self):
        self.b.remove_items([self.group(), self.footprint(0), self.footprint(1)])

    def swap_members_and_delete_group(self):
        group = self.group()
        self.swap_members()
        self.b.remove_items([group])

    def delete_group_and_update_member(self):
        self.delete_group()
        self.member()

    def field_then_footprint(self):
        field = self.b.get_items_by_id(self.footprint().reference_field.text.id)[0]
        field.text.value = 'ZZ9'
        self.b.update_items(field)
        self.member()

    def flip_then_update(self):
        self.b.flip_items([self.footprint(5)])
        self.b.update_items(shifted(self.footprint(5)))

    def flip_then_delete(self):
        self.b.flip_items([self.footprint(5)])
        self.b.remove_items([self.footprint(5)])

    def track_then_delete(self):
        track = self.b.get_items_by_id(self.track)[0]
        track.end = Vector2.from_xy(track.end.x + MM, track.end.y)
        self.b.update_items(track)
        self.b.remove_items([track])

    def field_shape_and_footprint_deleted(self):
        footprint = self.footprint(5)
        field = self.b.get_items_by_id(footprint.reference_field.text.id)[0]
        field.text.value = 'ZZ9'
        self.b.update_items(field)
        self.b.remove_items([footprint.definition.shapes[0], footprint])

    def shape_deleted_then_update(self):
        shape = self.footprint(5).definition.shapes[0]
        self.b.remove_items([shape])
        self.b.update_items(shifted(self.footprint(5)))

    def edit_field(self, i):
        field = self.b.get_items_by_id(self.footprint(i).reference_field.text.id)[0]
        field.text.value = 'ZZ9'
        self.b.update_items(field)

    def edit_field_5(self):
        self.edit_field(5)

    def shape_deleted_then_field(self):
        self.b.remove_items([self.footprint(5).definition.shapes[0]])
        self.edit_field(5)

    def shape_deleted_twice(self):
        for _ in range(2):
            self.b.remove_items([self.footprint(5).definition.shapes[0]])

    def pad_deleted(self):
        self.b.remove_items([self.footprint(5).definition.pads[0]])

    def field_then_shape_deleted(self):
        self.edit_field(5)
        self.b.remove_items([self.footprint(5).definition.shapes[0]])

    def update_then_shape_deleted(self):
        self.b.update_items(shifted(self.footprint(5)))
        self.b.remove_items([self.footprint(5).definition.shapes[0]])

    def member_deleted_and_group_flipped(self):
        self.b.remove_items([self.footprint(0)])
        self.flip_group()

    def field_then_refused_request(self):
        self.edit_field(5)
        refused_update(self.b, shifted(self.footprint(5)))

    def member_then_refused_request(self):
        self.edit_field(0)
        refused_update(self.b, shifted(self.footprint(0)), shifted(self.footprint(1)))

    def shape_made_in_footprint(self):
        footprint = self.footprint(5)
        shape = footprint.definition.shapes[0]
        shape.proto.ClearField('id')
        create_in(self.b, shape, footprint.id)

    ALL = (member, member_three_times, rename_group, swap_members, group_anew, flip_group, update_and_flip_group,
           update_members_and_flip_group, group_anew_and_flip, delete_group, delete_group_and_members,
           swap_members_and_delete_group, delete_group_and_update_member, field_then_footprint, flip_then_update,
           flip_then_delete, track_then_delete, field_shape_and_footprint_deleted, shape_deleted_then_update,
           shape_made_in_footprint, members_to_the_inner_group, delete_group_and_regroup_member,
           regroup_member_and_delete_group, shape_deleted_then_field, field_then_shape_deleted, shape_deleted_twice,
           pad_deleted, update_then_shape_deleted, member_deleted_and_group_flipped, field_then_refused_request,
           member_then_refused_request, nesting_turned_round, nesting_turned_round_at_once)


def create_in(document, item, container):
    """CreateItems into a footprint, which the bindings have no argument for"""
    from google.protobuf.any_pb2 import Any
    command = commands.CreateItems()
    command.header.document.CopyFrom(document._doc)
    command.container.CopyFrom(container)
    packed = Any()
    packed.Pack(item.proto)
    command.items.append(packed)
    result = document.client.send(command, commands.CreateItemsResponse).created_items[0]
    if result.status.code != commands.ISC_OK:
        raise RuntimeError(result.status.error_message)


class GeneratorChanges:
    """What can be done to the one generator of a board. `kind`: bt.TuningPattern, bt.ViaStitchArea"""

    def __init__(self, board, kind):
        self.b, self.kind = board, kind

    def read(self):
        get, found = commands.GetItems(), self.kind()
        get.header.document.CopyFrom(self.b._doc)
        get.types.append(KiCadObjectType.KOT_PCB_GENERATOR)
        self.b.client.send(get, commands.GetItemsResponse).items[0].Unpack(found)
        return found

    def update(self):
        now = self.read()
        size = now.pitch if self.kind is bt.ViaStitchArea else now.settings.max_amplitude
        size.value_nm = size.value_nm * 3 // 4
        command = commands.UpdateItems()
        command.header.document.CopyFrom(self.b._doc)
        command.items.add().Pack(now)
        status = self.b.client.send(command, commands.UpdateItemsResponse).updated_items[0].status
        if status.code != commands.ISC_OK:
            raise ApiError(status.error_message)

    def delete(self):
        self.b.remove_items_by_id(self.read().id)

    def updated_twice(self):
        self.update()
        self.update()

    def updated_then_deleted(self):
        self.update()
        self.delete()

    ALL = update, delete, updated_twice, updated_then_deleted


def new_sheet(name, file, x, y=450):
    """A sheet symbol at x, y in mm"""
    sheet = SheetSymbol()
    for field, label, text in (sheet.proto.name_field, 'Sheetname', name), (sheet.proto.filename_field, 'Sheetfile', file):
        field.name, field.text.text = label, text
    sheet.proto.position.CopyFrom(Vector2.from_xy_mm(x, y).proto)
    sheet.proto.size.CopyFrom(Vector2.from_xy_mm(25.4, 20.32).proto)
    return sheet


class SheetChanges:
    """The same for a schematic's root sheet"""

    def __init__(self, schematic):
        self.s = s = schematic
        self.ids = [x.id for x in sorted(s.get_symbols(), key=lambda x: x.id.value)[:8]]
        root = s.for_sheet(next(iter(s.iter_sheets())))
        self.wire_ids = [x.id for x in sorted(root.get_lines(), key=lambda x: x.id.value)[:2]]
        s.create_items(self.new_group('wires', self.wire_ids))
        for name, members in ('one', self.ids[:2]), ('two', self.ids[2:4]):
            s.create_items(self.new_group(name, members))
        inner = s.create_items(self.new_group('inner', self.ids[6:7]))[0].id
        s.create_items(self.new_group('outer', [self.ids[7], inner]))

    def new_group(self, name, members):
        group = SheetGroup()
        group.name = name
        group.item_ids = members
        return group

    def symbol(self, i=0):
        return self.s.get_items_by_id(self.ids[i])[0]

    def group(self, name='one'):
        return next(g for g in self.s.get_groups() if g.name == name)

    def member(self):
        symbol = self.symbol()
        symbol.value += 'x'
        self.s.update_items(symbol)

    def member_three_times(self):
        for _ in range(3):
            self.member()

    def rename_group(self):
        group = self.group()
        group.name = 'renamed'
        self.s.update_items(group)

    def swap_members(self):
        group = self.group()
        group.item_ids = [self.ids[0], self.ids[2], self.ids[4]]
        self.s.update_items(group)

    def regroup(self, name, members):
        group = self.group(name)
        group.item_ids = members
        self.s.update_items(group)

    def members_to_the_inner_group(self):
        outer = self.group('outer')
        outer.name = 'renamed'
        self.s.update_items(outer)
        self.regroup('inner', [self.ids[7]])

    def nesting_turned_round(self):
        outer, inner = self.group('outer'), self.group('inner')
        self.regroup('outer', [self.ids[7]])
        self.regroup('inner', [self.ids[6], outer.id])

    def nesting_turned_round_at_once(self):
        """In one request, and in the order that would have each contain the other for a moment"""
        outer, inner = self.group('outer'), self.group('inner')
        inner.item_ids = [self.ids[6], outer.id]
        outer.item_ids = [self.ids[7]]
        self.s.update_items([inner, outer])

    def nesting_turned_round_and_one_deleted(self):
        """The group to delete gets its members back first, and is in one of them"""
        outer = self.group('outer')
        self.nesting_turned_round()
        self.s.remove_items([outer])

    def delete_group_and_regroup_member(self):
        self.delete_group()
        self.regroup('two', self.ids[2:4] + self.ids[:1])

    def grouped_wire(self):
        for wire in self.wires():
            wire.proto.stroke.width.value_nm += MM // 10
            self.s.update_items(wire)

    def grouped_wire_deleted(self):
        self.grouped_wire()
        self.s.remove_items(self.wires()[:1])

    def grouped_wire_to_another(self):
        self.grouped_wire()
        self.regroup('two', self.ids[2:4] + [self.wires()[0].id])

    def wires(self):
        return self.s.get_items_by_id(self.wire_ids)

    def regroup_member_and_delete_group(self):
        self.regroup('two', self.ids[2:4] + self.ids[:1])
        self.delete_group()

    def group_anew(self):
        self.s.create_items(self.new_group('three', [self.ids[0], self.ids[2]]))

    def delete_group(self):
        self.s.remove_items([self.group()])

    def delete_group_and_members(self):
        self.s.remove_items([self.group(), self.symbol(0), self.symbol(1)])

    def swap_members_and_delete_group(self):
        group = self.group()
        self.swap_members()
        self.s.remove_items([group])

    def member_then_delete(self):
        self.member()
        self.s.remove_items([self.symbol()])

    def wire_then_delete(self):
        wire = self.s.get_lines()[0]
        wire.end = Vector2.from_xy(wire.end.x + 2540000, wire.end.y)
        self.s.update_items(wire)
        self.s.remove_items([wire])

    def group_names_an_item_of_another_sheet(self):
        """The item staged too, or KiCad would not know it: it stays out of the group"""
        for below in list(self.s.iter_sheets())[1:2]:
            below = self.s.for_sheet(below)
            symbol = below.get_symbols()[0]
            symbol.value += 'x'
            below.update_items(symbol)
            group = self.group()
            group.name, group.item_ids = 'renamed', self.ids[:2] + [symbol.id]
            self.s.update_items(group)

    def member_then_refused_request(self):
        self.member()
        refused_update(self.s, self.symbol(), self.symbol(1))

    def sheet_on_a_file_in_use(self):
        for sheet in self.s.get_sheet_symbols()[:1]:
            self.s.create_items(new_sheet('AGAIN', sheet.proto.filename_field.text.text, 500))

    ALL = (member, member_three_times, rename_group, swap_members, group_anew, delete_group, delete_group_and_members,
           swap_members_and_delete_group, member_then_delete, wire_then_delete, sheet_on_a_file_in_use,
           members_to_the_inner_group, delete_group_and_regroup_member, regroup_member_and_delete_group,
           member_then_refused_request, group_names_an_item_of_another_sheet, nesting_turned_round,
           nesting_turned_round_at_once, nesting_turned_round_and_one_deleted, grouped_wire, grouped_wire_deleted,
           grouped_wire_to_another)


def dropped(document, changes, after=lambda: None):
    """Each change in a commit of its own, dropped: the document must be what it was. `after` runs once each is dropped."""
    for change in changes.ALL:
        name = change.__name__.replace('_', ' ')
        base = contents(document)
        c = document.begin_commit()
        try:
            change(changes)
        except Exception as e:
            ok(f'{name}', False, f'{type(e).__name__}: {e}')
        document.drop_commit(c)
        same(f'{name}, dropped', base, contents(document))
        after()
