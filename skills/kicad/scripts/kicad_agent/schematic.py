"""The open schematic: parts, pins and nets, and small edits. Millimetres on the sheet, y down, as KiCad shows them."""
import itertools
import math
import re
import uuid

from kipy.geometry import Vector2
from kipy.proto.common.types.base_types_pb2 import ElectricalPinType
from kipy.proto.common.types.enums_pb2 import HorizontalAlignment
from kipy.proto.schematic import schematic_types_pb2 as st
from kipy.schematic_types import (BusEntry, GlobalLabel, HierarchicalLabel, Junction, LocalLabel, NoConnectMarker, SchematicField,
                                  SchematicLine, SchematicPin, SchematicSymbolInstance, SheetSymbol)

from .session import Document, Edit, Problem, describe

GRID = 1.27  # pins and wire ends lie on multiples of this
OUT = {st.SPO_RIGHT: (-1, 0), st.SPO_LEFT: (1, 0), st.SPO_UP: (0, 1), st.SPO_DOWN: (0, -1)}  # a pin's way off its body
TURN = {st.SSO_90: lambda x, y: (y, -x), st.SSO_180: lambda x, y: (-x, -y), st.SSO_270: lambda x, y: (-y, x)}
ANGLES = {0: st.SSO_0, 90: st.SSO_90, 180: st.SSO_180, 270: st.SSO_270}
SPIN = {(-1, 0): st.SLSS_LEFT, (1, 0): st.SLSS_RIGHT, (0, -1): st.SLSS_UP, (0, 1): st.SLSS_BOTTOM}


def mm(v):
    return round(v.x / 1e6, 4), round(v.y / 1e6, 4)


def vec(point):
    return Vector2.from_xy(round(point[0] * 1e6), round(point[1] * 1e6))


class Pin:
    """A pin of a placed part: `part`, `number`, `name`, `at` (x, y), `out` (its way off the body), `type`, `net`."""

    def __init__(self, part, pin):
        self.part, self.id = part, pin.id.value
        self.number, self.name = pin.number, '' if pin.name == '~' else pin.name
        self.type = ElectricalPinType.Name(pin.electrical_type)[4:].lower()
        self.at = part.place(mm(pin.position))
        self.out = tuple(round(v) for v in part.turn(OUT.get(pin.orientation, (0, 0))))
        self.sheet = part.sheet

    @property
    def net(self):
        return self.part.document.nets().get((sheet_key(self.sheet), self.id))

    def __str__(self):
        return f'{self.part.ref}.{self.number}'

    __repr__ = __str__


class Part:
    """A placed symbol (one unit of it, on one sheet). `item` is kicad-python's object."""

    def __init__(self, document, sheet, item):
        self.document, self.sheet, self.item = document, sheet, item

    ref = property(lambda s: s.item.reference)
    value = property(lambda s: s.item.value)
    footprint = property(lambda s: s.item.footprint_field.text.value)
    lib = property(lambda s: f'{s.item.proto.lib_id.library_nickname}:{s.item.proto.lib_id.entry_name}')
    at = property(lambda s: mm(s.item.position))
    unit = property(lambda s: s.item.unit)
    power = property(lambda s: s.item.reference.startswith('#'))
    angle = property(lambda s: {v: k for k, v in ANGLES.items()}.get(s.item.transform.orientation, 0))

    def turn(self, v):
        """From the symbol's own frame to the sheet's directions."""
        t = self.item.transform
        x, y = TURN.get(t.orientation, lambda x, y: (x, y))(*v)
        return (-x if t.mirror_y else x), (-y if t.mirror_x else y)

    def place(self, v):
        x, y = self.turn(v)
        return round(self.at[0] + x, 4), round(self.at[1] + y, 4)

    @property
    def pins(self):
        return [Pin(self, c.item) for c in self.item.definition.items
                if isinstance(c.item, SchematicPin) and c.unit in (None, 0, self.unit)]

    def pin(self, key):
        """By number, else by name if only one pin has it."""
        for test in (lambda p: p.number == str(key), lambda p: p.name == str(key)):
            found = [p for p in self.pins if test(p)]
            if len(found) == 1 or found and len({p.at for p in found}) == 1:
                return found[0]
        raise Problem(f'{self.ref} has no single pin {key!r}: ' + ' '.join(f'{p.number}={p.name}' for p in self.pins))

    def fields(self):
        return {f.name: f.text.value for f in self.item.user_fields}

    def __repr__(self):
        return f'{self.ref} {self.value}'


class Schematic(Document):
    name = 'schematic'

    def __init__(self, session, api):
        super().__init__(session, api)
        self._nets = None

    def sheets(self):
        """[(page number, name, path as shown, SheetInstance)], the root first."""
        return [(s.page_number, s.name, s.path.path_human_readable, s) for s in self.api.get_hierarchy()]

    def sheet(self, key=None):
        """A sheet by page number, name or path; the only one if there is one."""
        sheets = self.sheets()
        if key is None and len(sheets) == 1:
            return sheets[0][3]
        for s in sheets:
            if str(key) in s[:3]:
                return s[3]
        raise Problem(('which sheet?' if key is None else f'no sheet {key!r}:') + ' ' +
                      '; '.join(f'{n} {name!r}' for n, name, *_ in sheets))

    def parts(self, sheet=None, power=False):
        """Every placed Part, power symbols and flags only on request."""
        found = []
        for s in [self.sheet(sheet)] if sheet is not None else [s[3] for s in self.sheets()]:
            found += [Part(self, s, i) for i in self.seen(self.api.for_sheet(s).get_symbols())]
        return sorted((p for p in found if power or not p.power), key=lambda p: natural(p.ref) + [p.unit])

    def part(self, ref):
        """By reference; of several units, the first (`U1` is unit 1; its other units through `parts`)."""
        for p in self.parts(power=ref.startswith('#')):
            if p.ref == ref:
                return p
        raise Problem(f'no {ref} in the schematic')

    def pin(self, name):
        """`U1.3` or `U1.VDD`, whichever unit it is on."""
        ref, _, key = name.partition('.')
        units = [p for p in self.parts(power=ref.startswith('#')) if p.ref == ref]
        if not units:
            raise Problem(f'no {ref} in the schematic')
        for u in units[:-1]:
            if any(key in (p.number, p.name) for p in u.pins):
                return u.pin(key)
        return units[-1].pin(key)

    def nets(self, fresh=False):
        """{(sheet_key, id of a wire, label or pin): net name}: in a sheet used twice the same id is on two nets."""
        if self._nets is None or fresh:
            self._nets = {(sheet_key(s), i.value): net.name
                          for net in self.api.get_netlist() for s in net.sheets for i in s.items}
        return self._nets

    def net_pins(self, power=False):
        """{net: [Pin]}, single-pin nets included; unconnected pins are under None."""
        found, seen = {}, set()
        self.nets(fresh=True)
        for part in self.parts(power=power):
            for pin in part.pins:
                if (str(pin), pin.net) not in seen:  # stacked pins and units share
                    seen.add((str(pin), pin.net))
                    found.setdefault(pin.net, []).append(pin)
        return found

    def net(self, name):
        """The full name of a net given as `/SCL`, `SCL` or `Sheet/SCL`."""
        return match_net(name, set(self.nets().values()))

    def edit(self, message, sheet=None):
        """with sch.edit('Add C9', sheet=2) as e: ... One undo step; see SchematicEdit."""
        return SchematicEdit(self, message, sheet)

    def erc(self):
        return self.api.run_erc()


def sheet_key(sheet):
    """A SheetInstance (or what else has its `path`) as a key."""
    return tuple(i.value for i in getattr(sheet.path, 'proto', sheet.path).path)


def match_net(name, names):
    if name in names:
        return name
    found = sorted(n for n in names if n.split('/')[-1] == name.split('/')[-1] and n.endswith(name))
    if not found and '/' in name[1:]:  # one that has a slash in its name, written {slash} by KiCad
        name = name[0] + name[1:].replace('/', '{slash}')
        found = sorted(n for n in names if n.endswith(f'/{name.lstrip("/")}'))
    if len(found) == 1:
        return found[0]
    raise Problem(f'no net {name!r}' if not found else f'{name!r} is one of ' + ', '.join(found))


def natural(text):
    return [int(p) if p.isdigit() else p for p in re.split(r'(\d+)', text)]


class SchematicEdit(Edit):
    """What can be done inside `with sch.edit(...) as e`. A point is `'U2.1'` (a pin), a Pin, or (x, y) in mm.
    Everything goes to one sheet: the one named, else that of the first pin or part mentioned."""

    def __init__(self, document, message, sheet=None):
        super().__init__(document, message)
        self.sheet = document.sheet(sheet) if sheet is not None or len(document.sheets()) == 1 else None
        self._parts = {(p.ref, p.unit): p for p in document.parts(power=True)}
        self._before = self._pin_nets()
        self._wires, self._pins = [], []  # new ones, for the junctions
        self._left = {}  # part's id: (reference, where its pins were, take along what hangs there)
        self.renamed = {}  # net: its new name

    def _pin_nets(self):
        return {str(p): n for n, pins in self.document.net_pins().items() for p in pins}

    def _on(self, sheet):
        if self.sheet is None:
            self.sheet = sheet
        elif sheet.path.proto != self.sheet.path.proto:
            raise Problem(f'this edit is on sheet {self.sheet.name!r}, that is on {sheet.name!r}: one edit, one sheet')

    @property
    def scope(self):
        self._check()
        if self.sheet is None:
            self.sheet = self.document.sheet()
        if not hasattr(self, '_scope'):
            self._scope = self.document.api.for_sheet(self.sheet)
        return self._scope

    def _pin(self, name):
        if isinstance(name, Pin):
            return name
        ref, _, key = name.partition('.')
        for (r, _), p in self._parts.items():
            if r == ref and any(key in (q.number, q.name) for q in p.pins):
                return p.pin(key)
        raise Problem(f'no pin {name}')

    def _part(self, ref):
        if isinstance(ref, Part):
            return ref
        for (r, _), p in self._parts.items():
            if r == ref:
                return p
        raise Problem(f'no {ref} in the schematic')

    def _point(self, p):
        """(x, y), the way out of a pin there or None."""
        if isinstance(p, (str, Pin)):
            pin = self._pin(p)
            self._on(pin.sheet)
            return pin.at, pin.out
        if any(abs(v / GRID - round(v / GRID)) > 1e-3 for v in p):
            near = sorted(itertools.product(*({math.floor(v / GRID + 1e-3), math.ceil(v / GRID - 1e-3)} for v in p)),
                          key=lambda q: math.dist(p, (q[0] * GRID, q[1] * GRID)))
            raise Problem(f'{p[0]:g},{p[1]:g} is off the {GRID} mm grid: a wire or pin there would not connect. Nearest on it: ' +
                          '  '.join(f'{x * GRID:g},{y * GRID:g}' for x, y in near))
        return (round(p[0], 4), round(p[1], 4)), None

    def place(self, lib, at, by=(0, 0), pin=None, ref=None, value=None, footprint=None, angle=0, mirror=None, unit=1, **fields):
        """Puts a library symbol on the sheet and returns its Part. `at`: a point, moved `by` (dx, dy); the symbol's
        origin goes there, or its pin `pin`. `ref`: the next free one if left out. `mirror`: 'x' (upside down) or 'y'."""
        (x, y), _ = self._point(at)
        library = self.document.session.library_item(lib)
        s = SchematicSymbolInstance()
        p = s.proto
        p.id.value = str(uuid.uuid4())
        s.definition = library
        p.lib_id.CopyFrom(library.proto.id)
        p.unit.unit = unit
        for f in ('reference', 'value', 'footprint', 'datasheet', 'description'):
            getattr(p, f'{f}_field').CopyFrom(getattr(library.proto, f'{f}_field'))
        p.attributes.CopyFrom(library.proto.attributes)
        s.transform.orientation = ANGLES[angle % 360]
        s.transform.mirror_x, s.transform.mirror_y = mirror == 'x', mirror == 'y'
        part = Part(self.document, self.sheet or self.document.sheet(), s)
        s.reference = ref or self._free(library.reference_field.text.value)
        x, y = x + by[0], y + by[1]
        if pin is not None:
            dx, dy = part.pin(pin).at
            x, y = x - dx, y - dy
        s.position = vec((round(x / GRID) * GRID, round(y / GRID) * GRID))
        if value is not None:
            s.value = value
        if footprint is not None:
            s.footprint_field.text.value = footprint
        self._fields(part, fields)
        self._captions(part)
        self._parts[part.ref, unit] = part
        self._pins += part.pins
        self.create(s, self.scope)
        self.changes.append(f'+ {part.ref} {part.value} ({part.lib}) at {part.at[0]:g},{part.at[1]:g}')
        return part

    def _free(self, prefix):
        prefix = prefix.rstrip('?0123456789') or 'U'
        taken = {int(r[len(prefix):]) for r, _ in self._parts if r.startswith(prefix) and r[len(prefix):].isdigit()}
        n = next(i for i in range(1, 100000) if i not in taken)
        return f'{prefix}{n:0{4 if prefix.startswith("#") else 1}d}'

    @staticmethod
    def _fields(part, fields):
        have = {f.name: f for f in part.item.user_fields}
        for name, text in fields.items():
            if name not in have:
                f = SchematicField()
                f.name, f.visible = name, False
                f.text.position = part.item.position
                have[name] = f
            have[name].text.value = str(text)
        if fields:
            part.item.user_fields = list(have.values())

    @staticmethod
    def _captions(part):
        """Reference and value where they are free of the pins: above and below the middle on the right if the pins leave
        up and down, else above the body. KiCad's own placing is not to be had here (docs/api-wishlist.md)."""
        s, (x, y) = part.item, part.at
        for f in (s.footprint_field, s.datasheet_field, s.description_field):
            f.text.position = s.position
        ends = [p.at for p in part.pins] or [(x, y)]
        sideways = any(p.out[0] for p in part.pins)
        if part.power:
            out = part.pins[0].out if part.pins else (0, -1)
            s.reference_field.text.position = s.position
            s.value_field.text.position = vec((x - out[0] * 5.08, y - out[1] * 3.81))
        elif sideways:
            top = min(q[1] for q in ends) - (2.54 if len(ends) < 3 else 5.08)
            s.reference_field.text.position, s.value_field.text.position = vec((x, top - 1.905)), vec((x, top))
        else:
            for f, dy in ((s.reference_field, -1.27), (s.value_field, 1.27)):
                f.text.position = vec((x + 2.54, y + dy))
        for f in (s.reference_field, s.value_field):
            a = f.text.proto.attributes
            a.angle.value_degrees = 90 if part.angle in (90, 270) else 0  # KiCad turns it with the symbol: this keeps it lying
            a.horizontal_alignment = HorizontalAlignment.HA_CENTER if sideways or part.power else HorizontalAlignment.HA_LEFT

    def wire(self, *points):
        """Wires from point to point, with a corner where two are not in line: it leaves a pin the way the pin points."""
        ends = [self._point(p) for p in points]
        line = [ends[0][0]]
        for (a, out), (b, into) in zip(ends, ends[1:]):
            if a[0] != b[0] and a[1] != b[1]:
                upright = out[1] if out else into and not into[1]
                line.append((a[0], b[1]) if upright else (b[0], a[1]))
            line.append(b)
        for a, b in zip(line, line[1:]):
            if a != b:  # pins that touch need none
                w = SchematicLine()
                w.proto.id.value = str(uuid.uuid4())
                w.start, w.end, w.type = vec(a), vec(b), st.SLT_WIRE
                self._wires.append((a, b))
                self.create(w, self.scope)
        line = [p for p, before in zip(line, [None] + line) if p != before]
        self.changes.append('+ wire ' + ' - '.join(f'{x:g},{y:g}' for x, y in line) if len(line) > 1 else
                            f'no wire needed: {" and ".join(map(str, points))} touch at {line[0][0]:g},{line[0][1]:g}')

    def _stub(self, at, stub):
        """A wire `stub` mm long out of a pin; the point it ends at and its direction."""
        p, out = self._point(at)
        if stub and out:
            end = (round(p[0] + out[0] * stub, 4), round(p[1] + out[1] * stub, 4))
            self.wire(p, end)
            return end, out
        return p, out

    def power(self, net, at, stub=0, lib=None):
        """A power symbol (`power:GND`, or `lib`) at a point, or at the end of a stub out of a pin. Ground stands upright
        under its point, a supply above; at a pin that points sideways it lies that way."""
        p, out = self._stub(at, stub)
        lib = lib or f'power:{net}'
        pins = self.document.session.library_item(lib).pins
        ground = bool(pins) and OUT.get(pins[0].orientation) == (0, -1)  # its body hangs below its pin
        angle = 0
        if out and out[0]:
            angle = {(1, True): 90, (-1, True): 270, (1, False): 270, (-1, False): 90}[out[0], ground]
        elif out and (out[1] < 0) == ground:
            angle = 180
        return self.place(lib, p, angle=angle, value=net)

    def label(self, net, at, stub=2.54, kind='local'):
        """A label on a point, or at the end of a stub out of a pin. kind: 'local' (this sheet), 'global', 'hierarchical'."""
        p, out = self._stub(at, stub)
        item = {'local': LocalLabel, 'global': GlobalLabel, 'hierarchical': HierarchicalLabel}[kind]()
        item.proto.id.value = str(uuid.uuid4())
        item.position = vec(p)
        item.text.value = net
        item.spin_style = SPIN[out or (1, 0)]
        self.create(item, self.scope)
        self.changes.append(f'+ {kind} label {net} at {p[0]:g},{p[1]:g}')
        return item

    def no_connect(self, at):
        p, _ = self._point(at)
        item = NoConnectMarker()
        item.proto.id.value = str(uuid.uuid4())
        item.position = vec(p)
        self.changes.append(f'+ no-connect at {p[0]:g},{p[1]:g}')
        return self.create(item, self.scope)

    def set(self, ref, value=None, footprint=None, dnp=None, new_ref=None, **fields):
        """Changes a part's value, footprint, "do not populate", reference or other fields."""
        part = self._part(ref)
        self._on(part.sheet)
        s = part.item
        self.changes.append(f'{part.ref}: ' + ', '.join(f'{k} {v}' for k, v in dict(
            value=value, footprint=footprint, dnp=dnp, ref=new_ref, **fields).items() if v is not None))
        if value is not None:
            s.value = value
        if footprint is not None:
            s.footprint_field.text.value = footprint
        if dnp is not None:
            s.attributes.do_not_populate = dnp
        if new_ref is not None:
            s.reference = new_ref
        self._fields(part, fields)
        self.update(s, self.scope)
        return part

    def text(self, ref, field='value', to=None, by=None, angle=None, visible=None):
        """Moves the text of a part's field ('reference', 'value', 'LCSC'...) `to` a point or `by` (dx, dy), off the grid if need be;
        `angle` as it is to read: 0 or 90."""
        part = self._part(ref)
        self._on(part.sheet)
        own = {'reference': part.item.reference_field, 'value': part.item.value_field, 'footprint': part.item.footprint_field}
        users = list(part.item.user_fields)
        f = own.get(field.lower()) or next((u for u in users if u.name == field), None)
        if f is None:
            raise Problem(f'{part.ref} has no field {field!r}: ' + ', '.join([*own, *(u.name for u in users)]))
        if by is not None:
            to = mm(f.text.position)[0] + by[0], mm(f.text.position)[1] + by[1]
        if to is not None:
            f.text.position = vec(to)
        if angle is not None:  # KiCad turns it with the symbol
            f.text.proto.attributes.angle.value_degrees = (angle + (90 if part.angle in (90, 270) else 0)) % 180
        if visible is not None:
            f.visible = visible
        if field.lower() not in own:
            part.item.user_fields = users
        self.update(part.item, self.scope)
        x, y = mm(f.text.position)
        self.changes.append(f'{part.ref} {field} at {x:g},{y:g}' + ('' if f.visible else ', hidden'))

    def rename_net(self, old, new):
        """Gives a net another name: every label and sheet pin that spells the old one, on all sheets. A sheet used twice has its
        labels once: its other net of that name follows. `renamed` has all of them, {old: new}."""
        document = self.document
        nets = document.nets(fresh=True)
        full = document.net(old)
        base = full.split('/')[-1]
        new = new.removeprefix(full[:len(full) - len(base)]).replace('/', '{slash}')  # a slash in a name, as KiCad writes it
        self.renamed[full] = full[:len(full) - len(base)] + new
        count, kept, done = 0, set(), set()
        for *_, sheet in document.sheets():
            scope, key = document.api.for_sheet(sheet), sheet_key(sheet)
            mine = [i for i in document.seen(scope.get_labels()) if nets.get((key, i.id.value)) == full]
            boxes = [i for i in scope.get_items() if isinstance(i, SheetSymbol)]
            for box in document.seen(boxes):
                pins = list(box.pins)
                hit = [p for p in pins if nets.get((key, p.id.value)) == full and p.text.value.replace('/', '{slash}') == base]
                if hit and box.id.value not in done:
                    for p in hit:
                        p.text.value = new
                    box.pins = pins
                    done.add(box.id.value)
                    count += len(hit)
                    self.update(box, scope)
            for i in mine:
                if i.text.value.replace('/', '{slash}') != base:
                    kept.add(i.text.value)
                elif i.id.value not in done:  # a sheet used twice has its labels once
                    i.text.value = new
                    done.add(i.id.value)
                    count += 1
                    self.update(i, scope)
        if not count:
            raise Problem(f'no label spells {base!r}: the net has its name from a power symbol or a pin. Place another symbol, or a label')
        self.renamed.update({n: n[:len(n) - len(base)] + new for (_, key), n in nets.items() if key in done and n.split('/')[-1] == base})
        for n in self.renamed.values():
            if n in nets.values():
                raise Problem(f'there is a net {n} already: the two would become one')
        others = ' '.join(n for o, n in self.renamed.items() if o != full)
        self.changes.append(f'net {full} renamed to {self.renamed[full]}: {count} label{"s" if count > 1 else ""} and sheet pins' +
                            (f'; with it, on the other use of the sheet: {others}' if others else '') + (f'; other labels on it stay: {" ".join(sorted(kept))}' if kept else ''))

    def move(self, ref, by=None, to=None, stubs=False):
        """Moves a part by (dx, dy) or its origin to a point. Its wires stay: what then hangs loose is told or, with `stubs`,
        removed."""
        part = self._part(ref)
        self._on(part.sheet)
        self._leave(part, stubs)
        dx, dy = by or (to[0] - part.at[0], to[1] - part.at[1])
        self._point((round(part.at[0] + dx, 4), round(part.at[1] + dy, 4)))
        s, d = part.item, vec((dx, dy))
        s.position += d
        for f in [s.reference_field, s.value_field, s.footprint_field, s.datasheet_field, s.description_field, *s.user_fields]:
            f.text.position += d
        self._pins += part.pins
        self.update(s, self.scope)
        self.changes.append(f'{part.ref} to {part.at[0]:g},{part.at[1]:g}')
        return part

    def remove(self, what, stubs=False):
        """A part by reference, or any item read from `sch.api` (a wire, a label). A part's wires, labels and power symbols stay:
        those that served nothing else are told or, with `stubs`, removed too."""
        if isinstance(what, (str, Part)):
            part = self._part(what)
            self._on(part.sheet)
            self._leave(part, stubs)
            what = part.item
        self.delete(what, self.scope)
        self.changes.append(f'- {describe(what)}')

    def _leave(self, part, stubs):
        ref, places, before = self._left.get(part.item.id.value, (part.ref, [p.at for p in part.pins], False))
        self._left[part.item.id.value] = ref, places, before or stubs

    def _hanging(self):
        """What served only pins that are gone: [(item, the part's reference, take along)]. From where a pin was, along wires that touch
        something else at one place at most, up to the next pin, branch or label that others need."""
        gone = set(self.removed)
        made = [i for s, i in self.created if s is self.scope]
        items = [i for i in [*self.scope.get_items(), *made] if i.id.value not in gone]
        wires = {i.id.value: (mm(i.start), mm(i.end), i) for i in items if isinstance(i, SchematicLine) and i.type == st.SLT_WIRE}
        labels = {i.id.value: (mm(i.position), i) for i in items if isinstance(i, (LocalLabel, GlobalLabel, HierarchicalLabel, NoConnectMarker))}
        fixed = {mm(p.position) for i in items if isinstance(i, SheetSymbol) for p in i.pins}
        fixed |= {end for i in items if isinstance(i, BusEntry) for end in (mm(i.position), mm(i.position + i.size))}
        for p in self._parts.values():
            if p.sheet.path.proto == self.sheet.path.proto and p.item.id.value not in gone:
                if p.power and len(p.pins) == 1:
                    labels[p.item.id.value] = p.pins[0].at, p.item
                else:
                    fixed |= {q.at for q in p.pins}
        junctions = {mm(i.position): i for i in items if isinstance(i, Junction)}
        found = []

        def on(p, wire):
            return p in wire[:2] or inside(p, *wire[:2])

        for ref, places, stubs in sorted(self._left.values(), key=lambda l: not l[2]):
            todo, visited = list(places), set()
            while todo:
                p = todo.pop()
                visited.add(p)
                for key, wire in list(wires.items()):
                    if p in wire[:2]:
                        others = [w for k, w in wires.items() if k != key]
                        held = {q for q in fixed | {l[0] for l in labels.values()} if on(q, wire)}
                        held |= {q for w in others for q in w[:2] if on(q, wire)} | {q for q in wire[:2] if any(on(q, w) for w in others)}
                        if len(held) < 2:
                            found.append((wires.pop(key)[2], ref, stubs))
                            todo += held | set(wire[:2])
                if p not in fixed and not any(on(p, w) for w in wires.values()):
                    for key in [k for k, l in labels.items() if l[0] == p]:
                        found.append((labels.pop(key)[1], ref, stubs))
            for p in visited & set(junctions):
                if sum(2 if inside(p, *w[:2]) else p in w[:2] for w in wires.values()) + (p in fixed or any(l[0] == p for l in labels.values())) < 3:
                    found.append((junctions.pop(p), ref, True))  # of no use, and KiCad's editor would take it off too
        return found

    def finish(self):
        self._tidy()
        self._junctions()

    def _tidy(self):
        if not self._left:
            return
        told = {}
        for item, ref, stubs in self._hanging():
            if stubs:
                self.delete(item, self.scope)
            if not isinstance(item, Junction):
                told.setdefault((ref, stubs), []).append(getattr(getattr(item, 'value_field', None), 'text', item))
        for (ref, stubs), items in told.items():
            what = ', '.join(i.value if hasattr(i, 'value') else f'label {i.text.value}' if hasattr(i, 'text') else describe(i) for i in items)
            self.changes.append(f'  removed with {ref}: {what}' if stubs else f'  left hanging by {ref}: {what} (stubs=True takes them along)')

    def _junctions(self):
        """Junctions, which KiCad's editor adds by itself and its API does not: where new wires or pins make a point where
        three or more meet."""
        if not self._wires and not self._pins:
            return
        gone = set(self.removed)
        old = [l for l in self.scope.get_lines() if l.type == st.SLT_WIRE and l.id.value not in gone]
        wires = self._wires + [(mm(l.start), mm(l.end)) for l in old]
        pins = [q.at for p in self._parts.values() if p.sheet.path.proto == self.sheet.path.proto
                and p.item.id.value not in gone for q in p.pins]
        have = {mm(j.position) for j in self.scope.get_junctions() if j.id.value not in gone}
        for p in {q for w in self._wires for q in w} | {q.at for q in self._pins}:
            meeting = sum(2 if inside(p, a, b) else p in (a, b) for a, b in wires) + (p in pins)
            if meeting > 2 and p not in have:
                j = Junction()
                j.proto.id.value = str(uuid.uuid4())
                j.position = vec(p)
                self.create(j, self.scope)

    def report(self):
        """Every pin whose net is another than before: what was meant, and what was not."""
        after = self._pin_nets()
        self._before = {p: self.renamed.get(n, n) for p, n in self._before.items()}
        for pin in sorted(after, key=natural):
            if after[pin] != self._before.get(pin) and not (after[pin] or '').startswith('unconnected-'):
                self.changes.append(f'{pin}: {self._before[pin]} -> {after[pin]}' if pin in self._before else
                                    f'{pin}: {after[pin]}')
        lost = [p for p in self._before if p in after and (after[p] or 'unconnected-').startswith('unconnected-')
                and not (self._before[p] or 'unconnected-').startswith('unconnected-')]
        if lost:
            self.changes.append('no longer connected: ' + ', '.join(sorted(lost, key=natural)))


def inside(p, a, b):
    """p on the wire a-b, not at its ends. Wires run along x or y."""
    return (a[0] == b[0] == p[0] and min(a[1], b[1]) < p[1] < max(a[1], b[1])
            or a[1] == b[1] == p[1] and min(a[0], b[0]) < p[0] < max(a[0], b[0]))
