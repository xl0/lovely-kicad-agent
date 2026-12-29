"""Diagrams of the guide as SVG: boxes, arrows with words on them, frames. Python's standard library only.

Drawing(width, height), then box / arrow / text / frame, then save(). A box is returned as a Box, whose sides arrows start and end at:
    d = Drawing(900, 300); a = d.box(40, 60, 200, 'You', 'click, drag, undo'); b = d.box(500, 60, 200, 'KiCad', color=BLUE)
    d.arrow(a.right, b.left, 'edits'); d.save('x.svg')

Words are measured with a table of Helvetica's widths, so save() can refuse text that runs out of its box or out of the drawing, and
labels that lie on each other or on a frame's edge: such faults don't show in the code."""
import collections
import html

BACK, FRONT, SOFT = '#21252b', '#e6e6e6', '#9aa4b2'
BLUE, GREEN, ORANGE, PURPLE, RED, GREY = '#4c8dd6', '#58a970', '#dd8a4f', '#9a86d0', '#d9626c', '#7b8594'
# KiCad's side is BLUE, the agent's ORANGE, the person's GREEN, files PURPLE, a refusal RED

NARROW, WIDE = dict.fromkeys("iIjl.,:;'|!", .25) | dict.fromkeys(' ftr()[]/-`"*', .33), dict.fromkeys('mwMW@%', .88) | dict.fromkeys('ABCDEGHKNOPQRSUVXY&', .7)
Box = collections.namedtuple('Box', 'x y w h')
Box.left = property(lambda b: (b.x, b.y + b.h / 2))
Box.right = property(lambda b: (b.x + b.w, b.y + b.h / 2))
Box.top = property(lambda b: (b.x + b.w / 2, b.y))
Box.bottom = property(lambda b: (b.x + b.w / 2, b.y + b.h))
Box.at = lambda b, side, part: {'left': (b.x, b.y + b.h * part), 'right': (b.x + b.w, b.y + b.h * part),
                                'top': (b.x + b.w * part, b.y), 'bottom': (b.x + b.w * part, b.y + b.h)}[side]


def width(text, size, bold=False, mono=False):
    if mono:
        return len(text) * size * .602
    return sum((NARROW | WIDE).get(c, .555) for c in text) * size * (1.07 if bold else 1)


class Drawing:
    def __init__(self, w, h):
        self.w, self.h, self.out, self.words, self.frames, self.faults = w, h, [], [], [], []

    def text(self, x, y, words, size=15, color=FRONT, anchor='start', bold=False, mono=False, room=None):
        """`words` with its baseline at y; lines of a list go below each other. room: the width it has to fit in."""
        for i, line in enumerate([words] if isinstance(words, str) else words):
            long, at = width(line, size, bold, mono), y + i * size * 1.35
            left = x - {'start': 0, 'middle': long / 2, 'end': long}[anchor]
            if room and long > room or left < 4 or left + long > self.w - 4 or at > self.h - 4:
                self.faults.append(f'no room for {line!r}: {long:.0f} wide')
            self.words.append((left, at - size * .78, left + long, at + size * .2, line))
            family = "ui-monospace, 'DejaVu Sans Mono', Menlo, Consolas, monospace" if mono else "Helvetica, Arial, 'Liberation Sans', sans-serif"
            self.out.append(f'<text x="{x:g}" y="{at:g}" font-size="{size}" fill="{color}" text-anchor="{anchor}" font-family="{family}"'
                            f'{" font-weight=" + chr(34) + "600" + chr(34) if bold else ""} xml:space="preserve">{html.escape(line)}</text>')

    def box(self, x, y, w, title, lines=(), color=GREY, h=None, mono=False, dashed=False):
        """A box with a title and lines below; as high as they need, unless h"""
        lines = [lines] if isinstance(lines, str) else list(lines)
        h = h or 40 + 20 * len(lines) + (6 if lines else 0)
        self.out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{color}" fill-opacity=".16" stroke="{color}" stroke-width="1.6"'
                        f'{" stroke-dasharray=" + chr(34) + "6 5" + chr(34) if dashed else ""}/>')
        self.text(x + w / 2, y + 25, title, 16, anchor='middle', bold=True, room=w - 12)
        for i, line in enumerate(lines):
            self.text(x + w / 2, y + 47 + 20 * i, line, 13.5, SOFT if not mono else FRONT, 'middle', mono=mono, room=w - 12)
        return Box(x, y, w, h)

    def frame(self, x, y, w, h, title, color=GREY):
        """A dashed frame round several boxes"""
        self.out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{color}" fill-opacity=".05" stroke="{color}" stroke-width="1.3" '
                        'stroke-dasharray="7 6"/>')
        self.text(x + 14, y + 22, title, 14, color, bold=True, room=w - 20)
        self.frames.append(Box(x, y, w, h))
        return self.frames[-1]

    def arrow(self, *points, color=FRONT, both=False, dashed=False):
        """An arrow through the points; the last of them may be words, put beside its longest piece: `d.arrow(a, b, 'words')`"""
        words = points[-1] if isinstance(points[-1], (str, list)) else None
        points = [p for p in points if isinstance(p, tuple)]
        mark = f'<path d="M0,-5 L9,0 L0,5" fill="none" stroke="{color}" stroke-width="1.8" transform="translate(%g,%g) rotate(%g) translate(-9,0)"/>'

        def head(a, b):
            import math
            self.out.append(mark % (*b, math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))))
        path = ' '.join(f'{"L" if i else "M"}{x:g},{y:g}' for i, (x, y) in enumerate(points))
        self.out.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1.8" stroke-linejoin="round"'
                        f'{" stroke-dasharray=" + chr(34) + "5 5" + chr(34) if dashed else ""}/>')
        head(points[-2], points[-1])
        if both:
            head(points[1], points[0])
        if words:
            words = [words] if isinstance(words, str) else words
            a, b = max(zip(points, points[1:]), key=lambda p: abs(p[0][0] - p[1][0]) + abs(p[0][1] - p[1][1]))
            x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            if abs(a[1] - b[1]) < abs(a[0] - b[0]):
                self.text(x, y - 8 - 18 * (len(words) - 1), words, 13.5, color, 'middle', room=abs(a[0] - b[0]) - 4)
            else:
                self.text(x + 9, y + 5 - 9 * (len(words) - 1), words, 13.5, color)

    def line(self, *points, color=GREY, dashed=True):
        path = ' '.join(f'{"L" if i else "M"}{x:g},{y:g}' for i, (x, y) in enumerate(points))
        self.out.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1.3"{" stroke-dasharray=" + chr(34) + "4 5" + chr(34) if dashed else ""}/>')

    def save(self, path, title):
        for i, a in enumerate(self.words):
            for f in self.frames:
                if any(a[0] < x < a[2] for x in (f.x, f.x + f.w)) and f.y < a[3] and a[1] < f.y + f.h:
                    self.faults.append(f'{a[4]!r} lies on the edge of a frame')
            for b in self.words[i + 1:]:
                if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                    self.faults.append(f'{a[4]!r} lies on {b[4]!r}')
        if self.faults:
            raise SystemExit(f'{path}: ' + '; '.join(self.faults))
        with open(path, 'w') as f:
            f.write(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" width="{self.w}" height="{self.h}" role="img" '
                    f'aria-label="{html.escape(title)}">\n<title>{html.escape(title)}</title>\n<rect width="{self.w}" height="{self.h}" rx="10" fill="{BACK}"/>\n'
                    + '\n'.join(self.out) + '\n</svg>\n')
        print(path)
