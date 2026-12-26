"""`kb find`: what is asked, as numbers, and the parts that do it, the best first."""
import re
import textwrap
from dataclasses import dataclass, field

from . import package, spec
from .data import KIND, age, count, key, price

CERAMIC = 'Multilayer Ceramic Capacitors MLCC - SMD/SMT'
# words that say which parts are meant
CLASSES = {'resistor': 'R', 'res': 'R', 'capacitor': 'C', 'cap': 'C', 'mlcc': 'C', 'ceramic': 'C', 'inductor': 'L', 'bead': 'bead', 'ferrite': 'bead',
           'led': 'led', 'crystal': 'xtal', 'xtal': 'xtal', 'oscillator': 'osc', 'osc': 'osc', 'tcxo': 'osc',
           'diode': 'diode'}
FORMS = {'tantalum': 'Tantalum', 'electrolytic': 'Electrolytic', 'polymer': 'Polymer', 'film': 'Film', 'tht': 'Through Hole', 'shunt': 'Shunt'}
# as people say it: as the data have it
ALIASES = {'usb-c': 'type-c', 'usbc': 'type-c'}
RATED = ('R', 'C', 'L', 'bead')    # the kinds whose volts are a number of their own
COLOURS = ('red', 'green', 'blue', 'yellow', 'white', 'orange', 'amber')


@dataclass
class Query:
    cls: str = ''
    value: float = None
    volts: float = None
    tol: float = None
    diel: str = None
    watts: float = None
    amps: float = None
    package: str = None
    form: str = None    # tantalum, electrolytic, ...
    colour: str = None
    words: list = field(default_factory=list)

    def said(self):
        unit = {'R': 'Ω', 'C': 'F', 'L': 'H', 'bead': 'Ω at 100 MHz', 'xtal': 'Hz', 'osc': 'Hz'}
        out = []
        if self.value is not None:
            out.append(spec.eng(self.value, unit.get(self.cls, '')))
            if self.cls in ('xtal', 'osc'):
                out.append('oscillators (with a supply)' if self.cls == 'osc' else 'crystals ("oscillator" for those with a supply)')
        elif self.cls:
            out.append({'R': 'resistors', 'C': 'capacitors', 'L': 'inductors', 'bead': 'ferrite beads', 'led': 'LEDs', 'xtal': 'crystals', 'osc': 'oscillators', 'diode': 'diodes'}[self.cls])
        for value, text in ((self.volts, '≥{:g} V' if self.cls in RATED else 'supply {:g} V' if self.cls == 'osc' else '"{:g}V" in the description'), (self.tol, '±{:g} % or closer'), (self.diel, '{} or better'), (self.amps, '≥{:g} A'),
                            (self.package, '{}'), (self.form, '{}'), (self.colour, '{}')):
            if value:
                out.append(text.format(value))
        if self.watts:
            out.append(f'≥{spec.eng(self.watts, "W")}')
        if self.words:
            out.append('words: ' + ' '.join(self.words))
        return ', '.join(out)


def parse(text):
    q = Query()
    rest = []
    for w in re.split(r'[\s,;]+', text.strip()):
        low = w.lower()
        if not w:
            continue
        if low in FORMS:
            q.form = FORMS[low]
            q.cls = q.cls or ('R' if low in ('shunt',) else 'C' if low in ('tantalum', 'electrolytic', 'polymer', 'film') else q.cls)
        elif low in CLASSES:
            q.cls = q.cls if q.cls == 'osc' and CLASSES[low] == 'xtal' else CLASSES[low]    # a "crystal oscillator" is one
        elif low in COLOURS:
            q.colour = low
        elif '@' in w and spec.ohms(w.split('@')[0]) is not None:
            q.cls, q.value = 'bead', spec.ohms(w.split('@')[0])
            if w.split('@')[1].lower() != '100mhz':
                raise ValueError('beads are compared at 100 MHz only')
        elif re.fullmatch(r'(01005|0201|0402|0603|0805|1206|1210|1218|1808|1812|2010|2220|2512)', w) or package.parse(w).get('fam'):
            q.package = w
        elif re.fullmatch(r'\d+(\.\d+)?[Vv](DC)?|\d[Vv]\d', w):
            q.volts = spec.rating(w.upper())
        elif re.fullmatch(r'±?\d+(\.\d+)?%', w):
            q.tol = spec.percent(w)
        elif spec.DIELECTRIC.fullmatch(w):
            q.diel = spec.dielectric(w)
        elif re.fullmatch(r'\d+(\.\d+)?(/\d+)?m?W', w):
            q.watts = spec.watts(w)
        elif re.fullmatch(r'\d+(\.\d+)?[mu]?A', w):
            q.amps = spec.amperes(w)
        elif spec.hertz(w) is not None and re.fullmatch(r'[\d.]+\s?[kMG]Hz', w, re.I):
            q.cls, q.value = 'osc' if q.cls == 'osc' else 'xtal', spec.hertz(w)
        else:
            rest.append(w)
    # a value: with its unit, or bare where the kind is said
    for w in rest[:]:
        cls, v = None, None
        if (x := spec.henries(w)) is not None:
            cls, v = 'L', x
        elif re.search(r'\d[pnuµμm]?F$|\d[pnuµ]\d*$|\d[pnuµ]$', w) and (x := spec.farads(w)) is not None:
            cls, v = 'C', x
        elif q.cls in ('R', 'bead') and spec.ohms(w) is not None:
            cls, v = q.cls, spec.ohms(w)
        elif not q.cls and re.search(r'\d[RrkKM](\d*)(Ω|ohms?)?$|(Ω|ohms?)$', w) and (x := spec.ohms(w)) is not None:
            cls, v = 'R', x
        if v is not None and q.value is None and (not q.cls or q.cls == cls):
            q.cls, q.value = cls, v
            rest.remove(w)
    q.words = [ALIASES.get(w.lower(), w) for w in rest]
    if q.cls in ('xtal', 'osc') and not q.package:    # '3215', '5032': sizes of crystals in mm (a coil's '4020' is 4x4x2)
        for w in q.words:
            if re.fullmatch(r'(1610|2012|2016|2520|3215|3225|4025|5032|6035|7050)', w):
                q.package = f'SMD{w}'
                q.words.remove(w)
                break
    return q


def supply(p):
    """(lowest, highest) supply volts of an oscillator, from its description ('1.8V~3.3V', '3.3V'); None if it says none."""
    m = re.search(r'(?<![\d.])(\d+(?:\.\d+)?)V(?:~(\d+(?:\.\d+)?)V)?(?![\w.])', p['descr'] or '')
    return m and (float(m[1]), float(m[2] or m[1]))


def conditions(q):
    """[(name, test of a part)]: what has to hold. A part whose data do not say a thing does not have it."""
    out = []
    if q.package:
        cache = {}

        def fit(p):
            if p['pkg'] not in cache:
                cache[p['pkg']] = package.fits(p['pkg'], q.package)[0] in ('yes', 'probable')
            return cache[p['pkg']]
        out.append(('package', fit))
    if q.volts and q.cls in RATED:
        out.append(('volts', lambda p: p['volts'] is not None and p['volts'] >= q.volts))
    if q.volts and q.cls == 'osc':
        out.append(('supply', lambda p: (r := supply(p)) is not None and r[0] <= q.volts <= r[1]))
    if q.tol is not None:
        out.append(('tolerance', lambda p: p['tol'] is not None and p['tol'] <= q.tol))
    if q.diel:
        out.append(('dielectric', lambda p: p['diel'] is not None and spec.dielectric_does(p['diel'], q.diel)))
    if q.watts:
        out.append(('power', lambda p: p['watts'] is not None and p['watts'] >= q.watts * 0.98))
    if q.amps:
        out.append(('current', lambda p: p['amps'] is not None and p['amps'] >= q.amps))
    if q.colour:
        out.append(('colour', lambda p: q.colour in (p['colour'] or p['descr']).lower()))
    return out


def kind_of_part(q):
    """The test of what sort of thing it is: not one of the conditions to drop."""
    if q.form:
        return lambda p: q.form in p['sub']
    if q.cls == 'C' and not q.words:
        return lambda p: p['sub'] == CERAMIC
    if q.cls == 'R':
        return lambda p: 'Through Hole' not in p['sub']
    return lambda p: True


def pool(parts, q):
    if q.cls and q.value is not None:
        found = parts.of_value(q.cls, q.value)
        words = [w.lower() for w in q.words]
        return [p for p in found if all(w in f'{p["mfr"]} {p["maker"]} {p["descr"]}'.lower() for w in words)]
    words = q.words or [w for w in (q.form, q.colour, q.cls == 'led' and 'LED') if w]
    if not words:
        return []
    named = parts.named(words[0]) if len(words) == 1 else []
    if named:
        return named
    found = parts.with_words(words)
    if q.volts and q.cls not in RATED + ('osc',):    # "LDO 3.3V": the volts of a part that is no R, C or L are one of its words
        found = [p for p in found if re.search(rf'(?<![\d.]){q.volts:g}V(?![\d])', p['descr'])]
    return [p for p in found if not q.cls or p['cls'] == q.cls]


def maker(p):
    return (p['maker'] or '').split('(')[0].strip()[:24]


def numbered(parts, q, found):
    """For a query that is a part number: those of `found` with that very number, the first listed (lowest C number: mostly
    the maker whose number it is, which the data do not say) before the others, which keep their order. None otherwise."""
    if q.cls or len(q.words) != 1 or not (exact := [p for p in found if p['key'] == key(q.words[0])]):
        return None
    first = min(exact, key=lambda p: p['lcsc'])
    return [first] + [p for p in exact if p is not first] + [p for p in found if p not in exact]


def search(parts, q, need=1, basic=False, extra=()):
    """(the parts that fit, best first; {condition: how many would fit without it} if none does)."""
    found = [p for p in pool(parts, q) if kind_of_part(q)(p)]
    tests = conditions(q) + list(extra) + ([('basic or preferred only', lambda p: p['basic'] > 0)] if basic else [])
    good = [p for p in found if all(t(p) for _, t in tests)]

    def rank(p):
        v = package.fits(p['pkg'], q.package)[0] if q.package else 'yes'
        return (p['stock'] < max(10 * need, 100), p['diel'] in ('Y5V', 'Z5U'), v != 'yes', -p['basic'], price(p, need) or 1e9, -p['stock'])
    good.sort(key=rank)
    without = {}
    if not good:
        for i, (name, _) in enumerate(tests):
            n = sum(all(t(p) for j, (_, t) in enumerate(tests) if j != i) for p in found)
            if n:
                without[name] = n
    return good, without


# named properties that tell little when picking
PASSED_OVER = re.compile(r'Features|Temperature|^Number|Configuration|PSRR|Power Supply Rejection|Noise|standby|Quiescent', re.I)


def specs(p, named=None):
    """What the data say of a part, in a few words; `named`: its properties, for a part that is no R, C, L and the like."""
    unit = {'R': 'Ω', 'C': 'F', 'L': 'H', 'bead': 'Ω@100MHz', 'xtal': 'Hz', 'osc': 'Hz'}
    if p['cls'] not in unit or p['value'] is None:
        short = re.search(r'\(([A-Z]{2,})\)', p['sub'])
        said = []
        for name, value in (named or {}).items():
            item = f'{name} {value}'
            if value not in ('', '-') and not PASSED_OVER.search(name) and len(', '.join([*said, item])) <= 110:
                said.append(item)
        text = ', '.join(said) or textwrap.shorten(p['descr'].removesuffix(' ROHS').replace(p['sub'], '').replace(p['pkg'], ''), 100, placeholder=' ...')
        return f'{p["pkg"]} {short[1] if short else p["sub"]}: {text or "nothing said"}'
    out = [spec.eng(p['value'], unit[p['cls']])]
    out += [f'{p["volts"]:g}V' if p['volts'] else '', p['diel'] or '', f'±{p["tol"]:.2g}%' if p['tol'] is not None else '',
            spec.eng(p['watts'], 'W') if p['watts'] else '', spec.eng(p['amps'], 'A') if p['amps'] else '', p['pkg']]
    if p['cls'] == 'C' and p['sub'] != CERAMIC:
        out.append(p['sub'])
    if p['cls'] == 'osc':
        volts = supply(p)
        out.append(f'oscillator, supply {"~".join(f"{v:g}" for v in dict.fromkeys(volts))} V' if volts else 'oscillator, supply not said')
    return ' '.join(x for x in out if x)


def line(p, need=1, named=None):
    unit = price(p, need)
    return (f'C{p["lcsc"]}  {p["mfr"]} ({maker(p) or "maker not named"})  {specs(p, named)}  {KIND[p["basic"]]}  '
            f'{"no price" if unit is None else f"${unit:.4g}"}  stock {count(p["stock"])} ({age(p)} d old)')
