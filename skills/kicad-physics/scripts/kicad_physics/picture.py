"""The picture of a check: the board around the checked tracks, each cut coloured by how far its impedance is off, numbered marks
at the problems of the answer, and what was assumed. Drawn as a PDF page with Helvetica, of which pdftoppm (poppler) makes the PNG."""
import subprocess
import textwrap
import zlib

import numpy as np

from .board import pieces

W = 900                 # points across the page
TEXT = 9                # points, size of the text


def _text(s):
    s = s.replace('Ω', 'ohm').replace('ε', 'e').replace('←', '<-').replace('→', '->').replace('…', '...').replace('ρ', 'rho')
    return s.encode('cp1252', 'replace').replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)')


def _pdf(width, height, content, images=()):
    """One page; images: [(width, height, RGB bytes)], drawn by the content as /Im0, /Im1 ..."""
    xo = b' '.join(b'/Im%d %d 0 R' % (k, 6 + k) for k in range(len(images)))
    objs = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
            b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> '
            b'/XObject << %s >> >> >>' % (width, height, xo),
            b'<< /Length %d >>\nstream\n' % len(content) + content + b'\nendstream',
            b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>']
    for w, h, rgb in images:
        data = zlib.compress(rgb)
        objs.append(b'<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceRGB /BitsPerComponent 8 '
                    b'/Filter /FlateDecode /Length %d >>\nstream\n' % (w, h, len(data)) + data + b'\nendstream')
    out, offsets = bytearray(b'%PDF-1.4\n'), []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b'%d 0 obj\n' % i + o + b'\nendobj\n'
    xref = len(out)
    out += b'xref\n0 %d\n0000000000 65535 f \n' % (len(objs) + 1) + b''.join(b'%010d 00000 n \n' % o for o in offsets)
    out += b'trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n' % (len(objs) + 1, xref)
    return bytes(out)


def circle(x, y, r):
    k = 0.5523 * r
    return (f'{x + r:.2f} {y:.2f} m {x + r:.2f} {y + k:.2f} {x + k:.2f} {y + r:.2f} {x:.2f} {y + r:.2f} c '
            f'{x - k:.2f} {y + r:.2f} {x - r:.2f} {y + k:.2f} {x - r:.2f} {y:.2f} c {x - r:.2f} {y - k:.2f} {x - k:.2f} {y - r:.2f} '
            f'{x:.2f} {y - r:.2f} c {x + k:.2f} {y - r:.2f} {x + r:.2f} {y - k:.2f} {x + r:.2f} {y:.2f} c')


def colour(dev, tol):
    """Grey within tolerance, then blue (low) or red (high), full at twice the tolerance"""
    if abs(dev) <= tol:
        return (0.55, 0.7, 0.55)
    k = min(1, (abs(dev) - tol) / tol)
    return (0.95, 0.55 * (1 - k), 0.4 * (1 - k)) if dev > 0 else (0.35 * (1 - k), 0.45 * (1 - k), 0.95)


def draw(r, d, tol, head, found, out_png):
    ss = r['samples']
    pts = np.array([s['at'] for s in ss])
    (x0, y0), (x1, y1) = pts.min(0) - 3, pts.max(0) + 3
    scale = (W - 40) / (x1 - x0)
    notes = [l for line in head for l in textwrap.wrap(line, 160)]
    top = 20 + (len(notes) + 2) * (TEXT + 3)
    H = int(top + (y1 - y0) * scale + 30)
    X = lambda x: 20 + (x - x0) * scale
    Y = lambda y: H - top - (y - y0) * scale
    c = []
    put = lambda s: c.append(s.encode() if isinstance(s, str) else s)
    put('1 J 1 j')
    inside = lambda p: x0 <= p[0] <= x1 and y0 <= p[1] <= y1
    for p in d['pads']:                                   # pads, light
        for shape in p['shapes'].values():
            if shape and inside(shape[0]):
                put('0.85 0.85 0.85 rg ' + ' '.join(f'{X(a):.2f} {Y(b):.2f} {"m" if i == 0 else "l"}' for i, (a, b) in enumerate(shape)) + ' h f')
    put('0.8 0.8 0.8 RG')
    for t in d['tracks']:                                 # all tracks, light
        for a, b in pieces(t):
            if inside(a) or inside(b):
                put(f"{t['w'] * scale:.2f} w {X(a[0]):.2f} {Y(a[1]):.2f} m {X(b[0]):.2f} {Y(b[1]):.2f} l S")
    for v in d['vias']:
        if inside(v['at']):
            put('0.7 0.7 0.7 rg ' + circle(X(v['at'][0]), Y(v['at'][1]), (v['d'] or 0.5) * scale / 2) + ' f')
    for s in ss:                                          # the cuts, coloured
        u = np.array(s['dir']) * s['len'] / 2
        a, b = np.array(s['at']) - u, np.array(s['at']) + u
        if s.get('z') and s['target'] and (s['kind'] == 'pair') == (s['mode'] == 'd'):
            rgb = colour((s['z'].v - s['target']) / s['target'] * 100, tol)
        elif s['kind'] == 'noplane':
            rgb = (0, 0, 0)
        elif s['mode'] == 'd' and s['kind'] == 'single':
            rgb = (0.95, 0.75, 0.1)
        else:
            continue
        put(f"{rgb[0]:.2f} {rgb[1]:.2f} {rgb[2]:.2f} RG {max(1.5, s['w'] * scale * 1.6):.2f} w "
            f"{X(a[0]):.2f} {Y(a[1]):.2f} m {X(b[0]):.2f} {Y(b[1]):.2f} l S")
    put('BT /F1 8 Tf ET')
    for i, (bad, txt, where) in enumerate(found, 1):          # numbered marks, one per line of the answer
        if where is None:
            continue
        x, y = X(where['at'][0]), Y(where['at'][1])
        put(f'0 0 0 RG 1.2 w {circle(x, y, 6)} S 1 1 1 rg {x + 7:.2f} {y + 1:.2f} {6 + 5 * len(str(i)):.2f} 10 re f')
        put(b'0 0 0 rg BT /F1 9 Tf %.2f %.2f Td (%s) Tj ET' % (x + 8, y + 3, _text(str(i))))
    y = H - 14
    for n, line in enumerate(notes):
        put(b'0 0 0 rg BT /F1 %d Tf 20 %.2f Td (%s) Tj ET' % (TEXT, y, _text(line)))
        y -= TEXT + 3
    legend = [((0.55, 0.7, 0.55), f'within ±{tol:g} %'), ((0.95, 0.2, 0.15), 'too high'), ((0.2, 0.3, 0.95), 'too low'),
              ((0.95, 0.75, 0.1), 'pair apart'), ((0, 0, 0), 'no plane'), ((0.8, 0.8, 0.8), 'other copper')]
    x = 20
    for rgb, label in legend:
        put(f'{rgb[0]} {rgb[1]} {rgb[2]} rg {x} {y - 2:.2f} 14 6 re f')
        put(b'0 0 0 rg BT /F1 %d Tf %.2f %.2f Td (%s) Tj ET' % (TEXT, x + 18, y - 2, _text(label)))
        x += 30 + 5 * len(label)
    put(b'0.3 0.3 0.3 rg BT /F1 8 Tf 20 8 Td (%s) Tj ET' % _text(f'x {x0:.0f}..{x1:.0f} mm, y {y0:.0f}..{y1:.0f} mm (y down, as in KiCad); '
                                                                f'rings with numbers: the problems of the answer'))
    written(out_png, W, H, b'\n'.join(c))


STOPS = np.array([[0.27, 0.0, 0.33], [0.23, 0.32, 0.55], [0.13, 0.57, 0.55], [0.37, 0.79, 0.38], [0.99, 0.91, 0.14]])   # dark to light


def shade(x):
    """Colours for values 0..1 (nan: light grey), as uint8 RGB"""
    k = np.clip(np.nan_to_num(x, nan=0), 0, 1) * (len(STOPS) - 1)
    i = np.minimum(k.astype(int), len(STOPS) - 2)
    c = STOPS[i] + (STOPS[i + 1] - STOPS[i]) * (k - i)[..., None]
    c[np.isnan(x)] = 0.92
    return (c * 255).astype(np.uint8)


def written(png, width, height, content, images=()):
    subprocess.run(['pdftoppm', '-png', '-r', '120', '-singlefile', '-', png[:-4]], input=_pdf(width, height, content, images), check=True)


def round_steps(top):
    """0, and round values up to `top`, four to seven of them"""
    step = 10 ** np.floor(np.log10(top / 4))
    step = next(k * step for k in (10, 5, 2.5, 2, 1) if top / (k * step) >= 3.99)
    return [k * step for k in range(int(top / step + 1e-9) + 1)]


def ranges(r):
    """What the maps of a drop show: {layers, drop_mV: its most, density: (least, most) in A/mm² of the colours, x, y: mm}, and the cells they are of"""
    cells, lay, V, Jm, (x0, y0, h, W, H) = r['maps']
    ok = np.isfinite(V)
    p99 = {li: np.percentile(Jm[(lay == li) & ok], 99) for li in np.unique(lay[ok])}
    layers = [li for li, q in sorted(p99.items()) if q >= 0.05 * max(p99.values())]
    sel = np.isin(lay, layers) & ok
    i, j = np.divmod(cells[sel], W)
    i0, i1, j0, j1 = (int(v) for v in (i.min(), i.max() + 1, j.min(), j.max() + 1))
    jmax = max(float(np.percentile(Jm[sel], 99.5)), 1e-9)
    return dict(layers=[r['layers'][li] for li in layers], drop_mV=max(float(np.max(-V[sel])) * 1000, 1e-9), density=(jmax / 300, jmax),
                x=(x0 + j0 * h, x0 + j1 * h), y=(y0 + i0 * h, y0 + i1 * h)), layers, (i0, i1, j0, j1)


def arranged(n, wide, high):
    """(how many of n maps to a row, points per cell) so that a page of 960 x 760 points at most is filled best; no map over 600 points long"""
    def scale(cols):
        rows = -(-n // cols)
        return min((960 - 20 * cols) / cols / wide, (760 - 30 * rows) / rows / high, 600 / max(wide, high))
    return max(((cols, scale(cols)) for cols in range(1, n + 1)), key=lambda x: (round(x[1], 6), -x[0]))


def draw_drop(r, what, title, below, marks, png):
    """what: 'drop' (mV below the source) or 'density' (A/mm², log), a map for each layer that carries a share of the current, cut to where its
    copper is, arranged by its shape, a colour bar at the end of each row, numbered marks. title: the first line large; below: small lines under the
    maps. Returns the picture's width and height. marks: [(number, (x, y))]"""
    cells, lay, V, Jm, (x0, y0, h, W, H) = r['maps']
    ok = np.isfinite(V)
    shown, layers, (i0, i1, j0, j1) = ranges(r)
    vmax, (jmin, jmax) = shown['drop_mV'], shown['density']
    cols, scale = arranged(len(layers), j1 - j0, i1 - i0)             # points per cell
    bin_ = max(1, int(np.ceil(0.8 / scale)))                          # cells per pixel: no more pixels than are seen
    ph, pw = int(np.ceil((i1 - i0) / bin_)), int(np.ceil((j1 - j0) / bin_))
    scale *= bin_                                                     # points per pixel
    PW, PH = pw * scale, ph * scale
    BAR, HEAD = 78, 15                                                # points: a colour bar with its numbers; the title
    CELL = max(PH, 90) + 30                                           # of a row: a bar needs some height for its numbers
    Wp = int(max(30 + cols * (PW + 20) + BAR, 420))
    wrapped = lambda s, size: textwrap.wrap(s, max(30, int((Wp - 40) / (size * 0.52))))
    head = [(s, size) for k, line in enumerate(title) for size in [TEXT if k else HEAD] for s in wrapped(line, size)]
    notes = [s for line in below for s in wrapped(line, TEXT)]
    rows = -(-len(layers) // cols)
    top = 16 + sum(size + 4 for _, size in head)
    Hp = int(top + rows * CELL + len(notes) * (TEXT + 3) + 24)
    c, images = [], []
    put = lambda s: c.append(s.encode() if isinstance(s, str) else s)
    say = lambda x, y, s, size=TEXT: put(b'0 0 0 rg BT /F1 %d Tf %.2f %.2f Td (%s) Tj ET' % (size, x, y, _text(s)))

    def bar(x, y, height, unit, ticks):
        """ticks: [(0..1, words)], of which one that would lie on an earlier one is left out"""
        images.append((1, 128, shade(np.linspace(1, 0, 128)[:, None]).tobytes()))
        put(f'q 12 0 0 {height:.2f} {x:.2f} {y:.2f} cm /Im{len(images) - 1} Do Q 0 0 0 RG 0.5 w {x:.2f} {y:.2f} 12 {height:.2f} re S')
        say(x, y + height + 4, unit)
        there = []
        for at, words in ticks:
            Y = y + at * height
            if all(abs(Y - o) >= TEXT for o in there):
                there.append(Y)
                put(f'{x + 12:.2f} {Y:.2f} m {x + 15:.2f} {Y:.2f} l S')
                say(x + 17, Y - 3, words)
    unit, by = ('V', 1e-3) if vmax >= 1000 else ('mV', 1) if vmax >= 0.1 else ('µV', 1e3)
    linear = [(1, f'{vmax * by:.3g}'), *((v / (vmax * by), f'{v:g}') for v in round_steps(vmax * by))]
    place = lambda v: np.log(v / jmin) / np.log(jmax / jmin)
    log = [(1, f'> {jmax:.2g}'), (0, f'< {jmin:.2g}'), *((place(v), f'{v:g}') for m in (1, 3) for e in range(-12, 6) for v in [m * 10.0 ** e] if jmin < v < jmax)]
    for n_, li in enumerate(layers):
        m = (lay == li) & ok
        ii, jj = np.divmod(cells[m], W)
        pix = ((ii - i0) // bin_) * pw + (jj - j0) // bin_
        cnt = np.bincount(pix, minlength=ph * pw)
        if what == 'drop':
            img = np.bincount(pix, -V[m] * 1000, ph * pw) / np.maximum(cnt, 1) / vmax
        else:
            jv = np.zeros(ph * pw)
            np.maximum.at(jv, pix, Jm[m])
            img = place(np.maximum(jv, jmin))
        images.append((pw, ph, shade(np.where(cnt == 0, np.nan, img).reshape(ph, pw)).tobytes()))
        X0 = 20 + (n_ % cols) * (PW + 20)
        Y0 = Hp - top - (n_ // cols) * CELL - PH - 14
        put(f'q {PW:.2f} 0 0 {PH:.2f} {X0:.2f} {Y0:.2f} cm /Im{len(images) - 1} Do Q')
        say(X0, Y0 + PH + 4, r['layers'][li])
        if n_ % cols == cols - 1 or n_ == len(layers) - 1:
            tall = max(PH, 90)
            bar(X0 + PW + 14, Y0 + PH - tall, tall, *((unit, linear) if what == 'drop' else ('A/mm²', log)))
        rings = [(str(n), X0 + ((x - x0) / h - j0) / bin_ * scale, Y0 + PH - ((y - y0) / h - i0) / bin_ * scale) for n, (x, y) in marks]
        rings = [(n, X, Y) for n, X, Y in rings if X0 <= X <= X0 + PW and Y0 <= Y <= Y0 + PH]
        boxes = [(X - 6, Y - 6, X + 6, Y + 6) for _, X, Y in rings]
        for n, X, Y in rings:   # its number on the side where no other ring or number is
            w = 3 + 5 * len(n)
            sides = [(X + 7, Y - 5), (X - 7 - w, Y - 5), (X - w / 2, Y + 7), (X - w / 2, Y - 17)]
            over = lambda p: sum(p[0] < b[2] and b[0] < p[0] + w and p[1] < b[3] and b[1] < p[1] + 10 for b in boxes)
            x, y = min(sides, key=over)
            boxes.append((x, y, x + w, y + 10))
            put(f'0 0 0 RG 1.2 w {circle(X, Y, 6)} S 1 1 1 rg {x:.2f} {y:.2f} {w:.2f} 10 re f')
            say(x + 1.5, y + 2, n)
    y = Hp - 8
    for line, size in head:
        y -= size + 4
        say(20, y + 2, line, size)
    y = 12 + len(notes) * (TEXT + 3)
    for line in notes:
        y -= TEXT + 3
        say(20, y, line)
    written(png, Wp, Hp, b'\n'.join(c), images)
    return Wp, Hp
