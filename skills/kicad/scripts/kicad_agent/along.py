"""How far two pads of a net are from each other along its copper. Plain numbers in mm, y down: needs no KiCad.

What it counts: the length of tracks and the depth of vias. A filled area is free, as current spreads in it: beside a track it is next to nothing, in
ohms and in nanohenries. Not so a narrow one (less than 2 mm wide on average): that is a track that somebody drew as an area, and counts by its length.
So a pin and a capacitor that both reach a plane by a short track and a via are near, wherever they stand; how far apart is a matter for the caller."""
import collections
import heapq
import itertools
import math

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
    """The copper of one net. `depths` {layer: mm below the front}. Tell it all, then ask `ways`."""

    def __init__(self, depths):
        self.depths, self.next, self.number = depths, collections.defaultdict(list), itertools.count()
        self.tracks, self.vias, self.pads, self.fills = {}, [], [], []
        self.built = False

    def track(self, layer, points, width):
        self.tracks[layer, tuple(points), width / 2] = None  # one that lies there many times counts once

    def via(self, at, size, layers):
        self.vias.append((at, size / 2, [l for l in self.depths if l in layers]))

    def pad(self, name, at, outlines):
        """`outlines` {layer: [point]}; on several layers: plated through"""
        self.pads.append((name, at, {l: Fill(o) for l, o in outlines.items() if l in self.depths}))

    def fill(self, layer, points):
        self.fills.append((layer, Fill(points)))

    def join(self, a, b, mm, what=None):
        self.next[a].append((b, mm, what))
        self.next[b].append((a, mm, what))

    def build(self):
        self.built = True
        down = lambda layers: sorted(layers, key=self.depths.__getitem__)
        spots = collections.defaultdict(list)  # {layer: [(node, place, radius, its outline if a pad)]}
        for i, (at, r, layers) in enumerate(self.vias):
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
                        meet = (outline or outline2).has(place if outline else at)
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
                    if outline.has(points[0]) or outline.has(points[-1]):
                        on += [(s, node) for s, e in ((0, points[0]), (starts[-1], points[-1])) if outline.has(e)]
                    elif nearest(p)[0] <= r:
                        on.append((nearest(p)[1], node))
                elif x0 - r2 <= p[0] <= x1 + r2 and y0 - r2 <= p[1] <= y1 + r2 and (n := nearest(p))[0] <= r + r2:
                    on.append((n[1], node))
            on.sort(key=lambda o: o[0])
            for (s, a), (t, b) in zip(on, on[1:]):
                self.join(a, b, t - s)
        for i, (l, fill) in enumerate(self.fills):
            into = [(n, p) for n, p in ends[l] if fill.has(p)]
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
            for other, more, what in self.next[node]:
                if other not in best:
                    heapq.heappush(heap, (mm + more, next(self.number), other, vias | {what} if what and what[0] == 'via' else vias, areas | {what[1]} if what and what[0] == 'area' else areas))
        return out
