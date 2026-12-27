"""What a person should know of a plan of `kc route` besides its lines: what it does to planes, and on which part its open lines hang."""
import collections
import math

from kipy.proto.board import board_types_pb2 as bt

from .board import layer_name
from .boardio import flat
from .facts import names as some, short
from .room import Area, sides

MM = 1e6
SLOT = 5  # mm: shorter ones in a plane are not worth a word
MANY = 3  # open lines on one part, and half of all


def fills(board, planes):
    """{(layer, net): [Area]}: the pieces of its zones on these layers (In1), as they are filled"""
    out = collections.defaultdict(list)
    for z in board.get_zones():
        if z.proto.type == bt.ZT_COPPER and z.net and z.net.name:
            for layer, polygons in z.filled_polygons.items():
                if layer_name(layer).removesuffix('.Cu') in planes:
                    out[layer, z.net.name] += [Area([side for line in (p.proto.outline, *p.proto.holes) for side in sides(flat(line))]) for p in polygons]
    return out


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


def hang_on(lines, pads):
    """A line about the part that most of these open lines have in common, None if there is none. lines: [Edge]; pads: {id: PadOf}.
    An end on a track counts for no part"""
    ends = [[p.part for x in (e.start, e.end) if (p := pads.get(x.item.value))] for e in lines]
    count = collections.Counter(part.ref for two in ends for part in {q.ref: q for q in two}.values())
    if not count:
        return None
    ref, n = min(count.items(), key=lambda c: (-c[1], len(next(q for two in ends for q in two if q.ref == c[0]).pads)))  # of two alike the smaller: it is moved more easily
    if n < MANY or n * 2 < len(lines):
        return None
    mine = [(e, two) for e, two in zip(lines, ends) if ref in {q.ref for q in two}]
    far = collections.Counter(q.ref for _, two in mine for q in two if q.ref != ref)
    mean = sum(e.length.value_nm for e, _ in mine) / len(mine) / MM
    other, m = max(far.items(), key=lambda c: c[1], default=('', 0))
    return (f'{ref} has {n} of the {len(lines)} open lines, {mean:.0f} mm as the crow flies on average' + (f', {"all" if m == n else m} to {other}' if m * 2 >= n else '') +
            f'. If it can stand elsewhere, moving it (`kc place --at {ref}`) may do more than more time or tracks through a plane')
