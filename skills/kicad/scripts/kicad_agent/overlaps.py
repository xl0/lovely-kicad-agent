"""What reads badly on a sheet: text that sits on other text, or that a line runs through. KiCad's checks do not look at this.
Measured in KiCad's own SVG plot of the open sheet, where text is drawn as strokes, so the boxes are exact."""
import re
import tempfile
import xml.etree.ElementTree as ET

from kipy.proto.schematic.schematic_jobs_pb2 import SJSM_SINGLE_SHEET
from kipy.schematic_jobs import PlotSettings

NS = '{http://www.w3.org/2000/svg}'
SHRINK = 0.12  # mm: touching is fine


def polylines(d):
    out, line = [], []
    for command, numbers in re.findall(r'([MLAZCQ])([^MLAZCQ]*)', d):
        n = [float(v) for v in numbers.replace(',', ' ').split()]
        if command == 'M':
            out.append(line)
            line = [(n[0], n[1])]
        elif command == 'Z' and line:
            line.append(line[0])
        elif n:  # of curves the end
            line.append((n[-2], n[-1]))
    return [l for l in out + [line] if len(l) > 1]


def enters(a, b, box):
    """Does the segment a-b enter the box? (Liang-Barsky)"""
    t0, t1 = 0.0, 1.0
    for p, q in ((a[0] - b[0], a[0] - box[0]), (b[0] - a[0], box[2] - a[0]), (a[1] - b[1], a[1] - box[1]), (b[1] - a[1], box[3] - a[1])):
        if p == 0:
            if q < 0:
                return False
        elif p < 0:
            t0 = max(t0, q / p)
        else:
            t1 = min(t1, q / p)
    return t0 < t1


def around(points):
    return min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points)


def load(path):
    """([(text, box)], [(a, b)])"""
    texts, segments = [], []

    def walk(node):
        if node.get('class') == 'stroked-text':
            points = [p for path in node.iter(NS + 'path') for line in polylines(path.get('d')) for p in line]
            if points:
                texts.append((node.find(NS + 'desc').text or '', around(points)))
            return
        if node.tag == NS + 'path':
            for line in polylines(node.get('d')):
                segments.extend(zip(line, line[1:]))
        elif node.tag == NS + 'rect':
            x, y, w, h = (float(node.get(k)) for k in ('x', 'y', 'width', 'height'))
            corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
            segments.extend(zip(corners, corners[1:]))
        for child in node:
            walk(child)

    walk(ET.parse(path).getroot())
    return list(dict.fromkeys(texts)), segments  # KiCad plots some texts twice, one on the other


def overlaps(schematic, sheet=None):
    """[(x, y, what)] on the sheet, in mm."""
    with tempfile.TemporaryDirectory() as tmp:
        settings = PlotSettings()
        settings.plot_drawing_sheet = False
        schematic.for_jobs().for_sheet(schematic.sheet(sheet)).export_svg(f'{tmp}/sheet.svg', settings, SJSM_SINGLE_SHEET)
        texts, segments = load(f'{tmp}/sheet.svg')
    found = []
    for i, (a, box) in enumerate(texts):
        box = box[0] + SHRINK, box[1] + SHRINK, box[2] - SHRINK, box[3] - SHRINK
        for b, other in texts[i + 1:]:
            if box[0] < other[2] and other[0] < box[2] and box[1] < other[3] and other[1] < box[3]:
                found.append((box[0], box[1], f'text {a!r} on text {b!r}'))
        if any(enters(p, q, box) for p, q in segments):
            found.append((box[0], box[1], f'a line runs through text {a!r}'))
    return found
