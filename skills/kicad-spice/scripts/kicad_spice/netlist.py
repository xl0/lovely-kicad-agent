"""A netlist as lines, and what ngspice would misread in it without a word."""
import re

NUMBER = re.compile(r'([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)([a-z%]*)$', re.I)
SCALE = {'t': 1e12, 'g': 1e9, 'meg': 1e6, 'k': 1e3, 'mil': 25.4e-6, 'm': 1e-3, 'u': 1e-6, 'n': 1e-9, 'p': 1e-12, 'f': 1e-15, 'a': 1e-18}
NODES = {'r': 2, 'c': 2, 'l': 2, 'v': 2, 'i': 2, 'd': 2, 'b': 2, 'f': 2, 'h': 2, 'q': 3, 'j': 3, 'z': 3, 'e': 4, 'g': 4, 's': 4, 't': 4, 'w': 2}  # how many of the words after a part's name are nodes
ODD = {'µ': 'u', 'μ': 'u', 'Ω': '', 'Ω': '', '\xa0': ' ', '\u2212': '-'}


class Wrong(Exception):
    """The netlist, the model or the run is at fault; the text says how"""


def value(word):
    """A number as ngspice reads it: 4.7k -> 4700. None if it is none."""
    m = NUMBER.match(word)
    if not m:
        return None
    unit = m[2].lower()
    return float(m[1]) * next((SCALE[k] for k in ('meg', 'mil', *(k for k in SCALE if len(k) == 1)) if unit.startswith(k)), 1)


def lines_of(text):
    """[(number, line)]: continued ones joined, comments at the end of a line cut off; whole comments stay"""
    out = []
    for i, line in enumerate(text.split('\n'), 1):
        line = line.rstrip()
        if line.lstrip().startswith('+') and any(not l.startswith('*') for _, l in out):
            at = next(k for k in range(len(out) - 1, -1, -1) if not out[k][1].startswith('*'))
            line = re.split(r'\s;|\s\$\s|\s//', line)[0].lstrip()[1:]
            out[at] = (out[at][0], f'{out[at][1]} {line.strip()}')
        elif line.strip():
            out.append((i, line.strip() if line.lstrip().startswith('*') else re.split(r'\s*;|\s\$\s|\s//', line)[0].strip()))
    return [(i, l) for i, l in out if l]


def nodes_of(line):
    """The nodes that a part's line names"""
    words = re.sub(r'\(\s*([^()=]*?)\s*\)', r' \1 ', line).split() if line[0].lower() in 'xeg' and '=' not in line.split('(')[0] and 'poly' not in line.lower() else line.split()
    kind = words[0][0].lower()
    if kind == 'x':
        plain = [w for w in re.sub(r'\s*=\s*', '=', ' '.join(words)).split() if '=' not in w and w.lower() != 'params:']
        return plain[1:-1]
    if kind == 'm':
        plain = [w for w in words if '=' not in w]
        return plain[1:-1][:4]
    if kind in 'eg' and len(words) > 3 and re.match(r'(poly|value|table|vol|cur|laplace)\b', words[3], re.I):
        return words[1:3]
    return words[1:1 + NODES.get(kind, 0)]


def read(text):
    """The text as ngspice should get it, and notes on what is odd. What would come out wrong without a word raises Wrong."""
    for a, b in ODD.items():
        text = text.replace(a, b)
    text = text.replace('\r\n', '\n').strip('\n')
    first = text.split('\n', 1)[0].strip()
    faults, notes = [], []
    if block := re.search(r'(?ims)^\s*\.control\s*$(.*?)^\s*\.endc\s*$', text):  # a script for ngspice's own window: what it is to simulate is kept
        commands = [l.strip() for l in block[1].split('\n') if l.strip()]
        kept = ['.' + l for l in commands if re.match(r'(?i)(tran|ac|dc|op|meas\w*|options?)\b', l)]
        left = sorted({l.split()[0] for l in commands} - {l[1:].split()[0] for l in kept} - {'set', 'run', 'plot'})
        text = text[:block.start()] + '\n'.join(kept) + text[block.end():]
        notes.append(f'the .control block: {"; ".join(kept) or "nothing"} taken from it' + (f', LEFT OUT: {", ".join(left)}' if left else ''))
    if not re.match(r'\*|\.title\b', first, re.I):
        faults.append(f'line 1 is the title and never part of the circuit: "{first}". Put a comment there: * what this is')
    names, places, inside = {}, {}, 0
    for i, line in lines_of(text)[0 if faults else 1:]:
        if line.startswith('*'):
            continue
        low = line.lower()
        if low.startswith('.'):
            inside += low.startswith('.subckt') - low.startswith('.ends')
            if low.startswith(('.tran', '.ac', '.dc', '.param')):
                faults += [f'line {i}: {f}' for w in re.split(r'[\s=,()]+', line)[1:] for f in misread(w, '')]
            continue
        words = line.split()
        kind = low[0]
        if not inside:
            if low.split()[0] in names:
                faults.append(f'line {i}: {words[0]} is there twice, line {names[low.split()[0]]} too: capitals make no difference')
            names[low.split()[0]] = i
            for n in nodes_of(line):
                places.setdefault(n.lower(), []).append(words[0])
        for w in words[3:] if kind in 'rclvi' else [w.split('=', 1)[1] for w in words if '=' in w]:
            for part in re.split(r'[=(){}]+', w):
                faults += [f'line {i}: {f}' for f in misread(part, kind)]
        if kind in 'rcl' and len(words) > 4 and NUMBER.match(words[3]) and re.fullmatch(r'[a-zµ]+', words[4], re.I) and words[4].lower() in (*SCALE, 'ohm', 'f', 'h', 'uf', 'nf', 'pf', 'uh', 'nh', 'mh'):
            faults.append(f'line {i}: a blank between number and unit: "{words[3]} {words[4]}"')
        if kind == 'c' and re.search(r'(?i)\bq\s*=', line) and re.search(r'(?i)\bic\s*=', line):
            faults.append(f'line {i}: ngspice passes over IC= at a capacitor with Q=. Write .ic v({words[1]})=... in a line of its own')
        if kind == 'b' and re.search(r'[/-]\s*\{[^{}]*[-+*/][^{}]*\}', line):
            faults.append(f'line {i}: ngspice pastes the text in {{ }} as it stands, so a/{{b*c}} becomes a/b*c. Write a/({{b*c}})')
    if places and not {'0', 'gnd'} & set(places):
        faults.append('no node is called 0: that is ground, and the simulator needs one')
    asked = {n for m in re.finditer(r'(?i)\bv\(\s*([^(),\s]+)\s*(?:,\s*([^(),\s]+)\s*)?\)', '\n'.join(l for _, l in lines_of(text) if not l.startswith('*'))) for n in (m[1].lower(), (m[2] or '').lower())}
    for n, at in places.items():
        if len(at) == 1 and n not in ('0', 'gnd') and n not in asked:
            notes.append(f'NODE {n} HAS ONE CONNECTION, {at[0]}: misspelt, or meant to be open?')
    if faults:
        raise Wrong('\n'.join(dict.fromkeys(faults)))
    return text, notes


def misread(word, kind):
    """What ngspice would take this value for, if not for what a person means"""
    word = word.strip()
    if m := re.fullmatch(r'(\d+)([rkmunpfg]|meg)(\d+)([a-z]*)', word, re.I):
        if not (m[2].lower() == 'e'):
            unit = '' if m[2].lower() == 'r' else 'Meg' if m[2] == 'M' else m[2]
            return [f'"{word}" is read as {m[1]}{"" if m[2].lower() == "r" else m[2]}: write {m[1]}.{m[3]}{unit}']
    if re.fullmatch(r'\d+,\d+[a-z]*', word, re.I) and kind in 'rcl':
        return [f'"{word}": the decimal sign is a point']
    if re.fullmatch(r'[\d.]+M([^eEiI].*)?', word):
        return [f'"{word}" is {value(word):g}, as M is milli here: write Meg for a million, m for a thousandth']
    if kind == 'c' and re.fullmatch(r'[\d.]+F', word, re.I):
        return [f'"{word}" is {value(word):g} F, as F is femto here: write the number alone']
    return []


def replaced(text, name, new):
    """The netlist with another value for a .param, or if there is none of that name for a part"""
    out, done, param = [], 0, re.search(rf'(?im)^\.param\b.*\b{re.escape(name)}\s*=', text)
    for line in text.split('\n'):
        words = line.split()
        if words and words[0].lower() == '.param' and (m := re.search(rf'(?i)(\b{re.escape(name)}\s*=\s*)([^\s=]+)', line)):
            line, done = line[:m.start(2)] + f'{new:.9g}' + line[m.end(2):], done + 1
        elif words and not param and words[0].lower() == name.lower():
            k = next((k for k in range(3, len(words)) if value(words[k]) is not None), None)
            if k is None:
                raise Wrong(f'*vary {name}: its line has no plain number: {line}')
            words[k], done = f'{new:.9g}', done + 1
            line = ' '.join(words)
        out.append(line)
    if done != 1:
        raise Wrong(f'*vary {name}: {"no part or .param of that name" if not done else "there more than once"}')
    return '\n'.join(out)


def value_of(text, name):
    for line in text.split('\n'):
        words = line.split()
        if words and words[0].lower() == '.param' and (m := re.search(rf'(?i)\b{re.escape(name)}\s*=\s*([^\s=]+)', line)):
            return value(m[1])
    for line in text.split('\n'):
        words = line.split()
        if words and words[0].lower() == name.lower():
            return next((value(w) for w in words[3:] if value(w) is not None), None)
    raise Wrong(f'*vary {name}: no part or .param of that name')
