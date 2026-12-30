"""Where the camera goes: plain numbers, no Blender. Board millimetres, x right, y UP (KiCad's y is down), z up."""
import math


def axes(azimuth, elevation):
    """Right, up and forward of a camera that looks at the board from `elevation` degrees above it, `azimuth` degrees round from its near edge
    (counterclockwise seen from above)"""
    a, e = math.radians(azimuth), math.radians(elevation)
    right = (math.cos(a), math.sin(a), 0.)
    forward = (-math.sin(a) * math.cos(e), math.cos(a) * math.cos(e), -math.sin(e))
    up = (-math.sin(a) * math.sin(e), math.cos(a) * math.sin(e), math.cos(e))
    return right, up, forward


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def corners(box):
    x1, y1, z1, x2, y2, z2 = box
    return [(x, y, z) for x in (x1, x2) for y in (y1, y2) for z in (z1, z2)]


def perspective(points, frame, fov, aspect, margin):
    """The place from which all points just fit, with `margin` (share of the picture) free on each side. `fov`: degrees over the width.
    Each side of the picture is a plane through the camera: the nearest place behind all four"""
    right, up, forward = frame
    t = math.tan(math.radians(fov) / 2) * (1 - 2 * margin)
    limits = []
    for axis, slope in ((right, t), (up, t / aspect)):
        low = min(dot(p, axis) + dot(p, forward) * slope for p in points)
        high = max(dot(p, axis) - dot(p, forward) * slope for p in points)
        limits.append((low, high, slope))
    depth = min((low - high) / (2 * slope) for low, high, slope in limits)
    x, y = ((low + high) / 2 for low, high, _ in limits)
    return tuple(x * r + y * u + depth * f for r, u, f in zip(right, up, forward))


def seen_from(place, frame, fov, aspect, point):
    """Where in the picture a point is: 0..1 from the left and from below"""
    right, up, forward = frame
    d = [p - q for p, q in zip(point, place)]
    t = math.tan(math.radians(fov) / 2)
    z = dot(d, forward)
    return .5 + dot(d, right) / z / t / 2, .5 + dot(d, up) / z / t * aspect / 2


def around(boxes, least):
    """The area round these boxes (x1, y1, x2, y2), at least `least` mm each way"""
    x1, y1 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x2, y2 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    w, h = max(0, least - (x2 - x1)) / 2, max(0, least - (y2 - y1)) / 2
    return x1 - w, y1 - h, x2 + w, y2 + h


def height_for(points, frame, fov, width, margin, low=1., high=2.4):
    """The height in pixels of a picture that the points fill on both sides, the shape kept between `low` and `high` (width by height)"""
    aspect = 1.5
    for _ in range(4):  # the camera moves a little with the shape
        place = perspective(points, frame, fov, aspect, margin)
        seen = [seen_from(place, frame, fov, aspect, p) for p in points]
        w = max(p[0] for p in seen) - min(p[0] for p in seen)
        h = (max(p[1] for p in seen) - min(p[1] for p in seen)) / aspect
        aspect = min(max(1 / (h / w * (1 - 2 * margin) + 2 * margin), low), high)
    return round(width / aspect / 2) * 2


def aperture(place, frame, fov, target, sharp, share=.0012):
    """The lens opening (mm) with which the `sharp` points blur by no more than this share of the picture's width, focused on `target`"""
    forward = frame[2]
    depth = lambda p: dot([a - b for a, b in zip(p, place)], forward)
    focus = depth(target)
    wide = 2 * focus * math.tan(math.radians(fov) / 2)
    return min((share * wide * depth(p) / max(abs(depth(p) - focus), focus * .01) for p in sharp), default=focus * .02)


def busiest(boxes, board, wide, high):
    """The place (x1, y1, x2, y2) of this size on the board with most to see: `boxes` are (x1, y1, x2, y2, weight) of parts; only whole ones count"""
    x1, y1, x2, y2 = board
    wide, high = min(wide, x2 - x1), min(high, y2 - y1)
    best = None
    for i in range(25):
        for j in range(25):
            x, y = x1 + (x2 - x1 - wide) * i / 24, y1 + (y2 - y1 - high) * j / 24
            worth = sum(b[4] for b in boxes if b[0] >= x and b[1] >= y and b[2] <= x + wide and b[3] <= y + high)
            if best is None or worth > best[0]:
                best = worth, (x, y, x + wide, y + high)
    return best[1]
