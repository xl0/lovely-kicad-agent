"""`kc widen`: tracks slide apart where there is room, then get wider as far as the rules allow. Runs on the copy, as `route.lay_open` does.

A piece of track between two bends slides parallel to itself, its two neighbours in the line get longer or shorter with it: all angles and all that joins
at pads, vias and junctions stay. After some rounds of that each track gets wider step by step, all of them one step before any gets the next, so that
neighbours share the room; where it is narrow only the narrow place stays as it was. KiCad's rule check has the last word: what it finds goes back."""
import collections
import copy
import functools
import math
import re
import time

from kipy.board_types import ArcTrack, Pad, Track, Via
from kipy.geometry import Vector2
from kipy.proto.board import board_rules_pb2, board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.common.types.base_types_pb2 import RuleSeverity
from kipy.proto.common.types.enums_pb2 import KiCadObjectType

from . import progress
from .boardio import MM, TRACK, VIA, ZONE, distance, flat, inside, ratsnest, refill
from .facts import names as some, short, violations
from .pairs import like_pairs
from .room import Area, Room, Thing, line_of, partner, radius, sides, spanned
from .route import area, copper, judged, matching, number_of, other_of_pair, pairs_in, picture, plan as planned, wrong_in
from .session import Problem

LADDER = 0.1, 0.12, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0  # mm: the widths that are tried
TIMES = 2  # the widest without a wish: so many times what the net class says, or what the track has
SLIDES, STEP = 6, 0.5  # rounds of sliding; mm that a piece goes in one of them at most
WISH = 0.25  # mm on each side at most that a piece asks its neighbours for
FARTHER = 0.1  # mm that a piece likes to have to its neighbours beyond what both need to get their widest
LEAST = 0.01  # mm: a shorter slide is not worth it
FLAT = 0.35  # sine of the smallest angle at a bend whose pieces slide: at a flatter one the neighbour would get much longer
KEEP = 0.1  # mm of a piece that must be left when its neighbour slides
PIECE, STOUT, MARGIN = 1.0, 3, 0.05  # a wider part of a track is at least so many mm long, and so many times its width; it ends so many mm before the narrow place
SLACK = 0.002  # mm on top of what the rules ask: KiCad takes round outlines as polygons
CELL = 1.0  # mm
TURNS, APART = 4, 3.0  # a line that turns back so often, its strokes no more than so many mm apart, is a meander
CLOSE = 0.1  # mm more than the rules ask: how much is nearer to its neighbour than that is told
BORDER = 0.1  # mm: so much farther from a track than its clearance the edge of a fill is still taken to be there because of it
CHECKS = 8  # rounds of rule checks at most
NEAR = 0.5  # mm: so near to what is wrong a changed track is taken for the cause at first, then twice as far each time
FEW, LESS = 8, 0.02  # widths told; what a net's fills may lose, as a part of them, without a word
IMPEDANCE = re.compile(r'\d\s*(ohms?|r|Ω)(?![a-z])|imped|z_?(se|diff|0)|diff', re.I)  # names of net classes
ANTENNA = re.compile(r'(^|[_\W])(ant|antenna|rf|rf_?(in|out|io))\d*([_\W]|$)', re.I)  # names of nets


# ---- plain numbers

def apart(ax, ay, bx, by, cx, cy, dx, dy):
    """The distance of two lines"""
    ux, uy, vx, vy = bx - ax, by - ay, dx - cx, dy - cy
    n = ux * vy - uy * vx
    if n:
        s, t = ((cx - ax) * vy - (cy - ay) * vx) / n, ((cx - ax) * uy - (cy - ay) * ux) / n
        if 0 <= s <= 1 and 0 <= t <= 1:
            return 0.0
    u, v, best = ux * ux + uy * uy, vx * vx + vy * vy, math.inf
    for px, py in ((cx, cy), (dx, dy)):
        k = ((px - ax) * ux + (py - ay) * uy) / u if u else 0
        k = 0 if k < 0 else 1 if k > 1 else k
        best = min(best, (px - ax - k * ux) ** 2 + (py - ay - k * uy) ** 2)
    for px, py in ((ax, ay), (bx, by)):
        k = ((px - cx) * vx + (py - cy) * vy) / v if v else 0
        k = 0 if k < 0 else 1 if k > 1 else k
        best = min(best, (px - cx - k * vx) ** 2 + (py - cy - k * vy) ** 2)
    return math.sqrt(best)


def shadow(x1, y1, x2, y2, far):
    """(from, to) along the x axis: what is nearer than `far` to this line. None if nothing is"""
    if y1 >= far and y2 >= far or y1 <= -far and y2 <= -far:
        return None
    found = []
    for x, y in ((x1, y1), (x2, y2)):
        if abs(y) < far:
            h = math.sqrt(far * far - y * y)
            found += (x - h, x + h)
    long = math.hypot(x2 - x1, y2 - y1)
    if long and (ey := (y2 - y1) / long):
        ex = (x2 - x1) / long
        for side in (far, -far):
            s = x1 - (y1 * ex + side) / ey
            if 0 <= (s - x1) * ex - y1 * ey <= long:
                found.append(s)
    return (min(found), max(found)) if found else None


def cells(ax, ay, bx, by, r):
    """The cells within r of a line, and some more"""
    n = max(1, math.ceil(max(abs(bx - ax), abs(by - ay)) / CELL))
    out = set()
    for k in range(n if ax != bx and ay != by else 1):
        x1, y1, x2, y2 = (ax + (bx - ax) * k / n, ay + (by - ay) * k / n, ax + (bx - ax) * (k + 1) / n, ay + (by - ay) * (k + 1) / n) if ax != bx and ay != by else (ax, ay, bx, by)
        for i in range(math.floor((min(x1, x2) - r) / CELL), math.floor((max(x1, x2) + r) / CELL) + 1):
            for j in range(math.floor((min(y1, y2) - r) / CELL), math.floor((max(y1, y2) + r) / CELL) + 1):
                out.add((i, j))
    return out


def meanders(line):
    """Whether a line of straight pieces, [(from, to)], turns back and forth"""
    strokes = [(p, q) for p, q in line if math.dist(p, q) > 0.2]
    back = 0
    for k, (p, q) in enumerate(strokes):
        for (r, s) in strokes[k + 1:k + 4]:
            a, b = (q[0] - p[0], q[1] - p[1]), (s[0] - r[0], s[1] - r[1])
            if a[0] * b[0] + a[1] * b[1] < -0.95 * math.hypot(*a) * math.hypot(*b) and distance(r, p, q) < APART:
                back += 1
                break
    return back >= TURNS


# ---- what lies on the board

class Lying:
    """What keeps others off and does not move. sides: [(x1, y1, x2, y2, r)]; narrow: of a pad its narrow side, mm"""
    __slots__ = 'net', 'key', 'sides', 'narrow'
    room = 0

    def __init__(self, net, key, sides_, narrow=None):
        self.net, self.key, self.sides, self.narrow = net, key, sides_, narrow


class Piece:
    """A straight track, of one item of KiCad's or of several in a row. a, b: its ends; `was`: as it lay; at: [bend or None] at both ends; steps: widths to
    try, wider than it was; parts: [(from, to, width)] along it; line: number of the line that slides together; made: ids of the tracks on the copy that it got beside its items"""
    __slots__ = 'items', 'net', 'layer', 'a', 'b', 'was', 'width', 'at', 'steps', 'parts', 'line', 'made', 'key', 'thing', 'sides', 'cells', 'places'
    narrow = None

    def __init__(self, items, a, b):
        t = items[0]
        self.items, self.net, self.layer, self.a, self.b, self.was, self.width = items, t.net.name, t.layer, a, b, (a, b), t.width / MM
        self.at, self.steps, self.line, self.made, self.cells = [None, None], [], None, (), ()
        self.straight()

    def straight(self):
        """All of it as wide as it was"""
        self.parts = [(0.0, math.dist(self.a, self.b), self.width)]
        self.lie()

    def lie(self):
        (ax, ay), (bx, by) = self.a, self.b
        long = math.dist(self.a, self.b)
        ux, uy = (bx - ax) / long, (by - ay) / long
        self.sides = [(ax + ux * s, ay + uy * s, ax + ux * t, ay + uy * t, w / 2) for s, t, w in self.parts]

    @property
    def room(self):
        """What it would like on each side to get wider"""
        return min((self.steps[-1] - self.width) / 2, WISH) if self.steps else 0

    @property
    def changed(self):
        return (self.a, self.b) != self.was or len(self.parts) > 1 or self.parts[0][2] != self.width

    def across(self):
        long = math.dist(self.a, self.b)
        return long, (self.b[0] - self.a[0]) / long, (self.b[1] - self.a[1]) / long


class Lines:
    """The pieces that may change, among all that lies on the board"""

    def __init__(self, room, tracks, farther=0):
        """tracks: KiCad's, those that may change; farther: mm to keep beyond the rules"""
        self.room, self.farther, self.grid, self.keys, self.asking, self.gaps, self.pins = room, farther, collections.defaultdict(set), {}, [], {}, {}
        ours, things = {t.id.value: t for t in tracks}, room.near((-math.inf, -math.inf, math.inf, math.inf))
        rule = {}
        self.reach = room.rules.farthest() + max(farther, CLOSE) + SLACK
        still = collections.defaultdict(list)  # by net: what a track can be joined to that is not ours: [(layers, core, r)]
        for t in things:
            if t.item.id.value in ours and not isinstance(t.item, Pad):
                rule[t.item.id.value] = t.rule
                continue
            if t.net and not t.hole:
                still[t.net].append(t)
            key, on = self.key_of(t), [x for x in t.layers if x in room.copper]
            pad = t.item.padstack.proto.copper_layers[0].size if isinstance(t.item, Pad) else None
            lying = Lying(t.net, key, [(*p, *q, t.r) for p, q in sides(t.core)], min(pad.x_nm, pad.y_nm) / MM if pad else None)
            where = set().union(*(cells(*s[:4], t.r) for s in lying.sides))
            for layer in on:
                for c in where:
                    self.grid[layer, c].add(lying)
        self.pieces = self._pieces(ours, still)
        self.lines = collections.defaultdict(list)
        for p in self.pieces:
            self.lines[p.line].append(p)
            p.thing = Thing(p.items[0], '', rule[p.items[0].id.value], p.net, [p.layer], [p.a, p.b], p.width / 2)
            self.put(p, keyed=True)

    def _pieces(self, ours, still):
        """Tracks in a row become one piece; what may not slide has no bend at its ends"""
        at = lambda v: (v.x, v.y)
        ends = collections.defaultdict(list)
        for t in ours.values():
            for v in (t.start, t.end):
                ends[t.net.name, t.layer, *at(v)].append(t)
        stops = set()  # ends where something else joins, or in the middle of another track
        near = collections.defaultdict(list)
        for t in ours.values():
            a, b = line_of(t)
            for c in cells(*a, *b, radius(t)):
                near[t.net.name, t.layer, c].append(t)
        stiff = set()  # tracks that something joins between their ends
        others = collections.defaultdict(list)
        for net, things in still.items():
            for t in things:
                for p, q in sides(t.core):
                    for c in cells(*p, *q, t.r):
                        for layer in t.layers:
                            others[net, layer, c].append(t)
        for place, there in ends.items():
            net, layer, x, y = place
            p = x / MM, y / MM
            c = math.floor(p[0] / CELL), math.floor(p[1] / CELL)
            if len(there) != 2 or there[0] is there[1]:
                stops.add(place)
            for t in near[net, layer, c]:
                if t not in there and distance(p, *line_of(t)) < radius(t):
                    stiff.add(t.id.value)
                    stops.add(place)
            if place not in stops and any(min(distance(p, *s) for s in sides(t.core)) < t.r + 1e-6 or len(t.core) > 2 and inside(t.core, p) for t in others[net, layer, c]):
                stops.add(place)
        for t in ours.values():
            a, b = line_of(t)
            for o in {id(o): o for c in cells(*a, *b, 0) for o in others[t.net.name, t.layer, c]}.values():
                if min(apart(*a, *b, *p, *q) for p, q in sides(o.core)) < o.r + radius(t) and not any(
                        min(distance(p, *s) for s in sides(o.core)) < o.r + 1e-6 or len(o.core) > 2 and inside(o.core, p) for p in (a, b)):
                    stiff.add(t.id.value)  # a pad or via in the middle of it
        for i in stiff:
            for v in (ours[i].start, ours[i].end):
                stops.add((ours[i].net.name, ours[i].layer, *at(v)))

        out, used, of = [], set(), collections.defaultdict(list)
        for i, t in ours.items():
            if i in used:
                continue
            used.add(i)
            items, tips = [t], [at(t.start), at(t.end)]
            for k in (1, 0):  # on, then back
                while (place := (t.net.name, t.layer, *tips[k])) not in stops:
                    more = next(x for x in ends[place] if x is not (items[-1] if k else items[0]))
                    far = at(more.end) if at(more.start) == tips[k] else at(more.start)
                    ux, uy, vx, vy = tips[k][0] - tips[1 - k][0], tips[k][1] - tips[1 - k][1], far[0] - tips[k][0], far[1] - tips[k][1]
                    if more.id.value in used or more.width != t.width or ux * vx + uy * vy <= 0 or abs(ux * vy - uy * vx) > 1e-9 * math.hypot(ux, uy) * math.hypot(vx, vy):
                        break
                    used.add(more.id.value)
                    items.insert(len(items) * k, more)
                    tips[k] = far
            p = Piece(items, *((x / MM, y / MM) for x, y in tips))
            out.append(p)
            for k in (0, 1):
                of[t.net.name, t.layer, *tips[k]].append((p, k))
        for place, two in of.items():
            if place not in stops and len(two) == 2 and two[0][0] is not two[1][0]:
                (p, k), (q, m) = two
                p.at[k], q.at[m] = (q, m), (p, k)
        for n, p in enumerate(out):
            waiting = [p] if p.line is None else []
            while waiting:
                q = waiting.pop()
                if q.line is None:
                    q.line = n
                    waiting += [x[0] for x in q.at if x]
        return out

    def key_of(self, thing):
        """Things of one key ask the same of a track"""
        if thing.places is None:
            thing.places = self.room.places(thing.core, thing.r) if self.room.rules.regions and isinstance(thing.rule, tuple) and thing.rule[0] in (TRACK, VIA) else (None,)
        what = (frozenset(thing.rule) if isinstance(thing.rule, set) else thing.rule, thing.hole, max(self.room.bare(thing), 0) if isinstance(thing.item, Pad) and not thing.hole else 0,
                thing.net if thing.net and partner(thing.net) else None, thing.places)
        if what not in self.keys:
            self.keys[what] = len(self.asking)
            self.asking.append(thing)
        return self.keys[what]

    def put(self, p, keyed=False):
        """Where it lies now"""
        for c in p.cells:
            self.grid[p.layer, c].discard(p)
        if keyed or self.room.rules.regions:
            p.places = self.room.places([p.a, p.b], p.width / 2, 0.1) if self.room.rules.regions else (None,)
            p.thing.places = p.places
            p.key = self.key_of(p.thing), p.net if partner(p.net) else None, p.layer
        p.cells = cells(*p.a, *p.b, max(s[4] for s in p.sides))
        for c in p.cells:
            self.grid[p.layer, c].add(p)

    def gap(self, p, other):
        """What has to be free between a piece and something of another net, or of none; None if nothing has to"""
        key = p.key, other.key if isinstance(other, Lying) else other.key[0]
        if key not in self.gaps:
            self.gaps[key] = self._gap(p, self.asking[key[1]])
        return self.gaps[key]

    def _gap(self, p, thing):
        if thing.rule is None:  # bare of solder mask
            return SLACK
        like = Thing(thing.item, '', thing.rule, thing.net if partner(thing.net or '') else ' ', [p.layer], thing.core, thing.r, thing.hole)  # one stands for all of its key
        like.places = thing.places
        asked = [x for _, x, _ in self.room.needs(Probe(p.net, p.layer), like, p.places, ties=False)]  # what touches a net tie already is no nearer to it than now
        bare = self.room.bare(thing) if isinstance(thing.item, Pad) and not thing.hole else 0
        return max(*asked, bare) + SLACK if asked else None

    def near(self, layer, a, b, r):
        found = set()
        for c in cells(*a, *b, r):
            if there := self.grid.get((layer, c)):
                found |= there
        return found

    # ---- sliding

    def slide(self):
        """One round. Returns how many pieces went elsewhere"""
        count, waiting = 0, set()
        for p in self.pieces if self.fresh is None else [p for p in self.pieces if p in self.fresh]:
            if p.at[0] and p.at[1] and (moved := self._slide(p)):
                count += 1
                waiting.update(moved)
        self.fresh = waiting
        return count

    fresh = None  # pieces near which something has moved in the last round; None: all

    def _slide(self, p):
        long, ux, uy = p.across()
        nx, ny = -uy, ux
        (left, lend), (right, rend) = p.at
        if left is right:
            return ()
        lo, hi, slope = -STEP, STEP, []
        for q, end in p.at:
            here, there = (q.a, q.b) if end == 0 else (q.b, q.a)
            size = math.dist(here, there)
            vx, vy = (there[0] - here[0]) / size, (there[1] - here[1]) / size
            vn = vx * nx + vy * ny
            if abs(vn) < FLAT:
                return ()
            most = max(0, size - KEEP) * vn  # then too little is left of the neighbour
            lo, hi = (max(lo, most), hi) if vn < 0 else (lo, min(hi, most))
            slope.append((vx / vn, vy / vn))
        grows = (slope[1][0] - slope[0][0]) * ux + (slope[1][1] - slope[0][1]) * uy  # so much longer it gets for each mm
        if grows > 1e-9:
            lo = max(lo, -max(0, long - KEEP) / grows)
        elif grows < -1e-9:
            hi = min(hi, max(0, long - KEEP) / -grows)
        soft_lo, soft_hi, r = -math.inf, math.inf, p.width / 2
        ax, ay = p.a
        found = self.near(p.layer, p.a, p.b, r + self.reach + p.room + WISH + max(FARTHER, self.farther) + STEP)
        for o in found:
            if o is p or o is left or o is right:
                continue
            if o.net == p.net:
                need, want = 0, 0
            elif (need := self.gap(p, o)) is None:
                continue
            else:
                want = p.room + o.room + max(FARTHER, self.farther)
            for x1, y1, x2, y2, other in o.sides:
                far = r + need + other
                px, py, qx, qy = x1 - ax, y1 - ay, x2 - ax, y2 - ay
                px, py, qx, qy = px * ux + py * uy, px * nx + py * ny, qx * ux + qy * uy, qx * nx + qy * ny
                if px <= -far and qx <= -far or px >= long + far and qx >= long + far or min(abs(py), abs(qy)) > far + want + STEP and py * qy > 0:
                    continue
                places = [(px, py), (qx, qy)]
                if dx := qx - px:  # and where it passes the ends
                    places += [(px + dx * k, py + (qy - py) * k) for x in (-far, -far / 2, 0, long, long + far / 2, long + far) if 0 < (k := (x - px) / dx) < 1]
                for x, y in places:
                    over = -x if x < 0 else x - long if x > long else 0
                    if over < far:
                        h = math.sqrt(far * far - over * over)
                        if y > 0:
                            hi, soft_hi = min(hi, y - h), min(soft_hi, y - h - want)
                        else:
                            lo, soft_lo = max(lo, y + h), max(soft_lo, y + h + want)
        lo, hi = min(lo, 0), max(hi, 0)
        t = min(max(0, soft_lo), soft_hi) if soft_lo <= soft_hi else (soft_lo + soft_hi) / 2
        t = min(max(t, lo), hi)
        upright = all(min(abs(x), abs(y), abs(abs(x) - abs(y))) < 1e-9 for x, y in ((ux, uy), *slope))
        for part in (1, 0.5, 0.25):
            to = t * part
            if abs(to) < LEAST:
                return ()
            if upright and abs(ux) > 1e-9 and abs(uy) > 1e-9:  # 45 degrees: whole micrometres along both axes
                to = round(to * math.sqrt(2), 3) / math.sqrt(2)
            step = lambda at, s: tuple(v + round(to * k, 3 if upright else 6) for v, k in zip(at, s))
            a, b = step(p.a, slope[0]), step(p.b, slope[1])
            new = {p: (a, b), left: (a, left.b) if lend == 0 else (left.a, a), right: (b, right.b) if rend == 0 else (right.a, b)}
            if all(self.fits(q, *line, new) for q, line in new.items()):
                for q, (q.a, q.b) in new.items():
                    q.straight()
                    self.put(q)
                return {*(x for x in found if isinstance(x, Piece)), *new}
        return ()

    def fits(self, p, a, b, but):
        """Whether a piece can lie there, or is no nearer to anything than now"""
        r = p.width / 2
        for o in self.near(p.layer, a, b, r + self.reach):
            if o in but:
                continue
            need = 0 if o.net == p.net else self.gap(p, o)
            if need is not None:
                for x1, y1, x2, y2, other in o.sides:
                    d = apart(*a, *b, x1, y1, x2, y2)
                    if d < r + need + other - 1e-6 and d < apart(*p.a, *p.b, x1, y1, x2, y2) - 1e-9:
                        return False
        return True

    # ---- getting wider

    def widen(self, width):
        """Every piece that has this width among its steps gets it where it can"""
        for p in self.pieces:
            if width in p.steps and any(w < width for *_, w in p.parts):
                long, free = math.dist(p.a, p.b), self.free(p, width)
                in_pads = self.in_pads(p)
                beyond = lambda s, t: t - s - sum(max(0, min(t, y) - max(s, x)) for x, y in in_pads)  # what is wide in a pad only leads nowhere
                free = [(s, t) for s, t in free if beyond(s, t) >= max(PIECE, STOUT * width) or t - s >= long and beyond(s, t) > KEEP * bool(in_pads)]
                if not free:
                    p.steps = [w for w in p.steps if w < width]  # what is too wide now is so for good
                    continue
                marks = sorted({x for part in (*p.parts, *free) for x in part[:2]})
                parts = []
                for s, t in zip(marks, marks[1:]):
                    m = (s + t) / 2
                    w = max(next(w for x, y, w in p.parts if x <= m <= y), width if any(x <= m <= y for x, y in free) else 0)
                    if parts and parts[-1][2] == w:
                        s = parts.pop()[0]
                    parts.append((s, t, w))
                p.parts = parts
                p.lie()
                self.put(p)

    def crowded(self, near):
        """mm of the pieces that lie nearer to others than the rules ask and so much more"""
        return sum(t - s - sum(max(0, min(t, y) - max(s, x)) for x, y in self.free(p, w, near)) for p in self.pieces for s, t, w in p.parts)

    def free(self, p, width, more=0):
        """[(from, to)] along a piece where it can be so wide. more: mm on top of what the rules ask, and its own pads do not matter"""
        (ax, ay), (long, ux, uy), r, bad = p.a, p.across(), width / 2, []
        for o in self.near(p.layer, p.a, p.b, r + self.reach):
            if o is p:
                continue
            if o.net == p.net:  # not wider than its own pad where that is bare of solder mask
                if more or o.narrow is None or width <= o.narrow:
                    continue
                need = 2 * MARGIN
            elif (need := self.gap(p, o)) is None:
                continue
            else:
                need += more or self.farther
            for x1, y1, x2, y2, other in o.sides:
                x1, y1, x2, y2 = x1 - ax, y1 - ay, x2 - ax, y2 - ay
                s = shadow(x1 * ux + y1 * uy, y1 * ux - x1 * uy, x2 * ux + y2 * uy, y2 * ux - x2 * uy, r + need + other)
                if s and s[1] > 0 and s[0] < long:
                    bad.append((s[0] - MARGIN, s[1] + MARGIN))
        for pin in () if more else self.pins_near(p, r):  # nor into the gap to the pad beside its own
            for gap in pin.gaps:
                found = [s for q, u in sides(gap) if (s := shadow(*((x[0] - ax) * dx + (x[1] - ay) * dy for x in (q, u) for dx, dy in ((ux, uy), (-uy, ux))), r))]
                if found and max(t for _, t in found) > 0 and min(s for s, _ in found) < long:
                    bad.append((min(s for s, _ in found) - MARGIN, max(t for _, t in found) + MARGIN))
        out, at = [], 0
        for s, t in sorted(bad):
            if s > at:
                out.append((at, s))
            at = max(at, t)
        return out + [(at, long)] * (at < long)

    def pins_near(self, p, r):
        return {id(x): x for c in cells(*p.a, *p.b, r + CELL) for x in self.pins.get((p.net, p.layer, c), ())}.values()

    def in_pads(self, p):
        """[(from, to)] of a piece in pads of its net"""
        (ax, ay), (long, ux, uy), out = p.a, p.across(), []
        for o in self.near(p.layer, p.a, p.b, 0):
            if o.net == p.net and o.narrow is not None:
                found = [s for x1, y1, x2, y2, r in o.sides if (s := shadow(*((x - ax) * dx + (y - ay) * dy for x, y in ((x1, y1), (x2, y2)) for dx, dy in ((ux, uy), (-uy, ux))), max(r, 1e-3)))]
                if found:
                    out.append((min(s for s, _ in found), max(t for _, t in found)))
        return out

    # ---- taking back

    def back(self, p, all_of_it):
        """One piece as wide as it was; or its line where it was too, and whoever has taken that room gives way likewise. Returns the pieces changed"""
        out = {p}
        p.straight()
        self.put(p)
        waiting = self._home(p.line) if all_of_it else []

        def close(q, o):
            need = 0 if o.net == q.net else self.gap(q, o)
            return need is not None and any(apart(*q.a, *q.b, *s[:4]) < q.width / 2 + need + s[4] - 1e-6 for s in o.sides)
        while waiting:
            q = waiting.pop()
            out.add(q)
            for o in self.near(q.layer, q.a, q.b, q.width / 2 + self.reach):
                if isinstance(o, Piece) and o.line != q.line and o.changed and close(q, o):
                    o.straight()
                    self.put(o)
                    out.add(o)
                    if o.changed and close(q, o):
                        waiting += self._home(o.line)
        return out

    def _home(self, line):
        """All pieces of a line where they were"""
        for p in self.lines[line]:
            p.a, p.b = p.was
            p.straight()
            self.put(p)
        return list(self.lines[line])


class Probe:
    """A track without a width, for `Room.needs`"""
    kind, r, drill = TRACK, 0, None

    def __init__(self, net, layer):
        self.net, self.layers = net, frozenset([layer])


# ---- who stays as it is

def in_lines(tracks):
    """[(track, from, to)] of each line of tracks between two places where it ends or others join"""
    ends = collections.defaultdict(list)
    for t in tracks:
        for v in (t.start, t.end):
            ends[t.layer, v.x, v.y].append(t)
    used = set()
    for t in tracks:
        if t.id.value in used:
            continue
        used.add(t.id.value)
        out = [(t, t.start, t.end)]
        for on in (True, False):
            while len(there := ends[t.layer, (v := out[-1][2] if on else out[0][1]).x, v.y]) == 2:
                more = there[there[0] is (out[-1] if on else out[0])[0]]
                if more.id.value in used:
                    break
                used.add(more.id.value)
                far = more.end if (more.start.x, more.start.y) == (v.x, v.y) else more.start
                out = [*out, (more, v, far)] if on else [(more, far, v), *out]
        yield [((p.x / MM, p.y / MM), (q.x / MM, q.y / MM)) for _, p, q in out]


def of_length_rules(api, classes, every):
    """({net: rule} of the custom rules for lengths and skew, names of those whose condition says nothing about nets that is understood here)"""
    found, unknown = {}, []
    kinds = {getattr(board_rules_pb2, f'CRCT_{x}') for x in ('LENGTH', 'SKEW', 'NET_CHAIN_LENGTH')}
    for rule in api.get_custom_design_rules().rules:
        if not any(x.type in kinds for x in rule.constraints):
            continue
        words = re.findall(r"""'([^']*)'|"([^"]*)\"""", rule.condition)
        words = [re.compile(re.escape(x or y).replace(r'\*', '.*').replace(r'\?', '.'), re.I) for x, y in words]
        nets = {n for n in every if any(w.fullmatch(x) for w in words for x in classes.get(n, ()))} or {n for n in every if any(w.fullmatch(x) for w in words for x in (n, n.split('/')[-1]))}
        found.update(dict.fromkeys(nets, rule.name))
        if not nets:
            unknown.append(rule.name)
    return found, unknown


def left_out(api, asked, every, pads, classes, profiles):
    """({why: nets of those asked for that stay as they are, as their width or length is what they are made for}, names of rules for lengths of unknown nets)"""
    out, of, unknown = collections.defaultdict(set), collections.defaultdict(list), []
    for t in api.get_tracks():
        of[t.net.name].append(t)
    patterns = {i.value for x in api.get_items(KiCadObjectType.KOT_PCB_GENERATOR) for i in getattr(x.proto, 'members', ())}
    alike = lambda n: re.sub(r'\d+', '#', n)  # D0 to D7: where one has meanders the others are as long
    wavy = {alike(n) if not n.startswith('Net-(') else n for n, ts in of.items() if any(t.id.value in patterns for t in ts) or any(map(meanders, in_lines(ts)))}
    ruled, unknown = of_length_rules(api, classes, every)
    looks = {n for x, y, _ in like_pairs(pads) for n in (x, y)}
    for n in sorted(asked):
        controlled = next((x for x in sorted(classes.get(n, ())) if IMPEDANCE.search(x) or profiles.get(n)), None)
        why = 'differential pairs' if other_of_pair(n, every) else 'look like a pair' if n in looks else f'of class {controlled}, for an impedance' if controlled else \
            f'of one length, by rule {ruled[n]}' if n in ruled else 'with meanders, or numbered like a net that has them' if alike(n) in wavy or n in wavy else 'an antenna\'s, by the name' if ANTENNA.search(n) else None
        if why and of[n]:
            out[why].add(n)
    return out, unknown


def of_patterns(patterns, every, classes):
    """The nets these patterns mean: names of net classes, else as everywhere"""
    out = set()
    for p in patterns:
        out |= {n for n in every if p in classes.get(n, ())} or matching([p], every)
    return out


# ---- the work

def plan(s, a):
    a.which, a.nets, a.may_move = a.nets, (), ()  # `route.plan` takes no net classes
    return planned(s, a, widen)


def filled(zones):
    """{net: {layer: [the outline and the holes of each piece of fill]}}"""
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for z in zones:
        if z.proto.type == bt.ZT_COPPER and z.net and z.net.name:
            for layer, ps in z.filled_polygons.items():
                out[z.net.name][layer] += [[flat(p.proto.outline), *(flat(h) for h in p.proto.holes)] for p in ps]
    return out


def size(fill):
    """mm2 of all pieces of a net"""
    return sum(area(line) - sum(map(area, holes)) for pieces in fill.values() for line, *holes in pieces)


def nearest(far, k):
    """Those of {piece: mm} that are nearest, or no more than NEAR away; for each round more, k, twice as far"""
    reach = max(NEAR, min(far.values(), default=0) + 0.01) * 2 ** k
    return {p for p, mm in far.items() if mm < reach}


def middle(core):
    return tuple(sum(v) / len(core) for v in zip(*core))


def filled_round(at, pieces):
    """[(layer, number)] of the pieces that this place lies in"""
    return [(layer, n) for layer, there in pieces.items() for n, (line, *_) in enumerate(there) if inside(line, at)]


def joined(items, pieces):
    """What hangs together in a net: {id of an item, or (layer, number) of a piece of fill: a name for its part}. items: [(id, layers, core, r)]; pieces: by layer. A pad, via or track
    is joined to the piece that its middle or an end lies in: spokes reach the middle of a pad"""
    of = {}

    def find(x):
        while of.setdefault(x, x) != x:
            of[x] = x = of[of[x]]
        return x
    grid = collections.defaultdict(list)
    for item in items:
        i, layers, core, r = item
        near = {c for p, q in sides(core) for c in cells(*p, *q, r)}
        for other in {id(o): o for c in near for o in grid[c]}.values():
            j, on, theirs, reach = other
            if on & layers and (min(apart(*p, *q, *u, *v) for p, q in sides(core) for u, v in sides(theirs)) < r + reach or any(len(a) > 2 and inside(a, b[0]) for a, b in ((core, theirs), (theirs, core)))):
                of[find(i)] = find(j)
        for c in near:
            grid[c].append(item)
    for layer, there in pieces.items():
        outlines = [(area(line), n, Area(sides(line))) for n, (line, *_) in enumerate(there)]
        for i, layers, core, _ in items:
            for q in ((core[0], core[-1]) if len(core) < 3 else [middle(core)]) if layer in layers else ():
                if found := min(((mm2, n) for mm2, n, x in outlines if x.has(q)), default=None):
                    of[find(i)] = find((layer, found[1]))
    return {x: find(x) for x in list(of)}


def cut_off(edge, part, now):
    """{(layer, number)} of the pieces of fill in the smaller part of a net where this line of it came open. part: `joined`; now: the fills by layer"""
    count = collections.Counter(part.values())

    def of_end(x):
        if x.item.value in part:
            return part[x.item.value]
        at = x.position.x_nm / MM, x.position.y_nm / MM  # a zone: the piece whose edge is there
        near = min(((min(distance(at, *side) for side in sides(line)), layer, n) for layer in x.layers for n, (line, *_) in enumerate(now.get(layer, ()))), default=None)
        return near and part.get(near[1:])
    off = min(filter(None, map(of_end, (edge.start, edge.end))), key=count.__getitem__, default=None)
    return {(layer, n) for layer, there in now.items() for n in range(len(there)) if off and part.get((layer, n)) == off}


def cutters(lines, net, off, was, now):
    """The changed pieces that cut these pieces of a net's fill off from the rest. off: {(layer, number)}; was, now: the fills by layer. The cut is beside a track that has along the
    same side fill of `off` and other fill that were one piece: that track did it, or if it is as it was, those across the gap; or it took several tracks of a line"""
    out, across, along = set(), set(), set()
    for layer, pieces in now.items():
        ours = [(layer, n) in off for n in range(len(pieces))]
        if not any(ours) or all(ours):
            continue
        before = [Area([side for line in lines_ for side in sides(line)]) for lines_ in was.get(layer, ())]
        parent = [next((n for n, _ in collections.Counter(n for q in line[::max(1, len(line) // 20)] for n, x in enumerate(before) if x.has(q)).most_common(1)), None) for line, *_ in pieces]
        grid = collections.defaultdict(list)
        for n, lines_ in enumerate(pieces):
            if any(parent[n] is not None and parent[n] == parent[m] and ours[n] != ours[m] for m in range(len(pieces))):
                for a, b in (side for line in lines_ for side in sides(line)):
                    for c in cells(*a, *b, 0):
                        grid[c].append((n, *a, *b))
        by_line, rules = collections.defaultdict(set), lines.room.rules
        thick = max(z.min_thickness for z in lines.room.zones if z.net and z.net.name == net) / MM
        for p in lines.pieces if grid else ():
            if p.layer != layer or p.net == net:
                continue
            (long, ux, uy), (ax, ay) = p.across(), p.a
            clear = max(rules.row(TRACK, rules.group[p.net], (ZONE, rules.group[net], None), layer, x)[0] or 0 for x in p.places)
            r, beside = max(s[4] for s in p.sides) + max(clear, lines.own[net]) + BORDER, set()
            for n, x1, y1, x2, y2 in {x for c in cells(*p.a, *p.b, r) for x in grid.get(c, ())}:
                if apart(*p.a, *p.b, x1, y1, x2, y2) < r:
                    by_line[p.line].add((parent[n], ours[n]))
                    x1, y1, x2, y2 = x1 - ax, y1 - ay, x2 - ax, y2 - ay
                    at = [x1 * ux + y1 * uy, x2 * ux + y2 * uy]
                    if min(at) <= long and max(at) >= 0:  # beyond its ends a fill may come round from the other side
                        k = ((max(min(at), 0) + min(max(at), long)) / 2 - at[0]) / (at[1] - at[0]) if at[0] != at[1] else 0
                        beside.add((parent[n], (y1 + (y2 - y1) * k) * ux > (x1 + (x2 - x1) * k) * uy, ours[n]))
            if any((*x, not mine) in beside for *x, mine in beside):
                gap = 2 * r + thick
                (out if p.changed else across).update([p] if p.changed else [q for q in lines.near(layer, p.a, p.b, gap) if isinstance(q, Piece) and q.changed and q.net not in (net, p.net)
                                                                             and apart(*p.a, *p.b, *q.a, *q.b) < gap])
        along |= {p for line, found in by_line.items() if any((x, not mine) in found for x, mine in found) for p in lines.lines[line] if p.changed}
    return out or across or along


def made(p):
    """KiCad's tracks for a piece as it lies now. The ids of those it had stay as far as there are any, as KiCad changes a track much faster than it makes one"""
    if not p.changed:
        return p.items
    long, ux, uy = p.across()
    nm, out = lambda q: Vector2.from_xy(round(q[0] * MM), round(q[1] * MM)), []
    digits = 3 if min(abs(ux), abs(uy), abs(abs(ux) - abs(uy))) < 1e-9 else 6
    at = lambda s: p.a if s <= 0 else p.b if s >= long else (p.a[0] + round(ux * s, digits), p.a[1] + round(uy * s, digits))
    for k, (s, t, w) in enumerate(p.parts):
        x = Track(proto=p.items[min(k, len(p.items) - 1)].proto)
        if k >= len(p.items):
            x.proto.ClearField('id')
        x.start, x.end, x.width = nm(at(s)), nm(at(t)), round(w * MM)
        out.append(x)
    return out


def widen(c, a, d):
    """What `route.plan` does on the copy for `kc widen`"""
    board, api = c.pcb, c.pcb.api
    refill(api)
    every = {n.name: n for n in api.get_nets() if n.name}
    of_class = api.get_netclass_for_nets(list(every.values()))
    names_of = lambda x: set(x.constituents or x.name.split(','))  # of several classes KiCad makes one, `Effective for net: ...`
    classes = {n: names_of(x) - {'Default'} or {'Default'} for n, x in of_class.items()}
    asked = of_patterns(a.which, every, classes) if a.which else set(every)
    pads = [(p.net, part.ref, p.at) for part in board.parts() for p in part.pads if p.net]
    out, unknown = left_out(api, asked, every, pads, classes, {n: x.proto.board.tuning_profile for n, x in of_class.items()})
    also = of_patterns(a.also, every, classes) if a.also else set()
    if a.leave:
        out['named with --leave'] = asked & of_patterns(a.leave, every, classes)
    nets = asked - {n for why, x in out.items() for n in x if n not in also or why == 'named with --leave'}
    wished = {n: sorted(number_of(x, '--width') for x in v.split(',')) for pattern, v in pairs_in(a.width, '--width') for n in of_patterns([pattern], every, classes)}

    before, errors_before = copper(api), judged(board)
    if any(kind == board_rules_pb2.DRCET_INVALID_OUTLINE for kind, *_ in errors_before):
        raise Problem('the board outline is malformed: a plan on it would be checked against nothing. Mend it first, `kc drc` says where')
    open_before = ratsnest(api)
    was_open, places = collections.Counter(e.net.name for e in open_before), lambda e: frozenset((round(x.position.x_nm, -4), round(x.position.y_nm, -4)) for x in (e.start, e.end))
    lay_open = {(e.net.name, places(e)) for e in open_before}
    held = {i.value for g in api.get_groups() for i in g.proto.items}
    ours = [t for i, t in before.items() if t.net.name in nets and not isinstance(t, Via)]
    tracks = [t for t in ours if not isinstance(t, ArcTrack) and not t.locked and t.id.value not in held and t.length()]
    mm = lambda items: sum(t.length() for t in items) / MM
    told = []
    if arcs := [t for t in ours if isinstance(t, ArcTrack)]:
        told.append(f'left as they are, {mm(arcs):.0f} mm of arcs')
    if fixed := [t for t in ours if not isinstance(t, ArcTrack) and (t.locked or t.id.value in held)]:
        told.append(f'left as they are, locked or in a group: {mm(fixed):.0f} mm of {some(sorted({short(t.net.name) for t in fixed}), 8)}')
    for why, x in out.items():
        if left := sorted(n for n in x if n not in nets):
            told.append(f'left out, {why}: {some(map(short, left), 8)}')
    if unknown:
        told.append(f'rules for lengths that do not say here which nets they are for, only the rule check goes by them: {some(sorted(set(unknown)))}. --leave names such nets')
    if not tracks:
        return ['nothing to widen: no tracks of these nets may change', *told], None

    progress.at('reading what is there')
    if wrong := {i for (_, severity, ids, *_) in errors_before for i in ids if severity == RuleSeverity.RS_ERROR} & {t.id.value for t in tracks}:
        told.append(f'left as they are, {len(wrong)} track{'s' * (len(wrong) > 1)} that the rule check had something against before')
        tracks = [t for t in tracks if t.id.value not in wrong]
    from .exits import ALL, pins_of  # it needs this module
    lines = Lines(Room(api, [p.item for p in board.parts()]), tracks, a.apart)
    lines.pins = pins_of(lines.room.near(ALL), board.parts())
    rules, capped = lines.room.rules, set()
    general = min((u.value.max / MM for kind, u in rules.limits if kind == 'TRACK_WIDTH' and u.value.HasField('max')), default=math.inf)

    @functools.cache
    def steps(net, layer, places, width):
        """The widths to try for such a track, and what the rules allow at most"""
        sizes = [rules.size(rules.group[net], layer, x).track_width for x in places]
        most = min([general, *(x.max / MM for x in sizes if x.HasField('max'))])
        usual = max(width, sizes[0].opt / MM)
        tries = wished.get(net) or [w for w in {*LADDER, usual} if w <= TIMES * usual]
        return sorted(w for w in tries if width + 1e-6 < w <= min(most, a.max or math.inf) + 1e-6), most
    for p in lines.pieces:
        p.steps, most = steps(p.net, p.layer, p.places, p.width)
        if most < max(p.width, *wished.get(p.net, (0,))) + 1e-6 * (p.net not in wished):
            capped.add(f'{short(p.net)} ({most:g} mm)')
    if capped:
        told.append(f'a rule sets their greatest width: {some(sorted(capped), 8)}')

    progress.at('sliding tracks apart')
    crowd = [lines.crowded(CLOSE - SLACK)]
    for k in range(0 if a.no_move else SLIDES):
        if not lines.slide():
            break
    progress.at('widening')
    for w in sorted({w for p in lines.pieces for w in p.steps}):
        lines.widen(w)

    # KiCad has the last word. What it finds goes back: first the width, then the place too, and with it whoever has taken the room meanwhile
    one = {t.id.value: p for p in lines.pieces for t in p.items}  # the piece that one of KiCad's tracks is, or is made for

    def keyed(markers):
        """{what is wrong with what: its markers}, the tracks made for a piece taken for the piece"""
        found = collections.defaultdict(list)
        for (kind, severity, ids, *_), ms in markers.items():
            found[kind, severity, tuple(sorted({one[i].items[0].id.value if i in one else i for i in ids}))] += ms
        return found

    def torn():
        """Open lines of nets that had fewer, but for those that were open there before"""
        now = collections.defaultdict(list)
        for e in ratsnest(api):
            now[e.net.name].append(e)
        return [e for n, es in now.items() if len(es) > was_open[n] for e in [e for e in es if (n, places(e)) not in lay_open] or es]

    fills, seconds = filled(api.get_zones()), None
    lines.own = collections.Counter()  # a clearance that a zone has of its own
    for z in lines.room.zones:
        if z.net:
            lines.own[z.net.name] = max(lines.own[z.net.name], (z.clearance or 0) / MM)
    pads_of = collections.defaultdict(list)
    for t in lines.room.near((-math.inf, -math.inf, math.inf, math.inf)):
        if t.net and isinstance(t.item, Pad) and not t.hole:
            pads_of[t.net].append(t)
    pads = {t.item.id.value: t for ts in pads_of.values() for t in ts}
    known, todo, went_back = keyed(errors_before), [p for p in lines.pieces if p.changed], {}
    for k in range(CHECKS + 1):
        progress.at('laying them on the copy')
        there, t = copper(api), time.time()
        now, ids = [(p, x) for p in todo for x in made(p)], {i for p in todo for i in (*p.made, *(t.id.value for t in p.items))}
        api.remove_items([there[i] for i in ids - {x.id.value for _, x in now} if i in there])
        api.update_items([x for _, x in now if x.id.value in there])
        for p in todo:
            p.made = []
        fresh = [(p, x) for p, x in now if x.id.value not in there]
        for (p, _), x in zip(fresh, api.create_items([x for _, x in fresh]) if fresh else ()):
            p.made.append(x.id.value)
            one[x.id.value] = p
        refill(api)
        seconds = seconds or time.time() - t  # KiCad with a window stands still for that long, too
        errors_after, open_now = judged(board), torn()
        fresh = [m for key, ms in keyed(errors_after).items() if len(ms) > len(known[key]) for m in ms]
        if not fresh and not open_now or k == CHECKS:
            break
        changed = [p for p in lines.pieces if p.changed]
        blamed, fills_now = {}, filled(api.get_zones())
        for m in fresh:
            at = m.position.x_nm / MM, m.position.y_nm / MM
            if not (own := {one[i.value] for i in m.items if i.value in one and one[i.value].changed}):
                for t in (pads[i.value] for i in m.items if i.value in pads and m.error_type == board_rules_pb2.DRCET_STARVED_THERMAL):  # on an island, though joined some other way
                    mine = filled_round(middle(t.core), fills_now.get(t.net, {}))
                    own = own.union(*(cutters(lines, t.net, {x}, fills[t.net], fills_now[t.net]) for x in mine))
                own = own or nearest({p: distance(at, p.a, p.b) for p in changed}, min(k, 2))
            blamed.update(dict.fromkeys(own, 'the rule check'))
        parts = {}
        for e in open_now:
            net = e.net.name
            if net not in parts:
                items = [(x.id.value, spanned(x, lines.room.copper) if isinstance(x, Via) else {x.layer}, line_of(x), radius(x)) for x in copper(api).values() if x.net.name == net]
                parts[net] = joined(items + [(t.item.id.value, t.layers, t.core, t.r) for t in pads_of[net]], fills_now.get(net, {}))
            if found := cutters(lines, net, cut_off(e, parts[net], fills_now.get(net, {})), fills[net], fills_now.get(net, {})):
                blamed.update(dict.fromkeys(found, f'the fill of {short(net)}'))
                continue
            # A pad without spokes, or a track that has slid off something of its own net: what is nearest, then farther
            ends = [v / MM for x in (e.start, e.end) for v in (x.position.x_nm, x.position.y_nm)]
            blamed.update(dict.fromkeys(nearest({p: apart(*ends, *p.a, *p.b) for p in changed if p.net != net or (p.a, p.b) != p.was}, k), f'the lines of {short(net)}'))
        if not blamed:
            break
        todo = set()
        for p, why in blamed.items():
            if p.changed:
                went_back.setdefault(p, why)
                todo |= lines.back(p, k > 1 or p.parts == [(0.0, math.dist(p.a, p.b), p.width)])
        todo = sorted(todo, key=lambda p: p.items[0].id.value)
    api.save()

    # What came of it
    crowd.append(lines.crowded(CLOSE - SLACK))
    after = copper(api)
    differs = {i for p in lines.pieces if p.changed for x in made(p) if (i := x.id.value)}
    new, removed = [x for i, x in after.items() if i not in before or i in differs], [x for i, x in before.items() if i not in after or i in differs]
    if not new:
        return ['nothing got wider: there is no room, or the rules do not allow it', *told], None
    wider, slid, long = collections.Counter(), [p for p in lines.pieces if (p.a, p.b) != p.was], lambda p: math.dist(*p.was)
    for p in lines.pieces:
        for s, t, w in p.parts:
            wider[p.width, w] += t - s
    was, now = sum(map(long, lines.pieces)), sum(wider.values())
    got = sum(x for (w, v), x in wider.items() if v > w)
    ohms = 1 - sum(x / v for (_, v), x in wider.items()) / sum(long(p) / p.width for p in lines.pieces)
    names, now_filled = sorted({x.net.name for x in new}), filled(api.get_zones())
    still = collections.Counter(e.net.name for e in ratsnest(api))
    summary = [f'{got:.0f} of {now:.0f} mm of track get wider, in {len(names)} nets; {len(slid)} pieces of track slid aside, {now - was:+.1f} mm in all. Their resistance falls by {100 * ohms:.0f} %']
    by = collections.defaultdict(list)
    for (w, v), x in sorted(wider.items()):
        by[w].append((v, x))
    for w, found in sorted(by.items(), key=lambda i: -sum(x for _, x in i[1]))[:FEW]:
        summary.append(f'  {w:g} mm: ' + ', '.join(f'{x:.0f} mm ' + ('stay' if v == w else f'get {v:g}') for v, x in found if x >= 0.5))
    if len(by) > FEW:
        summary.append(f'  and {len(by) - FEW} widths more')
    summary.append(f'nearer to a neighbour than {CLOSE:g} mm more than the rules ask: {crowd[0]:.0f} mm of them before, {crowd[1]:.0f} mm now' + (
        f'. Lines so near couple more and are harder to make: --apart {CLOSE:g} widens only where that much stays free' if crowd[1] > crowd[0] + 1 and a.apart < CLOSE else ''))
    shrunk = [f'{short(n)} {x:.0f} -> {y:.0f} mm2' for x, y, n in sorted(((size(x), size(now_filled[n]), n) for n, x in fills.items()), reverse=True) if y < (1 - LESS) * x]
    if shrunk:
        summary.append(f'filled copper that gave way to the wider tracks: {"; ".join(shrunk[:FEW])}. If a net of these carries current: `kp drop`')
    if went_back:
        why = collections.Counter()
        for p, x in went_back.items():
            why[x] += long(p)
        summary.append(f'taken back: {", ".join(f"{x:.0f} mm for {w}" for w, x in why.most_common(6))}')
    if worse := {n: still[n] - was_open[n] for n in still if still[n] > was_open[n]}:
        summary.append('WORSE, new open lines in: ' + some(f'{n} ({k})' for n, k in sorted(worse.items())))
    summary += told
    if rules.unheeded:
        summary.append(f'rules that only the rule check goes by: {some(sorted(set(rules.unheeded)))}')
    errors = sum(m.severity == RuleSeverity.RS_ERROR for m in fresh)
    summary.append(f'DRC, zones filled anew: {errors} errors and {len(fresh) - errors} warnings that were not there before')
    summary += ['  ' + x for x in violations(board, fresh)[0]] if fresh else []
    edits = editor_commands_pb2.ApplyEdits(as_read=[api.as_read(removed), api.as_read(new)]).SerializeToString()
    return summary, dict(verb='Widen', edits=edits, swap=None, seconds=seconds, names=names, nets={n: (was_open[n], still[n]) for n in sorted({*names, *was_open, *still})},
                         wrong=[wrong_in(errors_before), wrong_in(errors_after)], picture=picture(c, new, [], names, None, f'{d}/plan'),
                         errors=errors, open=sum(still[n] for n in names), new=[x.id.value for x in new], removed=[x.id.value for x in removed], changed=sorted(differs))
