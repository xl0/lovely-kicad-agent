"""`kc route --swap`: which net takes which pad, where a part's pads may be exchanged (an FPGA's balls). What runs on the copy before the router
goes on as always (`route.lay_open`).

Lines that have their pads given beforehand get in each other's way in front of a BGA: the order is the jam, not the room. So first each pad is
led out to any place on a ring around the part, without a name: nothing is in the wrong order then. Then the lines take any of these ends, one
each. In the end all is free to change once more. Pads that need a via to a zone go first: those have no other place.
Where there is no such field of pads on the surface, the lines go right to them (`ring`).

The router knows it as `swap NET FIRST LAST`: the net may end at any pad whose obstacles have such a number, and each pad has its own."""
import collections
import fnmatch
import math

from kipy.board_types import BoardLayer, Net, Pad, Track, Via
from kipy.geometry import Angle, Vector2

from .boardio import PAD, TRACK, VIA
from .facts import names as some
from .schematic import natural
from .session import Problem

MM = 1e6
RING, PITCH = 3.0, 0.4  # mm: how far outside the pads the ends are, and how far from each other
NEAR = 14  # mm around the part: a net that stays within goes out with the pads
END = 0.4  # mm: the last piece of what leads out, where a line may join it
ASIDE, LANES = 0.8, 1.25  # mm: a part in series from the ring, and from the next one
LOOSE = 30  # mm: so much longer all may get for a while, in the end (`loose` in router.cpp)
PAD_, LINE, OUTLET, FAR, PLUG, BEHIND = (k * 1000000 for k in range(2, 8))  # numbers of what is no net of the board: a pad (+ which one), all of them, ...
ANY = 9999  # the cluster of the ends or pads that a line may choose from


def asked(text, fix, names, parts):
    """[(net names, pads)] of --swap, a group each, and the part. PART[:NETS][=PADS], NETS and PADS with commas and *. fix: nets and pads that stay"""
    groups, part, taken = [], None, {}
    for t in text:
        left, _, which = t.partition('=')
        ref, _, nets = left.partition(':')
        if ref not in parts:
            raise Problem(f'--swap: no part {ref!r} on the board')
        if part and part.ref != ref:
            raise Problem('--swap: one part at a time')
        part = parts[ref]
        there = collections.defaultdict(list)
        for p in part.pads:
            there[p.net].append(p)
        fits = lambda n: not nets or any(fnmatch.fnmatchcase(n, q) or fnmatch.fnmatchcase(n.split('/')[-1], q) for q in nets.split(','))
        stays = {p.id for n, ps in there.items() for p in ps if any(fnmatch.fnmatchcase(x, q) for q in fix for x in (p.number, n, n.split('/')[-1]))}
        mine = sorted((n for n in names if n in there and fits(n) and not any(p.id in stays for p in there[n])), key=natural)
        if not mine:
            raise Problem(f'--swap {t}: none of the nets to lay is there')
        if more := [n for n in mine if len(there[n]) > 1]:
            raise Problem(f'--swap {t}: {some(more)}: on several pads of {ref}')
        pads = [there[n][0] for n in mine]
        if which:
            wanted = which.split(',')
            free = lambda p: p.id not in stays and (not p.net or p.net in mine or p.net.startswith('unconnected-'))
            pads = [p for p in part.pads if p.number in wanted or free(p) and any(fnmatch.fnmatchcase(p.number, q) for q in wanted)]  # with a * those that can be had
            if none := [q for q in wanted if not any(fnmatch.fnmatchcase(p.number, q) for p in part.pads)]:
                raise Problem(f'--swap {t}: {ref} has no pad {some(none)}')
        if len(pads) < len(mine):
            raise Problem(f'--swap {t}: {len(mine)} nets for {len(pads)} pads')
        for p in pads:
            if which and not free(p):
                raise Problem(f'--swap {t}: pad {p.number} ({p.net or "no net"}) is not to be exchanged')
            if taken.setdefault(p.id, t) != t:
                raise Problem(f'--swap: pad {p.number} is in two groups')
        groups.append((mine, pads))
    return groups, part


class Swap:
    """text(nets, as_net): the board as the router reads it. route(name, text, share of the seconds, whether many tries with a thread each or few with
    several, how much of the time is to better what is laid, options): the lines of the best result. lattice: `route.lattice`"""

    def __init__(self, board, groups, part, names, plugged, series, rules, layers, lattice, text, route):
        self.board, self.part, self.names, self.plugged, self.rules, self.layers, self.text, self.route = board, part, names, plugged, rules, layers, text, route
        lines_of = {n for nets, _ in groups for n in nets}
        self.series = {}  # net at the part: (the part in series, its pad there, its other pad)
        for q in series:
            if len(q.pads) != 2:
                raise Problem(f'--series: {q.ref} has not two pads')
            near = [p for p in q.pads if p.net in lines_of]
            if len(near) != 1:
                raise Problem(f'--series: {q.ref} is not between a net to exchange and another one')
            far = next(p for p in q.pads if p is not near[0])
            if far.net not in names:
                raise Problem(f'--series: {far.net}, behind {q.ref}, is to be laid too: name it')
            self.series[near[0].net] = q, near[0], far
        if len({(q.lib, q.side) for q in series}) > 1:
            raise Problem('--series: these are of several footprints, or on both sides: one kind at a time')
        # What lies there already: [(net, places of its ends, half its width, mm)]
        at = lambda p: (p.x / MM, p.y / MM)
        self.lying = [(x.net.name, [at(x.start), at(x.end)], x.width / MM / 2) for x in board.api.get_tracks()] + [(x.net.name, [at(x.position)], x.diameter / MM / 2) for x in board.api.get_vias()]
        self.begun = {p.id for p in part.pads if any(n == p.net and any(math.dist(e, p.at) < half(p) for e in ends) for n, ends, _ in self.lying)}
        if stuck := [f'{p} ({p.net})' for _, pads in groups for p in pads if p.id in self.begun]:
            raise Problem(f'--swap: tracks lie at {some(stuck)} already, which would be on the wrong pad then: take them up first, or --fix these')
        # Nets that go far from one pad of the part have no choice, but go out as the others do
        there, box = collections.defaultdict(list), None
        for q in board.parts():
            for p in q.pads:
                there[p.net].append(p)
        self.lattice = lattice(part)
        a = math.radians(part.angle)
        self.back = lambda x, y: (x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a))
        self.to = lambda u, v: (u * math.cos(a) + v * math.sin(a), v * math.cos(a) - u * math.sin(a))
        us, vs = zip(*(self.back(*p.at) for p in part.pads))
        self.box = box = min(us), min(vs), max(us), max(vs)
        near = lambda p: (lambda u, v: box[0] - NEAR < u < box[2] + NEAR and box[1] - NEAR < v < box[3] + NEAR)(*self.back(*p.at))
        behind = {far.net for _, _, far in self.series.values()}
        alone = [n for n in sorted(names - lines_of - behind) if sum(p.part.ref == part.ref for p in there[n]) == 1 and not all(map(near, there[n]))]
        self.groups = [*groups, *(([n], [p for p in there[n] if p.part.ref == part.ref]) for n in alone)]
        self.lines, self.free = lines_of | set(alone), groups
        self.local = {n for n in names - self.lines - behind if all(map(near, there[n])) and any(p.part.ref == part.ref for p in there[n])}
        self.pads = [p for _, pads in self.groups for p in pads]
        self.number, self.span = {p.id: PAD_ + k for k, p in enumerate(self.pads)}, []  # of a pad; the first and last of a group
        for _, pads in self.groups:
            self.span.append(f'{self.number[pads[0].id]} {self.number[pads[-1].id]}')

    def sites(self, more=0):
        """{(column, row): place} between four pads, `more` rows beyond the part"""
        pitch, index, *_ = self.lattice
        u, v = self.box[:2]
        n, m = (max(k[i] for k in index) for i in (0, 1))
        return {(i, j): self.to(u + (i + 0.5) * pitch, v + (j + 0.5) * pitch) for i in range(-more, n + more) for j in range(-more, m + more)}

    # ---- pads that need a via

    def plug(self):
        """Vias for the pads of `plugged` nets at places among such pads only, where no line needs to go, one each as far as there is room; else two
        neighbours share one. [(net, 'via' or 'track', ...)], and the pads that are left"""
        pads = self.supplies = [p for p in self.part.pads if p.net in self.plugged and p.id not in self.begun and not p.item.padstack.drill.diameter.x]
        self.laid, self.shared = [], []
        if not pads or not self.lattice:
            self.left = pads
            return
        pitch, index, *_ = self.lattice
        where, ours, sites = {p.id: k for k, p in index.items()}, {p.id for p in pads}, self.sites()
        inner = {s for s in sites if all((q := index.get((s[0] + i, s[1] + j))) is None or q.id in ours or not q.net or q.net not in self.names and q.id not in {x.id for x in self.pads}
                                         for i in (0, 1) for j in (0, 1))}
        size = self.size(pads[0].net)
        inner = {s for s in inner if all(apart(sites[s], ends) >= size['via'] / 2 + r + size['gap'] for _, ends, r in self.lying)}
        near = lambda p: [s for i in (-1, 0) for j in (-1, 0) if (s := (where[p.id][0] + i, where[p.id][1] + j)) in inner]
        mates = lambda p: [q for i, j in ((1, 0), (-1, 0), (0, 1), (0, -1)) if (q := index.get((where[p.id][0] + i, where[p.id][1] + j))) and q.net == p.net]
        count = collections.Counter(p.net for p in pads)
        got = {}

        def put(p, seen):
            for s in near(p):
                if s not in seen:
                    seen.add(s)
                    if s not in got or put(got[s], seen):
                        got[s] = p
                        return True
        for p in sorted(pads, key=lambda p: (bool(mates(p)), -count[p.net], natural(p.number))):
            put(p, set())
        own = {p.id: s for s, p in got.items()}
        thin = 2 * (pitch / 2 - size['via'] / 2 - size['gap'])  # between two pads, with vias on both sides
        joined, self.left = set(), []
        for p in pads:
            if p.id in own:
                continue
            mate = next((q for q in mates(p) if q.id in own and q.id not in joined), None)
            if near(p) and mate and thin >= size['least']:
                joined.add(mate.id)
                self.shared.append((mate, p))
                self.laid.append((p.net, 'track', math.floor(min(thin, pitch / 4) * 1e3) / 1e3, mate.at, p.at))
            else:
                self.left.append(p)
        for s, p in got.items():
            self.laid += [(p.net, 'via', sites[s]), (p.net, 'track', max(size['least'], round(pitch / 4, 2)) if size['width'] > pitch / 4 else size['width'], p.at, sites[s])]

    def size(self, net):
        layer = self.layers[0 if self.part.side == 'front' else -1]
        s, g = self.rules.size(self.rules.group[net], layer), self.rules.group[net]
        gap = max(self.rules.row(kind, g, (PAD, h, None), layer)[0] or 0 for kind in (TRACK, VIA) for h in (g, self.rules.group.get(self.groups[0][0][0], g)))
        return dict(width=(s.track_width.opt or s.track_width.min) / MM, least=max(s.track_width.min / MM, 0.1), via=(s.via_diameter.opt or s.via_diameter.min) / MM,
                    drill=(s.via_drill.opt or s.via_drill.min) / MM, gap=gap)

    # ---- places for parts in series

    def places(self):
        """[(x, y, angle)] for as many parts as there are in series, beyond the ring, first pad to the part; near the way of their lines"""
        if not self.series:
            return []
        q, near, _ = next(iter(self.series.values()))
        a = math.radians(q.angle)
        flat = lambda x, y: ((x - q.at[0]) * math.cos(a) - (y - q.at[1]) * math.sin(a), (x - q.at[0]) * math.sin(a) + (y - q.at[1]) * math.cos(a))
        corners = [flat(*c) for c in q.hull()]
        half = [max(abs(c[k]) for c in corners) for k in (0, 1)]
        first = flat(*near.at)  # which way its first pad is
        long = 0 if abs(first[0]) > abs(first[1]) else 1
        x1, y1, x2, y2 = self.board.outline()
        moved = {s.item.id.value for s, *_ in self.series.values()}
        others = [o.hull() for o in self.board.parts() if o.item.id.value not in moved and (o.side == q.side or any(p.item.padstack.drill.diameter.x for p in o.pads))]
        others = [h for h in others if math.dist(h[0], self.part.at) < 60]
        u0, v0, u1, v1 = self.box
        out = RING + ASIDE + half[long]
        ends = [p.at for _, _, far in self.series.values() for r in self.board.parts() for p in r.pads if p.net == far.net and p.id != far.id]
        goal = tuple(sum(e[k] for e in ends) / len(ends) for k in (0, 1)) if ends else self.part.at
        spots = []
        for side, (du, dv) in enumerate(((0, -1), (1, 0), (0, 1), (-1, 0))):
            along = (u0 - RING, u1 + RING) if du == 0 else (v0 - RING, v1 + RING)
            for k in range(int((along[1] - along[0]) / 0.2) + 1):
                t = along[0] + 0.2 * k
                mid = self.to(t, (v0 if dv < 0 else v1) + dv * out) if du == 0 else self.to((u0 if du < 0 else u1) + du * out, t)
                dx, dy = self.to(du, dv)
                body = [(mid[0] + i * half[long] * dx - j * half[1 - long] * dy, mid[1] + i * half[long] * dy + j * half[1 - long] * dx) for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
                if all(x1 + 0.5 < x < x2 - 0.5 and y1 + 0.5 < y < y2 - 0.5 for x, y in body) and not any(cross(body, h) for h in others):
                    inward = math.degrees(math.atan2(dy, -dx))  # its first pad points to the part
                    spots.append((math.dist(mid, goal), side, t, mid, round((inward - math.degrees(math.atan2(-first[1], first[0]))) % 360, 3)))
        got = []
        for d, side, t, mid, angle in sorted(spots):
            if len(got) < len(self.series) and all(s != side or abs(t - o) >= 2 * half[1 - long] + LANES for s, o, *_ in got):
                got.append((side, t, mid, angle))
        if len(got) < len(self.series):
            raise Problem(f'--series: room for {len(got)} of {len(self.series)} parts beside {self.part.ref}, {RING + ASIDE:g} mm from its pads')
        return [(*mid, angle) for _, _, mid, angle in got]

    def move(self, where):
        """The parts in series to these places: {ref: (x, y, angle)}"""
        items = []
        for q, *_ in self.series.values():
            x, y, angle = where[q.ref]
            q.item.position, q.item.orientation = Vector2.from_xy(round(x * MM), round(y * MM)), Angle.from_degrees(angle)
            items.append(q.item)
        if items:
            self.board.api.update_items(items)

    # ---- the three searches

    def run(self):
        """Fills `nets_at`, `paths` and `laid`. Returns {ref of a part in series: (x, y, angle)}"""
        self.plug()
        spots = self.places()
        self.parts = [q for q, *_ in self.series.values()]
        self.move(dict(zip((q.ref for q in self.parts), spots)))
        # Pins through the board and pads in a row are reached from anywhere: there the way over the ring only costs
        self.ring = bool(self.series or self.lattice and not any(p.item.padstack.drill.diameter.x for p in self.pads))
        self.led, self.near_by, self.bare, self.got, self.spot_of, self.lines_laid = {}, collections.defaultdict(list), [], {}, {}, collections.defaultdict(list)
        if self.ring or self.left:
            self.outwards()
        if self.ring:
            self.inwards()
        where = {self.series[n][0].ref: spots[k] for n, k in self.spot_of.items()}
        self.move(where)
        self.settle()
        return where

    def outwards(self):
        """Each pad to any end on the ring, the nets that stay near as they are, and pads that still need a via to one: `led` {pad id: corners outwards}"""
        numbers = self.number | {p.id: PLUG + k for k, p in enumerate(self.left)}
        text = self.head(self.text(self.local, numbers))
        rows = [f'net {i} {self.widest} pad_{p}' for p in (*self.pads, *self.left) for i in (numbers[p.id],)]
        u0, v0, u1, v1 = self.box
        steps = lambda a, b: [a - RING + t * PITCH for t in range(int((b - a + 2 * RING) / PITCH + 1e-6) + 1)]
        ring = [self.to(*q) for q in sorted({(u, v) for u in steps(u0, u1) for v in (v0 - RING, v1 + RING)} | {(u, v) for v in steps(v0, v1) for u in (u0 - RING, u1 + RING)})]
        term = lambda i, cluster, on, at: f'term {i} {cluster} {on} {at[0]:.5f} {at[1]:.5f} 0'
        for p in self.pads:
            rows += [term(numbers[p.id], 0, self.on(p), p.at)] + [term(numbers[p.id], 1, 1 << l, q) for q in ring for l in self.routable]
        if self.left:
            over = [l for l in self.routable if l != self.own]
            if not over or not self.lattice:
                raise Problem(f'no place for the vias of {some(map(str, self.left))}: --plug takes a part with a grid of pads, and a second layer for tracks')
            for p in self.left:
                rows += [term(numbers[p.id], 0, self.on(p), p.at)] + [term(numbers[p.id], 1, 1 << over[-1], q) for q in self.sites(3).values()]
        result = self.route('pads', text + '\n'.join([*rows, *self.copper()]) + '\n', 0.2, True, 0.3)
        by_number = {str(numbers[p.id]): p for p in (*self.pads, *self.left)}
        for w in result:
            p = by_number.get(w[1]) if len(w) > 1 else None
            if p and int(w[1]) >= PLUG:
                if w[0] == 'track':
                    self.laid.append((p.net, 'track', float(w[3]), (float(w[4]), float(w[5])), (float(w[6]), float(w[7])), self.on_layers.index(w[2])))
                elif w[0] == 'via':
                    self.laid.append((p.net, 'via', (float(w[4]), float(w[5]))))
                elif w[0] == 'open':
                    self.bare.append(p)
            elif w[0] == 'laid' and p:
                c = corners(w)
                self.led[p.id] = c if math.dist(self.place(c[0]), p.at) < math.dist(self.place(c[-1]), p.at) else c[::-1]
            elif w[0] == 'laid':
                self.near_by[w[1]].append(' '.join(w[2:]))

    def inwards(self):
        """The lines to the ends, those with a part in series to the far side of any: `got` {net: pad id}, `spot_of` {net at the part: place of its part}"""
        numbers = {p.id: LINE for p in self.pads}
        for k, q in enumerate(self.parts):
            for p in q.pads:
                numbers[p.id] = (BEHIND if p.net in self.series else FAR) + k
        text = self.head(self.text(self.names - set(self.series), numbers))
        width, via, drill = map(float, self.sizes[self.widest])
        rows = [f'net {i} {self.widest} {what}' for i, what in ((LINE, 'pads'), (OUTLET, 'led_out'), *((i, f'pad_{i - PAD_}') for i in self.number.values()),
                                                               *((i + k, q.ref) for k, q in enumerate(self.parts) for i in (BEHIND, FAR)))]
        xy = lambda c: '{:.5f} {:.5f}'.format(*self.place(c))
        for i, c in self.led.items():
            cells = [c[0]]
            for a, b in zip(c, c[1:]):
                n = max(abs(b[0] - a[0]), abs(b[1] - a[1])) or 1
                cells += [(a[0] + (b[0] - a[0]) * k // n, a[1] + (b[1] - a[1]) * k // n, b[2]) for k in range(1, n + 1)]
            tail = max(0, len(cells) - 1 - round(END / self.step))  # on its last piece a line may join it
            tail = next(k for k in range(tail, len(cells)) if all(x[2] == c[-1][2] for x in cells[k:]))
            for k, (a, b) in enumerate(zip(cells, cells[1:])):
                if a[2] != b[2]:
                    rows += [f'obs {OUTLET} {self.every} b v {via / 2} 1 {xy(a)}', f'hole {xy(a)} {drill / 2} {self.h2h}']
                else:
                    rows.append(f'obs {self.number[i] if k >= tail else OUTLET} {1 << a[2]} b t {width / 2} 2 {xy(a)} {xy(b)}')
        number = lambda n: BEHIND + self.parts.index(self.series[n][0]) if n in self.series else self.nets[self.word(n)]
        for k, (nets, pads) in enumerate(self.groups):
            for i in map(number, nets):
                rows += [f'swap {i} {self.span[k]}'] + [f'term {i} {ANY} {1 << c[2]} {xy(c)} 0' for p in pads if p.id in self.led for c in (self.led[p.id][-1],)]
        now = {p.id: p.at for q in self.board.parts() if q.ref in {x.ref for x in self.parts} for p in q.pads}
        far_ones = [p for q in self.parts for p in q.pads if p.net not in self.series]
        far_pads = [(self.on(p), now[p.id]) for p in far_ones]
        for k, q in enumerate(self.parts):
            near = next(p for p in q.pads if p.net in self.series)
            rows.append('term {} 0 {} {:.5f} {:.5f} 0'.format(BEHIND + k, self.on(near), *now[near.id]))
        for _, _, far in self.series.values():
            i = self.nets[self.word(far.net)]
            rows += [f'swap {i} {FAR} {FAR + len(self.parts) - 1}'] + ['term {} {} {} {:.5f} {:.5f} 0'.format(i, ANY, on, *at) for on, at in far_pads]
        rows += [f'laid {i} {c}' for i, all_ in self.near_by.items() for c in all_]
        result = self.route('lines', text + '\n'.join([*rows, *self.copper()]) + '\n', 0.5, False, 0.2)
        end = {c[-1]: i for i, c in self.led.items()}
        behind = {self.nets[self.word(far.net)]: n for n, (_, _, far) in self.series.items()}
        ending = {}
        far_cells = [self.cell(at) for _, at in far_pads]
        for w in result:
            if w[0] != 'laid':
                continue
            c = corners(w)
            self.lines_laid[w[1]].append(' '.join(w[2:]))
            for e in (c[0], c[-1]):
                if e in end:
                    ending[w[1]] = end[e]
                if w[1] in behind and far_cells:
                    k = min(range(len(far_cells)), key=lambda k: math.dist(far_cells[k], e[:2]))
                    if math.dist(far_cells[k], e[:2]) * self.step < half(far_ones[k]) and self.reaches(e[2], k):
                        self.spot_of[behind[w[1]]] = k
        spare = [k for k in range(len(self.parts)) if k not in self.spot_of.values()]
        for n in self.series:
            if n not in self.spot_of:
                self.spot_of[n] = spare.pop(0)
        for nets, _ in self.groups:
            for n in nets:
                i = str(BEHIND + self.spot_of[n] if n in self.series else self.nets[self.word(n)])
                if i in ending:
                    self.got[n] = ending[i]
                self.lines_laid[n] = self.lines_laid.pop(i, [])

    def reaches(self, layer, k):
        """Whether the far pad of the part at place k is on this layer"""
        return self.on(next(p for p in self.parts[k].pads if p.net not in self.series)) >> layer & 1

    def settle(self):
        """All together, each line free to take another pad: `nets_at` {pad number: net}, `paths` [(net, corners)]"""
        text = self.head(self.text(self.names, self.number))
        rows = [f'net {i} {self.widest} pad_{i - PAD_}' for i in self.number.values()]
        laid = [(self.nets.get(self.word(n)) if n in self.lines else n, corners(['', '', *c.split()])) for n, all_ in self.lines_laid.items() for c in all_]
        for k, (nets, pads) in enumerate(self.groups):
            for n in nets:
                i = self.nets[self.word(n)]
                rows += [f'swap {i} {self.span[k]}'] + ['term {} {} {} {:.5f} {:.5f} 0'.format(i, ANY, self.on(p), *p.at) for p in pads]
                if n in self.got:
                    laid.append((i, self.led[self.got[n]]))
        text += '\n'.join([*rows, *self.copper()]) + '\n'
        if not self.ring:
            laid = [(w[1], corners(w)) for w in self.route('straight', text, 0.6, False, 0.2) if w[0] == 'laid']
        text += ''.join(f'laid {i} {len(c)} ' + ' '.join(f'{x} {y} {l}' for x, y, l in c) + '\n' for i, c in laid)
        result = self.route('all', text, 0.3, True, 0.85, 'gentle=1', f'loose={LOOSE}')
        name = {self.nets[self.word(n)]: n for n in self.names}
        cells = [(self.cell(p.at), p) for p in self.pads]
        at, self.paths = {}, []
        for w in result:
            if w[0] == 'laid' and w[1] in name:
                self.paths.append((name[w[1]], ' '.join(w[2:])))
                if name[w[1]] in self.lines:
                    for e in (corners(w)[0], corners(w)[-1]):
                        q, p = min(cells, key=lambda x: math.dist(x[0], e[:2]))
                        if math.dist(q, e[:2]) * self.step < half(p) and self.on(p) >> e[2] & 1:
                            at[p.id] = name[w[1]]
        self.nets_at = {}
        for nets, pads in self.groups:  # who reached none takes the nearest of what is left to where it was
            spare = [p for p in pads if p.id not in at]
            was = {p.net: p for p in pads}
            for n in nets:
                if n not in at.values():
                    p = min(spare, key=lambda p: (p.net != n, math.dist(p.at, was[n].at) if n in was else 0))
                    spare.remove(p)
                    at[p.id] = n
            self.nets_at.update({p.number: at[p.id] for p in pads if p.id in at})

    def give(self):
        """The nets of `nets_at` to the pads on the board, which is a copy"""
        nets = {n.name: n for n in self.board.api.get_nets()}
        item = next(q for q in self.board.parts() if q.ref == self.part.ref).item
        for p in item.definition.items:
            if isinstance(p, Pad) and p.id.value in {x.id for x in self.pads}:
                p.net = nets[self.nets_at[p.number]] if p.number in self.nets_at else Net()
        self.board.api.update_items([item])

    def items(self):
        """What was laid for the pads that need a via"""
        nets, out = {n.name: n for n in self.board.api.get_nets()}, []
        nm = lambda p: Vector2.from_xy(round(p[0] * MM), round(p[1] * MM))
        for net, kind, *what in self.laid:
            if kind == 'via':
                size = self.size(net)
                item = Via()
                item.position, item.diameter, item.drill_diameter = nm(what[0]), round(size['via'] * MM), round(size['drill'] * MM)
            else:
                item = Track()
                item.width, item.start, item.end = round(what[0] * MM), nm(what[1]), nm(what[2])
                item.layer = BoardLayer.Value(f'BL_{self.on_layers[what[3] if len(what) > 3 else self.own]}_Cu')
            item.net = nets[net]
            out.append(item)
        return out

    def told(self, where):
        was = {p.number: p.net for p in self.pads}
        free = {p.number for _, pads in self.free for p in pads}
        new = {k: n for k, n in self.nets_at.items() if k in free}
        lines = [f'{self.part.ref}: {len(new)} nets chose among {len(free)} pads, {sum(was[k] == n for k, n in new.items())} keep theirs. PAD=NET: ' +
                 ' '.join(f'{k}={n}' for k, n in sorted(new.items(), key=lambda i: natural(i[0])))]
        if self.shut_in():
            lines.append(f'pads that nothing leads out of, with all the others: {some(self.shut_in())}')
        if self.laid or self.bare:
            alone = len(self.supplies) - 2 * len(self.shared) - len(self.bare)
            lines.append(f'{self.part.ref}, vias for {some(sorted(self.plugged))}: {alone} pads have one each' + (f', {len(self.shared)} pairs share one: ' + some([f'{a.number}-{b.number}' for a, b in self.shared], 30) if self.shared else '') +
                         (f'. NO PLACE for {some([p.number for p in self.bare])}' if self.bare else ''))
        if where:
            lines.append('parts in series, to be moved by the plan: ' + some([f'{r} to {x:.2f},{y:.2f} {a:g}°' for r, (x, y, a) in sorted(where.items(), key=lambda i: natural(i[0]))], 40))
        return lines

    def shut_in(self):
        return [p.number for p in self.pads if self.ring and p.id not in self.led]

    # ---- the router's text

    def head(self, text):
        """Reads what the added lines need from the first ones of it"""
        rows = [w for w in map(str.split, text.split('\n')) if w and w[0] in ('grid', 'layer', 'class', 'net', 'h2h')]
        self.step, self.x0, self.y0 = map(float, next(w for w in rows if w[0] == 'grid')[1:4])
        self.on_layers = [w[1] for w in rows if w[0] == 'layer']
        self.routable = [i for i, w in enumerate(w for w in rows if w[0] == 'layer') if w[2] == '1']
        self.every, self.own = (1 << len(self.on_layers)) - 1, 0 if self.part.side == 'front' else len(self.on_layers) - 1
        self.h2h = next(w[1] for w in rows if w[0] == 'h2h')
        self.nets, self.cls = ({w[3]: w[k] for w in rows if w[0] == 'net'} for k in (1, 2))
        self.sizes = {w[1]: w[2:5] for w in rows if w[0] == 'class'}
        self.widest = max((self.cls[x] for x in map(self.word, self.lines) if x in self.cls), key=lambda c: float(self.sizes[c][0]), default='0')  # class of what is led out
        return text

    word = staticmethod(lambda net: net.replace(' ', '_'))

    def place(self, c):
        return self.x0 + c[0] * self.step, self.y0 + c[1] * self.step

    def cell(self, p):
        return round((p[0] - self.x0) / self.step), round((p[1] - self.y0) / self.step)

    def on(self, p):
        """The layers of a pad, as a mask"""
        return self.every if p.item.padstack.drill.diameter.x else 1 << (0 if p.part.side == 'front' else len(self.on_layers) - 1)

    def copper(self):
        """What is laid for the pads that need a via, as obstacles of their nets"""
        out = []
        for n, kind, *what in self.laid:
            i, size = self.nets[self.word(n)], self.size(n)
            if kind == 'via':
                at = '{:.5f} {:.5f}'.format(*what[0])
                out += [f'obs {i} {self.every} b v {size["via"] / 2} 1 {at}', f'hole {at} {size["drill"] / 2} {self.h2h}']
            else:
                out.append('obs {} {} b t {} 2 {:.5f} {:.5f} {:.5f} {:.5f}'.format(i, 1 << (what[3] if len(what) > 3 else self.own), what[0] / 2, *what[1], *what[2]))
        return out


def corners(w):
    """Of a `laid` line, split"""
    return [tuple(map(int, w[i:i + 3])) for i in range(3, len(w), 3)]


def half(pad):
    """How far from its middle a track may end on it, mm"""
    size = pad.item.padstack.copper_layers[0].size
    return max(size.x, size.y) / 2 / MM + 0.1


def apart(p, ends):
    """From a place to a track or via"""
    (x, y), (u, v) = ends[0], ends[-1]
    dx, dy = u - x, v - y
    t = max(0, min(1, ((p[0] - x) * dx + (p[1] - y) * dy) / (dx * dx + dy * dy or 1)))
    return math.dist(p, (x + t * dx, y + t * dy))


def cross(one, other):
    """Whether two convex shapes, by their corners, lie on each other"""
    for a, b in ((one, other), (other, one)):
        for p, q in zip(a, a[1:] + a[:1]):
            n = q[1] - p[1], p[0] - q[0]
            low, high = zip(*((min(v), max(v)) for v in ([x * n[0] + y * n[1] for x, y in s] for s in (a, b))))
            if n != (0, 0) and (high[0] <= low[1] or high[1] <= low[0]):
                return False
    return True
