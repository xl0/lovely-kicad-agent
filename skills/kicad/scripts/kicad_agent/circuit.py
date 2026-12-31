"""What a schematic joins: its nets as sets of pins, compared whatever their names, and its wires as they run from point to point."""
import collections
import math

from kipy.proto.schematic import schematic_types_pb2 as st
from kipy.schematic_types import BusEntry, GlobalLabel, HierarchicalLabel, LocalLabel, SchematicLine, SchematicSymbolInstance, SheetSymbol

from .schematic import Part, mm, natural, sheet_key


def circuit(document):
    """{frozenset of pins, as 'U1.3': the net's name}: a pin that is joined to nothing is alone. One that several units share, such as a supply's,
    is a pin of each, 'U2A.7' and 'U2B.7', as one may be joined and another not."""
    document.nets(fresh=True)
    found = collections.defaultdict(set)
    for part in document.parts():
        for name, pin in named_pins(part):
            found[pin.net or '', '' if pin.net else name].add(name)
    return {frozenset(group): net for (net, _), group in sorted(found.items())}


def named_pins(part):
    """[(name in `circuit`, Pin)] of a placed unit"""
    drawn = [(c.unit or 0, getattr(c.item, 'number', None)) for c in part.item.definition.items]
    letters, n = '', part.unit
    while n > 0:
        n, i = divmod(n - 1, 26)
        letters = chr(ord('A') + i) + letters
    shared = {number for unit, number in drawn if unit != part.unit} if max((u for u, _ in drawn), default=0) > 1 else ()
    return [(f'{part.ref}{letters}.{p.number}' if p.number in shared else str(p), p) for p in part.pins]


def compare(before, after):
    """What is joined otherwise, a line each; nothing if every net joins the pins it did, whatever its name."""
    every = [{p for pins in c for p in pins} for c in (before, after)]
    before, after = ({pins: net for pins, net in c.items() if pins not in other} for c, other in ((before, after), (after, before)))  # a number drawn twice may be in two
    was, now = ({p: (net, pins) for pins, net in c.items() for p in pins} for c in (before, after))
    some = lambda pins: ' '.join(sorted(pins, key=natural)[:8]) + f' ... ({len(pins)} pins)' * (len(pins) > 8)
    lines = [f'{word}: {some(pins)}' for word, pins in (('gone', every[0] - every[1]), ('new', every[1] - every[0])) if pins]
    for one, other, words in (before, now, '{} came apart: '), (after, was, 'joined in {}: '):
        for pins, net in sorted(one.items(), key=lambda i: natural(i[1])):
            parts = collections.defaultdict(set)
            for p in pins & other.keys():
                parts[other[p]].add(p)
            if len(parts) > 1:
                lines.append(words.format(net or some(pins)) + ' | '.join(f'{some(ps)} ({n or "no net"})' for (n, _), ps in sorted(parts.items(), key=lambda i: -len(i[1]))))
    return lines


def put_back(document, sheets):
    """Without a window, where there is no undo: every sheet as it was read, [(scope, items)]"""
    edits = []
    for scope, items in sheets:
        now, was = ({i.id.value: i for i in some} for some in (scope.get_items(), items))
        for order, command, some in ((0, scope.remove_command, [i.id for k, i in now.items() if k not in was]),
                                     (1, scope.update_command, [scope._item_from_message(i._as_read) for k, i in was.items() if k in now and now[k]._as_read != i._as_read]),
                                     (2, scope.create_command, [scope._item_from_message(i._as_read) for k, i in was.items() if k not in now])):
            if some:
                edits.append((order, command(some)))
    return document.api.apply_edits([request for _, request in sorted(edits, key=lambda e: e[0])], 'Take back')


class Wiring:
    """What the wires, or the buses, of a sheet join. `edges` {point: [(point, wire's id)]}; `of` {point: its group}, `groups` [set of points]. `points` are
    those of pins, labels and the like: what lies on a wire is joined to it. Wires that only cross are not."""

    def __init__(self, lines, points=()):
        self.lines = {i.id.value: (mm(i.start), mm(i.end)) for i in lines}
        across, up = collections.defaultdict(set), collections.defaultdict(set)
        for p in {*points, *(q for l in self.lines.values() for q in l)}:
            across[p[1]].add(p)
            up[p[0]].add(p)
        every = set().union(*across.values()) if across else set()
        self.edges, self.on = {p: [] for p in every}, {}
        for key, (a, b) in self.lines.items():
            near = across[a[1]] if a[1] == b[1] else up[a[0]] if a[0] == b[0] else every
            on = sorted((p for p in near if touches(p, a, b)), key=lambda p: math.dist(a, p))
            self.on[key] = on
            for p, q in zip(on, on[1:]):
                self.edges[p].append((q, key))
                self.edges[q].append((p, key))
        self.groups, self.of = [], {}
        for p in every:
            if p not in self.of:
                group = {p, *self.ways(p)}
                self.groups.append(group)
                self.of.update(dict.fromkeys(group, len(self.groups) - 1))

    def ways(self, start):
        """{point: (the point before it, by which wire)} for all that is joined to `start`, by the fewest wires"""
        found, todo = {}, collections.deque([start])
        while todo:
            p = todo.popleft()
            for q, key in self.edges.get(p, ()):
                if q != start and q not in found:
                    found[q] = p, key
                    todo.append(q)
        return found


class Joined:
    """What the sheet of a block joins, by its wires, by names and by the nets there are: as it was, with all that the block makes but its wires; after the block, as it is.
    What is new at a place joins what is there, but for the ends of the block's wires: `join` says so. `things` {point: [(kind, in words, made by the block)]}: where something
    connects, kind 'pin', 'power' or 'label', nothing for the end of a wire."""

    def __init__(self, edit, drawn=()):
        """`drawn`: the wires that the block draws, each a list of corners"""
        document, scope, key, made = edit.document, edit._scope, sheet_key(edit.sheet), {}
        every = {i.id.value: i for i in scope.get_items()}
        on_net, nets = document.net_pins() if edit._open else {}, document.nets()
        if edit._open:
            made = {i.id.value: i for s, i in (*edit.new.values(), *edit.created) if s is scope}
            every |= {i.id.value: i for s, i in (*edit.touched.values(), *edit.updated.values()) if s is scope} | made
            every = {k: i for k, i in every.items() if k not in edit.removed and not (k in made and isinstance(i, SchematicLine))}
        self.things, self._up, links, pins = {}, {}, [], []  # links: [(what is at a point, (kind, name) of what else is joined to it)]

        def add(p, i, kind, words, id, name=None):
            there = self.things.setdefault(p, [])
            at = (p, len(there)) if i.id.value in made else p  # what is new is apart at first
            there.append((kind, words, i.id.value in made))
            if kind == 'pin':
                pins.append((at, words if words != 'bus entry' else id))
            if name:
                links.append((at, name))
            was(at, id)

        def was(at, id):
            if (net := nets.get((key, id))) and not net.startswith('unconnected-'):
                links.append((at, ('net', net)))
        for i in every.values():
            if isinstance(i, (LocalLabel, GlobalLabel, HierarchicalLabel)):
                add(mm(i.position), i, 'label', f'label {i.text.value!r}', i.id.value, ('global' if isinstance(i, GlobalLabel) else 'local', i.text.value))
            elif isinstance(i, SchematicSymbolInstance):
                part = Part(document, edit.sheet, i)
                for pin in part.pins:
                    if part.power:
                        add(pin.at, i, 'power', part.value, pin.id, None if part.lib.endswith(':PWR_FLAG') else ('global', part.value))
                    else:
                        add(pin.at, i, 'pin', str(pin), pin.id)
            elif isinstance(i, SheetSymbol):
                for pin in i.pins:
                    add(mm(pin.position), i, 'pin', f'sheet pin {pin.text.value!r}', pin.id.value)
            elif isinstance(i, BusEntry):
                for p in mm(i.position), mm(i.position + i.size):
                    add(p, i, 'pin', 'bus entry', i.id.value)
        lines = [i for i in every.values() if isinstance(i, SchematicLine)]
        self.buses, wires = [(mm(i.start), mm(i.end)) for i in lines if i.type == st.SLT_BUS], [i for i in lines if i.type == st.SLT_WIRE]
        for i in wires:
            for p in mm(i.start), mm(i.end):
                self.things.setdefault(p, [])
            was(mm(i.start), i.id.value)
        self._drawn = collections.Counter(p for line in drawn for ends in zip(line, line[1:]) for p in ends)
        self._wiring = Wiring(wires, [p for p, there in self.things.items() if not there or not all(made for *_, made in there)])
        self._lines = collections.defaultdict(list), collections.defaultdict(list)  # the points with one x, with one y
        self._at = {}  # {point: all that is there, joined or not}
        for p in {*self.things, *self._drawn}:
            for axis in 0, 1:
                self._lines[axis][p[axis]].append(p)
            old = [self._wiring.of[p]] if p in self._wiring.of else {self._wiring.of[a] for a, b in self._wiring.lines.values() if touches(p, a, b)}
            self._at[p] = [*old, *((p, n) for n, (*_, new) in enumerate(self.things.get(p, ())) if new)] or [(p, 0)]
            if p not in self._drawn:
                self.join(p)
        for at, name in links:
            if name[0] != 'net' or not edit._open or not (edit.removed or edit.updated or edit.touched):  # else the block may have parted what was one
                self._up[self._root(at)] = self._root(name)
        self._names = {at for at, name in links if not name[1].startswith('Net-(')}
        self._pins = pins + [(at, str(pin)) for at, (kind, net) in links if kind == 'net' for pin in on_net.get(net, ())]

    def _root(self, k):
        k = self._wiring.of.get(k, k)
        while self._up.get(k, k) != k:
            k = self._up[k]
        return k

    def nets(self, p):
        """All that is at a point: one, if it is joined. The same for all points that are joined"""
        return {self._root(k) for k in self._at[p]}

    def join(self, *points):
        for p in points:
            for k in self._at[p]:
                self._up[self._root(k)] = self._root(self._at[points[0]][0])

    def one(self, *points):
        """Whether all that is there is joined"""
        return len(set().union(*map(self.nets, points))) == 1

    def by_wires(self, p, q):
        """Whether wires join them already"""
        return p == q or p in self._wiring.of and self._wiring.of[p] == self._wiring.of.get(q)

    def on(self, a, b):
        """The points on a wire along x or y"""
        axis = 0 if a[0] == b[0] else 1
        return [p for p in self._lines[axis].get(a[axis], ()) if touches(p, a, b)]

    def ways(self, p):
        """How many wires lead away from there"""
        return (len(self._wiring.edges[p]) if p in self._wiring.of else 2 * sum(isinstance(k, int) for k in self._at.get(p, ()))) + self._drawn[p]

    def pins(self, p):
        """Those of its net, here and elsewhere"""
        return {name for at, name in self._pins if self._root(at) in self.nets(p)}

    def named(self, p):
        """Whether its net has a name, by a label or a power symbol"""
        return any(self._root(at) in self.nets(p) for at in self._names)

    def is_pin(self, p):
        return any(kind != 'label' for kind, *_ in self.things.get(p, ()))

    def others(self, p):
        """Whether there is something that the block has not put there for its wires: a pin, a wire, or what was there before"""
        return self.ways(p) > self._drawn[p] or any(kind == 'pin' or not made for kind, _, made in self.things.get(p, ()))

    def on_bus(self, p):
        return any(touches(p, a, b) for a, b in self.buses)

    def is_open(self, p):
        """What waits for a wire: the end of one that leads to one pin at most, or a label at no pin or wire whose name no pin has"""
        return self.ways(p) < 2 and not self.is_pin(p) and not self.on_bus(p) and len(self.pins(p)) < (1 if self.named(p) else 2)

    def words(self, p):
        what = ' and '.join(dict.fromkeys(words for _, words, _ in self.things.get(p, ()))) or ('open end' if self.ways(p) == 1 else 'wire')
        return f'{what} at {p[0]:g},{p[1]:g}'


def touches(p, a, b):
    return abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) < 1e-3 and \
        min(a[0], b[0]) - 1e-4 <= p[0] <= max(a[0], b[0]) + 1e-4 and min(a[1], b[1]) - 1e-4 <= p[1] <= max(a[1], b[1]) + 1e-4


def off_end(wires, at, way):
    """The way off the end of a wire, if just one ends at the point, else `way`"""
    ends = [q for a, b in wires for p, q in ((a, b), (b, a)) if p == at]
    if len(ends) != 1 or (ends[0][0] == at[0]) == (ends[0][1] == at[1]):
        return way
    return tuple((v > w) - (v < w) for v, w in zip(at, ends[0]))
