"""An own symbol that is a box with pins, drawn as KiCad's stock ones are, saved in a library of the project (`session.symbol`)."""
import itertools
import math

from kipy.common_types import LibraryTableEntry
from kipy.geometry import Vector2
from kipy.proto.common.types import base_types_pb2 as base, enums_pb2 as enums
from kipy.proto.common.types.library_types_pb2 import LibraryTableScope, LibraryType
from kipy.proto.schematic import schematic_types_pb2 as sch
from kipy.schematic_types import SchematicGraphicShape, SchematicPin, SchematicSymbol, SchematicSymbolChild

from .session import Problem

U = 1270000  # nm: 50 mil, the grid of symbols; pins are 2 U apart and 2 U long, as in KiCad's own libraries
TYPES = {n[4:].lower(): v for n, v in base.ElectricalPinType.items() if n not in ('EPT_UNKNOWN',)}
TYPES |= {'power_in': TYPES['power_input'], 'power_out': TYPES['power_output']}
SIDES = {'left': (sch.SPO_RIGHT, -1, 0), 'right': (sch.SPO_LEFT, 1, 0), 'top': (sch.SPO_DOWN, 0, -1), 'bottom': (sch.SPO_UP, 0, 1)}  # where a pin points
# the pin's own direction, and the side's direction on the page (y down, as the API has it)


def pin_spec(text):
    """'NAME', 'NAME=NUMBER', 'NAME:type', 'NAME=NUMBER:type' -> (name, number or None, type)."""
    name, _, kind = text.rpartition(':') if ':' in text else (text, '', 'passive')
    name, _, number = name.partition('=')
    if kind.lower() not in TYPES:
        raise Problem(f'pin {text!r}: no pin type {kind!r}; there are: ' + ' '.join(TYPES))
    return name, number or None, TYPES[kind.lower()]


def draw(symbol, unit, pins):
    """The box of a unit with its pins, {side: [(name, number, type)]}. Returns the lines to tell, and half the body's size"""
    # Size: pins 2 U apart round the middle; names inside the body, a character taking about 0.8 of the text size (1 U)
    char = 0.8 * U
    across = lambda ps: max((len(n) for n, _, _ in ps), default=0) * char
    need_w = max(across(pins['left']) + across(pins['right']) + 2 * 0.4 * U + 2 * U * bool(pins['left'] and pins['right']),
                 (max(len(pins['top']), len(pins['bottom']), 1) - 1) * 2 * U + 4 * U)
    need_h = max((max(len(pins['left']), len(pins['right']), 1) - 1) * 2 * U + 4 * U,
                 across(pins['top']) + across(pins['bottom']) + 2 * 0.4 * U + 2 * U * bool(pins['top'] and pins['bottom']))
    half_w, half_h = (math.ceil(v / 2 / (2 * U)) * 2 * U for v in (need_w, need_h))  # a multiple of 2 U: the ends of the pins are on the 100 mil grid

    def put(item):
        child = SchematicSymbolChild()
        child.item, child.unit, child.body_style = item, unit, 1
        symbol.add_item(child)

    body = SchematicGraphicShape()
    body.proto.shape.attributes.stroke.width.value_nm = round(0.2 * U)
    body.proto.shape.attributes.fill.fill_type = base.GraphicFillType.GFT_FILLED_WITH_BACKGROUND_BODY_COLOR
    rect = body.proto.shape.rectangle
    rect.top_left.x_nm, rect.top_left.y_nm, rect.bottom_right.x_nm, rect.bottom_right.y_nm = -half_w, -half_h, half_w, half_h
    put(body)
    told = []
    for side, ps in pins.items():
        direction, dx, dy = SIDES[side]
        for i, (name, number, kind) in enumerate(ps):
            along = round((i - (len(ps) - 1) / 2) * 2 * U)
            pin = SchematicPin()
            pin.name, pin.number, pin.electrical_type, pin.length = name, number, kind, 2 * U
            pin.position = Vector2.from_xy(dx * (half_w + 2 * U) if dx else along, dy * (half_h + 2 * U) if dy else along)
            pin.orientation, pin.visible, pin.name_text_size, pin.number_text_size = direction, True, U, U  # a hidden power pin joins a global net
            pin.shape = sch.SPS_LINE
            put(pin)
            told.append(f'{number}={name} ({base.ElectricalPinType.Name(kind)[4:].lower()}) {side}')
    return told, (half_w, half_h)


def make_symbol(session, lib_id, left=(), right=(), top=(), bottom=(), units=(), reference='U', value=None, footprint='', datasheet='', description='',
                keywords=''):
    """See references/schematic.md. units: [dict(left=, right=, top=, bottom=, name=)], a box for each. Returns the lines to tell: the pins as
    they were numbered."""
    nickname, _, entry = lib_id.partition(':')
    sides = {'left': left, 'right': right, 'top': top, 'bottom': bottom}
    if units and any(sides.values()):
        raise Problem('with `units` each pin is in one of them: none beside them')
    units = [dict(u) for u in units] or [sides]
    names = [u.pop('name', '') for u in units]
    if not entry or not all(any(u.values()) and u.keys() <= SIDES.keys() for u in units):
        raise Problem("session.symbol('LIBRARY:NAME', left=['NAME=NUMBER:type', ...], right=[...], top=[...], bottom=[...]), or units=[dict(name='Bank 0', left=[...], ...), ...]")
    specs = [{side: [pin_spec(t) for t in u.get(side, ())] for side in SIDES} for u in units]
    taken = {number for u in specs for ps in u.values() for _, number, _ in ps if number}
    numbers = (str(i) for i in itertools.count(1) if str(i) not in taken)  # unnumbered pins: 1, 2, ... in order, but for those named
    units = [{side: [(n, number or next(numbers), kind) for n, number, kind in ps] for side, ps in u.items()} for u in specs]
    given = [number for u in units for ps in u.values() for _, number, _ in ps]
    if len(set(given)) != len(given):
        raise Problem('two pins have one number: ' + ' '.join(sorted({n for n in given if given.count(n) > 1})))
    new = SchematicSymbol()
    new.proto.id.library_nickname, new.proto.id.entry_name = nickname, entry
    new.proto.show_pin_names = new.proto.show_pin_numbers = True
    new.proto.pin_name_offset.value_nm = round(0.4 * U)
    new.proto.unit_count = len(units)
    new.proto.units_locked = len({tuple((side, n, kind) for side, ps in u.items() for n, _, kind in ps) for u in units}) > 1  # else one is as good as the other
    told, sizes = [], []
    for i, (pins, name) in enumerate(zip(units, names), 1):
        if name:
            new.proto.unit_display_names.add(unit=i, name=name)
        lines, size = draw(new, i, pins)
        told += [f'unit {i}' + f' {name!r}' * bool(name) + f', body {2 * size[0] / 1e6:g} x {2 * size[1] / 1e6:g} mm:'] * (len(units) > 1) + lines
        sizes.append(size)
    half_w, half_h = map(max, zip(*sizes))
    for field, text, at, visible in ((new.reference_field, reference, (-half_w, -half_h - U), True), (new.value_field, value or entry, (-half_w, half_h + U), True),
                                     (new.footprint_field, footprint, (0, 0), False), (new.datasheet_field, datasheet, (0, 0), False),
                                     (new.description_field, description, (0, 0), False)):
        field.text.value, field.text.position, field.visible = text, Vector2.from_xy(*at), visible
        field.proto.allow_auto_place = True  # else KiCad leaves them where placing puts them
        field.text.attributes.size = Vector2.from_xy(U, U)
        field.text.attributes.horizontal_alignment = enums.HA_LEFT if visible else enums.HA_CENTER
        field.text.attributes.vertical_alignment = enums.VA_CENTER
    new.keywords = keywords
    client = session.client
    if nickname not in {r.nickname for r in client.get_library_table(LibraryType.LT_SYMBOL, LibraryTableScope.LTS_PROJECT).rows}:
        row = LibraryTableEntry()
        row.nickname, row.uri, row.type = nickname, f'${{KIPRJMOD}}/{nickname}.kicad_sym', LibraryType.LT_SYMBOL
        client.add_library_table_entry(row, LibraryTableScope.LTS_PROJECT)
        client.create_library(LibraryType.LT_SYMBOL, LibraryTableScope.LTS_PROJECT, nickname)
        told.insert(0, f'made the library {nickname} (${{KIPRJMOD}}/{nickname}.kicad_sym) in the project\'s table')
    client.save_library_symbol(new)
    return [f'{lib_id}: ' + (f'{len(units)} units' if len(units) > 1 else f'body {2 * half_w / 1e6:g} x {2 * half_h / 1e6:g} mm') + ', pins:', *told]
