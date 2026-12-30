"""Do the tracks have the impedance they should, and where not: along every track of the chosen nets a cut every `step` mm, each
distinct cross-section solved by field2d; and the checks that need no field: a plane under the whole route, a return via where a
route changes layers, widths and gaps as the rules ask, crosstalk from the nearest neighbour beside and above or below."""
import fnmatch
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from multiprocessing import Pool

import numpy as np

from . import field2d as f2
from .board import Board, pieces

STEP = 0.5        # mm between cuts
# Rise times by interface, if the person gave none: the fastest edges these usually have (assumed, and said so). First match
# on the net's or class's name wins.
RISE = [(r'PCIE|PCI_E', 50, 'PCIe'), (r'USB.*(SS|TX|RX)|SSTX|SSRX', 50, 'USB 3'), (r'SFP|SGMII|XAUI|MGT|GT[XYH]', 30, 'multi-gigabit serial'),
        (r'HDMI|TMDS|DVI', 100, 'HDMI'), (r'DPHY|DSI|CSI|MIPI', 150, 'MIPI D-PHY'), (r'DDR', 100, 'DDR'),
        (r'RGMII|RX_?D\d|TX_?D\d|RX_?CTL|TX_?CTL|RXC|TXC|GTX_?CLK', 500, 'RGMII'),
        (r'USB|(^|[^A-Z])D[PN+-]$', 500, 'USB 2.0 high speed'), (r'ETH|MDI|TRD', 1000, 'Ethernet (1000BASE-T line side)'),
        (r'PDM|MIC', 3000, 'PDM microphone')]
SUPPLY = r'^(GND|AGND|DGND|PGND|VSS|VDD|VCC|VBUS|VBAT|VIN|VSYS|\+|-)'   # names of supplies, with the other rules in supplies()
REACH = 1.0       # mm: a return via farther than this from a layer change is named (a rule of thumb: assumed)
NEXT_LIMIT = 0.05  # backward crosstalk named above this (assumed)


class Problem(Exception):
    pass


ODD = {}  # pairs named as KiCad doesn't know them, USB_DP and USB_DM, CAN_H and CAN_L: {net: (partner, is the positive one)}, as `targets` finds them on the board


def odd_pairs(nets):
    """Only where both are there, and _H, _L only of a CAN: gates have such names, too"""
    out = {}
    for n in nets:
        m = re.match(r'(.*D)P$', n) if n[:-1] + 'N' not in nets else None
        other = m[1] + 'M' if m else n[:-1] + 'L' if re.search(r'CAN[^/]*H$', n) else None
        if other in nets:
            out |= {n: (other, True), other: (n, False)}
    return out


def pair_of(name):
    """(partner, is the positive one) by KiCad's naming of differential pairs, or None"""
    if name in ODD:
        return ODD[name]
    m = re.match(r'(.*?)(_P|_N|P|N|\+|-)$', name)
    if not m:
        return None
    other = {'_P': '_N', '_N': '_P', 'P': 'N', 'N': 'P', '+': '-', '-': '+'}[m.group(2)]
    return m.group(1) + other, m.group(2) in ('_P', 'P', '+')


def short(net):
    return net.split('/')[-1].replace('{slash}', '/')


def targets(d, wanted, nets_pattern):
    """({net: (ohms or None, 'd'|'s', where it comes from, given)}, notes) for the nets to check. Given by the person (`wanted`:
    whole-name glob of class or net = ohms with d or s), else a tuning profile of the net's class, else a number in the class's
    name (to confirm): 90ohm, or for a pair a usual value alone, as USB_90. notes: skipped (class: nets of a differential target
    that are no pair), unmatched (targets and net patterns that match nothing), left (routed pairs not checked), se_pairs (nets of a pair given a single-ended target)."""
    routed = {t['net'] for t in d['tracks']}
    ODD.clear()
    ODD.update(odd_pairs(routed))
    profiles = {p['profile_name']: p for p in d['profiles']}
    paired = lambda net: (p := pair_of(net)) and p[0] in routed
    pairs_in = {d['nets'][n]['class'] for n in routed if n in d['nets'] and paired(n)}
    # as the board has it (/CLKIN{slash}EXTAL), as KiCad prints it (/CLKIN/EXTAL), and the last part (CLKIN/EXTAL)
    spell = lambda n: [n, n.replace('{slash}', '/'), short(n)]
    names_of = lambda net: spell(net) + (spell(pair_of(net)[0]) if paired(net) else [])
    hit = Counter()
    out, notes = {}, {'skipped': defaultdict(list), 'unmatched': [], 'left': [], 'se_pairs': set()}
    for net in sorted(routed):
        info = d['nets'].get(net)
        if not info:
            continue
        cls = info['class']
        mode = 'd' if paired(net) else 's'
        found = None
        for spec in wanted:
            pat, v = spec.rsplit('=', 1)
            if any(fnmatch.fnmatch(x, pat) for x in [cls, *cls.split('+'), *names_of(net)]):
                hit[spec] += 1
                found = (float(v.rstrip('ds')), v[-1] if v[-1] in 'ds' else mode, f'given: {spec}', True)
        if not found and (p := profiles.get(info['profile'] or '')):
            found = (p['target_impedance'], 'd' if p['type'] == 1 else 's', f"tuning profile '{p['profile_name']}' of class {cls}", True)
        if not found and (m := re.search(r'(\d+(?:\.\d+)?)\s*(?:ohms?|r)(?![a-z])', cls, re.I)):
            found = (float(m.group(1)), 'd' if cls in pairs_in or 'diff' in cls.lower() else 's', f'the name of class {cls}', False)
        if not found and mode == 'd' and (m := re.search(r'(?<![\d.])(80|85|90|95|100|110|120)(?![\d.]|\s*[a-z])', cls, re.I)):   # USB_90
            found = (float(m.group(1)), 'd', f'the name of class {cls}', False)
        if found and found[1] == 'd' and mode == 's':      # a differential target for a net that is no pair
            notes['skipped'][cls].append(net)
            found = None
        if found and found[1] == 's' and mode == 'd':      # single-ended asked of a pair: that, and its differential impedance
            notes['se_pairs'].add(net)
        if nets_pattern:
            matched = [p for p in nets_pattern if any(fnmatch.fnmatch(x, p) for x in names_of(net))]
            hit.update(matched)
            found = (found or (None, mode, 'no target', True)) if matched else None
        if found:
            out[net] = found
    notes['unmatched'] = [x for x in list(wanted) + list(nets_pattern) if not hit[x]]
    notes['left'] = sorted(f"{short(n)} / {short(pair_of(n)[0])} (class {d['nets'][n]['class']})" for n in routed
                           if n in d['nets'] and paired(n) and pair_of(n)[1] and n not in out)
    return out, notes


def rise_of(net, cls, given):
    """(ps, where it comes from, given) or None"""
    if given:
        return given * 1000, 'given', True
    for pat, ps, what in RISE:
        if re.search(pat, short(net), re.I) or re.search(pat, cls, re.I):
            return ps, f'{what}, assumed', False
    return None


def supplies(d):
    """Nets that are no aggressors (AC ground, as all copper but the conductors): those with a zone, with a power pin of a
    symbol, or named as supplies are (GND, VCC..., +3V3, ...)"""
    out = {z['net'] for z in d['zones']} | {p['net'] for p in d['pads'] if p.get('power')}
    return out | {n for n in d['nets'] if re.match(SUPPLY, short(n), re.I)}


def key(sec, kinds):
    """Sections that differ by less than this are one: driven copper to 0.1 µm, other copper by its distance from the track:
    5 µm within 0.3 mm, 25 µm within 1 mm, 0.1 mm beyond"""
    unit = lambda b: 0.005 if min(abs(b[0]), abs(b[1])) < 0.3 else 0.025 if min(abs(b[0]), abs(b[1])) < 1 else 0.1
    q = lambda b, u: tuple(round(v / u) * u for v in b[:2]) + tuple(round(v, 5) for v in b[2:])
    return (kinds, tuple(q(b, 1e-4) for b in sec.conductors), tuple(sorted(q(b, unit(b)) for b in sec.grounds)),
            round(sec.height, 5), tuple(sorted(q(b, unit(b)) for b in sec.dielectrics)))


def solve(item):
    """Matrices of a section on grids d and d/2, or the d/4 one alone (refine: True), or on grids of a given d (a number)"""
    sec, refine = item
    if refine is not True and refine is not False:
        return f2.levels(sec, 2, refine)
    d = f2.grid(sec)
    return [f2.matrices(sec, d / 4, 4 * d)] if refine else f2.levels(sec, 2, d)


def results(mats, kind):
    """Value of Z, the (Kb, Kf) of each neighbour (the last kind[1] conductors), delay in ps/mm, and for a line of a pair checked
    single-ended the pair's differential impedance, from one matrix pair per grid"""
    z = f2.value([f2.z_diff(c, c0) if kind[0] == 'pair' else f2.z_single(c, c0) for c, c0 in mats])
    c, c0 = mats[-1]
    delay = np.sqrt(f2.eeff_odd(c, c0) if kind[0] == 'pair' else f2.eeff_single(c, c0)) / f2.C0 * 1e9     # ps/mm
    xt = []
    for k in range(kind[1], 0, -1):
        v = [0, 1] if kind[0] == 'pair' else [0]
        per = [f2.crosstalk(c, c0, v, len(c) - k) for c, c0 in mats]
        xt.append((f2.value([p[0] for p in per]), f2.value([p[1] for p in per])))
    zd = f2.value([f2.z_diff(c, c0) for c, c0 in mats]) if kind[0] == 'se' else None
    return z, xt, delay, zd


LONG = 120   # s: a check that would take longer asks first (`long`)


def check(d, wanted=(), nets=(), tol=10.0, jobs=None, rise=None, long=False):
    t0 = time.time()
    tg, notes = targets(d, wanted, nets)
    if notes['unmatched']:
        raise Problem('; '.join(f'--target {x} matches no net class and no net' if '=' in x else f'no net matches {x}'
                                for x in notes['unmatched']) + ' (whole names; * and ? as wildcards)')
    B = Board(d)
    quiet = supplies(d)
    vias = defaultdict(list)
    for v in d['vias']:
        vias[v['net']].append((np.array(v['at']), (v['d'] or 0.6) / 2 + 0.6))     # a via's field and its antipads: 3D
    widest = defaultdict(float)                       # of each net's tracks on each layer: a partner's width is its own
    for t in d['tracks']:
        widest[t['net'], t['layer']] = max(widest[t['net'], t['layer']], t['w'])
    samples, todo, where = [], {}, {}
    places = []                                       # where to cut, net by net
    for net, (z0, mode, source, given) in tg.items():
        partner = None
        if mode == 'd':
            partner, positive = pair_of(net)
            if not positive:
                continue                       # a pair goes along its positive net
        elif net in notes['se_pairs']:
            partner = pair_of(net)[0]          # single-ended asked: each line, its partner beside it at 0 V
        drive = [net] + ([partner] if partner else [])
        for t in d['tracks']:
            if t['net'] != net:
                continue
            for A, Bp in pieces(t):
                L = np.linalg.norm(Bp - A)
                if L < 1e-6:
                    continue
                run = len(places)                # the cuts of one straight piece share this
                u = (Bp - A) / L
                n = np.array([-u[1], u[0]])
                for x in np.arange(min(STEP / 2, L / 2), L, STEP):
                    c = A + x * u
                    if any(np.linalg.norm(c - q) < r for q, r in vias[net] + vias.get(partner, [])):
                        continue               # in a via's antipad: no line
                    places.append((net, z0, mode, partner, drive, t, L, u, run, c, n))
    jobs = jobs or len(os.sched_getaffinity(0))
    global BOARD
    BOARD = B                                         # for the pools' processes (forked)
    windows, told = [], False
    with Pool(jobs) as pool:
        for w in pool.imap(_window, [(c, n, t['layer'], drive) for _, _, _, _, drive, t, _, _, _, c, n in places], chunksize=4):
            windows.append(w)
            first = time.time() if len(windows) == 1 else first    # the processes are at work from here on
            spent = time.time() - first
            if not told and spent > 3 and len(windows) > 8 * jobs:      # how long the cuts take, early
                est = spent * (len(places) - len(windows)) / len(windows)
                print(f'cutting {len(places)} places: about {est:.0f} s more, then the solving', file=sys.stderr, flush=True)
                told = True
                if est > LONG and not long:
                    raise Problem(f'this would take more than {(est + 59) // 60:.0f} minutes ({len(places)} cuts of {len(tg)} nets); '
                                  'name fewer nets or a class (--target CLASS=Zd), or pass --long')
    for (net, z0, mode, partner, drive, t, L, u, run, c, n), (cut, planes, sec, got, half, air) in zip(places, windows):
        s = {'net': net, 'pair': partner if mode == 'd' else None, 'layer': t['layer'], 'at': c.tolist(), 'dir': u.tolist(), 'w': t['w'],
             'len': min(STEP, L), 'refs': B.refs(planes, t['layer']), 'target': z0, 'mode': mode,
             'rise': rise_of(net, d['nets'][net]['class'], rise), 'run': run}
        samples.append(s)
        # the nearest neighbour of another net on this layer, a track (not a plane's copper), within reach
        mine = [r for r in cut[t['layer']] if r[2] in drive and r[0] <= 0 <= r[1]]
        if not mine or not 0.85 * t['w'] < mine[0][1] - mine[0][0] < 1.15 * t['w']:
            s['kind'] = 'bend'     # the cut runs along a track or over a pad: no line here
            continue
        s['window'] = (half, air)
        span = (min(b[0] for b in sec.conductors), max(b[1] for b in sec.conductors))
        h = min((b[2] for b in sec.conductors), default=1) or 0.1
        reach = max(0.25, 5 * min(h, sec.height - sec.conductors[0][3]))
        near = [(min(abs(r[0] - span[1]), abs(span[0] - r[1])), r) for r in cut[t['layer']]
                if r[2] and r[2] not in drive and r[2] not in quiet and r[1] - r[0] < 1.0
                and (r[0] >= span[1] or r[1] <= span[0])]
        near = [x for x in near if x[0] <= reach]
        if got[:2] == [0, 1] and sec.conductors[1][1] - sec.conductors[1][0] > 1.15 * widest[partner, t['layer']]:
            s['kind'] = 'bend'     # the cut runs along the partner
            continue
        if got[:2] == [0, 1]:
            s['kind'] = 'pair' if mode == 'd' else 'se'
            a, b = sorted(sec.conductors[:2])
            s['gap'] = b[0] - a[1]
        else:
            s['kind'] = 'single'
            sec.conductors = sec.conductors[:1]
        if s['refs'] == [None, None]:
            s['kind'] = 'noplane'
            continue
        # and the nearest one on another layer with no plane between: a track that runs along (not one that crosses)
        over = []
        for l in B.order:
            if l == t['layer']:
                continue
            (y, th), (yl, tl) = B.layer_y[t['layer']], B.layer_y[l]
            away, plane = (y - yl - tl, sec.planes[0]) if yl < y else (yl - y - th, sec.planes[1])
            if away > reach or plane is not None and away > plane - 1e-6:
                continue
            for r in cut[l]:
                aside = max(0.0, r[0] - span[1], span[0] - r[1])
                if r[2] and r[2] not in drive and r[2] not in quiet and aside <= reach and r[1] - r[0] <= 1.15 * widest[r[2], l]:
                    over.append((math.hypot(aside, away), aside, away, l, r))
        beside = [min(near)[1]] if near else []
        aggressors = [(t['layer'], r) for r in beside]
        if near:
            s['aggressor'], s['spacing'] = beside[0][2], min(near)[0]
        if over:
            _, aside, away, l, r = min(over)
            s['broad'] = (r[2], l, away, aside, B.layer_y[l][0] > B.layer_y[t['layer']][0])
            aggressors.append((l, r))
        ylo = B.layer_y[t['layer']][0] - sec.conductors[0][2]          # the section's floor
        for l, r in aggressors:
            yl, tl = B.layer_y[l]
            box = (r[0], r[1], yl - ylo, yl + tl - ylo)
            sec.grounds = [g for g in sec.grounds if not all(abs(p - q) < 1e-9 for p, q in zip(g, box))]
            sec.conductors.append(box)
        s['key'] = k = key(sec, (s['kind'], len(aggressors), bool(near)))
        todo.setdefault(k, sec)
        where.setdefault(k, (c, n, t['layer'], drive + ([s['aggressor']] if near else []), half, air))
        s['cut'] = (c, n, t['layer'], drive + ([s['aggressor']] if near else []))
    t_cut = time.time() - t0
    print(f'{len(samples)} cuts in {t_cut:.0f} s; solving {len(todo)} cross-sections on {jobs} processes', file=sys.stderr, flush=True)
    with Pool(jobs) as pool:
        # a sample spread over all sections (they come net by net) first: each process one at a time, so the time of the
        # sample is that of one section each, and the rest take len / len(sample) times as long
        keys = list(todo)
        pick = set(np.linspace(0, len(keys) - 1, min(len(keys), 2 * jobs)).astype(int))
        keys = [keys[i] for i in sorted(pick)] + [k for i, k in enumerate(keys) if i not in pick]
        t1 = time.time()
        head = pool.map(solve, [(todo[k], False) for k in keys[:len(pick)]], chunksize=1)
        est = (time.time() - t1) * (len(keys) - len(pick)) / max(1, len(pick)) * 1.2
        if len(keys) > len(pick):
            print(f'about {est:.0f} s more', file=sys.stderr, flush=True)
        if est > LONG and not long:
            raise Problem(f'this would take about {(est + 59) // 60:.0f} minutes ({len(keys)} cross-sections of {len(tg)} nets); name '
                          'fewer nets or a class (--target CLASS=Zd), or pass --long')
        mats = dict(zip(keys, head + pool.map(solve, [(todo[k], False) for k in keys[len(pick):]], chunksize=1)))
        print(f'solved in {time.time() - t1:.0f} s', file=sys.stderr, flush=True)
        first = {k: results(m, k[0])[:2] for k, m in mats.items()}
        # refine on a third grid: the most common section of each net and layer, and those whose error could put them over
        # the limit or back within it
        common = Counter((s['net'], s['layer'], s['key']) for s in samples if 'key' in s)
        top = {}
        for (net, layer, k), m in common.most_common():
            top.setdefault((net, layer), k)
        wanted_of = defaultdict(set)
        for s in samples:
            if 'key' in s and s['target']:
                wanted_of[s['key']].add(s['target'])
        doubt = {k for k, (z, _) in first.items() if any(abs(abs(z.v - w) - tol / 100 * w) < z.err for w in wanted_of[k])}
        more = sorted(set(top.values()) | doubt, key=lambda k: list(todo).index(k))
        # what the walls and lid still take: the most common section of each net and layer again, in twice the window
        wide = {}
        for k in set(top.values()):
            c, n, layer, drv, half, air = where[k]
            cut, planes = B.cut(c, n, 2 * half)
            sec2, _ = B.section(cut, planes, layer, drv, 2 * half, 2 * air)
            wide[k] = (sec2, f2.grid(todo[k]))
        jobs_list = [(todo[k], True) for k in more] + [(sec2, dd) for sec2, dd in wide.values()]
        t2 = time.time()
        out = pool.map(solve, jobs_list, chunksize=1)
        print(f'{len(more)} on a finer grid, {len(wide)} in a wider window: {time.time() - t2:.0f} s', file=sys.stderr, flush=True)
        for k, m in zip(more, out[:len(more)]):
            mats[k] = mats[k] + m
        zof = lambda m, pair: f2.value([f2.z_diff(c, c0) if pair else f2.z_single(c, c0) for c, c0 in m]).v
        # the fringe field falls off slowly: what the window leaves out goes as 1 / its size, so twice the window's change
        walls = {k: 2 * abs(zof(m, k[0][0] == 'pair') - first[k][0].v) / first[k][0].v for k, m in zip(wide, out[len(more):])}
        got = {k: results(m, k[0]) for k, m in mats.items()}
        edge = {(net, layer): walls[k] for (net, layer), k in top.items()}
        for s in samples:
            if 'key' in s:
                z, xt, s['delay'], s['zdiff'] = got[s['key']]
                s['xt'] = xt[0] if 'aggressor' in s else None
                s['xt_broad'] = xt[-1] if 'broad' in s else None
                s['walls'] = edge[s['net'], s['layer']] * z.v          # added to the grid's error: the window's share
                s['z'] = f2.Value(z.v, z.err + s['walls'], z.p)
        # a cut whose neighbours 0.5 mm along the same piece differ from it (a bend, a pad, a plane's edge or a pour coming
        # near) lies where the copper changes along the track: 2D is off there by up to that change; half the larger one is added
        along = defaultdict(list)
        for s in samples:
            if s.get('z'):
                along[s['run']].append(s)
        for ss in along.values():
            for a, b in zip(ss, ss[1:]):
                if np.linalg.norm(np.array(a['at']) - np.array(b['at'])) < 1.5 * STEP:
                    jump = abs(a['z'].v - b['z'].v) / 2
                    for s in (a, b):
                        s['z'] = f2.Value(s['z'].v, s['z'].err + max(0.0, jump - s.get('jump', 0.0)), s['z'].p)
                        s['jump'] = max(s.get('jump', 0.0), jump)
        t_solve = time.time() - t0 - t_cut
        t3 = time.time()
        mend = widths(pool, d, samples, todo, tol)
        print(f'mends in {time.time() - t3:.0f} s', file=sys.stderr, flush=True)
    return {'targets': tg, 'skipped': notes['skipped'], 'notes': notes, 'samples': samples, 'board': B, 'sections': len(todo), 'refined': len(more), 'mend': mend,
            'returns': returns(d, samples, B), 'crossings': crossings(d, B, samples), 'times': (t_cut, t_solve, time.time() - t0 - t_cut - t_solve), 'rise': rise}


W_MIN, W_MAX = 0.075, 3.0   # mm: the widths a mend may propose


def z_with(sec, pair, w, n=2):
    """Z of the section with its track (both tracks of a pair, the gap kept) w wide"""
    cs = [list(b) for b in sec.conductors]
    order = sorted(range(2 if pair else 1), key=lambda i: cs[i][0])
    if pair:
        cs[order[0]][0], cs[order[1]][1] = cs[order[0]][1] - w, cs[order[1]][0] + w
    else:
        m = (cs[0][0] + cs[0][1]) / 2
        cs[0][0], cs[0][1] = m - w / 2, m + w / 2
    s2 = f2.Section(sec.width, sec.height, sec.dielectrics, [tuple(c) for c in cs], sec.grounds)
    return f2.value([f2.z_diff(c, c0) if pair else f2.z_single(c, c0) for c, c0 in f2.levels(s2, n, f2.grid(sec))])


def mend(remake, pair, w0, z0, target):
    """The width that gives `target` (the gap of a pair and all else kept), or why there is none: {'w', 'z' (checked on three
    grids), 'err'} or {'reason', 'w', 'z' at the widest or narrowest that fits}. remake(w): the section cut anew with a window
    for tracks that wide"""
    sec = remake(W_MAX)                               # what copper lies beside, as far as the widest would reach
    y0, y1 = sec.conductors[0][2:4]
    xs = sorted(sec.conductors[:2] if pair else sec.conductors[:1])
    other = [g for g in sec.grounds + sec.conductors[2:] if abs(g[2] - y0) < 1e-9 and abs(g[3] - y1) < 1e-9]
    left = max([g[1] for g in other if g[1] <= xs[0][0] + 1e-9], default=-np.inf)
    right = min([g[0] for g in other if g[0] >= xs[-1][1] - 1e-9], default=np.inf)
    clear = 0.1                                       # mm kept from the copper beside
    room = min(xs[0][0] - left, right - xs[-1][1]) - clear if pair else 2 * min(xs[0][0] - left, right - xs[0][1]) - 2 * clear
    z_at = lambda w, n=2: z_with(remake(w), pair, w, n)
    wider = z0 > target
    if wider:
        bound, why = min(W_MAX, w0 + room), f'{max(0.0, room):.2f} mm of room to the copper beside'
        if room <= 0.005:
            return {'reason': f'no room to widen: copper of another net {clear + room:.2f} mm beside', 'w': w0, 'z': z0}
        if bound == W_MAX:
            why = f'{W_MAX:g} mm, the widest proposed'
    else:
        bound, why = W_MIN, f'{W_MIN:g} mm, the narrowest proposed'
    zb = z_at(bound).v
    if (zb > target) == wider:
        return {'reason': f'at {bound:.3f} mm ({why}) it would still be {zb:.0f} Ω', 'w': bound, 'z': zb}
    a, za, b, zb2 = w0, z0, bound, zb                   # Z falls with width: bracket, regula falsi (Illinois)
    for _ in range(8):
        w = a + (target - za) * (b - a) / (zb2 - za)
        z = z_at(w).v
        if abs(z - target) < 0.003 * target:
            break
        if (z > target) == (za > target):
            a, za, zb2 = w, z, zb2 / 2 + target / 2
        else:
            b, zb2, za = w, z, za / 2 + target / 2
    check = z_at(w, 3)
    if abs(check.v - target) > max(0.01 * target, check.err) or (w > w0) != wider:
        return {'reason': f'the search did not settle ({w:.3f} mm gives {check.v:.1f} Ω)', 'w': w, 'z': check.v}
    return {'w': w, 'z': check.v, 'err': check.err}


BOARD = None


def _window(place):
    return BOARD.window(*place)


CHECKED = 0.9     # share of a net's length on a layer whose sections a mend is checked at (the longest first), at most 40


def remake(s, w, pair):
    """The sample's section cut anew, its tracks w wide (a pair's gap kept): the window grown for them"""
    c, n, layer, drv = s['cut']
    return BOARD.window(c, n, layer, drv, grow=max(0.0, w - s['w']) * (2 if pair else 1))[2]


def plane_of(sec):
    """Distance to the nearest plane that shields, or None"""
    return min([v for v in sec.planes if v is not None], default=None)


def mend_task(item):
    """One net and layer off target: the width that gives the target in its usual section (or why there is none), then
    what that width gives at the net's other sections there: {'w', 'z', 'err', 'along': (mm on target, mm checked), 'zs':
    (lowest, highest), 'cause': mm off where the plane is partial or farther than in the usual section} or {'reason', ...}"""
    ss, target, tol, rule = item
    pair = ss[0]['kind'] == 'pair'
    lengths = Counter()
    for s in ss:
        lengths[s['key']] += s['len']
    k0 = lengths.most_common(1)[0][0]
    typical = next(s for s in ss if s['key'] == k0)
    w0 = typical['w']
    m = mend(lambda w: remake(typical, w, pair), pair, w0, typical['z'].v, target)
    usual = plane_of(remake(typical, w0, pair))
    z_rule = z_with(remake(typical, rule, pair), pair, rule).v if rule and abs(rule - w0) > 0.002 else None
    out = dict(m, w0=w0, z0=typical['z'].v, rule=rule, z_rule=z_rule, plane=usual, gap=typical.get('gap'),
               widths=_by_width(ss).most_common())
    if 'reason' in m:
        return out
    total, done, ok, cause, zs = sum(lengths.values()), 0.0, 0.0, 0.0, []
    for k, L in lengths.most_common(40):
        if done >= CHECKED * total:
            break
        s = next(x for x in ss if x['key'] == k)
        sec = remake(s, m['w'], pair)
        z = z_with(sec, pair, m['w']).v
        zs.append(z)
        done += L
        if abs(z - target) <= tol / 100 * target:
            ok += L
        elif (p := plane_of(sec)) is None or usual is not None and p > usual + 1e-3:
            cause += L
    out.update(along=(ok, done), zs=(min(zs), max(zs)), cause=cause, total=total)
    return out


def _by_width(ss):
    out = Counter()
    for s in ss:
        out[round(s['w'], 3)] += s['len']
    return out


def widths(pool, d, samples, todo, tol):
    """For each net and layer whose usual Z is off target: mend_task, in the pool"""
    by = defaultdict(list)
    for s in samples:
        if s.get('z') and s['target'] and (s['kind'] == 'pair') == (s['mode'] == 'd'):
            by[s['net'], s['layer']].append(s)
    items = []
    for (net, layer), ss in by.items():
        target = ss[0]['target']
        lengths = Counter()
        for s in ss:
            lengths[s['key']] += s['len']
        typical = next(s for s in ss if s['key'] == lengths.most_common(1)[0][0])
        if abs(typical['z'].v - target) > tol / 100 * target:
            rule = (d['sizes'].get(net) or {}).get(layer, [None] * 6)[1]
            items.append(((net, layer), ([{k: v for k, v in s.items() if k not in ('xt', 'xt_broad')} for s in ss], target, tol, rule)))
    return dict(zip([k for k, _ in items], pool.map(mend_task, [it for _, it in items], chunksize=1)))


def crossings(d, B, samples):
    """Where a checked track runs without copper of any net on the layer its plane is on (a clearance hole, a slot, a split, the
    fill's end): {(net, layer): [{'at', 'len' (mm of track), 'plane' (that layer), 'there' [(layer, net)] the fills of other
    layers at the middle, 'hole' (a clearance hole of another net's via or pad beside the track, under 1 mm), and where the fill
    on the two sides is of two nets, a split plane: 'split' (the two nets), 'cap' ((mm, ref) of the nearest capacitor between
    them, or None)); where it is the same net on both, a slot in its plane: 'slot' (that net), 'way' ((mm, what) of the nearest
    that joins the two sides, or None)}]}. A foreign fill that the track leaves again within 2 mm is no split: the plane goes on round it. A plane's layer,
    above or below, is the one more than half of the net's samples on the track's layer have; if neither side has one, the one
    most have. Gaps round the net's own vias and pads (their antipads) are left out; edges that cross and come back at once
    (the seams KiCad's fills are cut along) are no gap."""
    seen = defaultdict(lambda: (Counter(), Counter()))             # plane layers above and below
    total = Counter()
    for s in samples:
        total[s['net'], s['layer']] += any(s['refs'])
        for side, r in zip(seen[s['net'], s['layer']], s['refs']):
            if r:
                side[r[0]] += 1
    usual = {}
    for k, sides in seen.items():
        usual[k] = [l for side in sides for l, n in side.most_common(1) if 2 * n > total[k]] \
            or [l for l, _ in (sides[0] + sides[1]).most_common(1)]
    fills = sorted({(z['layer'], z['net']) for z in d['zones']})
    own = defaultdict(list)
    for v in d['vias']:
        own[v['net']].append((np.array(v['at']), (v['d'] or 0.6) / 2 + 0.6))
    for p in d['pads']:
        own[p['net']].append((np.array(p['at']), 0.8))
    others = [(np.array(v['at']), v['net']) for v in d['vias']] + [(np.array(p['at']), p['net']) for p in d['pads'] if p.get('drill')]
    nets = {s['net']: s['pair'] for s in samples}
    out = defaultdict(list)
    for t in d['tracks']:
        if t['net'] not in nets and t['net'] not in nets.values():
            continue
        net = t['net'] if t['net'] in nets else next(n for n, p in nets.items() if p == t['net'])
        for plane in usual.get((net, t['layer']), ()):
            if plane not in B.edges:
                continue
            E = B.edges[plane][0]
            for A, Bp in pieces(t):
                L = np.linalg.norm(Bp - A)
                e, w, dd = E[:, 2:4] - E[:, 0:2], E[:, 0:2] - A, Bp - A
                den = e[:, 0] * dd[1] - e[:, 1] * dd[0]
                ok = np.abs(den) > 1e-15
                den = np.where(ok, den, 1)
                u = (w[:, 1] * dd[0] - w[:, 0] * dd[1]) / den          # along the edge
                v = (w[:, 1] * e[:, 0] - w[:, 0] * e[:, 1]) / den      # along the track piece
                vs = sorted({0.0, 1.0} | {float(x) for x in v[ok & (u >= 0) & (u < 1) & (v > 0) & (v < 1)]})
                for a, b in zip(vs, vs[1:]):
                    if (b - a) * L < 0.01 or B.covered(plane, A + (a + b) / 2 * dd):
                        continue
                    mid = A + (a + b) / 2 * dd
                    if any(np.linalg.norm(mid - q) < r for q, r in own[t['net']] + own.get(nets.get(net) or '', [])):
                        continue
                    start, end = A + a * dd, A + b * dd
                    run = out[net, t['layer']]
                    if run and run[-1]['plane'] == plane and np.linalg.norm(run[-1]['end'] - start) < 1e-6:
                        start = run.pop()['start']      # the same gap, on from the last piece of the track (an arc)
                    gap, mid = np.linalg.norm(end - start), (start + end) / 2
                    # a hole: the via or pad is not of the net of the fill that the track comes from
                    hole = gap < 1.0 and any(np.linalg.norm(mid - q) < gap / 2 + 0.8 and not B.covered(plane, start - 0.02 / L * dd, n)
                                             for q, n in others)
                    there = [(l, n) for l, n in fills if l not in (plane, t['layer']) and B.covered(l, mid, n)]
                    run.append({'at': mid.tolist(), 'len': gap, 'plane': plane, 'there': there, 'hole': hole, 'start': start, 'end': end})
    caps = bridges(d)
    # where a net's track on a plane layer is where its fill is not: copper over a gap
    jumps = defaultdict(list)
    for t in d['tracks']:
        if (t['layer'], t['net']) in fills:
            for A, Bp in pieces(t):
                jumps[t['layer'], t['net']] += [p for p in A + np.linspace(0, 1, int(np.linalg.norm(Bp - A) / 0.1) + 2)[:, None] * (Bp - A)
                                                if not B.covered(t['layer'], p, t['net'])]
    through = [(np.array(v['at']), v['net'], set(v['layers'])) for v in d['vias']] \
        + [(np.array(p['at']), p['net'], None) for p in d['pads'] if p.get('drill')]
    for run in out.values():
        for x in run:
            u = (x['end'] - x['start']) / x['len']
            # the nets of the plane's fills along 2 mm on from each end of the gap, straight on: nearest first
            back, on = ([n for k in range(1, 41) for l, n in fills if l == x['plane'] and B.covered(l, p + k * 0.05 * s * u, n)]
                        for p, s in ((x['start'], -1), (x['end'], 1)))
            if back and on and back[0] == on[0]:
                x['slot'], x['way'] = back[0], way_across(x, u, back[0], jumps.get((x['plane'], back[0]), []), through)
            elif back and on and back[0] not in on and on[0] not in back:
                x['split'] = (back[0], on[0])
                near = min(((float(np.linalg.norm(q - x['at'])), ref) for ref, q in caps.get(frozenset(x['split']), ())), default=None)
                x['cap'] = near
    return out


def way_across(x, u, net, jumps, through):
    """(mm, what) of the nearest that joins the two sides of a gap in a net's plane, or None: a track of the net on that layer
    over a gap in its fill, or a via or plated hole on each side (`u` points across) down to the net's fill on another layer"""
    mid = np.asarray(x['at'])
    found = [(float(min(np.linalg.norm(p - mid) for p in jumps)), 'a track over it')] if jumps else []
    for layer in (l for l, n in x['there'] if n == net):
        sides = [[float(np.linalg.norm(q - mid)) for q, n, layers in through
                  if n == net and (layers is None or {layer, x['plane']} <= layers) and s * np.dot(q - mid, u) > x['len'] / 2] for s in (-1, 1)]
        if all(sides):
            found.append((max(map(min, sides)), f'vias on both sides to {layer}'))
    return min(found, default=None)


def bridges(d):
    """{frozenset of two nets: [(ref, at)]}: the two-pad parts between them, taken for capacitors"""
    by_ref = defaultdict(list)
    for p in d['pads']:
        by_ref[p['ref']].append(p)
    out = defaultdict(list)
    for ref, ps in by_ref.items():
        if len(ps) == 2 and ps[0]['net'] and ps[1]['net'] and ps[0]['net'] != ps[1]['net']:
            out[frozenset((ps[0]['net'], ps[1]['net']))].append((ref, (np.array(ps[0]['at']) + np.array(ps[1]['at'])) / 2))
    return out


def returns(d, samples, B):
    """Where a checked route changes layer: the planes it runs over before and after, and how far the return current has to go
    between them: to the nearest via or plated hole of the plane net, or the nearest capacitor between two plane nets.
    `e.return_vias` of the kicad skill (kicad_agent/room.py, Room.changes) goes by the same planes"""
    vias_of = defaultdict(list)
    for v in d['vias']:
        vias_of[v['net']].append((np.array(v['at']), set(v['layers'])))
    for p in d['pads']:
        if p.get('drill'):
            vias_of[p['net']].append((np.array(p['at']), set(B.order)))
    caps = bridges(d)
    order = [s['layer'] for s in d['stackup'] if s['kind'] == 'copper']
    checked = {s['net'] for s in samples} | {s['pair'] for s in samples if s['pair']}
    out = []
    for v in d['vias']:
        if v['net'] not in checked:
            continue
        at = np.array(v['at'])
        votes = defaultdict(Counter)
        for s in samples:
            if (s['net'] == v['net'] or s['pair'] == v['net']) and np.linalg.norm(np.array(s['at']) - at) < 2.0:
                rs = [tuple(r) for r in s['refs'] if r]
                if rs:
                    votes[s['layer']][min(rs, key=lambda r: abs(B.layer_y[r[0]][0] - B.layer_y[s['layer']][0]))] += 1
        if len(votes) < 2:
            continue
        (l1, v1), (l2, v2) = sorted(votes.items(), key=lambda kv: order.index(kv[0]))[:2]
        p1, p2 = v1.most_common(1)[0][0], v2.most_common(1)[0][0]
        if p1 == p2:
            continue
        if p1[1] == p2[1]:
            near = [(np.linalg.norm(q - at), q) for q, ls in vias_of[p1[1]] if {p1[0], p2[0]} <= ls]
            what = f'{p1[1]} via'
        else:
            near = [(np.linalg.norm(q - at), q, ref) for ref, q in caps[frozenset((p1[1], p2[1]))]]
            what = f'capacitor {p1[1]}-{p2[1]}'
        dist = min(near, key=lambda x: x[0]) if near else None
        out.append({'net': v['net'], 'at': at.tolist(), 'from': (l1, p1), 'to': (l2, p2), 'what': what,
                    'dist': dist[0] if dist else None, 'ref': dist[2] if dist and len(dist) > 2 else None})
    return out
