"""Numbers with units out of the words of a value, a field, a query or a distributor's attribute.
`ohms`, `farads` and `rating` are those of kicad-review's design.py."""
import re

UNITS = {'f': 1e-15, 'p': 1e-12, 'n': 1e-9, 'u': 1e-6, 'µ': 1e-6, 'μ': 1e-6, 'm': 1e-3, 'r': 1, 'k': 1e3, 'M': 1e6, 'g': 1e9, '': 1}
CHIPS = ('01005', '0201', '0402', '0603', '0805', '1206', '1210', '1218', '1808', '1812', '2010', '2220', '2512')


def scale(prefix):
    return UNITS[prefix if prefix in 'mM' else prefix.lower()]


def number(text, pattern):
    """The number in a value: all of it ('5K1 1%') or, in names like R0402_10K_1%, the only word of it that is one with a unit."""
    def of(word, bare):
        m = re.match(pattern, word)
        if not m or m[3] and (not m[2] or '.' in m[1] or ',' in m[1]) or not m[2] and not bare:
            return None
        return float(f'{m[1]}.{m[3]}' if m[3] else m[1].replace(',', '.')) * scale(m[2])
    text = (text or '').strip()
    first = of(re.split(r'[\s/;_%(±]', text)[0], True) if text.split('_')[0] not in CHIPS else None
    if first is not None:
        return first
    found = {v for w in re.split(r'[\s/;_]', text) if w not in CHIPS and (v := of(w, False)) is not None}
    return found.pop() if len(found) == 1 else None


def ohms(text):
    """'5K1', '100R', '470', '0R05', '10mΩ', '100kR' -> ohms. None if the text is not surely a resistance."""
    return number(text, r'^(\d+(?:[.,]\d+)?)(m(?=Ω|[Oo]hm|$)|[RrkKMG]?)(\d*)(?:Ω|[Oo]hms?|(?<=[kKM])R)?$')


def farads(text):
    return number(text, r'^(\d+(?:[.,]\d+)?)([pPnNuUµμ])(\d*)[Ff]?(?:_\w+)?$')


def henries(text):
    return number(text, r'^(\d+(?:[.,]\d+)?)([pnuµμm])(\d*)H$')


def hertz(text):
    m = re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s?([kKmMgG])[Hh][Zz]', text or '')
    return float(m[1]) * {'k': 1e3, 'm': 1e6, 'g': 1e9}[m[2].lower()] if m else None


def rating(text):
    """The volts that stand in a capacitor's value or a field: '22uF/25V' -> 25."""
    found = {float(f'{a}.{b or 0}') for a, b in re.findall(r'(?<![\d.A-Za-z+])(\d+)(?:[.,](\d+))?\s?V(?:DC)?(?![\dA-Za-z])', text or '')}
    found |= {float(f'{a}.{b}') for a, b in re.findall(r'(?<![\d.A-Za-z+])(\d)V(\d)(?![\dA-Za-z])', text or '')}
    return found.pop() if len(found) == 1 else None


def percent(text):
    """'±1%', '5 %' -> 1.0; None for '-20%~+80%' or two that differ."""
    if '~' in (text or ''):
        return None
    found = {float(a) for a in re.findall(r'(\d+(?:\.\d+)?)\s?%', text or '')}
    return found.pop() if len(found) == 1 else None


def watts(text):
    """'100mW', '1/16W', '0.25W' -> W"""
    found = set()
    for a, b, m in re.findall(r'(?<![\d.])(\d+(?:\.\d+)?)(?:/(\d+))?\s?(m?)W(?![a-zA-Z])', text or ''):
        found.add(float(a) / float(b or 1) * (1e-3 if m else 1))
    return found.pop() if len(found) == 1 else None


def amperes(text):
    m = re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s?([mu]?)A(?![a-zA-Z])', text or '')
    return float(m[1]) * {'': 1, 'm': 1e-3, 'u': 1e-6}[m[2]] if m else None


DIELECTRIC = re.compile(r'(?<![A-Z0-9])(C0G|COG|NP0|NPO|X5R|X6S|X6T|X7R|X7S|X7T|X8R|X8L|Y5V|Z5U)(?![A-Z0-9])', re.I)
# class 2: (lowest °C, highest °C, most the capacitance moves over them in %)
CLASS2 = {'X5R': (-55, 85, 15), 'X6S': (-55, 105, 22), 'X6T': (-55, 105, 33), 'X7R': (-55, 125, 15), 'X7S': (-55, 125, 22), 'X7T': (-55, 125, 33),
          'X8R': (-55, 150, 15), 'X8L': (-55, 150, 40), 'Y5V': (-30, 85, 82), 'Z5U': (10, 85, 56)}


def dielectric(text):
    m = DIELECTRIC.search(text or '')
    return m and {'COG': 'C0G', 'NP0': 'C0G', 'NPO': 'C0G'}.get(m[1].upper(), m[1].upper())


def dielectric_does(has, asked):
    """Whether a capacitor of dielectric `has` does where `asked` was: at least as wide in temperature and as steady."""
    if has == asked or has == 'C0G':
        return True
    if has not in CLASS2 or asked not in CLASS2:
        return False
    (lo, hi, move), (l2, h2, m2) = CLASS2[has], CLASS2[asked]
    return lo <= l2 and hi >= h2 and move <= m2


def eng(v, unit=''):
    for size, name in ((1e9, 'G'), (1e6, 'M'), (1e3, 'k'), (1, ''), (1e-3, 'm'), (1e-6, 'u'), (1e-9, 'n'), (1e-12, 'p')):
        if abs(v) >= size * 0.9999:
            return f'{v / size:.6g}{name}{unit}'
    return f'{v:g}{unit}'


def same(a, b):
    return abs(a - b) <= 1e-3 * max(abs(a), abs(b))
