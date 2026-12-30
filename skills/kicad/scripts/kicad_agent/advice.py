"""What a person should know of a plan of `kc route` besides its lines: what it does to planes, and on which part its open lines hang."""
import collections
import heapq
import math

from kipy.board_types import Via
from kipy.proto.board import board_types_pb2 as bt

from .board import layer_name
from .boardio import PAD, VIA, flat
from .facts import names as some, short
from .room import Area, sides

MM = 1e6
CUT = 5  # mm of others' tracks in a supply's filled copper: less is not worth a word
SLOT = 5  # mm: shorter ones in a plane are not worth a word
MANY = 3  # open or long lines on one part, and half of all
HOP = 15  # mm of track between two vias of a line that steps over others, and back again
BALLS = 36  # pads in a grid from which on a part is taken for one that lines must get out from under
ROUND, FARTHER = 3, 20  # times the straight way and mm more than it: a long way round


def fills(board, planes):
    """{(layer, net): [Area]}: the pieces of its zones on these layers (In1), as they are filled"""
    out = collections.defaultdict(list)
    for z in board.get_zones():
        if z.proto.type == bt.ZT_COPPER and z.net and z.net.name:
            for layer, polygons in z.filled_polygons.items():
                if layer_name(layer).removesuffix('.Cu') in planes:
                    out[layer, z.net.name] += [Area([side for line in (p.proto.outline, *p.proto.holes) for side in sides(flat(line))]) for p in polygons]
    return out


def across(supplies, tracks):
    """(net, layer, whose track, mm of it) wherever one of these tracks lies in the filled copper of another net"""
    for (layer, net), there in supplies.items():
        for t in tracks:
            if not isinstance(t, Via) and t.layer == layer and t.net.name != net:
                (x, y), (u, v) = ((p.x / MM, p.y / MM) for p in (t.start, t.end))
                long = math.dist((x, y), (u, v))
                n = max(1, math.ceil(long / 0.5))
                if mm := sum(any(piece.has((x + (u - x) * (k + 0.5) / n, y + (v - y) * (k + 0.5) / n)) for piece in there) for k in range(n)) * long / n:
                    yield net, layer, t.net.name, mm


def lies_in(supplies, tracks):
    """{net: mm of its tracks in this copper of others}"""
    out = collections.Counter()
    for _, _, whose, mm in across(supplies, tracks):
        out[whose] += mm
    return out


def cuts(supplies, tracks, spared, usual):
    """A line about filled copper of supplies that tracks of others now cut. supplies: `fills` before, without ground. No rule check minds that; the volts and the heat do"""
    found = collections.defaultdict(lambda: [0, collections.Counter(), collections.Counter()])  # {net: [mm, by layer, by whose tracks]}
    for net, layer, whose, mm in across(supplies, tracks):
        found[net][0] += mm
        found[net][1][layer_name(layer)] += mm
        found[net][2][whose] += mm
    told = [(n, mm, by, whose) for n, (mm, by, whose) in sorted(found.items(), key=lambda x: -x[1][0]) if mm >= CUT]
    if not told:
        return []
    line = 'CUTS FILLED COPPER OF SUPPLIES, which no rule check minds: ' + '; '.join(
        f'{short(n)} {mm:.0f} mm ({", ".join(f"{k} {x:.0f}" for k, x in by.most_common(3))}; most of it by {some([short(w) for w, _ in whose.most_common(5)])})' for n, mm, by, whose in told[:6]) + (f'; and {len(told) - 6} nets more' if len(told) > 6 else '')
    left = [n for n, *_ in told if n not in spared]
    return [line + '. If it carries current: ' + (f'--spare {" ".join(short(n) for n in left[:6])} makes each mm there cost {usual} (NET=TIMES: another price); ' if left else 'a higher price, or --keep-off; ') + 'with --from and the number of this plan only the nets that cut them are laid anew. Then `kp drop` tells what is left']


def slots(before, after, tracks):
    """Lines about what these new tracks cut out of planes of other nets. before, after: `fills`"""
    out = []
    for (layer, net), there in sorted(before.items(), key=lambda x: (layer_name(x[0][0]), x[0][1])):
        cells, length = collections.defaultdict(set), 0
        for t in tracks:
            if t.layer == layer and t.net.name != net:
                (x, y), (u, v) = ((p.x / MM, p.y / MM) for p in (t.start, t.end))
                n = max(1, math.ceil(math.dist((x, y), (u, v)) / 0.5))
                for k in range(n):
                    p = x + (u - x) * (k + 0.5) / n, y + (v - y) * (k + 0.5) / n
                    if any(piece.has(p) for piece in there):
                        cells[round(p[0]), round(p[1])].add(t.net.name)
                        length += math.dist((x, y), (u, v)) / n
        # Tracks 1 mm from each other make one slot
        found, left = [], set(cells)
        while left:
            slot, edge = set(), [left.pop()]
            while edge:
                c = edge.pop()
                slot.add(c)
                near = {(c[0] + i, c[1] + j) for i in (-1, 0, 1) for j in (-1, 0, 1)} & left
                left -= near
                edge += near
            xs, ys = zip(*slot)
            found.append((math.dist((min(xs), min(ys)), (max(xs), max(ys))), (min(xs), min(ys), max(xs), max(ys)), set().union(*(cells[c] for c in slot))))
        if found and (longest := max(found, key=lambda s: s[0]))[0] >= SLOT:
            across, (a, b, c, d), whose = longest
            pieces = len(there), len(after.get((layer, net), ()))
            out.append(f'CUTS INTO THE PLANE of {short(net)} on {layer_name(layer)}: {length:.0f} mm of tracks lie in it; the longest slot is {across:.0f} mm across, x {a}..{c}, y {b}..{d}, of '
                       f'{some(sorted(map(short, whose)), 6)}; ' + (f'the plane falls into {pieces[1]} pieces, {pieces[0]} before' if pieces[1] > pieces[0] else 'the plane stays in one piece' if pieces[1] == 1 else
                                                                 f'the plane stays in {pieces[1]} pieces') + '. What runs over the slot on the next layer has no return under it there')
    return out


def hops(new, items, planned):
    """[(net, mm wide, vias, from, to, mm of track between)] of new lines at least twice as wide as those of most nets on the board (items) that change layers three times or more
    within HOP mm a time: it steps over thin ones that could go round it"""
    width = {}
    for x in items:
        if not isinstance(x, Via) and x.net.name:
            width[x.net.name] = max(width.get(x.net.name, 0), x.width / MM)
    usual = sorted(width.values())[len(width) // 2] if width else 0
    out = []
    for n in sorted({x.net.name for x in new} & planned):
        if width.get(n, 0) < 2 * usual:
            continue
        next_to, vias = collections.defaultdict(list), {}
        for x in new:
            if x.net.name == n:
                if isinstance(x, Via):
                    vias[x.position.x, x.position.y] = []
                else:
                    a, b = ((p.x, p.y) for p in (x.start, x.end))
                    next_to[a].append((b, x.length() / MM))
                    next_to[b].append((a, x.length() / MM))
        for v in vias:  # the vias that a track of at most HOP mm leads to, past no other
            queue, been = [(0, v)], {v}
            while queue:
                far, p = heapq.heappop(queue)
                if p in vias and p != v:
                    vias[v].append((far, p))
                    continue
                for q, mm in next_to[p]:
                    if q not in been and far + mm <= HOP:
                        been.add(q)
                        heapq.heappush(queue, (far + mm, q))
        rows, left = [], set(vias)
        while left:
            row, todo = [], [left.pop()]
            while todo:
                v = todo.pop()
                row.append(v)
                todo += [q for _, q in vias[v] if q in left]
                left -= {q for _, q in vias[v]}
            rows.append(row)
        for row in rows:
            if len(row) > 2:
                a, b = max(((p, q) for p in row for q in row), key=lambda x: math.dist(*x))
                out.append((n, width[n], len(row), *(tuple(c / MM for c in p) for p in sorted((a, b))), sum(far for v in row for far, _ in vias[v]) / 2))
    return out


def no_via_between(parts, rules, nets):
    """Lines about parts with their pads in a grid, as a BGA, where the via that a net class asks for fits nowhere between four of them: nothing gets out from under those.
    nets: those with open lines"""
    out = []
    for part in parts:
        pads = [p for p in part.pads if p.net in nets]
        if len(part.pads) < BALLS or not pads:
            continue
        pitch = min(math.dist(pads[0].at, q.at) for q in part.pads if q.id != pads[0].id)
        turned = math.radians(part.angle)
        way = [(pitch * math.cos(turned + k * math.pi / 2), -pitch * math.sin(turned + k * math.pi / 2)) for k in range(4)]
        within = [p for p in pads if all(any(math.dist((p.at[0] + x, p.at[1] + y), q.at) < 0.02 for q in part.pads) for x, y in way)]
        wants = collections.defaultdict(list)
        for p in within:
            g, layer = rules.group[p.net], rules.layers[0 if part.side == 'front' else -1]
            via = max(rules.size(g, x).via_diameter.opt or rules.size(g, x).via_diameter.min for x in rules.layers) / MM
            copper = p.item.padstack.copper_layers[0]
            size = max(copper.size.x, copper.size.y) / MM
            to_pad = pitch / math.sqrt(2) - size / 2 if copper.shape == bt.PSS_CIRCLE else (pitch - size) / math.sqrt(2)  # from the middle between four to a ball, or to a corner
            clear = rules.row(VIA, g, (PAD, g, None), layer)[0]
            most = 2 * (to_pad - clear)
            if most < via - 1e-6:
                wants[round(via, 3), round(size, 3), clear, round(most, 2)].append(p)
        for (via, ball, clear, most), ps in wants.items():
            out.append(f'NO VIA FITS BETWEEN THE PADS OF {part.ref}, {pitch:.3g} mm apart and {ball:g} wide: {len(ps)} of its lines ask for one of {via:g} mm, and {most:g} is the most with {clear:g} mm of '
                       'clearance. More time does not help: a net class, or a rule area at the part, with a smaller via and a hole that the fab drills')
    return out


def long_ways(pads, items, nets):
    """[(parts, mm straight, mm laid)] of those of these nets whose tracks go a long way round. Straight: the shortest tree over the net's pads"""
    of, laid, out = collections.defaultdict(list), collections.Counter(), []
    for p in pads:
        if p.net in nets:
            of[p.net].append(p)
    for x in items:
        if x.net.name in of and not isinstance(x, Via):
            laid[x.net.name] += x.length() / MM
    for n, mm in laid.items():
        first, *rest = of[n]
        near, straight = {k: math.dist(first.at, p.at) for k, p in enumerate(rest)}, 0
        while near:
            k = min(near, key=near.get)
            straight += near.pop(k)
            near = {i: min(far, math.dist(rest[k].at, rest[i].at)) for i, far in near.items()}
        if mm > ROUND * straight and mm > straight + FARTHER:
            out.append(([p.part for p in of[n]], straight, mm))
    return out


def hang_on(lines, what, nets):
    """A line about the part that most of these lines have in common, None if there is none. lines: [(parts at their ends, mm straight, mm laid or None)];
    nets: [refs of the parts on it] for each net of the plan: a board's main chip has most lines of any kind, and is not to blame for that"""
    lines = [({q.ref: q for q in two}, *mm) for two, *mm in lines]
    count = collections.Counter(ref for two, *_ in lines for ref in two)
    if not count:
        return None
    ref, n = min(count.items(), key=lambda c: (-c[1], len(next(two[c[0]] for two, *_ in lines if c[0] in two).pads)))  # of two alike the smaller: it is moved more easily
    if n < MANY or n * 2 < len(lines):
        return None
    mine = [x for x in lines if ref in x[0]]
    far = collections.Counter(r for two, *_ in mine for r in two if r != ref)
    other, m = max(far.items(), key=lambda c: c[1], default=('', 0))
    mean = lambda k: sum(x[k] for x in mine) / n
    return (f'{ref} has {n} of the {len(lines)} {what}, {mean(1):.0f} mm as the crow flies on average' + (f' and {mean(2):.0f} mm as laid' if mine[0][2] else '') + (f', {"all" if m == n else m} to {other}' if m * 2 >= n else '') +
            f'; it is on {sum(ref in x for x in nets)} of the {len(nets)} nets of this plan. If it can stand elsewhere, moving it (`kc place --at {ref}`) may do more than more time or tracks through a plane')
