"""A piece of the open design as a netlist: resistors, capacitors, coils with their values, all else named with its pins, for the agent to put a model or a source there"""
import json
import os
import re
import subprocess

from .netlist import SCALE, Wrong

KC = os.environ.get('KICAD_KC') or os.path.join(os.path.dirname(os.path.realpath(__file__)), '../../../kicad/scripts/kc')
ESR = 'a capacitor of 10 uF and more needs its series resistance and what is left of it at these volts: from its data sheet'
PLAIN = re.compile(r'(\d+(?:[.,]\d+)?)\s*(p|n|u|µ|μ|m|k|K|M|G|R|r|Ω|Ω)?(\d+)?\s*(?:ohms?|Ω|Ω|F|H)?(?=$|[\s/,;_(])')


def number(text, kind):
    """'4k7' or '4.7k 1%' or '100n/16V' -> '4.7k' as ngspice reads it. None if it says no value."""
    m = PLAIN.match(text.strip())
    if not m or m[3] and not m[2]:
        return None
    unit = {'µ': 'u', 'μ': 'u', 'K': 'k', 'M': 'Meg' if kind == 'R' else 'm', 'R': '', 'r': '', 'Ω': '', 'Ω': '', None: ''}.get(m[2], m[2])
    if kind != 'R' and not unit and float(m[1].replace(',', '.')) >= 1:
        return None  # "100" for a capacitor: of what?
    return m[1].replace(',', '.') + (f'.{m[3]}' if m[3] else '') + unit


def node(net, names):
    """A net's name as a node: without the characters that ngspice splits at. Ground is 0"""
    if net in names:
        return names[net]
    if re.fullmatch(r'(?i)/?(.*/)?(gnd|vss|0v|earth|pgnd|agnd|dgnd)', net):
        names[net] = '0'
    else:
        n = re.sub(r'^\+', '', net.rsplit('/', 1)[-1]) if net and not net.startswith('Net-(') else net
        n = re.sub(r'^Net-\((.*)\)$', r'\1', n)
        n = re.sub(r'\W+', '_', n.lower()).strip('_') or 'n'
        if n[0].isdigit() and n in ('0',):
            n = 'n0'
        while n in names.values():
            n += '_'
        names[net] = n
    return names[net]


def told(refs, project, out):
    done = subprocess.run([KC, *(['-p', project] if project else []), 'py', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'parts_of.py')], capture_output=True, text=True)
    try:
        design = json.loads(done.stdout.strip().split('\n')[-1])
    except (ValueError, IndexError):
        raise Wrong(f'kc gave no design: {(done.stderr or done.stdout).strip()[-400:]}') from None
    parts, every = design['parts'], {n for p in design['parts'].values() for _, n in p['pins'].values()}
    picked, nets = [], []
    for r in refs:
        if r in parts:
            picked.append(r)
        elif found := [n for n in every if n == r or n.rsplit('/', 1)[-1] == r]:
            nets += found
        else:
            raise Wrong(f'no part or net {r} in the {design["source"]}')
    # A net brings what hangs on it; of parts with more than two nets only what is asked for by name
    picked += [r for r, p in parts.items() if r not in picked and any(n in nets for _, n in p['pins'].values())]
    names, lines, others, hints, inside = {}, [], [], [], {}
    for r in sorted(picked, key=lambda r: (re.sub(r'\d', '', r), int(re.sub(r'\D', '', r) or 0))):
        p = parts[r]
        on = list(dict.fromkeys(n for _, n in p['pins'].values() if n))
        kind = re.match(r'[A-Za-z]+', r)[0].upper()
        kind = {'FB': 'L'}.get(kind, kind)
        v = number(p['value'], kind) if kind in ('R', 'C') or kind == 'L' and not r.startswith('FB') else None
        if v and len(on) == 2:
            v = '1m' if float(re.match(r'[\d.]+', v)[0]) == 0 else v  # 0 Ohm: the simulator wants some
            lines.append(f'{r} {node(on[0], names)} {node(on[1], names)} {v}')
            for n in on:
                inside.setdefault(n, []).append(r)
            size = re.fullmatch(r'([\d.]+)(u|m)', v)
            if kind == 'C' and size and float(size[1]) * SCALE[size[2]] >= 9.9e-6:
                hints.append(r)
        elif len(on) > 1:
            others.append(f'* {r} {p["value"]}: ' + ', '.join(f'{k}{f" {a}" if a and a != k and a != "~" else ""} = {node(n, names)}' for k, (a, n) in list(p['pins'].items())[:40] if n and not n.startswith('unconnected')))
    if not lines and not others:
        raise Wrong('nothing of these has two nets')
    text = [f'* {" ".join(refs)}, from the {design["source"]} of {os.path.basename(project or "the open project")}', *lines]
    if others:
        text += ['* not in it, put a source, a load or a model there (ks model):', *others]
    ends = [f'{node(n, names)} ({n})' for n, at in inside.items() if names.get(n) != '0' and len(at) == 1]
    if ends:
        text.append(f'* open ends: {", ".join(ends)}')
    text += ['*.tran 1u 10m', '*must v(...) > ... : words', '.end']
    said = [f'{len(lines)} parts with values, {len(others)} that need a model or a source']
    if hints:
        said.append(f'{", ".join(hints)}: {ESR}')
    if out:
        with open(out, 'w') as f:
            f.write('\n'.join(text) + '\n')
        return [out, *said]
    return [*text, '', *said]
