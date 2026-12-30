"""DC voltage drop and current density on one net.

The net's copper on each layer is cut into square cells of side h; only cells with copper are nodes. Two neighbouring cells are
joined by the copper that crosses their common face: of SUB samples along it on either side, the share where both are copper,
times t / rho. A slot on the face cuts it, a neck counts by its width. A cell that holds copper on both sides of a gap narrower
than itself would join what is apart: such cells make the cells smaller, and the answer refuses if they can't be made small
enough.

Vias and plated holes join the layers by their barrels; the source is one node at 0 V over all its pads, each load one node over
its pads (a soldered lead: one potential, not a point), drawing its current. h starts from the finest copper that carries
current (tracks, fills' narrowest copper, drills, pads); solved on cells 4h, 2h and h, and on h moved by half a cell: the value
is the mean of the last two, its error three times the last change (or half the one before, if larger) and twice the difference
the move made. If that is more than ERR of the drop, h is halved, as long as the net stays under MAX_NODES."""
import math
import re
import sys
import time

import numpy as np
import pyamg
import scipy.sparse as sp
import scipy.sparse.linalg as spl
from scipy import ndimage
from scipy.sparse import csgraph

from .board import pieces

RHO_20 = 1.72e-5      # ohm mm, annealed copper at 20 °C (IEC 60028)
ALPHA = 0.00393       # per K
SUB = 7               # lines across a face, samples along a cell
ERR = 0.03            # wanted error of a drop, relative
MAX_NODES = 6e6       # cells of all layers at the finest; beyond, the answer says what it would need
BAND = 64             # sub-rows per band of the polygon edge index


class Problem(Exception):
    pass


def contacts_of(d, net, names):
    """Pads named REF or REF.PAD (all of a part's pads on the net, or one)"""
    out = []
    for name in names:
        ref, _, num = name.partition('.')
        ps = [p for p in d['pads'] if p['ref'] == ref and (not num or p['num'] == num)]
        if not ps:
            raise Problem(f'no pad {name} on the board')
        on = [p for p in ps if p['net'] == net]
        if not on:
            raise Problem(f"{name} is on {', '.join(sorted({p['net'] for p in ps}))}, not on {net}")
        out += on
    return out


class Layer:
    """The net's copper on one layer, as samples on a grid of h / SUB from origin (x0, y0)"""

    def __init__(self, polys, caps, drills, x0, y0, h):
        self.x0, self.y0, self.h, self.hs = x0, y0, h, h / SUB
        self.drills = drills                           # [(center, r)]
        self.caps = {}                                 # [(A, B, r)] by band of sub-rows they reach
        for cap in caps:
            A, B, r = cap
            for b in range(int(np.floor((min(A[1], B[1]) - r - y0) / self.hs / BAND)), int(np.floor((max(A[1], B[1]) + r - y0) / self.hs / BAND)) + 1):
                self.caps.setdefault(b, []).append(cap)
        # boxes of all copper (x0, x1, y0, y1): which columns a band of rows has to look at
        boxes = [(min(A[0], B[0]) - r, max(A[0], B[0]) + r, min(A[1], B[1]) - r, max(A[1], B[1]) + r) for A, B, r in caps]
        boxes += [(np.min(np.asarray(rings[0])[:, 0]), np.max(np.asarray(rings[0])[:, 0]), np.min(np.asarray(rings[0])[:, 1]),
                   np.max(np.asarray(rings[0])[:, 1])) for rings in polys if len(rings[0]) >= 3]
        self.boxes = np.array(boxes).reshape(-1, 4)
        self.edges, self.index = [], {}
        for k, rings in enumerate(polys):              # each polygon even-odd on its own; polygons are unioned
            E = np.vstack([np.hstack([np.asarray(r), np.roll(np.asarray(r), -1, 0), np.full((len(r), 1), k)]) for r in rings if len(r) >= 3])
            self.edges.append(E)
        if self.edges:
            E = np.vstack(self.edges)
            b0 = np.floor((np.minimum(E[:, 1], E[:, 3]) - y0) / self.hs / BAND).astype(int)
            b1 = np.floor((np.maximum(E[:, 1], E[:, 3]) - y0) / self.hs / BAND).astype(int)
            for i in range(len(E)):
                for b in range(b0[i], b1[i] + 1):
                    self.index.setdefault(b, []).append(i)
            self.E = E
            self.index = {b: np.array(v) for b, v in self.index.items()}

    def spans(self, i0, i1, W):
        """Column intervals [(c0, c1)] of cells, one cell wider each side, where copper may be in cell rows i0..i1-1"""
        y0, y1 = self.y0 + i0 * self.h, self.y0 + i1 * self.h
        B = self.boxes[(self.boxes[:, 3] >= y0) & (self.boxes[:, 2] <= y1)]
        if not len(B):
            return []
        iv = sorted(zip(np.maximum(0, np.floor((B[:, 0] - self.x0) / self.h).astype(int) - 1),
                        np.minimum(W, np.floor((B[:, 1] - self.x0) / self.h).astype(int) + 2)))
        out = [list(iv[0])]
        for a, b in iv[1:]:
            if a <= out[-1][1] + 48:                   # near ones together: fewer, longer pieces are quicker
                out[-1][1] = max(out[-1][1], b)
            else:
                out.append([a, b])
        return out

    def rows(self, r0, r1, c0, c1):
        """Samples of sub-rows r0..r1-1, sub-columns c0..c1-1: True where copper"""
        hs = self.hs
        m = np.zeros((r1 - r0, c1 - c0), bool)
        ys = self.y0 + (np.arange(r0, r1) + 0.5) * hs
        xs = self.x0 + (np.arange(c0, c1) + 0.5) * hs
        if self.edges:
            for i, y in enumerate(ys):
                cand = self.index.get(int(np.floor((y - self.y0) / hs / BAND)))
                if cand is None:
                    continue
                e = self.E[cand]
                cross = (e[:, 1] > y) != (e[:, 3] > y)
                if not cross.any():
                    continue
                e = e[cross]
                xi = e[:, 0] + (y - e[:, 1]) * (e[:, 2] - e[:, 0]) / (e[:, 3] - e[:, 1])
                for k in np.unique(e[:, 4]):
                    xk = np.sort(xi[e[:, 4] == k])
                    for a, b in zip(xk[0::2], xk[1::2]):
                        j0, j1 = np.searchsorted(xs, a), np.searchsorted(xs, b)
                        m[i, j0:j1] = True
        yy, xx = ys[:, None], xs[None, :]
        bands = range(int(np.floor(r0 / BAND)), int(np.floor((r1 - 1) / BAND)) + 1)
        near = {id(c): c for b in bands for c in self.caps.get(b, [])}
        for A, B, r in near.values():
            if max(A[1], B[1]) + r < ys[0] or min(A[1], B[1]) - r > ys[-1] or max(A[0], B[0]) + r < xs[0] or min(A[0], B[0]) - r > xs[-1]:
                continue
            ab = B - A
            t = np.clip(((xx - A[0]) * ab[0] + (yy - A[1]) * ab[1]) / max(ab @ ab, 1e-18), 0, 1)
            m |= (xx - A[0] - t * ab[0]) ** 2 + (yy - A[1] - t * ab[1]) ** 2 <= r * r
        for c, r in self.drills:
            if c[1] + r < ys[0] or c[1] - r > ys[-1]:
                continue
            m &= (xx - c[0]) ** 2 + (yy - c[1]) ** 2 > r * r
        return m


def grid(layer, H, W):
    """Cells of one layer: (ids i*W+j of cells with copper, their copper share, x-links (a, b, share), y-links, cells holding a
    gap narrower than themselves). Only the columns where copper may be are looked at."""
    S = SUB
    cells, cover, xl, yl, gaps = [], [], [], [], []
    seen, before = {}, {}                              # rows of cells already sampled, this and the last row of cells
    for i in range(H):
        seen, before = {}, seen
        for c0, c1 in layer.spans(i - 1, i + 2, W):
            w = c1 - c0

            def row(k):
                if not 0 <= k < H:
                    return np.zeros((S, w * S), bool)
                key = (k, c0, c1)
                if key not in seen:
                    seen[key] = before.get(key)
                    if seen[key] is None:
                        seen[key] = layer.rows(k * S, (k + 1) * S, c0 * S, c1 * S)
                return seen[key]

            cur = row(i)
            if not cur.any():
                continue
            nxt = row(i + 1)
            base = i * W + c0
            f = cur.reshape(S, w, S).mean((0, 2))
            on = np.nonzero(f > 0)[0]
            cells.append(base + on)
            cover.append(f[on])
            # x: the share of the face between cells j and j+1 that copper crosses (the samples on either side of it)
            a = np.arange(w - 1) * S + S - 1
            share = (cur[:, a] & cur[:, a + 1]).sum(0) / S
            k = np.nonzero(share > 0)[0]
            xl.append((base + k, base + k + 1, share[k]))
            # y: likewise across the face between rows i and i+1
            share = (cur[S - 1] & nxt[0]).reshape(w, S).sum(1) / S
            k = np.nonzero(share > 0)[0]
            yl.append((base + k, base + W + k, share[k]))
            # a gap inside a cell: copper, then none, then copper again along one sub-row or sub-column of it; that matters
            # only if the two sides don't join within the cells round it (a slot, not the edge of a round hole)
            part = np.nonzero((f > 0) & (f < 1))[0]            # a full cell holds no gap
            blocks = cur.reshape(S, w, S)[:, part]
            flagged = set()
            for bl in (blocks, blocks.transpose(2, 1, 0)):
                first, last = np.argmax(bl, 2), S - 1 - np.argmax(bl[:, :, ::-1], 2)
                n1 = bl.sum(2)
                flagged |= set(part[np.nonzero(((n1 > 0) & (last - first + 1 > n1)).any(0))[0]])
            if flagged:
                band = np.concatenate([row(i - 1), cur, nxt])
                for j in flagged:
                    j0 = max(0, j - 1)
                    lab, _ = ndimage.label(band[:, j0 * S:(j + 2) * S])
                    inner = lab[S:2 * S, (j - j0) * S:(j - j0 + 1) * S]
                    if len(np.unique(inner[inner > 0])) > 1:
                        gaps.append(base + j)
    cat = lambda xs, k: np.concatenate([x[k] for x in xs]) if xs else np.zeros(0)
    ids = np.concatenate(cells) if cells else np.zeros(0, int)
    order = np.argsort(ids, kind='stable')             # spans of one row come in their order; keep the ids sorted
    return (ids[order], (np.concatenate(cover) if cover else np.zeros(0))[order],
            (cat(xl, 0).astype(int), cat(xl, 1).astype(int), cat(xl, 2)), (cat(yl, 0).astype(int), cat(yl, 1).astype(int), cat(yl, 2)),
            np.array(sorted(set(gaps)), int))


class Unsettled(Problem):
    pass


LONG = 120          # s: a solve that would take longer stops at the cells it has, unless `long`
FLOOR = 0.005       # the least error told, relative
BIG = 0.15          # a relative error above which the answer says NOT RESOLVED
DIRECT = 1.5e6      # unknowns solved directly; above, multigrid, which takes minutes and only with `long`
DRILL = 0.1         # mm: a via's drill where KiCad gives one no fab drills (a microvia's, assumed)


def solve(d, net, source, loads, sense=(), temp=None, plating=None, cell=None, drill=None, long=False):
    """loads: [(name, [pads], amperes)]. Returns the result of the finest cells, with err (on the drops) from the steps before.
    Cells holding a gap finer than themselves are solved twice, joined and cut there: the truth lies between (Rayleigh's
    monotonicity), told as the middle ± half the range; wide, with the place named."""
    t0 = time.time()
    rho = RHO_20 * (1 + ALPHA * ((25 if temp is None else temp) - 20))
    plating = 0.025 if plating is None else plating
    src = contacts_of(d, net, source)
    lds = [(name, contacts_of(d, net, ps), amps) for name, ps, amps in loads]
    sns = contacts_of(d, net, sense) if sense else []
    odd = [v for v in d['vias'] if v['net'] == net and not 0.05 <= v['drill'] < (v['d'] or np.inf)]
    drilled = None
    if odd or drill:
        drilled = (len(odd), drill or DRILL, drill is not None, odd[0]['drill'] if odd else None)
        d = dict(d, vias=[dict(v, drill=drill or DRILL) if v in odd or drill else v for v in d['vias']])
    # the finest feature that carries current: tracks, the fills' narrowest copper, drills (their walls), pads
    feats = [t['w'] / 4 for t in d['tracks'] if t['net'] == net] + [z['narrow'] / 3 for z in d['zones'] if z['net'] == net and z.get('narrow')]
    feats += [v['drill'] / 6 for v in d['vias'] if v['net'] == net] + [p['drill'] / 6 for p in d['pads'] if p['net'] == net and p.get('drill')]
    feats += [min(np.ptp(np.array(s_), 0)) / 3 for p in d['pads'] if p['net'] == net for s_ in p['shapes'].values()]
    narrow = min(feats, default=0.1)
    h = 4 * (cell or min(0.1, max(0.01, narrow)))      # the two coarser ones only for the error
    runs, note, bound = [], None, None
    step = lambda k, x, y: abs(x[k] - y[k])
    rel = lambda r_: max(e / max(r_['drop'][k], 1e-12) for k, e in r_['err'].items())

    def opened(fine):
        """The same cells with those that hold a gap cut out: {load: drop}, or None if then nothing joins a load"""
        try:
            return one(d, net, rho, plating, src, lds, sns, fine['cell_mm'], open_gaps=True)['drop']
        except Problem:
            return None

    while True:
        t1 = time.time()
        try:
            r = one(d, net, rho, plating, src, lds, sns, h)
        except Unsettled as e:
            if len(runs) < 3:
                raise
            note = f"{e}: the cells stay at {runs[-1]['cell_mm']:.4f} mm"
            break
        r['took'] = time.time() - t1
        runs.append(r)
        if len(runs) >= 3:
            a_, prev, fine = runs[-3:]
            # three times the last change, or half the one before if that was larger: two cells that happen to agree
            # while both miss a feature don't make a small error
            fine['err'] = {k: 3 * max(step(k, fine['drop'], prev['drop']), step(k, prev['drop'], a_['drop']) / 2) for k in fine['drop']}
            fine['sense_err'] = {k: 3 * max(step(k, fine['sense'], prev['sense']), step(k, prev['sense'], a_['sense']) / 2)
                                 for k in fine['sense']}
            if cell or rel(fine) <= ERR:
                # the same cells moved by (half, quarter) a cell: what the copper's place on the grid alone makes (a slot's
                # edge in a cell or between two); the mean of both, that difference twice more in the error
                moved = one(d, net, rho, plating, src, lds, sns, h, shift=0.5)
                for what, e in (('drop', 'err'), ('sense', 'sense_err')):
                    for k in fine[what]:
                        fine[e][k] += 2 * abs(fine[what][k] - moved[what][k])
                        fine[what][k] = (fine[what][k] + moved[what][k]) / 2
                if not len(fine['gaps']) and (cell or rel(fine) <= ERR):
                    break
                if len(fine['gaps']) and rel(fine) <= ERR:
                    bound = (fine, opened(fine))
                    if bound[1] is not None and all(bound[1][k] - fine['drop'][k] <= ERR * fine['drop'][k] for k in fine['drop']):
                        break                      # whatever the gap is, it changes little: no finer cells for it
                if cell:
                    break
        nxt = runs[-1]['nodes'] * (16 if len(runs) == 1 else 4)
        # the next cells: about 5 times as long, solved twice (moved by half a cell) or three times (a gap: cut there too)
        ahead = runs[-1]['took'] * 5 * ((3 if len(runs[-1]['gaps']) else 2) if len(runs) >= 2 else 1)
        if len(runs) == 1 and not cell and not long and runs[0]['took'] * 55 > LONG and h < 0.25:
            h *= 2                                     # three cell sizes would take too long: all of them coarser
            print(f'{net}: cells of {h / 4:.4f} mm at the finest, to be done in about two minutes', file=sys.stderr, flush=True)
            runs = []
            continue
        if len(runs) >= 3 and nxt > MAX_NODES:
            note = f"the cells can't be made smaller than {h:.4f} mm within {MAX_NODES / 1e6:g} million"
            break
        if len(runs) >= 3 and not long and nxt > DIRECT:
            note = (f"finer cells than {h:.4f} mm would be {nxt / 1e6:.1f} million, for multigrid: minutes (--long to wait)")
            break
        if len(runs) >= 3 and not long and time.time() - t0 + ahead > LONG:
            note = f"finer cells than {h:.4f} mm would take about {ahead:.0f} s more (--long to wait)"
            break
        room = MAX_NODES if long else DIRECT
        if len(runs) == 1 and nxt > room and not cell:
            # the finest copper asks for more cells than there is room for: start coarser, the error will say what it costs
            h *= 2 ** math.ceil(math.log2(math.sqrt(nxt / room)))
            print(f'{net}: cells of {h / 4:.4f} mm at the finest, as many as fit', file=sys.stderr, flush=True)
            runs = []
            continue
        if len(runs) < 3 and nxt > MAX_NODES:
            raise Problem(f"{net} needs over {MAX_NODES / 1e6:g} million cells of {h / (4 if len(runs) == 1 else 2):.4f} mm for its finest "
                          "copper; name a smaller part of it, or a larger cell with --cell MM (then it is less exact)")
        if len(runs) >= 2:
            print(f'cells of {h / 2:.4f} mm: about {ahead:.0f} s', file=sys.stderr, flush=True)
        h /= 2
    fine = runs[-1]
    if 'err' not in fine:
        raise Problem(f'{net}: too few cell sizes for an error ({len(runs)}); give a larger --cell MM')
    if len(fine['gaps']):
        if bound is None or bound[0] is not fine:
            bound = (fine, opened(fine))
        gx, gy = fine['gap_at']
        if bound[1] is None:
            raise Problem(f"{hold(len(fine['gaps']))} a gap narrower than {'itself' if len(fine['gaps']) == 1 else 'themselves'} ({fine['cell_mm']:.4f} mm), the first at "
                          f"({gx:.2f}, {gy:.2f}), and the current must pass there: a slot or clearance finer than the cells; give a "
                          "smaller --cell MM (or --long)")
        wide = []
        for k in fine['drop']:
            lo, hi = sorted((fine['drop'][k], bound[1][k]))
            fine['err'][k] += (hi - lo) / 2
            fine['drop'][k] = (lo + hi) / 2
            if hi - lo > ERR * lo:
                wide.append(k)
        fine['gapped'] = (len(fine['gaps']), (gx, gy), wide)
        if wide:
            note = (f"{hold(len(fine['gaps']))} a gap finer than the cells ({fine['cell_mm']:.4f} mm), the first at ({gx:.2f}, "
                    f"{gy:.2f}): the drop lies between the copper joined and cut there; a smaller --cell MM or --long may tell")
    # never below 0.5 %: where three cell sizes happen to see a pad's edge alike (copper on round coordinates) they agree
    # by chance, not because the pad's edge is where the cells put it
    for what, e in (('drop', 'err'), ('sense', 'sense_err')):
        for k in fine[what]:
            fine[e][k] = max(fine[e][k], FLOOR * abs(fine[what][k]))
    fine.update(rho=rho, temp=temp, plating=plating, seconds=time.time() - t0, note=note, coarse=runs[-2], cell=fine['cell_mm'],
                drilled=drilled)
    return fine


def one(d, net, rho, plating, src, lds, sns, h, shift=0.0, open_gaps=False):
    order = [s for s in d['stackup'] if s['kind'] == 'copper']
    names = [l['layer'] for l in order]
    z, mid = 0.0, {}
    for s in d['stackup']:
        if s['kind'] == 'copper':
            mid[s['layer']] = z + s['t'] / 2
        if s['kind'] != 'mask':
            z += s['t']
    tracks = [t for t in d['tracks'] if t['net'] == net]
    pads = [p for p in d['pads'] if p['net'] == net]
    holes = [(np.array(v['at']), v['d'] / 2, v['drill'] / 2, v['layers']) for v in d['vias'] if v['net'] == net]
    holes += [(np.array(p['at']), None, p['drill'] / 2, names) for p in pads if p.get('drill')]
    pts = [np.array(q) for t in tracks for q in (t['a'], t['b'])] + \
          [np.array(q) for z_ in d['zones'] if z_['net'] == net for q in z_['outline']] + \
          [np.array(q) for p in pads for s in p['shapes'].values() for q in s] + [x[0] for x in holes]
    if not pts:
        raise Problem(f'{net} has no copper')
    # moved by (shift, shift / 2) cells: not along a diagonal, which a 45° neck or slot would not see
    lo, hi = np.min(pts, 0) - (3 - shift * np.array([1, 0.5])) * h, np.max(pts, 0) + 3 * h
    x0, y0 = lo
    W, H = int(math.ceil((hi[0] - lo[0]) / h)), int(math.ceil((hi[1] - lo[1]) / h))
    ids, base = [], 0
    I, J, G, gaps = [], [], [], []
    cover = []
    for li, l in enumerate(order):
        polys = [[z_['outline']] + z_['holes'] for z_ in d['zones'] if z_['net'] == net and z_['layer'] == l['layer']]
        polys += [[p['shapes'][l['layer']]] for p in pads if l['layer'] in p['shapes']]
        caps = [(A, B, t['w'] / 2) for t in tracks if t['layer'] == l['layer'] for A, B in pieces(t)]
        caps += [(at, at, r) for at, r, _, ls in holes if r and l['layer'] in ls]
        drills = [(at, rd) for at, _, rd, _ in holes]
        cells, cov, xl, yl, gp = grid(Layer(polys, caps, drills, x0, y0, h), H, W)
        ids.append(cells)
        cover.append(cov)
        g = l['t'] / rho
        for a, b, share in (xl, yl):
            if open_gaps and len(gp):                 # the cells that hold a gap joined to nothing
                share = share * ~(np.isin(a, gp) | np.isin(b, gp))
            I.append(np.searchsorted(cells, a) + base); J.append(np.searchsorted(cells, b) + base); G.append(g * share)
        gaps.append(gp)
        base += len(cells)
    n = ncell = base
    offs = np.cumsum([0] + [len(c) for c in ids])

    def node(li, i, j):
        """Node of cell (i, j) of layer li, or -1"""
        cid = np.asarray(i) * W + np.asarray(j)
        k = np.searchsorted(ids[li], cid)
        ok = (k < len(ids[li])) & (ids[li][np.minimum(k, len(ids[li]) - 1)] == cid)
        return np.where(ok, k + offs[li], -1)

    def near(li, at, r0, r1):
        cx, cy = (at[0] - x0) / h - 0.5, (at[1] - y0) / h - 0.5
        R = int(r1 / h) + 2
        ii, jj = np.mgrid[int(cy) - R:int(cy) + R + 1, int(cx) - R:int(cx) + R + 1]
        dist = np.hypot(ii - cy, jj - cx) * h
        nd = node(li, ii, jj)
        m = (dist >= r0) & (dist < r1) & (nd >= 0)
        return nd[m], dist[m]

    vias, wall = [], {}
    for at, r_ring, r_drill, layers in holes:
        nodes = []
        for li, l in enumerate(order):
            if l['layer'] not in layers:
                continue
            q, dist = near(li, at, r_drill, r_drill + h)
            if len(q):
                # the drill wall is one node; to the cells round it the radial conductance of a sector, t (2 pi / N) / (rho ln(d/r))
                gw = l['t'] / rho * 2 * math.pi / len(q) / np.log(np.maximum(dist, r_drill + h / 4) / r_drill)
                I.append(np.full(len(q), n)); J.append(q); G.append(gw)
                wall[tuple(at), li] = n
                nodes.append((li, n))
                n += 1
        for (la, na), (lb, nb) in zip(nodes, nodes[1:]):
            gb = math.pi * ((r_drill + plating) ** 2 - r_drill ** 2) / (rho * (mid[names[lb]] - mid[names[la]]))
            I.append(np.array([na])); J.append(np.array([nb])); G.append(np.array([gb]))
            vias.append((at, names[la], names[lb], na, nb, gb))

    def pad_nodes(p):
        """Nodes a pad holds at one potential: its drill walls, or the cells of its copper whose centres it covers"""
        if p.get('drill'):
            return np.array([wall[tuple(np.array(p['at'])), li] for li in range(len(order)) if (tuple(np.array(p['at'])), li) in wall])
        out = []
        for layer, shape in p['shapes'].items():
            li = names.index(layer)
            P = np.array(shape)
            (a0, b0), (a1, b1) = P.min(0), P.max(0)
            jj, ii = np.meshgrid(np.arange(int((a0 - x0) / h), int((a1 - x0) / h) + 2), np.arange(int((b0 - y0) / h), int((b1 - y0) / h) + 2))
            cx, cy = x0 + (jj + 0.5) * h, y0 + (ii + 0.5) * h
            inside = np.zeros(cx.shape, bool)
            for (ax, ay), (bx, by) in zip(P, np.roll(P, -1, 0)):
                if ay != by:
                    inside ^= ((ay > cy) != (by > cy)) & (cx < ax + (cy - ay) * (bx - ax) / (by - ay))
            nd = node(li, ii[inside], jj[inside])
            if not (nd >= 0).any():                   # a pad smaller than a cell: the cell under its centre
                nd = node(li, np.array([int((p['at'][1] - y0) / h)]), np.array([int((p['at'][0] - x0) / h)]))
            out.append(nd[nd >= 0])
        return np.concatenate(out) if out else np.zeros(0, int)

    groups = [('source', src)] + [(nm, ps) for nm, ps, _ in lds]
    for name, ps in groups:
        bare = [f"{p['ref']}.{p['num']}" for p in ps if not len(pad_nodes(p))]
        if bare:
            raise Problem(f"{name}: {', '.join(bare)} has no copper of {net} under it")
    I, J, G = (np.concatenate(x) for x in (I, J, G))
    out = {'cell_mm': h, 'nodes': n, 'layers': names}

    def run(contacts, amps):
        """contacts: [(name, nodes)] with the source first; amps: {name: current drawn}. Returns the node voltages"""
        m = np.arange(n + len(contacts))
        cnode = {}
        for k, (name, q) in enumerate(contacts):
            if (m[q] != q).any():
                raise Problem(f'a pad is in two of: source, loads ({name})')
            m[q] = n + k
            cnode[name] = n + k
        Ii, Jj = m[I], m[J]
        keep = Ii != Jj
        N = n + len(contacts)
        L = sp.coo_matrix((np.r_[-G[keep], -G[keep]], (np.r_[Ii[keep], Jj[keep]], np.r_[Jj[keep], Ii[keep]])), shape=(N, N)).tocsr()
        L = L - sp.diags(np.asarray(L.sum(1)).ravel())
        s = cnode[contacts[0][0]]
        _, comp = csgraph.connected_components(L, directed=False)
        live = comp == comp[s]
        for name in amps:
            if not live[cnode[name]]:
                raise Problem(f'{name}: no copper of {net} joins it to the source')
        free = np.nonzero(live & (np.arange(N) != s))[0]
        b = np.zeros(N)
        for name, a in amps.items():
            b[cnode[name]] = -a
        A = L[free][:, free].tocsc()
        v = np.full(N, np.nan)
        v[s] = 0
        if len(free) <= DIRECT:                       # direct: exact, the same every time, and quick enough
            v[free] = spl.spsolve(A, b[free], permc_spec='COLAMD')
        else:                                         # multigrid, seeded: pyamg estimates spectral radii from a random start
            np.random.seed(0)
            ml = pyamg.smoothed_aggregation_solver(A.tocsr(), symmetry='hermitian')
            res = []
            v[free] = ml.solve(b[free], x0=np.zeros(len(free)), tol=1e-11, accel='cg', maxiter=300, residuals=res)
            if res[-1] > 1e-9 * res[0]:
                raise Unsettled(f'the solver did not settle on {len(free)} unknowns (residual {res[-1] / res[0]:.1e})')
        return v[m], cnode

    contacts = [(name, np.concatenate([pad_nodes(p) for p in ps])) for name, ps in groups]
    v, cnode = run(contacts, {name: a for name, _, a in lds})
    out['drop'] = {name: -v[cnode[name]] for name, _, _ in lds}
    out['sense'] = {f"{p['ref']}.{p['num']}": -float(np.nanmean(v[pad_nodes(p)])) for p in sns}
    out['unknowns'] = int(np.isfinite(v).sum())
    # a load of several pads, its current split evenly over them: the pad that is worst off
    out['split'] = {}
    for name, ps, amps in lds:
        if len(ps) > 1:
            each = [(f"{name}:{p['ref']}.{p['num']}", pad_nodes(p)) for p in ps]
            v2, cn2 = run(contacts[:1] + each + [c for c in contacts[1:] if c[0] != name],
                          {**{k: amps / len(ps) for k, _ in each}, **{nm: a for nm, _, a in lds if nm != name}})
            worst = max(each, key=lambda e: -v2[cn2[e[0]]])
            out['split'][name] = (worst[0].split(':')[1], -v2[cn2[worst[0]]])
    # current density per cell, from the links: |dV| / (rho h) on each face
    Jx, Jy = np.zeros(ncell), np.zeros(ncell)
    cells_all = np.concatenate(ids)
    lay = np.repeat(np.arange(len(order)), [len(c) for c in ids])
    cover_all = np.concatenate(cover)
    sheet = (I < ncell) & (J < ncell)
    a, b = I[sheet], J[sheet]
    jv = np.abs(v[a] - v[b]) / (rho * h)
    horiz = cells_all[b] - cells_all[a] == 1
    for arr, sel in ((Jx, horiz), (Jy, ~horiz)):
        np.add.at(arr, a[sel], jv[sel] / 2)
        np.add.at(arr, b[sel], jv[sel] / 2)
    Jm = np.hypot(Jx, Jy)
    full = cover_all > 0.99
    out['density'] = []
    for li in range(len(order)):
        sel = (lay == li) & full & np.isfinite(v[:ncell])
        if sel.any() and Jm[sel].max() > 1e-6:
            k = np.nonzero(sel)[0][np.argmax(Jm[sel])]
            i, j = divmod(cells_all[k], W)
            out['density'].append((Jm[sel].max(), names[li], (x0 + (j + 0.5) * h, y0 + (i + 0.5) * h), np.percentile(Jm[sel], 99)))
    out['maps'] = (cells_all, lay, v[:ncell], Jm, (x0, y0, h, W, H))
    out['vias'] = sorted(((abs(v[na] - v[nb]) * gb, at, la, lb) for at, la, lb, na, nb, gb in vias if np.isfinite(v[na] - v[nb])),
                         key=lambda x: -x[0])
    out['power'] = sum(amps * out['drop'][name] for name, _, amps in lds)
    g_all = np.concatenate([gp for gp in gaps]) if gaps else np.zeros(0, int)
    out['gaps'] = g_all
    if len(g_all):
        i, j = divmod(g_all[0], W)
        out['gap_at'] = (x0 + (j + 0.5) * h, y0 + (i + 0.5) * h)
    return out


def hold(n):
    return '1 cell holds' if n == 1 else f'{n} cells hold'


def volts_of(net):
    """The voltage a net's name says (+3V3, 1V8, +5V, 3.3V), or None"""
    m = re.search(r'(\d+)V(\d+)|(\d+(?:\.\d+)?)V', net.split('/')[-1], re.I)
    return None if not m else float(f'{m.group(1)}.{m.group(2)}') if m.group(1) else float(m.group(3))


def text(r, d, net, source, loads, sense, given):
    """given: which of temp, plating the person gave"""
    from .report import places, stackup_words
    lines = [f"kp drop: {d['board']}: net {net}, {len(loads)} {'load' if len(loads) == 1 else 'loads'}, "
             f"{sum(a for _, _, a in loads):g} A from {', '.join(source)}; cells {r['cell_mm']:.4f} mm (and {r['coarse']['cell_mm']:.4f} for "
             f"the error, and coarser), {r['unknowns']} unknowns, {r['seconds']:.0f} s"]
    if r['note']:      # frightening words only for a ± that is large
        big = max(r['err'][k] / max(abs(r['drop'][k]), 1e-12) for k in r['drop']) > BIG
        lines.append(f"NOT RESOLVED: {r['note']}: the ± below says how far off it may be" if big else
                     f"Coarser cells than wanted: {r['note']}; the ± holds it")
    lines.append('Given: source ' + ', '.join(source) + '; ' + '; '.join(f'{n} {a:g} A' for n, _, a in loads)
                 + (f"; sense {', '.join(sense)}" if sense else ''))
    assumed = []
    if 'temp' not in given:
        assumed.append(f"copper at 25 °C (ρ {r['rho']:.4g} Ω·mm, +0.39 %/K)")
    if 'plating' not in given:
        assumed.append(f"via plating {r['plating'] * 1000:g} µm")
    st = stackup_words(d, None, False)
    assumed.append('copper thickness as the stackup has it' + (f' ({st})' if st and 'default' in st else
                   ': ' + ', '.join(f"{x['layer']} {x['t'] * 1000:.3g} µm" for x in d['stackup'] if x['kind'] == 'copper')
                   + ' (plating may add to outer layers)'))
    if r.get('drilled'):
        n_odd, dr, said, was = r['drilled']
        if not said:
            assumed.append(f"{n_odd} vias whose drill KiCad gives as {was:g} mm drilled {dr:g} mm (a microvia's; --drill MM)")
    assumed.append('only this net carries the current (no parallel paths through parts); DC')
    lines.append('ASSUMED (nobody said): ' + '; '.join(assumed))
    v = volts_of(net)
    of = lambda mv: f' ({mv / (10 * v):.1f} % of {v:g} V, as the name says)' if v else ''
    if r.get('gapped') and not r['gapped'][2]:
        n_g, (gx, gy), _ = r['gapped']
        lines.append(f"{hold(n_g)} a gap finer than the cells, the first at ({gx:.2f}, {gy:.2f}): solved with the copper "
                     "joined there and cut there; the ± covers both")
    lines.append('Drop from the source (± from three cell sizes):')
    for name, ps, amps in loads:
        mv, err = r['drop'][name] * 1000, r['err'][name] * 1000
        line = f'  {name} ({amps:g} A): {mv:.2f} mV ±{max(err, 0.005):.2f}{of(mv)}'
        if name in r['split']:
            pad, vs = r['split'][name]
            line += f' as one potential over its pads; split evenly over them, {pad} sees {vs * 1000:.2f} mV'
        if r['sense']:
            vs = max(r['sense'].values()) * 1000
            line += f'; after the sense point {mv - vs:.2f} mV, which regulation does not take back'
        lines.append(line)
    for pad, vs in r['sense'].items():
        lines.append(f"  sense {pad}: {vs * 1000:.2f} mV ±{max(r['sense_err'][pad] * 1000, 0.005):.2f} below the source")
    dens = sorted(r['density'], key=lambda x: -x[3])
    marks = []
    if dens:
        lines.append('Current density, by layer, most first: ' + '; '.join(
            f'{l}: 99 % of its copper below {q:.1f} A/mm², the peak {j:.0f} at ({p[0]:.2f}, {p[1]:.2f})' for j, l, p, q in dens[:3])
            + ' (peaks are at corners and pad edges, where current crowds; they grow with finer cells)')
        marks += [(1 + k, p) for k, (j, l, p, q) in enumerate(dens[:3])]
    per = {}
    for i, at, la, lb in r['vias']:                    # one via, the most of its pieces
        k = tuple(np.round(at, 3))
        if k not in per or i > per[k][0]:
            per[k] = (i, at)
    vias = sorted(per.values(), key=lambda x: -x[0])
    if vias:
        lines.append(f"Vias and plated holes: {len(vias)} {'carries' if len(vias) == 1 else 'carry'} current; the most: "
                     + places(vias, lambda x: f'{x[0]:.2f} A at ({x[1][0]:.2f}, {x[1][1]:.2f})'))
        marks += [(len(marks) + 1, tuple(vias[0][1]))]
    lines.append(f"Loss in the copper: {r['power'] * 1000:.1f} mW")
    return '\n'.join(lines), marks


def numbers(r, d, net, source, loads, marks, given):
    """The answer as plain numbers, for drop.json: mm, mV, A, A/mm², mW. `error_mV` holds the ± of the words"""
    from . import picture
    shown, *_ = picture.ranges(r)
    per = {}
    for i, at, la, lb in r['vias']:
        k = tuple(round(float(v), 3) for v in at)
        per[k] = max(per.get(k, 0), float(i))
    vias = [dict(amps=i, at=list(k)) for k, i in sorted(per.items(), key=lambda x: -x[1])]
    dens = sorted(r['density'], key=lambda x: -x[3])
    of = lambda what, e: {k: dict(drop_mV=float(v) * 1000, error_mV=float(r[e][k]) * 1000) for k, v in r[what].items()}
    drops = of('drop', 'err')
    return dict(board=d['board'], net=net, amps=sum(a for *_, a in loads), source=list(source),
                loads=[dict(load=n, amps=a, **drops[n], **(dict(worst_pad=r['split'][n][0], worst_pad_mV=float(r['split'][n][1]) * 1000) if n in r['split'] else {})) for n, _, a in loads],
                sense=[dict(pad=k, **v) for k, v in (of('sense', 'sense_err') if r['sense'] else {}).items()],
                density=[dict(layer=l, p99=float(q), peak=float(j), at=[float(v) for v in p]) for j, l, p, q in dens],
                vias=vias, loss_mW=float(r['power']) * 1000, cell_mm=float(r['cell_mm']), note=r['note'] or None,
                assumed=dict(**({} if 'temp' in given else dict(temp_C=25)), **({} if 'plating' in given else dict(plating_mm=float(r['plating'])))),
                marks=[dict(number=n, what='density' if n <= min(3, len(dens)) else 'via', at=[float(v) for v in p]) for n, p in marks],
                picture=dict(layers=shown['layers'], drop_mV=[0, shown['drop_mV']], density=list(shown['density']), x_mm=list(shown['x']), y_mm=list(shown['y'])))


def page(n, title, rings, text, board, tall):
    """drop.md: the pictures, side by side if they are `tall` enough for that, the numbers in tables, and what was assumed"""
    row = lambda *cells: '| ' + ' | '.join(str(c) for c in cells) + ' |'
    at = lambda p: f'{p[0]:.2f}, {p[1]:.2f}'
    v = volts_of(n['net'])
    p = n['picture']
    maps = '![Voltage drop by layer](drop.png)', '![Current density by layer](density.png)'
    known = [l for l in text.splitlines() if l.startswith(('NOT RESOLVED', 'Coarser', 'ASSUMED'))]
    out = [f'# {title}', '', f'{board}, net {n["net"]}, direct current.', '', *([row('Voltage below the source', 'Current density'), row('---', '---'), row(*maps)] if tall else [maps[0], '', maps[1]]), '',
           f'{rings} x {p["x_mm"][0]:.1f} to {p["x_mm"][1]:.1f} mm, y {p["y_mm"][0]:.1f} to {p["y_mm"][1]:.1f} mm, y down as in KiCad. '
           'Layers with under 5 % of the most current density are left out.', '',
           '## Drop from the source', '', row('Load', 'A', 'mV', '±', *(['%'] if v else [])), row('---', *['--:'] * (4 if v else 3))]
    out += [row(x['load'], f"{x['amps']:g}", f"{x['drop_mV']:.2f}", f"{max(x['error_mV'], 0.005):.2f}", *([f"{x['drop_mV'] / (10 * v):.2f}"] if v else [])) for x in n['loads']]
    out += [''] * bool(n['sense']) + [f"Sense point {x['pad']}: {x['drop_mV']:.2f} mV ± {max(x['error_mV'], 0.005):.2f} below the source; regulation takes that back." for x in n['sense']]
    out += ['', '## Current', '', row('Layer', '99 % below, A/mm²', 'peak, A/mm²', 'at, mm'), row('---', '--:', '--:', '---')]
    out += [row(x['layer'], f"{x['p99']:.1f}", f"{x['peak']:.0f}", at(x['at'])) for x in n['density']]
    out += ['', 'Peaks are at corners and pad edges, where current crowds, and grow with finer cells: go by the 99 %.']
    if n['vias']:
        out += ['', row('Via at, mm', 'A'), row('---', '--:'), *(row(at(x['at']), f"{x['amps']:.2f}") for x in n['vias'][:10])]
        out += ['', f"The ten with the most of {len(n['vias'])}."] if len(n['vias']) > 10 else []
    out += ['', f"Loss in the copper: {n['loss_mW']:.1f} mW.", '', '## What this rests on', '', *(f'- {l}' for l in known), f"- Cells of {n['cell_mm']:.4f} mm at the finest; ± from three sizes of them."]
    if '\nWidth for +' in text:  # --dt
        first, *more = ('Width for +' + text.split('\nWidth for +')[1]).splitlines()
        out += ['', f'## {first.rstrip(":")}', '', *(f'- {l.strip()}' for l in more)]
    return '\n'.join(out) + '\n'
