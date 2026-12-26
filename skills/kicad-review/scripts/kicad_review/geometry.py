"""Areas and distances of pads, paste and mask openings. A shape is (points, width): a closed polygon with width None, else a line of that
width through the points (a circle drawn with a width has a hole). mm."""
import math


def inside(points, p):
    hit = False
    for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]):
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def from_line(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n)) if n else 0
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def distance(shapes, p):
    """mm from a point to the nearest of the shapes; below 0 inside."""
    best = math.inf
    for points, width in shapes:
        closed = points + points[:1] if width is None else points
        d = min((from_line(p, a, b) for a, b in zip(closed, closed[1:])), default=math.dist(p, points[0]))
        best = min(best, (-d if inside(points, p) else d) if width is None else d - width / 2)
    return best


def length(points):
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def box(shapes):
    xs = [x + s * (w or 0) / 2 for ps, w in shapes for x, _ in ps for s in (-1, 1)]
    ys = [y + s * (w or 0) / 2 for ps, w in shapes for _, y in ps for s in (-1, 1)]
    return min(xs), min(ys), max(xs), max(ys)


def area(shapes, margin=0):
    """mm² that the shapes cover together, grown by `margin` all round: one polygon by its corners, several that may overlap by counting cells."""
    if len(shapes) == 2 and shapes[0][1] is None and shapes[0][0] == shapes[1][0]:  # filled, and its outline drawn with a width
        return area(shapes[:1], margin + shapes[1][1] / 2)
    if len(shapes) == 1:
        points, width = shapes[0]
        if width is None:
            x0, y0, x1, y1 = box(shapes)
            if -2 * margin >= min(x1 - x0, y1 - y0):
                return 0
            flat, around = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1]))) / 2, length(points + points[:1])
            return flat + around * margin + (math.pi if margin > 0 else 4) * margin * margin
        if (w := width + 2 * margin) <= 0:
            return 0
        if len(points) == 1 or math.dist(points[0], points[-1]) > 1e-6:
            return length(points) * w + math.pi * w * w / 4
        # closed: along its line, unless its own width fills it up
        return length(points) * w if length(points) > math.pi * w else area([(points, None)], w / 2)
    x0, y0, x1, y1 = box(shapes)
    x0, y0, x1, y1 = x0 - margin, y0 - margin, x1 + margin, y1 + margin
    n = 90
    step = max(x1 - x0, y1 - y0) / n
    if step <= 0:
        return 0
    return step * step * sum(distance(shapes, (x0 + (i + 0.5) * step, y0 + (j + 0.5) * step)) <= margin
                             for i in range(math.ceil((x1 - x0) / step)) for j in range(math.ceil((y1 - y0) / step)))


class Pieces:
    """What hangs together: things joined by name"""

    def __init__(self):
        self.up = {}

    def of(self, a):
        while (b := self.up.get(a, a)) != a:
            a = b
        return a

    def join(self, a, b):
        self.up[self.of(a)] = self.of(b)


class Fill:
    """A piece of a filled area, for many questions: its edges are kept by the millimetre of y they pass"""

    def __init__(self, points):
        self.box, self.rows = box([(points, None)]), {}
        for a, b in zip(points, points[1:] + points[:1]):
            for y in range(math.floor(min(a[1], b[1])), math.floor(max(a[1], b[1])) + 1):
                self.rows.setdefault(y, []).append((a, b))

    def has(self, p):
        if not (self.box[0] <= p[0] <= self.box[2] and self.box[1] <= p[1] <= self.box[3]):
            return False
        return sum((a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0] for a, b in self.rows.get(math.floor(p[1]), [])) % 2 == 1

    def touches(self, points):
        """Whether it reaches into a pad: covers its middle or a corner, or ends within it (the spokes of a thermal relief)"""
        x0, y0, x1, y1 = box([(points, None)])
        if x1 < self.box[0] or x0 > self.box[2] or y1 < self.box[1] or y0 > self.box[3]:
            return False
        return any(map(self.has, [((x0 + x1) / 2, (y0 + y1) / 2), *points])) or any(
            x0 <= a[0] <= x1 and y0 <= a[1] <= y1 and inside(points, a) for y in range(math.floor(y0), math.floor(y1) + 1) for a, _ in self.rows.get(y, []))
