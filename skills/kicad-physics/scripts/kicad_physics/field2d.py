"""Quasi-static 2D field solver for a board's cross-section: the capacitance matrices of its tracks, with and without the
dielectric, from which impedance, delay and crosstalk follow.

A cross-section (`Section`) is boxes in mm, x across, y up: dielectrics, driven conductors and grounds. The box's edges are at
0 V: a plane that spans the cut, or air far enough away. Laplace's equation div(eps grad phi) = 0 by finite volumes on a graded
rectangular grid; the charge on a conductor is the flux out of it. Every value is worked out on grids of cell d, d/2 (and d/4),
and the difference says how far off it is (`Value`).
"""
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spl
from scipy.linalg import sqrtm

C0 = 299792458.0
EPS0 = 8.8541878128e-12
MU0 = 1 / (EPS0 * C0 * C0)


@dataclass
class Section:
    width: float                                         # x from -width/2 to width/2
    height: float                                        # y from 0 to height
    dielectrics: list = field(default_factory=list)      # (x0, x1, y0, y1, er); later boxes win; elsewhere air
    conductors: list = field(default_factory=list)       # (x0, x1, y0, y1): those whose matrix is wanted, in order
    grounds: list = field(default_factory=list)          # (x0, x1, y0, y1): other copper, at 0 V


@dataclass
class Value:
    """A result and how far off it may be: from 3 grids by Richardson extrapolation (order p); from 2 the difference of the
    two, as a bound."""
    v: float
    err: float
    p: float = float('nan')


def _axis(lo, hi, marks, focus, d, L0, cap=64):
    """Grid lines: spacing d * min(cap, 1 + distance to the nearest focus (the conductors' faces) / L0), landing on every mark
    (all faces). Halving d halves every cell, as extrapolation needs."""
    marks = np.array(sorted({lo, hi, *(m for m in marks if lo <= m <= hi)}))
    focus = np.array(sorted(focus)) if len(focus) else marks
    pts = [lo]
    while pts[-1] < hi - 1e-12:
        x = pts[-1]
        h = d * min(cap, 1 + np.min(np.abs(focus - x)) / L0)
        nxt = marks[np.searchsorted(marks, x + 1e-12)]
        pts.append(x + (nxt - x) / max(1, round((nxt - x) / h)) if nxt - x < 3 * h else x + h)
    return np.array(pts)


def matrices(sec: Section, d, L0=None):
    """Maxwell capacitance matrices (F/m) of the conductors, with the dielectric and in air, on a grid of cell d (mm)."""
    L0 = L0 or 4 * d
    xm = [b[k] for b in sec.dielectrics + sec.conductors + sec.grounds for k in (0, 1)]
    ym = [b[k] for b in sec.dielectrics + sec.conductors + sec.grounds for k in (2, 3)]
    x = _axis(-sec.width / 2, sec.width / 2, xm, [b[k] for b in sec.conductors for k in (0, 1)], d, L0)
    y = _axis(0.0, sec.height, ym, [b[k] for b in sec.conductors for k in (2, 3)], d, L0)
    nx, ny = len(x), len(y)
    xc, yc, dx, dy = (x[:-1] + x[1:]) / 2, (y[:-1] + y[1:]) / 2, np.diff(x), np.diff(y)
    eps = np.ones((nx - 1, ny - 1))
    for (x0, x1, y0, y1, er) in sec.dielectrics:
        eps[(xc[:, None] > x0) & (xc[:, None] < x1) & (yc[None, :] > y0) & (yc[None, :] < y1)] = er

    owner = np.full((nx, ny), -1)                         # conductor index of each node, -2 ground, -1 free
    owner[0, :] = owner[-1, :] = owner[:, 0] = owner[:, -1] = -2
    tol = 1e-9
    for k, (x0, x1, y0, y1) in [(-2, b) for b in sec.grounds] + list(enumerate(sec.conductors)):
        owner[(x[:, None] >= x0 - tol) & (x[:, None] <= x1 + tol) & (y[None, :] >= y0 - tol) & (y[None, :] <= y1 + tol)] = k
    n = len(sec.conductors)
    idx = np.arange(nx * ny).reshape(nx, ny)
    i = np.concatenate([idx[:-1, :].ravel(), idx[:, :-1].ravel()])
    j = np.concatenate([idx[1:, :].ravel(), idx[:, 1:].ravel()])
    own = owner.ravel()
    free = own == -1

    def solve(e):
        wx, wy = np.zeros((nx - 1, ny)), np.zeros((nx, ny - 1))
        hx = e * (dy[None, :] / 2) / dx[:, None]
        wx[:, :-1] += hx; wx[:, 1:] += hx
        hy = e * (dx[:, None] / 2) / dy[None, :]
        wy[:-1, :] += hy; wy[1:, :] += hy
        w = np.concatenate([wx.ravel(), wy.ravel()])
        L = sp.coo_matrix((np.concatenate([-w, -w]), (np.concatenate([i, j]), np.concatenate([j, i]))), (nx * ny,) * 2).tocsr()
        L = L + sp.diags(np.asarray(-L.sum(axis=1)).ravel())
        V = np.zeros((nx * ny, n))                        # one column per conductor at 1 V, the others at 0
        for k in range(n):
            V[own == k, k] = 1.0
        lu = spl.splu(L[free][:, free].tocsc())
        V[free] = lu.solve(-(L[free][:, ~free] @ V[~free]))
        Q = L @ V                                         # flux out of every node: the charge where the node is fixed
        return np.array([[Q[own == a, b].sum() for b in range(n)] for a in range(n)]) * EPS0

    return solve(eps), solve(np.ones_like(eps))


def grid(sec: Section):
    """Coarsest cell: a sixth of the narrowest conductor or of its distance to the box's bottom or top, at most 0.05 mm; and a
    quarter of the narrowest gap beside a conductor (to its partner, a pour, a neighbour: the field crowds there)"""
    gaps = [max(o[0] - c[1], c[0] - o[1]) for c in sec.conductors for o in sec.conductors + sec.grounds
            if o is not c and o[2] < c[3] and o[3] > c[2]]
    return max(0.002, min([0.3 / 6] + [(b[1] - b[0]) / 6 for b in sec.conductors] + [b[2] / 6 for b in sec.conductors if b[2] > 1e-6]
               + [(sec.height - b[3]) / 6 for b in sec.conductors if sec.height - b[3] > 1e-6] + [g / 4 for g in gaps if g > 1e-6]))


def levels(sec: Section, n=2, d=None):
    """Matrices on n grids, each cell half the last"""
    d = d or grid(sec)
    return [matrices(sec, d / 2 ** k, 4 * d) for k in range(n)]


def value(per_level):
    """Value from one number per grid (see Value)"""
    z = per_level
    if len(z) == 2:          # halfway to where first order would go; off by no more than the step for any order above 0.74
        return Value(z[1] + (z[1] - z[0]) / 2, abs(z[1] - z[0]))
    if abs(z[2] - z[1]) < 1e-12 * abs(z[2]):
        return Value(z[2], abs(z[2] - z[1]))
    p = np.log2(abs((z[1] - z[0]) / (z[2] - z[1])))
    zr = z[2] + (z[2] - z[1]) / (2 ** p - 1)
    if not 0.5 < p < 3:                                   # not in the asymptotic range: say so by the error
        return Value(z[2], abs(z[2] - z[1]), p)
    return Value(zr, abs(zr - z[2]), p)


# What follows from the matrices of one grid; c: Maxwell, with the dielectric, c0: in air. Conductors by index.

def z_single(c, c0, k=0):
    return 1 / (C0 * np.sqrt(c[k, k] * c0[k, k]))


def eeff_single(c, c0, k=0):
    return c[k, k] / c0[k, k]


def z_diff(c, c0, a=0, b=1):
    """Differential impedance of a pair, as seen by a differential current (+I, -I): Z11 + Z22 - 2 Z12 of its characteristic
    impedance matrix Zc = sqrt(L C)^-1 L, the other conductors at 0 V. Twice the odd-mode impedance if the pair is
    symmetric; also right for lines of unequal width."""
    k = [a, b]
    C = c[np.ix_(k, k)]
    L = MU0 * EPS0 * np.linalg.inv(c0[np.ix_(k, k)])
    Zc = np.linalg.solve(np.real(sqrtm(L @ C)), L)
    return Zc[0, 0] + Zc[1, 1] - Zc[0, 1] - Zc[1, 0]


def eeff_odd(c, c0, a=0, b=1):
    return (c[a, a] - c[a, b] + c[b, b] - c[b, a]) / (c0[a, a] - c0[a, b] + c0[b, b] - c0[b, a])


def crosstalk(c, c0, victims, aggressor):
    """Backward (near-end) coefficient Kb, saturated NEXT as a part of the aggressor's step, and forward coefficient Kf in ps/mm
    (far-end FEXT = Kf * coupled length / rise time), weak coupling. victims: one conductor, or a pair (P, N): then what
    reaches the pair differentially."""
    L = MU0 * EPS0 * np.linalg.inv(c0)                    # H/m from the air capacitance
    kb = lambda v: (-c[v, aggressor] / c[v, v] + L[v, aggressor] / L[v, v]) / 4
    kf = lambda v: (-c[v, aggressor] / c[v, v] - L[v, aggressor] / L[v, v]) / 2 * np.sqrt(L[v, v] * c[v, v]) * 1e9  # ps/mm
    if len(victims) == 1:
        return kb(victims[0]), kf(victims[0])
    p, n = victims
    return kb(p) - kb(n), kf(p) - kf(n)
