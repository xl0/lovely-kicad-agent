"""What a schematic joins: its nets as sets of pins, compared whatever their names, and its wires as they run from point to point."""
import collections
import math

from .schematic import mm, natural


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


def touches(p, a, b):
    return abs((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])) < 1e-3 and \
        min(a[0], b[0]) - 1e-4 <= p[0] <= max(a[0], b[0]) + 1e-4 and min(a[1], b[1]) - 1e-4 <= p[1] <= max(a[1], b[1]) + 1e-4


def off_end(wires, at, way):
    """The way off the end of a wire, if just one ends at the point, else `way`"""
    ends = [q for a, b in wires for p, q in ((a, b), (b, a)) if p == at]
    if len(ends) != 1 or (ends[0][0] == at[0]) == (ends[0][1] == at[1]):
        return way
    return tuple((v > w) - (v < w) for v, w in zip(at, ends[0]))
