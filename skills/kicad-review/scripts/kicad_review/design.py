"""The design as `read.py` wrote it, with what follows from it: which nets are ground or a supply and of how many volts, what
a value or a part number says, what hangs on a net."""
import json
import math
import re

GROUND = re.compile(r'(GND|VSS|EARTH|CHASSIS)|^0V$', re.I)
SUPPLY = re.compile(r'^[+-]\d|^\+|^-\d|(^|_)(V(CC|DD|BUS|BAT|BATT|IN|OUT|SYS|EE|PP|REF|MOT|S|DDA|DDIO|CCA|CCIO|CCB)|PWR|VBAT|AVDD|DVDD|AVCC|DVCC|IOVDD)($|[\d_+-])|(^|_)P?\d+V\d*($|_)', re.I)
VOLTS = re.compile(r'(?<![\dA-Z.,])([+-]?)P?(\d+)(?:V(\d+)|[.,p](\d+)V|V)(?!\d)', re.I)
ABOUT = re.compile(r'(^|[_~{ ])n?(EN|ENABLE|PG|PGOOD|PWRGD|ON|OFF|OK|BAD|DET|DETECT|MON|SENSE|SNS|FB|LED|FLT|FAULT|OC|CTRL|SW|BOOT|DIV|ADC|TP|BUT|BTN|BUTTON|KEY|PHASE|BOOT|BST|LX|VDRV|DRV)\d*($|[_} ])|\dV?PG$|\dV\d*[_ ]V[A-Z{]+\}?$', re.I)  # a signal about a supply, or what a converter named after its volts has at a pin (12V_VDD)
SIZE = {'0100', '0201', '0402', '0603', '0805', '1206', '1210', '1218', '1812', '2010', '2512'}


def natural(text):
    return [int(p) if p.isdigit() else p for p in re.split(r'(\d+)', text)]


def last(net):
    """A net's name without its sheet."""
    return net.replace('{slash}', '|').split('/')[-1].replace('|', '/')


def plain_name(name):
    """A pin's name without KiCad's subscripts: 'V_{CCA}' -> 'VCCA'"""
    return re.sub(r'[_^]\{([^}]*)\}', r'\1', name)


def is_ground(net):
    return bool(net) and not net.startswith('Net-(') and bool(GROUND.search(last(net)))


def volts_in(name):
    """What a net's name says: +3V3 -> 3.3, 12V_IN -> 12, -5V -> -5; None if nothing, or if it says two things."""
    if name.startswith('Net-(') or ABOUT.search(last(name)) or re.search(r'\dV?\s?[-/]\s?\d', last(name)):
        return None
    found = {(-1 if sign == '-' else 1) * float(f'{a}.{b or c or 0}') for sign, a, b, c in VOLTS.findall(last(name).replace('_', ' '))}
    return found.pop() if len(found) == 1 else None


UNITS = {'p': 1e-12, 'n': 1e-9, 'u': 1e-6, 'µ': 1e-6, 'μ': 1e-6, 'm': 1e-3, 'r': 1, 'k': 1e3, 'M': 1e6, 'g': 1e9, '': 1}


def number(text, pattern):
    """The number in a value: all of it ('5K1 1%') or, in names like R0402_10K_1%, the only word of it that is one with a unit."""
    def of(word, bare):
        m = re.match(pattern, word)
        if not m or m[3] and (not m[2] or '.' in m[1] or ',' in m[1]) or not m[2] and not bare:
            return None
        return float(f'{m[1]}.{m[3]}' if m[3] else m[1].replace(',', '.')) * UNITS[m[2] if m[2] in 'mM' else m[2].lower()]
    text = (text or '').strip()
    first = of(re.split(r'[\s/;_%(±]', text)[0], True) if text.split('_')[0] not in SIZE else None
    if first is not None:
        return first
    found = {v for w in re.split(r'[\s/;_]', text) if w not in SIZE and (v := of(w, False)) is not None}
    return found.pop() if len(found) == 1 else None


def ohms(text):
    """'5K1', '5.1k 1%', '100R', '470', '0R05', '10mΩ', 'R0402_10K_1%' -> ohms. None if the text is not surely a resistance."""
    return number(text, r'^(\d+(?:[.,]\d+)?)(m(?=Ω|[Oo]hm)|[RrkKMG]?)(\d*)(?:Ω|[Oo]hms?|(?<=[kKM])R)?$')


def farads(text):
    return number(text, r'^(\d+(?:[.,]\d+)?)([pPnNuUµμ])(\d*)[Ff]?$')


def rating(text):
    """The volts that stand in a capacitor's value or a field: '22uF/25V' -> 25."""
    found = {float(f'{a}.{b or 0}') for a, b in re.findall(r'(?<![\d.A-Za-z])(\d+)(?:[.,](\d+))?\s?V(?:DC)?(?![\dA-Za-z])', text or '')}
    found |= {float(f'{a}.{b}') for a, b in re.findall(r'(?<![\d.A-Za-z])(\d)V(\d)(?![\dA-Za-z])', text or '')}
    return found.pop() if len(found) == 1 else None


def eng(v, unit=''):
    for size, name in ((1e6, 'M'), (1e3, 'k'), (1, ''), (1e-3, 'm'), (1e-6, 'u'), (1e-9, 'n'), (1e-12, 'p')):
        if abs(v) >= size * 0.9999:
            return f'{v / size:.4g}{name}{unit}'
    return f'{v:g}{unit}'


# Part numbers that say the value: series of makers whose code is published in their data sheets.
# Each gives (kind, value, volts or None, size in inches or None).
MURATA_V = {'0E': 2.5, '0G': 4, '0J': 6.3, '1A': 10, '1C': 16, '1E': 25, 'YA': 35, '1V': 35, '1H': 50, '2A': 100, '2D': 200, '2E': 250, '2W': 450, '2J': 630, '3A': 1000, '3D': 2000}
MURATA_S = {'03': '0201', '15': '0402', '18': '0603', '21': '0805', '31': '1206', '32': '1210', '43': '1812'}
SAMSUNG_V = dict(R=4, Q=6.3, P=10, O=16, A=25, L=35, B=50, C=100, D=200, E=250, G=500, H=630, I=1000, J=2000, K=3000)
SAMSUNG_S = {'03': '0201', '05': '0402', '10': '0603', '21': '0805', '31': '1206', '32': '1210'}
YAGEO_V = {'4': 4, '5': 6.3, '6': 10, '7': 16, '8': 25, 'G': 35, '9': 50, '0': 100}
KEMET_V = {'9': 6.3, '8': 10, '4': 16, '3': 25, '6': 35, '5': 50, '1': 100, '2': 200}
AVX_V = {'4': 4, '6': 6.3, 'Z': 10, 'Y': 16, '3': 25, 'D': 35, '5': 50, '1': 100, '2': 200}
METRIC = {'0603': '0201', '1005': '0402', '1608': '0603', '2012': '0805', '3216': '1206', '3225': '1210', '4532': '1812'}


def pico(code):
    """'104' -> 100 nF, '4R7' -> 4.7 pF"""
    if 'R' in code:
        return float(code.replace('R', '.')) * 1e-12
    return int(code[:2]) * 10 ** int(code[2]) * 1e-12 if code[2] != '9' else int(code[:2]) * 0.1e-12


def four(code):
    """'2492' -> 24.9 k, '510J' -> 51, '0103' -> 10 k"""
    return int(code[:3]) * 10.0 ** (-'_JKL'.index(code[3]) if code[3] in 'JKL' else int(code[3]))


def from_part_number(text):
    """[(kind 'R' or 'C', value, volts, size, the part number)] for each known one in a text (a value, a field, a link)."""
    t, found = (text or '').upper(), []

    def add(pattern, make):
        for m in re.finditer(r'(?<![A-Z0-9])' + pattern, t):
            try:
                found.append((*make(m), re.match(r'[A-Z0-9.\-]+', t[m.start():])[0]))
            except (KeyError, ValueError):  # looks like the series, but is none of its codes
                pass
    size = r'(0100|0201|0402|0603|0805|1206|1210|1218|2010|2512)'
    code = r'(\d+R\d*|\d*R\d+|\d+K\d*|\d+M\d*)'
    add(rf'(?:RC|AC|RT|AA){size}[BDFJ][RKS]-?(?:07|7W|7T|10|13)?{code}L', lambda m: ('R', ohms(m[2]), None, m[1]))
    add(rf'CRCW{size}{code}[FJ]K', lambda m: ('R', ohms(m[2]), None, m[1]))
    add(rf'RMCF{size}[FJ][TG]{code}', lambda m: ('R', ohms(m[2]), None, m[1]))
    add(rf'{size}W[A-Z0-9][FJD](\d{{3}}[\dJKL])T', lambda m: ('R', four(m[2]), None, m[1]))
    add(r'ERJ-?(?:1G|2G|3G|6G|8G|2RK|3EK|6EN|8EN|P)[A-Z]*?[FD](\d{4})[A-Z]', lambda m: ('R', four(m[1]), None, None))
    add(r'ERJ-?(?:2GE|3GE|6GE|8GE)Y?J(\d)(\d)(\d)[A-Z]', lambda m: ('R', int(m[1] + m[2]) * 10.0 ** int(m[3]), None, None))
    three = r'(\d{3}|\dR\d)'
    add(rf'CL(03|05|10|21|31|32)[A-Z]{three}[A-Z]([RQPOALBCDEGHIJK])[A-Z0-9]', lambda m: ('C', pico(m[2]), SAMSUNG_V[m[3]], SAMSUNG_S[m[1]]))
    add(rf'G[RC][MTJ](03|15|18|21|31|32|43)[A-Z0-9][A-Z0-9]{{2}}(\d[A-Z]|YA){three}[A-Z]', lambda m: ('C', pico(m[3]), MURATA_V[m[2]], MURATA_S[m[1]]))
    add(rf'C[CQ]{size}[A-Z][RKPQ](?:X7R|X5R|NPO|NP0|Y5V|X7S|X6S)([04-9G])[A-Z]{{2}}{three}', lambda m: ('C', pico(m[3]), YAGEO_V[m[2]], m[1]))
    add(rf'C(0603|1005|1608|2012|3216|3225|4532)(?:X7R|X5R|C0G|X7S|X6S|X7T|NP0)(\d[A-Z]){three}[A-Z]', lambda m: ('C', pico(m[3]), MURATA_V[m[2]], METRIC[m[1]]))
    add(rf'C{size}[CXST]{three}[A-Z]([1-689])[A-Z]', lambda m: ('C', pico(m[2]), KEMET_V[m[3]], m[1]))
    add(rf'{size}([46ZY3D512])[ACDGWZ]{three}[JKMGF]AT', lambda m: ('C', pico(m[3]), AVX_V[m[2]], m[1]))
    add(rf'{size}(?:B|X|CG|N|F)(\d{{3}}|\dR\d)[JKMGCDZ](\dR\d|\d\d[0-3])[NC]T', lambda m: ('C', pico(m[2]), float(m[3].replace('R', '.')) if 'R' in m[3] else int(m[3][:2]) * 10.0 ** int(m[3][2]), m[1]))
    # what LCSC's old links say themselves: ..._100pF-101-5-50V_C106200.html, ..._5-1KR-5101-1_C105872.html
    add(r'(\d{3})-\d{1,2}-(\d+)V_C\d+', lambda m: ('C', pico(m[1]), float(m[2]), None))
    add(r'(\d{4})-\d_C\d+', lambda m: ('R', four(m[1]), None, None))
    return [f for f in found if f[1] is not None]


class Design:
    """`parts` {ref: dict as in read.py, with `ref`, `kind` (letters of the reference)}, `nets` {name: [(ref, pin dict)]} without parts that
    are not populated, `volts` {net: V} by name or as the person said (`said`), `board` as in read.py or None. `carried`: of `notes.carried`, before what `notes` say."""

    def __init__(self, data, notes=None, carried=({}, (), (), ())):
        self.data, self.parts, self.board = data, data['parts'], data.get('board')
        self.notes = notes or {}
        self.nets, self.out = {}, []
        for ref, p in self.parts.items():
            p['ref'], p['kind'] = ref, re.match(r'[A-Za-z]*', ref)[0].upper()
            p['pins'].sort(key=lambda q: natural(q['num']))
            for q in p['pins']:
                q['name'] = plain_name(q['name'])
                if q['net'] and not p['dnp']:
                    self.nets.setdefault(q['net'], []).append((ref, q))
        short = {}  # {name without its sheet: the nets of that name}
        for net in {q['net'] for p in self.parts.values() for q in p['pins'] if q['net']}:
            short.setdefault(last(net), []).append(net)
        self.short = short
        by_power, self.judged, self.skipped, self.power = carried  # judged: nets whose copper `kp power` judges; skipped: names; power: lines to tell
        old = self.notes.get('supplies', {})
        self.supplies = old | {net: old.get(net, old.get(last(net), {})) | new for net, new in by_power.items()}
        self.volts = {}
        for net in self.nets:
            said = self.supplies.get(net) or self.supplies.get(last(net)) or {}
            v = said.get('volts', volts_in(net))
            if v is not None and not is_ground(net) and ('volts' in said or self.feeds(net)):
                self.volts[net] = v
        self.rails = self.links()
        for net, rail in self.rails.items():  # what the name of one of them says holds for all, unless two say different things
            found = {self.volts[n] for n in rail if n in self.volts}
            if net not in self.volts and len(found) == 1:
                self.volts[net] = found.pop()
        self.pads = {}
        if self.board:
            for ref, f in self.board['footprints'].items():
                for q in f['pads']:
                    self.pads.setdefault((ref, q['num']), []).append(q)

    def links(self):
        """{net: [nets that are one supply with it, itself too]} for supplies in several pieces: joined by 0 ohm (up to 1), beads and fuses. A pin tied to
        a supply that way is no piece of it: a piece has a supply pin or a capacitor to ground. Nor is what a regulator gives by its pin alone,
        without a chip that takes its supply there."""
        group = {}
        for ref, p in self.parts.items():
            ends = [q['net'] for q in p['pins']]
            if p['dnp'] or len(ends) != 2 or not all(ends) or any(map(is_ground, ends)) or not (p['kind'] in ('FB', 'F') or p['kind'] == 'R' and (r := ohms(p['value'])) is not None and r <= 1):
                continue
            one, two = (group.get(n, {n}) for n in ends)
            for n in (both := one | two):
                group[n] = both
        rails = {}
        for net, nets in group.items():
            pieces = [n for n in nets if any(q['type'] in ('power_input', 'power_output') for _, q in self.nets[n]) or
                      not ABOUT.search(last(n)) and any(far and is_ground(far) for _, _, far in self.capacitors(n))]
            on = [(r, q['type']) for n in pieces for r, q in self.nets[n]]
            if net in pieces and (any(self.named(n) for n in pieces) or any(k == 'power_output' and any(j == 'power_input' and s != r for s, j in on) for r, k in on)):
                rails[net] = sorted(pieces, key=lambda n: (n.startswith('Net-('), n not in self.volts, len(last(n)), n))
        return rails

    def name(self, net):
        """A net as it is told: without its sheet, unless several sheets have one of that name."""
        return last(net) if len(self.short.get(last(net), [])) < 2 else net.replace('{slash}', '/')

    def of_name(self, name):
        """The nets that a name means, with its sheet or without."""
        return [n for n in self.nets if name in (n, last(n), self.name(n))]

    def piece(self, net):
        """The first net of the supply that this one is a piece of: the one to call it by."""
        return self.rails.get(net, [net])[0]

    def said(self, net):
        """What the person said of a supply, by the name of any piece of it."""
        return next((s for n in [net, *self.rails.get(net, [])] if (s := self.supplies.get(n) or self.supplies.get(last(n)))), {})

    def feeds(self, net):
        """Whether a net with volts in its name is a supply, and no signal of that level (SCL_1V8): it begins with them or with a word for a supply,
        or has a supply pin or a capacitor to ground on it."""
        return bool(re.match(r'[+-]|P?\d+V|P?\d+[.,]\d+V|V(CC|DD|BUS|IN|BAT)|(A|D|IO)V[CD]', last(net), re.I)) or any(
            q['type'] in ('power_input', 'power_output') or self.parts[r]['kind'] == 'C' and len(self.parts[r]['pins']) == 2 and is_ground(self.other(r, net) or '') for r, q in self.nets[net])

    def supply(self, net):
        """Named like a supply, wired to at least two supply pins, or one with such a net."""
        return net in self.rails or self.named(net)

    def named(self, net):
        return bool(net) and not is_ground(net) and not ABOUT.search(last(net)) and (net in self.volts or volts_in(net) is None and not net.startswith('Net-(') and bool(SUPPLY.search(last(net))) or
                                                     sum(q['type'] == 'power_input' for _, q in self.nets.get(net, [])) > 2)

    def joined(self, net):
        """The nets that are one with it for slow signals: through resistors up to 100 ohms."""
        found, left = {net}, [net]
        while left:
            for _, v, far in self.resistors(left.pop()):
                if v is not None and v <= 100 and far and far not in found and not is_ground(far) and not self.supply(far):
                    found.add(far)
                    left.append(far)
        return found

    def other(self, ref, net):
        """The net at the other end of a two-pin part; None if it has not two."""
        ends = [q['net'] for q in self.parts[ref]['pins']]
        if len(ends) != 2 or net not in ends:
            return None
        return ends[1] if ends[0] == net else ends[0]

    def resistors(self, net, dnp=False):
        """[(ref, ohms or None, the net at the other end)] of the resistors on a net."""
        return [(r, ohms(self.parts[r]['value']), self.other(r, net)) for r, _ in self.nets.get(net, [])
                if self.parts[r]['kind'] == 'R' and len(self.parts[r]['pins']) == 2]

    def capacitors(self, net):
        return [(r, farads(self.parts[r]['value']), self.other(r, net)) for r, _ in self.nets.get(net, [])
                if self.parts[r]['kind'] == 'C' and len(self.parts[r]['pins']) == 2]

    def distance(self, a, b, net):
        """mm between the nearest pads of two parts on a net (`a` may be (ref, pad number)); None if they are not on the board."""
        one, two = ([q['at'] for q in self.board['footprints'].get(r, {'pads': []})['pads'] if q['net'] == net and (n is None or q['num'] == n)]
                    for r, n in (a if isinstance(a, tuple) else (a, None), (b, None))) if self.board else ([], [])
        return min((math.dist(p, q) for p in one for q in two), default=None)


    def way(self, ref, num, cap, net):
        """How far a capacitor is from a pin: (mm that count, mm in a straight line, [mm along the copper, vias, layers of filled areas on the way] or None),
        or None if they are not on the board. Along the copper counts, where it leads there; by a plane or another filled area only within 20 mm: beyond, the plane is no longer
        next to nothing. Then, and where no copper leads there yet, the straight line counts."""
        straight = self.distance((ref, num), cap, net)
        if straight is None:
            return None
        way = self.board.get('ways', {}).get(f'{ref}.{num}', {}).get(cap)
        return (way[0] if way and not (way[2] and straight > 20) else straight), straight, way

    def places(self, ref):
        """{place 1, 2, 3 of a SOT-23 or the like, as its data sheet numbers the leads: the pad's number there ('' if it has none)}: by where the pads
        are, as some footprints number them by function. Nothing for other footprints."""
        f = self.board and self.board['footprints'].get(ref)
        if not f or len(f['pads']) != 3 or not re.search(r'SOT.?(23|323|523|723|346|416)(?!\d)(?!-?[4-8])|SC.?(70|59|75)(?!\d)(?!-?[4-8])|TO.?236', f['lib'].split(':')[-1], re.I):
            return {}
        # lead 3 is alone on its side: as far from one of the others as from the other
        spread = lambda i: abs(math.dist(f['pads'][i]['at'], f['pads'][(i + 1) % 3]['at']) - math.dist(f['pads'][i]['at'], f['pads'][(i + 2) % 3]['at']))
        third, second = sorted(range(3), key=spread)[:2]
        if spread(third) > 0.05 or spread(second) < 0.1:
            return {}
        p3, a, b = (f['pads'][i] for i in (third, (third + 1) % 3, (third + 2) % 3))
        turn = (b['at'][0] - a['at'][0]) * (p3['at'][1] - a['at'][1]) - (b['at'][1] - a['at'][1]) * (p3['at'][0] - a['at'][0])
        if (turn > 0) != (f['side'] == 'back'):  # seen from above, y down: 1, 2, 3 go round against the clock
            a, b = b, a
        return {'1': a['num'], '2': b['num'], '3': p3['num']}


def load(path, notes=None):
    with open(path) as f:
        return Design(json.load(f), notes)
