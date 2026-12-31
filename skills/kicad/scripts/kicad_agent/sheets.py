"""What spans sheets: drawn things taken to another sheet, nets led through sheet pins (`e.to_sheet`, `e.sheet_pins`).
A block that uses these works on `Drawn`, each sheet as it is to be; what differs from KiCad's is sent when the block ends."""
import collections
import fnmatch
import heapq
import itertools
import math
import os
import re
import uuid

from kipy.common_types import SheetPath
from kipy.proto.schematic import schematic_types_pb2 as st
from kipy.proto.schematic.schematic_types_pb2 import SheetSide
from kipy.schematic_types import (BusEntry, DirectiveLabel, GlobalLabel, Group, HierarchicalLabel, Junction, LocalLabel, NoConnectMarker, SchematicLine,
                                  SchematicSymbolInstance, SheetInstance, SheetPin, SheetSymbol)

from .circuit import Wiring, off_end, touches
from .schematic import EDGES, PAGES, SPIN, Part, box, meet, mm, natural, nearest_free, page_size, sheet_key, spans, vec
from .session import Problem

LABELS = LocalLabel, GlobalLabel, HierarchicalLabel
SIZES = 'A4', 'A3', 'A2', 'A1', 'A0'
PITCH = 2.54  # between sheet pins, and between wires side by side
CHAR = 1.2  # mm, a letter of a label at most, about
WAY = {v: k for k, v in SPIN.items()}  # the way a label's text runs


# A sheet as the block leaves it

class Drawn:
    """`items` {id: item}, `boxes` {id: (x1, y1, x2, y2)}: where what is drawn lies, roughly for what is new. `at_first`: the items that KiCad has."""

    def __init__(self, sheet, scope, new):
        self.sheet, self.scope, self.new, self.key = sheet, scope, new, sheet_key(sheet)
        self.items = {} if new else {i.id.value: i for i in scope.get_items()}
        self.at_first, self.changed = dict(self.items), {}
        self.boxes = {b.id.value: corners(b.full) for b in scope.get_item_bounds([*self.items.values()])} if self.items else {}
        self.page = (297, 210) if new else page_size(scope)

    def add(self, item, area=None):
        self.items[item.id.value] = item
        self.boxes[item.id.value] = area or rough(item)
        return item

    def drop(self, item):
        del self.items[item.id.value], self.boxes[item.id.value]

    def of(self, *kinds):
        return [i for i in self.items.values() if isinstance(i, kinds)]

    def label(self, kind, text, at, way, like=None):
        """A new label, drawn as `like`"""
        item = kind()
        if like is not None:
            item.proto.text.CopyFrom(like.proto.text)
            if hasattr(item.proto, 'shape') and hasattr(like.proto, 'shape'):
                item.proto.shape = like.proto.shape
        item.proto.id.value = str(uuid.uuid4())
        item.position, item.text.value, item.spin_style = vec(at), text, SPIN[way]
        if hasattr(item.proto, 'shape') and not item.proto.shape:
            item.proto.shape = st.SLSH_BIDI
        return self.add(item)

    def exchange(self, label, kind):
        """The same label of another kind"""
        self.drop(label)
        at, way = mm(label.position), WAY[label.spin_style]
        if isinstance(label, LocalLabel):  # its text may stand over its wire, a flag's not
            way = off_end([box2(l) for l in self.of(SchematicLine)], at, way)
        return self.label(kind, named(label), at, way, label)

    def line(self, a, b, like=None, bus=False):
        item = SchematicLine()
        if like is not None:
            item.proto.CopyFrom(like.proto)
        else:
            item.type = st.SLT_BUS if bus else st.SLT_WIRE
        item.proto.id.value = str(uuid.uuid4())
        item.start, item.end = vec(a), vec(b)
        return self.add(item)


def corners(b):
    p, s = b.position, b.size
    return p.x_nm / 1e6, p.y_nm / 1e6, (p.x_nm + s.x_nm) / 1e6, (p.y_nm + s.y_nm) / 1e6


def rough(item):
    if isinstance(item, SchematicLine):
        return box(mm(item.start), mm(item.end))
    if isinstance(item, SheetSymbol):
        (x, y), (w, h) = mm(item.position), mm(item.size)
        return x, y - 2.54, x + w, y + h + 2.54
    x, y = mm(item.position)
    if isinstance(item, LABELS):
        (dx, dy), long = WAY[item.spin_style], CHAR * len(shown(item.text.value)) + (0 if isinstance(item, LocalLabel) else 2.54)
        return min(x, x + dx * long) - abs(dy), min(y, y + dy * long) - abs(dx), max(x, x + dx * long) + abs(dy), max(y, y + dy * long) + abs(dx)
    return x, y, x, y


def shown(text):
    return re.sub(r'[~^_]\{([^{}]*)\}', r'\1', text.replace('{slash}', '/'))


def named(label):
    """A label's text as KiCad has it in names of nets"""
    return label.text.value.replace('/', '{slash}')


def is_bus(name):
    return bool(re.search(r'\[\d+\.\.\d+\]|(?<![~^_])\{(?!slash\}).*\}', name))


def members(name):
    """The nets of a bus: D[0..7], {SCL SDA}, I2C{SCL SDA}"""
    if m := re.fullmatch(r'(.*)\[(\d+)\.\.(\d+)\](.*)', name):
        return {f'{m[1]}{i}{m[4]}' for i in range(min(int(m[2]), int(m[3])), max(int(m[2]), int(m[3])) + 1)}
    if is_bus(name) and (m := re.fullmatch(r'([^{]*)\{(.*)\}', name)):
        return {f'{m[1]}.{one}' if m[1] else one for word in m[2].split() for one in (members(word) or {word})}
    return set()


def shifted(message, dx, dy):
    """Every place in an item's message, moved in nm. Not sizes, and nothing of a symbol's own drawing."""
    for field, value in message.ListFields():
        if field.message_type is None or field.name in ('size', 'definition', 'path', 'variants'):
            continue
        for m in [value] if hasattr(value, 'ListFields') else value:
            if not hasattr(m, 'ListFields'):
                continue
            if field.message_type.name == 'Vector2':
                m.x_nm, m.y_nm = m.x_nm + dx, m.y_nm + dy
            else:
                shifted(m, dx, dy)


def drawn(e, key):
    """The Drawn of a sheet, given as `sch.sheet` takes it, or a new one of the block by its name"""
    for name, sheet in e.new_sheets.items():
        if key in (name, sheet) or isinstance(key, SheetInstance) and sheet_key(key) == sheet_key(sheet):
            break
    else:
        sheet = e.document.sheet(key)
        uses = [s for *_, s in e.document.sheets() if s.filename == sheet.filename]
        if len(uses) > 1:
            raise Problem(f'the sheet {sheet.name!r} is one of {len(uses)} uses of {sheet.filename}: what is done to one is done to all. Not done here')
    return _drawn(e, sheet)


def _drawn(e, sheet):
    if (key := sheet_key(sheet)) not in e.drawn:
        d = e.drawn[key] = Drawn(sheet, e.at_sheet(sheet), sheet in e.new_sheets.values())
        for scope, item in e.created:
            if isinstance(item, SheetSymbol) and scope is d.scope:
                d.add(item)
    return e.drawn[key]


def new_sheet(e, name, at, size, file, inside):
    parent = drawn(e, inside) if inside in e.new_sheets else None
    where = parent.sheet if parent else e.document.sheet(inside) if inside else e.sheet or e.document.sheets()[0][3]
    if name in e.new_sheets or any(name == n and sheet_key(s)[:-1] == sheet_key(where) for _, n, _, s in e.document.sheets()):
        raise Problem(f'there is a sheet {name!r} already')
    file = file or re.sub(r'[^\w.-]+', '_', name).lower() + '.kicad_sch'
    if any(file == s.filename for s in [*e.new_sheets.values(), *(s for *_, s in e.document.sheets())]):
        raise Problem(f'{file} is the file of another sheet: give this one a `file=`')
    if os.path.exists(os.path.join(os.path.dirname(e.document.session.project), file)):
        raise Problem(f'{file} is in the project\'s folder, though no sheet uses it: the new sheet would show what is in it. Give it another `file=`')
    s = SheetSymbol()
    s.proto.id.value = str(uuid.uuid4())
    s.position, s.size = (vec([round(v / 2.54) * 2.54 for v in some]) for some in (at, size))
    for field, text in (s.name_field, name), (s.filename_field, file):
        field.text.value, field.visible = text, True
        field.text.attributes.size = vec((1.27, 1.27))
    titled(s)
    e.create(s, e.at_sheet(where))
    path = SheetPath(getattr(where.path, 'proto', where.path))
    path.proto.path.add(value=s.id.value)
    e.new_sheets[name] = SheetInstance(proto=st.SheetInstance(path=path.proto, name=name, filename=file, page_number=s.page_number))
    if (key := sheet_key(where)) in e.drawn:
        e.drawn[key].add(s)
    return s


def titled(s):
    """The name above a sheet's box, the file below it"""
    from kipy.proto.common.types import enums_pb2 as enums
    (x, y), (_, h) = mm(s.position), mm(s.size)
    for field, at, side in (s.name_field, y - 0.76, enums.VA_BOTTOM), (s.filename_field, y + h + 0.76, enums.VA_TOP):
        field.text.position = vec((x, at))
        field.text.attributes.horizontal_alignment, field.text.attributes.vertical_alignment = enums.HA_LEFT, side


# To another sheet

def ends_of(entry):
    return mm(entry.position), mm(entry.position + entry.size)


def names_net(part):
    """Whether a power symbol gives its net a name: a PWR_FLAG does not"""
    return part.power and any(p.type == 'power_input' for p in part.pins)


def to_sheet(e, what, sheet, wires, at):
    target = drawn(e, sheet)
    area = tuple(what) if isinstance(what, (tuple, list)) and len(what) == 4 and all(isinstance(v, (int, float)) for v in what) else None
    sources = collections.defaultdict(set)  # {sheet_key: ids of the parts that go}
    if area:
        source = drawn(e, e.sheet or e.document.sheet())
        slack = area[0] - 1.27, area[1] - 1.27, area[2] + 1.27, area[3] + 1.27
        within = lambda i: slack[0] <= (b := source.boxes[i])[0] and slack[1] <= b[1] and b[2] <= slack[2] and b[3] <= slack[3]
        middle = lambda i: area[0] <= sum((b := source.boxes[i])[::2]) / 2 <= area[2] and area[1] <= (b[1] + b[3]) / 2 <= area[3]
        sources[source.key] = {i.id.value for i in source.of(SchematicSymbolInstance) if middle(i.id.value)}
    else:
        for w in [what] if isinstance(what, (str, Part)) else what:
            ref = w.ref if isinstance(w, Part) else w
            found = [(d, i) for d in every_drawn(e) for i in d.of(SchematicSymbolInstance) if i.reference == ref and d is not target]
            if not found:
                raise Problem(f'no {ref} on another sheet than {target.sheet.name!r}')
            if isinstance(w, Part):
                found = [(d, i) for d, i in found if i.id.value == w.item.id.value] or found
            for d, i in found:
                drawn(e, d.sheet)  # refuses one that is used several times
                sources[d.key].add(i.id.value)
    for key, parts in sources.items():
        source = e.drawn[key]
        if source is target:
            raise Problem(f'that is on the sheet {target.sheet.name!r} already')
        going = _taken(e, source, target, parts, area and (within, middle), wires)
        _put(e, source, target, going, at)


def every_drawn(e):
    """Each sheet's Drawn. Of a file that is used several times the first use, to be looked at only"""
    for *_, s in [*e.document.sheets(), *((0, 0, 0, s) for s in e.new_sheets.values())]:
        if not any(d.sheet.filename == s.filename for d in e.drawn.values()):
            _drawn(e, s)
    return [*e.drawn.values()]


def _taken(e, source, target, going, area, wires):
    """Takes the parts off the sheet, with what is drawn among them. A wire to what stays is cut: a global label with the net's name at each piece, or the
    supply's symbol. Returns the items for the other sheet, where they were."""
    document, taken = e.document, []
    parts = {i.id.value: Part(document, source.sheet, i) for i in source.of(SchematicSymbolInstance)}
    if not wires:
        return [_off(source, parts[i].item) for i in going]
    lines = [i for i in source.of(SchematicLine) if i.type == st.SLT_WIRE]
    buses = [i for i in source.of(SchematicLine) if i.type == st.SLT_BUS]
    entries = source.of(BusEntry)
    hang = collections.defaultdict(list)  # {point: [(item, 'part', 'power', 'label', 'fixed')]}
    for key, p in parts.items():
        for q in p.pins:
            hang[q.at].append((p.item, 'power' if p.power and len(p.pins) == 1 else 'part'))
    for i in source.of(*LABELS):
        hang[mm(i.position)].append((i, 'label'))
    for i in source.of(SheetSymbol):
        for p in i.pins:
            hang[mm(p.position)].append((i, 'fixed'))
    for i in entries:
        for p in ends_of(i):
            hang[p].append((i, 'entry'))
    junctions = [mm(i.position) for i in source.of(Junction)]
    bus = Wiring(buses, [p for p, h in hang.items() if any(k in ('entry', 'label') for _, k in h)] + junctions)
    wire = Wiring(lines, [*hang, *junctions])

    def goes(item, kind):
        """True, False, or None for what goes with its neighbours"""
        if kind == 'part':
            return item.id.value in going
        if kind == 'fixed' or isinstance(item, HierarchicalLabel):  # the sheet's port to the one above stays with it
            return False
        if kind == 'entry':
            return item.id.value in entries_go
        if area:
            return area[1](item.id.value) if kind == 'power' else area[0](item.id.value)
        return True if item.id.value in going else None

    # A bus goes with its entries if all that its members lead to does
    entries_go, buses_go = set(), set()
    for group in bus.groups:
        its = {id(i): i for p in group for i, k in hang[p] if k == 'entry'}.values()
        keys = {key for key, (a, _) in bus.lines.items() if a in group}
        if keys and not any(isinstance(i, HierarchicalLabel) for p in group for i, _ in hang[p]) and (all(area[0](k) for k in keys) if area else its) and not any(
                goes(i, k) is False for entry in its for p in ends_of(entry) if p in wire.of for q in wire.groups[wire.of[p]] for i, k in hang[q] if k in ('part', 'fixed')):
            entries_go |= {i.id.value for i in its}
            buses_go |= keys
            taken += [i for p in group for i, k in hang[p] if k == 'label']
    taken += [source.items[k] for k in buses_go | entries_go]
    on_buses = {id(i) for g in bus.groups if any(a in g for a, _ in bus.lines.values()) for p in g for i, k in hang[p] if k == 'label'}
    for group in wire.groups:
        things = [(p, i, k) for p in group for i, k in hang[p] if id(i) not in on_buses]
        side = {id(i): goes(i, k) for _, i, k in things}
        pins = {p for p, _, k in things if k in ('part', 'fixed')}
        side |= {id(i): None for p, i, k in things if k in ('power', 'label') and p in pins and not isinstance(i, HierarchicalLabel)}  # on a pin: with that
        if not any(side.values()):
            if area and group and not things and all(area[0](k) for p in group for _, k in wire.edges[p]):
                taken += [source.items[k] for k in {k for p in group for _, k in wire.edges[p]}]
            continue
        if not any(v is False for v in side.values()):
            taken += [i for _, i, _ in things if not isinstance(i, BusEntry)] + [source.items[k] for k in {k for p in group for _, k in wire.edges[p]}]
            continue
        taken += _cut(e, source, target, wire, group, things, side)
    going = {k for k in going if not (parts[k].power and len(parts[k].pins) == 1)}  # those are in `taken`, if what they are on goes
    ids = {i.id.value for i in taken} | going
    taken = [*{i.id.value: i for i in [*taken, *(parts[k].item for k in going)]}.values()]
    pins = {p.at for i in taken if isinstance(i, SchematicSymbolInstance) for p in Part(document, source.sheet, i).pins}
    along, staying = ([box2(i) for i in some if isinstance(i, SchematicLine)] for some in (taken, [i for k, i in source.items.items() if k not in ids]))
    for i in source.of(Junction, NoConnectMarker, DirectiveLabel):
        at = mm(i.position)
        if (at in pins or any(touches(at, *l) for l in along)) and not any(touches(at, *l) for l in staying):
            taken.append(i)
    if area:
        taken += [i for k, i in source.items.items() if k not in ids and area[0](k) and not isinstance(
            i, (SchematicSymbolInstance, SheetSymbol, Junction, NoConnectMarker, DirectiveLabel, Group, BusEntry, *LABELS)) and not (
                isinstance(i, SchematicLine) and i.type in (st.SLT_WIRE, st.SLT_BUS))]
        stay = [describe_sheet(i) for k, i in source.at_first.items() if isinstance(i, SheetSymbol) and area[0](k)]
        if stay:
            e.changes.append(f'! {", ".join(stay)} in that area stays: a sheet with what is on it is not taken to another one here')
    _whole_buses(source, taken)
    ids = {i.id.value for i in taken}
    whole = [g for g in source.of(Group) if g.proto.items and all(m.value in ids for m in g.proto.items)]
    taken = [_off(source, i) for i in {i.id.value: i for i in [*taken, *whole]}.values()]
    _keep_names(e, source, target, taken)
    return taken


def _whole_buses(source, taken):
    """A bus joins by its members' names, which a cut would change: it goes with all that has them, or stays with all"""
    ids = {i.id.value for i in taken}
    sides = [{named(i) for i in d if isinstance(i, LABELS)} for d in (taken, [i for k, i in source.at_first.items() if k not in ids and k in source.items])]
    for some, others in (sides, sides[::-1]):
        for bus in filter(is_bus, some):
            if torn := sorted(members(bus) & others or {bus} & others, key=natural):
                raise Problem(f'nothing done: the bus {bus} of the sheet {source.sheet.name!r} would be parted from its {", ".join(torn[:6])}. Not done here: take all '
                              'that hangs on the bus along, or none of it')


def box2(line):
    return mm(line.start), mm(line.end)


def describe_sheet(s):
    return f'sheet {s.name_field.text.value!r}'


def _off(source, item):
    if item.id.value in source.items:
        area = source.boxes[item.id.value]
        source.drop(item)
    else:
        area = rough(item)
    item = type(item)(proto=item.proto)  # another object: the one read stays as it was read
    item._area = area
    return item


def _cut(e, source, target, wire, group, things, side):
    """Parts the wires of a group between what goes and what stays, each point to the nearer of them. Returns what goes, wires and labels"""
    best, queue, n = {}, [], itertools.count()
    for p, i, k in things:
        if side[id(i)] is not None:
            queue.append((0, next(n), p, side[id(i)], p))
    heapq.heapify(queue)
    while queue:
        d, _, p, goes, _ = heapq.heappop(queue)
        if p in best:
            continue
        best[p] = goes
        for q, _ in wire.edges[p]:
            if q not in best:
                heapq.heappush(queue, (d + math.dist(p, q), next(n), q, goes, p))
    sides = {id(i): side[id(i)] if side[id(i)] is not None else best[p] for p, i, _ in things}
    # Its name: that of a label or a supply's symbol on it, else one made of KiCad's
    labels = [i for _, i, k in things if k == 'label']
    supply = next((i for _, i, k in things if k == 'power' and names_net(Part(e.document, source.sheet, i))), None)
    name = next((named(i) for kind in (GlobalLabel, HierarchicalLabel, LocalLabel) for i in labels if isinstance(i, kind)), None)
    net = next((n for p, i, k in things for q in ([q.id for q in Part(e.document, source.sheet, i).pins if q.at == p] if k == 'part' else [i.id.value] if k == 'label' else ())
                if (n := net_of(e, q))), None)
    if not supply and not any(isinstance(i, GlobalLabel) for i in labels):
        name = _free_name(e, name or re.sub(r'\W+', '_', re.sub(r'^Net-\((.*)\)$', r'\1', net or 'NET')).strip('_'), net, target)

    def off(p, goes):
        """The way off what of that side is right at a point: a pin, a sheet's pin, its port"""
        for r, i, k in things:
            if r == p and sides[id(i)] == goes:
                ways = [q.out for q in Part(e.document, source.sheet, i).pins if q.at == p] if k in ('part', 'power') else [EDGES.get(q.side) for q in i.pins if mm(q.position) == p] if k == 'fixed' else [
                    tuple(-v for v in WAY[i.spin_style])] if isinstance(i, HierarchicalLabel) else []
                if way := next((w for w in ways if w and any(w)), None):
                    return way
        return 1, 0
    # Pieces of each side, and one label or symbol for each piece that has none: where it was cut
    made, seen = [], set()
    cuts = {p: [q for q, _ in wire.edges[p] if best[q] != best[p]] for p in group}
    keep = {p: {(q, k) for q, k in wire.edges[p] if best[q] == best[p]} for p in group}
    terminals = {p for p, *_ in things}
    both = {p for p in terminals if len({side[id(i)] for q, i, _ in things if q == p} - {None}) > 1}  # a pin that goes on one that stays
    for p in both:
        made.append((not best[p], None, None, p, off(p, not best[p])))
    for start in sorted(group):
        if start in seen:
            continue
        piece, todo = {start}, [start]
        while todo:
            for q, _ in keep[todo.pop()]:
                if q not in piece:
                    piece.add(q)
                    todo.append(q)
        seen |= piece
        goes = best[start]
        has = [i for p, i, k in things if p in piece and sides[id(i)] == goes and (k == 'power' and i is not None and supply is not None and names_net(
            Part(e.document, source.sheet, i)) or k == 'label' and isinstance(i, GlobalLabel) and named(i) == name)]
        # where the wire led to the other side: the longest way left, as there is room for a label
        open_ = sorted(((-math.dist(p, q), p, q) for p in piece for q in cuts[p]), key=lambda c: (c[1] not in terminals, c))
        stub = None
        if not has:
            if open_:
                long, p, q = open_[0]
                long = -long
                way = (round((q[0] - p[0]) / long), round((q[1] - p[1]) / long))
                ends = [(round(p[0] + way[0] * l, 4), round(p[1] + way[1] * l, 4)) for l in (2.54, 1.27, 3.81, 5.08) if l <= long / 2]
                end = next((q for q in ends if not any(touches(q, *l) for k, l in wire.lines.items() if l[0] not in group)), p)  # an end on a wire that crosses would join it
                stub = p, end
            else:  # the two touch: a pin on a pin
                p = end = next(q for q in piece if q in both) if both & piece else start
                way = off(p, goes)
            if supply is not None:
                item = SchematicSymbolInstance(proto=supply.proto)
                item.proto.id.value = str(uuid.uuid4())
                item.reference = e.next_power()
                dx, dy = end[0] - (pin := Part(e.document, source.sheet, supply).pins[0].at)[0], end[1] - pin[1]
                shifted(item.proto, round(dx * 1e6), round(dy * 1e6))
                area = tuple(v + d for v, d in zip(source.boxes[supply.id.value], (dx, dy, dx, dy)))
            else:
                item, area = None, None
            made.append((goes, item, area, end, way))
            if stub and stub[0] != stub[1]:
                made.append((goes, stub, next(k for q, k in wire.edges[stub[0]] if q == open_[0][2]), None, None))
        # What led only to a cut goes
        bare = [p for p in piece if cuts[p]]
        while bare:
            p = bare.pop()
            if p not in terminals and not (stub and p == stub[0]) and len(keep[p]) == 1:
                (q, k), = keep[p]
                keep[p] = set()
                keep[q].discard((p, k))
                bare.append(q)
    # The wires: whole ones stay what they are, others in pieces
    gone = []
    for key in {k for p in group for _, k in wire.edges[p]}:
        line, on = source.items[key], wire.on[key]
        runs = []
        for p, q in zip(on, on[1:]):
            if best[p] == best[q] and (q, key) in keep[p]:
                if runs and runs[-1][2] == p and runs[-1][0] == best[p]:
                    runs[-1][2] = q
                else:
                    runs.append([best[p], p, q])
        if len(runs) == 1 and runs[0][1:] == [on[0], on[-1]]:
            if runs[0][0]:
                gone.append(line)
            continue
        source.drop(line)
        for goes, a, b in runs:
            piece = source.line(a, b, line)
            if goes:
                gone.append(piece)
        stubs = [m for m in made if m[2] == key and m[3] is None]
        for goes, (a, b), *_ in stubs:
            piece = source.line(a, b, line)
            if goes:
                gone.append(piece)
    for goes, item, area, end, way in made:
        if end is None:
            continue
        if item is not None:
            source.add(item, area)
        else:
            item = source.label(GlobalLabel, name, end, way)
            e.nets_of[item.id.value] = net
        if goes:
            gone.append(item)
    gone += [i for _, i, _ in things if sides[id(i)]]
    e.changes.append(f'cut between the sheets {source.sheet.name!r} and {target.sheet.name!r}: ' + (supply.value if supply is not None else name))
    return gone


def net_of(e, key):
    """The net that a pin, label or wire of this id was on before the block, or is made for"""
    return e.nets_of.get(key)


def _free_name(e, name, net, target):
    """A name for the global labels that hold a net together, one for each net: this, or one like it if another net has it for its own there or everywhere"""
    if net in e.published:
        return e.published[net]
    taken = {named(i) for d in every_drawn(e) for i in d.of(*LABELS) if (isinstance(i, GlobalLabel) or d is target) and (net is None or net_of(e, i.id.value) != net)}
    taken |= {i.value for d in every_drawn(e) for i in d.of(SchematicSymbolInstance) if i.reference.startswith('#')} | {*e.published.values()}
    name = next(n for n in itertools.chain([name], (f'{name}_{i}' for i in itertools.count(2))) if n not in taken)
    e.published[net or name] = name
    return name


def _keep_names(e, source, target, taken):
    """A name that holds a net together on one sheet doesn't on two: where labels of one name part, a global one on each side"""
    going, staying = collections.defaultdict(list), collections.defaultdict(list)
    for i in taken:
        if isinstance(i, LocalLabel):
            going[named(i)].append(i)
    for i in source.of(*LABELS):
        staying[named(i)].append(i)
    for text in going.keys() & staying.keys():
        net, here = net_of(e, going[text][0].id.value), staying[text]
        there = [i for i in taken if isinstance(i, GlobalLabel) and named(i) == text]
        name = text if there or any(isinstance(i, GlobalLabel) for i in here) else _free_name(e, text, net, target)
        if not there:
            old = min(going[text], key=lambda i: i.id.value)
            new = GlobalLabel()
            new.proto.text.CopyFrom(old.proto.text)
            new.proto.id.value, new.position, new.text.value = str(uuid.uuid4()), old.position, name
            new.spin_style = SPIN[off_end([box2(l) for l in taken if isinstance(l, SchematicLine)], mm(old.position), WAY[old.spin_style])]
            new.proto.shape, new._area = st.SLSH_BIDI, rough(new)
            e.nets_of[new.id.value] = net
            taken[taken.index(old)] = new
        if not any(isinstance(i, GlobalLabel) for i in here):
            if local := [i for i in here if isinstance(i, LocalLabel)]:
                source.exchange(_loose(source, local), GlobalLabel).text.value = name
            else:  # only its port: a global label at the same point
                at, way = mm(here[0].position), WAY[here[0].spin_style]
                e.nets_of[source.label(GlobalLabel, name, at, (-way[0], -way[1])).id.value] = net


def _loose(d, labels):
    """Of labels the one that best takes a flag: at the end of a wire, where it can point off it"""
    ends = collections.Counter(p for l in d.of(SchematicLine) for p in box2(l))
    return min(labels, key=lambda i: (ends[mm(i.position)] != 1, mm(i.position)))


def _put(e, source, target, items, at):
    """Puts the items on the other sheet, all by one offset: to `at`, else where they were if that is free, else to the nearest free place"""
    if not items:
        raise Problem('nothing to take to another sheet there')
    areas = [i._area for i in items if not isinstance(i, Group)]
    x1, y1, x2, y2 = (f(a[k] for a in areas) for k, f in enumerate((min, min, max, max)))
    used = [*target.boxes.values()]
    if at is None:
        sizes = [target.page] + [(w, h) for n in SIZES for w, h in [_paper(n)] if target.new and w > target.page[0]]
        for size in sizes:
            try:
                at = nearest_free([(b[0] - 5.08, b[1] - 5.08, b[2] + 5.08, b[3] + 5.08) for b in used], x2 - x1, y2 - y1, size, (0, 0) if target.new else (x1, y1))[:2]
                target.page = size
                break
            except Problem as problem:
                last = problem
        else:
            raise Problem(f'{last} {target.sheet.name!r}: say where with `at=`')
    dx, dy = (round((a - b) / 2.54) * 2.54 for a, b in zip(at, (x1, y1)))
    holds = lambda page: x2 + dx <= page[0] - 10 and y2 + dy <= page[1] - 10
    if not holds(target.page):  # placed there by `at`
        target.page = next((p for p in map(_paper, SIZES) if target.new and p[0] > target.page[0] and holds(p)), target.page)
        if not holds(target.page):
            e.changes.append(f'! what goes to {target.sheet.name!r} reaches {x2 + dx:.0f},{y2 + dy:.0f}, off its page of {target.page[0]:g} x {target.page[1]:g} mm')
    counts = collections.Counter(type(i).__name__ for i in items)
    for i in items:
        shifted(i.proto, round(dx * 1e6), round(dy * 1e6))
        target.add(i, tuple(v + d for v, d in zip(i._area, (dx, dy, dx, dy))))
    refs = sorted({i.reference for i in items if isinstance(i, SchematicSymbolInstance) and not i.reference.startswith('#')}, key=natural)
    e.changes.append(f'to the sheet {target.sheet.name!r}, by {dx:g},{dy:g}: ' + ', '.join(spans(refs)) + ' with ' * bool(refs) + ', '.join(
        f'{n} {word}' for word, n in (('wires and lines', counts['SchematicLine']), ('labels', sum(counts[k.__name__] for k in LABELS)), (
            'power symbols', sum(isinstance(i, SchematicSymbolInstance) and i.reference.startswith('#') for i in items))) if n))


def _paper(name):
    from kipy.proto.common.types.base_types_pb2 import PageSize
    return PAGES[getattr(PageSize, f'PS_{name}')]


# Through sheet pins

def sheet_pins(e, names, sheets, wires):
    every = every_drawn(e)
    files = collections.Counter(s.filename for *_, s in e.document.sheets())
    asked = [drawn(e, s) for s in sheets or ()]
    supplies = {i.value for d in every for i in d.of(SchematicSymbolInstance) if i.reference.startswith('#')}
    there = collections.defaultdict(lambda: collections.defaultdict(list))  # {name: {sheet_key: [label]}}
    for d in every:
        for i in d.of(*LABELS):
            if isinstance(i, GlobalLabel) or d in asked:
                there[named(i)][d.key].append(i)
    found = {}
    for pattern in names or [None]:
        slashed = pattern and pattern.replace('/', '{slash}')
        hits = [slashed] if slashed in there else [n for n in there if fnmatch.fnmatchcase(n, slashed)] if pattern else [
            n for n, on in there.items() if n not in supplies and any(isinstance(i, GlobalLabel) for ls in on.values() for i in ls)]
        if pattern and not hits:
            raise Problem(f'no global label {pattern!r}' if not asked else f'no label {pattern!r} on ' + ', '.join(repr(d.sheet.name) for d in asked))
        for n in hits:
            if missing := [d.sheet.name for d in asked if d.key not in there[n]]:
                raise Problem(f'no label {n!r} on the sheet {", ".join(map(repr, missing))}: put one where the net is first, `e.label({n!r}, PIN)`')
            found[n] = there[n]
    joins = collections.defaultdict(list)  # {sheet_key of the parent: [Net]}
    inside = 0
    for name in sorted(found, key=natural):
        on = found[name]
        for key in on:
            for n in range(1, len(key) + 1):
                if key[:n] in e.drawn and files[e.drawn[key[:n]].sheet.filename] > 1:
                    raise Problem(f'{name!r} is on the sheet {e.drawn[key].sheet.name!r}, whose file is used several times (or that of a sheet above it): not done here')
        top = tuple(a[0] for a in itertools.takewhile(lambda a: len(set(a)) == 1, zip(*on)))
        if not top:
            raise Problem(f'{name!r} is on sheets that have none above them all: no sheet pin leads there')
        inside += len(on) == 1
        for key, labels in on.items():
            d = drawn(e, e.drawn[key].sheet)
            globals_ = [i for i in labels if isinstance(i, GlobalLabel)]
            if key == top:
                for i in globals_:
                    d.exchange(i, LocalLabel)
            elif globals_:
                for i in globals_:
                    d.exchange(i, HierarchicalLabel)
            elif not any(isinstance(i, HierarchicalLabel) for i in labels):
                d.exchange(_loose(d, labels), HierarchicalLabel)
        children = {key[:n] for key in on for n in range(len(top) + 1, len(key) + 1)}
        for parent in sorted({c[:-1] for c in children}, key=len):
            joins[parent].append(Net(name, [c[-1] for c in children if c[:-1] == parent], parent in on, parent != top and parent not in on))
    for parent, nets in joins.items():
        _join(e, drawn(e, e.drawn[parent].sheet), nets, wires)
    e.changes.append(f'{len(found)} net{"s" * (len(found) > 1)} led by sheet pins and hierarchical labels' + f', {inside} of them by local labels only, as they are on one sheet' * bool(inside))


class Net:
    """What of a net is to be joined on a sheet. `boxes`: ids of the sheet symbols that get a pin; `own`: the sheet has labels of it itself; `port`: it goes
    on to the sheet above. `slots` {id of a box: (side, y)}"""

    def __init__(self, name, boxes, own, port):
        self.name, self.boxes, self.own, self.port, self.slots = name, boxes, own, port, {}


LEFT, RIGHT = SheetSide.SHS_LEFT, SheetSide.SHS_RIGHT


def _join(e, d, nets, most):
    """Pins on the sheet symbols, and what joins them: wires where all ends face the space between two columns of sheets, else a short wire with a label
    at each. New sheets are made as large as their pins need, and moved apart; others stay, and get their pins where there is room"""
    boxes = {i: d.items[i] for n in nets for i in n.boxes}
    fresh = {i for i, s in boxes.items() if not s.pins and i not in d.at_first}
    # pins that are there: the net has one already
    for n in nets:
        n.have = [i for i in n.boxes if any(named(p) == n.name for p in boxes[i].pins)]
        n.boxes = [i for i in n.boxes if i not in n.have]
    nets = [n for n in nets if n.boxes]
    own = {named(i) for i in d.of(*LABELS)}
    area = {i: (*mm(s.position), *mm(s.size)) for i, s in boxes.items()}
    # Columns of new sheets, as they were put
    columns = []
    for i in sorted(fresh, key=lambda i: area[i][0]):
        if columns and area[i][0] < max(area[j][0] + area[j][2] for j in columns[-1]):
            columns[-1].append(i)
        else:
            columns.append([i])
    for c in columns:
        c.sort(key=lambda i: area[i][1])
    column = {i: k for k, c in enumerate(columns) for i in c}
    for n in nets:
        ks = sorted({column.get(i, -9) for i in n.boxes})
        n.wired = not (n.own or n.port or n.have) and 1 < len(n.boxes) <= most and len(ks) == 2 and ks[0] >= 0 and ks[1] == ks[0] + 1
        n.gap = ks[0]
    for n in nets:
        if n.own is False and not n.wired and not n.port and n.name in own:  # another net of this sheet has that name for its own
            n.label = next(f'{n.name}_{k}' for k in itertools.count(2) if f'{n.name}_{k}' not in own)
        else:
            n.label = n.name
    as_put, close = area, False
    while True:  # where there is no room: the columns side by side, then with fewer wires
        area = dict(as_put)
        _slots(nets, columns, area, boxes)
        tangled = _tracks(nets, len(columns))
        no_good = [tangled] if tangled else _spread(d, nets, columns, area, boxes, close)
        if not no_good:
            break
        if not tangled and not close:
            close = True
            continue
        close = False
        for n in no_good:
            n.wired = False
    _old_slots(d, nets, boxes, fresh)
    for i in boxes:
        s = boxes[i]
        if i in fresh:
            s.position, s.size = vec(area[i][:2]), vec(area[i][2:])
            titled(s)
            d.boxes[i] = rough(s)
        pins = [*s.pins]
        for n in nets:
            if i in n.slots:
                side, y = n.slots[i]
                p = SheetPin()
                p.proto.id.value = str(uuid.uuid4())
                x, w = mm(s.position)[0], mm(s.size)[0]
                p.text.value, p.side, p.position, p.shape = n.name, side, vec((x + w * (side == RIGHT), y)), _shape(e, d, i, n.name)
                p.spin_style = st.SLSS_LEFT if side == RIGHT else st.SLSS_RIGHT
                p.text.attributes.size = vec((1.27, 1.27))
                pins.append(p)
        s.pins = pins
        if i not in fresh:
            d.changed[i] = s
    for n in nets:
        ends = {i: (mm(boxes[i].position)[0] + mm(boxes[i].size)[0] * (side == RIGHT), y, side) for i, (side, y) in n.slots.items()}
        if n.wired:
            x = max(area[i][0] + area[i][2] for i in columns[n.gap]) + n.room + n.track * PITCH
            ys = sorted({y for _, y, _ in ends.values()})
            if len(ys) == 1:
                d.line((min(p[0] for p in ends.values()), ys[0]), (max(p[0] for p in ends.values()), ys[0]), bus=is_bus(n.name))
                continue
            for px, y, _ in ends.values():
                d.line((px, y), (x, y), bus=is_bus(n.name))
            for a, b in zip(ys, ys[1:]):
                d.line((x, a), (x, b), bus=is_bus(n.name))
            continue
        for k, (px, y, side) in enumerate(ends.values()):
            way = (1, 0) if side == RIGHT else (-1, 0)
            end = round(px + way[0] * 2 * PITCH, 4), y
            d.line((px, y), end, bus=is_bus(n.name))
            d.label(HierarchicalLabel if n.port and not k else LocalLabel, n.label, end, way)
    e.changes.append(f'on the sheet {d.sheet.name!r}: ' + ', '.join(f'{sum(i in n.slots for n in nets)} pins on {s.name_field.text.value!r}' for i, s in boxes.items()) +
                     f'; {sum(n.wired for n in nets)} nets with wires, {sum(not n.wired for n in nets)} with a label at each pin')


def _shape(e, d, i, name):
    """That of the label on the sheet itself"""
    child = e.drawn.get((*d.key, i))
    return next((l.shape for l in child.of(HierarchicalLabel) if named(l) == name), st.SLSH_BIDI) if child else st.SLSH_BIDI


def _slots(nets, columns, area, boxes):
    """Sides and heights of the pins on new sheets: first those with wires, across from each other, then the others, as many on the left as on the right"""
    for n in nets:
        n.slots = {}
    top = {}
    for k, c in enumerate(columns):
        for i in c:
            wired = {side: [n for n in nets if n.wired and i in n.boxes and n.gap == gap] for side, gap in ((LEFT, k - 1), (RIGHT, k))}
            rest = [n for n in nets if not n.wired and i in n.boxes]
            half = max(0, min(len(rest), (len(rest) + len(wired[RIGHT]) - len(wired[LEFT]) + 1) // 2))
            kin = [re.sub(r'\d+', '', n.name) for n in rest]  # what belongs together, such as in0 to in7, on one side, if that is not much worse
            half = min((k for k in range(len(rest) + 1) if k in (0, len(rest)) or kin[k - 1] != kin[k]), key=lambda k: abs(k - half), default=0)
            count = {}
            for side, others in (LEFT, rest[:half]), (RIGHT, rest[half:]):
                partner = lambda n: min(((column_of(columns, j), columns[column_of(columns, j)].index(j)) for j in n.boxes if j != i), default=(0, 0))
                its = sorted(wired[side], key=lambda n: (partner(n), nets.index(n)))
                y = 1
                for n in its:
                    n.slots[i] = side, y
                    y += 1
                y += bool(its and others)
                for n in others:
                    n.slots[i] = side, y
                    y += 1
                count[side] = y, max([len(shown(n.name)) for n in [*its, *others]], default=0)
            x, y0, w, h = area[i]
            area[i] = (x, y0, max(w, math.ceil((CHAR * sum(m for _, m in count.values()) + 7.62) / 2.54) * 2.54), max(h, max(y for y, _ in count.values()) * PITCH))
    # one below the other, then heights on the sheet
    for c in columns:
        floor = -math.inf
        for i in c:
            x, y, w, h = area[i]
            y = round(max(y, floor) / 2.54) * 2.54
            area[i] = x, y, w, h
            floor = y + h + 12.7
    for n in nets:
        n.slots = {i: (side, round(area[i][1] + y * PITCH, 4)) for i, (side, y) in n.slots.items()}


def column_of(columns, i):
    return next((k for k, c in enumerate(columns) if i in c), -1)


def _tracks(nets, count):
    """Which upright of a space each wire takes, counted from its left: `n.track`. At one height the wire from the left must end before the one from the right
    begins. Returns a net for which that can't be"""
    for gap in range(count - 1):
        here = [n for n in nets if n.wired and n.gap == gap and len({y for _, y in n.slots.values()}) > 1]
        left = {n: {y for side, y in n.slots.values() if side == RIGHT} for n in here}
        right = {n: {y for side, y in n.slots.values() if side == LEFT} for n in here}
        straight = {y for n in nets if n.wired and n.gap == gap and n not in here for _, y in n.slots.values()}
        if bad := next((n for n in here if (left[n] | right[n]) & straight), None):
            return bad
        before = {n: {m for m in here if m is not n and left[m] & right[n]} for n in here}
        order = []
        while len(order) < len(here):
            free = [n for n in here if n not in order and not before[n] - set(order)]
            if not free:
                return max((n for n in here if n not in order), key=lambda n: len(before[n]))
            order.append(min(free, key=lambda n: (-min(left[n]) if min(left[n]) < min(right[n]) else min(left[n]), nets.index(n))))
        for k, n in enumerate(order):
            n.track = k
        for n in nets:
            if n.wired and n.gap == gap and n not in here:
                n.track = 0
    return None


def _spread(d, nets, columns, area, boxes, close):
    """Moves the columns apart, as far as the wires and labels between them need, and all to where there is room. Returns nets that must do without wires for
    that"""
    text = lambda k, side: max([2 * PITCH + CHAR * len(shown(n.label)) for n in nets if not n.wired for i in columns[k] if n.slots.get(i, (None,))[0] == side], default=0)
    if not columns:
        return
    least = math.ceil((12.7 + text(0, LEFT)) / 2.54) * 2.54
    for k, c in enumerate(columns):
        x = least if close and k else max(min(area[i][0] for i in c), least)
        for i in c:
            area[i] = (x, *area[i][1:])
        tracks = max([n.track + 1 for n in nets if n.wired and n.gap == k], default=0)
        room = math.ceil((text(k, RIGHT) + 2 * PITCH) / 2.54) * 2.54
        for n in nets:
            if n.gap == k:
                n.room = room
        ahead = text(k + 1, LEFT) if k + 1 < len(columns) else 0
        least = max(area[i][0] + area[i][2] for i in c) + room + tracks * PITCH + math.ceil((ahead + PITCH) / 2.54) * 2.54
    # Then each, with those it has wires to, to the nearest place that is free
    taken = [b for k, b in d.boxes.items() if column_of(columns, k) < 0]
    own = {i: (area[i][0] - text(k, LEFT) - 1.27, area[i][1] - 3.81, area[i][0] + area[i][2] + text(k, RIGHT) + 1.27, area[i][1] + area[i][3] + 3.81)
           for k, c in enumerate(columns) for i in c}
    groups = [{i} for i in own]
    for n in nets:
        if n.wired:
            joined = [g for g in groups if g & {*n.boxes}]
            groups = [g for g in groups if g not in joined] + [set().union(*joined)]
    for g in sorted(groups, key=lambda g: min((area[i][0], area[i][1]) for i in g)):
        x1, y1, x2, y2 = (f(own[i][k] for i in g) for k, f in enumerate((min, min, max, max)))
        try:
            x, y, *_ = nearest_free(taken, x2 - x1, y2 - y1, d.page, (x1, y1), corner=True)
        except Problem:
            if wires := [n for n in nets if n.wired and g & {*n.boxes}]:  # each for itself may do
                return wires
            raise Problem(f'no room on the sheet {d.sheet.name!r} ({d.page[0]:g} x {d.page[1]:g} mm) for the new sheets ' + ', '.join(sorted(boxes[i].name_field.text.value for i in g)) +
                          f': with their pins and labels they take {x2 - x1:.0f} x {y2 - y1:.0f} mm. Take more to other sheets, or a larger page first') from None
        dx, dy = (math.ceil((a - b) / 2.54 - 1e-6) * 2.54 for a, b in ((x, x1), (y, y1)))
        taken.append((x1 + dx, y1 + dy, x2 + dx, y2 + dy))
        for i in g:
            area[i] = (area[i][0] + dx, area[i][1] + dy, *area[i][2:])
        for n in nets:
            n.slots = {i: (side, round(y + dy * (i in g), 4)) for i, (side, y) in n.slots.items()}


def _old_slots(d, nets, boxes, fresh):
    """Places for pins on sheets that were there: where neither the pin nor its wire and label lie on anything"""
    for i, s in boxes.items():
        its = [n for n in nets if i in n.boxes]
        if i in fresh or not its:
            continue
        (x, y), (w, h) = mm(s.position), mm(s.size)
        used = {(p.side, mm(p.position)[1]) for p in s.pins}
        others = [b for k, b in d.boxes.items() if k != i]
        reach = max(2 * PITCH + CHAR * len(shown(n.label)) for n in its) + 1.27
        first = math.ceil((y + 1.27) / PITCH) * PITCH
        places = []
        tall = h
        while len(places) < len(its):
            places = [(side, round(v, 4)) for side in (LEFT, RIGHT) for v in (first + k * PITCH for k in range(int((y + tall - 1.27 - first) / PITCH + 1e-6) + 1))
                      if not any(u == side and abs(v - q) < 1.27 for u, q in used)
                      and not any(meet((x - reach, v - 1, x - 0.1, v + 1) if side == LEFT else (x + w + 0.1, v - 1, x + w + reach, v + 1), b) for b in others)]
            if len(places) < len(its):
                tall += PITCH
                if tall > h + 100 * PITCH or any(meet((x, y + h + 0.1, x + w, y + tall + 2.54), b) for b in others):
                    raise Problem(f'no room for {len(its)} more pins on the {describe_sheet(s)}: what is beside or below it is in the way. Move that first')
        s.size = vec((w, tall))
        s.filename_field.text.position = vec((mm(s.filename_field.text.position)[0], mm(s.filename_field.text.position)[1] + (tall - h) * (mm(s.filename_field.text.position)[1] > y + h / 2)))
        for n, place in zip(its, places):
            n.slots[i] = place


# The block's end

def finish(e):
    """Sends what differs from the sheets as KiCad has them, those above first"""
    if e.edits or e.updated or e.removed or any(not isinstance(i, SheetSymbol) for _, i in e.created):
        raise Problem('nothing done: `to_sheet` and `sheet_pins` in a block without other edits, but for `new_sheet`')
    made = {i.id.value for _, i in e.created}
    for d in sorted(e.drawn.values(), key=lambda d: len(d.key)):
        for key, item in d.at_first.items():
            if d.items.get(key) is not item:
                e.delete(item, d.scope)
        for item in d.changed.values():
            if item.id.value in d.at_first:
                e.update(item, d.scope)
        for item in sorted((i for k, i in d.items.items() if d.at_first.get(k) is not i and k not in made), key=lambda i: isinstance(i, Group)):
            e.create(item, d.scope, say=False)
            if isinstance(item, LABELS):
                e.placed_on.setdefault(d.key, set()).add(item.id.value)


def pages(e):
    """New sheets as large as what is on them. That is a setting, no part of the undo step; but with the sheet it goes too"""
    for d in e.drawn.values():
        if d.new and d.page != (297, 210):
            settings = d.scope.get_page_settings()
            settings.page_size = next(k for k, v in PAGES.items() if v == d.page)
            d.scope.set_page_settings(settings)
