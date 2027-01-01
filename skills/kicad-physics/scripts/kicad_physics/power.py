"""`kp power`: the whole board against PROJECT.power.toml (powerfile.py): every path there and back, in every case, against its limits.

A net is solved once, for all paths and cases that use it: one set of cells, one factorisation, a right-hand side for each case (continuous, and
at the peaks). Nets run side by side. What a net can say by itself (tracks, necks, vias) is judged there (`net_job`), the drop of a path, which
goes over several nets, at the end (`verdicts`)."""
import json
import math
import os
import re
import sys
import time
from collections import namedtuple
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context

import numpy as np

from . import calc, drop, picture, powerfile, sums, supplies
from .powerfile import Problem, last

NEAR = 3.0        # mm: vias so near to each other are told as one place
PART = 0.1        # a path or a via that has less than this part of a current has no part in its fault
OTHER = 50.0      # a via has nothing beside it if its current finds no other way under so many times its own resistance through the board
                  # (a 0.3 mm hole: some 55 mΩ, 110 squares of 35 µm copper), or if a path over that way would lose more than it may
SURGE = 10.0      # the same for a protection diode, whose current should share vias at its pad
SECONDS = 60      # for one net; what it has by then stands, with its error
CELLS = 5e5       # of a net in the third step; finer only where a drop is not settled by then
MEMORY = 3e9      # bytes that a net of the most cells takes
GROUND = 'the way to ground'
LEAD = 0.5        # mm: a part's plated hole above this has a lead in it, which carries the current; below it is a via

# what one path (or surge) puts through a net: kind 'path', 'surge', 'short' (until a fuse trips) or 'gap' (1 A, to find the thinnest copper on a way that the file lacks); cases: () for all; into, out: contacts (indices of pads)
Hop = namedtuple('Hop', 'who load kind cases into out amps limits budget')     # budget: V that the whole path may drop, or None
# kind: open, drop, via, alone, track, pulse; paths: [(name, part of the current)]; over: how many times the limit
Fault = namedtuple('Fault', 'kind net case paths over at text')


def beyond(d, names, fuses, gaps, limits):
    """{net: [Hop]} behind the parts that pass current on: a short at each plug through the fuse before it, and 1 A over each way that the file lacks"""
    out = {}

    def along(who, kind, way, to, amps):
        for net, a, b in zip(way[1::2], way[::2], [*way[2::2], to]):
            into, off = names.pads(a, net), names.pads(b, net)
            if into and off:
                out.setdefault(net, []).append(Hop(who, to, kind, (), (into,), (off,), amps, limits, None))
    for x in fuses:
        if x['surge']:
            amps = powerfile.Amps(0, x['surge'].amps, x['surge'].seconds)
            for plug, way in x['plugs']:
                along(x['ref'], 'short', (x['ref'], *way), plug, amps)
            if x['before'] and (own := names.pads(x['ref'], x['near'])) not in x['before']:
                out.setdefault(x['near'], []).append(Hop(x['ref'], x['plugs'][0][0], 'short', (), tuple(x['before']), (own,), amps, limits, None))
    for g in gaps:
        for ref, net in g['plugs'] or [(r, n) for r in g['chips'] for n in g['ways'] if r in names.takers(n)[1]]:
            along(g['net'], 'gap', (g['parts'][0], *g['ways'][net]), ref, powerfile.Amps(0, 1.0, 0))
    return out


def hops_of(bound, diodes):
    out = {}
    for d in bound.drawn:
        for name, amps, hops in d.loads:
            for net, into, to in hops:
                out.setdefault(net, []).append(Hop(d.path.name, name, 'path', d.path.cases, into, to, amps, d.path.limits, powerfile.drop_limit(d)))
    for x in diodes:
        if not x['ground']:
            continue
        s = x['surge']
        amps = powerfile.Amps(0, s.amps, s.seconds) if s and s.amps and s.seconds else powerfile.Amps(0, 1.0, 0)
        for net, pads, plug_pads, plug in [(n, tuple(p), tuple(q), plug) for n, p, plug, q in x['lines']] + [(*map(lambda v: v if isinstance(v, str) else tuple(v), x['ground']), 'back')]:
            out.setdefault(net, []).append(Hop(x['ref'], plug, 'surge', (), (plug_pads,), (pads,), amps, x['limits'], None))
    return out


def whole(hops):
    """{pad: its contact}: the contacts of all hops, those with a pad in common as one"""
    group = {}
    for h in hops:
        for c in h.into + h.out:
            one = set(c).union(*(group[p] for p in c if p in group))
            for p in one:
                group[p] = one
    return {p: min(g) for p, g in group.items()}, {min(g): sorted(g) for g in group.values()}


class Net:
    """A net's contacts and currents, solved on any cells"""

    def __init__(self, d, net, hops, cases, plating):
        self.d, self.net, self.hops, self.plating = d, net, hops, plating
        self.drills = {tuple(np.round(v['at'], 3)): v['drill'] for v in d['vias'] if v['net'] == net}
        self.drills |= {tuple(np.round(p['at'], 3)): p['drill'] for p in d['pads'] if p['net'] == net and 0 < p.get('drill', 0) <= LEAD}
        self.contact, self.groups = whole(hops)
        self.runs = {}                                     # {(case, 'cont' | 'peak') or ('surge', ref, plug or 'back'): [hops]}
        for c in cases:
            on = [h for h in hops if h.kind == 'path' and (not h.cases or c in h.cases) and h.amps.peak]
            if on:
                self.runs[c, 'cont'] = on
                if any(h.amps.peak > h.amps.cont for h in on):
                    self.runs[c, 'peak'] = on
        for h in hops:
            if h.kind != 'path':
                self.runs['surge', h.who, h.load, h.kind] = [h]

    def amps(self, run, only=None):
        """{contact: A drawn} of a run, or of one path in it"""
        out = {}
        for h in self.runs[run]:
            if only in (None, h.who) and h not in self.apart:
                a = h.amps.cont if run[1] == 'cont' else h.amps.peak
                for cs, sign in ((h.into, -1), (h.out, 1)):
                    for c in cs:
                        k = str(self.contact[c[0]])
                        out[k] = out.get(k, 0) + sign * a / len(cs)
        return out

    def at(self, cells, open_gaps):
        """What `drop.refined` wants of cells: {drop: {(run, path, load, which of its hops here): V}}, and the solution"""
        nodes = {str(k): np.concatenate([cells.pad_nodes(self.d['pads'][i]) for i in g]) for k, g in self.groups.items()}
        # islands of copper: contacts that nothing joins to each other are solved apart
        left, islands = [(k, n) for k, n in nodes.items() if len(n)], []
        while left:
            solve, live = cells.joined(left, open_gaps)
            islands.append((live, solve))
            left = [(k, n) for k, n in left if k not in live]
        island = {k: i for i, (live, _) in enumerate(islands) for k in live}
        ends = lambda h: {island.get(str(self.contact[c[0]]), -1) for c in h.into + h.out}
        apart = [h for h in self.hops if len(ends(h)) > 1 or -1 in ends(h)]
        if open_gaps and len(apart) > len(self.apart):
            raise drop.Problem('cut there, the current has no way')
        self.apart = apart

        def solve(amps):
            """(V of the nodes, V of the contacts)"""
            v, named = np.full(cells.n, np.nan), {}
            for live, f in islands:
                mine = {k: a for k, a in amps.items() if isinstance(k, int) or k in live}
                if any(mine.values()):
                    vj, at = f(mine)
                    v = np.where(np.isnan(v), vj[:cells.n], v)
                    named.update({k: at[k] for k in live})
            return v, named

        r = drop.result(cells) | {'drop': {}, 'sense': {}, 'volts': {}, 'cells': cells, 'solve': solve}
        for run in self.runs:
            if run[0] == 'surge':                          # when it is judged: a chip may have dozens
                continue
            v, named = solve(self.amps(run))
            r['volts'][run] = v
            if run[1] == 'cont' and (run[0], 'peak') in self.runs:
                continue
            count = {}
            for h in self.runs[run]:
                k = count[h.who, h.load] = count.get((h.who, h.load), -1) + 1
                volt = lambda cs: [named.get(str(self.contact[c[0]]), 0.0) for c in cs]
                r['drop'][run, h.who, h.load, k] = 0.0 if h in apart else max(volt(h.into)) - min(volt(h.out))
        return r

    def volts(self, r, run):
        if run not in r['volts']:
            r['volts'][run] = r['solve'](self.amps(run))[0]
        return r['volts'][run]

    def budgets(self):
        return {(run, h.who, h.load): h.budget for run, hs in self.runs.items() for h in hs}


def seen(net, r, run):
    """A run of the solved net in the form of `kp drop`, for its judges and pictures"""
    v = net.volts(r, run)
    return r | r['cells'].seen(v - np.nanmax(v))


def shares(net, r, run, at, layer=None):
    """[(path, its part of the current there)], the most first, of a via at `at`, or of the copper on `layer`"""
    c = r['cells']
    if layer is None:
        links = [(na, nb, g) for p, _, _, na, nb, g in c.vias if tuple(np.round(p, 3)) == tuple(np.round(at, 3))]
        part = lambda v: max((abs(v[na] - v[nb]) * g for na, nb, g in links if np.isfinite(v[na] - v[nb])), default=0)
    else:
        li, i, j = c.names.index(layer), int((at[1] - c.y0) / c.h), int((at[0] - c.x0) / c.h)
        ii, jj = np.mgrid[i - 1:i + 2, j - 1:j + 2]
        a = c.node(li, ii.ravel(), jj.ravel())
        pairs = [(p, q) for p in a for q in a if 0 <= p < q]
        part = lambda v: max((abs(v[p] - v[q]) for p, q in pairs if np.isfinite(v[p] - v[q])), default=0)
    names = list(dict.fromkeys(h.who for h in net.runs[run]))
    got = {n: part(r['solve'](net.amps(run, n))[0]) if len(names) > 1 else 1.0 for n in names}
    total = sum(got.values()) or 1
    return sorted(((n, x / total) for n, x in got.items() if x > PART * total), key=lambda x: -x[1])


def alone(net, r, run, at):
    """Whether a via has nothing beside it if it fails (OTHER, SURGE)"""
    c, v0 = r['cells'], net.volts(r, run)
    amps, na, nb, g = max((abs(np.nan_to_num(v0[na] - v0[nb])) * g, na, nb, g) for p, _, _, na, nb, g in c.vias if tuple(np.round(p, 3)) == at)
    if v0[na] < v0[nb]:
        na, nb = nb, na
    v, named = r['solve']({int(na): -1.0, int(nb): 1.0})
    own = min(g * (v[na] - v[nb]), 1 - 1e-9)               # the part of 1 A sent from one end of it to the other that it takes itself
    thick = sum(s['t'] for s in net.d['stackup'] if s['kind'] != 'mask')
    if own / (1 - own) / g > (SURGE if run[0] == 'surge' else OTHER) * c.rho * thick / sums.barrel(net.drills[at], net.plating):
        return True
    volt = lambda cs, worst: worst(named.get(str(net.contact[c[0]]), 0.0) for c in cs)      # without it: what 1 A round it makes, times amps / (1 - own)
    count = {}
    for h in net.runs[run]:
        k = count[h.who, h.load] = count.get((h.who, h.load), -1) + 1
        if h.budget and r['drop'].get((run, h.who, h.load, k), 0) + amps / (1 - own) * (volt(h.into, max) - volt(h.out, min)) > h.budget:
            return True
    return False


def beside(net, at):
    """' by R12.2' if a contact of the net is within 5 mm"""
    d = net.d['pads']
    near = min((math.dist(d[i]['at'], at), f"{d[i]['ref']}.{d[i]['num']}") for g in net.groups.values() for i in g)
    return f' by {near[1]}' if near[0] < 5 else ''


def judged(net, r, strong):
    """([Fault], {(diode, plug or 'back'): what its way hangs on}, [{kind, who, load, net, and the place}]: the hottest in a short, the thinnest of a gap);
    strong: the diodes whose ground must not hang on one via"""
    d, faults, hangs, places = net.d, [], {}, []
    drills = net.drills
    total = lambda run: sum(a for a in net.amps(run).values() if a > 0)
    spot = lambda p: f'({p[0]:.2f}, {p[1]:.2f})'
    for run in net.runs:
        if not any(net.amps(run).values()):
            continue
        case, kind = run[:2]
        if run[3:] in (('short',), ('gap',)):
            h = net.runs[run][0]
            if run[3] == 'short':
                spots = calc.pulse(seen(net, r, run), d, net.net, h.limits['pulse'], h.amps.seconds, total(run))
            else:
                spots = sorted(calc.crowded(seen(net, r, run), d, net.net, lambda area: sums.amps_2152(area, h.limits['rise']), total(run))[1], key=lambda s: -s['load'])
            places += [dict(kind=run[3], who=h.who, load=h.load, net=net.net, **{k: s[k] if k == 'layer' else tuple(map(float, s[k])) if k == 'at' else float(s[k])
                                                                               for k in ('layer', 'at', 'w', 'amps', 'heat', 'want') if k in s}) for s in spots[:1]]
            continue
        vias, v = {}, net.volts(r, run)
        for at, _, _, na, nb, g in r['cells'].vias:
            k = tuple(np.round(at, 3))
            if k in drills and np.isfinite(v[na] - v[nb]):
                vias[k] = max(vias.get(k, 0), abs(v[na] - v[nb]) * g)
        if case == 'surge':
            h = net.runs[run][0]
            on = {k: a for k, a in vias.items() if a >= PART * total(run)}
            most = max(on, key=on.get, default=None)
            lone = most is not None and on[most] > 0.9 * total(run) and alone(net, r, run, most)
            at = r['solve'](net.amps(run))[1]
            ohms = (at[str(net.contact[h.into[0][0]])] - at[str(net.contact[h.out[0][0]])]) / h.amps.peak
            hangs[h.who, h.load] = dict(net=net.net, vias=len(on), mohm=float(ohms) * 1000, lone=lone and [float(x) for x in most])
            if lone and (h.load == 'back' and h.who in strong or h.amps.seconds):
                what = GROUND if h.load == 'back' else f'its line to {h.load}'
                faults.append(Fault('alone', net.net, None, [(h.who, 1.0)], 2.0, most, f'{what} hangs on one via at {spot(most)}: at least 2, best 3, at its pad'))
            for s in calc.pulse(seen(net, r, run), d, net.net, h.limits['pulse'], h.amps.seconds, total(run))[:1] if h.amps.seconds else ():
                faults.append(Fault('pulse', net.net, '', [(h.who, 1.0)], s['heat'] / h.limits['pulse'], s['at'],
                                    f"{calc.place(s)} for the surge: +{s['heat']:.0f} K, limit {h.limits['pulse']:g}: make it {s['want']:.2f} mm"))
            continue
        view = seen(net, r, run)
        # the limits differ by path: each set of them is judged, and counts where a path with it has the most of the current
        for limits in {tuple(sorted(h.limits.items(), key=str)): h.limits for h in net.runs[run]}.values():
            mine = {h.who for h in net.runs[run] if h.limits == limits}
            others = len({h.who for h in net.runs[run]}) > len(mine)

            def blame(at, layer=None):
                got = shares(net, r, run, at, layer)
                return got if got and (not others or got[0][0] in mine) else None

            if kind == 'cont':
                may = {k: limits.get('via') or sums.amps_2152(sums.barrel(drills[k], net.plating), limits['rise']) for k in vias}
                over, told = sorted((k for k in vias if vias[k] > may[k]), key=lambda k: -vias[k] / may[k]), set()
                for k in over:
                    if k in told:
                        continue
                    place, left = {k}, [k]                  # the vias round it that carry with it
                    while left:
                        a = left.pop()
                        new = {b for b in vias if b not in place and math.dist(a, b) < NEAR and vias[b] >= PART * vias[k]}
                        place |= new
                        left += new
                    told |= place
                    who = blame(k)
                    if not who:
                        continue
                    amps = sum(vias[b] for b in place)
                    more = max(1, math.ceil(amps / may[k]) - len(place))
                    lone = len(place) == 1 and vias[k] > limits['alone'] and alone(net, r, run, k)
                    why = f"limit {may[k]:.2g} A" + ('' if limits.get('via') else f" for a {drills[k]:g} mm hole (+{limits['rise']:g} K)")
                    if len(place) == 1:
                        said = f'{amps:.3g} A through one via at {spot(k)}{beside(net, k)}, {why}' + (', and nothing beside it if it fails' if lone else '')
                    else:
                        said = f'{amps:.3g} A through {len(place)} vias round {spot(k)}{beside(net, k)}, up to {vias[k]:.2g} A in one, {why}'
                    faults.append(Fault('via', net.net, case, who, vias[k] / (min(may[k], limits['alone']) if lone else may[k]), k, f"{said}: {more} more vi{'a' if more == 1 else 'as'} beside {'it' if len(place) == 1 else 'them'}"))
                f = calc.narrow(view, d, net.net, limits['rise'], total(run))
                for s in f['narrow']:
                    if who := blame(s['at'], s['layer']):
                        faults.append(Fault('track', net.net, case, who, s['load'], tuple(map(float, s['at'])), f"{calc.mend(s, limits['rise'])}, for +{limits['rise']:g} K"))
            else:
                seconds = max(h.amps.seconds for h in net.runs[run] if h.amps.peak > h.amps.cont)
                if seconds:
                    for s in calc.pulse(view, d, net.net, limits['pulse'], seconds, total(run)):
                        if who := blame(s['at'], s['layer']):
                            faults.append(Fault('pulse', net.net, case, who, s['heat'] / limits['pulse'], tuple(map(float, s['at'])),
                                                f"{calc.place(s)} for {seconds * 1000:g} ms: +{s['heat']:.0f} K, limit {limits['pulse']:g}: make it {s['want']:.2f} mm"))
            if (case, 'peak') in net.runs and kind == 'cont':
                continue                                       # the larger of the two currents tells it
            for k in sorted(vias, key=lambda k: -vias[k]):
                if vias[k] <= limits['alone']:
                    break
                if alone(net, r, run, k) and (who := blame(k)):
                    faults.append(Fault('alone', net.net, case, who, vias[k] / limits['alone'], k,
                                        f"{vias[k]:.3g} A at {spot(k)}{beside(net, k)}"))
    return faults, hangs, places


def settled(net):
    """For drop.refined: whether finer cells would change no verdict on a drop. An error of a twentieth of what the path may drop is little"""
    budget = net.budgets()

    def clear(r):
        for (run, who, load, k), v in r['drop'].items():
            most = budget[run, who, load]
            if run[0] != 'surge' and r['err'][run, who, load, k] > max(0.05 * most if most else 1e-3, drop.ERR * abs(v)):
                return False
        return True
    return clear


def net_job(job):
    d, name, hops, cases, options, out = job
    t0 = time.time()
    d = dict(d, **{k: [x for x in d[k] if x['net'] == name] for k in ('tracks', 'vias', 'zones')})
    plating, rho = options['plating'], sums.RHO_20 * (1 + sums.ALPHA * (options['temp'] - 20))
    odd = [v for v in d['vias'] if not 0.05 <= v['drill'] < (v['d'] or math.inf)]
    d['vias'] = [dict(v, drill=drop.DRILL) if v in odd else v for v in d['vias']]
    net = Net(d, name, hops, cases, plating)
    try:
        r = drop.refined(d, name, net.at, rho, plating, long=options['long'], limit=options['seconds'], start=2, first=CELLS, clear=settled(net), say=lambda text: None)
    except drop.Problem as e:
        return dict(net=name, problem=str(e), seconds=time.time() - t0)
    faults, hangs, places = judged(net, r, options['strong'])
    apart, refs = {}, lambda cs: {d['pads'][c[0]]['ref'] for c in cs}
    for h in (h for h in net.apart if h.kind in ('path', 'surge')):      # a line for each path, whichever of its ends is the one that all share
        ends = apart.setdefault(h.who, (set(), set()))
        ends[0].update(refs(h.into)), ends[1].update(refs(h.out))
    for who, (into, to) in apart.items():
        faults.append(Fault('open', name, '', [(who, 1.0)], math.inf, None, f"no copper joins {', '.join(sorted(into))} to {', '.join(sorted(to))} yet"))
    places += [dict(kind='not laid', who=h.who, load=h.load, net=name) for h in net.apart if h.kind == 'short']
    drops = [dict(run=run[0], who=who, load=load, volts=float(v), err=float(r['err'][run, who, load, k])) for (run, who, load, k), v in r['drop'].items() if run[0] != 'surge']
    pictures = {}
    budget = net.budgets()
    for run in net.runs:
        case, kind = run[:2]
        if case == 'surge' or not any(net.amps(run).values()):
            continue
        title = f"{last(name)}{f', {case}' if case else ''}"
        hot = [f for f in sorted(faults, key=lambda f: -f.over) if f.at and f.case == case and (f.kind == 'pulse') == (kind == 'peak')]
        if hot:
            png = os.path.join(out, f'{slug(name)}{"-" + slug(case) if case else ""}{"-peak" if kind == "peak" else ""}-current.png')
            picture.draw_drop(seen(net, r, run), 'density', [title, 'Current density' + (' at the peak' if kind == 'peak' else '')], ['Rings: what fails, worst first. Grey: no copper of the net.'],
                              [(i + 1, f.at) for i, f in enumerate(hot[:9])], png)
            pictures[png] = ('heat', case, [n for f in hot for n, _ in f.paths])
        if kind == 'peak' or (case, 'peak') not in net.runs:
            much = [who for (q, who, load, k), v in r['drop'].items() if q == run and budget[run, who, load] and v > budget[run, who, load] / 4]
            if much:                                       # it may turn out to be what fails: `verdicts` keeps it then
                png = os.path.join(out, f'{slug(name)}{"-" + slug(case) if case else ""}-drop.png')
                picture.draw_drop(seen(net, r, run), 'drop', [title, 'Voltage below its highest point' + (', at the peak' if kind == 'peak' else '')], ['Grey: no copper of the net.'], [], png)
                pictures[png] = ('drop', case, much)
    return dict(net=name, faults=faults, hangs=hangs, places=places, drops=drops, cell=float(r['cell_mm']), note=r['note'] and r['note'].replace('a smaller --cell MM or ', ''), unknowns=r['nodes'], pictures=pictures, odd=len(odd), seconds=time.time() - t0)


def slug(name):
    return ''.join(c if c.isalnum() or c in '+-_.' else '_' for c in name.strip('/'))


def verdicts(bound, results, limits_of):
    """[Fault] of drops, and {(path, case): (drop, error, limit, the load)} of the load that is worst off"""
    sums_, faults, best = {}, [], {}
    for r in results:
        for x in r.get('drops', ()):
            v = sums_.setdefault((x['who'], x['run'], x['load']), [0.0, 0.0, {}])
            v[0] += max(x['volts'], 0)                     # what others lift the ground by is no help to count on
            v[1] += x['err']
            v[2][r['net']] = v[2].get(r['net'], 0) + max(x['volts'], 0)
    unsolved = {r['net'] for r in results if 'problem' in r or any(f.kind == 'open' for f in r.get('faults', ()))}
    for d in bound.drawn:
        may = powerfile.drop_limit(d)
        for (who, case, load), (v, err, nets) in sums_.items():
            if who != d.path.name or unsolved & {n for name, _, hops in d.loads if name == load for n, *_ in hops}:
                continue
            old = best.get((who, case))
            if old is None or v > old[0]:
                best[who, case] = (v, err, may, load, nets)
    for (who, case), (v, err, may, load, nets) in best.items():
        if may and v > may:
            net = max(nets, key=nets.get)
            part = f', {nets[net] / v * 100:.0f} % of it on {last(net)}' if len(nets) > 1 else ''
            faults.append(Fault('drop', net, case, [(who, 1.0)], v / may, None, f'{v * 1000:.0f} mV ±{err * 1000:.0f} lost on the way to {load} and back{part}, limit '
                                f'{may * 1000:.0f} mV ({limits_of[who]["drop"]}): wider or more copper there, or the parts nearer' + (' (close: --long for finer cells)' if v - err < may else '')))
    return faults, best


def shorts(fuses, results, limit):
    """([Fault], [question]) of the copper that gets too hot by a short at a plug until the fuse before it trips; each fuse gets its `state`"""
    faults, asked, places = [], [], [p for r in results for p in r.get('places', ())]
    unsolved = {r['net'] for r in results if 'problem' in r}
    for x in fuses:
        ref, plugs = x['ref'], ', '.join(dict.fromkeys(p for p, _ in x['plugs']))
        mine = [p for p in places if p['who'] == ref and p['kind'] in ('short', 'not laid')]
        worst = max((p for p in mine if p['kind'] == 'short'), key=lambda p: p['heat'], default=None)
        x['state'] = ('fails' if not x['typical'] else 'open') if worst else 'unclear' if not x['surge'] else 'not laid' if mine else 'unsolved' if unsolved & {n for _, way in x['plugs'] for n in (x['near'], *way[::2])} else 'holds'
        through = x['surge'] and f"{x['surge'].amps:g} A for {x['surge'].seconds:g} s"
        x['through'] = through
        if worst:
            # from a second on heat leaves the copper: then the chart has the word, and it ends at 100 K
            over = next((k for k in (100 if x['surge'].seconds >= 1 else 500, 500) if worst['heat'] >= k), None)
            hot = f"{last(worst['net'])}, {calc.place(worst)}: " + (f"over +{over} K" if over else f"+{worst['heat']:.0f} K") + f", limit {limit:g}: make it {worst['want']:.2f} mm"
            if x['typical']:
                asked.append(('', f'what does {ref} let through in a short at {plugs} until it trips (time to trip in its data sheet; [protect] {ref} = "{through}")? With that, typical of {x["typical"]} at its slowest: {hot}'))
            else:
                faults.append(Fault('pulse', worst['net'], '', [(ref, 1.0)], worst['heat'] / limit, worst['at'], f"a short at {plugs if worst['net'] == x['near'] else worst['load']}, {through} until {ref} trips: {hot.split(', ', 1)[1]}"))
        elif not x['surge']:
            asked.append(('', f'what does {ref} let through in a short at {plugs} until it trips (time to trip in its data sheet; [protect] {ref} = "8 A for 0.15 s")? Its value says too little for a typical figure'))
    return faults, asked


def gap_words(gaps, results, names, d, rise):
    """The questions about nets that the file lacks: (a line for each with a plug, one line for all others)"""
    thick, name = {s['layer']: s['t'] for s in d['stackup'] if s['kind'] == 'copper'}, lambda n: last(names.name(n))
    lines, rest = [], []
    for g in gaps:
        thin = min((p for r in results for p in r.get('places', ()) if p['kind'] == 'gap' and p['who'] == g['net']), key=lambda p: p['w'] * thick[p['layer']], default=None)
        by = ', '.join(g['parts'])
        if g['plugs']:
            carries = thin and sums.amps_2152(thin['w'] * thick[thin['layer']], rise)
            way, plugs = g['ways'][g['plugs'][0][1]], list(dict.fromkeys(r for r, _ in g['plugs']))
            way = [names.name(x) if i % 2 == 0 else x for i, x in enumerate((g['near'], ','.join(g['parts']), *way))]
            lines.append(('', f"{by} {'passes' if len(g['parts']) == 1 else 'pass'} the current of {name(g['near'])} on to {name(g['net'])}, which is in no path. It goes to {', '.join(plugs)}, where a cable can be shorted"
                          + (f"; the thinnest copper, {thin['w']:.2f} mm on {thin['layer']} at ({thin['at'][0]:.2f}, {thin['at'][1]:.2f}), carries {carries:.2g} A at +{rise:g} K" if thin else '')
                          + f". How many amps? A path with way = [..., {', '.join(json.dumps(x, ensure_ascii=False) for x in way)}] and loads = {{ {plugs[0]} = ... }}, or [skip] with the reason"))
        else:
            rest.append(f"{by} to {name(g['net'])} ({', '.join(g['chips'][:3])}{' ...' if len(g['chips']) > 3 else ''}" + (f"; {thin['w']:.2f} mm" if thin else '') + ')')
    return lines, [('', f"these pass current on to nets that are in no path: {'; '.join(rest)} (what it feeds; its thinnest copper). Each a path, or [skip] with the reason")] if rest else []


def merged(faults, limits_of):
    """The same place in several cases once, by its worst; lone vias of one path on one net together; the worst first, open copper before all"""
    out = []

    def same(f, g):
        if f.kind == g.kind == 'drop':
            return f.paths == g.paths
        if f.net != g.net or f.kind != g.kind and {f.kind, g.kind} != {'alone', 'via'}:
            return False
        return math.dist(f.at, g.at) < 1 if f.at and g.at else f.text == g.text
    for f in sorted(faults, key=lambda f: (-f.over, f.kind == 'alone')):
        if not any(same(f, g) for g in out):
            out.append(f)
    guards = [f for f in out if f.kind == 'alone' and f.case is None and f.text.startswith(GROUND)]
    if len(guards) > 1:
        text = f"{GROUND} hangs on one via: " + ', '.join(f'{f.paths[0][0]} ({f.at[0]:.2f}, {f.at[1]:.2f})' for f in guards) + ': at least 2, best 3, at the pad of each'
        out[out.index(guards[0])] = guards[0]._replace(text=text, paths=[(f"{len(guards)} protection diodes", 1.0), *((f.paths[0][0], 0.0) for f in guards)])
        out = [f for f in out if f not in guards[1:]]
    lone = {}
    for f in out:
        if f.kind == 'alone' and f.case is not None:
            lone.setdefault((f.net, f.case, f.paths[0][0]), []).append(f)
    for (*_, who), fs in lone.items():
        words = f"one via, and nothing beside it if it fails (over {limits_of[who]['alone']:g} A): " + '; '.join(f.text for f in fs) + f": 1 more beside {'it' if len(fs) == 1 else 'each'}"
        out[out.index(fs[0])] = fs[0]._replace(text=words, paths=fs[0].paths if len(fs) == 1 else [(who, 1.0)] + sorted({(n, 0.0) for f in fs for n, _ in f.paths if n != who}))
        out = [f for f in out if f not in fs[1:]]
    return out


def jobs_for(nets, asked):
    with open('/proc/meminfo') as f:
        free = next(int(l.split()[1]) * 1024 for l in f if l.startswith('MemAvailable'))
    return max(1, min(asked or len(os.sched_getaffinity(0)), nets, int(free * 0.7 / MEMORY)))


def check(d, power, out, only=(), long=False, jobs=None, temp=None, plating=None, seconds=SECONDS):
    """All of it. Returns a dict for `text`, `page` and power.json"""
    t0 = time.time()
    bound = powerfile.bind(power, d['pads'])
    names = supplies.Netlist(d)
    diodes = [dict(x, limits=power['limits']) for x in names.diodes(power['protect'])]
    broken = bound.broken + [(ref, f'no part {ref} on the board, which [protect] names') for ref in power['protect'] if ref not in names.of]
    bound.questions.extend((p.name, q) for p in power['paths'] for q in names.misread(p))
    gaps = names.gaps(bound, power)
    fuses = names.fuses(bound, power, gaps)
    gaps = [g for g in gaps if g['told'] and not only]
    hops = hops_of(bound, diodes)
    for net, hs in beyond(d, names, fuses, gaps, power['limits']).items():
        hops.setdefault(net, []).extend(hs)
    if only:
        known = {p.name for p in power['paths']} | {x['ref'] for x in diodes + fuses}
        if odd := [o for o in only if o not in known]:
            raise Problem(f"no path {', '.join(odd)} in the file; there are {', '.join(sorted(known))}")
        # the others still load the nets that these use
        hops = {n: [h for h in hs if h.kind == 'path' or h.who in only] for n, hs in hops.items() if any(h.who in only for h in hs)}
        bound = bound._replace(drawn=[b for b in bound.drawn if b.path.name in only], questions=[q for q in bound.questions if q[0] in only])
        broken = [b for b in broken if b[0] in only]
    looks = names.looks()
    strong = {x['ref'] for x in diodes if x['ref'] in power['protect'] or any(n in looks for n, *_ in x['lines'])}
    options = dict(strong=strong, plating=plating or 0.025, temp=25 if temp is None else temp, long=long, seconds=seconds)
    order = sorted(hops, key=lambda n: -drop.area(d, n))
    n = jobs_for(len(order), jobs) if order else 0
    if order:
        print(f"{len(order)} nets, {n} at a time; the largest, {last(order[0])}, sets the time", file=sys.stderr, flush=True)
    results = []
    with ProcessPoolExecutor(max(1, n), mp_context=get_context('fork')) as pool:
        for f in as_completed([pool.submit(net_job, (d, net, hops[net], bound.cases, options, out)) for net in order]):
            results.append(f.result())
            if results[-1]['seconds'] > 5:
                print(f"  {last(results[-1]['net'])}: {results[-1]['seconds']:.0f} s", file=sys.stderr, flush=True)
    limits_of = {p.name: p.limits for p in power['paths']} | {x['ref']: x['limits'] for x in diodes} | {x['ref']: power['limits'] for x in fuses}
    dropped, best = verdicts(bound, results, limits_of)
    fuses = [x for x in fuses if not only or x['ref'] in only]
    shorted, asked = shorts(fuses, results, power['limits']['pulse'])
    faults = merged([f for r in results for f in r.get('faults', ())] + dropped + shorted, limits_of)
    if only:
        faults = [f for f in faults if any(n in only for n, _ in f.paths)]
    bad = {n for f in faults for n, _ in f.paths}
    for r in results:                                      # pictures of what fails only
        for png, (what, case, who) in r.get('pictures', {}).items():
            if not any((f.kind == 'drop') == (what == 'drop') and f.case == case and f.net == r['net'] and {n for n, _ in f.paths} & set(who) for f in faults):
                os.remove(png)
    missing, stale = names.missing(bound, power) if not only else ([], [])
    lacking = gap_words(gaps, results, names, d, power['limits']['rise'])
    missing = [(n, why) for n, why in missing if n not in {names.name(x) for g in gaps for x in g['ways']}]
    bound.questions[:] = asked + lacking[0] + bound.questions + lacking[1]
    broken += [('[skip]', f'{s} is no net any more') for s in stale]
    unsolved = {r['net']: r['problem'] for r in results if 'problem' in r}
    lost = {w for w, _ in bound.broken}
    states = {p.name: 'broken' if p.name in lost else 'unclear' for p in power['paths'] if not only or p.name in only}
    for b in bound.drawn:
        nets = {n for _, _, hs in b.loads for n, *_ in hs}
        states[b.path.name] = 'fails' if b.path.name in bad else 'unsolved' if nets & set(unsolved) else 'open' if b.open or powerfile.drop_limit(b) is None else 'holds'
    guarded = {x['ref']: 'fails' if x['ref'] in bad else 'unclear' if x['why'] else 'unsolved' if {n for n, *_ in x['lines']} & set(unsolved) or x['ground'][0] in unsolved else 'holds'
               for x in diodes if not only or x['ref'] in only}
    return dict(board=d['board'], paths=states, cases=[c for c in bound.cases if c], diodes=guarded, fuses=fuses,
                gaps=[dict(net=g['net'], by=g['parts'], of=g['near'], plugs=[r for r, _ in g['plugs']], chips=g['chips']) for g in gaps], faults=faults, broken=broken, questions=bound.questions, missing=missing, unsolved=unsolved,
                best=best, results=sorted(results, key=lambda r: -r['seconds']), power=power, bound=bound, why={x['ref']: x['why'] for x in diodes if x['why']}
                | {r: 'no plug behind it on a way from a supply' for r in power['protect'] if supplies.FUSE.match(r) and r in names.of and r not in {x['ref'] for x in fuses} and not only},
                assumed=bound.assumed, options=options, given=dict(temp=temp, plating=plating), seconds=time.time() - t0, jobs=n,
                pictures=sorted(p for r in results for p in r.get('pictures', {}) if os.path.exists(p)))


# ---- words

def said(f):
    """'motor (drive), GND: ...'"""
    names = f.paths[0][0] + ''.join(f', {n}' + (f' {p * 100:.0f} %' if p else '') for n, p in f.paths[1:4] if not f.paths[0][0].endswith(' diodes'))
    return f"{names}{f' (case {f.case})' if f.case else ''}, {last(f.net)}: {f.text}"


def groups(questions):
    """[(path, question)] with those of one kind in one line: the amps of a path, the volts of all"""
    out, amps, volts = [], {}, []
    for path, q in questions:
        if m := re.fullmatch('how many amps does (.+) draw, all the time\\?', q):
            if path not in amps:
                out.append((path, amps.setdefault(path, [])))
            amps[path].append(m[1])
        elif m := re.match(r'how many volts has (.+?)\?', q):
            volts.append(m[1])
        else:
            out.append((path, q))
    out = [(p, q if isinstance(q, str) else f"how many amps {'does' if len(q) == 1 else 'do'} {', '.join(q)} draw, all the time and at the peak?") for p, q in out]
    return out + ([('', f"how many volts {'has' if len(volts) == 1 else 'have'} {', '.join(dict.fromkeys(volts))}? Until then the drop there is told, not judged (volts = 12)")] if volts else [])


def text(a, path, folder, everything=False):
    p, g = a['paths'], a['diodes']
    count = lambda s, of: sum(v == s for v in of.values())
    total = f"{len(p)} path{'s' * (len(p) != 1)}" + (f", {len(a['cases'])} cases" if a['cases'] else '') + (f", {len(g)} protection diodes" if g else '') + (f", {len(a['fuses'])} fuse{'s' * (len(a['fuses']) != 1)} before a plug" if a['fuses'] else '')
    states = {**p, **g, **{x['ref']: 'unsolved' if x['state'] == 'not laid' else x['state'] for x in a['fuses']}}
    out = [f"kp power: {a['board']}, {os.path.basename(path)}: {total}: " + ', '.join(f"{n} {w}" for s, w in (('fails', 'FAIL'), ('unsolved', 'not solved'), ('unclear', 'not clear yet'), ('open', 'open'), ('holds', 'hold'))
                                                                                     if (n := count(s, states)) or s in ('fails', 'holds'))
           + (f", {len(a['broken'])} BROKEN" if a['broken'] else '') + f" ({len(a['results'])} nets, {a['seconds']:.0f} s)"]
    n = None if everything else 12
    out += [f'FAIL {said(f)}' for f in a['faults'][:n]]
    if n and len(a['faults']) > n:
        out.append(f"  and {len(a['faults']) - n} more places that fail (--all, or power.md)")
    out += [f'BROKEN {who}: {why}' for who, why in a['broken']]
    out += [f'NOT SOLVED {last(net)}: {why}' for net, why in a['unsolved'].items()]
    asked = groups(a['questions'])
    out += [f"QUESTION for the person: {who + ': ' if who else ''}{q}" for who, q in asked[:n]] + ([f'  and {len(asked) - n} more questions (--all)'] if n and len(asked) > n else [])
    if a['missing']:
        out.append('QUESTION for the person: these look like supplies and are not in the file: ' + '; '.join(f"{net} ({', '.join(why)})" for net, why in a['missing'][:n])
                   + (f"; and {len(a['missing']) - n} more" if n and len(a['missing']) > n else '') + '. Each a line, or [skip] with the reason')

    def margin(who):
        worst = max(((v / may if may else 0, v, may, case) for (w, case), (v, _, may, *_) in a['best'].items() if w == who), default=None)
        if not worst:
            return who
        limit = next(b.path.limits['drop'] for b in a['bound'].drawn if b.path.name == who)
        words = f'{worst[1] * 1000:.0f} of {worst[2] * 1000:.0f} mV, {limit}' if worst[2] else f'{worst[1] * 1000:.0f} mV'
        return f"{who} ({words}{f', worst in case {worst[3]}' if worst[3] and len(a['cases']) > 1 else ''})"
    for state, word in (('holds', 'Holds'), ('open', 'Open, holds with the amps known so far')):
        if names := [x for x, s in p.items() if s == state]:
            out.append(f"{word}; the drop there and back: {'; '.join(margin(x) for x in names)}")
    one = {who: h['lone'] for r in a['results'] for (who, way), h in r.get('hangs', {}).items() if way == 'back' and h['lone'] and g.get(who) == 'holds'}
    if one:
        out.append('Protection diodes of signals whose ground hangs on one via (enough if it is right at the pad, two are better): ' + '; '.join(f'{x} ({at[0]:.2f}, {at[1]:.2f})' for x, at in one.items()))
    if held := [x for x, s in g.items() if s == 'holds' and x not in one]:
        out.append(f"Protection diodes with more than one via or no need of one on their way to ground: {', '.join(held)}")
    if held := [x for x in a['fuses'] if x['state'] == 'holds']:
        out.append('Copper that stands a short at the plug until the fuse trips: ' + '; '.join(f"{x['ref']} ({x['through']}{', typical of ' + x['typical'] if x['typical'] else ''})" for x in held))
    if left := [x for x in a['fuses'] if x['state'] in ('not laid', 'unsolved')]:
        out.append('A short behind a fuse not checked: ' + '; '.join(f"{x['ref']} ({x['state']})" for x in left))
    if a['why']:
        out.append('Protection not checked: ' + '; '.join(f'{ref} ({why})' for ref, why in a['why'].items()))
    known = a['power']
    words = {'drop': lambda v: f'drop {v} there and back', 'rise': lambda v: f'+{v:g} K all the time', 'pulse': lambda v: f'+{v:g} K in a peak', 'alone': lambda v: f'{v:g} A through a via with nothing beside it'}
    assumed = [words[k](known['limits'][k]) for k in known['assumed']]
    assumed += [f'copper at 25 °C'] * (a['given']['temp'] is None) + ['via plating 25 µm'] * (a['given']['plating'] is None)
    assumed += ['the peaks of one case at the same time', 'only copper counts, not the parts on the way'] + list(dict.fromkeys(a['assumed']))
    if odd := sum(r.get('odd', 0) for r in a['results']):
        assumed.append(f'{odd} vias whose drill KiCad gives as nothing drilled {drop.DRILL:g} mm')
    out.append('ASSUMED (nobody said): ' + '; '.join(assumed))
    out.append(f"Folder: {folder}: power.md, power.json" + (f", {len(a['pictures'])} picture{'s' * (len(a['pictures']) != 1)} of what fails" if a['pictures'] else ''))
    return '\n'.join(out)


def written(a, path, folder):
    """power.md and power.json"""
    row = lambda *cells: '| ' + ' | '.join(str(c) for c in cells) + ' |'
    full = text(a, path, folder, True).splitlines()
    out = [f"# {full[0]}", '', *(f'- {l.strip()}' for l in full[1:-1]), '', '## Drops, there and back', '', row('Path', 'case', 'load', 'mV', '±', 'limit, mV'), row('---', '---', '---', '--:', '--:', '--:')]
    out += [row(who, case or '', load, f'{v * 1000:.1f}', f'{err * 1000:.1f}', f'{may * 1000:.0f}' if may else '?') for (who, case), (v, err, may, load, _) in a['best'].items()]
    out += ['', '## Nets', '', row('Net', 'cells, mm', 's', ''), row('---', '--:', '--:', '---')]
    out += [row(last(r['net']), f"{r.get('cell', 0):.3f}", f"{r['seconds']:.0f}", r.get('problem') or r.get('note') or '') for r in a['results']]
    hangs = [(*k, h) for r in a['results'] for k, h in r.get('hangs', {}).items()]
    if hangs:
        out += ['', '## Protection diodes', '', 'Vias: those that carry a tenth of the current or more between the diode and the plug.', '', row('Diode', 'way', 'net', 'vias', 'mΩ', 'hangs on'), row('---', '---', '---', '--:', '--:', '---')]
        out += [row(who, 'to ground' if load == 'back' else f'to {load}', last(h['net']), h['vias'], f"{h['mohm']:.1f}", f"({h['lone'][0]:.2f}, {h['lone'][1]:.2f})" if h['lone'] else '') for who, load, h in hangs]
    for png in a['pictures']:
        out += ['', f'![{os.path.basename(png)[:-4]}]({os.path.basename(png)})']
    with open(os.path.join(folder, 'power.md'), 'w') as f:
        f.write('\n'.join(out) + '\n')
    limit = {p.name: p.limits for p in a['power']['paths']}
    data = dict(board=a['board'], file=path, paths={n: dict(state=s, limits=limit[n]) for n, s in a['paths'].items()}, diodes=a['diodes'],
                fuses={x['ref']: dict(state=x['state'], through=x['through'], typical=x['typical'], plugs=[p for p, _ in x['plugs']]) for x in a['fuses']}, gaps=a['gaps'],
                faults=[dict(kind=f.kind, net=f.net, case=f.case or None, paths=[dict(path=n, part=round(float(x), 3)) for n, x in f.paths], over=None if math.isinf(f.over) else round(float(f.over), 3),
                             at=f.at and [float(x) for x in f.at], text=f.text) for f in a['faults']],
                broken=[dict(who=w, why=y) for w, y in a['broken']], questions=[dict(path=w, question=q) for w, q in a['questions']], missing=[dict(net=n, why=w) for n, w in a['missing']],
                drops=[dict(path=w, case=c or None, load=load, mV=v * 1000, error_mV=err * 1000, limit_mV=may and may * 1000, nets={n: x * 1000 for n, x in nets.items()}) for (w, c), (v, err, may, load, nets) in a['best'].items()],
                protection=[dict(diode=w, way=l, **h) for w, l, h in hangs], nets=[dict(net=r['net'], cell_mm=r.get('cell'), seconds=round(r['seconds'], 1), problem=r.get('problem'), note=r.get('note')) for r in a['results']],
                seconds=round(a['seconds'], 1))
    with open(os.path.join(folder, 'power.json'), 'w') as f:
        json.dump(data, f, indent=1, ensure_ascii=False, default=lambda x: x.item())      # numpy's numbers
