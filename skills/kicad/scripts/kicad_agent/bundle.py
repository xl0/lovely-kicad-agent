"""`kc route --bundle`: a bus from one row of pads to another, side by side on one layer. The router does the work (`sideBySide` in router.cpp); here is who
belongs together, in what order they stand, and what came of it."""
import collections
import itertools
import math
import os

from kipy.board_types import Via

from .facts import names as some, short
from .schematic import natural
from .session import Problem

MM = 1e6
ROUND = 14  # mm around the pads: so much of the board the router sees
Lane = collections.namedtuple('Lane', 'net a b')  # a, b: its pads at the two parts


def lanes(nets, parts):
    """[Lane] of those of these nets that go between the two parts that most of them join. Of several pads there those that are nearest to each other"""
    there = collections.defaultdict(lambda: collections.defaultdict(list))
    for part in parts:
        for p in part.pads:
            if p.net in nets:
                there[p.net][part.ref].append(p)
    count = collections.Counter(pair for refs in there.values() for pair in itertools.combinations(sorted(refs), 2))
    if not count:
        return []
    one, other = max(count, key=lambda k: (count[k], k))
    return sorted([Lane(n, *min(itertools.product(refs[one], refs[other]), key=lambda k: math.dist(k[0].at, k[1].at))) for n, refs in there.items() if one in refs and other in refs], key=lambda k: natural(k.net))


def along(points):
    """How far along their row they are: the axis they spread on most"""
    x, y = (sum(p[k] for p in points) / len(points) for k in (0, 1))
    xx, yy, xy = sum((p[0] - x) ** 2 for p in points), sum((p[1] - y) ** 2 for p in points), sum((p[0] - x) * (p[1] - y) for p in points)
    a = math.atan2(2 * xy, xx - yy) / 2
    return [(p[0] - x) * math.cos(a) + (p[1] - y) * math.sin(a) for p in points]


def ways(all_):
    """Orders to try, [[Lane]], the likely one first. Of balls in two rows it can't be read who comes first: so that of the end whose pads are farthest apart
    along their row, that of the other end, and of each the most that are in the same order at both"""
    at = {end: dict(zip(all_, along([getattr(k, end).at for k in all_]))) for end in 'ab'}
    clear = lambda end: min((q - p for p, q in itertools.pairwise(sorted(at[end].values()))), default=0)
    out = []
    for end in sorted('ab', key=clear, reverse=True):
        order, other = sorted(all_, key=at[end].get), at['b' if end == 'a' else 'a']
        out += [order, *(longest(order, lambda k, s=s: s * other[k]) for s in (1, -1))]
    return [w for k, w in enumerate(out) if w not in out[:k] and w[::-1] not in out[:k] and (len(w) > 2 or not k)]


def longest(items, key):
    """The most of these that rise by this key, in their order"""
    best = []  # the longest that ends with each
    for i, x in enumerate(items):
        best.append(max((best[j] for j in range(i) if key(items[j]) < key(x) + 0.05), key=len, default=[]) + [x])
    return max(best, key=len, default=[])


def in_text(text, numbers, all_, gap):
    """The router's text with the bundle, and who of them is joined already"""
    number, rows = {n: str(i) for i, n in numbers.items()}, [r for r in text.split('\n') if r]
    cluster = collections.defaultdict(dict)
    for w in (r.split(None, 6) for r in rows if r.startswith('term ')):
        cluster[w[1]][round(float(w[4]), 3), round(float(w[5]), 3)] = w[2]
    ends = {k: [cluster[number[k.net]].get(tuple(round(v, 3) for v in p.at)) for p in (k.a, k.b)] for k in all_}
    joined = {k for k, (a, b) in ends.items() if a == b}
    keep = {(number[k.net], c) for k, two in ends.items() if k not in joined for c in two}
    rows = [r for r in rows if not r.startswith('term ') or tuple(r.split(None, 3)[1:3]) in keep]
    for way in ways([k for k in all_ if k not in joined]):
        rows.append(f'bundle {gap} ' + ' '.join(f'{number[k.net]} {k.a.at[0]:.6f} {k.a.at[1]:.6f} {k.b.at[0]:.6f} {k.b.at[1]:.6f}' for k in way))
    return '\n'.join(rows) + '\n', joined


def around(all_):
    """x0, y0, x1, y1: what the router needs to see"""
    xs, ys = zip(*(p.at for k in all_ for p in (k.a, k.b)))
    return min(xs) - ROUND, min(ys) - ROUND, max(xs) + ROUND, max(ys) + ROUND


def told(name, all_, items, layer, aside):
    """How it came out, a line. items: {net: its tracks}; aside: nets that had no place"""
    length = {n: sum(t.length() for t in ts) / MM for n, ts in items.items()}
    line = [(n, (t.start.x / MM, t.start.y / MM), (t.end.x / MM, t.end.y / MM), t.width / MM) for n, ts in items.items() for t in ts if not isinstance(t, Via)]
    gaps = []
    for n, (x, y), (u, v), w in line:
        steps = max(1, round(math.dist((x, y), (u, v)) / 0.3))
        for k in range(steps):
            p = x + (u - x) * (k + 0.5) / steps, y + (v - y) * (k + 0.5) / steps
            gaps.append(min((beside(p, a, b) - (w + r) / 2 for m, a, b, r in line if m != n), default=0))
    gaps.sort()
    if len(name) > 40:
        name = f'{short(all_[0].net)} ... {short(all_[-1].net)}'
    two = f'{all_[0].a.part.ref} to {all_[0].b.part.ref}'
    if len(items) < 2:
        return f'bundle {name}, {two}: NO TWO of its {len(all_)} lines go side by side on one layer; laid singly'
    return (f'bundle {name}, {two}: {len(items)} of {len(all_)} lines side by side on {layer}, {min(length.values()):.1f} to {max(length.values()):.1f} mm, half of the way '
            f'{gaps[len(gaps) // 2]:.2f} mm apart or more, {gaps[0]:.2f} at the least' + (f'. NOT among them, laid singly: {some(map(short, aside))}' if aside else ''))


def beside(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy or 1)))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def alike(nets, parts):
    """[[Lane]]: four lines or more between two parts, on one side of the board, that stand in the same order at both ends"""
    pairs = collections.defaultdict(set)
    for part in parts:
        for p in part.pads:
            if p.net in nets:
                pairs[p.net].add(part.ref)
    out = []
    for two in {t for refs in pairs.values() for t in itertools.combinations(sorted(refs), 2)}:
        found = lanes({n for n, refs in pairs.items() if refs >= set(two)}, [q for q in parts if q.ref in two])
        if len(found) >= 4 and len({p.part.side for k in found for p in (k.a, k.b)}) == 1:
            at = {end: dict(zip(found, along([getattr(k, end).at for k in found]))) for end in 'ab'}
            order = sorted(found, key=at['a'].get)
            if max(len(longest(order, lambda k, s=s: s * at['b'][k])) for s in (1, -1)) == len(found):
                out.append(found)
    return out


def pattern(nets, every, matching):
    """These nets as --bundle takes them: by what their names begin with, if that means no others"""
    last = [n.split('/')[-1] for n in nets]
    begin = os.path.commonprefix(last)
    return f'{begin}*' if begin and matching([f'{begin}*'], every) == set(nets) else ','.join(sorted(last, key=natural))


def groups(texts, names, matching):
    """[(as asked, nets)]"""
    out, taken = [], set()
    for t in texts:
        nets = matching(t.split(','), names)
        if len(nets) < 2:
            raise Problem(f'--bundle {t!r}: it takes two nets or more')
        if twice := nets & taken:
            raise Problem(f'--bundle: {some(sorted(twice))} in two of them')
        taken |= nets
        out.append((t, nets))
    return out
