"""Can it be plugged in? Which way a connector's mouth looks, and what stands before it. Plain numbers in mm, x right, y down, degrees as KiCad's: needs no KiCad.

The distances here are our judgement, no standard's: change them in this one place."""
import collections
import itertools
import math
import re

AHEAD = 10      # before the mouth: the plug and the fingers that hold it
FLAT = 15       # the same for a flat cable, which has to be led in straight and to bend
CABLE = 0.5     # a flat cable leaves its connector so high above the board
LIFT = 0.25     # and rises by so much for each mm further off, after the first two
LYING = 0.6     # what a flat cable that lies on the board passes over, all the way
NAIL = 3        # round a connector of a flat cable, for a finger nail at its latch: in front of some, behind others
LOW = 1         # parts under this are no matter where neither the connector's height nor its plug is known
BESIDE = 3      # round an upright connector, for the plug's body and the fingers

FLEX = re.compile(r'FFC|FPC|FLEX|Hirose_FH\d|WE_68[67]\d|68[67]1\d{8}', re.I)
UPRIGHT = re.compile(r'vertical|top.?entry|straight|pin_?header(?!.*horizontal)|HDR-TH.*-V|JST_\w+_BM?\d+B|[-_]BM\d+B|\bU\.FL|_UMPT|_LSHM|mezz|Tag-Connect|pogo', re.I)
SIDEWAYS = re.compile(r'horizontal|right.?angle|side.?entry|edge.?mount|JST_\w+_SM?\d+B|[-_]S(M\d\d)?\d*B-|USB|RJ-?45|8P8C|HDMI|D-?SUB|micro.?SD|SD.?card|barrel|DC-IN|DC-0\d|\bjack|PMODHost', re.I)
NO_PLUG = re.compile(r'jumper|test_?-?point|M\.2|PCIe|BUS_?PC|DIMM|module|mounting_?hole(?!s)|DIP-|socket_?strip', re.I)

Part = collections.namedtuple('Part', 'ref corners height why')  # corners: of its box on the board; height None: not known
Mouth = collections.namedtuple('Mouth', 'kind ways signs')  # kind: side, upright, unsure; ways: [(x, y)] out of the mouth on the board: one, or two if it isn't known which


def turned(p, angle):
    """From a footprint's own frame to the board's directions"""
    a = math.radians(angle)
    return p[0] * math.cos(a) + p[1] * math.sin(a), p[1] * math.cos(a) - p[0] * math.sin(a)


def off_edge(at, way, edges):
    """mm from a place to the board's edge in a direction; 0 if it is off the board already, None if there is no edge that way. edges: [(point, point)]"""
    hits = []
    for a, b in edges:
        dx, dy = b[0] - a[0], b[1] - a[1]
        d = way[0] * dy - way[1] * dx
        if abs(d) < 1e-9:
            continue
        t = ((a[0] - at[0]) * dy - (a[1] - at[1]) * dx) / d
        s = ((a[0] - at[0]) * way[1] - (a[1] - at[1]) * way[0]) / d
        if t > 0 and 0 <= s < 1:
            hits.append(t)
    return min(hits) if len(hits) % 2 else 0 if edges else None


def mouth(name, at, angle, pads, box, edges):
    """pads: [(number, (x, y))] and box: (x0, y0, x1, y1) of the body, both in the footprint's own frame. Two signs that agree make it sure."""
    if UPRIGHT.search(name) and not re.search('horizontal|right.?angle', name, re.I):
        return Mouth('upright', [], ['its name'])
    signal = [p for n, p in pads if re.fullmatch(r'[A-D]?\d+', n)]
    if len(signal) < 2:
        return Mouth('unsure', [], [])
    wide, high = (max(p[i] for p in signal) - min(p[i] for p in signal) for i in (0, 1))
    across = 0 if wide >= high else 1  # the pads stand in rows along this axis; the mouth looks along the other
    along = 1 - across
    more, less = box[along + 2] - max(p[along] for p in signal), min(p[along] for p in signal) - box[along]
    shape = 0 if min(more, less) < -0.5 or box[across + 2] - box[across] < 0.8 * max(wide, high) or abs(more - less) < 2.5 else 1 if more > less else -1  # an outline within the pads is none of the body
    middle = [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]

    def edge(axis, sign):
        p, v = list(middle), [0, 0]
        p[axis], v[axis] = box[axis + 2] if sign > 0 else box[axis], sign
        x, y = turned(p, angle)
        return off_edge((at[0] + x, at[1] + y), turned(v, angle), edges)
    near = [(axis, sign) for axis in (0, 1) for sign in (1, -1) if (e := edge(axis, sign)) is not None and e < 5]
    by_edge = near[0] if len(near) == 1 else None
    says = bool(SIDEWAYS.search(name) or FLEX.search(name))
    signs = ['its shape'] * bool(shape) + ['its name'] * says
    both = [turned((0, s) if along else (s, 0), angle) for s in (1, -1)]
    if shape:
        way = (along, shape)
        if by_edge == way:
            signs.append('the edge')
        elif by_edge and by_edge[0] == along:  # the edge is behind it
            return Mouth('unsure', both, signs)
    elif by_edge and says:
        way, signs = by_edge, signs + ['the edge']
    else:
        return Mouth('unsure', both, signs)
    v = [0, 0]
    v[way[0]] = way[1]
    return Mouth('side' if len(signs) > 1 else 'unsure', [turned(v, angle)], signs)


def measured(corners, face, way):
    """(from, to along the way out of the mouth; from, to across it) of a part's corners"""
    out = [((x - face[0]) * way[0] + (y - face[1]) * way[1], (x - face[0]) * -way[1] + (y - face[1]) * way[0]) for x, y in corners]
    return min(o[0] for o in out), max(o[0] for o in out), min(o[1] for o in out), max(o[1] for o in out)


def face_of(corners, way):
    """(the middle of the side that looks that way, the body's width across it)"""
    middle = [sum(c[i] for c in corners) / len(corners) for i in (0, 1)]
    _, front, left, right = measured(corners, middle, way)
    return (middle[0] + front * way[0], middle[1] + front * way[1]), right - left


def under(flat, high, plug, d):
    """How high above the board the plug or cable is at a distance from the mouth; None if not known. A plug is taken to sit at the middle of its socket's height."""
    if flat:
        return CABLE + LIFT * max(0, d - 2)
    return max(0, (high - plug) / 2) if plug and high else None


def ahead(corners, way, parts, flat=False, high=None, plug=(None, None)):
    """[(mm before the mouth, mm beside its middle or 0, Part, mm of room under plug or cable or None, whether the part is in the way: None: not known,
    'lying': only for a flat cable that is to lie on the board)] of the parts within reach. high: the connector's height; plug: its (width, height), None: not known"""
    face, width = face_of(corners, way)
    half = max(width, plug[0] or 0) / 2
    out = []
    for p in parts:
        if p.height == 0:
            continue
        near, far, left, right = measured(p.corners, face, way)
        if far <= 0.1 or near >= (FLAT if flat else AHEAD) or right <= -half or left >= half:
            continue
        near = max(near, 0)
        room = under(flat, high, plug[1], near)
        limit = room if room is not None else high / 2 if high else None
        if limit is None and p.height is not None and p.height < LOW:
            continue
        hit = None if p.height is None or limit is None else p.height > limit + 0.05 or flat and p.height > LYING and 'lying'
        out.append((round(near, 1), 0 if left <= 0 <= right else round(min(abs(left), abs(right)), 1), p, room, hit))
    return sorted(out, key=lambda o: o[:2])


def around(corners, parts, high, within):
    """[(mm, Part)] of the parts beside a connector that are taller than it, or of whose height nothing is known: in the way of a finger"""
    x0, y0 = corners[0]
    dx, dy = corners[1][0] - x0, corners[1][1] - y0
    way = dx / (math.hypot(dx, dy) or 1), dy / (math.hypot(dx, dy) or 1)
    a0, a1, b0, b1 = measured(corners, (x0, y0), way)
    out = []
    for p in parts:
        if p.height is not None and p.height <= (high + 0.1 if high else LOW):
            continue
        c0, c1, d0, d1 = measured(p.corners, (x0, y0), way)
        off = math.hypot(max(c0 - a1, a0 - c1, 0), max(d0 - b1, b0 - d1, 0))
        if off < within:
            out.append((round(off, 1), p))
    return sorted(out, key=lambda o: o[0])


def beside(mates):
    """[(name, name, mm between their middles, mm that their plugs need or None)] of side connectors in a row that look the same way.
    mates: [(name, corners, way, the plug's width or None)]"""
    out = []
    for (a, ca, wa, pa), (b, cb, wb, pb) in itertools.combinations(mates, 2):
        if wa[0] * wb[0] + wa[1] * wb[1] < 0.95:
            continue
        (fa, width_a), (fb, width_b) = face_of(ca, wa), face_of(cb, wb)
        depth = (fb[0] - fa[0]) * wa[0] + (fb[1] - fa[1]) * wa[1]
        apart = abs((fb[0] - fa[0]) * -wa[1] + (fb[1] - fa[1]) * wa[0])
        if abs(depth) < AHEAD and apart - (width_a + width_b) / 2 < 2 * BESIDE and apart > 0.5:
            out.append((a, b, round(apart, 1), round((max(pa, 0) + max(pb, 0)) / 2, 1) if pa and pb else None))
    return out
