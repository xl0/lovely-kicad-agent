"""Pictures of the open documents, unsaved edits included.

KiCad draws them itself where it can: `view`, and in `look` what the person's window can show, in their layers and colours. The rest
(another sheet, chosen layers, the back, a KiCad without a window) is its PDF plot, cut to the area by pdftoppm (poppler)."""
import contextlib
import glob
import hashlib
import itertools
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import zlib

from kipy.board_jobs import PlotSettings
from kipy.board_types import ArcTrack, Track, Via
from kipy.geometry import Box2
from kipy.proto.board.board_jobs_pb2 import PlotDrillMarks
from kipy.schematic_jobs import PlotSettings as SheetPlotSettings

from .board import around, layer_name
from .calllog import timed
from .children import how, start
from .schematic import mm, sheet_key, vec
from .session import PREFIX, Problem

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
            if all(p.sheet.path.proto != sheet.path.proto for p in found):
                raise Problem(f'{t} is on sheet {found[0].sheet.name!r}, not on {sheet.name!r}: a picture shows one sheet')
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


def view(document, out=None):
    """What the person sees of a document, as `look` returns it. Not as KiCad draws it if a rule check of ours left its markers there:
    they would hide the copper. Then a plot of the same area: of the side they work on, or of the inner layer."""
    if document.left_markers():
        text = document.api.get_view().text
        x1, x2, y1, y2 = map(float, re.search(r'Visible area: x ([-\d.]+) to ([-\d.]+) mm, y ([-\d.]+) to ([-\d.]+) mm', text).groups())
        layers = None
        if document.name == 'board':
            active = layer_name(document.api.get_active_layer())
            layers = SIDES['back' if active.startswith('B.') else 'front'] if active[:2] in ('F.', 'B.') or not active.endswith('.Cu') else [active, 'Edge.Cuts']
        return look(document, area=(x1, y1, x2, y2), layers=layers, out=out)
    return taken(document, document.api.capture_view(), out, f"the person's view of the {document.name}")


def taken(document, snapshot, out, what):
    out = target(document, out)
    shutil.copyfile(snapshot.path, out)  # KiCad removes its own after a while
    (x, y), (w, h) = (((v.x_nm / 1e6, v.y_nm / 1e6)) for v in (snapshot.area.position, snapshot.area.size))
    return out, (x, y, x + w, y + h), snapshot.width / w, what


def look(document, targets=(), area=None, sheet=None, layers=None, side='front', out=None, width=1600):
    """Writes a PNG and returns (path, (x1, y1, x2, y2) in mm, pixels per mm, what it shows). Of the board or a sheet: what
    is around `targets` (references, pins, nets), or `area` in mm, or all of it."""
    window = not document.session.headless
    marked = document.left_markers()  # KiCad would draw them: the plot does not
    if document.name == 'board':
        what = 'board'
        area = area or (board_area(document, targets) if targets else widened([document.outline()], 2) if document.outline() else None)
        drawn = window and not layers and side == 'front' and not marked
    else:
        if targets and not area:
            area, sheet = sheet_area(document, targets, document.sheet(sheet) if sheet else None)
        shown = tuple(i.value for i in document.api.get_view().sheet.path) if window else None
        sheets = [s[3] for s in document.sheets()]
        sheet = document.sheet(sheet) if isinstance(sheet, (str, int)) else sheet or next((s for s in sheets if sheet_key(s) == shown), sheets[0])
        what = f'sheet {sheet.name!r}'
        drawn = window and sheet_key(sheet) == shown and not marked
    if drawn:
        box = Box2.from_pos_size(vec(area[:2]), vec((area[2] - area[0], area[3] - area[1]))) if area else None
        layers_shown = ', the layers the person has visible' if document.name == 'board' else ''
        size = {'height': width} if area and area[3] - area[1] > area[2] - area[0] else {'width': width}  # no side is longer than that
        return taken(document, document.api.render_area(box, **size), out, what + layers_shown)
    if not shutil.which('pdftoppm'):
        raise Problem('pdftoppm is missing (package poppler-utils)')
    out = target(document, out)
    with tempfile.TemporaryDirectory() as tmp:
        pdf = f'{tmp}/plot.pdf'
        if document.name == 'board':
            layers = layers or SIDES[side]
            settings = PlotSettings()
            settings.layers = [document.layer(l) for l in layers]
            settings.scale = 1
            settings.plot_reference_designators = True
            settings.proto.drill_marks = PlotDrillMarks.PDM_FULL
            settings.variant = document.variant()
            result = document.api.export_pdf(pdf, settings, single_document=False)  # True: a page for each layer
            what += ', ' + ' '.join(layers)
        else:
            settings = SheetPlotSettings()
            settings.plot_drawing_sheet = True
            settings.variant = document.variant()
            result = document.api.for_sheet(sheet).export_pdf(pdf, settings)
        if marked:
            what += " (a plot, as the markers of the rule check are in the person's editor)"
        if not os.path.exists(pdf):
            raise Problem(f'KiCad exported nothing: {result.proto.message}')
        asked = area
        area, scale = cut(pdf, area, width, out)
        if asked and tuple(asked) != area:
            what += f" (cut at the page's edge; asked for {','.join(f'{v:g}' for v in asked)})"
    return out, area, scale, what


def on_copy(document, command, out):
    """Runs `kicad-cli pcb` with this command on a copy of the open board, unsaved edits included, on half the CPUs and niced. Returns the parts
    whose 3D models it did not find, and the files it could not read: it ends with an error then, though the file is whole but for them"""
    cpus = sorted(os.sched_getaffinity(0))
    with tempfile.TemporaryDirectory() as tmp:
        copy = f'{tmp}/{os.path.basename(document.session.project)}.kicad_pcb'
        made = f'{tmp}/made{os.path.splitext(out)[1]}'
        document.api.save_as(copy)
        with open(copy) as f:
            text = f.read()
        # 3D models named from the project's folder are there, not beside the copy
        text = re.sub(r'(\(model\s+")(?:\$[{(]KIPRJMOD[})]/|(?![/$]|kicad-embed:))',
                      lambda m: m[1] + os.path.dirname(os.path.abspath(document.session.project)) + '/', text)
        with open(copy, 'w') as f:
            f.write(text)
        process = start(['nice', f'{PREFIX}/bin/kicad-cli', 'pcb', *command, '-o', made, copy], lambda: os.sched_setaffinity(0, cpus[:max(1, len(cpus) // 2)]),
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        with timed('tools'):
            said, wrong = process.communicate()
        bare = [a or os.path.basename(b) for a, b in re.findall(r"^(?:Could not add 3D model for (.+)\.|No model for filename '(.+)'\.?)$", said + '\n' + wrong, re.M)]
        if process.returncode and not bare or not os.path.exists(made):
            raise Problem(f'KiCad made nothing ({how(process)}): {(wrong or said).strip()[-500:]}')
        shutil.move(made, out)
    return bare


def render(document, targets=(), area=None, side='top', rotate=None, high=False, out=None, width=1600):
    """A 3D picture of the board as it is open, unsaved edits included; returns (path, what it shows). All of it, or what is around
    `targets` or `area` (from the top or bottom). Not in the person's own KiCad: it would take all CPUs and stop the window."""
    if width < 200:  # asked for 32x32, KiCad takes memory without end; what it draws is some pixels less than asked
        raise Problem('a 3D picture is 200 pixels wide or more')
    edge = side not in ('top', 'bottom')
    if edge and (targets or area):
        raise Problem('targets and --area are seen from the top or bottom')
    outline = document.outline()
    if targets or area:
        if not outline:
            raise Problem('the board has no outline: no place is known in a 3D picture without one')
        area = area or board_area(document, targets)
    out = target(document, out)
    args = ['--side', side, '--quality', 'high' if high else 'basic', '--preset', 'legacy colors', '-w', str(width)]  # the look of the made board
    if outline and not edge and not rotate:
        x1, y1, x2, y2 = area or outline
        height = min(max(round(width * (y2 - y1) / (x2 - x1)), width // 3, 200), width)
    else:
        height = max(width * 9 // 16, 200)
    args += ['--height', str(height)]
    if outline and not edge and (area or not rotate):
        x1, y1, x2, y2 = area or outline
        # At zoom 1 KiCad draws the board's longer side as 0.964 of the picture's height; the pivot is from its middle, in cm, y up
        longer = max(outline[2] - outline[0], outline[3] - outline[1])
        zoom = 0.94 * min(width / (x2 - x1), height / (y2 - y1)) / (0.964 * height / longer)
        args += ['--zoom', f'{zoom:.3f}']
        if area:
            args += ['--pivot', f'{(x1 + x2 - outline[0] - outline[2]) / 20:.3f},{(outline[1] + outline[3] - y1 - y2) / 20:.3f},0']
    if rotate:
        args += ['--rotate', rotate]
    if variant := document.variant():
        args += ['--variant', variant]
    on_copy(document, ['render', *args], out)
    seen = {'top': 'from the top', 'bottom': 'from the bottom'}.get(side, f'from the {side} edge')
    return out, f'board in 3D, {seen}' + (f', turned {rotate}' if rotate else '') + (', around ' + ' '.join(targets) if targets else '')


def target(document, out):
    """The file to write. Unnamed, it is a new one in the project's own directory: whoever else looks at it keeps their picture.
    Those of yesterday go."""
    if not out:
        project = document.session.project
        d = f'{tempfile.gettempdir()}/kicad-look/{os.path.basename(project)}-{hashlib.sha1(os.path.realpath(project).encode()).hexdigest()[:6]}'
        for old in glob.glob(f'{glob.escape(d)}/*.png'):
            with contextlib.suppress(FileNotFoundError):  # another one tidies up too
                if os.path.getmtime(old) < time.time() - 86400:
                    os.remove(old)
        out = f'{d}/{document.name}-{time.strftime("%H%M%S")}-{os.getpid()}-{next(COUNT)}.png'
    out = os.path.abspath(out)
    if not out.endswith('.png'):
        raise Problem(f'{out}: the picture is a PNG, name it .png')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    return out


def cut(pdf, area, width, out):
    """Makes the area (mm; None: all) of a plot at 1:1 a PNG, `width` pixels on its longer side. Returns that area, no more than the page,
    and the pixels per mm."""
    size = page(pdf)
    area = area or (0, 0, *size)
    area = max(area[0], 0), max(area[1], 0), min(area[2], size[0]), min(area[3], size[1])
    w, h = area[2] - area[0], area[3] - area[1]
    if w <= 0 or h <= 0:
        raise Problem('that is outside the page')
    scale = min(width / w, width / h)
    subprocess.run(['pdftoppm', '-png', '-singlefile', '-r', f'{scale * 25.4:.4f}', '-x', str(round(area[0] * scale)), '-y',
                    str(round(area[1] * scale)), '-W', str(round(w * scale)), '-H', str(round(h * scale)), pdf, out[:-4]], check=True)
    return area, scale


def side_by_side(pdfs, area, width, out):
    """The same area of plots at 1:1 as one PNG, the first left of or above the second, whichever shows more, no longer than `width` pixels. Returns the
    area, the pixels per mm, and whether they are beside each other"""
    size = page(pdfs[0])
    area = max(area[0], 0), max(area[1], 0), min(area[2], size[0]), min(area[3], size[1])
    w, h, gap = area[2] - area[0], area[3] - area[1], 12
    if w <= 0 or h <= 0:
        raise Problem('that is outside the page')
    beside, above = min((width - gap) / 2 / w, width / h), min(width / w, (width - gap) / 2 / h)
    scale, pictures = max(beside, above), []
    for pdf in pdfs:
        raw = subprocess.run(['pdftoppm', '-singlefile', '-r', f'{scale * 25.4:.4f}', '-x', str(round(area[0] * scale)), '-y', str(round(area[1] * scale)),
                              '-W', str(round(w * scale)), '-H', str(round(h * scale)), pdf], check=True, capture_output=True).stdout
        _, sizes, _, pixels = raw.split(b'\n', 3)  # P6
        n, rows = map(int, sizes.split())
        pictures.append([pixels[3 * n * k:3 * n * (k + 1)] for k in range(rows)])
    if beside > above:
        rows = [(b'\0' * 3 * gap).join(x) for x in zip(*pictures)]
    else:
        rows = [*pictures[0], *[b'\0' * len(pictures[0][0])] * gap, *pictures[1]]
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    with open(out, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', len(rows[0]) // 3, len(rows), 8, 2, 0, 0, 0)) +
                chunk(b'IDAT', zlib.compress(b''.join(b'\0' + x for x in rows))) + chunk(b'IEND', b''))
    return area, scale, beside > above


def page(pdf):
    """The first page's size, mm."""
    text = subprocess.run(['pdfinfo', pdf], check=True, capture_output=True, text=True).stdout
    size = next(l for l in text.splitlines() if l.startswith('Page size')).split()
    return float(size[2]) / 72 * 25.4, float(size[4]) / 72 * 25.4
