"""`kc exits`: a pad's track leaves over the end of the pad, not through the gap to the pad beside it. Runs on the copy, as `route.lay_open` does.

Where a pad of another net stands close beside a pad, copper in the gap between the two fits the rules, but is where solder bridges. Such a track gets its
first pieces laid anew: from the middle of the pad straight out past its end, then on to the old line, which keeps its place from there on, or onto the next
piece of it that this straight meets (then all of the first piece slides over). Widths stay. A preference, not a rule: what finds no easy way stays as it is.
KiCad's rule check has the last word: what it finds goes back."""
import collections
import copy
import fnmatch
import math
import time

from kipy.board_types import ArcTrack, Pad, Track, Via
from kipy.geometry import Vector2
from kipy.proto.board import board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.common.types.base_types_pb2 import RuleSeverity
from kipy.proto.common.types.enums_pb2 import KiCadObjectType

from . import progress
from .boardio import EDGE, MM, PAD, TRACK, VIA, distance, inside, ratsnest, refill
from .facts import names as some, short, violations
from .pairs import like_pairs
from .room import Room, sides
from .route import copper, judged, matching, other_of_pair, picture, plan as planned, wrong_in
from .widen import CELL, SLACK, Lines, Piece, apart, cells, left_out, nearest

CLOSE = 0.6  # mm: a pad of another net so near stands beside a pad
OVER = 0.01  # mm that a track may stick out over the edge of its pad: nobody sees it
BESIDE = 0.1  # mm along which two pads face each other at least
LONG, SQUARE = 1.5, 1.2  # times as long as wide: such a pad's ends are its short edges, whatever stands there; below the second it has none by its shape
DEEP = 6  # bends of the old line that a new way may come back to
OUT = 0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.8, 1.2, 1.8  # mm past the pad's end where the straight may bend towards the old line
BEND, SHARP, EARLY, ODD = 0.15, 1.0, 0.15, 0.3  # what a bend of 45 degrees costs in mm of track; one of more than that on top; one nearer to the pad's end than half the width; a direction that no other track has
LONGER = 1.0  # mm that a line may get longer by it, at most
SAME = 0.05  # mm: so much the length of a net may change that has to be as long as others
APART = 2.0  # mm past a pad's end where a line of a pair has to be again where it was; and from one pad of a pair to the other
EIGHT = [(round(math.cos(k * math.pi / 4), 12), round(math.sin(k * math.pi / 4), 12)) for k in range(8)]  # directions of tracks
ALL = -math.inf, -math.inf, math.inf, math.inf  # a box
ROUNDS, CHECKS = 8, 8  # of trying again what found no room, as others have moved; of rule checks


# ---- plain numbers

def turn(ax, ay, bx, by):
    """Degrees between two directions"""
    return math.degrees(math.atan2(abs(ax * by - ay * bx), ax * bx + ay * by))


def bends(points):
    """[degrees] at each bend of a line"""
    steps = [(q[0] - p[0], q[1] - p[1]) for p, q in zip(points, points[1:])]
    return [turn(*u, *v) for u, v in zip(steps, steps[1:])]


def length(points):
    return sum(map(math.dist, points, points[1:]))


def ways(line, start, at, outs, wide):
    """[(cost, k, corners)], the best first: ways from `at` straight out and on to the corner `k` of a line, which goes on from there as it was. start: its last corner in the pad;
    outs: [(ux, uy, mm)] of the directions to leave by, and how far the pad reaches there; wide: of the track"""
    out = {}
    for k in range(start + 1, min(len(line), start + 1 + DEEP)):
        px, py = line[k][0] - at[0], line[k][1] - at[1]
        old, after = length(line[:k + 1]), [line[k + 1]] if k + 1 < len(line) else []
        sx, sy = line[k][0] - line[k - 1][0], line[k][1] - line[k - 1][1]
        n = math.hypot(sx, sy)
        ends = {*EIGHT[:4], (sx / n, sy / n)}  # lines through the corner
        for ux, uy, reach in outs:
            along, off = px * ux + py * uy, ux * py - uy * px
            found = [(0,)] if abs(off) < 1e-6 and along >= reach else []
            for dx, dy in ends:
                cross = ux * dy - uy * dx
                if abs(cross) > 1e-3 and (s := (px * dy - py * dx) / cross) >= reach:  # where the straight meets it
                    found.append((0, (s * ux, s * uy)))
                slants = [(jx, jy, 0) for jx, jy in EIGHT if 1 < turn(ux, uy, jx, jy) < 61]
                if min(abs(ux), abs(uy), abs(abs(ux) - abs(uy))) > 1e-6:  # a pad that is turned oddly
                    slants += [((ux - side * uy) * math.sqrt(0.5), (uy + side * ux) * math.sqrt(0.5), ODD) for side in (1, -1)]
                for jx, jy, odd in slants:
                    if abs(cross := jx * dy - jy * dx) < 1e-3:
                        continue
                    for more in {*OUT, wide / 2, wide}:
                        ex, ey = ux * (reach + more), uy * (reach + more)
                        t = ((px - ex) * dy - (py - ey) * dx) / cross
                        if t > 1e-4:
                            found.append((odd, (ex, ey), (ex + jx * t, ey + jy * t)))
            for odd, *corners in found:
                corners = [at, *((round(at[0] + x, 6), round(at[1] + y, 6)) for x, y in corners)]
                if math.dist(corners[-1], line[k]) > 1e-5:
                    corners.append(line[k])
                if len(corners) < 2 or min(map(math.dist, corners, corners[1:])) < 1e-5:
                    continue
                angles, mm = bends(corners + after), length(corners)
                if max(angles, default=0) > 91 or mm > old + LONGER:
                    continue
                first = math.dist(corners[0], corners[1]) - reach
                cost = mm - old + odd + sum(BEND * a / 45 + SHARP * (a > 50) for a in angles) + EARLY * (first < wide / 2 - 1e-6 and len(corners) > 2) + 0.001 * k
                # what comes after the corner k differs by k: the bends that this way leaves standing
                cost += sum(BEND * a / 45 + SHARP * (a > 50) for a in bends(line[k:]))
                key = tuple(corners[1:-1]), k
                if key not in out or cost < out[key][0]:
                    out[key] = cost, k, corners
    return sorted(out.values(), key=lambda w: w[0])


# ---- what lies on the board

class Pin:
    """A pad on one copper layer that has one of another net close beside it. ways: [(ux, uy, mm from its middle to its end)]; half: mm from its middle to the edge along the gap;
    gaps: the gaps between it and those beside it, four corners each"""
    __slots__ = 'thing', 'name', 'net', 'layer', 'at', 'ways', 'half', 'gaps', 'far', 'core', 'r'

    def __init__(self, thing, layer, name, others):
        """others: the Things of the pads around"""
        p, self.thing, self.net, self.layer, self.core, self.r, self.name, self.gaps, self.ways, self.far = thing.item, thing, thing.net, layer, thing.core, thing.r, name, [], [], 0
        stack = p.padstack.proto.copper_layers
        s = next((x for x in stack if x.layer == layer), stack[0])
        a, w, h = math.radians(p.padstack.angle.degrees), s.size.x_nm / MM / 2, s.size.y_nm / MM / 2
        x, y, u, v = s.offset.x_nm / MM, s.offset.y_nm / MM, (math.cos(a), -math.sin(a)), (math.sin(a), math.cos(a))
        self.at = round(p.position.x / MM + x * u[0] + y * v[0], 6), round(p.position.y / MM + x * u[1] + y * v[1], 6)
        if s.shape not in (bt.PSS_OVAL, bt.PSS_RECTANGLE, bt.PSS_ROUNDRECT, bt.PSS_CHAMFEREDRECT) or p.proto.type != bt.PT_SMD:
            return
        if h > w:
            w, h, u, v = h, w, v, u
        u, v = (tuple(round(x, 9) for x in d) for d in (u, v))
        found = [self._gaps(others, *x) for x in ((u, v, w, h), (v, u, h, w))]
        if w < LONG * h and found[1] and (w < SQUARE * h or not found[0]):
            u, v, w, h, found = v, u, h, w, found[::-1] if not found[0] else [(), ()]
        self.gaps, self.half, self.ways = found[0], h, [(*u, w), (-u[0], -u[1], w)]
        self.far = max((math.dist(p, self.at) for gap in self.gaps for p in gap), default=0)

    def _gaps(self, others, u, v, w, h):
        out = []
        for t in others:
            along, up = ([(x - self.at[0]) * d[0] + (y - self.at[1]) * d[1] for x, y in t.core] for d in (u, v))
            lo, hi = max(-w, min(along) - t.r), min(w, max(along) + t.r)
            side = 1 if min(up) > 0 else -1 if max(up) < 0 else 0
            far = min(side * x for x in up) - t.r
            if side and hi - lo >= BESIDE and 0 < far - h <= CLOSE:
                out.append([(self.at[0] + x * u[0] + side * y * v[0], self.at[1] + x * u[1] + side * y * v[1])
                            for x, y in ((lo + OVER, h + OVER), (hi - OVER, h + OVER), (hi - OVER, far), (lo + OVER, far))])
        return out

    def has(self, p):
        return min(distance(p, *s) for s in sides(self.core)) <= self.r + 1e-6 or len(self.core) > 2 and inside(self.core, p)

    def beside(self, line, widths):
        """How a line lies in these gaps: 0 not at all, 1 it sticks out into one over the edge of the pad, 2 it runs in one"""
        worst = 0
        for a, b, w in zip(line, line[1:], widths):
            for gap in self.gaps if distance(self.at, a, b) < self.far + w / 2 else ():
                far = 0 if inside(gap, a) else min(apart(*a, *b, *p, *q) for p, q in sides(gap))
                if far < w / 2 - 1e-6:
                    worst = max(worst, 1 if far else 2)
        return worst


def pins_of(things, parts):
    """{(net, layer, cell): [Pin]} of all pads that have a net. things: the pads as `room.Thing`s; parts: of the board"""
    names, grid, there = {}, collections.defaultdict(list), [t for t in things if isinstance(t.item, Pad) and not t.hole]
    for part in parts:
        pads = [i for i in part.item.definition.items if isinstance(i, Pad)]
        for p in pads:
            names[p.id.value] = part.ref, p.number, len({x.number for x in pads if x.net and x.net.name}) < 3
    for t in there:
        for c in {c for s in sides(t.core) for c in cells(*s[0], *s[1], t.r)}:
            grid[c].append(t)
    out = collections.defaultdict(list)
    for t in there:
        if t.net:
            ref, number, few = names[t.item.id.value]
            close = {id(o): o for s in sides(t.core) for c in cells(*s[0], *s[1], t.r + CLOSE) for o in grid[c]
                     if o.net != t.net and not (few and names[o.item.id.value][0] == ref)}  # between the two pads of a small part is its body
            for layer in t.layers:
                pin = Pin(t, layer, f'{ref}.{number}', [o for o in close.values() if layer in o.layers])
                for c in {c for s in sides(t.core) for c in cells(*s[0], *s[1], t.r)}:
                    out[t.net, layer, c].append(pin)
    return out


class Line:
    """Tracks in a row between two places where they end or others join. at: its corners; widths: between them; pins: the Pin in which it begins, or None, and that in which it ends;
    pieces: what of it lies in the grid"""
    __slots__ = 'strand', 'net', 'layer', 'at', 'widths', 'pins', 'pieces', 'was', 'known', 'why', 'like'

    def __init__(self, strand, net, layer, at, widths, pins):
        self.strand, self.net, self.layer, self.at, self.widths, self.pins, self.pieces, self.was, self.known, self.why = strand, net, layer, at, widths, pins, [], (at, widths), {}, {}

    def seen(self, end):
        """(corners, widths) from that end on"""
        return (self.at[::-1], self.widths[::-1]) if end else (self.at, self.widths)


class Strand:
    """The tracks of KiCad's that belong together; made: ids of those on the copy that it got beside them; joints: places where two of them go on straight, which stay"""

    def __init__(self, items):
        self.items, self.lines, self.made, self.joints = items, [], [], set()

    @property
    def changed(self):
        return any((x.at, x.widths) != x.was for x in self.lines)


def inner(line, pin):
    """Its last corner in the pad that it begins in, None if it never leaves it"""
    return next((k - 1 for k, p in enumerate(line) if not pin.has(p)), None)


class Exits(Lines):
    """The tracks that may change, among all that lies on the board"""

    def _pieces(self, ours, still):
        self.still, self.strands = still, []
        return [Piece([t], *((v.x / MM, v.y / MM) for v in (t.start, t.end))) for t in ours.values()]

    def arrange(self, pins):
        """Makes `strands` of the pieces. pins: {(net, layer, cell): [Pin]}"""
        nm = lambda p: (round(p[0] * MM), round(p[1] * MM))
        ends, foreign, anchors = collections.defaultdict(list), set(), collections.defaultdict(list)
        for p in self.pieces:
            for q in (p.a, p.b):
                ends[p.net, p.layer, nm(q)].append(p)
                for c in cells(*q, *q, p.width / 2 + 0.5):
                    anchors[p.net, p.layer, c].append((q, 0, p))
        for net, things in self.still.items():
            for t in things:
                if isinstance(t.item, Pad):
                    continue
                for layer in t.layers:
                    for q in {t.core[0], t.core[-1]}:
                        foreign.add((net, layer, nm(q)))
                        for c in cells(*q, *q, t.r + 0.5):
                            anchors[net, layer, c].append((q, t.r if isinstance(t.item, Via) else 0, None))
        used = set()
        for p in self.pieces:
            if id(p) in used:
                continue
            used.add(id(p))
            row, tips = [p], [p.a, p.b]
            for k in (1, 0):  # on, then back
                while len(there := ends[place := (p.net, p.layer, nm(tips[k]))]) == 2 and place not in foreign:
                    q = there[there[0] is row[-1 if k else 0]]
                    if id(q) in used:
                        break
                    used.add(id(q))
                    row.insert(len(row) * k, q)
                    tips[k] = q.b if nm(q.a) == nm(tips[k]) else q.a
            at = [tips[0]]
            for q in row:
                at.append(q.b if nm(q.a) == nm(at[-1]) else q.a)
            strand = Strand([q.items[0] for q in row])
            strand.joints = {q for o, q, r in zip(at, at[1:], at[2:]) if bends([o, q, r])[0] < 1e-3}
            self.strands.append(strand)
            for corners, widths, theirs in self._between_pads(at, [q.width for q in row], lambda c: pins.get((p.net, p.layer, c), ())):
                for x in self._between_joints(corners, widths, theirs, anchors, p.net, p.layer, {id(q) for q in row}, lambda c: pins.get((p.net, p.layer, c), ())):
                    line = Line(strand, p.net, p.layer, *x)
                    strand.lines.append(line)
            for q in row:
                self._off(q)
            for line in strand.lines:
                line.like = p
                line.pieces = [self.piece(p, a, b, w, line) for a, b, w in zip(line.at, line.at[1:], line.widths)]
                for q in line.pieces:
                    self.put(q)

    def _between_pads(self, at, widths, pins):
        """Cuts a row of tracks in each pad that it goes through"""
        within = [next((x for x in pins((math.floor(p[0] / CELL), math.floor(p[1] / CELL))) if x.has(p)), None) for p in at]
        cuts, k = [], 0
        while k < len(at):
            n = k
            while n + 1 < len(at) and within[n + 1] is within[k]:
                n += 1
            if within[k] and k > 0 and n < len(at) - 1:
                cuts.append(min(range(k, n + 1), key=lambda j: math.dist(at[j], within[k].at)))
            k = n + 1
        marks = [0, *cuts, len(at) - 1]
        return [(at[i:j + 1], widths[i:j], [within[i], within[j]]) for i, j in zip(marks, marks[1:])]

    def _between_joints(self, at, widths, theirs, anchors, net, layer, own, pins):
        """Cuts it where something of its net joins it on the way"""
        found = set()
        for k, (a, b, w) in enumerate(zip(at, at[1:], widths)):
            touched = {(q, r) for c in cells(*a, *b, 0) for q, r, p in anchors.get((net, layer, c), ()) if id(p) not in own}
            touched |= {(x.at, x.r) for x in {id(x): x for c in cells(*a, *b, w / 2) for x in pins(c)}.values() if x not in theirs and not x.has(a) and not x.has(b) and min(apart(*a, *b, *s[0], *s[1]) for s in sides(x.core)) < x.r + w / 2}
            for q, r in touched:
                if distance(q, a, b) < r + w / 2 and min(math.dist(q, at[0]), math.dist(q, at[-1])) > 1e-6 and not any(x and x.has(q) for x in theirs):
                    n = math.dist(a, b)
                    t = min(max(((q[0] - a[0]) * (b[0] - a[0]) + (q[1] - a[1]) * (b[1] - a[1])) / n / n, 0), 1)
                    found.add((k, t, (round(a[0] + (b[0] - a[0]) * t, 6), round(a[1] + (b[1] - a[1]) * t, 6))))
        out, last, k0 = [], [at[0]], 0
        ws = []
        for k, w in enumerate(widths):
            for _, t, p in sorted(x for x in found if x[0] == k):
                if math.dist(p, last[-1]) > 1e-6:
                    last.append(p)
                    ws.append(w)
                if len(last) > 1:
                    out.append((last, ws))
                    last, ws = [p], []
            if math.dist(at[k + 1], last[-1]) > 1e-6:
                last.append(at[k + 1])
                ws.append(w)
        if len(last) > 1:
            out.append((last, ws))
        return [(p, ws, [theirs[0] if k == 0 else None, theirs[1] if k == len(out) - 1 else None]) for k, (p, ws) in enumerate(out)]

    def _off(self, p):
        for c in p.cells:
            self.grid[p.layer, c].discard(p)

    def piece(self, like, a, b, width, line):
        p = copy.copy(like)
        p.a, p.b, p.was, p.width, p.line, p.cells = a, b, (a, b), width, line, ()
        p.straight()
        if self.room.rules.regions:
            p.thing = copy.copy(like.thing)
            p.places = p.thing.places = self.room.places([a, b], width / 2, 0.1)
            p.key = self.key_of(p.thing), p.key[1], p.layer
        return p

    def lay(self, line, at, widths):
        for p in line.pieces:
            self._off(p)
        pieces = [self.piece(line.like, a, b, w, line) for a, b, w in zip(at, at[1:], widths)]
        line.at, line.widths, line.pieces = at, widths, pieces
        for p in pieces:
            self.put(p)

    def hinders(self, p, line, olds, pin):
        """What is in the way of a piece that is to take the place of these: something it would come too near to, and nearer than they are"""
        r, start = p.width / 2, p.a
        if pin.has(p.a):  # in the pad it may touch what else leaves there
            ux, uy, far = pin.ways[0]
            n = abs((p.b[0] - p.a[0]) * ux + (p.b[1] - p.a[1]) * uy)
            in_pad = far - abs((p.a[0] - pin.at[0]) * ux + (p.a[1] - pin.at[1]) * uy)
            start = tuple(u + (v - u) * min(1, in_pad / n) for u, v in zip(p.a, p.b)) if n else p.b
        for o in self.near(p.layer, p.a, p.b, r + self.reach):
            if isinstance(o, Piece) and o.line is line:
                continue
            same = o.net == p.net
            if same and not isinstance(o, Piece) and any(pin.has(((x1 + x2) / 2, (y1 + y2) / 2)) for x1, y1, x2, y2, _ in o.sides):
                continue
            need, a = (0, start) if same else (self.gap(p, o), p.a)
            if need is None:
                continue
            for x1, y1, x2, y2, other in o.sides:
                d = apart(*a, *p.b, x1, y1, x2, y2)
                if d < r + (0 if same else need - SLACK) + other - 1e-5 and d < min(apart(*q.a, *q.b, x1, y1, x2, y2) + (q.width - p.width) / 2 for q in olds) - 1e-6:
                    return o
        return None

    def mend(self, line, end, budget=math.inf, near=False):
        """Lays the end of a line anew if there is a way. Returns whether; else line.why[end] says why not. budget: mm that its length may change; near: it has to be soon where it was"""
        pin, (at, widths) = line.pins[end], line.seen(end)
        if (i := inner(at, pin)) is None:  # the pad joins what it joins
            self.lay(line, at[:1], [])
            return True
        other = line.pins[1 - end]
        if other and pin.beside(at, widths) < 2 and min(apart(*a, *b, *c, *d) for a, b in sides(pin.core) for c, d in sides(other.core)) - pin.r - other.r < CLOSE:
            line.why[end] = 'to the pad of its net beside it'
            return False
        wide = widths[i]
        neck = min(wide, 2 * pin.half) if wide > 2 * (pin.half + OVER) else None  # so narrow it is as far as the pad goes, and half its width on
        if end not in line.known or line.known[end][0] != at:
            (ux, uy, _), found = pin.ways[0], []
            off = ux * (at[i][1] - pin.at[1]) - uy * (at[i][0] - pin.at[0])
            most = max(0, pin.half - wide / 2)
            for y in {0, round(max(-most, min(most, off)), 3)}:  # in the middle, or else no farther over than needed
                for vx, vy, far in pin.ways:
                    start = tuple(round(p + q, 6) for p, q in zip(pin.at, (-uy * y, ux * y)))
                    knee = [pin.at, tuple(round(p + q, 6) for p, q in zip(start, (vx * abs(y), vy * abs(y))))] if y else [start]
                    found += [(cost + (abs(y) > 0) * 3 * BEND, k, knee + corners[1:]) for cost, k, corners in ways(at, i, start, [(vx, vy, far)], wide)]
            line.known[end] = at, sorted(found, key=lambda x: x[0])
        was = other.beside(at, widths) if other else 0
        line.why.pop(end, None)
        for _, k, corners in line.known[end][1]:
            if neck:
                a, b = corners[:2]
                part = (pin.ways[0][2] + wide / 2 + SLACK) / math.dist(a, b)
                if part > 1 + 1e-9 or len(corners) == 2 and part > 1 - 1e-9:
                    continue
                if part < 1 - 1e-9:
                    corners = [a, tuple(round(p + (q - p) * part, 6) for p, q in zip(a, b)), *corners[1:]]
            if min(map(math.dist, corners, corners[1:])) < 1e-5:
                continue
            new, n = corners + at[k + 1:], len(corners) - 1
            back = corners[-2] if distance(corners[-2], at[k - 1], at[k]) < 1e-5 else at[k]
            if abs(length(new) - length(at)) > budget or near and math.dist(back, pin.at) > pin.ways[0][2] + APART:
                line.why.setdefault(end, 'its length or its place beside the other of its pair has to stay')
                continue
            for ws in dict.fromkeys([(neck or wide, *(wide,) * (n - 2), widths[k - 1])[-n:], (neck or wide, *(wide,) * (n - 1))]):
                all_ws = [*ws, *widths[k:]]
                if pin.beside(new, all_ws) or other and other.beside(new, all_ws) > was:
                    continue
                pieces = [self.piece(line.like, a, b, w, line) for a, b, w in zip(corners, corners[1:], ws)]
                olds = line.pieces[len(line.pieces) - k:] if end else line.pieces[:k]
                if not (o := next(filter(None, (self.hinders(p, line, olds, pin) for p in pieces)), None)):
                    self.lay(line, *((new[::-1], all_ws[::-1]) if end else (new, all_ws)))
                    return True
                line.why.setdefault(end, self.named(o))
        line.why.setdefault(end, 'no way over the end without a sharp bend or a detour')
        return False

    def mend_pair(self, line, end, other, todo):
        """Both lines of a pair at their pads there, or neither: each gets as much longer as the other. Returns whether"""
        at = line.pins[end].at
        two = [(line, end), *((x, e) for x, e in todo if x.net == other and math.dist(x.pins[e].at, at) < APART and x.pins[e].beside(x.at, x.widths))]
        were = [(x.at, x.widths) for x, _ in two]
        if len(two) == 2 and all(self.mend(x, e, near=True) for x, e in two):
            grown = [length(x.at) - length(at) for (x, _), (at, _) in zip(two, were)]
            if abs(grown[0] - grown[1]) <= SAME / 2:
                return True
        for (x, _), was in zip(two, were):
            if (x.at, x.widths) != was:
                self.lay(x, *was)
        for x, e in two:
            x.why[e] = "of a pair whose lines can't move alike"
        return False

    def all(self):
        return (line for s in self.strands for line in s.lines)

    def named(self, o):
        if isinstance(o, Piece):
            return 'a track in the way' if o.net else 'copper without a net in the way'
        rule = self.asking[o.key].rule
        return {PAD: 'a pad in the way', VIA: 'a via in the way', TRACK: 'a track in the way', EDGE: "the board's edge"}.get(rule[0] if isinstance(rule, tuple) else None, 'something else in the way')

    def home(self, strand):
        """Its lines where they were, and whoever has taken that room meanwhile likewise. Returns the strands changed"""
        out, waiting = set(), [strand]
        while waiting:
            s = waiting.pop()
            out.add(s)
            for line in s.lines:
                if (line.at, line.widths) != line.was:
                    self.lay(line, *line.was)
            for p in [p for line in s.lines for p in line.pieces]:
                for o in self.near(p.layer, p.a, p.b, p.width / 2 + self.reach):
                    if isinstance(o, Piece) and o.net != p.net and o.line.strand not in out and o.line.strand.changed and (need := self.gap(p, o)) is not None and \
                            apart(*p.a, *p.b, *o.a, *o.b) < p.width / 2 + need - SLACK + o.width / 2 - 1e-5:
                        waiting.append(o.line.strand)
        return out


def made(strand):
    """KiCad's tracks for a strand as it lies now: (those that stay, those with another place or width, those that are new)"""
    if not strand.changed:
        return strand.items, [], []
    nm, row = lambda q: (round(q[0] * MM), round(q[1] * MM)), []
    for line in strand.lines:
        for a, b, w in zip(line.at, line.at[1:], line.widths):
            if row and row[-1][1] == a and row[-1][2] == w and a not in strand.joints and max(bends([row[-1][0], a, b])) < 1e-3:
                a = row.pop()[0]
            row.append((a, b, w))
    left = {}
    for t in strand.items:
        left.setdefault((frozenset((nm((v.x / MM, v.y / MM)) for v in (t.start, t.end))), t.width), []).append(t)
    stay, new = [], []
    for a, b, w in row:
        there = left.get((frozenset((nm(a), nm(b))), round(w * MM)))
        if there:
            stay.append(there.pop())
        else:
            new.append((a, b, w))
    free, other, fresh = [t for ts in left.values() for t in ts], [], []
    for a, b, w in new:
        x = Track(proto=(free[0] if free else strand.items[0]).proto)
        x.start, x.end, x.width = Vector2.from_xy(*nm(a)), Vector2.from_xy(*nm(b)), round(w * MM)
        if free:
            free.pop(0)
            other.append(x)
        else:
            x.proto.ClearField('id')
            fresh.append(x)
    return stay, other, fresh


# ---- the work

def plan(s, a):
    a.which, a.nets, a.may_move = a.nets, (), ()  # `route.plan` takes no parts among the nets
    return planned(s, a, over_the_ends)


def over_the_ends(c, a, d):
    """What `route.plan` does on the copy for `kc exits`"""
    board, api = c.pcb, c.pcb.api
    refill(api)
    every = {n.name for n in api.get_nets() if n.name}
    refs = {p.ref for p in board.parts()}
    by_part = {r for x in a.which for r in refs if fnmatch.fnmatchcase(r, x)}
    nets = matching([x for x in a.which if not any(fnmatch.fnmatchcase(r, x) for r in refs)], every)
    stays = matching(a.leave, every) if a.leave else set()
    before, was_open = copper(api), collections.Counter(e.net.name for e in ratsnest(api))
    led = lead_out(board, before.values(), lambda pin: (not a.which or pin.net in nets or pin.name.rpartition('.')[0] in by_part) and pin.net not in stays)
    api.save()

    after, still, summary = copper(api), collections.Counter(e.net.name for e in ratsnest(api)), led.told()
    differs = {x.id.value for s in led.lines.strands for x in made(s)[1]}
    new, removed = [x for i, x in after.items() if i not in before or i in differs], [x for i, x in before.items() if i not in after or i in differs]
    if not new:
        return ['nothing changed: ' + summary[0], *summary[1:]], None
    names = sorted({x.net.name for x in new})
    summary.insert(1, f'{sum(s.changed for s in led.lines.strands)} tracks of {len(names)} nets laid anew at a pad, {sum(length(x.at) - length(x.was[0]) for x in led.lines.all()):+.2f} mm in all')
    if worse := {n: still[n] - was_open[n] for n in still if still[n] > was_open[n]}:
        summary.append('WORSE, new open lines in: ' + some(f'{n} ({k})' for n, k in sorted(worse.items())))
    if unheeded := led.lines.room.rules.unheeded:
        summary.append(f'rules that only the rule check goes by: {some(sorted(set(unheeded)))}')
    errors = sum(m.severity == RuleSeverity.RS_ERROR for m in led.fresh)
    summary.append(f'DRC, zones filled anew: {errors} errors and {len(led.fresh) - errors} warnings that were not there before')
    summary += ['  ' + x for x in violations(board, led.fresh)[0]] if led.fresh else []
    edits = editor_commands_pb2.ApplyEdits(as_read=[api.as_read(removed), api.as_read(new)]).SerializeToString()
    return summary, dict(verb="Lead over the pads' ends", edits=edits, swap=None, seconds=led.seconds, names=names, nets={n: (was_open[n], still[n]) for n in sorted({*names, *was_open, *still})},
                         wrong=[wrong_in(led.errors_before), wrong_in(led.errors)], picture=picture(c, new, [], names, None, f'{d}/plan'),
                         errors=errors, open=sum(still[n] for n in names), new=[x.id.value for x in new], removed=[x.id.value for x in removed], changed=sorted(differs))


class Led:
    """What `lead_out` did. lines: the Exits; first, now: {name of a pad: 1 if a track of it sticks out into a gap, 2 if one runs in it} before and after; near: the Pins with one beside them;
    fixed: names of those whose track may not change; went_back: {Strand: why}; errors_before, errors: `judged`, None if there was nothing to do; fresh: markers that were not there before"""

    def __init__(self, lines, first, near, fixed, asked):
        self.lines, self.first, self.now, self.near, self.fixed, self.asked = lines, first, first, near, fixed, asked
        self.went_back, self.errors_before, self.errors, self.fresh, self.seconds = {}, None, None, [], 0

    def left(self):
        """{why: names of pads}"""
        why = collections.defaultdict(set)
        for line in self.lines.all():
            for e, pin in enumerate(line.pins):
                if pin and pin.name in self.now and self.asked(pin) and pin.beside(line.at, line.widths):
                    why[f'taken back for {self.went_back[line.strand]}' if line.strand in self.went_back else line.why.get(e, 'not tried')].add(f'{pin.name} ({short(pin.net)})')
        if self.fixed:
            why['locked, in a group or an arc'] = self.fixed
        return dict(sorted(why.items(), key=lambda i: -len(i[1])))

    def told(self):
        n = collections.Counter(self.first.values())
        return [f'{len({x.name for x in self.near})} pads have one of another net within {CLOSE:g} mm beside them; at {len(self.first)} of them a track lies in that gap: {n[1]} stick out over the '
                f'edge of the pad, {n[2]} run beside it. {len(self.first) - len(self.now)} mended, {len(self.now)} left'] + \
            [f'  left, {w}: {len(x)}: {some(sorted(x), 8)}' for w, x in self.left().items()]

    def in_short(self):
        """The same in a line, for a plan of new tracks; [] if there is nothing to tell"""
        if not self.first:
            return []
        return [f'{len(self.first)} tracks lay in the gap between their pad and the one beside it: {len(self.first) - len(self.now)} lead out over the end of the pad now' +
                (f', {len(self.now)} stay: ' + '; '.join(f'{w}: {some(sorted(x), 5)}' for w, x in self.left().items() if w != 'locked, in a group or an arc') if self.now else '')]


def lead_out(board, tracks, asked=lambda pin: True, same=()):
    """Lays the tracks of a copy that lie in the gap beside their pad out over its end, as far as that is easy, and has KiCad check it. tracks: those that may change, but for arcs, vias and
    what is locked or grouped; asked: which Pins to look at; same: nets that keep their length, beside those that a look at the board tells. Returns a Led"""
    api, parts = board.api, board.parts()
    progress.at('looking for tracks between pads')
    held = {i.value for g in api.get_groups() for i in g.proto.items} | {i.value for x in api.get_items(KiCadObjectType.KOT_PCB_GENERATOR) for i in getattr(x.proto, 'members', ())}
    lines = Exits(Room(api, [p.item for p in parts]), [t for t in tracks if not isinstance(t, (Via, ArcTrack)) and not t.locked and t.id.value not in held and t.length()])
    pins = pins_of(lines.room.near(ALL), parts)
    lines.arrange(pins)
    near = [x for x in {id(x): x for xs in pins.values() for x in xs}.values() if x.gaps and asked(x)]

    def count():
        out = collections.Counter()
        for line in lines.all():
            for pin in line.pins:
                if pin and pin.gaps and asked(pin):
                    out[pin.name] = max(out[pin.name], pin.beside(line.at, line.widths))
        return +out
    fixed = {x.name for x in near for t in lines.still.get(x.net, ()) if isinstance(t.item, (Track, ArcTrack)) and x.layer in t.layers and any(map(x.has, t.core)) and x.beside(t.core, [2 * t.r])}
    led = Led(lines, count(), near, fixed, asked)
    if not led.first:
        return led

    every = {n.name: n for n in api.get_nets() if n.name}
    of_class = api.get_netclass_for_nets(list(every.values()))
    classes = {n: set(x.constituents or x.name.split(',')) - {'Default'} or {'Default'} for n, x in of_class.items()}
    on_pads = [(p.net, part.ref, p.at) for part in parts for p in part.pads if p.net]
    kept = left_out(api, set(every), every, on_pads, classes, {})[0]
    pairs = {n for why, x in kept.items() if 'pair' in why for n in x}
    long_as = {n for why, x in kept.items() if 'length' in why or 'meanders' in why for n in x} | set(same)
    partner = {n: o for n in pairs if (o := other_of_pair(n, every))} | {x: y for p, n, _ in like_pairs(on_pads) for x, y in ((p, n), (n, p))}
    todo = sorted(((line, e) for line in lines.all() for e in (0, 1) if (p := line.pins[e]) and p.gaps and asked(p) and p.beside(line.at, line.widths)), key=lambda x: (x[0].pins[x[1]].at, x[1]))
    long = lambda net: sum(length(x.at) for x in lines.all() if x.net == net)
    was_long = {n: long(n) for n in long_as & {line.net for line, _ in todo}}
    progress.at('leading tracks over the ends of their pads')
    for k in range(ROUNDS):
        done = 0
        for line, e in todo[::-1] if k % 2 else todo:
            if line.pins[e].beside(line.at, line.widths):
                done += lines.mend_pair(line, e, partner.get(line.net), todo) if line.net in pairs else \
                    lines.mend(line, e, max(0, SAME - abs(long(line.net) - was_long[line.net])) if line.net in long_as else math.inf)
        if not done:
            break
    if not (anew := [s for s in lines.strands if s.changed]):
        return led

    # KiCad has the last word
    one, was_open, led.errors_before = {t.id.value: s for s in lines.strands for t in s.items}, collections.Counter(e.net.name for e in ratsnest(api)), judged(board)

    def keyed(markers):
        """{what is wrong with what: its markers}, all tracks of a strand taken for one"""
        found = collections.defaultdict(list)
        for (kind, severity, ids, *_), ms in markers.items():
            found[kind, severity, tuple(sorted({one[i].items[0].id.value if i in one else i for i in ids}))] += ms
        return found
    known = keyed(led.errors_before)
    for k in range(CHECKS + 1):
        progress.at('laying them on the copy')
        there, t0 = copper(api), time.time()
        now = {s: made(s) for s in anew}
        back = {x.id.value: x for stay, other, _ in now.values() for x in (*stay, *other)}
        ours = {i for s in anew for i in (*s.made, *(t.id.value for t in s.items))}
        if gone := [there[i] for i in ours - back.keys() if i in there]:
            api.remove_items(gone)
        if update := [x for i, x in back.items() if i in there]:
            api.update_items(update)
        if lost := [x for i, x in back.items() if i not in there]:
            api.create_items(lost)
        fresh = [(s, x) for s in anew for x in now[s][2]]
        for s in anew:
            s.made = []
        for (s, _), x in zip(fresh, api.create_items([x for _, x in fresh]) if fresh else ()):
            s.made.append(x.id.value)
            one[x.id.value] = s
        refill(api)
        led.seconds = led.seconds or time.time() - t0
        led.errors, edges = judged(board), ratsnest(api)
        still = collections.Counter(e.net.name for e in edges)
        led.fresh = [m for key, ms in keyed(led.errors).items() if len(ms) > len(known[key]) for m in ms]
        torn = [e for e in edges if still[e.net.name] > was_open[e.net.name]]
        if not led.fresh and not torn or k == CHECKS:
            break
        changed, blamed = [s for s in lines.strands if s.changed], {}
        far = lambda s, at: min((distance(at, *x) for line in s.lines for x in zip(line.at, line.at[1:])), default=math.inf)
        for m in led.fresh:
            at = m.position.x_nm / MM, m.position.y_nm / MM
            own = {one[i.value] for i in m.items if i.value in one and one[i.value].changed} or nearest({s: far(s, at) for s in changed}, min(k, 2))
            blamed.update(dict.fromkeys(own, 'the rule check'))
        for e in torn:
            ends = [(x.position.x_nm / MM, x.position.y_nm / MM) for x in (e.start, e.end)]
            blamed.update(dict.fromkeys(nearest({s: min(far(s, p) for p in ends) for s in changed}, k), f'an open line of {short(e.net.name)}'))
        anew = {}
        for s, why in blamed.items():
            for x in lines.home(s) if s.changed else ():
                led.went_back.setdefault(x, why)
                anew[x] = None
        if not anew:
            break
    led.now = count()
    return led
