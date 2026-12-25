"""The board of dump.py's JSON as geometry: the stack's heights, and cuts across tracks with the copper they meet on every layer,
made into field2d sections."""
import math
from collections import defaultdict

import numpy as np

from .field2d import Section

ROOM = 60.0   # mm of air above and below the board in the stack's frame; a section crops it to what it needs
GRID = 1.0    # mm, cells of the index of polygon edges
MASK_ER = 3.5  # solder mask whose stackup has no permittivity: taken as this, and said so


def arc(a, b, m, pieces=16):
    """The arc from a over m to b as a polyline"""
    (ax, ay), (bx, by), (mx, my) = a, b, m
    d = 2 * (ax * (my - by) + mx * (by - ay) + bx * (ay - my))
    if abs(d) < 1e-12:
        return [a, b]
    s = [ax * ax + ay * ay, mx * mx + my * my, bx * bx + by * by]
    c = np.array([(s[0] * (my - by) + s[1] * (by - ay) + s[2] * (ay - my)) / d,
                  (s[0] * (bx - mx) + s[1] * (ax - bx) + s[2] * (mx - ax)) / d])
    r = math.dist(a, c)
    t0, t1, tm = (math.atan2(p[1] - c[1], p[0] - c[0]) for p in (a, b, m))
    turn = (t1 - t0) % (2 * math.pi)
    if (tm - t0) % (2 * math.pi) > turn:
        turn -= 2 * math.pi
    return [tuple(c + r * np.array([math.cos(t0 + turn * k / pieces), math.sin(t0 + turn * k / pieces)])) for k in range(pieces + 1)]


def pieces(track):
    """A track as straight pieces [(a, b)] of numpy points"""
    pts = arc(track['a'], track['b'], track['mid']) if 'mid' in track else [track['a'], track['b']]
    return [(np.array(p), np.array(q)) for p, q in zip(pts, pts[1:])]


def capsule(c, n, A, B, r, half):
    """Interval of s in [-half, half] where c + s n is within r of the segment AB, or None. |n| = 1"""
    ivs = []
    L = np.linalg.norm(B - A)
    if L > 1e-12:
        e = (B - A) / L
        p = np.array([-e[1], e[0]])
        lo, hi = -np.inf, np.inf
        for k0, k1, a0, a1 in (((c - A) @ p, n @ p, -r, r), ((c - A) @ e, n @ e, 0.0, L)):
            if abs(k1) < 1e-12:
                if not a0 <= k0 <= a1:
                    lo, hi = 1, 0
            else:
                t0, t1 = sorted(((a0 - k0) / k1, (a1 - k0) / k1))
                lo, hi = max(lo, t0), min(hi, t1)
        if lo <= hi:
            ivs.append((lo, hi))
    for P in (A, B):
        q = c - P
        bq, disc = q @ n, (q @ n) ** 2 - (q @ q - r * r)
        if disc >= 0:
            ivs.append((-bq - disc ** 0.5, -bq + disc ** 0.5))
    if not ivs:
        return None
    lo, hi = max(-half, min(i[0] for i in ivs)), min(half, max(i[1] for i in ivs))
    return (lo, hi) if lo < hi else None


class Board:
    def __init__(self, d, half=2.0):
        self.d, self.half = d, half
        self.order = [s['layer'] for s in d['stackup'] if s['kind'] == 'copper']      # top to bottom
        self.layer_y, self.diel, self.mask, self.assumed = {}, [], {}, []
        y = ROOM
        first = next(i for i, s in enumerate(d['stackup']) if s['kind'] == 'copper')
        for i, s in reversed(list(enumerate(d['stackup']))):    # bottom up; y of each copper layer's lower face
            if s['kind'] == 'mask':
                side = 'top' if i < first else 'bottom'
                if not s['er'] and s['t'] > 0:
                    self.assumed.append(f"solder mask ({side}) εr {MASK_ER}: the stackup has none")
                self.mask[side] = (s['t'], s['er'] or MASK_ER)
            elif s['kind'] == 'copper':
                self.layer_y[s['layer']] = (y, s['t'])
                y += s['t']
            else:
                for sub in reversed(s['sub']):
                    self.diel.append((y, y + sub['t'], sub['er']))
                    y += sub['t']
        self.top, self.height = y, y + ROOM
        # polygons (fills, pads): their edges by layer, each with its polygon's index; outline and holes alike (even-odd)
        self.poly, per = [], defaultdict(list)
        for kind, items in (('zone', d['zones']), ('pad', [{'net': p['net'], 'layer': l, 'outline': s, 'holes': []}
                                                            for p in d['pads'] for l, s in p['shapes'].items()])):
            for z in items:
                if len(z['outline']) < 3:
                    continue
                k = len(self.poly)
                self.poly.append((z['net'], kind))
                for ring in [z['outline']] + [h for h in z['holes'] if len(h) >= 3]:
                    r = np.array(ring)
                    per[z['layer']].append(np.hstack([r, np.roll(r, -1, 0), np.full((len(r), 1), k)]))
        self.edges = {l: (E := np.vstack(es), self._index(E[:, [0, 2]], E[:, [1, 3]]), self._index(None, E[:, [1, 3]]))
                      for l, es in per.items()}
        # the board's outline and cut-outs as segments (x0, y0, x1, y1): the laminate ends there
        segs = [(*a, *b) for line in d.get('edges', []) for a, b in zip(line, line[1:])]
        self.outline = np.array(segs).reshape(-1, 4)
        self.tracks = {}
        for layer in self.order:
            ts = [(a, b, t['w'] / 2, t['net']) for t in d['tracks'] if t['layer'] == layer for a, b in pieces(t)]
            if ts:
                self.tracks[layer] = (np.array([t[0] for t in ts]), np.array([t[1] for t in ts]), np.array([t[2] for t in ts]),
                                      [t[3] for t in ts])

    @staticmethod
    def _index(xs, ys):
        """Edges by grid cell {(i, j): indices}, or by horizontal strip {j: indices} if xs is None"""
        j0, j1 = np.floor(ys.min(1) / GRID).astype(int), np.floor(ys.max(1) / GRID).astype(int)
        i0, i1 = (np.floor(xs.min(1) / GRID).astype(int), np.floor(xs.max(1) / GRID).astype(int)) if xs is not None else (j0 * 0, j0 * 0)
        idx = defaultdict(list)
        for k in range(len(j0)):
            for i in range(i0[k], i1[k] + 1):
                for j in range(j0[k], j1[k] + 1):
                    idx[(i, j) if xs is not None else j].append(k)
        return {key: np.array(v) for key, v in idx.items()}

    def cut(self, c, n, half=None):
        """The copper along c + s n, s in [-half, half], per layer: (all [(s0, s1, net)], planes [(s0, s1, net)] of fills only)"""
        half = half or self.half
        c = c + 1.3e-6 * np.array([n[1], -n[0]])   # off the round coordinates, so that no edge lies on the cut
        lo, hi = c - half * np.abs(n) - 1e-9, c + half * np.abs(n) + 1e-9
        out, planes = {}, {}
        for layer in self.order:
            polys = []
            if layer in self.edges:
                E, cells, strips = self.edges[layer]
                ext = half + 0.0123457                  # start a bit before the cut, so that no edge passes through the start
                P0 = c - ext * n
                # what the cut starts inside of: a ray from its start to +x, through one strip of edges
                st = strips.get(int(np.floor(P0[1] / GRID)), np.zeros(0, int))
                y0, y1, x0, x1 = E[st, 1], E[st, 3], E[st, 0], E[st, 2]
                cross = (y0 > P0[1]) != (y1 > P0[1])
                xi = x0 + (P0[1] - y0) * (x1 - x0) / np.where(y1 != y0, y1 - y0, 1)
                ids, cnt = np.unique(E[st[cross & (xi > P0[0])], 4].astype(int), return_counts=True)
                inside = {int(k) for k, m in zip(ids, cnt) if m % 2}
                i0, j0 = np.floor((lo - 0.02) / GRID).astype(int)
                i1, j1 = np.floor((hi + 0.02) / GRID).astype(int)
                near = [cells[(i, j)] for i in range(i0, i1 + 1) for j in range(j0, j1 + 1) if (i, j) in cells]
                En = E[np.unique(np.concatenate(near))] if near else E[:0]
                e, w = En[:, 2:4] - En[:, 0:2], En[:, 0:2] - c
                den = e[:, 0] * n[1] - e[:, 1] * n[0]
                ok = np.abs(den) > 1e-15
                den = np.where(ok, den, 1)
                u = (w[:, 1] * n[0] - w[:, 0] * n[1]) / den
                sv = (w[:, 1] * e[:, 0] - w[:, 0] * e[:, 1]) / den
                hit = ok & (u >= 0) & (u < 1) & (sv > -ext) & (sv < half)
                for k in set(np.unique(En[hit, 4]).astype(int)) | inside:
                    state, start = k in inside, -ext
                    for x in list(np.sort(sv[hit & (En[:, 4] == k)])) + [half]:
                        if state and x > max(start, -half):
                            polys.append((max(start, -half), x, *self.poly[k]))
                        state, start = not state, x
            planes[layer] = [(a, b, net) for a, b, net, kind in polys if kind == 'zone']
            tr = []
            if layer in self.tracks:
                A, B, R, nets = self.tracks[layer]
                for k in np.nonzero((np.minimum(A, B) - R[:, None] < hi).all(1) & (np.maximum(A, B) + R[:, None] > lo).all(1))[0]:
                    if iv := capsule(c, n, A[k], B[k], R[k], half):
                        tr.append((*iv, nets[k]))
            # tracks over pads over fills; breakpoints at every edge
            runs = []
            xs = sorted({-half, half} | {e for r in polys + tr for e in r[:2]})
            for x0, x1 in zip(xs[:-1], xs[1:]):
                m = (x0 + x1) / 2
                net = next((r[2] for r in tr if r[0] <= m <= r[1]), None) or \
                      next((r[2] for r in polys if r[3] == 'pad' and r[0] <= m <= r[1]), None) or \
                      next((r[2] for r in polys if r[0] <= m <= r[1]), None)
                if net is None:
                    continue
                if runs and runs[-1][2] == net and abs(runs[-1][1] - x0) < 1e-12:
                    runs[-1] = (runs[-1][0], x1, net)
                else:
                    runs.append((x0, x1, net))
            out[layer] = runs
        out[None] = self.inside(c, n, half)
        return out, planes

    def inside(self, c, n, half):
        """Where c + s n, s in [-half, half], is on the board: [(s0, s1)], by the crossings of the whole line with Edge.Cuts
        (even-odd). Without an outline, all of it."""
        if not len(self.outline):
            return [(-half, half)]
        E = self.outline
        e, w = E[:, 2:4] - E[:, 0:2], E[:, 0:2] - c
        den = e[:, 0] * n[1] - e[:, 1] * n[0]
        ok = np.abs(den) > 1e-15
        den = np.where(ok, den, 1)
        u = (w[:, 1] * n[0] - w[:, 0] * n[1]) / den
        sv = np.sort(((w[:, 1] * e[:, 0] - w[:, 0] * e[:, 1]) / den)[ok & (u >= 0) & (u < 1)])
        return [(max(a, -half), min(b, half)) for a, b in zip(sv[::2], sv[1::2]) if b > -half and a < half]

    @staticmethod
    def spans(runs, half, near):
        """A plane that shields what lies beyond it: 95 % of the cut, and all of it within `near` of the middle (fills that
        abut count as one)"""
        merged = []
        for a, b, _ in sorted(runs):
            if merged and a <= merged[-1][1] + 1e-6:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        return sum(b - a for a, b in merged) > 0.95 * 2 * half and any(a <= -near and b >= near for a, b in merged)

    def covered(self, layer, p, net=None):
        """Whether a fill of `layer` (of `net`, if given) covers the point p"""
        if layer not in self.edges:
            return False
        E, cells, strips = self.edges[layer]
        st = strips.get(int(np.floor(p[1] / GRID)), np.zeros(0, int))
        y0, y1, x0, x1 = E[st, 1], E[st, 3], E[st, 0], E[st, 2]
        cross = (y0 > p[1]) != (y1 > p[1])
        xi = x0 + (p[1] - y0) * (x1 - x0) / np.where(y1 != y0, y1 - y0, 1)
        ids, cnt = np.unique(E[st[cross & (xi > p[0])], 4].astype(int), return_counts=True)
        return any(m % 2 and self.poly[k][1] == 'zone' and net in (None, self.poly[k][0]) for k, m in zip(ids, cnt))

    def section(self, cut, planes, layer, drive, half=None, air=2.0, at=None):
        """Section of a cut: `drive` nets in this order are its conductors (on `layer`, the piece of each nearest to the
        middle); all other copper is ground. Cropped at the nearest plane above and below that shields (Board.spans), else
        `air` mm beyond the board. Returns the section and the indices into `drive` of the conductors found."""
        half = half or self.half
        W = 2 * half
        sec = Section(width=W, height=self.height)
        board = cut.get(None, [(-W / 2, W / 2)])          # laminate and mask only on the board
        sec.dielectrics = [(a, b, y0, y1, er) for (y0, y1, er) in self.diel for a, b in board]
        top, bottom = self.order[0], self.order[-1]
        for l in self.order:
            y0, t = self.layer_y[l]
            if l in (top, bottom):        # solder mask on the bare board, and over the copper
                mt, mer = self.mask.get('top' if l == top else 'bottom', (0.0, 1.0))
                if mt > 0:
                    sec.dielectrics += [(a, b, *((y0, y0 + mt) if l == top else (y0 + t - mt, y0 + t)), mer) for a, b in board]
                    sec.dielectrics += [(s0 - mt, s1 + mt, *((y0, y0 + t + mt) if l == top else (y0 - mt, y0 + t)), mer)
                                        for s0, s1, _ in cut[l]]
            else:                          # between the copper of an inner layer: resin, as the dielectrics beside it
                ers = [er for (a, b, er) in self.diel if abs(a - (y0 + t)) < 1e-9 or abs(b - y0) < 1e-9]
                sec.dielectrics += [(a, b, y0, y0 + t, sum(ers) / len(ers)) for a, b in board]
        best = {}
        for s0, s1, net in cut[layer]:
            m = 0.0 if s0 <= 0 <= s1 else min(abs(s0), abs(s1))
            if net in drive and m < min(half / 2, 0.75) and (net not in best or m < best[net][0]):
                best[net] = (m, (s0, s1))
        found = []
        for l in self.order:
            y0, t = self.layer_y[l]
            for s0, s1, net in cut[l]:
                box = (s0, s1, y0, y0 + t)
                if l == layer and net in best and best[net][1] == (s0, s1):
                    found.append((drive.index(net), box))
                else:
                    sec.grounds.append(box)
        found.sort()
        sec.conductors = [b for _, b in found]
        i = self.order.index(layer)
        span = max([abs(b[0]) for _, b in found] + [abs(b[1]) for _, b in found] + [0])
        y_layer = self.layer_y[layer][0]
        # a plane shields if it is whole near the tracks; a gap there that the plane closes 0.6 mm before and after the cut
        # along the track is a hole (an antipad), not a slot: it shields too (`at`: the cut's middle and the track's direction)
        hole = lambda l: at is not None and all(self.covered(l, at[0] + k * 0.6 * at[1]) for k in (-1, 1))
        shield = lambda l: (self.spans(planes[l], half, 0) and
                            (self.spans(planes[l], half, span + 5 * abs(self.layer_y[l][0] - y_layer)) or hole(l)))
        lo_plane = next((sum(self.layer_y[l]) for l in self.order[i + 1:] if shield(l)), None)
        hi_plane = next((self.layer_y[l][0] for l in reversed(self.order[:i]) if shield(l)), None)
        ylo, yhi = lo_plane if lo_plane is not None else ROOM - air, hi_plane if hi_plane is not None else self.top + air
        # distances from the tracks to the shielding planes below and above, None where there is none
        sec.planes = (None if lo_plane is None else y_layer - lo_plane, None if hi_plane is None else hi_plane - y_layer - self.layer_y[layer][1])
        clip = lambda bs: [(b[0], b[1], max(b[2], ylo) - ylo, min(b[3], yhi) - ylo, *b[4:]) for b in bs
                           if b[3] > ylo + 1e-9 and b[2] < yhi - 1e-9]
        sec.dielectrics, sec.grounds, sec.conductors = clip(sec.dielectrics), clip(sec.grounds), clip(sec.conductors)
        sec.height = yhi - ylo
        return sec, [k for k, _ in found]

    def window(self, c, n, layer, drive, grow=0.0):
        """Cut and section with walls and lid far enough for the field: a first cut finds the planes; walls then at
        10 x the farthest reference plane's distance plus twice the tracks' span (10 x the board's thickness without one), the air
        likewise; `grow`: mm the tracks' span is to grow (a wider width tried). Returns (cut, planes, section, found, half, air)"""
        at = (c, np.array([n[1], -n[0]]))
        cut, planes = self.cut(c, n)
        sec, got = self.section(cut, planes, layer, drive, at=at)
        if not sec.conductors:
            return cut, planes, sec, got, self.half, 2.0
        half, air = self.half, 2.0
        for _ in range(3):                # again while the tracks reach past the cut (a track wider than the first cut)
            span = max(abs(v) for b in sec.conductors for v in b[:2])
            h = max([v for v in sec.planes if v is not None] or [self.top - ROOM])
            wide = max(self.half, 10 * h + 2 * span + 2 * grow)
            if sec.planes == (None, None):
                # no plane spans the cut (a strip of plane, or none): the field reaches far, and what the walls take falls
                # only as 1 / log(their distance) in 2D
                wide = max(wide, 25.0)
            if wide <= half + 1e-9 and air >= wide - 1e-9:
                break
            half, air = wide, max(2.0, wide)
            cut, planes = self.cut(c, n, half)
            sec, got = self.section(cut, planes, layer, drive, half, air, at)
        return cut, planes, sec, got, half, air

    def refs(self, planes, layer, s=0.0):
        """The nearest fill under the track (at s) above and below `layer`: (layer, net) or None, each"""
        i = self.order.index(layer)
        out = []
        for rng in (range(i - 1, -1, -1), range(i + 1, len(self.order))):
            out.append(next(((self.order[j], net) for j in rng for a, b, net in planes[self.order[j]] if a <= s <= b), None))
        return out
