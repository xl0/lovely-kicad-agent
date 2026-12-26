"""Pins of a design's symbols against KiCad's own library: a second source at hand without a data sheet."""
import glob
import os
import re

from .design import plain_name

STOCK = os.environ.get('KICAD_LIBRARY_DATA') or next((p for p in ('/usr/share/kicad-nightly', '/usr/share/kicad') if os.path.isdir(p + '/symbols')), '')
PIN = re.compile(r'\(pin [a-z_]+ [a-z_]+.*?\(name "([^"]*)".*?\(number "([^"]*)"', re.S)


def symbols(names):
    """{part name: ['Library:Symbol', {number: name}]} of those names that KiCad's libraries have."""
    found = {}
    if not names or not STOCK:
        return found
    wanted = re.compile(r'\n[ \t]*\(symbol "(' + '|'.join(map(re.escape, sorted(names, key=len, reverse=True))) + r')"')
    for path in sorted(glob.glob(f'{STOCK}/symbols/**/*.kicad_sym', recursive=True)):
        with open(path, encoding='utf8') as f:
            text = f.read()
        for m in wanted.finditer(text):
            name, parent = m[1], m[1]
            for _ in range(3):  # one that is derived has its pins in another
                body = block(text, parent)
                up = re.search(r'\(extends "([^"]+)"', body[:400])
                if not up:
                    break
                parent = up[1]
            pins = {num: '' if n == '~' else plain_name(n) for n, num in PIN.findall(body)}
            if pins and not os.path.basename(path).startswith(('Device', 'Simulation')):
                found.setdefault(name, [f'{os.path.basename(path)[:-10]}:{name}', pins])
    return found


def block(text, name):
    """The text of one symbol: from its line to the closing bracket at the same depth."""
    m = re.search(r'\n([ \t]*)\(symbol "' + re.escape(name) + '"', text)
    if not m:
        return ''
    end = text.find(f'\n{m[1]})', m.end())
    return text[m.start():end]


def swapped(mine, theirs):
    """{number: (its name here, its name there)} if the two have the same names at a few places swapped among each other; else nothing: another
    package, or other words."""
    differ = {n: (mine[n], theirs[n]) for n in mine if n in theirs and mine[n] and theirs[n] and mine[n].upper() != theirs[n].upper()}
    here, there = (sorted(v[i].upper() for v in differ.values()) for i in (0, 1))
    return differ if here == there and 2 <= len(differ) <= 4 and set(mine) == set(theirs) else {}
