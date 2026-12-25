"""The picture of a check: the board around the checked tracks, each cut coloured by how far its impedance is off, numbered marks
at the problems of the answer, and what was assumed. Written as a PDF with Helvetica, made a PNG by pdftoppm (poppler)."""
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
    pdf = out_png[:-4] + '.pdf'
    open(pdf, 'wb').write(_pdf(W, H, b'\n'.join(c)))
    subprocess.run(['pdftoppm', '-png', '-r', '120', '-singlefile', pdf, out_png[:-4]], check=True)
    return out_png


STOPS = np.array([[0.27, 0.0, 0.33], [0.23, 0.32, 0.55], [0.13, 0.57, 0.55], [0.37, 0.79, 0.38], [0.99, 0.91, 0.14]])   # dark to light


def shade(x):
    """Colours for values 0..1 (nan: light grey), as uint8 RGB"""
    k = np.clip(np.nan_to_num(x, nan=0), 0, 1) * (len(STOPS) - 1)
    i = np.minimum(k.astype(int), len(STOPS) - 2)
    c = STOPS[i] + (STOPS[i + 1] - STOPS[i]) * (k - i)[..., None]
    c[np.isnan(x)] = 0.92
    return (c * 255).astype(np.uint8)


def draw_drop(r, head, marks, out_png):
    """For each layer that carries a share of the current: the drop (mV below the source) over the current density (A/mm², log),
    cut to where its copper is, three layers to a row, with numbered marks. marks: [(number, (x, y))]"""
    cells, lay, V, Jm, (x0, y0, h, W, H) = r['maps']
    ok = np.isfinite(V)
    p99 = {li: np.percentile(Jm[(lay == li) & ok], 99) for li in np.unique(lay[ok])}
    layers = [li for li, q in sorted(p99.items()) if q >= 0.05 * max(p99.values())]
    sel = np.isin(lay, layers) & ok
    i, j = np.divmod(cells[sel], W)
    i0, i1, j0, j1 = i.min(), i.max() + 1, j.min(), j.max() + 1
    bin_ = max(1, int(np.ceil(max(i1 - i0, j1 - j0) / 360)))          # cells per pixel
    ph, pw = int(np.ceil((i1 - i0) / bin_)), int(np.ceil((j1 - j0) / bin_))
    scale = 300 / max(ph, pw)                                         # points per pixel: a panel's long side 300 pt
    vmax = max(np.max(-V[sel]) * 1000, 1e-9)
    jmax = max(np.percentile(Jm[sel], 99.5), 1e-9)
    cols = min(3, len(layers))
    PW, PH = pw * scale, ph * scale
    Wp = int(30 + cols * (PW + 20))
    head = head + [f'Pictures: dark to light, drop 0..{vmax:.2f} mV, current density {jmax / 300:.2g}..{jmax:.2g} A/mm² (log); grey: no '
                   f'copper of the net; x {x0 + j0 * h:.1f}..{x0 + j1 * h:.1f} mm, y {y0 + i0 * h:.1f}..{y0 + i1 * h:.1f} mm (y down, '
                   'as in KiCad); layers that carry under 5 % of the most are left out']
    notes = [l for line in head for l in textwrap.wrap(line, max(60, int((Wp - 40) / (TEXT * 0.52))))]
    top = 20 + (len(notes) + 1) * (TEXT + 3)
    rows = -(-len(layers) // cols)
    Hp = int(top + rows * 2 * (PH + 30) + 30)
    c, images = [], []
    put = lambda s: c.append(s.encode() if isinstance(s, str) else s)
    for n_, li in enumerate(layers):
        m = (lay == li) & ok
        ii, jj = np.divmod(cells[m], W)
        pix = ((ii - i0) // bin_) * pw + (jj - j0) // bin_
        cnt = np.bincount(pix, minlength=ph * pw)
        vv = np.bincount(pix, -V[m] * 1000, ph * pw) / np.maximum(cnt, 1)
        jv = np.zeros(ph * pw)
        np.maximum.at(jv, pix, Jm[m])
        empty = cnt == 0
        for row, (what, img) in enumerate((('drop, mV below the source', vv / vmax),
                                          ('current density, A/mm² (log)', np.log10(np.maximum(jv, jmax / 300) / (jmax / 300)) / np.log10(300)))):
            img = np.where(empty, np.nan, img).reshape(ph, pw)
            images.append((pw, ph, shade(img).tobytes()))
            X0 = 20 + (n_ % cols) * (PW + 20)
            Y0 = Hp - top - ((n_ // cols) * 2 + row + 1) * (PH + 30) + 10
            put(f'q {PW:.2f} 0 0 {PH:.2f} {X0:.2f} {Y0:.2f} cm /Im{len(images) - 1} Do Q')
            put(b'0 0 0 rg BT /F1 %d Tf %.2f %.2f Td (%s) Tj ET' % (TEXT, X0, Y0 + PH + 4, _text(f"{r['layers'][li]}: {what}")))
            for n, (x, y) in marks:
                X = X0 + ((x - x0) / h - j0) / bin_ * scale
                Y = Y0 + PH - ((y - y0) / h - i0) / bin_ * scale
                if X0 <= X <= X0 + PW and Y0 <= Y <= Y0 + PH:
                    put(f'0 0 0 RG 1.2 w {circle(X, Y, 6)} S 1 1 1 rg {X + 7:.2f} {Y + 1:.2f} {6 + 5 * len(str(n)):.2f} 10 re f')
                    put(b'0 0 0 rg BT /F1 9 Tf %.2f %.2f Td (%s) Tj ET' % (X + 8, Y + 3, _text(str(n))))
    y = Hp - 14
    for line in notes:
        put(b'0 0 0 rg BT /F1 %d Tf 20 %.2f Td (%s) Tj ET' % (TEXT, y, _text(line)))
        y -= TEXT + 3
    pdf = out_png[:-4] + '.pdf'
    open(pdf, 'wb').write(_pdf(Wp, Hp, b'\n'.join(c), images))
    subprocess.run(['pdftoppm', '-png', '-r', '120', '-singlefile', pdf, out_png[:-4]], check=True)
    return out_png
