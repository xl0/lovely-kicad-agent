"""`kc place --measure`, `--where`: which parts stand badly for their lines, and where one would stand better. By straight lines alone, before anything is
routed; it only looks. A part is shifted with the small ones that belong to it, all others stay. Its lines' half perimeters are a sum of one term in x and
one in y, both convex: so the best place for them is known at once, and the free ones, bits of a raster, are gone through from there."""
import collections
import fnmatch
import math
import os

from . import mating, progress
from .facts import names as some
from .placeio import REACHES, in_board, is_chip, is_connector, listed, outline_area, placement, planes_of, roles_on, segment_near, supplies
from .schematic import natural
from .session import Problem

CELL = 0.25  # mm: places are that far apart, and what lies on a cell takes all of it
ROUND = 5  # mm beyond the board's outline that the raster shows
WITH = 10  # mm from a chip or plug: what belongs to it goes along; what lies farther off was left behind, or is meant so
LONGER = 0.1  # of its lines: so much shorter have to be those of a place where its small parts must be placed anew, and once more where those of others have to give way
APART = 10, 0.08  # mm, and part of the board's diagonal: places nearer to each other are one
FEW, MOST, GIVE = 6, 5, 6  # places offered; parts named in each list; so many others at most have to make room
LEAST, SHARE = 0.015, 0.2  # of all lines, and of the part's own: moving it is worth a word if it saves that much
MANY = 20  # pads: a part of so many that isn't called a chip is taken for a module or its connector
Group = collections.namedtuple('Group', 'head all')  # places in the list: a chip or plug, and it with all that goes along
Place = collections.namedtuple('Place', 'mm x y angle how over')  # mm of its lines there; how: 0 all fit as they lie, 1 its small parts don't, 2 small parts of others (over) have to go, 3 at the edge: other plugs too


def is_plug(p):
    """A connector, also of a module: where it stands was decided elsewhere"""
    return is_connector(p) or p.letters not in ('U', 'IC', 'Q') and len(p.pads) >= MANY


def turned(p, angle):
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return p[0] * c + p[1] * s, p[1] * c - p[0] * s


def cells(polygon, x0=0, y0=0):
    """[(column, row, columns, rows)]: boxes of the cells that a polygon touches"""
    n, edges, by = 1e-6, list(zip(polygon, polygon[1:] + polygon[:1])), []
    ys = [(y - y0) / CELL for _, y in polygon]
    for r in range(math.floor(min(ys) + n), math.ceil(max(ys) - n)):
        low, high = y0 + r * CELL, y0 + (r + 1) * CELL
        found = []
        for (ax, ay), (bx, by_) in edges:
            if max(ay, by_) > low and min(ay, by_) < high:
                xs = (ax, bx) if ay == by_ else [ax + (bx - ax) * (min(max(y, min(ay, by_)), max(ay, by_)) - ay) / (by_ - ay) for y in (low, high)]
                found.append((min(xs), max(xs)))
        across = sorted(ax + (bx - ax) * ((low + high) / 2 - ay) / (by_ - ay) for (ax, ay), (bx, by_) in edges if (ay > (low + high) / 2) != (by_ > (low + high) / 2))
        spans = []
        for a, b in sorted((math.floor((a - x0) / CELL + n), math.ceil((b - x0) / CELL - n)) for a, b in (*found, *zip(across[::2], across[1::2]))):
            if spans and a <= spans[-1][1]:
                spans[-1] = spans[-1][0], max(spans[-1][1], b)
            elif b > a:
                spans.append((a, b))
        by.append((r, spans))
    out = []
    for r, spans in by:
        for a, b in spans:
            if (last := next((k for k, q in enumerate(out) if q[0] == a and q[2] == b - a and q[1] + q[3] == r), None)) is not None:
                out[last] = a, out[last][1], b - a, out[last][3] + 1
            else:
                out.append((a, r, b - a, 1))
    return out


def tree(points):
    """The shortest lines that join points, as pairs of them"""
    first, *rest = points
    near, out = {q: first for q in rest}, []
    while near:
        q = min(near, key=lambda q: math.dist(q, near[q]))
        out.append((near.pop(q), q))
        near = {r: q if math.dist(q, r) < math.dist(p, r) else p for r, p in near.items()}
    return out


def cross(a, b, c, d):
    side = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def crossings(some, others):
    """How often straight lines [(net, point, point)] of `some` cross those of `others`, of another net each time"""
    boxed = lambda lines: sorted((min(a[0], b[0]), max(a[0], b[0]), min(a[1], b[1]), max(a[1], b[1]), n, a, b) for n, a, b in lines)
    n, active, others, k = 0, [], boxed(others), 0
    for x0, x1, y0, y1, net, a, b in boxed(some):
        while k < len(others) and others[k][0] <= x0:
            active.append(others[k])
            k += 1
        active = [o for o in active if o[1] >= x0]
        later = []
        for m in range(k, len(others)):
            if others[m][0] > x1:
                break
            later.append(others[m])
        n += sum(o[4] != net and o[2] <= y1 and o[3] >= y0 and cross(a, b, o[5], o[6]) for part in (active, later) for o in part)
    return n


class Lie:
    """How the parts of a board lie. text: of `placeio.placement`, all parts free to move, told: its roles; silent: nets whose lines don't count"""

    def __init__(self, text, parts, told, silent):
        self.parts, self.told, self.silent, self.edges, self.pads, yards, keeps = parts, told, silent, [], [[] for _ in parts], collections.defaultdict(list), []
        points = lambda w: list(zip(*[map(float, w)] * 2))
        for w in map(str.split, text.splitlines()):
            if w[0] == 'edge':
                self.edges.append(tuple(points(w[1:])))
            elif w[0] == 'layer':
                back = int(w[1])
            elif w[0] == 'pad':
                self.pads[int(w[1])].append((float(w[4]), float(w[5])))
            elif w[0] == 'yard':
                yards[int(w[1])].append((int(w[2]), points(w[4:])))
            elif w[0] == 'keep' and 'p' in w[2]:
                keeps.append((int(w[1]), int(w[3]), points(w[5:])))
        for i, layers, line in keeps:  # one of a part goes along with it
            if i >= 0:
                yards[i] += [(side, line) for side in (0, 1) if layers >> side * back & 1]
        self.yards = yards
        xs, ys = zip(*(p for e in self.edges for p in e))
        self.diagonal = math.dist((min(xs), min(ys)), (max(xs), max(ys)))
        self.x0, self.y0 = math.floor(min(xs)) - ROUND, math.floor(min(ys)) - ROUND
        self.w, self.h = (math.ceil((max(v) + ROUND - v0) / CELL) for v, v0 in ((xs, self.x0), (ys, self.y0)))
        self.full = (1 << self.w) - 1
        self.inside = []
        for r in range(self.h):
            y, m = self.y0 + (r + 0.5) * CELL, 0
            across = sorted(a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) for a, b in self.edges if (a[1] > y) != (b[1] > y))
            for a, b in zip(across[::2], across[1::2]):
                m |= self.bits(math.ceil((a - self.x0) / CELL), math.floor((b - self.x0) / CELL))
            self.inside.append(m)
        for a, b in self.edges:
            for r, m in self.rows(cells([a, b], self.x0, self.y0)):
                self.inside[r] &= ~m
        self.lies = [[[*self.rows(q)] for q in self.shape(i, (p.x, p.y, p.angle), self.x0, self.y0)] for i, p in enumerate(parts)]  # of each part by side: [(row, cells)]
        self.on = [any(m & self.inside[r] for rows in q for r, m in rows) for q in self.lies]
        self.kept = [[~m & self.full for m in self.inside], [~m & self.full for m in self.inside]]
        for i, layers, line in keeps:
            if i < 0:
                for side in (0, 1):
                    if layers >> side * back & 1:
                        for r, m in self.rows(cells(line, self.x0, self.y0)):
                            self.kept[side][r] |= m
        self.lines = collections.defaultdict(list)  # {net: [(part, x, y)]}
        for i, p in enumerate(parts):
            for net, at in zip(p.nets, self.pads[i]):
                if net and net not in silent and self.on[i]:
                    self.lines[net].append((i, *self.at(i, at)))
        self.lines = {n: v for n, v in self.lines.items() if len(v) > 1}
        self.trees = {n: [(n, *x) for x in tree(list(dict.fromkeys(q[1:] for q in v)))] for n, v in self.lines.items()}
        self.groups = self.grouped()
        self.length = sum(max(q[k] for q in v) - min(q[k] for q in v) for v in self.lines.values() for k in (1, 2))

    def bits(self, a, b):
        a, b = max(a, 0), min(b, self.w)
        return (1 << b) - (1 << a) if b > a else 0

    def rows(self, boxes):
        """(row, its cells as bits) of boxes of cells"""
        for x, y, w, h in boxes:
            if m := self.bits(x, x + w):
                yield from ((r, m) for r in range(max(0, y), min(self.h, y + h)))

    def at(self, i, point, pose=None):
        p = self.parts[i]
        x, y, angle = pose or (p.x, p.y, p.angle)
        u, v = turned(point, angle)
        return x + u, y + v

    def shape(self, i, pose, x0=0, y0=0):
        """(boxes of the cells it takes on the front, on the back) with its origin there"""
        out = [], []
        for side, line in self.yards[i]:
            out[side].extend(cells([self.at(i, q, pose) for q in line], x0, y0))
        return out

    def box(self, i, pose=None):
        points = [self.at(i, q, pose) for _, line in self.yards[i] for q in line] or [self.at(i, (0, 0), pose)]
        return tuple(f(q[k] for q in points) for f in (min, max) for k in (0, 1))

    def grouped(self):
        """[Group] of the chips and plugs. What belongs to one by its role, or shares a line with it, and lies near goes along, if it isn't locked"""
        heads = {i for i, p in enumerate(self.parts) if self.on[i] and (is_chip(p) or is_connector(p) or len(set(p.nets) - {''}) > 4)}
        boxes, of, by = {i: self.box(i) for i in heads}, collections.defaultdict(list), collections.defaultdict(set)
        for h in heads:
            for n in self.parts[h].nets:
                by[n].add(h)
        far = lambda p, b: math.hypot(max(b[0] - p.x, 0, p.x - b[2]), max(b[1] - p.y, 0, p.y - b[3]))
        for i, p in enumerate(self.parts):
            if i in heads or not self.on[i] or p.locked:
                continue
            h, been = i, set()
            while h not in heads and h not in been and h in self.told and self.told[h].pin:
                been.add(h)
                h = self.told[h].pin[0]
            if h not in heads:
                h = min(set().union(*(by[n] for n in p.nets if n in self.lines)), key=lambda h: far(p, boxes[h]), default=None)
            if h is not None and far(p, boxes[h]) < WITH:
                of[h].append(i)
        return [Group(h, [h, *of[h]]) for h in sorted(heads)]

    def pulls(self, group, angle):
        """For each line that leaves the group: the box round its other ends, and round its own as seen from the head's origin with the head at this angle"""
        head, ours, out = self.parts[group.head], set(group.all), []
        for net in {n for i in group.all for n in self.parts[i].nets if n in self.lines}:
            own = [turned((x - head.x, y - head.y), angle - head.angle) for i, x, y in self.lines[net] if i in ours]
            if others := [q[1:] for q in self.lines[net] if q[0] not in ours]:
                out.append([f(q[k] for q in ends) for ends in (others, own) for f in (min, max) for k in (0, 1)])
        return out

    @staticmethod
    def mm(pulls, x, y):
        """The half perimeters of these with the head's origin there"""
        return sum(max(q[2], q[6] + x) - min(q[0], q[4] + x) + max(q[3], q[7] + y) - min(q[1], q[5] + y) for q in pulls)

    def now(self, group):
        p = self.parts[group.head]
        return self.mm(self.pulls(group, p.angle), p.x, p.y)

    def taken(self, side, but, outer=None):
        """The cells of a side that hold anything but these parts, are kept free of parts or lie beyond the board. outer: by row those beyond it that may be taken all the same"""
        out = [k & (i | ~o) for k, i, o in zip(self.kept[side], self.inside, outer)] if outer else list(self.kept[side])
        for i, q in enumerate(self.lies):
            if i not in but:
                for r, m in q[side]:
                    out[r] |= m
        return out

    def free(self, taken, boxes):
        """By row the cells at whose corner a shape's origin can lie so that it takes nothing taken"""
        bad, wide = [0] * self.h, {}

        def smeared(rows, n, shifted):
            have = 1
            while have < n:
                k = min(have, n - have)
                rows, have = shifted(rows, k), have + k
            return rows
        for x, y, w, h in boxes:
            if (w, h) not in wide:
                rows = [m | 1 << self.w for m in taken]  # beyond the raster nothing is free
                rows = smeared(rows, w, lambda rows, k: [m | m >> k for m in rows])
                wide[w, h] = smeared(rows, h, lambda rows, k: [a | b for a, b in zip(rows, rows[k:] + [-1] * k)])
            for r in range(self.h):
                m = wide[w, h][r + y] if 0 <= r + y < self.h else -1
                bad[r] |= m >> x if x >= 0 else m << -x | (1 << -x) - 1
        return [~m & self.full for m in bad]

    def best(self, free, pulls, few, apart):
        """[(mm, x, y)] of the places among the free that these lines like best, each so far from the others"""
        def along(k, start, n):
            """The part of `mm` in x or y for each of n places: a constant, and slopes that begin somewhere"""
            slope, height = [0.0] * (n + 1), [0.0] * (n + 1)
            for q in pulls:
                right, left = (q[k + 2] - q[k + 6] - start) / CELL, (q[k] - q[k + 4] - start) / CELL
                if (j := max(0, math.ceil(right))) < n:  # from there on it gets longer
                    slope[j] += 1
                    height[j] += j - right
                if (j := min(n - 1, math.floor(left))) >= 0:  # and before that
                    slope[0] -= 1
                    height[0] += left
                    slope[j + 1] += 1
                    height[j + 1] -= left - (j + 1)
            out, s, v, base = [], 0, 0, sum(q[k + 2] - q[k] for q in pulls)
            for j in range(n):
                v += s + height[j]
                s += slope[j]
                out.append(base + v * CELL)
            return out
        xs, ys = along(0, self.x0, self.w), along(1, self.y0, self.h)
        low, free, out = min(range(self.w), key=xs.__getitem__), list(free), []
        while len(out) < few:
            found = None
            for r, m in enumerate(free):
                if m and (not found or ys[r] + xs[low] < found[0]):
                    after, before = m >> low, m & (1 << low) - 1
                    for c in [low + (after & -after).bit_length() - 1] * bool(after) + [before.bit_length() - 1] * bool(before):
                        if not found or xs[c] + ys[r] < found[0]:
                            found = xs[c] + ys[r], c, r
            if not found:
                break
            mm, c, r = found
            out.append((mm, self.x0 + c * CELL, self.y0 + r * CELL))
            for k in range(max(0, r - int(apart / CELL)), min(self.h, r + int(apart / CELL) + 1)):
                half = int(math.sqrt((apart / CELL) ** 2 - (k - r) ** 2))
                free[k] &= ~self.bits(c - half, c + half + 1)
        return out

    def small(self):
        """The parts that can be asked to give way: those that go along with a chip or plug"""
        return {i for g in self.groups for i in g.all if i != g.head}

    def spread(self, group):
        b = self.box(group.head)
        return max(APART[0], APART[1] * self.diagonal, min(b[2] - b[0], b[3] - b[1]))

    def picked(self, group, found, now, few):
        out, far, head = [], self.spread(group), self.parts[group.head]
        for p in sorted(found, key=lambda p: p.mm + LONGER * now * p.how):
            if (math.dist(p[1:3], (head.x, head.y)) >= far or p.mm < (1 - SHARE) * now) and all(math.dist(p[1:3], q[1:3]) >= far for q in out):
                over = self.under(group, p) if p.how > 1 else ()
                if len(over) <= GIVE:
                    out.append(p._replace(over=over))
                if len(out) == few:
                    break
        return out

    def under(self, group, place):
        """The parts that lie where the head would"""
        there = [collections.Counter(), collections.Counter()]
        for side, boxes in enumerate(self.shape(group.head, place[1:4], self.x0, self.y0)):
            for r, m in self.rows(boxes):
                there[side][r] |= m
        return [i for i, q in enumerate(self.lies) if i not in group.all and any(there[side][r] & m for side in (0, 1) for r, m in q[side])]

    def ways(self, group):
        """[(angle of the head, what its place is off the raster in x and y, by row the cells where its origin may lie, by row those beyond the outline that it may take)]"""
        head, there = self.parts[group.head], self.edge(group.head)
        if not there:
            return [((head.angle + turn) % 360, (0, 0), None, None) for turn in (0, 90, 180, 270)]
        out, body, far, ways = *there, []
        for a, b in self.edges:
            k = 0 if a[1] == b[1] else 1  # it runs along x or along y; places along others are not looked for
            if a[k] == b[k] or a[1 - k] != b[1 - k]:
                continue
            to = self.outward(a, b)
            turn = math.degrees(math.atan2(out[1], out[0]) - math.atan2(to[1], to[0]))
            own = [turned(q, turn)[k] for q in body]
            low, high = min(a[k], b[k]) - min(own), max(a[k], b[k]) - max(own)  # there its body lies along this piece of the edge
            at = a[1 - k] + far * to[1 - k]
            line, start = math.floor((at - (self.y0, self.x0)[k]) / CELL), (self.x0, self.y0)[k]
            first, last = math.ceil((low - start) / CELL), math.floor((high - start) / CELL)
            edge = round((a[1 - k] - (self.y0, self.x0)[k]) / CELL)
            if first > last or not 0 <= line < (self.w if k else self.h):
                continue
            off = [0, 0]
            off[1 - k] = at - (self.y0, self.x0)[k] - line * CELL
            if k:
                rows = [1 << line if first <= r <= last else 0 for r in range(self.h)]
                outer = [self.bits(edge - 1, self.w) if to[0] > 0 else self.bits(0, edge + 1)] * self.h
            else:
                rows = [self.bits(first, last + 1) if r == line else 0 for r in range(self.h)]
                outer = [self.full if (r >= edge - 1 if to[1] > 0 else r <= edge) else 0 for r in range(self.h)]
            ways.append(((head.angle + turn) % 360, off, rows, outer))
        return ways

    def places(self, group, few=FEW, soft=True):
        """[Place] for a group, the best first: at any of four angles all over the board, of what stands at its edge along that. soft: also where small parts of others lie"""
        head, found, now, ours = self.parts[group.head], [], self.now(group), set(group.all)
        tries = [(0, group.all, ours)] + [(1, [group.head], ours)] * (len(group.all) > 1) + [(2, [group.head], self.small() | ours)] * soft
        if soft and self.edge(group.head):  # the edge is soon full of plugs
            tries.append((3, [group.head], {i for i, p in enumerate(self.parts) if not p.locked} | ours))
        for how, shown, but in tries:
            taken = {}
            for angle, off, rows, outer in self.ways(group):
                free, shapes, turn = rows, [[], []], angle - head.angle
                for i in shown:
                    p = self.parts[i]
                    x, y = turned((p.x - head.x, p.y - head.y), turn)
                    for all_, one in zip(shapes, self.shape(i, (x + off[0], y + off[1], p.angle + turn))):
                        all_ += one
                for side, boxes in enumerate(shapes):
                    if boxes:
                        if outer or side not in taken:
                            taken[side] = self.taken(side, but, outer)
                        more = self.free(taken[side], boxes)
                        free = [a & b for a, b in zip(free, more)] if free else more
                pulls = [[*q[:4], *(q[k] + off[k % 2] for k in range(4, 8))] for q in self.pulls(group, angle)]
                found += [Place(mm, x + off[0], y + off[1], angle, how, ()) for mm, x, y in self.best(free, pulls, max(few, 3), self.spread(group))] if free else []
        return self.picked(group, found, now, few)

    def edge(self, i):
        """(unit vector outward, corners of its body as seen from its origin, how far out that is) at the edge of the board that a part stands at, None if it doesn't: a plug or switch near to it,
        others that hang over it"""
        p, found = self.parts[i], []
        body = [self.at(i, q) for side, line in self.yards[i] if side == p.side for q in line]
        near = [(a, b) for a, b in self.edges if body and segment_near(a, b, body, REACHES)]
        if not near or not (is_connector(p) or p.letters in ('SW', 'S') or not all(map(self.within, body))):
            return None
        box = [f(q[k] for q in p.body) for f in (min, max) for k in (0, 1)] if p.body else (0, 0, 0, 0)
        mouth = mating.mouth(f'{p.name} {p.value}', (p.x, p.y), p.angle, [(q.number, at) for q, at in zip(p.pads, self.pads[i])], box, self.edges)
        for a, b in near:  # that its mouth looks to, if that is known, and of these the one it reaches farthest over
            out = self.outward(a, b)
            looks = mouth.kind == 'side' and out[0] * mouth.ways[0][0] + out[1] * mouth.ways[0][1] > 0.9
            found.append((looks, max((x - a[0]) * out[0] + (y - a[1]) * out[1] for x, y in body), out, [(x - p.x, y - p.y) for x, y in body], (p.x - a[0]) * out[0] + (p.y - a[1]) * out[1]))
        return max(found)[2:]

    def within(self, at):
        """Whether a point lies on the board"""
        return sum((p[1] > at[1]) != (q[1] > at[1]) and at[0] < (q[0] - p[0]) * (at[1] - p[1]) / (q[1] - p[1]) + p[0] for p, q in self.edges) % 2 == 1

    def outward(self, a, b):
        """Unit vector away from the board at a piece of its outline"""
        d = math.dist(a, b) or 1
        out = (b[1] - a[1]) / d, (a[0] - b[0]) / d
        return (-out[0], -out[1]) if self.within(((a[0] + b[0]) / 2 + out[0] / 100, (a[1] + b[1]) / 2 + out[1] / 100)) else out

    def lines_of(self, group, place=None):
        """[(net, point, point)]: the straight lines of a group's nets, with its head at that place"""
        head, ours, out = self.parts[group.head], set(group.all), []
        x, y, angle = place[1:4] if place else (head.x, head.y, head.angle)
        for net in {n for i in group.all for n in self.parts[i].nets if n in self.lines}:
            points = []
            for i, *at in self.lines[net]:
                if i in ours:
                    u, v = turned((at[0] - head.x, at[1] - head.y), angle - head.angle)
                    at = x + u, y + v
                points.append(tuple(at))
            out += [(net, *q) for q in tree(list(dict.fromkeys(points)))]
        return out

    def crossed(self, group, place=None):
        """How many lines cross those of a group"""
        own = self.lines_of(group, place)
        nets = {n for n, *_ in own}
        return crossings(own, [q for n, v in self.trees.items() if n not in nets for q in v]) + crossings(own, own) // 2

    def beside(self, group, place):
        """The chip or plug nearest to a place"""
        x0, y0, x1, y1 = self.box(group.head, place[1:4])
        gap = lambda b: math.hypot(max(b[0] - x1, x0 - b[2], 0), max(b[1] - y1, y0 - b[3], 0))
        return min((g.head for g in self.groups if g.head != group.head and any(n in self.lines for n in self.parts[g.head].nets)), key=lambda i: gap(self.box(i)), default=None)


# ---- in words

def read(api):
    """What `Lie` takes, of a board that KiCad has open"""
    progress.at('reading how the parts lie')
    try:
        parts = listed(api)
        planes = planes_of(api, outline_area(api, [p.item for p in parts]))
        text, parts, told = placement(api, lambda p: True, known=(*roles_on(api, parts), parts))
    except ValueError as e:
        raise Problem(str(e)) from None
    _, ground, supply = supplies(parts, planes)
    return text, parts, told, ground | supply


def say(lie, group, place):
    """Where a place is, in words"""
    turn, near = round(place.angle - lie.parts[group.head].angle) % 360, lie.beside(group, place)
    return f'{place.x:.2f},{place.y:.2f}'.replace('.00', '') + f' turned by {turn}' * bool(turn) + f', beside {lie.parts[near].ref}' * (near is not None)


def fit(lie, group, place):
    small = some([lie.parts[i].ref for i in place.over])
    return ('', '; its small parts do not fit there as they lie', f'; {small} would have to give way', f'; only if {small} went elsewhere')[place.how]


def badly(lie, fix=()):
    """([(mm saved, Group, mm now, Place, why it is bound or '')] of those that are worth moving, the same of those that the person decides about), the worst first"""
    ours, theirs = [], []
    for g in lie.groups:
        p, now = lie.parts[g.head], lie.now(g)
        if now < LEAST * lie.length or not (found := lie.places(g, 1)) or now - found[0].mm < max(LEAST * lie.length, SHARE * now):
            continue
        why = 'locked' if p.locked else 'to stay' if any(fnmatch.fnmatchcase(p.ref, x) for x in fix) else 'at the edge, and looked for along it only' if lie.edge(g.head) else 'a plug or module' if is_plug(p) else ''
        (theirs if why else ours).append((now - found[0].mm, g, now, found[0], why))
    return tuple(sorted(x, key=lambda x: -x[0]) for x in (ours, theirs))


def measure(board, fix=()):
    """Lines about the placement as it lies"""
    lie = Lie(*read(board.api))
    parts, every = lie.parts, [x for v in lie.trees.values() for x in v]
    if not every:
        raise Problem('no line joins two parts on the board')
    progress.at('looking for better places, part by part')
    out = [f'{len(lie.lines)} lines, {lie.length:.0f} mm by the half perimeters of their boxes; straight, they cross {crossings(every, every) // 2} times. Left out: {len(lie.silent)} supplies and grounds'
           + (f', and {n} parts beside the board' if (n := sum(not on and bool(p.pads) for on, p in zip(lie.on, parts))) else '')]
    ours, theirs = badly(lie, fix)
    for title, of in (('STANDS BADLY FOR ITS LINES, what each would save if it alone stood elsewhere:', ours),
                      ('BOUND, or a plug: where these stand is the person\'s decision. Tell them:', theirs)):
        out += [title] * bool(of)
        for gain, g, now, place, why in of[:MOST]:
            out.append(f'  {parts[g.head].ref}' + f' and {len(g.all) - 1} small parts' * (len(g.all) > 1) + f' ({why})' * bool(why) + f': {len(lie.pulls(g, 0))} lines, {now:.0f} mm; {place.mm:.0f} at {say(lie, g, place)}: '
                       f'{gain:.0f} less, {gain / lie.length:.1%} of all; crossings {lie.crossed(g)} -> {lie.crossed(g, place)}{fit(lie, g, place)}')
        out += [f'  and {len(of) - MOST} more that would save less: {some([parts[x[1].head].ref for x in of[MOST:]])}'] * (len(of) > MOST)
    out.append('`kc place --where PART` shows places to choose from. Straight lines know nothing of loops, heat, noise, height or the case' if ours or theirs else
               f'No part alone would save {LEAST:.1%} of all lines and {SHARE:.0%} of its own elsewhere')
    return out


def chosen(lie, ref):
    head = next((i for i, p in enumerate(lie.parts) if p.ref == ref), None)
    if head is None or not lie.on[head]:
        raise Problem(f'no part {ref!r} on the board' + ('' if head is None else ': it lies beside it'))
    group = next((g for g in lie.groups if g.head == head), Group(head, [head]))
    if not lie.pulls(group, 0):
        raise Problem(f'{ref} has no line to another part but supplies and ground: nothing here says where it should be')
    return group


def offers(board, ref):
    """(the lines to tell, the Lie, the Group, [Place]) of the places a part could go to"""
    lie = Lie(*read(board.api))
    progress.at('looking for places')
    group = chosen(lie, ref)
    p, now, ours = lie.parts[group.head], lie.now(group), set(group.all)
    places, to = sorted(lie.places(group), key=lambda q: q.mm), collections.Counter()
    for net in {n for i in ours for n in lie.parts[i].nets if n in lie.lines}:
        to.update({lie.parts[i].ref for i, *_ in lie.lines[net] if i not in ours} if any(i in ours for i, *_ in lie.lines[net]) else ())
    out = [f'{ref} at {p.x:g},{p.y:g}' + (f' with {some(sorted((lie.parts[i].ref for i in ours - {group.head}), key=natural))}' if len(ours) > 1 else '') +
           f': {len(lie.pulls(group, 0))} lines, {now:.0f} mm, {lie.crossed(group)} crossings; to {some([f"{r} ({n})" for r, n in to.most_common(6)])}']
    if p.locked:
        out.append(f'{ref} is locked: the person wants it there')
    if lie.edge(group.head):
        out.append('it stands at the edge: places along that only, as far out as now')
    for k, q in enumerate(places, 1):
        out.append(f'  {k}. {say(lie, group, q)}: {q.mm:.0f} mm ({q.mm - now:+.0f}), {lie.crossed(group, q)} crossings{fit(lie, group, q)}')
    if not places:
        return [*out, 'NO FREE PLACE for it elsewhere'], lie, group, places
    if places[0].mm > (1 - SHARE) * now:
        out.append('it stands well: nowhere would its lines be much shorter')
    nets = {n for i in ours for n in lie.parts[i].nets if n in lie.lines}
    if laid := len({t.net.name for t in board.api.get_tracks()} & nets):
        out.append(f'{laid} of its lines are laid already. Tracks are not looked at here: what lies at the new place shows when it goes there')
    k, q = min(enumerate(places, 1), key=lambda x: (x[1].how > 1, x[0]))
    out.append(f"""Nothing was changed. Ask the person which, then for place {k}, as one undo step:
  kc py <<'EOF'
  from kicad_agent.where import go
  go(pcb, {ref!r}, {q.x:g}, {q.y:g}, {q.angle:g}{', alone=True' * bool(q.how)})
  EOF""" + f"\nand `kc place --at {ref}{' --unroute' * bool(laid)}` finds places for its small parts there" * (len(ours) > 1))
    return out, lie, group, places


def go(board, ref, x, y, angle, alone=False):
    """Puts a part there, and all that belongs to it as it lies to the part now, but if `alone`"""
    lie = Lie(*read(board.api))
    group = chosen(lie, ref)
    head = lie.parts[group.head]
    with board.edit(f'Move {ref} to {x:g},{y:g}') as e:
        for i in [group.head] if alone else group.all:
            p = lie.parts[i]
            u, v = turned((p.x - head.x, p.y - head.y), angle - head.angle)
            e.move(p.ref, to=(x + u, y + v), angle=(p.angle + angle - head.angle) % 360)


def offered(s, ref, picture=False):
    """What `kc place --where` tells, for the project of Session `s`"""
    out, lie, group, places = offers(s.pcb, ref)
    if not picture or not places:
        return out
    from . import place, route
    from .look import cut
    with route.new_plan(s.project, place.ROOT) as (number, d):
        copy = f'{d}/{os.path.basename(s.project)}'
        route.copied(s, copy)
        head = lie.parts[group.head]
        body = max((line for side, line in lie.yards[group.head] if side == head.side), key=len, default=None) or [(-1, -1), (1, -1), (1, 1), (-1, 1)]
        marks = [(in_board(p.item, p.body), p.ref, i == group.head, p.side) for i, p in enumerate(lie.parts) if p.body and p.pads and p.ref]
        marks += [([lie.at(group.head, q, p[1:4]) for q in body], str(k), True, head.side) for k, p in enumerate(places, 1)]
        progress.at('drawing the picture')
        with route.opened(copy, d) as c:
            route.drawn(c, [], [], (), f'{d}/where', marks)
        xs, ys = zip(*(p for e in lie.edges for p in e))
        box, scale = cut(f'{d}/where.pdf', (min(xs) - ROUND, min(ys) - ROUND, max(xs) + ROUND, max(ys) + ROUND), 1600, f'{d}/where.png')
    return [*out, f'{d}/where.png\n  the places by their numbers, {"violet" if head.side else "green"}, {ref} as it stands too; the others grey']
