"""`kp calc`: the few sums that go wrong from memory: the width a current needs, what a via adds, the width for an impedance on a
stackup, the spacing for a voltage. Each answer has its range, its source and where the formula ends; sources and checks in
references/calc.md. Also `narrow`: the copper of a `kp drop` that carries too much for a temperature rise."""
import argparse
import math
import sys
from multiprocessing import Pool

import numpy as np
from scipy import ndimage
from scipy.optimize import brentq

from . import field2d as f2
from .board import MASK_ER, Board
from .drop import DRILL
from .sums import ALPHA, MIL, MIL2, RHO_20, amps_2152, amps_brooks, area_2152, barrel, own_heat, pulse_density, pulse_heat, width_brooks

RHO_25 = RHO_20 * (1 + ALPHA * 5)     # ohm mm
W_MIN, W_MAX, GAP_MAX = 0.075, 5.0, 1.4    # mm: widths and gaps looked through (Board.section takes no track farther than 0.75 mm off)
GAPS = (0.1, 0.15, 0.2)               # mm, for a pair whose gap nobody said
SOURCE = ('two published fits to IPC-2152\'s charts, the standard itself not read; FR4 may run hotter than their polyimide, by 30 % in one '
          'study: leave a margin')
OUT = 100.0                           # mm: half the length and width of the planes a stackup is solved with


class Problem(Exception):
    pass


# ---- current ----

def amps_2221(area, dt, inner):
    return (0.024 if inner else 0.048) * dt ** 0.44 * (area / MIL2) ** 0.725


def area_2221(amps, dt, inner):
    return (amps / ((0.024 if inner else 0.048) * dt ** 0.44)) ** (1 / 0.725) * MIL2


def checked(a, limits):
    """Refuse the first number given outside its limits {argument: (lowest, highest, unit)}"""
    for name, (lo, hi, unit) in limits.items():
        v = getattr(a, name)
        if v is not None and not lo <= v <= hi:
            said = {'amps': '', 'ohms': '', 'volts': '', 'ret': '--return '}.get(name, f'--{name} ')
            raise Problem(f'{said}{v:g}: {unit} between {lo:g} and {hi:g}' + ('; the fits to IPC-2152\'s charts end there' if name in ('dt', 'amps') else ''))


def default(v, other):
    return other if v is None else v


def current(a):
    if (a.amps is None) == (a.width is None):
        raise Problem('give amperes, or --width MM for what it carries')
    checked(a, {'amps': (0.01, 30, 'A'), 'width': (0.02, 200, 'mm'), 'dt': (2, 100, 'K'), 'cu': (0.009, 0.21, 'mm')})
    cu, dt = default(a.cu, 0.035), default(a.dt, 20.0)
    um = f'{cu * 1000:g} µm copper'
    if a.width is None:
        w0, w1 = sorted((area_2152(a.amps, dt) / cu, width_brooks(a.amps, dt, cu)))
        out = [f'{a.amps:g} A (DC or rms) at +{dt:g} K in {um}: {w1:.2f} mm wide, outer or inner layer (IPC-2152: {w1:.2f} by one fit, {w0:.2f} by the other)']
        old = [area_2221(a.amps, dt, i) / cu for i in (False, True)]
        out.append(f'IPC-2221, the older formula: {old[0]:.2f} mm outer, {old[1]:.2f} mm inner. ' + (
                   f'Its outer width would run hotter than +{dt:g} K; its inner one halves the current by guess' if old[0] < w0 else
                   'Its inner width halves the current by guess'))
        widest = w1
    else:
        i0, i1 = sorted((amps_2152(a.width * cu, dt), amps_brooks(a.width, dt, cu)))
        if i0 > 30:
            raise Problem(f'{a.width:g} mm would carry {i0:.0f} A by the formula; the charts of IPC-2152 end at 30 A')
        out = [f'{a.width:g} mm of {um} at +{dt:g} K: {i0:.2f} A, outer or inner layer (IPC-2152: {i0:.2f} by one fit, {i1:.2f} by the other)']
        old = [amps_2221(a.width * cu, dt, i) for i in (False, True)]
        out.append(f'IPC-2221, the older formula: {old[0]:.2f} A outer' + (' (too much)' if old[0] > i1 else '') + f', {old[1]:.2f} A inner')
        widest = a.width
    out.append('For a long track alone on a board without planes in still air. A solid plane near it takes half to two thirds of the rise '
               'away; hot copper or a hot part beside it adds')
    out.append(f'Source: {SOURCE}')
    out += beyond(widest, cu)
    return out, ([] if a.dt is not None else [f'a rise of {dt:g} K']) + ([] if a.cu is not None else ['35 µm copper'])


def beyond(width, cu):
    """A line where the numbers go past what was measured"""
    out = []
    if width > 10:
        out.append('wider than 10 mm')
    if width < 0.125:
        out.append('narrower than 0.125 mm')
    if not 0.0165 <= cu <= 0.106:
        out.append('copper outside 0.5-3 oz')
    return [f"EXTRAPOLATED: {', '.join(out)}: past what the fits were checked on"] if out else []


# ---- vias ----

def via_nh(length, d, s):
    """Loop inductance, nH, of a via of outer diameter d with one return via s away (centres), over the `length` between the
    planes that carry the return: two round wires"""
    return 0.4 * length * math.acosh(s / d)


def via_pf(length, pad, clear, er):
    """Johnson and Graham's 1.41 er T D1 / (D2 - D1), inches"""
    return 1.41 * er * length / 25.4 * pad / (clear - pad)


C_RANGE = (0.15, 1.15)     # what field simulations gave, as parts of via_pf (references/calc.md)


def via(a):
    checked(a, {'amps': (0.01, 30, 'A'), 'dt': (2, 100, 'K'), 'drill': (0.05, 6, 'mm'), 'plating': (0.005, 0.1, 'mm'), 'length': (0.02, 10, 'mm'),
                'count': (1, 10000, 'vias'), 'ret': (0.05, 100, 'mm'), 'pad': (0.05, 20, 'mm'), 'clear': (0.05, 20, 'mm'), 'er': (1, 15, 'εr')})
    if (a.pad is None) != (a.clear is None):
        raise Problem('--pad and --clear go together, for the capacitance')
    dt, plating, length, ret = default(a.dt, 20.0), default(a.plating, 0.025), default(a.length, 1.6), default(a.ret, 1.0)
    area, d = barrel(a.drill, plating), a.drill + 2 * plating
    if ret <= d:
        raise Problem(f'--return {ret:g}: mm between centres, more than the via\'s own {d:g}')
    if a.pad is not None and a.pad < a.drill:
        raise Problem(f'--pad {a.pad:g}: smaller than the hole')
    ohm = RHO_25 * length / area
    each, n = amps_2152(area, dt), a.count or 1
    out = [f'Hole {a.drill:g} mm, {plating * 1000:g} µm plating, {length:g} mm long: {ohm * 1000:.2f} mΩ at 25 °C' +
           (f', {ohm / n * 1000:.2f} mΩ for {n} in parallel' if n > 1 else '') + f'; {area:.4f} mm² of copper']
    line = f'Current at +{dt:g} K: {each:.1f} A each' + (f', {n * each:.1f} A for {n}' if n > 1 else '')
    if a.amps:
        need = math.ceil(a.amps / each - 1e-9)
        k = max(n, need) if a.count is None else n
        line += f'; {a.amps:g} A wants {need}' + ('' if a.count is None else ': enough' if n >= need else f', not {n}')
        line += f' ({k} share it at {a.amps / k * ohm * 1000:.1f} mV: the barrel itself adds at most {max(0.1, own_heat(a.amps / k * ohm)):.1f} K to the copper at its ends)'
    out.append(line + '. As a long track of that much copper (IPC-2152), which is cautious: the copper it joins sets a via\'s '
               'temperature (measured: one 0.26 mm via between 5 mm tracks at 8.55 A was at 44.5 °C, the tracks at 40.5). Source: ' + SOURCE)
    out.append(f'Inductance: {via_nh(length, d, ret):.2f} nH with one return via {ret:g} mm away, {via_nh(length, d, 3 * ret):.2f} at {3 * ret:g} mm: it depends on '
               'where the return current goes, which the usual 5.08 h (ln(4h/d) + 1) leaves out. Good to about 10 % within a few '
               'board thicknesses')
    if a.pad and a.clear:
        if a.clear <= a.pad:
            out.append(f'Capacitance: no formula for pads ({a.pad:g} mm) as large as the hole in the plane ({a.clear:g} mm): field solver')
        else:
            c = via_pf(length, a.pad, a.clear, default(a.er, 4.3))
            out.append(f'Capacitance: {C_RANGE[0] * c:.2f}-{C_RANGE[1] * c:.2f} pF; 1.41 εr T D1/(D2-D1) says {c:.2f}, too much the nearer the pad '
                       'is to the plane\'s edge: field simulations (one thesis) gave a sixth of it to all of it')
    else:
        out.append('Capacitance: with --pad and --clear (the hole in the planes)')
    assumed = [w for v, w in ((a.dt, f'a rise of {dt:g} K'), (a.plating, '25 µm plating'), (a.length, '1.6 mm long'), (a.ret, 'a return via 1 mm away'),
                              (0 if a.pad is None else a.er, 'εr 4.3')) if v is None]
    return out, assumed + ['the drill is the finished hole']


# ---- spacing: IPC-2221 table 6-1, mm by voltage (DC or AC peak) up to; the last row mm per volt above 500 V ----

UP_TO = (15, 30, 50, 100, 150, 170, 250, 300, 500)
INNER, BARE, HIGH = 'inner', 'outer, uncoated', 'outer, uncoated, above 3050 m'
MASKED, CONFORMAL = 'outer, permanent coating', 'outer, conformal coating'
LEAD, LEAD_HIGH, LEAD_COATED = 'part leads, uncoated', 'part leads, uncoated, above 3050 m', 'part leads, coated'
TABLE_B = {   # IPC-2221B (2012); A as well
    INNER: ('B1', (0.05, 0.05, 0.1, 0.1, 0.2, 0.2, 0.2, 0.2, 0.25), 0.0025),
    BARE: ('B2', (0.1, 0.1, 0.6, 0.6, 0.6, 1.25, 1.25, 1.25, 2.5), 0.005),
    HIGH: ('B3', (0.1, 0.1, 0.6, 1.5, 3.2, 3.2, 6.4, 12.5, 12.5), 0.025),
    MASKED: ('B4', (0.05, 0.05, 0.13, 0.13, 0.4, 0.4, 0.4, 0.4, 0.8), 0.00305),
    CONFORMAL: ('A5', (0.13, 0.13, 0.13, 0.13, 0.4, 0.4, 0.4, 0.4, 0.8), 0.00305),
    LEAD: ('A6', (0.13, 0.25, 0.4, 0.5, 0.8, 0.8, 0.8, 0.8, 1.5), 0.00305),
    LEAD_COATED: ('A7', (0.13, 0.13, 0.13, 0.13, 0.4, 0.4, 0.4, 0.8, 0.8), 0.00305)}
TABLE_C = {   # IPC-2221C (December 2023)
    INNER: ('B1', (0.05, 0.05, 0.1, 0.1, 0.2, 0.2, 0.2, 0.2, 0.25), 0.0025),
    BARE: ('B2', (0.1, 0.1, 0.64, 0.64, 0.64, 1.25, 1.25, 1.25, 2.5), 0.005),
    HIGH: ('B3', (0.1, 0.1, 0.64, 1.5, 3.2, 3.2, 6.4, 12.5, 12.5), 0.025),
    MASKED: ('B4', (0.075, 0.075, 0.3, 0.3, 0.8, 0.8, 0.8, 0.8, 1.6), 0.00305),
    CONFORMAL: ('B5', (0.075, 0.075, 0.13, 0.13, 0.4, 0.4, 0.4, 0.4, 0.8), 0.00305),
    LEAD: ('A7', (0.13, 0.25, 0.4, 0.5, 0.8, 0.8, 0.8, 0.8, 1.5), 0.00305),
    LEAD_HIGH: ('A8', (0.13, 0.25, 0.8, 1.0, 1.6, 1.6, 1.6, 1.6, 3.0), 0.0061),
    LEAD_COATED: ('A6', (0.13, 0.13, 0.13, 0.13, 0.4, 0.4, 0.4, 0.4, 0.8), 0.00305)}


def spacing_mm(table, what, volts):
    _, mm, per = table[what]
    return mm[-1] + (volts - 500) * per if volts > 500 else next(s for s, v in zip(mm, UP_TO) if volts <= v)


def spacing(a):
    checked(a, {'volts': (0.001, 5000, 'V'), 'altitude': (0, 100000, 'm')})
    high = default(a.altitude, 0) > 3050
    v = a.volts * (math.sqrt(2) if a.rms else 1)
    rows = [INNER, HIGH if high else BARE, MASKED, CONFORMAL, LEAD_HIGH if high else LEAD, LEAD_COATED]
    say = lambda t: '; '.join(f'{k.replace(", above 3050 m", "")} {spacing_mm(t, k, v):.3g} ({t[k][0]})' for k in rows if k in t)
    out = [f'{v:.4g} V peak or DC{f" ({a.volts:g} V rms)" if a.rms else ""}{", above 3050 m" if high else ""}, least spacing in mm:',
           f'  IPC-2221C (2023, the current one): {say(TABLE_C)}',
           f'  IPC-2221B (2012): {say(TABLE_B)}' + ('; none for uncoated leads up there' if high else ''),
           'Whole solder mask is usually taken for the permanent coating (B4); a pad or an opening in it is uncoated. The fab\'s own minimum may be larger']
    if v > 500:
        out.append('Above 500 V: the 500 V spacing and so much per volt more')
    out.append('The table as two makers print it, the standard itself not read. NO SAFETY STANDARD: for function only. Mains, or anything a person must be kept safe from: creepage and clearance by IEC 62368-1 / '
               '60664-1 (pollution degree, material group, overvoltage category), several times more')
    return out, ([] if a.rms else ['the volts are DC or peak (--rms if not)']) + ([] if a.altitude is not None else ['below 3050 m'])


# ---- impedance and delay on a stackup ----

def words(a):
    """The stackup of the command line, as dump.py has it, the layer and its planes"""
    er, cu, mask = default(a.er, 4.3), default(a.cu, 0.035), default(a.mask, 0.015)
    copper = lambda n, t: {'kind': 'copper', 'layer': n, 't': t}
    lam = lambda t: {'kind': 'dielectric', 't': t, 'sub': [{'t': t, 'er': er}]}
    stack = [copper('track', cu), lam(a.h), copper('below', 0.035)]
    said = f'{a.h:g} mm of εr {er:g} over a plane, {cu * 1000:g} µm copper'
    assumed = [w for v, w in ((a.er, 'εr 4.3'), (a.cu, '35 µm copper')) if v is None]
    if a.h2:
        stack = [copper('above', 0.035), lam(a.h2)] + stack
        said += f', {a.h2:g} mm of it up to a plane above'
        return stack, 'track', ['below', 'above'], said, assumed
    if mask:
        stack = [{'kind': 'mask', 'layer': 'mask', 't': mask, 'er': MASK_ER}] + stack
    if a.mask is None:
        assumed.append(f'15 µm of solder mask (εr {MASK_ER:g}; --mask 0 for none)')
    return stack, 'track', ['below'], said + (f', {mask * 1000:g} µm mask' if mask else ', no mask'), assumed


def of_board(a, d):
    from .report import stackup_words
    cu = [s['layer'] for s in d['stackup'] if s['kind'] == 'copper']
    layer = a.layer or cu[0]
    for l in [layer] + (a.over or []):
        if l not in cu:
            raise Problem(f"no copper layer {l}: {', '.join(cu)}")
    i = cu.index(layer)
    refs = a.over or [cu[k] for k in (i - 1, i + 1) if 0 <= k < len(cu)]
    if layer in refs or not refs:
        raise Problem(f'{layer} needs a plane on another layer (--over LAYER)')
    assumed = ([] if a.over else [f"whole planes on {' and '.join(refs)} (--over)"]) + ([stackup_words(d, None, False)])
    return d['stackup'], layer, refs, f"{layer} over {' and '.join(refs)}, stackup of {d['board']}", assumed


def section(stack, layer, refs, w, gap):
    """field2d section of a track, or a pair with `gap`, w wide on `layer`, over whole planes on `refs`, nothing else near"""
    square = [[-OUT, -OUT], [OUT, -OUT], [OUT, OUT], [-OUT, OUT]]
    y = [('A', 0.0)] if gap is None else [('A', -(gap + w) / 2), ('B', (gap + w) / 2)]
    b = Board({'stackup': stack, 'pads': [], 'zones': [{'net': 'plane', 'layer': l, 'outline': square, 'holes': []} for l in refs],
               'tracks': [{'net': n, 'layer': layer, 'w': w, 'a': [-OUT, v], 'b': [OUT, v]} for n, v in y]})
    cut = lambda grow: b.window(np.array([0.0, 0.0]), np.array([0.0, 1.0]), layer, [n for n, _ in y], grow)
    return cut(cut(0.0)[4] / 2)[2]                    # a window twice as wide as `kp impedance` takes: here it costs little


def solved(stack, layer, refs, w, gap):
    """(Value of Z, ps/mm)"""
    sec = section(stack, layer, refs, w, gap)
    m = f2.levels(sec, 3)
    z = f2.value([f2.z_single(c, c0) if gap is None else f2.z_diff(c, c0) for c, c0 in m])
    c, c0 = m[-1]
    return z, math.sqrt(f2.eeff_single(c, c0) if gap is None else f2.eeff_odd(c, c0)) / f2.C0 * 1e9


def find(z_of, lo, hi, target, what):
    """Where z_of(x) is the target, or a Problem that says what the ends give"""
    first, z0 = lo, z_of(lo)
    a, b = z0, z_of(top := min(hi, 0.8))            # wide tracks take long to solve: only if they must
    if (a - target) * (b - target) > 0:
        lo, a, top, b = top, b, hi, z_of(hi)
    if (a - target) * (b - target) > 0:
        near, z = min(((lo, a), (hi, b), (first, z0)), key=lambda p: abs(p[1] - target))
        raise Problem(f'no {what} gives {target:g} Ω on this stackup: at {near:g} mm it is {z:.0f} Ω')
    return brentq(lambda x: z_of(x) - target, lo, top, xtol=2e-4)


def width_for(item):
    """(width, gap) of a line of `ohms`, or why there is none"""
    stack, layer, refs, gap, ohms = item
    try:
        return find(lambda w: solved(stack, layer, refs, w, gap)[0].v, W_MIN, W_MAX, ohms, f'width from {W_MIN:g} to {W_MAX:g} mm' + (f' with a gap of {gap:g} mm' if gap else '')), gap
    except Problem as e:
        return str(e)


def off(stack, dh, de):
    """The stackup with laminate dh as thick and of de the permittivity"""
    return [dict(s, t=s['t'] * dh, sub=[dict(q, t=q['t'] * dh, er=q['er'] * de) for q in s['sub']]) if s['kind'] == 'dielectric' else s for s in stack]


def lengths(rise, delay):
    """mm: (below which a line needs no impedance: a sixth of the rise; from which it reflects its whole mismatch: half of it);
    rise in ns, delay in ps/mm"""
    return rise * 1000 / delay / 6, rise * 1000 / delay / 2


def line(a, read):
    checked(a, {'ohms': (5, 500, 'Ω'), 'width': (0.02, 50, 'mm'), 'gap': (0.02, GAP_MAX, 'mm'), 'rise': (0.001, 1000, 'ns'), 'h': (0.02, 5, 'mm'),
                'h2': (0.02, 5, 'mm'), 'er': (1, 15, 'εr'), 'cu': (0.005, 0.21, 'mm'), 'mask': (0, 0.1, 'mm')})
    if a.ohms is None and a.width is None:
        raise Problem('give ohms, or --width MM for the impedance it has')
    if a.gap and not a.pair:
        raise Problem('--gap is for a pair: --pair')
    if a.pair and a.ohms is None and not a.gap:
        raise Problem('--gap MM too, for the impedance of a pair')
    if a.ohms and a.width and (a.gap or not a.pair):
        raise Problem('ohms and all sizes given: leave out what is to be found')
    if a.h is None and any(x is not None for x in (a.h2, a.er, a.cu, a.mask)):
        raise Problem('--h MM too (the laminate down to the plane), or none of them for the stackup of the board')
    if a.h2 is not None and a.mask is not None:
        raise Problem('--mask is for an outer layer; with --h2 the track is inside the board')
    if a.h is not None and (a.layer or a.over):
        raise Problem('--layer and --over are for the stackup of the board, without --h')
    stack, layer, refs, said, assumed = words(a) if a.h is not None else of_board(a, read())
    if a.ohms is None:
        sizes = [(a.width, a.gap)]
    elif a.width:
        sizes = [(a.width, find(lambda g: solved(stack, layer, refs, a.width, g)[0].v, W_MIN, GAP_MAX, a.ohms, f'gap up to {GAP_MAX:g} mm between tracks {a.width:g} mm wide'))]
    else:
        gaps = ([a.gap] if a.gap else GAPS) if a.pair else [None]
        with Pool(len(gaps)) as pool:
            found = pool.map(width_for, [(stack, layer, refs, g, a.ohms) for g in gaps])
        sizes = [x for x in found if not isinstance(x, str)]
        if not sizes:
            raise Problem('; '.join(found))
    kind = 'differential' if a.pair else 'single-ended'
    out = [f'{kind.capitalize()}, {said}:']
    for w, g in sizes:
        z, delay = solved(stack, layer, refs, w, g)
        lo, hi = (solved(off(stack, dh, de), layer, refs, w, g)[0].v for dh, de in ((0.9, 1.05), (1.1, 0.95)))
        out.append(f"  {w:.3f} mm wide{f', gap {g:.3f} mm' if g else ''}: {z.v:.1f} Ω ±{max(z.err, 0.1):.1f} (field solver); {lo:.0f}-{hi:.0f} Ω if the laminate is 10 % "
                   f'and its εr 5 % off; {delay:.2f} ps/mm')
    if a.rise:
        a0, a1 = lengths(a.rise, delay)
        out.append(f'At a {a.rise:g} ns rise: up to {a0:.0f} mm (a sixth of the rise, the usual rule) its impedance hardly matters; from {a1:.0f} mm (half the '
                   'rise) it reflects its whole mismatch; between them in proportion. A clock or an unterminated line: keep to the shorter')
    out.append('Fabs hold ±10 % at best, on their own stackup: let them confirm the width. Other copper beside it lowers the impedance')
    return out, assumed


# ---- the copper of a solved `kp drop` against a temperature rise ----

COARSE = 0.2      # mm: the copper is looked at in squares of this (or of a cell)
REACH = 25.0      # mm: copper farther across than this is not counted as the same conductor
OWN = 0.1         # a neck whose own heat is under this part of the rise asked is no fault: what feeds it is, if anything
FEED = 2.0        # mm from the ends of a neck: the copper that decides how hot they are


class _Layer:
    """The net's copper on one layer as `kp drop` solved it: its cells, the current in each (J, A/mm²), and for every coarse
    square the densest cell (`rep`; `at`: square -> index into rep, or -1)"""

    def __init__(self, r, li, thick, board):
        cells, lay, v, _, (self.x0, self.y0, self.h, self.W, H) = r['maps']
        k = np.nonzero((lay == li) & np.isfinite(v))[0]
        self.name, self.t, self.board, self.ids, self.v = r['layers'][li], thick[r['layers'][li]], board, cells[k], v[k]
        self.i, self.j = np.divmod(self.ids, self.W)
        slope = lambda di, dj: sum(np.where(q >= 0, s * (self.v[q] - self.v), 0)
                                   for s, q in ((1, self.index(self.i + di, self.j + dj)), (-1, self.index(self.i - di, self.j - dj)))) / 2
        self.J = -np.stack([slope(0, 1), slope(1, 0)], 1) / (r['rho'] * self.h)
        self.size = np.hypot(*self.J.T)
        self.step = max(1, round(COARSE / self.h))
        order = np.argsort(-self.size, kind='stable')
        gi, gj = self.i // self.step, self.j // self.step
        self.at = np.full((H // self.step + 1, self.W // self.step + 1), -1)
        _, first = np.unique(gi[order] * self.at.shape[1] + gj[order], return_index=True)
        self.rep = order[first]
        self.gi, self.gj = gi[self.rep], gj[self.rep]
        self.at[self.gi, self.gj] = np.arange(len(self.rep))

    def index(self, i, j):
        c = i * self.W + j
        q = np.minimum(np.searchsorted(self.ids, c), len(self.ids) - 1)
        return np.where((self.ids[q] == c) & (j >= 0) & (j < self.W), q, -1) if len(self.ids) else np.full(len(c), -1)

    def across(self, s):
        """For squares s: the mean of the current along the direction it has there, over a line at right angles to it from edge to
        edge of the copper, A/mm², and that line's length in cells x h (up to two cells too long)"""
        c = self.rep[s]
        along = self.J[c] / np.maximum(self.size[c, None], 1e-12)
        flow, count = self.size[c].copy(), np.ones(len(c))
        for sign in (1, -1):
            on = np.arange(len(c))
            for n in range(1, int(REACH / self.h)):
                q = self.index(np.rint(self.i[c[on]] + sign * n * along[on, 0]).astype(int), np.rint(self.j[c[on]] - sign * n * along[on, 1]).astype(int))
                on, q = on[q >= 0], q[q >= 0]
                if not len(on):
                    break
                flow[on] += (self.J[q] * along[on]).sum(1)
                count[on] += 1
        return np.maximum(flow / count, 0), count * self.h

    def width(self, s):
        """That line's length from the board itself, mm, and where it is"""
        c = self.rep[s]
        at = np.array([self.x0 + (self.j[c] + 0.5) * self.h, self.y0 + (self.i[c] + 0.5) * self.h])
        ex, ey = self.J[c] / max(self.size[c], 1e-12)
        runs = self.board.cut(at, np.array([-ey, ex]), REACH)[0][self.name] if ex or ey else []
        return next((b - a for a, b, _ in runs if a <= 0 <= b), None), tuple(at)

    def ring(self, seed):
        """Squares of copper within FEED of the squares `seed`, going through copper only, without them"""
        n = max(1, round(FEED / (self.step * self.h)))
        lo = np.maximum(np.min(seed, 0) - n - 1, 0)
        a = self.at[lo[0]:np.max(seed[:, 0]) + n + 2, lo[1]:np.max(seed[:, 1]) + n + 2]
        m = np.zeros(a.shape, bool)
        m[seed[:, 0] - lo[0], seed[:, 1] - lo[1]] = True
        return a[ndimage.binary_dilation(m, np.ones((3, 3)), n, mask=(a >= 0) | m) & ~m & (a >= 0)]


def rise_2152(amps, area):
    """K, by the universal chart's fit, 100 at most; under 2 K beyond it, where it hardly matters"""
    f = lambda x: area_2152(amps, math.exp(x)) - area
    return 0.0 if amps <= 0 or f(-3) < 0 else 100.0 if f(math.log(100)) > 0 else math.exp(brentq(f, -3, math.log(100)))


def neck_heat(volts, feed):
    """own_heat of copper whose drop at 25 °C is `volts` and whose ends are `feed` K above that: hotter copper drops more (its mean
    is two thirds of the way to its hottest)"""
    x = 0.0
    for _ in range(30):
        x = min(500.0, own_heat(volts * (1 + ALPHA / (1 + 5 * ALPHA) * (feed + 2 / 3 * x)), 298 + feed))
    return x


def crowded(r, d, net, may, total=np.inf):
    """(layers, near, spots): the conductors of a solved net against the amperes that `may(mm²)` allows them. near: [{layer, at, w, amps, load: part of
    what it may}] of the squares nearest to their limit or over it; spots: the places over it, neighbouring squares together, also with L,
    squares, even (one neck), drop (V along it), length"""
    thick = {s['layer']: s['t'] for s in d['stackup'] if s['kind'] == 'copper'}
    b = Board(dict(d, **{k: [x for x in d[k] if x['net'] == net] for k in ('tracks', 'zones', 'pads')}))
    layers = [_Layer(r, li, thick, b) for li in range(len(r['layers']))]
    spots, near = [], []
    for L in layers:
        L.label, L.heat = np.zeros(len(L.rep), int), {}
        s = np.nonzero(L.size[L.rep] > may(2 * REACH * L.t) / (2 * REACH * L.t) / 2)[0]     # too thin for even the widest
        if not len(s):
            continue
        mean, rough = L.across(s)
        load = mean * rough * L.t / may(rough * L.t)
        for n, k in enumerate(np.argsort(-load, kind='stable')):
            if load[k] < 0.75 * max(1 - 2 * L.h / rough[k], 0.3) and n >= 10:    # surely enough, whatever the edges' cells hide
                break
            w, at = L.width(s[k])
            if w:
                amps = min(total, mean[k] * w * L.t)
                near.append({'layer': L.name, 'at': at, 'w': w, 'amps': amps, 'load': amps / may(w * L.t), 'square': s[k]})
        over = {x['square']: x for x in near if x['layer'] == L.name and x['load'] > 1}
        if not over:
            continue
        # neighbouring squares over the limit are one place
        sq = np.array(list(over))
        m = np.zeros(L.at.shape, bool)
        m[L.gi[sq], L.gj[sq]] = True
        L.label[sq] = ndimage.label(m, np.ones((3, 3)))[0][L.gi[sq], L.gj[sq]]
        for g in range(1, L.label.max() + 1):
            q = sq[L.label[sq] == g]
            v, J = L.v[L.rep[q]], L.size[L.rep[q]]
            one = r['rho'] * np.median(J) * L.step * L.h                     # the drop along one square
            # its length by the drop in steps, each over the density there: a neck in a long track doesn't count as the whole of it
            edges = np.linspace(v.min(), v.max(), max(1, min(20, int(np.ptp(v) / one / 2))) + 1)
            part = np.clip(np.searchsorted(edges, v, 'right') - 1, 0, len(edges) - 2)
            length = sum((edges[k + 1] - edges[k]) / (r['rho'] * np.median(J[part == k])) for k in np.unique(part)) + L.step * L.h
            worst = max((over[k] for k in q), key=lambda x: x['load'])
            even = np.percentile([over[k]['w'] for k in q], 90) < 1.6 * worst['w']      # one neck, not a neck and a track
            spots.append(dict(worst, L=L, squares=q, even=even, drop=np.ptp(v) + one, length=length))
            L.heat[g] = neck_heat(spots[-1]['drop'], 0)
    return layers, near, spots


def pulse(r, d, net, dt, seconds, total=np.inf):
    """Where a pulse of so many seconds heats the net's copper by more than dt: [{layer, at, w, amps, heat, want}] worst first. No
    heat leaves it (Onderdonk), but what leaves through the ends of a neck, or in a pulse so long that the chart has less"""
    most = pulse_density(dt, seconds)
    spots = crowded(r, d, net, lambda area: area * most, total)[2]
    for s in spots:
        area = s['w'] * s['L'].t
        chart = rise_2152(s['amps'], area) if s['amps'] <= 30 else 100
        s['heat'] = min(pulse_heat(s['amps'] / area, seconds), neck_heat(s['drop'], 0), chart if chart < 100 else math.inf)
        s['want'] = min(s['amps'] / most, area_2152(s['amps'], dt) if s['amps'] <= 30 and dt <= 100 else math.inf) / s['L'].t
    return sorted((s for s in spots if s['heat'] > dt), key=lambda s: -s['heat'])


def narrow(r, d, net, dt, total=np.inf):
    """Where the net's copper is narrower than its current (`total`: all loads together) wants at a rise of dt: {'narrow', 'short':
    [{layer, at, w, amps, want: (lo, hi), length, heat, feed, enough}] worst first, 'tightest': the same of the piece nearest to its
    limit (without the last four), 'vias': [(amps, at, allowed, heat)], 'nvias'}. A conductor is what a cut across the current meets on
    that layer; `length`: how far the copper goes on being too narrow; `feed`: rise of the hotter of the ends, by the chart;
    `heat`: neck_heat above that; `enough`: the width that keeps the sum under dt, or None (its ends
    are too hot, or it is not one neck). short: over by the chart, but feed + heat
    is under dt, or its own part next to nothing."""
    thick = {s['layer']: s['t'] for s in d['stackup'] if s['kind'] == 'copper'}
    layers, near, spots = crowded(r, d, net, lambda area: amps_2152(area, dt), total)
    joins = {}                                                              # layers a via's or pad's hole joins, with the current
    for amps, at, la, lb in r['vias']:
        for name in (la, lb):
            joins.setdefault(tuple(np.round(at, 3)), {})[name] = max(amps, joins.get(tuple(np.round(at, 3)), {}).get(name, 0))
    holes = {tuple(np.round(x['at'], 3)): x['drill'] for x in d['pads'] + d['vias'] if x['net'] == net and x.get('drill')}

    def feed(s):
        """The rise of the copper round the ends of s: on each side (by its potential) that which carries most, by the chart"""
        L = s['L']
        ring = L.ring(np.stack([L.gi[s['squares']], L.gj[s['squares']]], 1))
        got = [(L, k) for k in ring]
        xy = lambda M, k: np.stack([M.x0 + (M.gj[k] + 0.5) * M.step * M.h, M.y0 + (M.gi[k] + 0.5) * M.step * M.h], 1)
        here = xy(L, np.concatenate([ring, s['squares']]))
        for at, names in joins.items():                                     # through a hole near its ends, to the other layers
            reach = holes[at] / 2 + 2 * L.step * L.h
            if names.get(L.name, 0) >= 0.1 * s['amps'] and np.min(np.hypot(*(here - at).T)) < reach:
                for M in layers:
                    if M is not L and names.get(M.name, 0) >= 0.1 * s['amps']:
                        k = np.nonzero(np.hypot(*(xy(M, np.arange(len(M.rep))) - at).T) < reach)[0]
                        if len(k):
                            got += [(M, q) for q in np.concatenate([k, M.ring(np.stack([M.gi[k], M.gj[k]], 1))])]
        mid, sides = np.median(L.v[L.rep[s['squares']]]), ([], [])
        for M in layers:
            k = np.array([q for N, q in got if N is M], int)
            if len(k):
                mean, rough = M.across(k)
                for q, x, w in zip(k, mean, rough):
                    sides[int(M.v[M.rep[q]] > mid)].append((x * w * M.t, x, M, q))
        ends = [0.0]
        for side in sides:
            side.sort(key=lambda x: -x[0])
            top = side[:max(1, len(side) // 4)] if side else []
            rises = []
            for _, x, M, q in top[::max(1, len(top) // 9)]:
                if w := M.width(q)[0]:
                    hot = rise_2152(min(total, x * w * M.t), w * M.t)
                    rises.append(min(hot, M.heat.get(M.label[q], hot)))     # another short neck: no hotter than it can get
            ends.append(float(np.median(rises)) if rises else 0.0)
        return max(ends)

    for s in spots:
        s['want'] = tuple(sorted((area_2152(s['amps'], dt) / thick[s['layer']], width_brooks(s['amps'], dt, thick[s['layer']]))))
        s['feed'] = feed(s)
        s['heat'] = neck_heat(s['drop'], s['feed'])
        gets = lambda f: s['feed'] + neck_heat(s['drop'] / f, s['feed']) - dt     # all of it f times as wide
        s['enough'] = None if s['feed'] > 0.95 * dt or not s['even'] else s['w'] if gets(1) <= 0 else s['w'] * brentq(gets, 1, 1e4)
    spots.sort(key=lambda s: -s['load'])
    fault = lambda s: s['feed'] + s['heat'] > dt and s['heat'] > OWN * dt
    odd = r['drilled'][1] if r.get('drilled') else DRILL
    given = bool(r.get('drilled') and r['drilled'][2])
    isvia = {tuple(np.round(x['at'], 3)) for x in d['vias'] if x['net'] == net}
    thickness = sum(s['t'] for s in d['stackup'] if s['kind'] != 'mask')
    vias = []
    for q, names in joins.items():
        amps, dr = max(names.values()), holes[q]
        area = barrel(odd if q in isvia and (given or dr < 0.05) else dr, r['plating'])
        if amps > (ok := amps_2152(area, dt)):
            vias.append((amps, q, ok, neck_heat(amps * r['rho'] * thickness / area, 0)))
    return {'narrow': [s for s in spots if fault(s)], 'short': [s for s in spots if not fault(s)], 'tightest': max(near, key=lambda x: x['load'], default=None),
            'vias': sorted(vias, key=lambda x: -x[0] / x[2]), 'nvias': len(joins)}


def place(s):
    return f"{s['layer']} ({s['at'][0]:.2f}, {s['at'][1]:.2f}): {s['w']:.2f} mm carries {s['amps']:.2f} A"


def mend(s, dt):
    """One of narrow's places in words, with the width it wants"""
    lo, hi = s['want']
    parts = f"{s['length']:.1f} mm long: the copper at its ends +{s['feed']:.1f} K, its own heat up to {s['heat']:.1f} K more"
    if s['enough'] and s['enough'] < hi:
        return f"{place(s)}, a neck {parts}; as short as it is, {math.ceil(s['enough'] * 20) / 20:.2f} mm will do (a long track: {hi:.2f})"
    if s['heat'] < dt:
        return f"{place(s)}, make it {hi:.2f} mm ({lo:.2f} by the other fit), {parts}: what feeds it is at its limit too"
    return f"{place(s)}, make it {hi:.2f} mm ({lo:.2f} by the other fit); {s['length']:.0f} mm of its way are too narrow"


def narrow_text(r, d, net, dt, total):
    f = narrow(r, d, net, dt, total)
    parts = lambda s: f"{s['length']:.1f} mm long: the copper at its ends +{s['feed']:.1f} K, its own heat up to {s['heat']:.1f} K more"
    out = [f'Width for +{dt:g} K, each conductor alone, no plane near:']
    for s in f['narrow'][:6]:
        out.append(f'  too narrow: {mend(s, dt)}')
    if len(f['narrow']) > 6:
        out.append(f"  and {len(f['narrow']) - 6} more")
    if f['short']:
        s = max(f['short'], key=lambda s: s['heat'] + s['feed'])
        out.append(f"  short necks, no fault of their own: {len(f['short'])}; the hottest {place(s)}, {parts(s)}")
    if not f['narrow']:
        s = f['tightest']
        out.append('  no track or neck too narrow' + ('' if f['short'] or not s else f"; the nearest to its limit: {place(s)}, {100 * s['load']:.0f} % of what it may"))
    if f['vias']:
        amps, at, ok, heat = f['vias'][0]
        out.append(f"  vias and plated holes: {len(f['vias'])} of {f['nvias']} over the cautious limit, the worst ({at[0]:.2f}, {at[1]:.2f}): {amps:.2f} A, limit {ok:.2f}; "
                   f"up to {heat:.1f} K above the copper at its ends: " + ('add vias' if heat >= dt / 4 else 'that copper decides, not the via'))
    elif f['nvias']:
        out.append('  vias and plated holes: all within the limit')
    out.append(f'  Source: {SOURCE}')
    return '\n'.join(out)


# ---- the command ----

def arguments(commands):
    c = commands.add_parser('calc', help='width for a current, vias, width for an impedance on a stackup, spacing for a voltage',
                            description='sums that go wrong from memory, each with its range, its source and its limits; mm')
    s = c.add_subparsers(dest='sum', required=True, metavar='SUM')
    n = lambda p, *names, **k: p.add_argument(*names, type=float, **k)
    p = s.add_parser('current', help='track width for a current and a temperature rise, or the current for a width')
    n(p, 'amps', nargs='?', help='amperes, DC or rms')
    n(p, '--width', help='mm: what does it carry?')
    n(p, '--dt', metavar='K', help='temperature rise; default 20 (assumed)')
    n(p, '--cu', metavar='MM', help='copper thickness; default 0.035, 1 oz (assumed)')
    p = s.add_parser('via', help='resistance, current, inductance, capacitance of a via')
    n(p, '--drill', required=True, metavar='MM', help='the finished hole')
    n(p, 'amps', nargs='?', help='amperes: how many vias does that want?')
    p.add_argument('--count', type=int, help='vias in parallel')
    n(p, '--dt', metavar='K', help='temperature rise; default 20 (assumed)')
    n(p, '--plating', metavar='MM', help='default 0.025 (assumed)')
    n(p, '--length', metavar='MM', help='default 1.6 (assumed)')
    n(p, '--return', dest='ret', metavar='MM', help='to the nearest return via, between centres; default 1 (assumed)')
    n(p, '--pad', metavar='MM', help='its pad, for the capacitance')
    n(p, '--clear', metavar='MM', help='the hole in the planes round it, for the capacitance')
    n(p, '--er', help='default 4.3 (assumed)')
    p = s.add_parser('impedance', help='width (and gap) for an impedance on a stackup, or the impedance of a width; delay; from which length it matters',
                     description='On the stackup of the open board, or on the one given by --h and the rest')
    n(p, 'ohms', nargs='?')
    p.add_argument('--pair', action='store_true', help='differential')
    n(p, '--width', metavar='MM', help='known: then the impedance, or for a pair with ohms the gap')
    n(p, '--gap', metavar='MM', help="a pair's; without it the widths for a few gaps")
    n(p, '--rise', metavar='NS', help='rise time: from which length does the impedance matter?')
    p.add_argument('--layer', help="the track's, on the board's stackup; default the top one")
    p.add_argument('--over', nargs='+', action='extend', metavar='LAYER', help='its planes; default the next copper layers (assumed)')
    n(p, '--h', metavar='MM', help='instead of the board: laminate down to the plane')
    n(p, '--h2', metavar='MM', help='and up from the track to a plane above it: an inner layer')
    n(p, '--er', help='default 4.3 (assumed)')
    n(p, '--cu', metavar='MM', help='copper thickness; default 0.035 (assumed)')
    n(p, '--mask', metavar='MM', help='solder mask; default 0.015 (assumed)')
    p.add_argument('--board', help=argparse.SUPPRESS)
    p = s.add_parser('spacing', help='least spacing for a voltage (IPC-2221, no safety standard)')
    n(p, 'volts', help='DC or peak')
    p.add_argument('--rms', action='store_true', help='the volts are rms of a sine')
    n(p, '--altitude', metavar='M')


def command(a, read):
    """read: gives dump.py's board, only asked if the sum needs it"""
    try:
        out, assumed = {'current': current, 'via': via, 'spacing': spacing}[a.sum](a) if a.sum != 'impedance' else line(a, read)
    except Problem as e:
        sys.exit(f'kp calc {a.sum}: {e}')
    print('\n'.join(out + ([f"ASSUMED (nobody said): {'; '.join(x for x in assumed if x)}"] if assumed else [])))
