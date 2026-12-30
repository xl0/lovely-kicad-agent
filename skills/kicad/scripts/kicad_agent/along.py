"""The copper of a net: how far two pads are from each other along it (`Net.ways`), the narrowest it gets between them (`narrowest`), how far a
pad is from the next via (`hole`), what joins what is joined already (`rings`). Plain numbers in mm, y down: needs no KiCad.

What `ways` counts: the length of tracks and the depth of vias. A filled area is free, as current spreads in it: beside a track it is next to nothing, in
ohms and in nanohenries. Not so a narrow one (less than 2 mm wide on average): that is a track that somebody drew as an area, and counts by its length.
So a pin and a capacitor that both reach a plane by a short track and a via are near, wherever they stand; how far apart is a matter for the caller."""
import collections
import heapq
import itertools
import math

ENOUGH = 0.2  # mm²: 6 mm of track in 35 um; more is not looked for by `Net.narrowest`
CELL = 0.1  # mm: the squares in which `Net.hole` looks for a way
PLATING = 0.02  # mm of copper in a hole: the least on average by IPC-6012, class 2
BROAD = 2  # mm: a filled area as wide as this on average (its area by the diagonal of its box) is free
Way = collections.namedtuple('Way', 'mm vias areas')  # areas: the layers of the filled areas it goes through


def from_segment(p, a, b):
    """(distance of a point from a segment, how far along it the nearest place is)"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n)) if n else 0
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy), t * math.sqrt(n)


def cells(points, r):
    """The squares of 1 mm that a line of half the width r passes, and maybe some beside it"""
    out = set()
    for a, b in zip(points, points[1:]):
        (x0, y0), (x1, y1) = sorted((a, b))
        for x in range(math.floor(x0 - r), math.floor(x1 + r) + 1):
            s, t = ((min(max(at, x0), x1) - x0) / (x1 - x0) if x1 > x0 else k for k, at in enumerate((x - r, x + 1 + r)))
            ys = y0 + s * (y1 - y0), y0 + t * (y1 - y0)
            out.update((x, y) for y in range(math.floor(min(ys) - r - 1e-6), math.floor(max(ys) + r + 1e-6) + 1))
    return out


class Fill:
    """A closed outline, for many questions: its edges are kept by the millimetre of y they pass"""

    def __init__(self, points):
        self.points, self.rows = points, {}
        xs, ys = zip(*points)
        self.box = min(xs), min(ys), max(xs), max(ys)
        for a, b in zip(points, points[1:] + points[:1]):
            for y in range(math.floor(min(a[1], b[1])), math.floor(max(a[1], b[1])) + 1):
                self.rows.setdefault(y, []).append((a, b))

    def has(self, p):
        if not (self.box[0] <= p[0] <= self.box[2] and self.box[1] <= p[1] <= self.box[3]):
            return False
        return sum((a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0] for a, b in self.rows.get(math.floor(p[1]), [])) % 2 == 1

    def near(self, p, r):
        """Whether it reaches into a round thing, a via or the end of a track, which may lie at its very edge"""
        return self.has(p) or self.box[0] - r < p[0] < self.box[2] + r and self.box[1] - r < p[1] < self.box[3] + r and any(
            self.has((p[0] + 0.9 * r * x, p[1] + 0.9 * r * y)) for x in (-1, 0, 1) for y in (-1, 0, 1) if x * y == 0)

    def touches(self, points):
        """Whether it reaches into a pad: covers its middle or a corner, or ends within it (the spokes of a thermal relief)"""
        xs, ys = zip(*points)
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        if x1 < self.box[0] or x0 > self.box[2] or y1 < self.box[1] or y0 > self.box[3]:
            return False
        if any(map(self.has, [((x0 + x1) / 2, (y0 + y1) / 2), *points])):
            return True
        pad = Fill(points)
        return any(x0 <= a[0] <= x1 and y0 <= a[1] <= y1 and pad.has(a) for y in range(math.floor(y0), math.floor(y1) + 1) for a, _ in self.rows.get(y, []))

    def width(self):
        """On average, mm"""
        p = self.points
        area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1]))) / 2
        return area / (math.dist(self.box[:2], self.box[2:]) or 1)


class Net:
    """The copper of one net. `depths` {layer: mm below the front}, `thick` {layer: mm of copper}, for `narrowest` only. Tell it all, then ask."""

    def __init__(self, depths, thick=None):
        self.depths, self.thick, self.next, self.number = depths, thick, collections.defaultdict(list), itertools.count()
        self.joins, self.contacts, self.sheets = [], {}, {}  # joins: [(node, node, what)], by the number in `next`: {node: [(node, mm, what, number)]}
        self.tracks, self.vias, self.pads, self.fills, self.zones = {}, [], [], [], []  # tracks: a list once it is built
        self.built = False

    def track(self, layer, points, width):
        self.tracks[layer, tuple(points), width / 2] = None  # one that lies there many times counts once

    def via(self, at, size, layers, drill=0):
        """drill: 0 if it is not known, then it limits no current"""
        self.vias.append((at, size / 2, [l for l in self.depths if l in layers], drill))

    def pad(self, name, at, outlines):
        """`outlines` {layer: [point]}; on several layers: plated through. name: PART.NUMBER"""
        self.pads.append((name, at, {l: Fill(o) for l, o in outlines.items() if l in self.depths}))

    def fill(self, layer, points, zone=None):
        """zone: which one it is a piece of; pieces of one don't meet each other"""
        self.fills.append((layer, Fill(points)))
        self.zones.append(zone)

    def join(self, a, b, mm, what=None):
        self.next[a].append((b, mm, what, len(self.joins)))
        self.next[b].append((a, mm, what, len(self.joins)))
        self.joins.append((a, b, what))

    def build(self):
        self.built, self.tracks = True, list(self.tracks)
        down = lambda layers: sorted(layers, key=self.depths.__getitem__)
        spots = collections.defaultdict(list)  # {layer: [(node, place, radius, its outline if a pad)]}
        for i, (at, r, layers, _) in enumerate(self.vias):
            for one, two in zip(down(layers), down(layers)[1:]):
                self.join(('via', i, one), ('via', i, two), self.depths[two] - self.depths[one], ('via', i))
            for l in layers:
                spots[l].append((('via', i, l), at, r, None))
        for i, (name, at, outlines) in enumerate(self.pads):
            for one, two in zip(down(outlines), down(outlines)[1:]):
                self.join(('pad', i, one), ('pad', i, two), self.depths[two] - self.depths[one], ('via', name))
            for l, o in outlines.items():
                spots[l].append((('pad', i, l), at, 0, o))
        for l, found in spots.items():  # vias in pads, and beside each other
            found = sorted(found, key=lambda s: s[1])
            for k, (node, at, r, outline) in enumerate(found):
                for other, place, r2, outline2 in found[k + 1:]:
                    if place[0] - at[0] > 15:
                        break
                    if outline and outline2:
                        meet = outline.has(place) or outline2.has(at)
                    elif outline or outline2:
                        meet = outline.near(place, r2) if outline else outline2.near(at, r)
                    else:
                        meet = math.dist(at, place) < r + r2
                    if meet:
                        self.join(node, other, 0)
        ends = collections.defaultdict(list)
        for i, (l, points, r) in enumerate(self.tracks):
            for k, p in ((0, points[0]), (1, points[-1])):
                ends[l].append((('end', i, k), p))
        ends_in, spots_in = collections.defaultdict(list), collections.defaultdict(list)  # {(layer, cell): [numbers in ends[l], spots[l]]}
        for l, found in ends.items():
            for k, (_, p) in enumerate(found):
                ends_in[l, (math.floor(p[0]), math.floor(p[1]))].append(k)
        for l, found in spots.items():
            for k, (_, p, r, o) in enumerate(found):
                x0, y0, x1, y1 = o.box if o else (p[0], p[1], p[0], p[1])
                for x in range(math.floor(min(x0, p[0]) - r), math.floor(max(x1, p[0]) + r) + 1):
                    for y in range(math.floor(min(y0, p[1]) - r), math.floor(max(y1, p[1]) + r) + 1):
                        spots_in[l, (x, y)].append(k)
        for i, (l, points, r) in enumerate(self.tracks):
            on = []  # [(how far along, node)]
            passed = cells(points, r)
            near = lambda all_, by: [all_[l][k] for k in sorted({k for c in passed for k in by.get((l, c), ())})]
            x0, y0 = min(p[0] for p in points) - r, min(p[1] for p in points) - r
            x1, y1 = max(p[0] for p in points) + r, max(p[1] for p in points) + r
            starts = [0, *itertools.accumulate(math.dist(a, b) for a, b in zip(points, points[1:]))]

            def nearest(p):
                return min((d, s + t) for (a, b), s in zip(zip(points, points[1:]), starts) for d, t in [from_segment(p, a, b)])
            for node, p in near(ends, ends_in):
                if node[1] == i:
                    on.append((starts[-1] * node[2], node))
                elif x0 <= p[0] <= x1 and y0 <= p[1] <= y1 and (n := nearest(p))[0] <= r:
                    on.append((n[1], node))
            for node, p, r2, outline in near(spots, spots_in):
                if outline:
                    b = outline.box
                    if b[0] > x1 or b[2] < x0 or b[1] > y1 or b[3] < y0:
                        continue
                    if ins := [(s, node) for s, e in ((0, points[0]), (starts[-1], points[-1])) if outline.near(e, r)]:
                        on += ins
                    elif nearest(p)[0] <= r:
                        on.append((nearest(p)[1], node))
                elif x0 - r2 <= p[0] <= x1 + r2 and y0 - r2 <= p[1] <= y1 + r2 and (n := nearest(p))[0] <= r + r2:
                    on.append((n[1], node))
            on.sort(key=lambda o: o[0])
            for (s, a), (t, b) in zip(on, on[1:]):
                self.join(a, b, t - s, ('track', i))
        meets = collections.defaultdict(list)  # {number of a fill: [(node, where another one of its layer meets it)]}
        for (i, (l, one)), (k, (m, two)) in itertools.combinations(enumerate(self.fills), 2):
            x0, y0, x1, y1 = (f(one.box[j], two.box[j]) + d for f, j, d in ((max, 0, -0.01), (max, 1, -0.01), (min, 2, 0.01), (min, 3, 0.01)))
            if l == m and x0 <= x1 and y0 <= y1 and (self.zones[i] is None or self.zones[i] != self.zones[k]):
                if p := next((p for a, b in ((one, two), (two, one)) for p in a.points if x0 <= p[0] <= x1 and y0 <= p[1] <= y1 and b.near(p, 0.01)), None):
                    meets[i].append((('meet', i, k), p))
                    meets[k].append((('meet', i, k), p))
        for i, (l, fill) in enumerate(self.fills):
            into = meets[i] + [(n, p) for n, p in ends[l] if fill.near(p, self.tracks[n[1]][2])]
            into += [(n, p) for n, p, r, o in spots[l] if fill.touches(o.points if o else [(p[0] - r, p[1] - r), (p[0] + r, p[1] - r), (p[0] + r, p[1] + r), (p[0] - r, p[1] + r)])]
            if fill.width() >= BROAD:
                for n, _ in into:
                    self.join(('fill', i), n, 0, ('area', l))
            else:
                for (n, p), (m, q) in itertools.combinations(into, 2):
                    self.join(n, m, math.dist(p, q))

    def ways(self, name):
        """{name of another pad: Way} from all pads of a name, the shortest to each; pads that no copper leads to are not in it"""
        if not self.built:
            self.build()
        best, out = {}, {}
        heap = [(0, next(self.number), ('pad', i, l), frozenset(), frozenset()) for i, (n, _, outlines) in enumerate(self.pads) if n == name for l in outlines]
        while heap:
            mm, _, node, vias, areas = heapq.heappop(heap)
            if node in best:
                continue
            best[node] = mm
            if node[0] == 'pad' and (n := self.pads[node[1]][0]) != name and n not in out:
                out[n] = Way(round(mm, 2), len(vias), sorted(areas))
            for other, more, what, _ in self.next[node]:
                if other not in best:
                    heapq.heappush(heap, (mm + more, next(self.number), other, vias | {what} if what and what[0] == 'via' else vias, areas | {what[1]} if what and what[0] == 'area' else areas))
        return out

    def nodes(self, parts):
        """Those of all pads of some parts"""
        if not self.built:
            self.build()
        return {('pad', i, l) for i, (name, _, outlines) in enumerate(self.pads) if name.rpartition('.')[0] in parts for l in outlines}

    def width(self, i):
        """A pad's smaller side, as large as it is on any layer"""
        return max(min(o.box[2] - o.box[0], o.box[3] - o.box[1]) for o in self.pads[i][2].values())

    def section(self, join):
        """mm² of copper that a join has for a current; inf: no matter"""
        a, b, what = self.joins[join]
        if what and what[0] == 'track':
            layer, _, r = self.tracks[what[1]]
            return 2 * r * self.thick[layer]
        if what and what[0] == 'via' and isinstance(what[1], int):
            return math.pi * self.vias[what[1]][3] * PLATING or math.inf
        pad = next((n for n in (a, b) if n[0] == 'pad'), None)
        if not what or what[0] != 'area' or not pad:
            return math.inf
        if join not in self.contacts:  # how much of the pad's edge lies in the area: all of it, or some spokes
            fill, outline, mm = self.fills[(a if b == pad else b)[1]][1], self.pads[pad[1]][2][pad[2]], 0
            x, y = (outline.box[0] + outline.box[2]) / 2, (outline.box[1] + outline.box[3]) / 2
            for p, q in zip(outline.points, outline.points[1:] + outline.points[:1]):
                n = math.ceil(math.dist(p, q) / 0.04)
                for k in range(n):
                    u, v = (p[j] + (q[j] - p[j]) * (k + 0.5) / n for j in (0, 1))
                    out = 1 + 0.02 / (math.hypot(u - x, v - y) or 1)
                    mm += math.dist(p, q) / n * fill.has((x + (u - x) * out, y + (v - y) * out))
            self.contacts[join] = mm * self.thick[pad[2]]
        return self.contacts[join]

    def narrowest(self, part, others, count='all'):
        """The least copper that all current from the pads of `part` to those of `others` must go through: (mm², [joins or ('pad', number)] where that is,
        the nearest to `part`), or (ENOUGH, []) from that on, (0, []) if no copper leads there. A filled area counts as whole, however narrow it is
        somewhere; what ends at another part's pad gets only so much as six tenths of its width let in. count: 'all'; 'tracks': vias are no limit;
        'vias': how many there are side by side, nothing else is a limit."""
        enough = 2 if count == 'vias' else ENOUGH
        start, ends = self.nodes({part}), self.nodes(others)

        def room(what):
            if isinstance(what, tuple):
                return math.inf if count == 'vias' else 0.6 * self.width(what[1]) * max(self.thick[l] for l in self.pads[what[1]][2])
            kind = self.joins[what][2]
            via = kind and kind[0] == 'via' and isinstance(kind[1], int)
            return self.section(what) if count == 'all' or count == 'tracks' and not via else 1 if count == 'vias' and via else math.inf
        flow, total = {}, 0  # flow: {join: mm² from its first node to its second}
        sense = lambda node, what: 1 if isinstance(what, tuple) or self.joins[what][0] == node else -1
        left = lambda node, what: room(what) - sense(node, what) * flow[what] if what in flow else 1  # what nothing goes through yet has room
        while True:
            came, todo, last = dict.fromkeys(start), collections.deque(start), None
            while todo and not last:
                node = todo.popleft()
                if node in ends and left(node, ('pad', node[1])) > 1e-9:
                    last = node
                    break
                for other, _, _, join in self.next[node]:
                    if other not in came and left(node, join) > 1e-9:
                        came[other] = node, join
                        todo.append(other)
            if not last:
                if not total:
                    return 0, []
                cut = [join for node in came for other, _, _, join in self.next[node] if other not in came]
                return total, list(dict.fromkeys(cut + [('pad', node[1]) for node in came if node in ends]))
            on, node = [(last, ('pad', last[1]))], last
            while came[node]:
                node, join = came[node]
                on.append((node, join))
            more = min(room(what) - sense(node, what) * flow.get(what, 0) for node, what in on)
            total += more
            if total >= enough:
                return enough, []
            for node, what in on:
                flow[what] = flow.get(what, 0) + sense(node, what) * more

    def hole(self, name, layer, parts=(), most=8):
        """How far it is from the edge of a pad to the next via or plated hole, or to a pad of `parts`, through the copper of a layer: (mm, what: 'via', 'pad'
        or None if there is none within `most`)"""
        if layer not in self.sheets:
            tracks, pads, holes = (collections.defaultdict(list) for _ in range(3))  # by squares of 1 mm
            for l, points, r in self.tracks:
                if l == layer:
                    for c in cells(points, r + CELL / 2):
                        tracks[c] += [(a, b, r + CELL / 2) for a, b in zip(points, points[1:])]
            for i, (_, at, outlines) in enumerate(self.pads):
                if o := outlines.get(layer):
                    for c in itertools.product(*(range(math.floor(o.box[k]), math.floor(o.box[k + 2]) + 1) for k in (0, 1))):
                        pads[c].append((i, o))
                    if len(outlines) > 1:
                        holes[math.floor(at[0]), math.floor(at[1])].append((at, self.width(i) / 2))
            for at, r, layers, _ in self.vias:
                if layer in layers:
                    holes[math.floor(at[0]), math.floor(at[1])].append((at, r))
            self.sheets[layer] = [f for l, f in self.fills if l == layer], tracks, pads, holes, {}
        fills, tracks, pads, holes, known = self.sheets[layer]
        outline = next(o[layer] for n, _, o in self.pads if n == name and layer in o)
        ends = {i for i, (n, *_) in enumerate(self.pads) if n.rpartition('.')[0] in parts}
        place = lambda c: (c[0] * CELL, c[1] * CELL)

        def copper(c):
            if c not in known:
                p = place(c)
                square = math.floor(p[0]), math.floor(p[1])
                known[c] = any(f.has(p) for f in fills) or any(o.has(p) for _, o in pads.get(square, ())) or any(from_segment(p, a, b)[0] <= r for a, b, r in tracks.get(square, ()))
            return known[c]
        x0, y0, x1, y1 = (round(v / CELL) for v in outline.box)
        heap, done = [(0, c) for c in itertools.product(range(x0, x1 + 1), range(y0, y1 + 1)) if outline.has(place(c))], set()
        while heap:
            mm, c = heapq.heappop(heap)
            if c in done:
                continue
            if mm > most:
                break
            done.add(c)
            p = place(c)
            x, y = math.floor(p[0]), math.floor(p[1])
            if any(math.dist(at, p) <= r for i in (-1, 0, 1) for j in (-1, 0, 1) for at, r in holes.get((x + i, y + j), ())):
                return round(mm, 2), 'via'
            if any(i in ends and o.has(p) for i, o in pads.get((x, y), ())):
                return round(mm, 2), 'pad'
            for i, j in itertools.product((-1, 0, 1), repeat=2):
                n = c[0] + i, c[1] + j
                if n not in done and copper(n):
                    heapq.heappush(heap, (mm + CELL * math.hypot(i, j), n))
        return most, None

    def rings(self, least=5, area=2):
        """[(mm all round, layer, from, to)] of rings of tracks and vias, the shortest through each track that is part of one; not those shorter than `least`
        or narrower than `area` mm² (tracks that lie on each other)"""
        if not self.built:
            self.build()
        at = lambda n: self.tracks[n[1]][1][-n[2]] if n[0] == 'end' else self.vias[n[1]][0] if n[0] == 'via' else self.pads[n[1]][1] if n[0] == 'pad' else None
        found = {}
        for join, (a, b, what) in enumerate(self.joins):
            if not what or what[0] != 'track' or what[1] in found or math.dist(at(a), at(b)) < 0.3:
                continue
            came, heap = {}, [(0, 0, a, None)]
            while heap and b not in came:
                mm, _, node, before = heapq.heappop(heap)
                if node in came:
                    continue
                came[node] = before
                for other, more, by, _ in self.next[node]:
                    if other not in came and by != what:
                        heapq.heappush(heap, (mm + more, next(self.number), other, node))
            if b in came:
                on, node = [], b
                while node:
                    on.append(at(node))
                    node = came[node]
                if None not in on and mm + math.dist(at(a), at(b)) >= least and abs(sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(on, on[1:] + on[:1]))) / 2 >= area:
                    layer, points, _ = self.tracks[what[1]]
                    found[what[1]] = round(mm + math.dist(at(a), at(b)), 1), layer, points[0], points[-1]
        return sorted(found.values())
