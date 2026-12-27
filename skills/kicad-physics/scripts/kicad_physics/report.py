"""What `kp impedance` says: what was assumed, then the problems worst first, each with where, wanted and actual, and the mend."""
import re
from collections import Counter, defaultdict

import numpy as np

from .impedance import NEXT_LIMIT, REACH, pair_of, short

DEFAULT_FR4 = {'FR4', '', 'Not specified'}


def stackup_words(d, board, given):
    """What is taken for the fab's stackup, as a line, or None if the person said it is theirs"""
    subs = [s for x in d['stackup'] if x['kind'] == 'dielectric' for s in x['sub']]
    cu = ', '.join(f"{x['layer']} {x['t'] * 1000:.1f}".rstrip('0').rstrip('.') + ' µm' for x in d['stackup'] if x['kind'] == 'copper')
    freqs = {s['freq'] for s in subs}
    er = ', '.join(sorted({f"{s['er']:g}" + (f" ({s['material']})" if s['material'] else '') for s in subs}))
    when = ('at ' + ', '.join(f'{f / 1e9:g} GHz' for f in sorted(freqs) if f)) if all(freqs) else 'at no stated frequency'
    if all(s['material'] in DEFAULT_FR4 and s['er'] == 4.5 for s in subs):
        return f"the stackup is KiCad's default values (FR4 εr 4.5, {cu}), surely not the fab's: ask for theirs"
    if given:
        return None
    return f'the stackup in the board is the fab\'s: εr {er} {when}; copper {cu} as drawn (plating may add to outer layers)'


def runs(ss):
    """Samples next to each other (as they come, along one track piece after another) as stretches: [(samples, length)]"""
    out = []
    for s in ss:
        if out and np.linalg.norm(np.array(s['at']) - np.array(out[-1][-1]['at'])) < 1.6:   # over a bend or via between
            out[-1].append(s)
        else:
            out.append([s])
    return [(g, sum(s['len'] for s in g)) for g in out]


def at(s):
    return f"({s['at'][0]:.2f}, {s['at'][1]:.2f})"


def names(ns):
    ns = sorted(set(ns))
    return ', '.join(ns) if len(ns) <= 4 else f"{', '.join(ns[:3])} and {len(ns) - 3} more"


def name_of(ss):
    return short(ss[0]['net']) + (f" / {short(ss[0]['pair'])}" if ss[0]['pair'] else '')


CAP_NEAR = 5.0      # mm: farther from a split, a capacitor does the return current little good
BORDER = 8.0        # mm: crossings of one gap nearer than this to each other are told as one border

def places(xs, fmt, n=3):
    """The n first of xs (worst first) by fmt, and how many more"""
    return '; '.join(fmt(x) for x in xs[:n]) + (f'; and {len(xs) - n} more' if len(xs) > n else '')


def short_below(ss):
    """(length in mm below which a stretch of this net is electrically short, the rise (ps, source, given)) or None: a stretch
    reflects its full mismatch only if its delay there and back is the rise time or more"""
    rise = ss[0]['rise']
    delay = np.median([s['delay'] for s in ss if s.get('delay')] or [6.0])
    return (rise[0] / (2 * delay), rise) if rise else None


def reflects(z, target, tol):
    """The share of the tolerance that z's reflection is: |Γ| over the |Γ| of the limit on the same side"""
    lim = target * (1 + tol / 100 if z > target else 1 - tol / 100)
    return abs(z - target) / (z + target) / (abs(lim - target) / (lim + target))


def off_target(r, d, tol, full=False):
    """Per net that is off target somewhere: [(weight, text, sample)], weight > 1 if it matters. text is three short lines:
    the verdict; where and how far off; what to do (where it matters); with `full` a fourth with the details. The weight is the
    reflection, in tolerances, of each piece off target by the share of it that it reflects at the net's rise time, added up;
    never more than the worst."""
    by = defaultdict(list)
    for s in r['samples']:
        if s.get('z') and s['target'] and (s['kind'] == 'pair') == (s['mode'] == 'd'):
            by[s['net']].append(s)
    out = []
    for net, ss in by.items():
        target, lim = ss[0]['target'], tol / 100 * ss[0]['target']
        off = [s for s in ss if abs(s['z'].v - target) > lim]
        if not off:
            continue
        stretches = sorted(runs(off), key=lambda g: -g[1])
        worst = max(off, key=lambda s: reflects(s['z'].v, target, tol))
        longest, total = stretches[0][1], sum(s['len'] for s in off)
        dev = reflects(worst['z'].v, target, tol)
        sb = short_below(ss)
        share = min(1, total / sb[0]) if sb else 1
        weight = min(dev, sum(reflects(s['z'].v, target, tol) * s['len'] for s in off) / sb[0]) if sb else dev
        gap = f", gap {worst['gap']:.3f} mm" if worst.get('gap') is not None else ''
        verdict = ('rise time unknown (--rise): judged as if long' if not sb else
                   f"matters at a {sb[1][0]:g} ps rise ({sb[1][1]})" if weight > 1 else
                   f"too short to matter at a {sb[1][0]:g} ps rise ({sb[1][1]}): no fault")
        where = (f"off along {total:.1f} of {sum(s['len'] for s in ss):.1f} mm in {plural(len(stretches), 'place')}; worst "
                 f"{worst['z'].v:.0f} Ω (±{worst['z'].err:.1f}) on {worst['layer']} at {at(worst)}{gap}; wanted {target:g} ±{tol:g} %")
        detail = ([f"a line reflects its whole mismatch from {sb[0]:.0f} mm on, these {total:.1f} mm {100 * share:.0f} % of it"]
                  if sb else [])
        mends = {layer: m for (n, layer), m in r['mend'].items() if n == net}
        names = [net] + ([ss[0]['pair']] if ss[0]['pair'] else [])
        layers = {t['layer'] for t in d['tracks'] if t['net'] in names}
        holds = lambda m: 'reason' not in m and m['along'][0] >= 0.8 * m['along'][1]
        widths = {round(m['w'], 3) for m in mends.values() if holds(m)}
        # kc route --width sets one width on the whole net: only if every layer it has wants that width
        one = len(widths) == 1 and all(l in mends and holds(mends[l]) for l in layers)
        todo = []
        for layer, m in sorted(mends.items()) if weight > 1 else ():
            has = ', '.join(f'{w:.3f} mm ({L:.1f} mm)' for w, L in m['widths'])
            detail.append(f"on {layer} tracks {has}, usually {m['z0']:.0f} Ω")
            if m['rule'] and abs(m['rule'] - m['w0']) > 0.002:
                detail.append(f"the rules ask {m['rule']:.3f} mm there" + (f", which gives {m['z_rule']:.0f} Ω" if m['z_rule'] else ''))
            if 'reason' in m:
                why = [m['reason']] + (['no plane spans under it'] if m['plane'] is None else
                                       [f"the plane is {m['plane']:.2f} mm below"] if m['plane'] > 0.5 else [])
                if m.get('gap'):
                    why.append(f"the gap is {m['gap']:.3f} mm")
                todo.append(f"on {layer} width alone can't mend it ({why[0]})")
                detail += [f"on {layer}: " + ', '.join(why)]
                continue
            ok, done = m['along']
            lo, hi = m['zs']
            got = f"{lo:.1f} Ω" if hi - lo < 0.05 else f"{lo:.1f} to {hi:.1f} Ω"
            detail.append(f"on {layer} {m['w']:.3f} mm gives {got} along the {done:.1f} mm checked (of {m['total']:.1f}), "
                          f"on target along {ok:.1f} mm")
            if holds(m):
                todo.append(f"on {layer} {m['w']:.3f} mm ({got})")
            elif m['cause'] >= 0.5 * (done - ok):
                todo.append(f"on {layer} mend the plane first, not the width: under part of it there is no whole plane "
                            f"({m['w']:.3f} mm would put only {ok:.1f} of {done:.1f} mm on target)")
            else:
                todo.append(f"on {layer} width alone won't mend it: the copper beside differs ({m['w']:.3f} mm would put only "
                            f"{ok:.1f} of {done:.1f} mm on target)")
        text = f"{name_of(ss)}: {verdict}\n    {where}"
        if todo:
            text += '\n    ' + '; '.join(todo)
            if one:
                w = next(iter(widths))
                text += (f"; to lay it: kc route {' '.join(repr(short(x)) for x in names)} --again --width "
                         + ' '.join(repr(f"{short(x)}={w:.3f}") for x in names))
            elif widths:
                text += ("; kc route --width would set one width on the whole net, whose layers want other things here: "
                         "no command does it, widen by hand")
        if full and detail:
            text += '\n    ' + '; '.join(detail)
        out.append((weight, text, worst))
    return sorted(out, key=lambda f: -f[0])


def plural(n, word):
    return f"{n} {word}" + ('' if n == 1 else 's')


def borders(crossed, show_all):
    """One finding for the lines that cross one border of a split plane, or one slot: [(badness, text, crossing)], the farthest
    from a way across first. `crossed`: [(net, or 'P / N' of a pair, its track's layer, badness, crossing)], with 'split' and 'cap', or 'slot' and 'way'"""
    way = lambda x: (x['cap'] if 'split' in x else x['way']) or (np.inf, None)
    kinds = defaultdict(list)
    for net, layer, bad, x in crossed:
        kinds[x['plane'], 'split' in x, frozenset(x['split'] if 'split' in x else [x['slot']])].append((net, layer, bad, x))
    out = []
    for (plane, split, nets), rest in kinds.items():
        while rest:
            group = [rest.pop()]
            for *_, a in group:       # it grows while it is walked
                near = [c for c in rest if np.linalg.norm(np.subtract(c[3]['at'], a['at'])) < BORDER]
                group += near
                rest = [c for c in rest if c not in near]
            group.sort(key=lambda c: (-way(c[3])[0], c[0]))
            net, layer, _, x = group[0]
            lines = list(dict.fromkeys(n for c in group for n in c[0].split(' / ')))
            ends = np.array([c[3]['at'] for c in group])
            lo, hi = ends.min(axis=0), ends.max(axis=0)
            where = (f"at {at(x)}" if len(group) == 1 else f"along y {lo[1]:.1f} (x {lo[0]:.1f}..{hi[0]:.1f})" if hi[1] - lo[1] < 1
                     else f"along x {lo[0]:.1f} (y {lo[1]:.1f}..{hi[1]:.1f})" if hi[0] - lo[0] < 1
                     else f"in x {lo[0]:.1f}..{hi[0]:.1f}, y {lo[1]:.1f}..{hi[1]:.1f}")
            a = ['no net' if n == '' else n for n in sorted(nets, key=lambda n: (short(n or '') != 'GND', n or ''))]
            what = (f"the border {a[0]}/{a[1]} of a split plane on {plane}" if split else f"a slot in {a[0]} on {plane}")
            who = f"{net} on {layer} {'crosses' if len(lines) == 1 else 'cross'}" if len(group) == 1 else f"{len(lines)} lines cross"
            many = '' if len(group) == 1 else f": {names(lines)}" + (f"; the farthest from a way across: {net}" if way(x)[1] else '')

            def said(x):
                dist, by = way(x)
                if split:
                    return (f"nearest capacitor between them: {by}, {dist:.1f} mm" if dist <= CAP_NEAR else
                            f"no capacitor between them within {CAP_NEAR:g} mm" + (f" (nearest: {by}, {dist:.1f} mm)" if by else ''))
                return f"nearest way across: {by}, {dist:.1f} mm" if by else "no track over it and no vias to a plane on another layer: the return current goes round"

            gap = '' if split else f", up to {max(c[3]['len'] for c in group):.1f} mm wide under a line"
            text = f"{who} {what} {where}{gap}{many}; {said(x)}"
            if show_all and len(group) > 1:
                text += '. Each: ' + '; '.join(f"{n} on {l} at {at(c)}: " + (f"{way(c)[0]:.1f} mm" if way(c)[1] else 'none')
                                             for n, l, _, c in group)
            out.append((max(c[2] for c in group), way(x)[0], text, x))
    return [(bad, text, x) for bad, _, text, x in sorted(out, key=lambda b: (-b[0], -b[1], b[2]))]


def findings(r, d, tol, show_all=False):
    """The other problems, one per net and kind, or one for many nets that share it: [(badness, text, sample or point)], worst
    first; badness 1 is as bad as its limit"""
    one, many = [], defaultdict(list)
    by = defaultdict(list)
    for s in r['samples']:
        by[s['net']].append(s)
    for net, ss in by.items():
        name, sb = name_of(ss), short_below(ss)
        scale = lambda length: min(1, length / sb[0]) if sb else 1
        for layer in sorted({s['layer'] for s in ss}):
            on = [s for s in ss if s['layer'] == layer and s.get('z') and (s['kind'] == 'pair') == (s['mode'] == 'd')]
            long = sum(s['len'] for s in on) >= 3     # else it is a fan-out
            rule = (d['sizes'].get(net) or {}).get(layer) or [None] * 6
            w = Counter(round(s['w'], 4) for s in ss if s['layer'] == layer).most_common(1)
            if ss[0]['target'] and long and rule[1] and w and abs(w[0][0] - rule[1]) > 0.002 and (net, layer) not in r['mend']:
                t = f"on {layer}: tracks {w[0][0]:.3f} mm, the rules ask {rule[1]:.3f} mm here"
                many[t].append((0.3, name, on[0], None, t))
            gaps = Counter(round(s['gap'], 3) for s in on if s.get('gap') is not None).most_common(1)
            if ss[0]['target'] and long and rule[4] and gaps and abs(gaps[0][0] - rule[4]) > 0.005 and (net, layer) not in r['mend']:
                t = f"on {layer}: gap {gaps[0][0]:.3f} mm, the rules ask {rule[4]:.3f} mm"
                many[t].append((0.3, name, on[0], None, t))
        usual = {}
        for layer in {s['layer'] for s in ss}:
            c = Counter(tuple(map(tuple, filter(None, s['refs']))) for s in ss if s['layer'] == layer and s['kind'] != 'noplane')
            usual[layer] = c.most_common(1)[0][0] if c else ()
        kinds = {'apart': [s for s in ss if s['mode'] == 'd' and s['kind'] == 'single'],
                 'noplane': [s for s in ss if s['kind'] == 'noplane'],
                 # over another plane: only where its net is another (a split), not the same net on another layer
                 'other': [s for s in ss if s['kind'] not in ('bend', 'noplane') and {n for _, n in filter(None, s['refs'])}
                           != {n for _, n in usual[s['layer']]}]}
        for kind, xs in kinds.items():
            st = sorted(runs(xs), key=lambda g: -g[1])
            if not st or (kind == 'apart' and st[0][1] < 1.0):
                continue
            total, (g, longest) = sum(x[1] for x in st), st[0]
            where = (f"{total:.1f} mm" + (f" in {len(st)} places, the longest {longest:.1f} mm" if len(st) > 1 else '')
                     + f" from {at(g[0])} on {g[0]['layer']}")
            if kind == 'apart':
                zs = [x for x in xs if x.get('z')]
                zd = ''
                if zs:      # 0.75 mm apart or more the two barely couple: twice the single line's impedance, within 2 %
                    v = 2 * float(np.median([x['z'].v for x in zs]))
                    zd = f"; there it is {v:.0f} Ω differential (±{2 * float(np.median([x['z'].err for x in zs])) + 0.02 * v:.1f}, as two lines)"
                one.append((longest / 5, f"{name}: the pair runs apart along {where}{zd}", g[0]))
            elif kind == 'noplane':
                one.append((longest / 0.5 * scale(longest), f"{name}: no plane above or below along {where}", g[0]))
            else:
                was = ' and '.join(f'{l}:{n}' for l, n in usual[g[0]['layer']]) or 'none'
                now = ' and '.join(f'{l}:{n}' for l, n in filter(None, g[0]['refs'])) or 'none'
                one.append((longest / 2 * scale(longest), f"{name}: over {now} instead of {was} along {where}", g[0]))
    # stretches with no plane beneath: weighed as a mismatch of 3 tolerances over their length, against the rise time
    gaps, minor, unknown, crossed = [], [], [], []
    for (net, layer), xs in r['crossings'].items():
        name, sb = name_of(by[net]), short_below(by[net])
        delay = float(np.median([s['delay'] for s in by[net] if s.get('delay')] or [6.0]))
        merged = []
        for x in sorted(xs, key=lambda x: -x['len']):     # the two lines of a pair over one gap: one place
            if not any(np.linalg.norm(np.array(x['at']) - np.array(m['at'])) < 0.6 + m['len'] / 2
                       and set(x.get('split', ())) == set(m.get('split', ())) for m in merged):    # two splits close by are two
                merged.append(x)
        for x in merged:
            weight = 3 * x['len'] / sb[0] if sb else None
            there = ', '.join(f'{n or "no net"} on {l}' for l, n in x['there']) or 'nothing on another layer'
            place = f"{name} on {layer} {x['len']:.1f} mm at {at(x)}"
            if 'split' in x:
                crossed.append((name, layer, 3 if (x['cap'] or [np.inf])[0] > CAP_NEAR else 1, x))
            elif not x['hole'] and 'slot' in x:
                crossed.append((name, layer, 1 + (weight or 1), x))
            elif not x['hole']:
                gaps.append((1 + (weight or 1), f"{place} (no fill on {x['plane']}; {there} there)", x))
            elif weight is not None and weight > 1:
                gaps.append((weight, f"{place} (a clearance hole in {x['plane']}; matters at a {sb[1][0]:g} ps rise)", x))
            else:
                minor.append((name, x['len'], x))
                if weight is None:
                    unknown.append(6 * x['len'] * delay)    # the rise below which it would matter, ps
    one += borders(crossed, show_all)
    if gaps:
        weight = max(g[0] for g in gaps)           # the line's place among the others; within it, as it says
        gaps.sort(key=lambda g: -g[2]['len'])
        one.append((weight, f"Gaps in the plane a track runs along (no copper of any net on that layer: a slot, a split, the fill's "
                            f"end; the return current detours), the longest first: " + places(gaps, lambda g: g[1]), gaps[0][2]))
    if minor:
        n = len({m[0] for m in minor})
        one.append((0.25, f"{plural(n, 'net')} {'passes' if n == 1 else 'pass'} clearance holes of vias or pads beside "
                          f"{'it' if n == 1 else 'them'} in the plane, at most {max(m[1] for m in minor):.1f} mm: no fault"
                          + (f" for rise times above {max(unknown):.0f} ps" if unknown else ' at their rise times')
                          + f" ({', '.join(sorted({m[0] for m in minor})[:3])}{' and more' if n > 3 else ''})",
                    max(minor, key=lambda m: m[1])[2]))
    pairs = {}
    for x in r['returns']:            # the two vias of a pair as one
        p = next((q for q in r['returns'] if q is not x and q['net'] == (pair_of(x['net']) or [''])[0]
                  and np.linalg.norm(np.array(q['at']) - np.array(x['at'])) < 1.5), None)
        if p and id(p) in pairs:
            continue
        pairs[id(x)] = dict(x, name=short(x['net'])) if not p else dict(
            x, name=' / '.join(sorted((short(x['net']), short(p['net'])), key=lambda n: n[-1] not in 'P+')),
            dist=None if None in (x['dist'], p['dist']) else max(x['dist'], p['dist']))
    for x in pairs.values():
        if x['dist'] is None or x['dist'] > REACH:
            (l1, p1), (l2, p2) = x['from'], x['to']
            t = (f"change from {l1} (over {p1[0]}:{p1[1]}) to {l2} (over {p2[0]}:{p2[1]}) without a {x['what']} within {REACH:g} mm")
            many[t].append((min(3, (x['dist'] or 3 * REACH) / REACH), x['name'], {'at': x['at']}, x['dist'], t))
    xt = defaultdict(list)
    for key, x in crosstalk(r).items():
        if x['next'] > NEXT_LIMIT or x['fext_beyond']:
            xt[key[0]].append((key, x))
    for victim, xs in xt.items():
        xs.sort(key=lambda a: -a[1]['next'])
        key, x = xs[0]
        one.append((max(x['next'] / NEXT_LIMIT, 2 if x['fext_beyond'] else 0), xt_text(key, x, r['rise']) + (f'; and {len(xs) - 1} more neighbours above '
                    f'{100 * NEXT_LIMIT:g} %' if len(xs) > 1 else ''), x['at']))
    for xs in many.values():
        xs = sorted(xs, key=lambda x: -x[0])
        worst, text = xs[0], xs[0][4]
        if text.startswith('change'):
            where = places(xs, lambda x: f"{x[1]} at {at(x[2])}: " + (f'nearest {x[3]:.2f} mm' if x[3] is not None else 'none'))
            nets = sorted({n for x in xs for n in x[1].split(' / ')})
            mend = '' if 'capacitor' in text else ". `kc py` sets them where there is room, in a block: e.return_vias(" + ', '.join(f'{n!r}' for n in nets) + ')'
            one.append((worst[0], f"{names(x[1] for x in xs)}: {text}. {where}{mend}", worst[2]))
        else:
            one.append((worst[0], f"{names(x[1] for x in xs)} {text}", worst[2]))
    return sorted(one, key=lambda f: -f[0])


def crosstalk(r):
    """{(victim, aggressor, None, or the aggressor's layer if it is not the victim's): {length, spacing (to the side), kb, next,
    fext (ps), at, layer, pair, (away: mm above or below), (above)}} from the samples that had a neighbour. kb is
    the near-end coefficient of a long coupled run; next what reaches the victim over this one at the victim's rise time (it
    saturates when the run's delay there and back is the rise time)"""
    out = {}
    for s in r['samples']:
        found = []
        if s.get('xt'):
            found.append(((s['net'], s['aggressor'], None), s['xt'], s['spacing'], {}))
        if s.get('xt_broad'):
            net, layer, away, aside, above = s['broad']
            found.append(((s['net'], net, layer), s['xt_broad'], aside, {'away': away, 'above': above}))
        for key, (kb, kf), spacing, more in found:
            x = out.setdefault(key, {'length': 0, 'spacing': 9, 'kb': 0, 'fext': 0, 'at': s, 'layer': s['layer'],
                                     'pair': s['pair'], 'rise': s['rise'], 'delay': s['delay'], **more})
            x['length'] += s['len']
            x['fext'] += abs(kf.v) * s['len']
            if abs(kb.v) > x['kb']:
                x['kb'], x['at'], x['layer'] = abs(kb.v), s, s['layer']
            x['spacing'] = min(x['spacing'], spacing)
            if s.get('gap') is not None:
                x['gap'] = min(x.get('gap', 9), s['gap'])
    for x in out.values():
        x['next'] = x['kb'] * (min(1, 2 * x['length'] * x['delay'] / x['rise'][0]) if x['rise'] else 1)
        x['fext_beyond'] = bool(x['rise'] and 2 * x['fext'] >= x['rise'][0])
    return out


def xt_text(key, x, rise):
    victim, agg, over = key
    name = short(victim) + (f" / {short(x['pair'])}" if x['pair'] else '')
    ps = x['rise'][0] if x['rise'] else None
    # far-end: Kf x length / rise holds while the even and odd modes drift apart by less than the rise (2 Kf x length)
    if ps and 2 * x['fext'] >= ps:
        fext = (f"far-end beyond what the estimate can tell: the even and odd modes drift apart by {2 * x['fext']:.0f} ps over the run, "
                f"more than the {ps:g} ps rise; it is large, simulate it")
    elif ps:
        # a tight pair as victim: the field solution's far-end runs up to 20 % below a full simulation (an independent review)
        fext = f"far-end {100 * x['fext'] / ps:.1f} %" + (f" (to {120 * x['fext'] / ps:.1f} % for a pair this tight)"
                                                          if x['pair'] and x.get('gap', 9) < 0.15 else '')
    else:
        fext = f"far-end {x['fext']:.1f} ps / rise time (for rise times above {2 * x['fext']:.1f} ps)"
    near = (f"near-end {100 * x['next']:.1f} % at a {ps:g} ps rise ({x['rise'][1]}; {100 * x['kb']:.1f} % on a long run)" if ps
            else f"near-end up to {100 * x['kb']:.1f} %")
    how = (f"one over the other with no plane between for {x['length']:.1f} mm, {short(agg)} on {over} {x['away']:.3f} mm "
           f"{'above' if x['above'] else 'below'}" + (f" and {x['spacing']:.3f} mm to the side" if x['spacing'] > 0.0005 else '') + ' (at'
           if over else f"side by side for {x['length']:.1f} mm, {x['spacing']:.3f} mm apart (closest at")
    return (f"{name} ← {short(agg)}: {how} {at(x['at'])} on {x['layer']}); {near}, {fext}"
            + (' (differential, what reaches the pair)' if x['pair'] else ''))


def text(r, d, tol, given_stackup, show_all, picture):
    tg = r['targets']
    lines = []
    left = r['notes']['left']
    if not tg:
        classes = sorted({v['class'] for v in d['nets'].values()})
        lines.append('No net class, rule or tuning profile here says an impedance, and none was given. Ask the person which nets '
                     'need which, then: kp impedance --target CLASS=90d (d: differential, s: single), or name nets to measure them. '
                     f"Classes: {', '.join(classes)}. Pairs by their names: {names(left) if left else 'none'}")
        return '\n'.join(lines)
    groups = defaultdict(set)
    for net, (z, mode, source, given) in tg.items():
        groups[(z, mode, source, given)].add(net)
    pairs = sum(1 for n, t in tg.items() if t[1] == 'd') // 2
    singles = sum(1 for n, t in tg.items() if t[1] == 's')
    t_cut, t_solve, t_mend = r['times']
    lines.append(f"kp impedance: {d['board']}: {plural(pairs, 'pair')} and {plural(singles, 'single net')}; {len(r['samples'])} cuts, "
                 f"{r['sections']} cross-sections ({r['refined']} on a finer grid), {t_cut + t_solve + t_mend:.0f} s")
    assumed = []
    given_lines = []
    for (z, mode, source, given), nets in sorted(groups.items(), key=lambda g: str(g[0])):
        if z is None:
            continue
        what = f"{z:g} Ω {'differential' if mode == 'd' else 'single-ended'}"
        if given:
            given_lines.append(f"{what} for {plural(len(nets), 'net')} ({source})")
        else:
            assumed.append(f"{what} for {plural(len(nets), 'net')}, from {source}: confirm")
    if given_lines:
        lines.append('Targets: ' + '; '.join(given_lines))
    if left:
        lines.append(f"Pairs not checked: {names(left)}: name them (or their class) to check them")
    for cls, nets in r['skipped'].items():
        lines.append(f"Not checked: {plural(len(nets), 'net')} of class {cls} that {'is' if len(nets) == 1 else 'are'} no pair ({', '.join(short(n) for n in nets[:4])}"
                     f"{'...' if len(nets) > 4 else ''})")
    assumed.append(f'tolerance ±{tol:g} %')
    if s := stackup_words(d, r['board'], given_stackup):
        assumed.append(s)
    assumed += r['board'].assumed
    assumed.append('all other copper is AC ground, neighbours quiet; 2D cross-sections (not at bends, pads, vias)')
    assumed.append(f'a return via belongs within {REACH:g} mm of a layer change; near-end crosstalk is named above {100 * NEXT_LIMIT:g} %')
    lines.append('ASSUMED (nobody said): ' + '; '.join(assumed))
    # a clock among data pairs: it takes their class and their figure, and a PCIe reference clock wants another
    asked = {short(n): t[0] for n, t in tg.items() if t[1] == 'd' and t[0] and (p := pair_of(n)) and p[1]}
    for z in sorted(set(asked.values())):
        beside = [n for n, asks in asked.items() if asks == z]
        clocks = sorted(re.sub(r'(_P|P|\+)$', '', n) for n in beside if re.search(r'CLK|(^|_)CK([_PN+]|\d|$)', n, re.I))
        if z < 95 and clocks and len(clocks) < len(beside):
            lines.append(f"Hint, no fault: {names(clocks)} {'is' if len(clocks) == 1 else 'are'} held to {z:g} Ω like the data pairs: guides "
                         'often want 100 Ω for a clock; look into the chip\'s')
    found, off = findings(r, d, tol, show_all), off_target(r, d, tol, show_all)
    zs = defaultdict(list)
    for s in r['samples']:
        if s.get('z') and s['target'] and (s['kind'] == 'pair') == (s['mode'] == 'd'):
            zs[s['net']].append(s)
    med = defaultdict(list)
    for n, ss in zs.items():
        med[ss[0]['target'], ss[0]['mode']] += [s['z'].v for s in ss]
    if zs:
        lines.append(f"On target all along: {len(zs) - len(off)} of {len(zs)}. Off somewhere: {len(off)}, of which "
                     f"{sum(w > 1 for w, _, _ in off)} matter at their rise time. Median: "
                     + ', '.join(f"{np.median(v):.1f} Ω where {t:g} is wanted" for (t, m), v in sorted(med.items())))
    rest = found if show_all else [f for f in found if f[0] >= 0.25][:max(3, 12 - len(off))]
    r['shown'] = [(w, t, at_) for w, t, at_ in off] + rest
    n = 0
    if off:
        lines.append('Off target, the ones that matter first:')
    for n, (w, t, where) in enumerate(off, 1):
        lines.append(f'{n:2}. {t}')
    if rest:
        lines.append('Other problems, worst first:')
    for n, (bad, t, where) in enumerate(rest, n + 1):
        lines.append(f'{n:2}. {t}')
    if len(rest) < len(found):
        lines.append(f'    ... {len(found) - len(rest)} more, smaller: --all')
    if not zs and not found:
        lines.append('Nothing to say.')
    xt = sorted(crosstalk(r).items(), key=lambda kv: -kv[1]['next'])
    if xt and not any(x['next'] > NEXT_LIMIT for _, x in xt):
        lines.append(f'Crosstalk: none above {100 * NEXT_LIMIT:g} % near-end; the most: ' + xt_text(*xt[0], r['rise']))
    measured = defaultdict(list)
    for s in r['samples']:
        if s.get('z') and not s['target'] and (s['kind'] == 'pair') == (s['mode'] == 'd'):
            measured[s['net']].append(s)
    for net, ss in sorted(measured.items()):
        per = defaultdict(list)
        for s in ss:
            per[s['layer']].append(s)
        name = short(net) + (f" / {short(ss[0]['pair'])}" if ss[0]['pair'] else '')
        lines.append(f"Measured, no target: {name} ({'differential' if ss[0]['mode'] == 'd' else 'single-ended'}): " + ', '.join(
            f"{l} {np.median([s['z'].v for s in v]):.1f} ±{np.median([s['z'].err for s in v]):.1f} Ω" for l, v in sorted(per.items())))
    se = defaultdict(list)
    for s_ in r['samples']:
        if s_.get('zdiff'):
            se[frozenset((s_['net'], pair_of(s_['net'])[0]))].append(s_['zdiff'])
    for nets, zd in se.items():
        a_, b_ = sorted(short(n) for n in nets)
        lines.append(f"{a_} and {b_} are a pair by their names: checked single-ended as asked; their differential impedance is "
                     f"{np.median([z.v for z in zd]):.1f} Ω ±{np.median([z.err for z in zd]):.1f}")
    if show_all:
        lines.append('Crosstalk, most first:')
        lines += ['    ' + xt_text(k, x, r['rise']) for k, x in xt[:10]]
        lines.append('All checked nets (median Z ± solver error, by layer):')
        for net, ss in sorted(zs.items()):
            per = defaultdict(list)
            for s in ss:
                per[s['layer']].append(s)
            name = short(net) + (f" / {short(ss[0]['pair'])}" if ss[0]['pair'] else '')
            lines.append(f'    {name}: ' + ', '.join(f"{l} {np.median([s['z'].v for s in v]):.1f} ±{np.median([s['z'].err for s in v]):.1f} Ω"
                                                    for l, v in sorted(per.items())))
    if picture:
        lines.append(f'Picture: {picture} (numbers as above)')
    return '\n'.join(lines)
