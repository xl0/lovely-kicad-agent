"""A netlist as a question: how sure is each number, does what must be true hold, and does it at the edges of the tolerances?

Lines of ours in a netlist are comments to any other simulator:
    *must v(out) > 3.0 from 2m to 5m : the processor keeps its supply        a vector, a sum of vectors, or the name of a .meas
    *must avg(v(d)*i(Vd)) < 0.2 from 1m to 2m : watts in the MOSFET           avg, rms, integral over the time
    *vary R1 1%       *vary Vin 10.8..13.2       *vary Cout -50%..+20%       a part's value or a .param
    *try R1 4.7 6.8 10                                                       which of these do? with each the conditions at all corners"""
import concurrent.futures
import itertools
import os
import re

import numpy as np

from .engine import run
from .netlist import NUMBER, Wrong, read, replaced, value, value_of

MUST = re.compile(r'\*must\s+(.+?)\s*(<=|>=|<|>)\s*(\S+)(?:\s+from\s+(\S+))?(?:\s+to\s+(\S+))?\s*(?::\s*(.*))?$', re.I)
VARY = re.compile(r'\*vary\s+(\S+)\s+([^\s:]+)\s*(?::.*)?$', re.I)
TRY = re.compile(r'\*try\s+(\S+)\s+([^:]+?)\s*(?::.*)?$', re.I)
OVER = re.compile(r'(avg|rms|integral)\((.*)\)$', re.I)
CLOSE = 0.01   # a vector is sure if a finer run differs by no more, as a share of its swing
CORNERS = 6    # up to so many tolerances all corners are run


def cases(text):
    """(conditions, tolerances, values to try) that stand in the netlist: [(expression, sign, limit, from, to, words)], {name: (low, high)}, {name: [values]}"""
    musts, vary, tries = [], {}, {}
    for line in text.split('\n'):
        line = line.strip()
        if line.lower().startswith('*must'):
            m = MUST.match(line)
            limits = [value(x) if x else None for x in (m[3], m[4], m[5])] if m else []
            if not m or limits[0] is None or any(x and v is None for x, v in zip((m[4], m[5]), limits[1:])):
                raise Wrong(f'not understood: {line}\n    *must v(out) > 3.0 from 2m to 5m : words')
            musts.append((m[1], m[2], limits[0], limits[1], limits[2], m[6] or ''))
        elif line.lower().startswith('*vary'):
            m = VARY.match(line)
            nominal = value_of(text, m[1]) if m else None
            if nominal is None:
                raise Wrong(f'not understood: {line}\n    *vary R1 1%   *vary Vin 10.8..13.2   *vary C1 -50%..+20%')
            low, dots, high = m[2].partition('..')
            ends = [nominal * (1 + float(x[:-1]) / 100) if x.endswith('%') else value(x) for x in ((low, high) if dots else (f'-{low}', f'+{low}') if low.endswith('%') else (low, ''))]
            if None in ends or ends[0] == ends[1]:
                raise Wrong(f'not understood: {line}: a share (1%) or two ends (10.8..13.2)')
            vary[m[1]] = tuple(sorted(ends))
        elif line.lower().startswith('*try'):
            m = TRY.match(line)
            tries[m[1] if m else ''] = found = [value(w) for w in m[2].split()] if m else []
            if not found or None in found or value_of(text, m[1]) is None:
                raise Wrong(f'not understood: {line}\n    *try R1 4.7 6.8 10')
    if both := set(vary) & set(tries):  # a share goes with the value that is tried
        for n in both:
            vary[n] = tuple(x / value_of(text, n) for x in vary[n])
    return musts, vary, tries


def number_in(text, word):
    """4u, {tend} or {2*tend}: with the .param lines of the text. None if it is no number"""
    if not re.fullmatch(r'\{.*\}', word):
        return value(word)
    left = word[1:-1]
    for _ in range(9):  # one parameter may name another
        names = [m for m in re.findall(r'(?<![\w.])[a-z_]\w*', left, re.I)]
        if not names:
            break
        for n in set(names):
            if not (m := re.search(rf'(?im)^\.param\b.*?\b{re.escape(n)}\s*=\s*(\{{[^}}]*\}}|\S+)', text)):
                return None
            of = value(m[1])
            left = re.sub(rf'(?<![\w.]){re.escape(n)}\b', f'({m[1].strip("{}") if of is None else repr(of)})', left)
    left = re.sub(r'(?<![\w.])[\d.]+(?:e[+-]?\d+)?[a-z]*', lambda m: repr(value(m[0])) if value(m[0]) is not None else 'x', left, flags=re.I)
    return float(eval(left, {'__builtins__': {}})) if re.fullmatch(r'[\d.e+\-*/() ]+', left) else None


def finer(text, by):
    """The same with steps at most span / (1000 * by), or a given limit / by, and tighter tolerances"""
    out = []
    for line in text.split('\n'):
        w = line.split()
        if w and w[0].lower() == '.tran':
            uic = [x for x in w if x.lower() == 'uic']
            n = [number_in(text, x) for x in w[1:] if x.lower() != 'uic']
            if len(n) < 2 or None in n:
                raise Wrong(f'not understood: {line}\n    .tran STEP END [BEGIN [LONGEST STEP]] [uic]')
            n += [0.0] * (3 - len(n))
            most = min(n[3] if len(n) > 3 else n[0], (n[1] - n[2]) / 1000) / by
            line = f'.tran {min(n[0], most):.6g} {n[1]:.9g} {n[2]:.9g} {most:.6g} {" ".join(uic)}'
        out.append(line)
    title, _, rest = '\n'.join(out).partition('\n')
    own = re.search(r'(?im)^\.opt\w*.*reltol', rest)
    return f'{title}\n{"" if own else f".options reltol={1e-3 / 10 ** (by > 1):g}"}\n{rest}'


def answered(text, once=False, **how):
    """(run, the one before with coarser steps or None, {plot: {vector: error}}): two runs, more if they differ. error: `apart` of the last two"""
    last, before, error = run(finer(text, 1), **how), None, {}
    if once:
        return last, None, {}
    for by in (3, 10, 30):
        try:
            new = run(finer(text, by), **how)
        except Wrong:
            if by == 3:
                raise
            break
        before, last, error = last, new, apart(last, new)
        if all(e <= CLOSE for of in error.values() for e in of.values()):
            break
    return last, before, error


def axis_of(plot):
    return next((n for n in ('time', 'frequency') if n in plot), None) or next((n for n in plot if 'sweep' in n), None)


def apart(a, b):
    """{plot: {vector: how far two runs differ, as a share of its swing}}. An edge that comes a little earlier (a thousandth of the time) is no difference"""
    out = {}
    for name, new in b.plots.items():
        old, x = a.plots.get(name), axis_of(new)
        for v in new if old else ():
            if v == x or v not in old:
                continue
            p, q = (np.abs(d[v]) if np.iscomplexobj(d[v]) else d[v] for d in (old, new))
            if not x or len(q) < 2:
                out.setdefault(name, {})[v] = float(abs(p[-1] - q[-1]) / max(abs(q[-1]), 1e-9))
                continue
            swing = max(np.ptp(q), 0.01 * np.max(np.abs(q)))
            grid = np.linspace(np.real(new[x][0]), np.real(new[x][-1]), 8001) if x == 'time' else np.real(new[x])
            p_, q_ = np.interp(grid, np.real(old[x]), p), np.interp(grid, np.real(new[x]), q)
            wide = np.lib.stride_tricks.sliding_window_view(np.pad(q_, 8 if x == 'time' else 0, mode='edge'), 17 if x == 'time' else 1)
            off = max(np.max(p_ - wide.max(axis=1)), np.max(wide.min(axis=1) - p_), abs(p.max() - q.max()), abs(p.min() - q.min()))
            out.setdefault(name, {})[v] = float(off / swing) if swing > 1e-12 else 0.0
    return out


def waves(plot, words):
    """The values of a sum of vectors: v(out), v(a,b), i(V1), v(in)*i(V1), @r1[i]"""
    used = {}

    def take(key):
        if key not in plot:
            raise Wrong(f'there is no {key}. There are: {", ".join(plot)}')
        used[f'_{len(used)}'] = np.real(plot[key]) if not np.iscomplexobj(plot[key]) else np.abs(plot[key])
        return f'_{len(used) - 1}'

    def node(n):
        return '0.0' if n in ('0', 'gnd') else take(n)
    s = re.sub(r'v\(\s*([^(),\s]+)\s*(?:,\s*([^(),\s]+)\s*)?\)', lambda m: f'({node(m[1])}-{node(m[2])})' if m[2] else node(m[1]), words.lower())
    s = re.sub(r'i\(\s*([^()\s]+)\s*\)', lambda m: take(f'{m[1]}#branch'), s)
    s = re.sub(r'@[\w.]+\[\w+\]', lambda m: take(m[0]), s)
    left = re.sub(r'_\d+|abs\(|\d+\.?\d*(e[+-]?\d+)?', '', s)
    if re.search(r'[^\s()+*/-]', left):
        raise Wrong(f'not understood: {words}. Vectors are v(node), v(a,b), i(V1), @r1[i]; between them + - * / and abs()')
    return eval(s, {'__builtins__': {}, 'abs': np.abs}, used) if used else None


def between(t, y, begin, end):
    """The curve from `begin` to `end`, with points at just these times"""
    a, b = max(t[0], t[0] if begin is None else begin), min(t[-1], t[-1] if end is None else end)
    if a >= b:
        raise Wrong(f'nothing between {begin} and {end}; the run has {t[0]:g} to {t[-1]:g}')
    inside = (t > a) & (t < b)
    return np.concatenate(([a], t[inside], [b])), np.concatenate(([np.interp(a, t, y)], y[inside], [np.interp(b, t, y)]))


def over_time(kind, t, y):
    """avg, rms or integral of y over the points t, however they lie"""
    whole = np.trapezoid(y * y if kind == 'rms' else y, t)
    return float(whole if kind == 'integral' else whole / (t[-1] - t[0]) if kind == 'avg' else np.sqrt(whole / (t[-1] - t[0])))


def looked(result, must):
    """(worst value of a condition, where): the value nearest to the limit or farthest past it; of an average the one there is"""
    words, sign, limit, begin, end, _ = must
    if words.lower() in result.measures:
        return result.measures[words.lower()], None
    if re.fullmatch(r'[a-z_]\w*', words, re.I):
        raise Wrong(f'*must {words}: no .meas of that name gave a number')
    over = OVER.match(words)
    for plot in result.plots.values():
        x, y = axis_of(plot), waves(plot, over[2] if over else words)
        y = np.atleast_1d(y)
        if x and len(y) > 1:
            t = np.real(plot[x])
            inside = (t >= (begin if begin is not None else -np.inf)) & (t <= (end if end is not None else np.inf))
            if not inside.any():
                raise Wrong(f'*must {words}: nothing between {begin} and {end}; the run has {t[0]:g} to {t[-1]:g}')
            if over:
                return over_time(over[1].lower(), *between(t, y, begin, end)), None
            k = np.flatnonzero(inside)[(np.argmin if '>' in sign else np.argmax)(y[inside])]
            return float(y[k]), float(t[k])
        return float(y[-1]), None


def holds(worst, sign, limit):
    return worst > limit or sign == '>=' and worst == limit if '>' in sign else worst < limit or sign == '<=' and worst == limit


def corners(text, musts, vary, jobs, start=None, **how):
    """[(values, [worst of each condition])] at the edges. With few tolerances all combinations; else each alone, then for each condition all at their worse end, and
    some by chance, since a worst case needn't lie where the single ones point"""
    names = list(vary)
    nominal = {n: value_of(text, n) for n in names}

    def one(point):
        t = text
        for n, v in {**(start or {}), **{n: v * (start or {}).get(n, 1) for n, v in point.items()}}.items():
            t = replaced(t, n, v)
        try:
            r = run(finer(t, 1), **how)
            return point, [looked(r, m)[0] for m in musts]
        except Wrong as e:
            return point, str(e).split('\n')[0]
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        if len(names) <= CORNERS:
            return list(pool.map(one, [dict(zip(names, c)) for c in itertools.product(*vary.values())])), True
        alone = list(pool.map(one, [{n: v} for n in names for v in vary[n]]))
        found = {(n, v): w for (n, v), (_, w) in zip([(n, v) for n in names for v in vary[n]], alone) if not isinstance(w, str)}
        points = []
        for k, m in enumerate(musts):
            pick = min if '>' in m[1] else max
            points.append({n: pick(vary[n], key=lambda v: found[n, v][k] if (n, v) in found else nominal[n]) for n in names})
        rng = np.random.default_rng(1)
        points += [{n: vary[n][int(rng.integers(2))] for n in names} for _ in range(60)]
        return alone + list(pool.map(one, points)), False


UNITS = ((1e9, 'G'), (1e6, 'M'), (1e3, 'k'), (1, ''), (1e-3, 'm'), (1e-6, 'u'), (1e-9, 'n'), (1e-12, 'p'))


def said(v, digits=4):
    """1.234e-5 -> 12.34u"""
    if v is None:
        return '-'
    if v == 0 or abs(v) < 1e-15:
        return '0'
    f, u = next(((f, u) for f, u in UNITS if abs(v) >= f * 0.99999), UNITS[-1])
    return f'{v / f:.{digits}g}{u}'


def tried(text, musts, vary, tries, jobs, **how):
    """A line for each combination of the values: the worst of each condition at the corners of the tolerances"""
    points = [dict(zip(tries, c)) for c in itertools.product(*tries.values())]
    if len(points) > 200:
        raise Wrong(f'*try: {len(points)} combinations, 200 at most: coarser first, then finer round the best')
    if not musts:
        raise Wrong('*try needs a *must: what makes a value good?')
    rows = []
    for point in points:
        found, _ = corners(text, musts, vary, jobs, point, **how) if vary else ([one_run(text, musts, point, **how)], True)
        good = [w for _, w in found if not isinstance(w, str)]
        worst = [(min if '>' in m[1] else max)(w[k] for w in good) for k, m in enumerate(musts)] if good else []
        ok = len(good) == len(found) and all(holds(w, m[1], m[2]) for w, m in zip(worst, musts))
        rows.append((point, worst, ok))
    head = [*tries, *(f'{m[0]} {m[1]} {said(m[2])}' for m in musts)]
    table = [head] + [[*(said(v) for v in p.values()), *(said(w) + ('' if holds(w, m[1], m[2]) else ' !') for w, m in zip(ws, musts))] if ws else [*(said(v) for v in p.values()), 'RUN FAILED'] for p, ws, _ in rows]
    wide = [max(len(r[k]) for r in table if k < len(r)) for k in range(len(head))]
    return [f'{sum(ok for *_, ok in rows)} of {len(rows)} hold' + (' at all corners of the tolerances' if vary else '') + ('; worst values, ! where one fails:' if musts else ''),
            *('  ' + '  '.join(c.rjust(w) for c, w in zip(r, wide)) + ('   HOLDS' if ok else '') for r, ok in zip(table, [False, *(ok for *_, ok in rows)]))], not any(ok for *_, ok in rows)


def one_run(text, musts, point, **how):
    for n, v in point.items():
        text = replaced(text, n, v)
    try:
        r = run(finer(text, 1), **how)
        return point, [looked(r, m)[0] for m in musts]
    except Wrong as e:
        return point, str(e)


def told(text, wanted=(), png=None, csv=None, once=False, varied=True, jobs=None, begin=None, end=None, **how):
    """What `ks run` says"""
    text, notes = read(text)
    musts, vary, tries = cases(text)
    jobs = jobs or max(1, len(os.sched_getaffinity(0)) // 2)
    if tries:
        lines, bad = tried(text, musts, vary if varied else {}, tries, jobs, **how)
        return [*notes, *lines], bad
    result, before, error = answered(text, once, **how)
    lines = []
    bad = 0
    for m in musts:
        worst, at = looked(result, m)
        off = abs(worst - looked(before, m)[0]) if before else 0
        ok = holds(worst, m[1], m[2])
        word = 'TOO CLOSE TO SAY' if abs(worst - m[2]) <= off else 'HOLDS' if ok else 'FAILS'
        bad += word != 'HOLDS'
        lines.append(f'{word}{" with the values as given" if vary and varied else ""}: {m[0]} {m[1]} {said(m[2])}{f" ({m[5]})" if m[5] else ""}: {"at worst " if at is not None else ""}{said(worst)}{f" at {said(at)}" if at is not None else ""}'
                     + (f', +-{said(off, 3)} by the steps' if off > 1e-3 * abs(worst or 1) else ''))
    if vary and musts and varied:
        points, every = corners(text, musts, vary, jobs, **how)
        broken = [(p, w) for p, w in points if isinstance(w, str)]
        good = [(p, w) for p, w in points if not isinstance(w, str)]
        lines.append(f'tolerances: {", ".join(f"{n} {said(a)}..{said(b)}" for n, (a, b) in vary.items())}; {len(points)} runs, ' + ('all corners' if every else 'each alone, the worst of all together, 60 corners by chance'))
        for k, m in enumerate(musts):
            if not good:
                break
            p, w = (min if '>' in m[1] else max)(good, key=lambda x: x[1][k])
            fails = sum(not holds(x[1][k], m[1], m[2]) for x in good)
            bad += bool(fails)
            lines.append(f'  {"FAILS" if fails else "HOLDS"} at {f"{fails} of " if fails else "all of "}{len(good)}: {m[0]} {m[1]} {said(m[2])}: worst {said(w[k])} with {" ".join(f"{n}={said(v)}" for n, v in p.items())}')
        if broken:
            bad += 1
            lines.append(f'  {len(broken)} RUNS FAILED, the first with {" ".join(f"{n}={said(v)}" for n, v in broken[0][0].items())}: {broken[0][1]}')
    lines += notes
    if before and error:
        most = max((e for of in error.values() for e in of.values()), default=0)
        lines.append(f'settled: with finer steps nothing changes by more than {100 * max(most, 1e-4):.1g} % of its swing' if most <= CLOSE else 'NOT ALL SETTLED, see below: don\'t use those numbers')
    for name, plot in result.plots.items():
        x = axis_of(plot)
        n = len(plot[x]) if x else 1
        lines.append(f'{name}: ' + (f'{n} points, {said(float(np.real(plot[x][0])))} to {said(float(np.real(plot[x][-1])))}' if x else 'one point'))
        chosen = wanted or [f'i({v[:-7]})' if v.endswith('#branch') else v if v.startswith('@') else f'v({v})' for v in plot if v != x and '.' not in v]
        for v in chosen[:40]:
            over = OVER.match(v)
            y = np.atleast_1d(waves(plot, over[2] if over else v if re.search(r'[(@]', v) else f'v({v})'))
            t = np.real(plot[x]) if x else None
            if n > 1 and (begin is not None or end is not None):
                t, y = between(t, y, begin, end)
            if over and n > 1:
                lines.append(f'  {v}: {said(over_time(over[1].lower(), t, y))}')
                continue
            key = next((k for k in plot if v.lower() in (f'v({k})', k, f'i({k[:-7]})')), None)
            e = error.get(name, {}).get(key)
            sure = '' if e is None or e <= CLOSE / 10 else f'   {"NOT SETTLED: " if e > CLOSE else ""}+-{100 * e:.1g} % of its swing by the steps'
            if n > 1:
                lines.append(f'  {v:16} {said(y.min()):>8} at {said(t[y.argmin()]):8} to {said(y.max()):>8} at {said(t[y.argmax()]):8} in the end {said(y[-1])}' + (f', mean {said(over_time("avg", t, y))}, rms {said(over_time("rms", t, y))}' if wanted and x == 'time' else '') + sure)
            else:
                lines.append(f'  {v:16} {said(y[-1])}{sure}')
        if len(chosen) > 40:
            lines.append(f'  and {len(chosen) - 40} more: name those you want')
        if csv:
            keys = [x] * bool(x) + [v for v in chosen if not OVER.match(v)]
            table = np.column_stack([np.real(plot[x])] * bool(x) + [np.atleast_1d(waves(plot, v if re.search(r'[(@]', v) else f'v({v})')) for v in chosen if not OVER.match(v)])
            np.savetxt(csv.replace('.csv', f'-{name}.csv') if len(result.plots) > 1 else csv, table, delimiter=',', header=','.join(map(str, keys)), comments='')
    lines += [f'{k} = {said(v, 5)}' for k, v in result.measures.items()]
    if png and any(axis_of(p) for p in result.plots.values()):
        from .draw import draw
        lines += draw(png, result, wanted, musts)
    return lines, bad
