"""How near a new track or via comes to what is on the open board, by the board's rules (`boardio.Rules`), and where there is room for a
via. Millimetres. It is to find what KiCad's rule check finds, no less and no more: agent-loop/routing/test_room.py counts both."""
import collections
import functools
import heapq
import itertools
import math

from kipy.board_types import ArcTrack, BoardText, Pad, Track, Via, Zone
from kipy.proto.board import board_routing_rules_pb2 as rr, board_rules_pb2, board_types_pb2 as bt
from kipy.proto.common.commands import base_commands_pb2
from kipy.proto.common.types.base_types_pb2 import GFT_UNFILLED, RuleSeverity

from .boardio import EDGE, HOLE, MM, PAD, SHAPE, TRACK, VIA, Rules, arc_line, copperless, distance, exact, flat, hull, in_board, outline_of, pasted, shape_lines

EPSILON = 0.0005  # KiCad's rule check lets so much go
GRID, LEADS_GRID, PARTS_GRID, ROUND = 0.01, 0.05, 0.05, 0.005  # places for vias, for those whose track has a bend, and for parts are on them; KiCad takes round edges by so much too large
BESIDE, STEP = 2, 0.25  # so far along a track from its via the plane is looked for that carries its return current, at places so far apart
ANTIPAD = 0.6  # round a via: no plane is looked for there
STRIP = 0.25
FINE = 1  # squares with corners so far off are held against each pad of a part, larger ones against all together
NEAR = 2  # so far around a place for a part is looked for first, then twice as far
OUT, WAYS, LOOSE = 2, 0.1, 0.06  # a track is out of a part so far beyond its courtyard; looked for in steps of WAYS; what is LOOSE short of room still counts as free, as the steps miss it
WHOLE = 4000  # places: a track that gets to so many without being out is not shut in
SHUT = 25  # so many places with a pad shut in are looked at, then those have to do
EIGHT = [(math.cos(k * math.pi / 4), math.sin(k * math.pi / 4)) for k in range(8)]  # the ways a track with a bend goes
PASTE, BETTER, DETOUR = 0.1, 0.15, 0.5  # from a via's hole to a pad with solder paste, which runs into it: at least, and where that is no more than so much farther off
AHEAD = 5  # pads so far around are read along with those that are asked for
OTHERWISE = 'length)', 'skew)', 'uncoupled)', 'count)', 'path)', 'ratio)', 'depth)'  # kinds of rules that no place for a track or via breaks
BEYOND = "beyond the board's edge or too near to it"
PART = 'part'  # beside TRACK, VIA and PAD what a keep-out can forbid
THE_HOLE, HOLES, ITS_HOLE = 'the hole of ', 'hole to hole of ', 'its hole to '
Reason = collections.namedtuple('Reason', 'kind names text')  # against an edit. kind: near, keep-out, edge, size, or board.py's own; names: of what is in the way, by which it can be allowed
Hit = collections.namedtuple('Hit', 'short thing gap asked at how')  # short: how much is missing; how: what was measured, if not copper to copper
# A place for a part. angle: to move it to, before it is flipped if it is to go to the other side; gap: from the middle of its pad to the point it is to be near;
# far: from its own middle; straight: whether a track fits from there to the pad; over: names of the copper that it would lie on; shut: numbers of its pads that no track gets out of
Spot = collections.namedtuple('Spot', 'at angle flip pad gap far straight over shut')
Change = collections.namedtuple('Change', 'net at planes')  # a via where a track changes layers; planes: [(layer, net)] that carry its return current


class Thing:
    """What is there: copper, a hole, an edge, a keep-out. core: a point, two for a line, more for a filled polygon; r: what lies round it.
    hole: which of THE_HOLE (to copper) and HOLES (to other holes) are measured from it, () for all but holes.
    rule: (kind, net group, item group) as `Rules.row` takes it; for a keep-out the set of kinds that may not be there; None for what is only
    bare of solder mask."""
    __slots__ = 'item', 'name', 'rule', 'net', 'layers', 'core', 'r', 'hole', 'places'

    def __init__(self, item, name, rule, net, layers, core, r, hole=()):
        self.item, self.name, self.rule, self.net, self.layers, self.core, self.r, self.hole = item, name, rule, net, frozenset(layers), core, r, hole
        self.places = None


class Entries:
    """What is there, in the order it came: [box, its Things or None as long as nobody has asked, item], and by squares of AHEAD mm"""

    def __init__(self):
        self.all, self.number, self.squares = {}, {}, collections.defaultdict(set)  # by number: an entry; by id() of an entry: its number; {square: numbers}

    def __iter__(self):
        return iter(self.all.values())

    def append(self, entry):
        self.number[id(entry)] = k = next(reversed(self.all), -1) + 1
        self.all[k] = entry
        for c in squares(entry[0]):
            self.squares[c].add(k)

    def without(self, items):
        """Takes out those of the items with these id()"""
        for k, e in [(k, e) for k, e in self.all.items() if id(e[2]) in items]:
            del self.all[k], self.number[id(e)]
            for c in squares(e[0]):
                self.squares[c].remove(k)

    def move(self, entry, box):
        k = self.number[id(entry)]
        for c in squares(entry[0]):
            self.squares[c].remove(k)
        entry[:2] = box, None
        for c in squares(box):
            self.squares[c].add(k)

    def ordered(self, entries):
        return sorted({id(e): e for e in entries}.values(), key=lambda e: self.number[id(e)])

    def meeting(self, *boxes):
        """Those whose boxes meet one of these, in order"""
        by = lambda box: self.all if (box[2] - box[0]) * (box[3] - box[1]) > len(self.all) * AHEAD ** 2 else {k for c in squares(box) for k in self.squares.get(c, ())}  # all of the board, or without an end
        found = {k for box in boxes for k in by(box) if meet(self.all[k][0], box)}
        return [self.all[k] for k in sorted(found)]


class New:
    """A track or via to judge, made from kicad-python's object"""

    def __init__(self, item, copper):
        self.item, self.net, self.kind, self.line, self.drill = item, item.net.name, VIA if isinstance(item, Via) else TRACK, line_of(item), None
        self.r, self.layers = radius(item), frozenset([item.layer]) if self.kind == TRACK else spanned(item, copper)
        if self.kind == VIA:
            self.drill = item.drill_diameter / MM / 2

    def at(self, *line):
        """The same elsewhere"""
        new = object.__new__(New)
        new.__dict__.update(self.__dict__, line=list(line))
        return new


class Area:
    """Polygons, as their sides by strips of the board"""

    def __init__(self, sides):
        self.all, self.strips = list(sides), collections.defaultdict(list)
        for a, b in self.all:
            for k in range(math.floor(min(a[1], b[1]) / STRIP), math.floor(max(a[1], b[1]) / STRIP) + 1):
                self.strips[k].append((a, b))

    def has(self, p):
        return inside(self.strips.get(math.floor(p[1] / STRIP), ()), p)

    def sides(self, box):
        """Those that meet a box"""
        x1, y1, x2, y2 = box
        return list({s for k in range(math.floor(y1 / STRIP), math.floor(y2 / STRIP) + 1) for s in self.strips.get(k, ())
                     if min(s[0][0], s[1][0]) < x2 and max(s[0][0], s[1][0]) > x1})


def xy(v):
    return v.x / MM, v.y / MM


def solid(kind, net, layers, core, r=0):
    """A New of what is no track or via: a pad, or the area of a part. A little wider, for two that overlap to be too near by something"""
    new = object.__new__(New)
    new.item, new.net, new.kind, new.line, new.drill, new.r, new.layers = None, net, kind, [*core, core[0]] if len(core) > 2 else list(core), None, r + 2 * EPSILON, frozenset(layers)
    return new


def spanned(via, copper):
    return frozenset(x for x in via.padstack.layers if x in copper) or frozenset(copper)


def line_of(item):
    if isinstance(item, Via):
        return [xy(item.position)]
    return arc_line(*map(xy, (item.start, item.mid, item.end))) if isinstance(item, ArcTrack) else [xy(item.start), xy(item.end)]


def radius(item):
    return (item.diameter if isinstance(item, Via) else item.width) / MM / 2


def meet(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def squares(box):
    return itertools.product(range(math.floor(box[0] / AHEAD), math.floor(box[2] / AHEAD) + 1), range(math.floor(box[1] / AHEAD), math.floor(box[3] / AHEAD) + 1))


def around(points, r=0):
    x, y = [p[0] for p in points], [p[1] for p in points]
    return min(x) - r, min(y) - r, max(x) + r, max(y) + r


def partner(net):
    """The other net of a differential pair by KiCad's names: the last P and N, or + and -, digits and _ after it aside. '' for other names"""
    base = net.rstrip('0123456789_')
    return base[:-1] + {'P': 'N', 'N': 'P', '+': '-', '-': '+'}[base[-1]] + net[len(base):] if base.endswith(('P', 'N', '+', '-')) else ''


def crossing(a, b, c, d):
    """Where two lines cross, or None"""
    ux, uy, vx, vy = b[0] - a[0], b[1] - a[1], d[0] - c[0], d[1] - c[1]
    if not (n := ux * vy - uy * vx):
        return None
    s, t = ((c[0] - a[0]) * vy - (c[1] - a[1]) * vx) / n, ((c[0] - a[0]) * uy - (c[1] - a[1]) * ux) / n
    return (a[0] + s * ux, a[1] + s * uy) if 0 <= s <= 1 and 0 <= t <= 1 else None


def inside(sides, p):
    odd, (x, y) = False, p
    for (ax, ay), (bx, by) in sides:
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            odd = not odd
    return odd


def sides(core):
    return list(zip(core, core[1:] + core[:1])) if len(core) > 2 else [(core[0], core[-1])]


def shadows(core, other):
    """Where a shape's origin may not come if the shape, its corners told from there, is not to touch the other: polygons, and as far from them as the two
    are to be from each other"""
    def cut(c):
        turns = [(b[0] - a[0]) * (d[1] - b[1]) - (b[1] - a[1]) * (d[0] - b[0]) for a, b, d in zip(c, c[1:] + c[:1], c[2:] + c[:2])] if len(c) > 3 else ()
        return [c] if len(c) < 4 or min(turns) >= -1e-9 or max(turns) <= 1e-9 else [list(s) for s in sides(c)]
    ours, theirs = cut(core), cut(other)
    out = [hull(d) if len(d) > 1 else d for a in ours for b in theirs for d in [list({(x - u, y - v) for u, v in a for x, y in b})]]
    if len(ours) > 1:  # one that is wholly in the other touches none of its sides
        out.append([(other[0][0] - u, other[0][1] - v) for u, v in core])
    if len(theirs) > 1:
        out.append([(x - core[0][0], y - core[0][1]) for x, y in other])
    return out


def nearest(aims, within, grid, left, look):
    """Places on a grid, those nearest to one of their aims first: (how far, which, place). aims: {which: points}, each a place too. look(which, at, corner, left):
    what is still to be looked at in a square about `at`, its corners so far off; None if no place in it will do. left: what is to be looked at in all.
    Squares are dropped as a whole or cut in four."""
    heap = []
    for which, points in aims.items():
        heap += [(0, len(heap) + k, 0, p, which, left) for k, p in enumerate(points)]
        x1, y1, x2, y2 = around(points)
        n = 2 ** math.ceil(math.log2((2 * within + max(x2 - x1, y2 - y1)) / grid + 2))
        heap.append((0, len(heap), n, (round((x1 + x2) / 2 / grid) - n // 2, round((y1 + y2) / 2 / grid) - n // 2), which, left))
    heapq.heapify(heap)
    count = len(heap)
    while heap:
        d, _, n, (i, j), which, left = heapq.heappop(heap)
        if d > within:
            return
        half = max(0, n - 1) / 2 * grid
        at = (i * grid + half, j * grid + half) if n else (i, j)
        if (left := look(which, at, half * math.sqrt(2) + 1e-9, left)) is None:
            continue
        if n < 2:
            yield d, which, (round(at[0], 4), round(at[1], 4))
            continue
        n //= 2
        for a, b in ((i, j), (i + n, j), (i, j + n), (i + n, j + n)):
            d = min(math.hypot(*(max(low * grid - p, 0, p - (low + n - 1) * grid) for low, p in ((a, x), (b, y)))) for x, y in aims[which])
            heapq.heappush(heap, (d, count := count + 1, n, (a, b), which, left))


def within_all(areas, sure, at, corner):
    """For each of these [(Area, its sides near here)] whether it is known that all of a square is in it; None if no place of the square is in all"""
    out = []
    for (area, border), known in zip(areas, sure):
        if not known:
            known = min((distance(at, *side) for side in border), default=math.inf) > corner
            if not area.has(at) and (known or corner < 1e-6):
                return None
        out.append(known)
    return out


def apart(line, core):
    """(distance, where) from a point or line to a core. Of a point in a polygon: less than 0, how deep it is"""
    if len(line) == 1:
        if len(core) < 3:
            return math.dist(line[0], core[0]) if len(core) == 1 else distance(line[0], *core), line[0]
        d = min(distance(line[0], *side) for side in sides(core))
        return (-d if inside(sides(core), line[0]) else d), line[0]
    if len(core) > 2 and inside(sides(core), line[0]):
        return 0, line[0]
    if len(line) > 3 and line[0] == line[-1] and inside(list(zip(line, line[1:])), core[0]):
        return 0, core[0]
    best = math.inf, None
    for a, b in zip(line, line[1:]):
        for c, d in sides(core):
            if at := crossing(a, b, c, d):
                return 0, at
            best = min(best, (distance(c, a, b), c), (distance(d, a, b), d), (distance(a, c, d), a), (distance(b, c, d), b))
    return best


class Room:
    """What is on a board. footprints: all, as they are to be; moved: the ids of those that KiCad still has elsewhere; flipped: of those yet
    to be put on the other side; gone: ids of tracks, vias, drawings and zones not to look at; made: items that KiCad has not got yet."""

    def __init__(self, board, footprints, moved=(), flipped=(), gone=(), made=()):
        self.board = board
        self.copper = sorted((x for x in board.get_enabled_layers() if bt.BoardLayer.Name(x).endswith('_Cu')), key=lambda x: (x == bt.BL_B_Cu, x))
        self.rules = Rules(board, self.copper)
        settings = board.get_design_rules().rules.proto
        self.ignored, self.opening = {x.rule_type for x in settings.severities if x.severity == RuleSeverity.RS_IGNORE}, max(0, settings.solder_mask_paste.mask_expansion.value_nm)
        self.excluded = [{i.value for i in x.marker.items} for x in settings.exclusions]  # what the person said is meant so
        self.reach = self.rules.farthest() + 0.01
        self.made = {id(x) for x in made}
        self.footprints, self.flipped, self.other_side = footprints, set(flipped), dict(zip(self.copper, self.copper[::-1]))
        self.own = {id(i): f for f in footprints for i in f.definition.items}
        self.entries, self.edges, self.known, self.filled = Entries(), [], {}, {}
        self.areas, self.pads_of, self.drawn_of = [], collections.defaultdict(list), collections.defaultdict(list)  # entries: keep-outs and edges; by a part's id its pads, and what else it has on copper
        tracks = [x for x in (*board.get_tracks(), *board.get_vias()) if x.id.value not in gone]
        self.lean = [x for x in tracks if isinstance(x, Via) and x.padstack.proto.unconnected_layer_removal > bt.ULR_KEEP]
        for x in (*tracks, *made):
            self.add(x)
        self._drawings(gone, made)
        zones = [z for z in (*board.get_zones(), *(x for x in made if isinstance(x, Zone))) if z.id.value not in gone]
        self.zones, self.full = [z for z in zones if not z.is_rule_area()], None  # these for their outlines, read again with their fills: see `fills`
        for z, f in [(z, None) for z in zones] + [(z, f) for f in footprints for z in f.definition.items if isinstance(z, Zone)]:
            if z.is_rule_area():
                self._keep_out(z, f)
        self._pads(moved)
        ends = [p for line in self.edges if math.dist(line[0], line[-1]) > 1e-6 for p in (line[0], line[-1])]
        # An outline that isn't closed tells nobody what is outside
        self.outline = Area([side for line in self.edges for side in zip(line, line[1:])]) if self.edges and all(sum(math.dist(p, q) < 0.02 for q in ends) > 1 for p in ends) else None

    # What is there

    def add(self, item):
        if isinstance(item, (Track, ArcTrack, Via)):
            self.entries.append([around(line_of(item), radius(item)), None, item])

    @functools.cached_property
    def rings(self):
        """{id of a via that has no ring where nothing joins it: the layers that it has one on}. It goes by the fills"""
        found = self.board.check_padstack_presence_on_layers(self.lean, self.copper) if self.lean else {}
        return {v.id.value: {x for x, there in on.items() if there} for v, on in found.items()}

    def _put(self, *args):
        thing = Thing(*args)
        entry = [around(thing.core, thing.r), [thing], thing.item]
        self.entries.append(entry)
        if is_area(thing):
            self.areas.append(entry)
        if f := self.own.get(id(thing.item)):
            self.drawn_of[f.id.value].append(entry)

    def _rule(self, kind, item, net=''):
        return kind, self.rules.group.get(net, 0), self.rules.item.get(item.id.value)

    def _placed(self, f, points):
        """Points of a footprint's child on the board"""
        points, x0 = in_board(f, points), f.position.x / MM if f else 0
        return [(2 * x0 - x, y) for x, y in points] if f and f.id.value in self.flipped else points

    def _on(self, f, layers):
        return {self.other_side[x] for x in layers} if f and f.id.value in self.flipped else layers

    def _track(self, x):
        """The things that a track or via is"""
        name, net, line = f'{"via" if isinstance(x, Via) else "track"} {x.net.name or "without a net"}', x.net.name, line_of(x)
        if not isinstance(x, Via):
            return [Thing(x, name, self._rule(TRACK, x, net), net, [x.layer], [a, b], radius(x)) for a, b in zip(line, line[1:])]
        rule, layers, hole = self._rule(VIA, x, net), spanned(x, self.copper), x.drill_diameter / MM / 2
        ring = layers & self.rings.get(x.id.value, layers)
        return [Thing(x, name, rule, net, on, line, r) for on, r in ((ring, radius(x)), (layers - ring, hole)) if on] + \
            [Thing(x, name, rule, net, layers, line, hole, (THE_HOLE, HOLES))]

    def _shape(self, item, name, rule, net, layers, shape, lines, edge=False):
        """A graphic shape, its lines on the board. Of an edge only its middle counts, for KiCad"""
        r = 0 if edge else shape.attributes.stroke.width.value_nm / MM / 2
        for line in lines:
            full = not edge and len(line) > 3 and line[0] == line[-1] and shape.attributes.fill.fill_type != GFT_UNFILLED
            for core in [line[:-1]] if full else map(list, zip(line, line[1:])):
                self._put(item, name, rule, net, layers, core, r)

    def _drawings(self, gone, made):
        """What is drawn or written on copper, and the edges"""
        masks = {bt.BL_F_Mask: bt.BL_F_Cu, bt.BL_B_Mask: bt.BL_B_Cu}
        there = {*self.copper, *masks, bt.BL_Edge_Cuts, bt.BL_Margin}
        drawn = [(x, None) for x in (*self.board.get_shapes(), *self.board.get_text(), *made) if x.id.value not in gone]
        drawn += [(x, f) for f in self.footprints for x in f.definition.items]
        drawn, letters, boxed = [(x, f) for x, f in drawn if getattr(x, 'layer', None) in there and not isinstance(x, (Track, ArcTrack))], [], []
        for s, f in drawn:
            if not hasattr(s.proto, 'shape'):
                if s.layer in self.copper:
                    (boxed if f or not isinstance(s, BoardText) or s.knockout else letters).append(s)
                continue
            if s.layer in masks:
                self._shape(s, 'an opening of the solder mask', None, None, self._on(f, [masks[s.layer]]), s.proto.shape, [self._placed(f, line) for line in shape_lines(s.proto.shape)])
                continue
            edge = s.layer not in self.copper
            net = s.net.name if getattr(s, 'net', None) and not edge else ''
            name, rule = "the board's edge" if edge else 'a drawing' + (f' of {reference(f)}' if f else '') + f' ({net})' * bool(net), self._rule(EDGE if edge else SHAPE, s, net)
            lines = [self._placed(f, line) for line in shape_lines(s.proto.shape)]
            if s.layer == bt.BL_Edge_Cuts:
                self.edges += lines
            self._shape(s, name, rule, net, self.copper if edge else self._on(f, [s.layer]), s.proto.shape, lines, s.layer == bt.BL_Edge_Cuts)
        asked = base_commands_pb2.GetTextAsShapes(text=[base_commands_pb2.TextOrTextBox(text=t.proto.text) for t in letters])
        for t, found in zip(letters, self.board.client.send(asked, base_commands_pb2.GetTextAsShapesResponse).text_with_shapes if letters else ()):
            for g in found.shapes.shapes:
                self._shape(t, 'a text', self._rule(SHAPE, t), None, [t.layer], g, shape_lines(g))
        for t, box in zip(boxed, self.board.get_item_bounding_box(boxed) if boxed else []):
            if box:
                (a, b), (c, d) = xy(box.pos), xy(box.pos + box.size)
                self._put(t, 'a text', self._rule(SHAPE, t), None, [t.layer], [(a, b), (c, b), (c, d), (a, d)], 0)

    def _keep_out(self, z, f):
        s, layers = z.proto.rule_area_settings, [x for x in z.layers if x in self.copper]
        kinds = {kind for kind, no in ((TRACK, s.keepout_tracks), (VIA, s.keepout_vias), (PAD, s.keepout_pads), (PART, s.keepout_footprints)) if no}
        for q in z.proto.outline.polygons if kinds and layers else ():
            name = 'a keep-out' + (f' {z.name!r}' if z.name else '') + (f' of {reference(f)}' if f else '')
            self._put(z, name, kinds, None, self._on(f, layers), self._placed(f, flat(q.outline)), 0)

    def _pads(self, moved):
        pads = self.board.get_pads()
        self.twice = {i for i, n in collections.Counter(p.id.value for p in pads).items() if n > 1}  # KiCad tells the first one's outline for all
        self.boxes = {}  # by id() of a pad: corners of a box round it, where KiCad has it
        self.part = {i.id.value: f for f in self.footprints for i in f.definition.items if isinstance(i, Pad)}
        self.was = {f.id.value: self.board._item_from_message(f._as_read) for f in self.footprints if f.id.value in moved}
        for p, box in zip(pads, self.board.get_item_bounding_box(pads) if pads else []):
            if f := self.part.get(p.id.value):  # else its part goes with this edit
                (a, b), (c, d) = xy(box.pos), xy(box.pos + box.size)
                points = [(a, b), (c, b), (c, d), (a, d)] + (outline_of(p, self.copper[0]) if p.id.value in self.twice else [])
                self.boxes[id(p)] = points
                self.pads_of[f.id.value].append(entry := [around(self._moved(f, points)), None, p])
                self.entries.append(entry)

    def _moved(self, f, points):
        """Points of a pad as KiCad has it, where they are to be"""
        if was := self.was.get(f.id.value):
            a, (x0, y0), (x1, y1) = math.radians(f.orientation.degrees - was.orientation.degrees), xy(was.position), xy(f.position)
            points = [(x1 + (x - x0) * math.cos(a) + (y - y0) * math.sin(a), y1 - (x - x0) * math.sin(a) + (y - y0) * math.cos(a)) for x, y in points]
        return [(2 * f.position.x / MM - x, y) for x, y in points] if f.id.value in self.flipped else points

    def read(self, boxes):
        """Asks KiCad for the outlines of the pads in these boxes that were not asked for yet: at once, as each request takes it up to 20 ms"""
        entries = [e for e in self.entries.meeting(*boxes) if e[1] is None and isinstance(e[2], Pad)]
        pads, shapes = [e[2] for e in entries], [collections.defaultdict(set) for _ in entries]
        asked = collections.defaultdict(list)  # by layer: [(pad, what is found of it, the layers it is the same on)]
        for p, found in zip(pads, shapes):
            on = [x for x in self.copper if x in p.padstack.layers or p.proto.type == bt.PT_PTH]
            alike = p.padstack.type == bt.PST_NORMAL and p.padstack.proto.unconnected_layer_removal <= bt.ULR_KEEP
            for x in on[:1] if alike else on:
                asked[x].append((p, found, on if alike else [x]))
        for layer, some in asked.items():
            for (p, found, on), polygon in zip(some, self.board.get_pad_shapes_as_polygons([p for p, *_ in some], layer)):
                twice = p.id.value in self.twice
                if (polygon or twice) and not copperless(p, layer):
                    outline = outline_of(p, layer) if twice else flat(polygon.proto.outline)
                    if len(outline) > 2:
                        core, r = exact(p, layer, outline)
                        found[tuple(core), r].update(on)
        for e, p, found in zip(entries, pads, shapes):
            f, net, drill = self.part[p.id.value], p.net.name if p.net and p.proto.type != bt.PT_NPTH else '', p.padstack.drill.diameter
            name = f'pad {reference(f)}.{p.number}' + f' ({net})' * bool(net) if found else f'a hole of {reference(f)}'
            rule = self._rule(PAD if found else HOLE, p, net)
            e[1] = [Thing(p, name, rule, net, self._on(f, layers), self._moved(f, core), r) for (core, r), layers in found.items()]
            if drill.x:
                w, h, a = drill.x / MM, (drill.y or drill.x) / MM, math.radians(p.padstack.angle.degrees)
                (x, y), long, r = xy(p.position), abs(w - h) / 2, min(w, h) / 2
                u, v = (long * math.cos(a), -long * math.sin(a)) if w > h else (long * math.sin(a), long * math.cos(a))
                core = self._moved(f, [(x - u, y - v), (x + u, y + v)] if long else [(x, y)])
                if p.proto.type == bt.PT_PTH and (rest := set(self.copper).difference(*found.values())):  # there its barrel is its copper
                    e[1].append(Thing(p, name, rule, net, self._on(f, rest), core, r))
                # From hole to hole KiCad takes a slot that lies along its pad's x axis for a round hole as wide as it is long
                round_ = [(self._moved(f, [(x, y)]), w / 2, (HOLES,)), (core, r, (THE_HOLE,))] if w > h else [(core, r, (THE_HOLE, HOLES))]
                e[1] += [Thing(p, name, rule, net, self.copper, *hole) for hole in round_]

    def near(self, box):
        """The things in the entries whose boxes meet this one"""
        found = self.entries.meeting(box)
        if any(e[1] is None and isinstance(e[2], Pad) for e in found):
            self.read([around([box[:2], box[2:]], AHEAD)])
        for e in found:
            if e[1] is None:
                e[1] = self._track(e[2])
        return [t for e in found for t in e[1]]

    # What the rules ask

    def places(self, line, r, slack=0):
        """The regions of the rules that a track or via is in, None for the rest of the board: on a border both. slack: how far it may yet move"""
        found = []
        for i, (_, lines, reach) in enumerate(self.rules.regions):
            border = [side for q in lines for side in sides(q)]
            within, d = inside(border, line[0]), min(apart(line, side)[0] for side in border)
            crosses = d < r + slack
            if within and not crosses or crosses and (slack or reach != rr.RRR_INSIDE):
                found.append(i)
            if crosses and (slack or reach == rr.RRR_BOTH):
                found.append(None)
        return tuple(dict.fromkeys(found)) or (None,)

    def _in(self, places, layer):
        return [p for p in places if p is None or layer in self.rules.regions[p][0]] or [None]

    def _distances(self, new, thing, places):
        """(copper, hole to copper, hole to hole) that hold between the two, None for those that don't"""
        relation = rr.RNR_SAME if new.net == thing.net else rr.RNR_PARTNERS if thing.net and partner(new.net) == thing.net else rr.RNR_OTHER
        worst = [None] * 3
        for layer in new.layers & thing.layers:
            for mine in self._in(places, layer):
                for theirs in self._in(thing.places, layer):
                    row = self.rules.row(new.kind, self.rules.group.get(new.net, 0), thing.rule, layer, mine, theirs, relation)
                    worst = [b if a is None else a if b is None else max(a, b) for a, b in zip(worst, row)]
        return worst

    def needs(self, new, thing, places, any_of=False, ties=True):
        """[(how far its middle has to be from the thing, what the rules ask, what is measured)]. any_of: in the most lenient of the places;
        ties: whether the nets that a net tie joins to the thing may touch it"""
        if thing.rule is None:
            return []
        if isinstance(thing.rule, set):
            return [(new.r, 0, '')] if new.kind in thing.rule and new.layers & thing.layers else []
        if ties and new.net in self.rules.tied.get(thing.item.id.value, ()):
            return []
        if thing.places is None:
            thing.places = self.places(thing.core, thing.r) if self.rules.regions and thing.rule[0] in (TRACK, VIA) else (None,)
        key = new.net, new.kind, new.layers, places, any_of, thing.net, thing.rule, thing.layers, thing.places
        if key not in self.known:
            found = [self._distances(new, thing, x) for x in (((p,) for p in places) if any_of else (places,))]
            self.known[key] = [None if None in x else min(x) for x in zip(*found)]
        copper, hole, holes = self.known[key]
        asked = ((new.r, hole, THE_HOLE), (new.drill, holes, HOLES)) if thing.hole else ((new.r, copper, ''), (new.drill, hole, ITS_HOLE))
        # What asks for nothing is still not to be in a hole or over the edge
        return [(r + x, x, how) for r, x, how in asked if None not in (r, x) and (x or how in (THE_HOLE, ITS_HOLE) or thing.rule[0] == EDGE) and (how in thing.hole or not thing.hole)]

    def hits(self, new, among=None):
        """[Hit]: what it is too near to by the rules that hold where it is, one for each item, the worst first. among: of these Things only"""
        out, places = {}, self.places(new.line, new.r)
        for t in self.near(self.reaches(new)) if among is None else among:
            tie = isinstance(t.item, Pad) and new.net != t.net and new.net in self.rules.tied.get(t.item.id.value, ())
            if t.item is not new.item and (needs := self.needs(new, t, places, ties=not tie)):
                d, at = apart(new.line, t.core)
                if tie and self._on_pad_of(self.owner(t.item), new.net, at):  # a net tie excuses only what lies on its own pad of that net
                    continue
                for need, asked, how in needs:
                    short = need + t.r - d
                    if short > EPSILON and self.asked_of(t, how) not in self.ignored and (id(t.item) not in out or short > out[id(t.item)].short):
                        out[id(t.item)] = Hit(short, t, asked - short, asked, at, how)
        return sorted(out.values(), key=lambda h: -h.short)

    def _on_pad_of(self, f, net, at):
        entries = [e for e in self.pads_of[f.id.value] if e[2].net and e[2].net.name == net]
        self.read([e[0] for e in entries])
        return any(apart([at], t.core)[0] <= t.r + EPSILON for e in entries for t in e[1] if not t.hole)

    def upset(self, parts, placed=(), reasons=None):
        """{what is new: {what does not go with it: [where]}}, in words. New are keep-outs and edges that were made or changed, and all of a part
        that was moved. Against these: the tracks, vias, pads and parts that were there; and a moved part against all keep-outs and edges.
        Pads of others count too, but for zones, which are filled anew round all of it. A part beyond the edge is told only if it was not there before.
        placed: ids of parts that count as moved though they stand where they did; reasons: a list that gets a Reason for each.
        parts: [(footprint, its layer, what gives the corners round it)]."""
        turned = {i for f in self.footprints if (was := self.was.get(i := f.id.value)) and (f.position != was.position or f.orientation != was.orientation)} | self.flipped | set(placed)
        owner = self.owner
        moved = lambda item: bool(f := owner(item)) and f.id.value in turned
        wide = lambda box: (box[0] - self.reach, box[1] - self.reach, box[2] + self.reach, box[3] + self.reach)
        pads = [e for i in turned for e in self.pads_of[i]]
        ours = [*pads, *(e for i in turned for e in self.drawn_of[i])]
        self.read([wide(e[0]) for e in ours])
        held = lambda entries: [(box, t) for box, ts, _ in entries for t in ts or ()]
        fresh = held(self.entries.ordered([*ours, *(e for e in self.areas if id(e[2]) in self.made)]))
        if not fresh:
            return {}
        new_edge = any(edge(t) for _, t in fresh)
        off = lambda at, item: bool(self.outline) and (new_edge or moved(item) and self.outline.has(xy(self.was.get(owner(item).id.value, owner(item)).position))) and not self.outline.has(at)

        def grid(things):
            out = collections.defaultdict(list)
            for box, t in things:
                for c in squares(box):
                    out[c].append((box, t))
            return out
        new, all_areas, new_areas = grid(fresh), grid(held(self.areas)), grid(x for x in fresh if is_area(x[1]))
        by = lambda where, box: list({id(t): t for c in squares(box) for b, t in where.get(c, ()) if meet(b, box)}.values())
        # What none of the new is near to is not looked at. A hair more, as a - r < b is not quite a < b + r
        about = lambda fresh: self.entries if new_edge else self.entries.meeting(*(around([wide(box)[:2], wide(box)[2:]], EPSILON) for box, _ in fresh))
        out = collections.defaultdict(lambda: collections.defaultdict(list))

        def judge(what, thing, among, item, beyond=False):
            """Tells what one of those that were there comes too near to"""
            hits = self.hits(thing, among)
            told = [(f'in {h.thing.name}' if isinstance(h.thing.rule, set) else BEYOND if edge(h.thing) else f'too near to {reference(owner(h.thing.item))} where it is now', h.at, h.thing) for h in hits]
            for cause, at, by_ in told or [(BEYOND, thing.line[0], None)] * beyond:
                out[cause][what].append(at)
                if reasons is not None:
                    names = [self.names(x) for x in (item, by_ and by_.item) if x is not None and not (x.id.value in turned if hasattr(x, 'reference_field') else moved(x))]
                    reasons.append(Reason(self.kind(by_) if by_ else 'edge', set().union(*names), f'{cause}: {what} at {number(at[0])},{number(at[1])}'))
        for box, _, item in about(fresh):
            if isinstance(item, (Track, ArcTrack, Via)) and id(item) not in self.made:
                among, beyond = by(new, wide(box)), off(line_of(item)[0], item)
                if among or beyond:
                    judge(called(item), New(item, self.copper), among, item, beyond)
        near = self.entries.ordered([*pads, *(e for e in about([x for x in fresh if is_area(x[1])]) if isinstance(e[2], Pad))])
        pads = [(e, among, beyond) for e in near for among in [[t for t in by(all_areas if moved(e[2]) else new_areas, wide(e[0])) if owner(t.item) is not owner(e[2])]]
                for beyond in [off(((e[0][0] + e[0][2]) / 2, (e[0][1] + e[0][3]) / 2), e[2])] if among or beyond]
        self.read([e[0] for e, *_ in pads])
        for (_, things, item), among, beyond in pads:
            for t in [t for t in things if not t.hole] or things[:1]:
                judge(t.name, solid(PAD, t.net, t.layers, t.core, t.r), [x for x in among if not edge(x)], item)
                if item.proto.fab_property != bt.PFP_CASTELLATED and item.proto.type not in (bt.PT_EDGE_CONNECTOR, bt.PT_NPTH):  # how near a pad may come to the edge the table does not say: as a track
                    judge(t.name, solid(TRACK, t.net, t.layers, t.core, t.r), [x for x in among if edge(x)], item, beyond)
        firm = lambda t: not isinstance(t.item, (Track, ArcTrack, Via)) and isinstance(t.rule, tuple) and not edge(t)  # pads, and what is drawn or written on copper
        done = set()
        for box, m in [x for x in fresh if firm(x[1])]:
            for t in [t for _, t in held(self.entries.meeting(wide(box))) if firm(t)]:
                f = owner(m.item)
                if owner(t.item) is f or moved(t.item) and (id(t), id(m)) in done or not (m.layers & t.layers or m.hole and t.hole):
                    continue
                done.add((id(m), id(t)))
                line = [*m.core, m.core[0]] if len(m.core) > 2 else list(m.core)
                if (need := self.from_pad(m, t)) is not None and need - (found := apart(line, t.core))[0] > 3 * EPSILON:  # `solid` is wider by two of them
                    out[cause := f'too near to {reference(f)} where it is now'][t.name].append(found[1])
                    if reasons is not None:
                        reasons.append(Reason('near', self.names(t.item), f'{cause}: {t.name} at {number(found[1][0])},{number(found[1][1])}'))
        for f, layer, corners in parts if any(isinstance(t.rule, set) and PART in t.rule for _, t in held(self.areas)) else ():
            if f.id.value not in turned and not new_areas or not any(getattr(i, 'layer', None) in (bt.BL_F_CrtYd, bt.BL_B_CrtYd) for i in f.definition.items):  # KiCad goes by that alone
                continue
            line = corners()
            among = [t for t in by(all_areas if f.id.value in turned else new_areas, around(line)) if not edge(t) and owner(t.item) is not f]
            judge(reference(f), solid(PART, '', [layer], line), among, f)
        return out

    def owner(self, item):
        """The part that a pad, drawing or area belongs to, or None"""
        return self.part.get(item.id.value) if isinstance(item, Pad) else self.own.get(id(item))

    def names(self, item):
        """What it is called when somebody says that it may be near: its net, its part, U1.3; a keep-out's name"""
        f, net = item if hasattr(item, 'reference_field') else self.owner(item), getattr(item, 'net', None)
        return {n for n in (net and net.name, f and reference(f), f and isinstance(item, Pad) and f'{reference(f)}.{item.number}', isinstance(item, Zone) and item.name) if n}

    def kind(self, thing):
        return 'keep-out' if isinstance(thing.rule, set) else 'edge' if thing.rule[0] == EDGE else 'near'

    def asked_of(self, thing, how):
        """KiCad's kind of error for it"""
        return getattr(board_rules_pb2, 'DRCET_' + ('ALLOWED_ITEMS' if isinstance(thing.rule, set) else 'EDGE_CLEARANCE' if thing.rule[0] == EDGE else
                                                    'DRILLED_HOLES_TOO_CLOSE' if how == HOLES else 'HOLE_CLEARANCE' if how else 'CLEARANCE'))

    def limits(self, new, place):
        """What the rules say against such a track or via in a region, wherever it lies there, in words"""
        out = []
        for layer in new.layers:
            s = self.rules.size(self.rules.group.get(new.net, 0), layer, place)
            what = {'wide': ('TRACK_WIDTH', s.track_width, 2 * new.r)} if new.kind == TRACK else {
                'wide': ('VIA_DIAMETER', s.via_diameter, 2 * new.r), 'of drill': ('DRILL_OUT_OF_RANGE', s.via_drill, 2 * new.drill),
                'of ring': ('ANNULAR_WIDTH', s.annular_width, new.r - new.drill)}
            for word, (error, limit, mm) in what.items():
                if getattr(board_rules_pb2, f'DRCET_{error}') in self.ignored:
                    continue
                if limit.HasField('min') and mm < limit.min / MM - 1e-6:
                    out.append(f'{number(mm)} mm {word} ({number(limit.min / MM)} at least)')
                if limit.HasField('max') and mm > limit.max / MM + 1e-6:
                    out.append(f'{number(mm)} mm {word} ({number(limit.max / MM)} at most)')
            if s.no_tracks if new.kind == TRACK else s.no_vias:
                out.append(f'the rules allow {new.net} no {"tracks" if new.kind == TRACK else "vias"} on {bt.BoardLayer.Name(layer)[3:].replace("_", ".")} there')
        return list(dict.fromkeys(out))

    def ever(self, new):
        """Those of its `limits` that are a matter of its size, not of the place: they hold in every region"""
        return set(self.limits(new, None)).intersection(*(self.limits(new, p) for p in range(len(self.rules.regions))))

    def holding(self, new):
        """[(diameter, hole)] nearest to those of a via that breaks a limit wherever it lies, which break none: with its hole, and with its diameter"""
        sizes = [self.rules.size(self.rules.group.get(new.net, 0), x) for x in new.layers]
        least = lambda what: max(getattr(s, what).min for s in sizes) / MM
        hole, ring = max(2 * new.drill, least('via_drill')), least('annular_width')
        wide = max(2 * new.r, least('via_diameter'))
        out = []
        for d, h in dict.fromkeys((round(d, 6), round(h, 6)) for d, h in ((max(wide, hole + 2 * ring), hole), (wide, min(hole, wide - 2 * ring)))):
            other = new.at(*new.line)
            other.r, other.drill = d / 2, h / 2
            if h > 0 and not self.ever(other):
                out.append((d, h))
        return out

    def unseen(self):
        """The rules about places that nothing here goes by, in words, and those that are kept to everywhere"""
        out = [x for x in self.rules.unheeded if not x.endswith(OTHERWISE)] + [f'{u.rule or "a rule without a name"} (a size)' for _, u in self.rules.limits]
        return list(dict.fromkeys(out)) + [f'where {x} holds: taken to hold everywhere' for x in dict.fromkeys(self.rules.everywhere)]

    def outside(self, new):
        """Whether it is wholly off the board"""
        return bool(self.outline) and not self.outline.has(new.line[0]) and all(
            apart(new.line, side)[0] > new.r for side in self.outline.sides(around(new.line, new.r + 0.01)))

    def reaches(self, new):
        """The box that what it could be too near to meets"""
        return around(new.line, new.r + self.reach)

    def objections(self, new, but=()):
        """What speaks against it, in words, the worst first. [] if it fits. but: id() of items not to look at"""
        return [r.text for r in self.reasons(new, but)]

    def reasons(self, new, but=()):
        """The same as a Reason each"""
        out = [Reason('edge', set(), 'outside the board')] * self.outside(new) + [Reason('size', set(), x) for p in self.places(new.line, new.r) for x in self.limits(new, p)]
        for h in self.hits(new):
            if id(h.thing.item) in but:
                continue
            layers = '' if new.kind == TRACK or len(h.thing.layers) > 1 else f' on {bt.BoardLayer.Name(*h.thing.layers)[3:].replace("_", ".")}'
            where = f' at {number(h.at[0])},{number(h.at[1])}' if new.kind == TRACK else ''
            line = len(h.thing.core) == 2 and new.kind == TRACK and h.short - h.asked >= new.r + h.thing.r - 1e-9
            out.append(Reason(self.kind(h.thing), self.names(h.thing.item), (f'in {h.thing.name}' if isinstance(h.thing.rule, set) else f'crosses {h.thing.name}{layers}' if line else
                              f'touches {h.how}{h.thing.name}{layers}' if h.gap <= 0 else f'{number(h.gap)} mm from {h.how}{h.thing.name}{layers} ({number(h.asked)} asked)') + where))
        return list({r.text: r for r in out[::-1]}.values())[::-1]

    def beside_paste(self, new):
        """[(how far its hole is from the pad, the pad's name)] of a via beside pads with solder paste, nearer than PASTE. Not of one in a pad: that is meant"""
        box = around(new.line, new.drill + PASTE)
        found = [(apart(new.line, t.core)[0] - t.r, t) for t in self.near(box) if self.pasted(t)]
        return [] if any(d < 0 for d, _ in found) else sorted((max(0, d - new.drill), t.name) for d, t in found if d - new.drill < PASTE - EPSILON)

    def pasted(self, thing):
        """Whether it is the copper of a pad that gets solder paste"""
        return isinstance(thing.item, Pad) and not thing.hole and pasted(thing.item)

    def free(self, new, point, within, lead=None, areas=(), bent=False):
        """The place nearest `point` for a via, or None if there is none so near: legal, on the board, not in a pad for soldering and its hole PASTE
        from those with paste, or BETTER if that is not much farther off. lead, areas, bent: as in `_free`"""
        if bent and not self._free(new, point, within, lead, areas, PASTE, bent):  # as most often: then this is half the time
            return None
        better = self._free(new, point, within, lead, areas, BETTER, bent)
        nearer = math.dist(better[1] if bent else better, point) - DETOUR if better else within
        return nearer > 0 and self._free(new, point, nearer, lead, areas, PASTE, bent) or better

    def _free(self, new, point, within, lead, areas, paste, bent=False):
        """lead: a track (New) that starts at its line's first point and has to fit as well, straight to the via. areas: each an Area it has to be in. bent: the lead goes
        there by one bend of 45 degrees, its pieces level, upright or aslant; the answer is (bend, place) then."""
        areas = [(a, a.sides(around([point], within + 1))) for a in (*areas, *[self.outline] * bool(self.outline))]
        things, start = [(new, t) for t in self.near(around([point], within + new.r + self.reach))], lead and lead.line[0]
        vias = range(len(things))
        if lead:
            things += [(lead, t) for t in self.near(around([point, start], within * (1.5 if bent else 1) + lead.r + self.reach))]
        all_places = (None, *range(len(self.rules.regions)))
        ever = self.ever(new)
        banned = {p: not ever.issuperset(self.limits(new, p)) for p in all_places}
        needed, seen, runs = {}, {}, {}

        def needs(places):
            """How far the middle has to be from each thing, at least"""
            if places not in needed:
                needed[places] = [max([-math.inf] + [x + t.r + ROUND for x in [*(x for x, *_ in self.needs(what, t, places, any_of=True)), *[new.r + self.bare(t), new.drill + paste if self.pasted(t) else -math.inf] * (what is new)]])
                                  for what, t in things]
            return needed[places]

        def still(which, line, need, slack):
            """Those of these things that are still to be looked at, what is most in the way first, as the line may yet move by `slack`; None if one is in the way however it does"""
            kept = []
            for k in which:
                if (short := need[k] - apart(line, things[k][1].core)[0]) > slack:
                    return None
                if short > -slack:
                    kept.append((-short, k))
            return [k for _, k in sorted(kept)]

        def look_at_via(at, corner, which, sure):
            if all(banned[p] for p in self._about(at, new.r, corner)) or (which := still(which, [at], needs(self._about(at, new.r, corner)), corner)) is None:
                return None
            sure = within_all(areas, sure, at, corner)
            return None if sure is None else (which, sure)

        def bend(way, at):
            """Where a lead that sets out one way and arrives another turns; how far it is then from a place where it can't"""
            (ux, uy), (vx, vy), (x, y) = *way, (at[0] - start[0], at[1] - start[1])
            n = ux * vy - uy * vx
            a, b = (x * vy - y * vx) / n, (ux * y - uy * x) / n
            return (start[0] + a * ux, start[1] + a * uy), min(a, b, runs[way[0]] - a)

        def run(way):
            """How far the lead gets in a straight line"""
            need, d = needs(all_places), 0
            others = [(need[k], t.core) for k, (what, t) in enumerate(things) if what is lead and need[k] > -math.inf]
            while d < 1.5 * within and (room := min((apart([(start[0] + d * way[0], start[1] + d * way[1])], core)[0] - n for n, core in others), default=within)) >= 0:
                d += max(room, GRID)
            return d

        def look(way, at, corner, left):
            via, leads = left
            line, slack = [start, at], corner
            if way:
                (turn, more), slack = bend(way, at), corner * math.sqrt(2)  # so far at most the bend goes with the via
                if more < -slack:
                    return None
                line = [turn, at]
            if (at, corner) not in seen:  # the same for all ways
                seen[at, corner] = look_at_via(at, corner, *via)
            if not (via := seen[at, corner]) or lead and (leads := still(leads, line, needs(self._about(at, new.r, corner)), slack)) is None:
                return None
            return via, leads
        if bent:
            runs = {way: run(way) for way in EIGHT}
        ways = [(EIGHT[i], EIGHT[(i + turn) % 8]) for turn in (1, 7) for i in range(8) if runs[EIGHT[i]]] if bent else [None]
        for _, way, at in nearest(dict.fromkeys(ways, [point]), within, LEADS_GRID if bent else GRID, ((vias, (False,) * len(areas)), range(len(vias), len(things))), look):
            turns = [bend(way, at)[0]] if way else []
            if ever.issuperset(self.objections(new.at(at))) and not (lead and self.hits(lead.at(start, *turns, at))):
                return (*turns, at) if way else at
        return None

    def _about(self, at, r, corner):
        """`places` of a square"""
        return self.places([at], r, corner) if self.rules.regions else (None,)

    # Places for parts

    def shift(self, f):
        """A part of those here is elsewhere now, or turned; f: it, maybe read anew. False if more than pads would have to follow: then a new Room is needed"""
        k = next(k for k, p in enumerate(self.footprints) if p.id.value == f.id.value)
        if self.drawn_of[f.id.value]:
            return False
        for i in self.footprints[k].definition.items:  # an id() may be that of something else before long
            del self.own[id(i)]
        self.own.update({id(i): f for i in f.definition.items})
        self.footprints[k] = f
        self.was.setdefault(f.id.value, self.board._item_from_message(f._as_read))
        for e in self.pads_of[f.id.value]:
            self.part[e[2].id.value] = f
            self.entries.move(e, around(self._moved(f, self.boxes[id(e[2])])))
        return True

    def from_pad(self, m, t):
        """How far the middle line of a pad's copper or hole has to be from that of the copper, hole or edge of something else that is no track or via: judged as a
        track would be, or a via's hole. None if that doesn't matter"""
        as_track = lambda x: solid(TRACK, x.net or ' ', x.layers, x.core, x.r)  # what has no net is no friend of another without
        if m.hole and not t.hole:  # to the copper of others
            return None if t.rule[0] == EDGE else max([need + m.r for need, _, how in self.needs(as_track(t), m, (None,)) if self.asked_of(m, how) not in self.ignored], default=None)
        if m.hole:
            hole = solid(VIA, m.net, m.layers, m.core)
            hole.drill = m.r
            return max([need + t.r for need, _, how in self.needs(hole, t, (None,)) if how == HOLES and self.asked_of(t, how) not in self.ignored], default=None) if HOLES in m.hole else None
        ties = not (isinstance(m.item, Pad) and isinstance(t.item, Pad))  # a net tie joins the pads of its own part, no others
        asked = lambda new, thing: max([need + thing.r for need, _, how in self.needs(as_track(new), thing, (None,), ties=ties)
                                       if self.asked_of(thing, how) not in self.ignored], default=None)
        if m.rule[2] is None or t.rule[0] == EDGE:
            return asked(m, t)
        found = [x for x in (asked(t, m), asked(m, t) if t.rule[2] is not None else None) if x is not None]  # a clearance of its own holds, of two the larger
        return max(found, default=None)

    @functools.cached_property
    def joined(self):
        """The nets that have a line to be laid: of two pads and more"""
        return {n for n, k in collections.Counter(p.net.name for p in map(lambda e: e[2], self.entries) if isinstance(p, Pad) and p.net).items() if n and k > 1}

    def shut_in(self, mine, others, yard):
        """Numbers of the pads of a part from which no track gets out, as all lies: neither to copper of its net, nor beyond the courtyard, nor to a place for a via. A zone's
        fill would not get out of there either.
        mine: its Things where it is to be; others: those round it; yard: the corners of its courtyard there. It is lenient where in doubt: the least width, the mildest of the rules that hold about there"""
        x1, y1, x2, y2 = around(yard, OUT)
        places, all_, out = self.places([((x1 + x2) / 2, (y1 + y2) / 2)], 0, math.dist((x1, y1), (x2, y2)) / 2) if self.rules.regions else (None,), [*mine, *others], []
        cells = collections.defaultdict(list)  # by mm: what a track or via there could be too near to
        for t in all_:
            a, b, c, d = around(t.core, t.r + self.reach + 0.5)
            for cell in itertools.product(range(math.floor(max(a, x1)), math.floor(min(c, x2)) + 1), range(math.floor(max(b, y1)), math.floor(min(d, y2)) + 1)):
                cells[cell].append(t)
        by_pad, own = collections.defaultdict(list), {id(m) for m in mine}
        for m in mine:
            if isinstance(m.item, Pad) and not m.hole and m.net in self.joined:
                by_pad[id(m.item)].append(m)
        for ms in by_pad.values():
            net, group = ms[0].net, self.rules.group.get(ms[0].net, 0)
            ends = [((a + c) / 2, (b + d) / 2, min(c - a, d - b)) for a, b, c, d in (around(m.core, m.r) for m in ms)]
            size = lambda layer: self.rules.size(group, layer)
            via = solid(VIA, net, self.copper, [(0, 0)], max(size(x).via_diameter.opt or size(x).via_diameter.min for x in self.copper) / MM / 2)
            via.drill = max(size(x).via_drill.opt or size(x).via_drill.min for x in self.copper) / MM / 2
            needed = {}

            def fits(new, p, layer):
                """Whether it may be there, or 'joined' if a track is at copper of its net"""
                for t in cells.get((math.floor(p[0]), math.floor(p[1])), ()):
                    if layer is not None and layer not in t.layers:
                        continue
                    if layer is not None and t.net == net and not t.hole:
                        if id(t) not in own and apart([p], t.core)[0] < t.r:
                            return 'joined'
                        continue
                    if (key := (id(t), layer)) not in needed:
                        asked = [x for x, *_ in self.needs(new, t, places, any_of=True)] + ([new.r + self.bare(t), new.drill + PASTE if self.pasted(t) else -math.inf] if new.drill else [])
                        needed[key] = max(asked, default=-math.inf) + t.r - LOOSE
                    if apart([p], t.core)[0] < needed[key]:
                        return False
                return True

            def leads_out(m, end, layer):
                wide = max(size(layer).track_width.min / MM, min((size(layer).track_width.opt or size(layer).track_width.min) / MM, end[2]))
                new = solid(TRACK, net, [layer], [(0, 0)], wide / 2)
                far = lambda p: min(p[0] - x1, x2 - p[0], p[1] - y1, y2 - p[1])
                at = lambda c: (end[0] + c[0] * WAYS, end[1] + c[1] * WAYS)
                heap, seen, walls = [(far(end), (0, 0))], {(0, 0)}, set()
                while heap and len(seen) < WHOLE:
                    d, c = heapq.heappop(heap)
                    if d <= 0:
                        return True
                    for q in ((c[0] + i, c[1] + j) for i in (-1, 0, 1) for j in (-1, 0, 1)):
                        if q not in seen:
                            seen.add(q)
                            if there := fits(new, at(q), layer):
                                if there == 'joined':
                                    return True
                                heapq.heappush(heap, (far(at(q)), q))
                            else:
                                walls.add(q)
                return len(seen) >= WHOLE or any(fits(via, at(c), None) for c in seen - walls)
            if not any(leads_out(m, end, layer) for m, end in zip(ms, ends) for layer in m.layers):
                out.append(ms[0].item.number)
        return out

    def spots(self, f, parts, point, within, angles, flips=(False,), pads=(), lead=None, few=1, copper=True, known=None):
        """[Spot]: the free places for a part nearest to a point, the nearest first, each as far from the others at least as the part is wide. Those with a pad that no track
        gets out of (`shut_in`) only where there are not enough others, and after them. Free: by the
        rules its pads are clear of tracks, vias, drawings and the pads of others (judged as a track would be), no via's hole is beside its solder paste, all of
        it is on the board, its courtyard on no other of that side, nothing in a keep-out that is meant for it. Zones don't count, they are filled anew.
        parts: as for `upset`; pads: ids of those of its pads of which one is to be near, else its middle; lead: a track (New) from the point, its layers all
        those it can be on, for `Spot.straight`; copper=False: only courtyards, edges and keep-outs count, the rest is told (`Spot.over`); known: for this itself, what it found of places"""
        known = {} if known is None else known
        if within > NEAR and len(found := self.spots(f, parts, point, within / 2, angles, flips, pads, lead, few, copper, known)) == few and not found[-1].shut:
            return found
        x0, y0 = xy(f.position)
        stands = 180 - f.orientation.degrees if f.id.value in self.flipped else f.orientation.degrees
        mine = self.pads_of[f.id.value]
        self.read([e[0] for e in mine])
        layer, corners = next((l, c()) for p, l, c in parts if p is f)
        x1, y1, x2, y2 = around(corners)
        size, spread = max(math.dist((x0, y0), p) for p in corners), max(0.5, min(x2 - x1, y2 - y1))
        ways, aims, own = {}, {}, {id(i) for i in (*(i for p in self.footprints if p.id.value == f.id.value for i in p.definition.items), *(e[2] for e in mine))}
        for flip in flips:
            for angle in angles:
                a = math.radians(stands - angle if flip else angle - stands)

                def posed(points):
                    points = [(x0 - x if flip else x - x0, y - y0) for x, y in points]
                    return [(x * math.cos(a) + y * math.sin(a), y * math.cos(a) - x * math.sin(a)) for x, y in points]
                on = lambda layers: {self.other_side[x] for x in layers} if flip else layers
                things = [Thing(t.item, t.name, t.rule, t.net, on(t.layers), posed(t.core), t.r, t.hole) for e in mine for t in e[1]]
                middle, = posed([((x1 + x2) / 2, (y1 + y2) / 2)])
                ends = [(e[2], *posed(self._moved(f, [xy(e[2].position)]))) for e in mine if e[2].id.value in pads] or [(None, middle)]
                ways[angle, flip] = things, posed(corners), *on([layer]), middle, ends
                aims[angle, flip] = [(point[0] - x, point[1] - y) for _, (x, y) in ends]
        area = around([p for points in aims.values() for p in points], within + size + self.reach)
        layers = {x for things, *_ in ways.values() for m in things for x in m.layers}
        there = [t for t in self.near(area) if id(t.item) not in own and t.rule is not None
                 and (isinstance(t.rule, set) or layers & t.layers) and (t.hole or not isinstance(t.item, Via))]  # of a via one is enough: the New has all
        news = {id(t.item): New(t.item, self.copper) for t in there if isinstance(t.item, (Track, ArcTrack, Via))}
        news = {i: (new, self.places(new.line, new.r)) for i, new in news.items()}
        solids = [({l}, line) for p, l, c in parts if p is not f for line in [c()] if meet(around(line), area)]  # what its courtyard may not meet, and on which layers
        solids += [(t.layers, t.core) for t in there if (PART in t.rule if isinstance(t.rule, set) else getattr(t.item, 'layer', None) == bt.BL_Edge_Cuts)]
        outline = self.outline or self.edges and Area(sides([(x, y) for a, b, c, d in [around([p for line in self.edges for p in line])] for x, y in ((a, b), (c, b), (c, d), (a, d))]))
        border = outline and outline.sides(area)

        def far(m, t):
            """How far a pad's middle line has to be from that of something there, None if that doesn't matter"""
            if isinstance(t.rule, set):
                return m.r if PAD in t.rule and not m.hole and m.layers & t.layers else None
            if id(t.item) in news:
                new, places = news[id(t.item)]
                needs = [need + m.r for need, _, how in self.needs(new, m, places) if self.asked_of(m, how) not in self.ignored]
                if new.kind == VIA and self.pasted(m) and new.layers & m.layers:
                    needs += [new.r + self.bare(m) + m.r, new.drill + PASTE + m.r]
                return max(needs, default=None)
            return self.from_pad(m, t)

        @functools.cache
        def by_cell(way):
            out = collections.defaultdict(set)
            for m, t in enumerate(ways[way][0]):
                x1, y1, x2, y2 = around(t.core, t.r)
                for c in itertools.product(range(math.floor(x1), math.floor(x2) + 1), range(math.floor(y1), math.floor(y2) + 1)):
                    out[c].add(m)
            return out

        @functools.cache
        def pair(way, k, m):
            """[(how far, from where, None)] for the part's origin, from one of its pads and one thing there"""
            m, t = ways[way][0][m], there[k]
            return [] if (need := far(m, t)) is None else [(need + ROUND, line, None) for line in shadows(m.core, t.core)]

        def finer(way, k, at, corner):
            """The same for all of its pads that come near that thing with the part in the square"""
            x1, y1, x2, y2 = around(there[k].core, asked[k] + corner)
            cells = by_cell(way)
            found = {m for i in range(math.floor(x1 - at[0]), math.floor(x2 - at[0]) + 1) for j in range(math.floor(y1 - at[1]), math.floor(y2 - at[1]) + 1) for m in cells.get((i, j), ())}
            return [x for m in found for x in pair(way, k, m)]
        asked = [self.reach + (news[id(t.item)][0].r if id(t.item) in news else t.r) + self.opening / MM + PASTE for t in there]

        @functools.cache
        def yard(way, k):
            """The same for its courtyard and one of the solids"""
            return [(ROUND, line, None) for line in shadows(ways[way][1], solids[k][1])]

        @functools.cache
        def coarse(way):
            """[(how far, from which box, (what to look at more closely, its number))]: all of its pads as one box, and its courtyard's"""
            things, line, on, *_ = ways[way]
            less = lambda a, b: (a[0] - b[2], a[1] - b[3], a[2] - b[0], a[3] - b[1])
            out, box = [(ROUND, less(around(core), around(line)), (yard, k)) for k, (layers, core) in enumerate(solids) if on in layers], things and around([p for m in things for p in m.core], max(m.r for m in things))
            return out + [(asked[k], less(around(t.core), box), (finer, k)) for k, t in enumerate(there) if box and (copper or isinstance(t.rule, set) or t.rule[0] == EDGE)]
        out, round_ = [], []

        def look(way, at, corner, left):
            _, line, _, middle, _ = ways[way]
            place = lambda p: (at[0] + p[0], at[1] + p[1])
            left, sure = (coarse(way), (False,)) if left is None else left
            if any(math.dist(place(middle), m) + corner < (spread / 2 if s.shut else spread) for s, m in out):  # beside one that is shut in may be one that is not
                return None
            sure = within_all([(outline, border)] * bool(outline), sure, place(line[0]), corner)
            if sure is None:
                return None
            kept, todo, (x, y) = [], left[::-1], at
            while todo:
                one = todo.pop()
                need, shape, more = one
                if more:
                    if need - math.hypot(max(shape[0] - x, 0, x - shape[2]), max(shape[1] - y, 0, y - shape[3])) > -corner:
                        if more[0] is yard and corner < size:
                            todo += yard(way, more[1])
                        elif more[0] is finer and corner < FINE:
                            todo += finer(way, more[1], at, corner)
                        else:
                            kept.append((math.inf, len(kept), one))
                elif (short := need - apart([at], shape)[0]) > corner:
                    return None
                elif short > -corner:
                    kept.append((-short, len(kept), one))
            return [x for *_, x in sorted(kept)], sure  # what is most in the way first
        for gap, way, at in nearest(aims, within, PARTS_GRID, None, look):
            things, _, on, middle, ends = ways[way]
            place = lambda p: (at[0] + p[0], at[1] + p[1])
            if outline and not all(outline.has(place(p)) for m in things for p in m.core):  # beyond the edge without crossing it: they lie outside its courtyard
                continue
            pad, end = min(ends, key=lambda e: math.dist(place(e[1]), point))
            straight, there_ = None, [Thing(m.item, m.name, m.rule, m.net, m.layers, [place(p) for p in m.core], m.r, m.hole) for m in things]
            if lead and pad:
                line, both = lead.at(point, place(end)), lead.layers & {x for m in things if m.item is pad and not m.hole for x in m.layers}
                line.layers = frozenset([on if on in both else min(both)] if both else ())
                straight = bool(both) and not self.hits(line, [t for t in self.near(self.reaches(line)) if id(t.item) not in own] + there_)
            over = () if copper else list(dict.fromkeys(called(t.item) if id(t.item) in news else t.name for k, t in enumerate(there) if any(need - apart([at], line)[0] > 1e-9 for need, line, _ in finer(way, k, at, 0))))
            if copper and (at, way) not in known:
                round_ = round_ or [t for t in self.near(around([area[:2], area[2:]], OUT + 1)) if id(t.item) not in own]
                known[at, way] = self.shut_in(there_, round_, [place(p) for p in ways[way][1]])
            out.append((Spot(at, *way, pad and pad.number, gap, math.dist(place(middle), point), straight, over, known.get((at, way), [])), place(middle)))
            shut = sum(bool(s.shut) for s, _ in out)
            if len(out) - shut == few or shut == SHUT:
                break
        return sorted((s for s, _ in out), key=lambda s: bool(s.shut))[:few]

    def bare(self, thing):
        """How far round it there is no solder mask, where a via would drink the solder"""
        if thing.rule is None:
            return 0
        if isinstance(thing.item, Pad) and thing.item.proto.type in (bt.PT_SMD, bt.PT_EDGE_CONNECTOR):
            stack = thing.item.padstack.proto
            return max([self.opening, *(x.solder_mask_settings.solder_mask_margin.value_nm for x in (stack.front_outer_layers, stack.back_outer_layers))]) / MM
        return -math.inf

    # Planes

    def fills(self, net=None):
        """{layer: [(net, box, Area)]} of the zones, of a net or of all, as they are filled now"""
        if net in self.filled:
            return self.filled[net]
        out = self.filled[net] = collections.defaultdict(list)
        ours = {z.id.value for z in self.zones}
        self.full = self.full or [z for z in self.board.get_zones() if z.id.value in ours]
        for z in self.full:
            if z.net and (net is None or z.net.name == net):
                for layer, polygons in z.filled_polygons.items():
                    for q in polygons:
                        line = flat(q.proto.outline)
                        out[layer].append((z.net.name, around(line), Area([side for l in (line, *map(flat, q.proto.holes)) for side in sides(l)])))
        return out

    def changes(self, nets):
        """[Change] of these nets where the return current changes planes: the plane of a layer is the nearest filled zone over or under the
        tracks there. As `kp impedance` has it (skills/kicad-physics, impedance.returns)."""
        height, y = {}, 0
        for l in self.board.get_stackup().layers:
            if l.proto.enabled:
                height[l.layer] = y
                y += l.thickness
        fills, tracks, out = self.fills(), collections.defaultdict(list), []

        def plane(layer, p):
            """The nearest above and the nearest below, and of these the nearer"""
            k, found = self.copper.index(layer), []
            for way in (self.copper[:k][::-1], self.copper[k + 1:]):
                found += next(([(x, net)] for x in way for net, (a, b, c, d), area in fills.get(x, ()) if a < p[0] < c and b < p[1] < d and area.has(p)), [])
            return min(found, key=lambda x: abs(height[x[0]] - height[layer]), default=None)
        for *_, x in self.entries:
            if isinstance(x, (Track, ArcTrack)) and x.net.name in nets:
                line = line_of(x)
                tracks[x.net.name, x.layer] += zip(line, line[1:])
        for *_, v in self.entries:
            if not isinstance(v, Via) or v.net.name not in nets:
                continue
            at, planes = xy(v.position), {}
            for layer in self.copper:
                pieces = tracks[v.net.name, layer]
                if any(distance(at, a, b) < radius(v) for a, b in pieces):
                    votes = collections.Counter()
                    for a, b in pieces:
                        n = max(1, math.ceil(math.dist(a, b) / STEP)) if distance(at, a, b) < BESIDE else 0
                        for p in ((a[0] + (b[0] - a[0]) * (k + 0.5) / n, a[1] + (b[1] - a[1]) * (k + 0.5) / n) for k in range(n)):
                            if radius(v) + ANTIPAD < math.dist(p, at) < BESIDE and (found := plane(layer, p)):
                                votes[found] += 1
                    if votes:
                        planes[layer] = votes.most_common(1)[0][0]
            if len(set(planes.values())) > 1:
                out.append(Change(v.net.name, at, sorted(set(planes.values()))))
        return out

    def joins(self, net, layers, at, within):
        """Whether a via or plated hole of the net is so near that goes through all these layers"""
        return any(math.dist(at, xy(x.position)) <= within + 1e-6 for *_, x in self.entries if isinstance(x, (Via, Pad)) and x.net and x.net.name == net and (
            set(layers) <= spanned(x, self.copper) if isinstance(x, Via) else x.proto.type == bt.PT_PTH))


def called(item):
    return f'via {item.net.name}' if isinstance(item, Via) else f'track {item.net.name} {bt.BoardLayer.Name(item.layer)[3:].replace("_", ".")}'


def edge(thing):
    return isinstance(thing.rule, tuple) and thing.rule[0] == EDGE


def is_area(thing):
    """Whether it is a keep-out or an edge"""
    return isinstance(thing.rule, set) or edge(thing)


def reference(footprint):
    return footprint.reference_field.text.value


def number(mm):
    return f'{mm:.3f}'.rstrip('0').rstrip('.')
