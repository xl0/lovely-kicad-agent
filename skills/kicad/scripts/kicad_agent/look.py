"""Pictures of the open documents, unsaved edits included.

`look` is the one door. Today it is KiCad's PDF export of the live document, cut to the area by pdftoppm (poppler). KiCad is
to get a request of its own for this (docs/api-wishlist.md); only this file changes then."""
import contextlib
import glob
import hashlib
import itertools
import os
import shutil
import subprocess
import tempfile
import time

from kipy.board_jobs import PlotSettings
from kipy.board_types import ArcTrack, Track, Via
from kipy.proto.board.board_jobs_pb2 import PlotDrillMarks

from .board import around, layer_of
from .schematic import mm, sheet_key
from .session import Problem

SIDES = {'front': ['F.Cu', 'F.Mask', 'F.SilkS', 'F.CrtYd', 'Edge.Cuts'], 'back': ['B.Cu', 'B.Mask', 'B.SilkS', 'B.CrtYd', 'Edge.Cuts']}

COUNT = itertools.count(1)


def widened(boxes, margin):
    if not boxes:
        raise Problem('nothing there to look at')
    x1, y1, x2, y2 = around(boxes)
    return x1 - margin, y1 - margin, x2 + margin, y2 + margin


def board_area(board, targets):
    boxes = []
    for t in targets:
        parts = [p for p in board.parts() if p.ref == t]
        if parts:
            boxes.append(parts[0].box())
        elif '.' in t and not t.startswith('/'):
            boxes.append((*board.pad(t).at, *board.pad(t).at))
        else:
            r = board.routing(board.net(t))
            boxes += [(*p.at, *p.at) for p in r['pads']]
            boxes += [(*mm(e), *mm(e)) for i in r['items'] if isinstance(i, (Track, ArcTrack)) for e in (i.start, i.end)]
            boxes += [(*mm(i.position), *mm(i.position)) for i in r['items'] if isinstance(i, Via)]
    return widened(boxes, 3)


def sheet_area(schematic, targets, sheet):
    """The area, and the sheet it is on: that of the first target if none is named."""
    boxes, nets = [], None
    for t in targets:
        found = [p for p in schematic.parts(power=t.startswith('#')) if p.ref == t.partition('.')[0]]
        if found:
            sheet = sheet or found[0].sheet
            for p in found:
                if p.sheet.path.proto == sheet.path.proto:
                    ends = [q.at for q in p.pins] + [p.at]
                    boxes.append((min(e[0] for e in ends), min(e[1] for e in ends), max(e[0] for e in ends), max(e[1] for e in ends)))
        else:
            name = schematic.net(t)
            nets = schematic.nets(fresh=True)
            for s in [sheet] if sheet else [s[3] for s in schematic.sheets()]:
                here = [i for i in schematic.api.for_sheet(s).get_lines() if nets.get((sheet_key(s), i.id.value)) == name]
                if here:
                    sheet = s
                    boxes += [(*mm(e), *mm(e)) for i in here for e in (i.start, i.end)]
                    break
    return widened(boxes, 12), sheet


def look(document, targets=(), area=None, sheet=None, layers=None, side='front', out=None, width=1600):
    """Writes a PNG and returns (path, (x1, y1, x2, y2) in mm, pixels per mm, what it shows). Of the board or a sheet: what
    is around `targets` (references, pins, nets), or `area` in mm, or all of it."""
    if not shutil.which('pdftoppm'):
        raise Problem('pdftoppm is missing (package poppler-utils)')
    out = os.path.abspath(out or fresh(document))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        pdf = f'{tmp}/plot.pdf'
        if document.name == 'board':
            layers = layers or SIDES[side]
            area = area or (board_area(document, targets) if targets else
                            widened([document.outline()], 2) if document.outline() else None)
            settings = PlotSettings()
            settings.layers = [layer_of(l) for l in layers]
            settings.scale = 1
            settings.plot_reference_designators = True
            settings.proto.drill_marks = PlotDrillMarks.PDM_FULL
            result = document.for_jobs().export_pdf(pdf, settings, single_document=False)  # True: a page for each layer
            what = 'board, ' + ' '.join(layers)
        else:
            if targets and not area:
                area, sheet = sheet_area(document, targets, document.sheet(sheet) if sheet else None)
            else:
                sheet = document.sheet(sheet) if sheet else document.sheets()[0][3]
            result = document.for_jobs().for_sheet(sheet).export_pdf(pdf)
            what = f'sheet {sheet.name!r}'
        if not os.path.exists(pdf):
            raise Problem(f'KiCad exported nothing: {result.proto.message}')
        size = page(pdf)
        area = area or (0, 0, *size)
        area = max(area[0], 0), max(area[1], 0), min(area[2], size[0]), min(area[3], size[1])
        w, h = area[2] - area[0], area[3] - area[1]
        if w <= 0 or h <= 0:
            raise Problem('that is outside the page')
        scale = min(width / w, width / h)  # pixels per mm
        subprocess.run(['pdftoppm', '-png', '-singlefile', '-r', f'{scale * 25.4:.4f}', '-x', str(round(area[0] * scale)), '-y',
                        str(round(area[1] * scale)), '-W', str(round(w * scale)), '-H', str(round(h * scale)), pdf, out[:-4]], check=True)
    return out, area, scale, what


def fresh(document):
    """A new file name in the project's own directory: whoever else looks at it keeps their picture. Those of yesterday go."""
    project = document.session.project
    d = f'{tempfile.gettempdir()}/kicad-look/{os.path.basename(project)}-{hashlib.sha1(os.path.realpath(project).encode()).hexdigest()[:6]}'
    for old in glob.glob(f'{glob.escape(d)}/*.png'):
        with contextlib.suppress(FileNotFoundError):  # another one tidies up too
            if os.path.getmtime(old) < time.time() - 86400:
                os.remove(old)
    return f'{d}/{document.name}-{time.strftime("%H%M%S")}-{os.getpid()}-{next(COUNT)}.png'


def page(pdf):
    """The first page's size, mm."""
    text = subprocess.run(['pdfinfo', pdf], check=True, capture_output=True, text=True).stdout
    size = next(l for l in text.splitlines() if l.startswith('Page size')).split()
    return float(size[2]) / 72 * 25.4, float(size[4]) / 72 * 25.4
