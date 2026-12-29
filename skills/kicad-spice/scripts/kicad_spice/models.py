"""Makers' models: one cut out of its file with all that it needs, LTspice's extras put into words that ngspice knows, and measured, to hold it against the data sheet.

Out of their files as they are, half of 1500 sampled sub-circuits load; cut out and translated far more: one bad block makes ngspice drop the whole file."""
import re

import numpy as np

from .engine import run
from .netlist import Wrong, value


def text_of(path):
    with open(path, 'rb') as f:
        raw = f.read()
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        t = raw.decode('utf-16', errors='replace')
    else:
        try:
            t = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            t = raw.decode('cp1252', errors='replace')
    if re.search(r'(?im)^\s*(\*\$|\$CDNENCSTART|\* ?Begin: ?LTspice Encrypted|\$CDNENCFINISH)', t) and re.search(r'(?i)cdnenc|encrypted', t):
        raise Wrong(f'{path} is encrypted: only its maker\'s simulator reads it. Ask for a plain one, or build the part from its data sheet')
    return t.replace('\r\n', '\n').replace('\r', '\n').translate({0xb5: 'u', 0x3bc: 'u', 0xa0: ' ', 0x3a9: 'Ohm', 0x2126: 'Ohm', 0xb0: ' ', 0x1a: None, 0: None})


def index(text):
    """({(kind, name): (lines, words above it)} of the outer level, the .param and .func lines there)"""
    joined, above = [], []
    for l in text.split('\n'):
        s = l.strip()
        if s.startswith('+') and joined:
            joined[-1][0] += ' ' + s[1:].split(';')[0].strip()
        elif s.startswith(('*', ';')):
            above.append(s.lstrip('*; '))
        elif s:
            joined.append([re.split(r'\s*;', s)[0], above])
            above = []
    out, loose, open_, depth = {}, [], None, 0
    for l, words in joined:
        w = l.split() or ['']
        k = w[0].lower()
        if k == '.subckt' and len(w) > 1:
            if not depth:
                open_ = (('subckt', w[1].lower()), [l], words)
            else:
                open_[1].append(l)
            depth += 1
        elif k.startswith('.ends') and depth:
            open_[1].append('.ends' if depth == 1 else l)
            depth -= 1
            if not depth:
                out.setdefault(open_[0], open_[1:])
        elif depth:
            open_[1].append(l)
        elif k == '.model' and len(w) > 1:
            out.setdefault(('model', re.split(r'[(\s]', w[1])[0].lower()), ([l], words))
        elif k in ('.param', '.params', '.func'):
            loose.append(re.sub(r'(?i)^\.params', '.param', l))
    return out, loose


def found(path, name):
    """(lines of the model and all it calls for, its first line, words above it, notes)"""
    items, loose = index(text_of(path))
    by = {}
    for (kind, n), v in items.items():
        by.setdefault(n, []).append(v)
    if name.lower() not in by:
        near = [n for _, n in items if name.lower() in n or n in name.lower()][:12]
        raise Wrong(f'no {name} in {path}' + (f'. Like it: {", ".join(near)}' if near else f': it has {", ".join(n for _, n in list(items)[:20])}'))
    want, done, lines = [name.lower()], set(), []
    while want:
        n = want.pop()
        if n in done or n not in by:
            continue
        done.add(n)
        for body, _ in by[n]:
            lines += body
            want += [w for w in re.split(r'[\s(){},=]+', ' '.join(body).lower()) if w in by and w not in done]
    head, words = by[name.lower()][0]
    lines, notes = translated([*loose, *lines])
    return lines, head[0], words, notes


EXTRA = re.compile(r'(?i)\b(rser|lser|rpar|cpar|rlshunt)\s*=\s*(\{[^}]*\}|\S+)')
LABEL = {'d': 'iave|vpk|ipk|mfg|type|pn', 'npn': 'vceo|icrating|mfg|pn', 'vdmos': 'vds|ron|qg|mfg|pn'}    # what LTspice only shows in its list of parts, by kind of model
LABEL |= dict.fromkeys(('pnp', 'njf', 'pjf'), LABEL['npn']) | dict.fromkeys(('nmos', 'pmos'), LABEL['vdmos'])


def translated(lines):
    """LTspice puts resistors and capacitors into other parts (Rser=, Rpar= ...): here they stand as parts of their own. What means nothing here goes, and is told"""
    out, notes, k = [], {}, 0
    for l in lines:
        kind = l[0].lower()
        if kind == '.' and (m := re.match(r'(?i)\.model\s+\S+\s+(\w+)', l)) and (of := LABEL.get(m[1].lower())):
            l = re.sub(rf'(?i)\b(?:{of})\s*=\s*[^\s()]+', '', l)
        if kind in 'rbgi' and (m := re.search(r'(?i)\s(noiseless|load|tripd[vt]\s*=\s*\S+)', l)):
            notes[m[1].split('=')[0].strip()] = 'left out: this source may now also feed, not only draw' if m[1].lower() == 'load' else 'left out'
            l = re.sub(r'(?i)\s(noiseless|load|tripd[vt]\s*=\s*\S+)', '', l)
        if kind in 'clgebi' and (extra := {m[1].lower(): m[2] for m in EXTRA.finditer(l)}):
            w = EXTRA.sub('', l).split()
            k += 1
            a, b, name = w[1], w[2], re.sub(r'\W', '', w[0])
            at = a
            for key, letter in (('rser', 'R'), ('lser', 'L')):
                if key in extra and value(extra[key]) != 0 and kind in 'cl':
                    out.append(f'{letter}{name}x{k}{key} {at} n_{name}{k}{key} {extra[key]}')
                    at = f'n_{name}{k}{key}'
            out.append(' '.join([w[0], at, b, *w[3:]]))
            out += [f'{letter}{name}x{k}{key} {a} {b} {extra[key]}' for key, letter in (('rpar', 'R'), ('rlshunt', 'R'), ('cpar', 'C')) if key in extra and value(extra[key]) != 0]
            notes['Rser, Rpar, Cpar ... of LTspice'] = 'as parts of their own'
            continue
        out.append(l)
    return out, [f'{a}: {b}' for a, b in notes.items()]


def curve(model, circuit, names, **how):
    """Runs `circuit` with the model; {name: value} of the .meas or the last point"""
    r = run('* measured\n' + model + '\n' + circuit, **how)
    plot = next(iter(r.plots.values()))
    return {n: r.measures.get(n, float(np.real(plot[n][-1])) if n in plot else None) for n in names}


def at_level(x, y, level):
    """x where y first passes the level, in between by the logarithm if both are positive"""
    k = np.flatnonzero((y[:-1] - level) * (y[1:] - level) <= 0)
    if not len(k):
        return None
    k = k[0]
    p, q = (np.log(abs(v) + 1e-30) for v in (y[k:k + 2], level)) if level > 0 else (y[k:k + 2], level)
    return float(x[k] + (x[k + 1] - x[k]) * (q - p[0]) / (p[1] - p[0] or 1))


def measured(lines, name, kind, pins, at, how):
    """Numbers that stand in every data sheet"""
    model = '\n'.join(lines)
    sub = any(l.lower().startswith('.subckt') and l.split()[1].lower() == name.lower() for l in lines)
    s = -1 if kind in ('pmos', 'pnp') else 1

    def part(order, *nodes):
        """The part's line with these nodes for the pins named in `order`"""
        if not sub:
            return f'{"D" if kind == "diode" else "Q" if kind in ("npn", "pnp") else "M"}1 {" ".join(nodes)} {name}' if kind in ('diode', 'npn', 'pnp') or 'vdmos' in model.lower() else f'M1 {" ".join(nodes)} {nodes[-1]} {name}'
        return 'X1 ' + ' '.join(nodes[order.index(p)] if p in order else f'open{i}' for i, p in enumerate(pins)) + f' {name}'
    out = []
    if kind in ('nmos', 'pmos'):
        amps = at or 1
        r = run(f'* id-vgs\n{model}\n{part(["d", "g", "s"], "d", "g", "0")}\nVg g 0 0\nVd d 0 {s * 0.0}\nBd d2 0 V=V(g)\nRo d2 0 1meg\n.dc Vg 0 {s * 10} {s * 0.01}\n.end'.replace(f'Vd d 0 {s * 0.0}', 'Vd d g 0'), **how)
        plot = next(iter(r.plots.values()))
        vg = np.linspace(0, 10, len(plot['vd#branch']))
        vth = at_level(vg, np.abs(np.real(plot['vd#branch'])), 250e-6)
        out.append(f'threshold (Vds = Vgs, 250 uA): {f"{s * vth:.2f} V" if vth else "NOT FOUND below 10 V"}')
        for v in (2.5, 4.5, 10):
            on = curve(model, f'{part(["d", "g", "s"], "d", "g", "0")}\nVg g 0 {s * v}\nId 0 d {s * amps}\nRx d 0 1meg\n.op\n.end', ['d'], **how)['d']
            out.append(f'Rds(on) at {s * v:g} V, {amps:g} A: ' + (f'{abs(on) / amps * 1e3:.3g} mOhm' if on is not None and abs(on) < 10 else 'not on'))
        r = run(f'* charge\n{model}\n{part(["d", "g", "s"], "d", "g", "0")}\nIg 0 g DC 0 PULSE(0 {s * 10e-3} 10n 1n 1n 1 2)\nRg g 0 100meg\nVcl cl 0 {s * 12}\nDcl {'g cl' if s > 0 else 'cl g'} DCLAMP\n.model DCLAMP D(RS=0.1)\nVdd dd 0 {s * 20}\nRd dd d {20 / amps}\n.tran 1n 60u\n.end', **how)
        plot = r.plots['tran1']
        coulomb = (plot['time'] - 10e-9) * 10e-3 * 1e9  # nC: it is charged with 10 mA
        full = [at_level(coulomb, np.abs(plot['g']), v) for v in (4.5, 10)]
        falls = [at_level(coulomb, np.abs(plot['d']), v) for v in (18, 2)]
        out.append(f'gate charge, switching {amps:g} A at 20 V: ' + ', '.join(f'{q:.3g} nC to {v} V' if q else f'more than 600 nC to {v} V' for q, v in zip(full, (4.5, 10)))
                   + (f'; while the drain falls (about Qgd) {falls[1] - falls[0]:.3g} nC' if None not in falls else ''))
    elif kind == 'diode':
        for amps in (at,) if at else (1e-3, 10e-3, 0.1, 1):
            v = curve(model, f'{part(["a", "k"], "a", "0")}\nI1 0 a {amps}\nRx a 0 1g\n.op\n.end', ['a'], **how)['a']
            out.append(f'forward volts at {amps:g} A: {v:.3f}')
        r = run(f'* back\n{model}\n{part(["a", "k"], "0", "k")}\nI1 0 k PWL(0 0 1m 1m)\nRx k 0 100meg\nCx k 0 1p\n.tran 1u 1m\n.end', **how)
        out.append(f'backwards at 1 mA: {float(r.plots["tran1"]["k"][-1]):.4g} V' + (' (no breakdown in the model)' if r.plots['tran1']['k'][-1] > 9e4 else ''))
    elif kind in ('npn', 'pnp'):
        for amps in (at,) if at else (1e-3, 10e-3, 100e-3):
            r = run(f'* gain\n{model}\n{part(["c", "b", "e"], "c", "b", "0")}\nVc c 0 {s * 5}\nVb b 0 0\n.dc Vb 0 {s * 1.2} {s * 0.002}\n.end', **how)
            plot = next(iter(r.plots.values()))
            ic, ib = np.abs(np.real(plot['vc#branch'])), np.abs(np.real(plot['vb#branch']))
            v = at_level(np.linspace(0, 1.2, len(ic)), ic, amps)
            k = int(np.argmin(np.abs(ic - amps)))
            out.append(f'at {amps:g} A, 5 V: ' + (f'gain {ic[k] / ib[k]:.0f}, Vbe {s * v:.3f} V' if v else 'not reached at 1.2 V'))
    elif kind == 'opamp':
        v = (at or 5) / 2
        amp = part(['in+', 'in-', 'v+', 'v-', 'out'], 'p', 'm', 'vp', 'vm', 'o')
        rails = f'Vp vp 0 {v}\nVm vm 0 {-v}\nRl o 0 10k'
        r = run(f'* open loop, held at its working point by 1 GH\n{model}\n{amp}\n{rails}\nVin p 0 AC 1\nLfb o m 1g\nCfb m 0 1g\n.ac dec 40 0.1 1g\n.end', **how)
        plot = r.plots['ac1']
        f, g = np.real(plot['frequency']), plot['o']
        one = at_level(np.log10(f), np.abs(g), 1.0) if abs(g[0]) > 1 else None
        phase = np.degrees(np.unwrap(np.angle(g)))
        out.append(f'gain at 0.1 Hz: {20 * np.log10(abs(g[0])):.0f} dB; ' + (f'1 at {10 ** one / 1e6:.3g} MHz, {180 + np.interp(one, np.log10(f), phase) - phase[0]:.0f} degrees left there' if one else 'never above 1: pins in another order?'))
        r = run(f'* follower\n{model}\n{amp.replace(" m ", " o ", 1) if sub else amp}\n{rails}\nVin p 0 0\n.dc Vin {-v} {v} {v / 100}\n.end', **how)
        o, i = np.real(next(iter(r.plots.values()))['o']), np.linspace(-v, v, len(np.real(next(iter(r.plots.values()))['o'])))
        good = np.flatnonzero(np.abs(o - i) < 0.02)
        out.append(f'as a follower on +-{v:g} V, 10k: offset {(o - i)[len(i) // 2] * 1e3:.3g} mV; follows within 20 mV from {i[good[0]]:.2f} to {i[good[-1]]:.2f} V' if len(good) else 'as a follower: DOES NOT FOLLOW')
    return out


KINDS = {'d': 'diode', 'npn': 'npn', 'pnp': 'pnp', 'nmos': 'nmos', 'pmos': 'pmos', 'vdmos': 'nmos'}


def told(path, name=None, kind=None, at=None, out=None, **how):
    if not name:
        items, _ = index(text_of(path))
        subs, plain = [n for k, n in items if k == 'subckt'], [n for k, n in items if k == 'model']
        return [f'{path}: {len(subs)} sub-circuits, {len(plain)} models outside of them', *([f'  sub-circuits: {" ".join(subs[:60])}'] if subs else []), *([f'  models: {" ".join(plain[:60])}'] if plain else [])]
    lines, head, words, notes = found(path, name)
    said = [head if len(head) < 300 else head[:300] + ' ...', *[f'  * {w}' for w in words[-14:] if w and not re.fullmatch(r'[\W_]*', w)]]
    said += [f'translated: {n}' for n in notes]
    if out:
        with open(out, 'w') as f:
            f.write(f'* {name}, cut out by ks model\n' + '\n'.join(lines) + '\n')
        said.append(f'{out}: for .include, {len(lines)} lines')
    pins = []
    if kind:
        kind, _, p = kind.lower().partition(':')
        pins = p.split(',') if p else []
    elif head.lower().startswith('.model'):
        w = re.split(r'[(\s]+', head)
        kind = KINDS.get(w[2].lower() if len(w) > 2 else '')
        kind = 'pmos' if w[2].lower() == 'vdmos' and re.search(r'(?i)\bpchan\b', head) else kind
    if head.lower().startswith('.subckt'):
        n = len([w for w in re.split(r'(?i)\sparams:', head)[0].split()[2:] if '=' not in w])
        if not kind:
            r = run(f'* loads\n{chr(10).join(lines)}\nX1 {" ".join(f"p{i}" for i in range(n))} {name}\n' + '\n'.join(f'R{i} p{i} 0 100k' for i in range(n)) + '\nVt t 0 1\nRt t p0 1meg\n.op\n.end', **how)
            return [*said, f'ngspice takes it and finds a working point. What is it? --as nmos:d,g,s (its {n} pins in the order above) measures it']
        if len(pins) != n:
            raise Wrong(f'{name} has {n} pins: {head}\n--as {kind}:... needs a name for each, in that order; any name for one that is left open')
    if not kind:
        return [*said, 'nothing is measured for this kind']
    return [*said, f'measured, to compare with the data sheet (27 degrees):', *(f'  {l}' for l in measured(lines, name, kind, pins, float(value(at)) if at else None, how))]
