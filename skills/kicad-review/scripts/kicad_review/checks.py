"""What a script can decide about a design. Each check yields (level, check, who, text), level one of
  fault   true by the design's own data alone, and wrong unless somebody meant it
  odd     a true difference or gap, where only a person or a data sheet can say whether it matters
  number  worked out, to be held against a data sheet
`check:who` ('value:C53') is the same from one review to the next: what the person has accepted goes by it. Places with one text are
told together. A check that is not sure says nothing. DNP parts count as not there."""
import collections
import math
import re

from . import geometry, library
from .design import eng, farads, from_part_number, is_ground, last, natural, ohms, rating, volts_in

CHECKS = []
ORDER = re.compile(r'(?<![A-Z0-9])C\d{3,9}(?!\d)')
CHIP = ('U', 'IC')


def check(f):
    CHECKS.append(f)
    return f


def run(d):
    """[(level, check, [who], text)], faults first."""
    found = collections.OrderedDict()
    for f in CHECKS:
        for level, name, who, text in f(d):
            whos = found.setdefault((level, name, text), [])
            if who not in whos:
                whos.append(who)
    return sorted(((level, name, sorted(whos, key=natural), text) for (level, name, text), whos in found.items()),
                  key=lambda i: (('fault', 'odd', 'number').index(i[0]), i[1], natural(i[2][0])))


def fitted(d, *kinds):
    return [p for p in d.parts.values() if not p['dnp'] and (not kinds or p['kind'] in kinds)]


def words(name):
    """The functions in a pin's name: '~{TEST}/SDA' -> {'TEST#', 'SDA'}"""
    return {w for w in re.split(r'[/\s,|()]+', re.sub(r'~\{([^}]*)\}', r'\1#', (name or '').replace('{slash}', '/')).upper()) if w}


def volts(v):
    return f'{v:g} V'


def plug(p):
    """A connector, whatever its reference is."""
    return p['kind'] in ('J', 'P', 'CN', 'CON', 'USB') or p['kind'] not in (*CHIP, 'Q', 'R', 'C', 'D', 'L', 'Y', 'JP', 'TP', 'SW', 'F', 'H') and \
        bool(re.search(r'(^|[^A-Z])(CONN|CONNECTOR|HEADER|HDR|JST|USB-?_?[ABC]|JACK|SOCKET|TERMINAL|DSUB|RJ45)', f'{p["lib"]} {p["footprint"]}'.upper()))


def two(p):
    return len(p['pins']) == 2


@check
def values(d):
    """A value against the part number and the order number's link."""
    for p in fitted(d, 'R', 'C'):
        told = (ohms if p['kind'] == 'R' else farads)(p['value']) if two(p) else None
        if told is None:
            continue
        unit = {'R': 'Ω', 'C': 'F'}[p['kind']]
        orders = {o for k, v in p['fields'].items() if re.search('lcsc|jlc|supplier|order', k, re.I) for o in ORDER.findall(v)}
        for name, text in [*p['fields'].items(), ('data sheet link', p['datasheet'])]:
            link = set(ORDER.findall(text)) if name == 'data sheet link' else set()
            says = {(v, number) for k, v, _, _, number in from_part_number(text) if k == p['kind'] and (abs(v - told) > 0.03 * told if told else v > 0)}
            if not says:
                continue
            v, number = min(says, key=lambda s: -len(s[1]))
            if link and orders and not link & orders:
                yield 'odd', 'value', p['ref'], (f'value {p["value"]}, order number {", ".join(sorted(orders))}, but the data sheet link is that of another part, '
                                                 f'{", ".join(sorted(link))} ({number}: {eng(v, unit)}): which one is meant?')
            else:
                yield 'fault', 'value', p['ref'], f'{p["value"]} by its value, {eng(v, unit)} by its {name} ({number})' + (f', which is what order number {", ".join(sorted(orders))} buys' if link & orders else '')


@check
def sizes(d):
    """The size in the part number against the footprint."""
    for p in fitted(d, 'R', 'C'):
        foot = p['footprint'].split(':')[-1]
        on = set(re.findall(r'(?<!\d)(0201|0402|0603|0805|1206|1210|1812|2010|2512)(?!\d)(?!_?Metric)', foot))
        for name, text in p['fields'].items():
            for kind, _, _, size, number in from_part_number(text):
                if len(on) == 1 and size and kind == p['kind'] and size not in on:
                    yield 'fault', 'size', p['ref'], f'footprint {foot}, but {name} {number} is a {size} part'


def rated(p):
    """(volts, where it says so): the lowest of what value, fields and part numbers say."""
    found = [(rating(p['value']), 'value')] + [(rating(v), k) for k, v in p['fields'].items() if re.search('volt|rating', k, re.I)]
    found += [(v, number) for t in (*p['fields'].values(), p['datasheet']) for k, _, v, _, number in from_part_number(t) if k == 'C']
    return min(((float(v), w) for v, w in found if v), default=(None, None))


@check
def ratings(d):
    """A capacitor's volts against those of its net."""
    for p in fitted(d, 'C'):
        if not two(p):
            continue
        a, b = (0 if is_ground(q['net']) else d.volts.get(q['net']) for q in p['pins'])
        v, where = rated(p)
        if a is None or b is None or not v:
            continue
        on = abs(a - b)
        net = d.name(next((q['net'] for q in p['pins'] if not is_ground(q['net'])), ''))
        if v < on:
            yield 'fault', 'rating', p['ref'], f'{p["value"]} is rated {volts(v)} ({where}), and {net} is {volts(on)}'
        elif v < 1.25 * on:
            yield 'odd', 'rating', p['ref'], f'rated {volts(v)} on {net} of {volts(on)}: under 25 % to spare'


@check
def rating_unsaid(d):
    """Where the volts of the net are not known, the lowest ratings on it: the net may have no more."""
    for net in d.nets:
        big = any((v or 0) >= 0.9e-6 for _, v, far in d.capacitors(net) if far and is_ground(far))
        if net not in d.volts and not is_ground(net) and (d.supply(net) or big):
            found = sorted((v, r) for r, _, far in d.capacitors(net) if far and is_ground(far) and (v := rated(d.parts[r])[0]))
            silent = [r for r, _, far in d.capacitors(net) if far and is_ground(far) and not rated(d.parts[r])[0]]
            least = next((v for word, v in (('VBUS', 5), ('BAT', 4.2)) if word in last(net).upper()), None)  # USB; a lithium cell, the usual battery
            low = [r for v, r in found if least and v < least]
            if low:
                yield 'odd', 'rating', low[0], f'rated {volts(found[0][0])} on {d.name(net)}, which by its name has {volts(least)} or more ({"USB" if least == 5 else "a full lithium cell"}); is that so here?'
            if found or silent:
                yield 'number', 'net_volts', d.name(net), 'volts not known; ' + ', '.join(
                    ([f'capacitors rated from {volts(found[0][0])} ({found[0][1]})'] if found else []) + ([f'without a rating: {" ".join(sorted(silent, key=natural)[:8])}'] if silent else []))


POLAR = {'A': 'A', 'ANODE': 'A', '+': 'A', 'K': 'K', 'C': 'K', 'CATHODE': 'K', 'KATHODE': 'K', '-': 'K'}


def ends(p):
    """{'A': pin, 'K': pin} of a diode, LED or electrolytic whose two pins say which is which. In KiCad's polarised capacitors (C_Polarized, CP) they
    have no names: pin 1 is the plus."""
    if not two(p) or p['kind'] in ('R', 'L', 'J', 'U', 'IC', 'P', 'SW', 'LS', 'BZ', 'M'):
        return {}
    if re.match(r'(C_Polarized|CP\d?)(_|$)', p['lib'].split(':')[-1]) and {(q['num'], q['name']) for q in p['pins']} == {('1', ''), ('2', '')}:
        return {'A' if q['num'] == '1' else 'K': q for q in p['pins']}
    found = {POLAR.get(q['name'].upper()): q for q in p['pins']}
    return found if set(found) == {'A', 'K'} else {}


def is_led(p):
    return bool(re.search(r'(^|[^A-Z])LED', f'{p["lib"]} {p["footprint"]} {p["ref"]} {p["description"]}'.upper()))


def sign(d, net):
    """1 if a net is surely above ground, -1 if it may be below, 0 if nothing tells."""
    v = d.volts.get(net)
    if v is not None:
        return 1 if v > 0 else -1
    name, pins = last(net).upper(), [(d.parts[r], q) for r, q in d.nets.get(net, [])]
    if re.search(r'^-|VEE|VSS|VAA|NEG|MINUS|V-|CAP-|_N$', name) and not net.startswith('Net-(') or any(re.match(r'V-|VEE|VSS|CAP-|C-', q['name'].upper()) for _, q in pins):
        return -1
    plus = re.match(r'\+|P?V(CC|DD|BUS|IN|BAT|PP|SYS|MOT)', name) or any(p['kind'] in CHIP and (VCC_PIN.match(q['name'].upper()) or q['name'].upper() == 'VI') for p, q in pins)
    return 1 if plus else 0


@check
def reversed_parts(d):
    """By the nets: an LED that can't light, a diode that shorts a supply, an electrolytic the wrong way round."""
    def through(net, ref):
        """A net, or what one resistor leads to from it if that and `ref` are all there is on it."""
        on = [r for r, _ in d.nets.get(net, []) if r != ref]
        return d.other(on[0], net) if len(on) == 1 and d.parts[on[0]]['kind'] == 'R' else net
    for p in fitted(d):
        e = ends(p)
        if not e or not e['A']['net'] or not e['K']['net']:
            continue
        a, k = e['A']['net'], e['K']['net']
        if is_led(p):
            a, k = through(a, p['ref']), through(k, p['ref'])
            if a and k and is_ground(a) and d.volts.get(k, 1) > 0 or a and d.volts.get(k, 0) > 0 and d.volts.get(a, d.volts[k]) <= d.volts[k]:
                yield 'fault', 'reversed', p['ref'], f'LED with its anode towards {d.name(a)} and its cathode towards {d.name(k)}: it never lights'
        elif p['kind'] in ('C', 'CP'):
            low, high = 0 if is_ground(a) else d.volts.get(a), d.volts.get(k)
            if low is not None and high is not None and not is_ground(k) and low < high or is_ground(a) and not is_ground(k) and sign(d, k) > 0:
                yield 'fault', 'reversed', p['ref'], f'{p["value"]} (polarised) has its + on {d.name(a)} and its - on {d.name(k)}' + (f' ({volts(high)})' if high else '') + ': the wrong way round'
            elif is_ground(a) and not is_ground(k) and sign(d, k) == 0:
                yield 'odd', 'reversed', p['ref'], f'{p["value"]} (polarised) has its + on {d.name(a)} and its - on {d.name(k)}: right only if that net is below ground'
        elif p['kind'] in ('D', 'ZD', 'TVS') and is_ground(k) and d.volts.get(a, 0) > 1:
            yield 'fault', 'reversed', p['ref'], f'{p["value"]} has its anode on {d.name(a)} ({volts(d.volts[a])}) and its cathode on {d.name(k)}: it conducts and shorts the supply'


def printed(footprint, one, two):
    """mm of silkscreen nearer to each of two pads. The mark makes the print at one end longer than at the other."""
    (x1, y1), (x2, y2) = one['at'], two['at']
    n = math.dist((x1, y1), (x2, y2)) ** 2
    ink = [0, 0]
    for line in footprint['silk']:
        for a, b in zip(line, line[1:]):
            parts = max(1, int(math.dist(a, b) / 0.05))
            for i in range(parts):
                x, y = (a[j] + (b[j] - a[j]) * (i + 0.5) / parts for j in (0, 1))
                ink[((x - x1) * (x2 - x1) + (y - y1) * (y2 - y1)) / n > 0.5] += math.dist(a, b) / parts
    return ink


@check
def marks(d):
    """Where the print of a polarised part's own footprint is heavier, for the agent to hold against the part's drawing."""
    for p in fitted(d):
        e = ends(p)
        on = d.board and d.board['footprints'].get(p['ref'])
        pads = {q['num']: q for q in on['pads']} if on else {}
        if not e or len(pads) != 2 or {e['A']['num'], e['K']['num']} != set(pads) or on['lib'].split(':')[0] in ('LED_THT', 'LED_SMD', 'Diode_THT', 'Diode_SMD', 'Capacitor_THT', 'Capacitor_SMD', 'Capacitor_Tantalum_SMD'):
            continue
        a, k = printed(on, pads[e['A']['num']], pads[e['K']['num']])
        end = 'plus' if p['kind'] in ('C', 'CP') else 'anode'
        other = 'minus' if end == 'plus' else 'cathode'
        side = f'longer at the {end if a > k else other}' if max(a, k) > 1.1 * min(a, k) else 'the same at both ends (no mark, or a sign: look)'
        yield 'number', 'mark', p['ref'], f'{on["lib"].split(":")[-1]}: {end} at pad {e["A"]["num"]}, {other} at pad {e["K"]["num"]}; the print is {side}'


@check
def footprint_polarity(d):
    """The symbol's pin numbers against the footprint: KiCad's own footprints of these names have the cathode (or +) at pad 1."""
    for p in fitted(d):
        e, foot = ends(p), p['footprint'].split(':')[-1]
        plus = p['kind'] in ('C', 'CP')
        on = d.board and d.board['footprints'].get(p['ref'])
        if not e or not on or not re.match(r'CP1?_' if plus else r'(D|LED)_', foot) or on['lib'].split(':')[-1] != foot:
            continue
        stock = on['lib'].split(':')[0] in ('LED_THT', 'LED_SMD', 'Diode_THT', 'Diode_SMD', 'Capacitor_THT', 'Capacitor_SMD', 'Capacitor_Tantalum_SMD')
        pads = {q['num']: q for q in on['pads']}
        if set(pads) != {'1', '2'} or {e['A']['num'], e['K']['num']} != {'1', '2'}:
            continue
        # Of a footprint that is only named like one of KiCad's: only with the mark at pad 1
        ink = printed(on, pads['1'], pads['2'])
        if (stock or ink[0] > 1.1 * ink[1]) and e['K' if plus else 'A']['num'] == '1':
            yield 'fault', 'polarity', p['ref'], (f'in the symbol {p["lib"].split(":")[-1]} pin 1 is the {"minus" if plus else "anode"}, but pad 1 of the footprint {foot} is the '
                                                  f'{"plus" if plus else "cathode"}: fitted by the mark on the board it sits the wrong way round')


@check
def like_library(d):
    """The pin numbers of a symbol against KiCad's own symbol of the same name, where a few are swapped."""
    named = {}
    for p in fitted(d):
        letters = ''.join(sorted(q['name'].upper() for q in p['pins']))
        own = any(''.join(sorted(w)) == letters for w in re.findall(r'[A-Z]{3}$', p['footprint'].upper()))  # SOT23EBC: its pads are numbered as this symbol's pins
        if len(p['pins']) > 2 and not plug(p) and not own:
            for n in {p['value'], p['lib'].split(':')[-1]}:
                named.setdefault(n, []).append(p)
    for name, (full, theirs) in library.symbols(set(named) - {''}).items():
        for p in named[name]:
            if differ := library.swapped({q['num']: q['name'] for q in p['pins']}, theirs):
                yield 'odd', 'library', p['ref'], (f'{p["value"]}: the symbol has ' + ', '.join(f'{a} at {n}' for n, (a, _) in sorted(differ.items(), key=lambda i: natural(i[0]))) +
                                                   f'; KiCad\'s own {full} has ' + ', '.join(f'{b} at {n}' for n, (_, b) in sorted(differ.items(), key=lambda i: natural(i[0]))) + '. ' + ('Makers count the leads of such a package from either end: compare where each lead sits, seen from the flat side, with the '
                                                          'footprint\'s pads, not number with number' if re.search(r'TO-?(92|126|220|18|39)', p['footprint']) else 'Which one has the data sheet\'s pins?'))


@check
def leads(d):
    """What sits at leads 1, 2, 3 of a SOT-23, whatever the footprint calls its pads."""
    for p in fitted(d):
        if at := d.places(p['ref']):
            names = {q['num']: q['name'] or 'pad ' + q['num'] for q in p['pins']}
            yield 'number', 'leads', p['ref'], (f'{p["value"]}: by their places the leads are ' + ', '.join(f'{n} = {names.get(pad) or "nothing"}' for n, pad in at.items()) +
                                                ('' if all(n == pad for n, pad in at.items()) else ' (the footprint numbers its pads otherwise: go by this, not by pin numbers)'))


GND_PIN = re.compile(r'^(P|A|D|S)?GND[AD]?\d*$|^VSS[AD]?\d*$')
VCC_PIN = re.compile(r'^(A|D|P|IO)?V(CC|DD|BUS|BAT)(A|D|IO|Q)?\d*$|^\+?\d+V\d*$|^\+?P?VIN\d*$|^V\+$')


@check
def supply_pins(d):
    """Pins named ground on a supply, and the reverse."""
    for p in fitted(d):
        negative = any((d.volts.get(q['net']) or 0) < 0 for q in p['pins'])
        for q in p['pins']:
            name, who = q['name'].upper(), f'{p["ref"]}.{q["num"]}'
            says = volts_in(re.sub(r'^V(DD|CC)[A-Z]*_?(?=\d)', '', name)) if p['kind'] in CHIP or plug(p) else None
            if says and abs(says - d.volts.get(q['net'], says)) > 0.1 * abs(says):
                yield 'odd', 'supply', who, f'the pin is named {q["name"]} and is on {d.name(q["net"])} ({volts(d.volts[q["net"]])})'
            if GND_PIN.match(name) and (d.volts.get(q['net']) or 0) > 0:
                yield 'fault', 'supply', who, f'the pin is named {q["name"]} and is on {d.name(q["net"])} ({volts(d.volts[q["net"]])})'
            elif VCC_PIN.match(name) and is_ground(q['net']) and not negative:
                yield 'fault' if q['type'] == 'power_input' or plug(p) else 'odd', 'supply', who, f'the pin is named {q["name"]} and is on {d.name(q["net"])}'


# Lines that must not meet: two functions of which one net has one
APART = (('SDA', 'SCL'), ('SDI', 'SCK'), ('SDO', 'SCK'), ('MOSI', 'SCK'), ('MISO', 'SCK'), ('MOSI', 'SCLK'), ('MISO', 'SCLK'), ('D+', 'D-'), ('DP', 'DM'), ('DP', 'DN'),
         ('SWDIO', 'SWCLK'), ('TMS', 'TCK'), ('CANH', 'CANL'))
APART_ALL = {f for pair in APART for f in pair}


def functions(name, alone=False):
    """Of a pin or net name, those of APART in it: 'I2C1_SDA' -> {'SDA'}, 'USB4D+' -> {'D+'}. `alone`: only if the name says one thing."""
    found, said = set(), words(name)
    for w in said:
        parts = set(re.split(r'[_.\s]+', w))
        for f in APART_ALL:
            if f in parts or f in ('D+', 'D-') and re.search(r'(^|[^A-Z]|USB\d*)' + re.escape(f) + r'\d*$', w) or f in ('SDA', 'SCL') and re.fullmatch(f + r'\d?', w):
                found.add(f)
    return set() if alone and len(said) > 1 else found


@check
def crossed(d):
    """Data on clock, D+ on D-: by the pins' names, and by the net's name against the pins'."""
    for net, on in d.nets.items():
        at = collections.defaultdict(list)
        for r, q in on:
            for f in functions(q['name'], alone=True):
                at[f].append((r, f'{r}.{q["num"]} {q["name"]}'))
        named = functions(last(net))
        tell = lambda f: ', '.join(t for _, t in at[f][:4])
        for one, other in APART:
            if at[one] and at[other] and {r for r, _ in at[one]} != {r for r, _ in at[other]}:
                yield 'fault', 'crossed', d.name(net), f'the net joins {tell(one)} with {tell(other)}'
            for a, b in ((one, other), (other, one)):
                if a in named and b not in named and at[b] and not at[a]:
                    yield 'odd', 'crossed', d.name(net), f'the net of this name is on {tell(b)}'


@check
def two_talkers(d):
    """TX on TX, RX on RX, of two chips."""
    for net, on in d.nets.items():
        for mine, other in (('TX', 'RX'), ('RX', 'TX')):
            at = {}
            for r, q in on:
                n = q['name'].upper()
                if d.parts[r]['kind'] in CHIP and re.search(rf'(^|[^A-Z]|U|UART\d?){mine}D?\d*($|[^A-Z])', n) and other not in n:
                    at.setdefault(r, f'{r}.{q["num"]} {q["name"]}')
            if len(at) == 2 and len(on) < 5:
                yield 'odd', 'uart', d.name(net), f'joins {" and ".join(at.values())}: two {"outputs" if mine == "TX" else "inputs"}, unless one is named from the other side'


# What a pin does, by its name; two of these on one net, at two parts, are two nets in one but for those of MEET. APART has its own check
DOES = {name: what for what, names in {
    'SDA': 'SDA', 'SCL': 'SCL', 'SCK': 'SCK SCLK SPC BCLK', 'MOSI': 'MOSI SDI', 'MISO': 'MISO SDO', 'CS': 'CS NSS NCS CSN CSB', 'RESET': 'RESET RST NRST RSTN NRESET MR', 'INT': 'INT IRQ ALERT', 'EN': 'EN ENABLE',
    'PG': 'PG PGOOD', 'TX': 'TX TXD', 'RX': 'RX RXD', 'SWDIO': 'SWDIO', 'SWCLK': 'SWCLK', 'TMS': 'TMS', 'TCK': 'TCK', 'TDI': 'TDI', 'TDO': 'TDO', 'CANH': 'CANH', 'CANL': 'CANL', 'D+': 'D+ DP', 'D-': 'D- DM DN',
    'MDC': 'MDC', 'MDIO': 'MDIO', 'WS': 'WS LRCK LRCLK', 'CLK': 'CLK CLOCK CLKIN'}.items() for name in names.split()}
MEET = {frozenset(p.split()) for p in ('CLK SCK', 'EN PG', 'EN RESET', 'PG RESET', 'TX RX', 'TDI TDO', 'INT PG', 'INT RESET', 'SCK TCK', 'MOSI TDI', 'MISO TDO', 'CS TMS', 'SWDIO TMS', 'SWCLK TCK', 'CLK TCK', 'MISO MOSI', 'CLK WS')}
STRAP = {'EN', 'RESET', 'CS', 'MOSI', 'RX', 'TDI', 'TMS', 'TCK'}  # inputs that are tied to a supply or ground on purpose
OWN = re.compile(r'^(V?FB\d*|ADJ|COMP\d*|SS\d*|SS/TR|BST\d*|BOOT|CB|SW\d*|LX\d*|PH|RT|I?LI?M\d*|ISET\d*|IREF|RBIAS|REXT|RSET|OVLO|UVLO|VC|VCAP\S*|(XTAL|XIN|XOUT|OSC_?(IN|OUT|\d)|XT[12]|X[12IO])\S*)$')  # pins for the chip's own parts
PASSIVE = ('passive', 'unspecified', 'free', 'no_connect', '')
DRIVES = ('output', 'bidirectional', 'tristate', 'open_collector')
OUTPUT = re.compile(r'^(P?V?OUT|VO|SW|LX|PH)')
PORT = re.compile(r'^(P[A-K]\d+|P\d+[._]\d+|GPIO_?\d+|IO_?\d+)')
NO_CHIP = ('R', 'RN', 'RV', 'C', 'L', 'FB', 'F', 'D', 'LED', 'Q', 'Y', 'X', 'T', 'K', 'S', 'SW', 'JP', 'NT', 'BT', 'TP', 'H', 'MH', 'FID')


def does(name):
    """The one thing of DOES that a pin's name says: 'UART1_TXD' -> 'TX'; None if it says none or several uses."""
    said = [w.strip('#') for w in words(name)]
    found = {DOES[x] for w in said for x in (w, *re.split(r'[_.]+', re.sub(r'\d+$', '', w))) if x in DOES}
    return found.pop() if len(said) == 1 and len(found) == 1 else None


@check
def two_in_one(d):
    """Nets that look like two joined by mistake, which neither ERC nor DRC sees: a line for each with all that speaks for it."""
    signs = collections.defaultdict(list)
    pin = lambda q: f'{q["num"]} {q["name"]}'.strip()
    chip = {p['ref'] for p in fitted(d) if p['kind'] in CHIP or p['kind'] not in NO_CHIP and not plug(p) and any(q['type'] in (*DRIVES, 'input', 'power_input') for q in p['pins'])}
    for p in fitted(d):
        ref, at = p['ref'], collections.defaultdict(set)
        if two(p) and p['pins'][0]['net'] and p['pins'][0]['net'] == p['pins'][1]['net'] and p['pins'][0]['num'] != p['pins'][1]['num'] and not plug(p) and ref not in chip and p['kind'] not in ('TP', 'H', 'MH'):
            signs[p['pins'][0]['net']].append(f'{ref} {p["value"]} has both ends on it')
            continue
        for q in p['pins']:
            at[q['name'].upper()].add(q['net'])
        through = [(f'R{n}.1', f'R{n}.2') for n in range(1, 9)]  # the resistors of a pack
        through += [(a + n, b + n) for a, b in ('DS', 'GS', 'CE', 'BE') for n in ('', '1', '2')] if p['kind'] == 'Q' else [(i, o) for i in ('IN', 'VIN', 'VI') for o in ('OUT', 'VOUT', 'VO')] if ref in chip else []
        for a, b in through:
            for net in at.get(a, set()) & at.get(b, set()) - {None}:
                signs[net].append(f'{ref} {p["value"]} has {a} and {b} on it')
        if ref in chip:
            on = collections.defaultdict(list)
            for q in p['pins']:
                if q['net'] and not is_ground(q['net']) and not d.supply(q['net']) and q['type'] not in ('no_connect', 'free') and q['name'].upper() != 'NC':
                    on[q['net']].append(q)
            twice = [n for n, qs in on.items() if len({q['name'] for q in qs}) > 1 or len(qs) > 1 and len(qs[0]['name']) == 1]
            for net, qs in on.items():
                names = {q['name'].upper(): q for q in qs}
                drives = [q for n, q in names.items() if (q['type'] in DRIVES or q['type'] in PASSIVE and PORT.match(n)) and not OUTPUT.match(n)]
                alike = all(q['type'] == 'input' for q in qs) and len({re.sub(r'\d+|_[A-Z]$', '', n) for n in names}) == 1  # EN_A and EN_B
                if (len(drives) > 1 or len(names) > 1 and (any(q['type'] == 'bidirectional' for q in drives) and any(q['type'] == 'input' for q in qs) or any(map(OWN.match, names)))
                        or twice == [net] and len(on) > 8 and not alike):  # no other of its many lines has two
                    signs[net].append(f'{ref} has {", ".join(map(pin, qs[:4]))} on it')
    for net, on in d.nets.items():
        chips, power = [(r, q) for r, q in on if r in chip], is_ground(net) or d.supply(net)
        if power:
            for r, q in on:
                name, what = q['name'].upper(), does(q['name']) if r in chip or plug(d.parts[r]) else None
                drives = r in chip and q['type'] in ('output', 'bidirectional') and not (q['type'] == 'bidirectional' and (d.parts[r]['kind'] not in CHIP or re.fullmatch(r'\d?[AB]\d+', name)))  # a side of a buffer that is not used
                if (is_ground(net) or d.capacitors(net) and not OUTPUT.match(name) and not VCC_PIN.match(name)) and drives or what and what not in STRAP and not (what == 'CLK' and is_ground(net)):
                    signs[net].append(f'{r}.{pin(q)}, a signal, lies on it')
            fed, takes = {}, {r for r, q in chips if q['type'] == 'power_input' or VCC_PIN.match(q['name'].upper())}
            for r, q in on:
                if d.parts[r]['kind'] == 'L':
                    fed |= {u: f'{u} through {r}' for u, k in d.nets.get(d.other(r, net), []) if u in chip and SWITCH.match(k['name'].upper())}
                elif r in chip and (q['type'] == 'power_output' or re.match(r'^(P?V?OUT\d*|VO)$', q['name'].upper())):
                    fed.setdefault(r, f'{r}.{pin(q)}')
            if len(fed := [t for r, t in fed.items() if r not in takes]) > 1:
                signs[net].append(f'it is fed by {" and by ".join(fed)}')
            continue
        at = collections.defaultdict(dict)
        for r, q in on:
            if (r in chip or plug(d.parts[r])) and (what := does(q['name'])):
                at[what].setdefault(r, f'{r}.{pin(q)}')
        for i, (a, x) in enumerate(at.items()):
            for b, y in list(at.items())[i + 1:]:
                if set(x) != set(y) and frozenset((a, b)) not in MEET and not {(a, b), (b, a)} & set(APART):
                    signs[net].append(f'it joins {next(iter(x.values()))} with {next(iter(y.values()))}')
        for r, q in chips:
            others = [f'{o}.{pin(k)}' for o, k in chips if o != r and k['type'] not in PASSIVE and not (q['name'].upper().startswith(('X', 'OSC')) and 'CL' in k['name'].upper())]
            if OWN.match(q['name'].upper()) and others:
                signs[net].append(f'{r}.{pin(q)}, a pin for the chip\'s own parts, is with {", ".join(others[:3])}')
        refs = list(dict.fromkeys(r for r, _ in on))
        kinds = {d.parts[r]['kind'] for r in refs}
        if (led := next((r for r in refs if is_led(d.parts[r]) and two(d.parts[r])), None)) and 'R' in kinds and len(refs) > 2:
            signs[net].append(f'more than {led} and its resistor is on it: {" ".join(r for r in refs if r != led)[:60]}')
        crystal = next((r for r in refs if d.parts[r]['kind'] in ('Y', 'X') and two(d.parts[r])), None)
        if crystal and len(more := [r for r in refs if d.parts[r]['kind'] not in ('C', 'R', 'TP') and r != crystal]) > 1:
            signs[net].append(f'at the crystal {crystal} are {" ".join(more[:4])}')
    for net, some in signs.items():
        yield 'odd', 'two_in_one', d.name(net), 'two nets joined by mistake? ' + '; '.join(some[:4]) + (f'; and {len(some) - 4} more signs' if len(some) > 4 else '') + '. Follow its wires and labels'


def pulls(d, net):
    """[(ref, ohms, supply)] of the pull-ups of a line, also behind a series resistor; ohms None where the value can't be read."""
    return [(r, v, far) for n in sorted(d.joined(net)) for r, v, far in d.resistors(n) if far and d.supply(far) and (v is None or v >= 300)]


@check
def i2c(d):
    """Pull-ups of a bus: one of the pair without, both without, or at two different supplies."""
    pairs = {}
    for net in d.nets:
        if 'SDA' in functions(last(net)):
            mate = [n for n in d.nets if n != net and 'SCL' in functions(last(n)) and n.upper().replace('SCL', '') == net.upper().replace('SDA', '')]
            if len(mate) == 1:
                pairs[net, mate[0]] = 1
    for p in fitted(d):
        at = {f: [q['net'] for q in p['pins'] if f in functions(q['name'], alone=True) and q['net']] for f in ('SDA', 'SCL')}
        if len(at['SDA']) == len(at['SCL']) == 1 and at['SDA'] != at['SCL'] and not any({n} & set(pair) for pair in pairs for n in (at['SDA'][0], at['SCL'][0])):
            pairs[at['SDA'][0], at['SCL'][0]] = 1
    none = []
    for a, b in pairs:
        up = {n: pulls(d, n) for n in (a, b)}
        who = lambda n: sorted({r for m in d.joined(n) for r, _ in d.nets.get(m, []) if d.parts[r]['kind'] not in ('R', 'C', 'TP')}, key=natural)
        if len(who(a)) < 2 and len(who(b)) < 2:
            continue
        for n, m in ((a, b), (b, a)):
            if up[n] and not up[m]:
                yield 'fault', 'pullup', d.name(m), f'no pull-up, while its pair {d.name(n)} has one ({", ".join(f"{r} {d.parts[r]["value"]} to {d.name(far)}" for r, _, far in up[n])}); on it: {" ".join(who(m)[:10])}'
        if not up[a] and not up[b]:
            none.append(f'{d.name(a)}/{d.name(b)} ({" ".join(who(a)[:6])})')
        for n in (a, b):
            if len({far for *_, far in up[n]}) > 1:
                yield 'odd', 'pullup', d.name(n), 'pulled up to two supplies: ' + ', '.join(f'{r} to {d.name(far)}' for r, _, far in up[n])
            if len(up[n]) > 1 and all(v for _, v, _ in up[n]):
                yield 'number', 'pullup', d.name(n), f'{len(up[n])} pull-ups {" ".join(r for r, *_ in up[n])}: {eng(1 / sum(1 / v for _, v, _ in up[n]))}Ω together'
    if none:
        yield 'odd', 'pullup', 'I2C', f'no pull-ups on this board (fine if a module or the other board has them): {"; ".join(none)}'


@check
def usb_c(d):
    """The resistors at CC1 and CC2 of a USB-C socket."""
    for p in fitted(d):
        cc = {f: q['net'] for q in p['pins'] for f in ('CC1', 'CC2') if f in words(q['name'])}
        if len(cc) != 2 or p['kind'] in CHIP:
            continue
        if cc['CC1'] and cc['CC1'] == cc['CC2']:
            yield 'fault', 'cc', p['ref'], f'USB-C: CC1 and CC2 are joined ({d.name(cc["CC1"])}): with an e-marked cable the charger sees something else than a device and gives no power'
            continue
        for f, net in cc.items():
            others = [r for r, _ in d.nets.get(net, []) if r != p['ref'] and (d.parts[r]['kind'] in (*CHIP, 'Q') or plug(d.parts[r]) or not two(d.parts[r]))] if net else []
            rs = d.resistors(net) if net else []
            if not rs and not others:
                yield 'odd', 'cc', f'{p["ref"]}.{f}', 'USB-C: nothing is on it. A device needs 5.1 kΩ to ground there, or no USB-C charger switches 5 V on'
            for r, v, far in rs:
                if is_ground(far) and v and not 4590 <= v <= 5610 and not others:
                    yield 'fault', 'cc', f'{p["ref"]}.{f}', f'USB-C: goes to ground by {r} {d.parts[r]["value"]}; the USB-C specification asks 5.1 kΩ (±10 %, better 1 %)'


@check
def crystals(d):
    """Load capacitors: what they give, and whether both are one value."""
    for p in fitted(d):
        if p['kind'] not in ('Y', 'X', 'XTAL', 'Q') or not re.search(r'crystal|xtal|\d\s*[mk]hz|osc', ' '.join((p['lib'], p['description'], p['value'], p['footprint'])), re.I):
            continue
        nets = list(dict.fromkeys(q['net'] for q in p['pins'] if q['net'] and not is_ground(q['net'])))
        if len(nets) != 2 or any(d.supply(n) for n in nets) or any(q['type'] == 'output' for q in p['pins']):
            continue  # an oscillator
        caps = [[(r, v) for r, v, far in d.capacitors(n) if far and is_ground(far) and v] for n in nets]
        said = ' '.join([p['value'], *(f'{k}={v}' for k, v in p['fields'].items() if re.search('load|freq|mpn|part|cap', k, re.I))])[:160]
        if all(caps):
            c = [sum(v for _, v in side) for side in caps]
            names = ' and '.join('+'.join(f'{r} {eng(v)}F' for r, v in side) for side in caps)
            if max(c) > 1.3 * min(c):
                yield 'fault', 'crystal', p['ref'], f'{p["value"]}: its load capacitors are not alike: {names}'
            yield 'number', 'crystal', p['ref'], f'[{said}] {names} make a load of {eng(c[0] * c[1] / sum(c) + 2e-12)}F to {eng(c[0] * c[1] / sum(c) + 5e-12)}F (2 to 5 pF of it from tracks and pins)'
        elif any(caps):
            yield 'fault', 'crystal', p['ref'], f'{p["value"]}: a load capacitor at one side only: ' + ' '.join(f'{r} {eng(v)}F' for side in caps for r, v in side)
        else:
            yield 'number', 'crystal', p['ref'], f'[{said}] no load capacitors on {d.name(nets[0])}, {d.name(nets[1])}: right only if the chip has them inside'


@check
def dividers(d):
    """Two resistors that set a voltage at a pin."""
    for net, on in d.nets.items():
        if is_ground(net) or d.supply(net):
            continue
        rs = d.resistors(net)
        low = [(r, v) for r, v, far in rs if far and is_ground(far) and v]
        high = [(r, v, far) for r, v, far in rs if far and not is_ground(far) and v]
        pins = [f'{r}.{q["num"]} {q["name"]}'.strip() for r, q in on if d.parts[r]['kind'] not in ('R', 'C', 'TP')]
        if low and len(high) == 1 and pins:
            (r1, v1, far), g = high[0], 1 / sum(1 / v for _, v in low)
            top = d.volts.get(far)
            yield 'number', 'divider', d.name(net), (f'{", ".join(pins[:4])}: {r1} {eng(v1)} from {d.name(far)}, {"+".join(r for r, _ in low)} {eng(g)} to ground. ' + (
                f'The pin gets {top * g / (v1 + g):.4g} V when {d.name(far)} is {volts(top)}: a feedback pin must have its reference volts there, see its data sheet' if top else f'{d.name(far)} is {(v1 + g) / g:.4g} times the volts at the pin'))
        elif low and not high and any(re.search(r'SET|LIM|REXT|RT|ADJ|PROG|RSET|DELAY|FREQ|CONF|BIAS|REF', q['name'].upper()) for _, q in on):
            yield 'number', 'setting', d.name(net), f'{", ".join(pins[:4])}: {"+".join(r for r, _ in low)} {eng(1 / sum(1 / v for _, v in low))}Ω to ground sets it'


@check
def leds(d):
    """The current of an LED by its resistor, where the volts over both are known."""
    for p in fitted(d):
        if not is_led(p) or not two(p) or not all(q['net'] for q in p['pins']):
            continue
        for q, o in (p['pins'], p['pins'][::-1]):
            rs = d.resistors(q['net'])
            if len(rs) != 1 or is_ground(q['net']) or d.supply(q['net']) or rs[0][1] is None or not rs[0][2]:
                continue
            r, v, far = rs[0]
            level = [0 if is_ground(n) else d.volts.get(n) for n in (far, o['net'])]
            for i, n in enumerate((far, o['net'])):  # driven by a chip: as far as its supply goes
                if level[i] is None:
                    tops = {x for c, _ in d.nets.get(n, []) if d.parts[c]['kind'] in CHIP for k in d.parts[c]['pins'] if k['type'] == 'power_input' and (x := d.volts.get(k['net']))}
                    level[i] = 0 if (level[1 - i] or 0) > 0 else tops.pop() if len(tops) == 1 else None
            if None in level:
                if v and 0.8 / v > 0.06:
                    yield 'odd', 'led', p['ref'], f'{p["value"]}: only {r} {d.parts[r]["value"]} limits its current: {0.8 / v * 1000:.0f} mA at 2.5 V already, more at more'
                continue
            if (top := abs(level[0] - level[1])) < 2.5:
                continue
            most = (top - 1.7) / v if v else math.inf
            if most > 0.02:
                yield 'fault' if most > 0.06 else 'odd', 'led', p['ref'], f'{p["value"]}: {r} {d.parts[r]["value"]} lets up to {f"{most * 1000:.0f} mA" if v else "any current"} through at {volts(top)} (a red LED, 1.7 V; less with other colours)'
            elif 0 < most < 0.0001:
                yield 'odd', 'led', p['ref'], f'{p["value"]}: {r} {d.parts[r]["value"]} leaves only {most * 1e6:.0f} µA'
            break


def signature(d, ref, q):
    """(what small parts hang on a pin, which other kinds of parts do), without the names that differ from one channel to the next.
    None if that says nothing: a bus, or a pin that is marked as not used."""
    net = q['net']
    if not net:
        return None if q['nc'] else (('nothing',), ())
    if is_ground(net):
        return ('ground',), ()
    if d.supply(net):
        return ('a supply',), ()
    small, large = [], set()
    on = [(r, o) for r, o in d.nets.get(net, []) if (r, o['num']) != (ref, q['num'])]
    if len(on) > 10:
        return None
    for r, o in on:
        p, far = d.parts[r], d.other(r, net)
        if far is not None and p['kind'] in ('R', 'C', 'L', 'FB', 'D', 'F'):
            end = 'ground' if is_ground(far) else d.name(far) if d.supply(far) else 'a signal'
            v = {'R': ohms, 'C': farads}.get(p['kind'], lambda t: None)(p['value'])
            small.append(f'{p["kind"]} {eng(v) if v is not None else p["value"]} to {end}')
        elif r != ref and p['kind'] != 'TP':
            large.add(re.sub(r'\d+', '#', p['kind'] + ' ' + p['value']))
    return tuple(sorted(small)), tuple(sorted(large))


def odd_one(told):
    """Of {name: signature} the one that lacks, or has otherwise, a small part or a supply that all the others have; the rest of what is
    on it must be the same, or it is another use and no mistake."""
    if len(told) < 4 or None in told.values():
        return None
    (usual, n), *others = collections.Counter(told.values()).most_common()
    if n != len(told) - 1:
        return None
    name, (small, large) = next((k, v) for k, v in told.items() if v != usual)
    if large != usual[1] and not {'ground', 'a supply', 'nothing'} & {*small, *usual[0]}:
        return None
    less, more = collections.Counter(usual[0]) - collections.Counter(small), collections.Counter(small) - collections.Counter(usual[0])
    return name, (f'has {", ".join(more)}' + (f', where its {n} likes have {", ".join(less)}' if less else f', its {n} likes have not') if more else f'lacks what its {n} likes have: {", ".join(less)}')


@check
def siblings(d):
    """Of parts alike (four or more), and of a chip's numbered pins, the one that is wired another way at a single place."""
    alike = collections.defaultdict(list)
    for p in fitted(d):
        if p['kind'] not in ('R', 'C', 'L', 'TP', 'H', 'FB', 'LOGO', 'MH', 'JP', 'G') and p['pins']:
            alike[p['lib'], p['footprint'], len(p['pins'])].append(p)
    for ps in alike.values():
        found = collections.defaultdict(list)
        for num in dict.fromkeys(q['num'] for q in ps[0]['pins']):
            told = {p['ref']: signature(d, p['ref'], q) for p in ps for q in p['pins'] if q['num'] == num and not HOLD.match(q['name'].upper())}
            if odd := odd_one(told):
                found[odd[0]].append(f'pin {num} {odd[1]}')
        for ref, how in found.items():
            if len(how) <= min(3, max(1, len(ps[0]['pins']) // 2)):
                yield 'odd', 'sibling', ref, '; '.join(how)
    for p in fitted(d):
        groups = collections.defaultdict(dict)
        for q in p['pins']:
            if re.search(r'[A-Z]{2}\d|\d[A-Z]{2}', q['name'].upper()) and q['type'] not in ('power_input', 'power_output'):
                groups[re.sub(r'\d+', '#', q['name'])][f'{p["ref"]}.{q["num"]}'] = signature(d, p['ref'], q)
        for name, told in groups.items():
            if odd := odd_one(told):
                yield 'odd', 'sibling', odd[0], f'pin {next(q["name"] for q in p["pins"] if odd[0] == p["ref"] + "." + q["num"])} {odd[1]} (pins {name})'


@check
def pads(d):
    """Pins without a pad whose signal is lost, and a large pad under a chip that is joined to nothing."""
    if not d.board:
        return
    for p in fitted(d):
        f = d.board['footprints'].get(p['ref'])
        if not f:
            continue
        have, want = {q['num'] for q in f['pads'] if q['num']}, {q['num'] for q in p['pins']}
        lost = [q['num'] for q in p['pins'] if q['num'] not in have and q['net'] and not is_ground(q['net']) and len(d.nets.get(q['net'], [])) > 1 and
                not any(o['net'] == q['net'] and o['num'] in have for o in p['pins'])]
        foot = f['lib'].split(':')[-1]
        if have and lost:
            yield 'fault', 'pads', p['ref'], f'{p["value"]}: pins {", ".join(sorted(lost, key=natural)[:10])} have no pad in the footprint {foot}'
        bare = sorted({q['num'] for q in f['pads'] if q['num'] and q['num'] not in want and not q['net'] and 'heat' not in q}, key=natural)
        if bare and p['kind'] in (*CHIP, 'Q'):
            areas = sorted(q['size'][0] * q['size'][1] for q in f['pads'])
            large = [q['num'] for q in f['pads'] if q['num'] in bare and len(f['pads']) > 6 and q['size'][0] * q['size'][1] > 4 * areas[len(areas) // 2]]
            yield 'odd', 'pads', p['ref'], (f'{p["value"]}: pad{"s" * (len(bare) > 1)} {", ".join(bare[:24])}{f" and {len(bare) - 24} more" if len(bare) > 24 else ""} of the footprint {foot} {"are no pins" if len(bare) > 1 else "is no pin"} of the symbol and joined to nothing'
                                            f'{f" ({large[0]} is the large one below)" if large else ""}. Supply, ground or no connection? The data sheet says')


@check
def supplied(d):
    """A chip's supply pin on a net without any capacitor, and a supply that nothing feeds."""
    for net, on in d.nets.items():
        needs = [f'{r}.{q["num"]} {q["name"]}' for r, q in on if d.parts[r]['kind'] in CHIP and (q['type'] == 'power_input' or VCC_PIN.match(q['name'].upper()))]
        if is_ground(net) or not needs or not (d.supply(net) or any(VCC_PIN.match(n.split(' ')[1].upper()) for n in needs)):
            continue
        if not d.capacitors(net) and not any(d.parts[r]['kind'] == 'C' for r, _ in on):
            yield 'odd', 'bare', d.name(net), f'feeds {", ".join(needs[:6])} and has no capacitor at all'
        feeds = lambda r, q: not (d.parts[r]['kind'] in ('C', 'TP') or d.parts[r]['kind'] == 'R' and (ohms(d.parts[r]['value']) or 0) >= 100 or
                                  d.parts[r]['kind'] in CHIP and q['type'] in ('power_input', 'input') and not re.search(r'OUT|^VO|SW|LX|PH', q['name'].upper()))
        if d.supply(net) and 'REF' not in net.upper() and not any(feeds(r, q) for r, q in on):
            yield 'odd', 'unfed', d.name(net), f'nothing seems to feed it: only capacitors, resistors and inputs ({", ".join(needs[:6])})'


@check
def far(d):
    """Supply pins of chips without a ceramic capacitor near, a line for each supply: near by the copper, not through the air. For one that stands near, a way of up to 8 mm is let pass."""
    rows = collections.defaultdict(list)
    chips = collections.defaultdict(set)
    grounds = (d.board or {}).get('grounds', {})
    for p in fitted(d, *CHIP):
        for q in p['pins']:
            if q['net'] and q['type'] == 'power_input' and not is_ground(q['net']):
                chips[q['net']].add(p['ref'])
    for net, refs in chips.items():
        if not d.supply(net) and not any(VCC_PIN.match(q['name'].upper()) for r, q in d.nets[net] if r in refs):
            continue
        caps = [(c, v) for c, v, end in d.capacitors(net) if end and is_ground(end) and not ends(d.parts[c])]
        for ref in refs:
            for num in [q['num'] for q in d.parts[ref]['pins'] if q['net'] == net and q['type'] == 'power_input']:
                near = sorted(((way, c, v) for c, v in caps if (way := d.way(ref, num, c, net)) is not None), key=lambda n: (*n[0][:2], n[1]))
                loop = lambda n: n[0][0] + (g if (g := grounds.get(n[1], [0])[0]) > 1 else 0)  # both ends: to the pin, and from its ground pad to the plane
                small = sorted((n for n in near if n[2] is None or 2.1e-8 < n[2] < 2.3e-6), key=loop)
                if not d.pads.get((ref, num)) or any(min(n[0][:2]) <= 5 and loop(n) <= 8 for n in small) or any(
                        mm <= 10 and straight <= 5 for (mm, straight, _), _, v in near if v and v >= 2.3e-6):  # a large one across a plane is none of its own
                    continue
                if small:
                    (_, straight, way), c, _ = small[0]
                    mm = loop(small[0])
                    beside = min(((x, r) for r in refs - {ref} if (x := d.distance(r, c, net)) is not None), default=(straight, None))
                    by = f'{way[1]} via{"s" * (way[1] != 1)}, ' * bool(way[1]) + f'{straight:.0f} straight' if way and mm != straight else 'straight'
                    by += f', {grounds[c][0]:.0f} of it at its ground pad' if mm > small[0][0][0] else ''
                    told = f'{mm:.0f} mm ({c}, {by}' + (f', which stands at {beside[1]}' if beside[1] and beside[0] < 0.6 * straight else '') + ')'
                else:
                    mm, told = 999, 'none on this supply'
                rows[net].append((mm, ref, f'{ref}.{num} {d.parts[ref]["value"]} {told}'))
    for net, found in rows.items():
        worst = {}  # of each chip its worst pin
        for mm, ref, text in sorted(found, reverse=True):
            worst.setdefault(ref, text)
        yield 'odd', 'far', d.name(net), (f'supply pins without a ceramic capacitor within 5 mm along the copper, both ends counted (a plane that joins pin and capacitor counts nothing for 20 mm around); how far the nearest small one (22 nF to 2.2 uF) is, the worst pin of each chip: {", ".join(list(worst.values())[:12])}. '
                                        'Does the data sheet want one at each pin?')


# Which parts a supply's current goes through, and what of it `read.py` measures on the board

SWITCH = re.compile(r'^(SW|LX|PH|PHASE|VSW|SWITCH)[\dAB_]*$|^L[12]$')
STEERS = re.compile(r'^(G|GATE|B|BASE)\d*$')


def takes(d, p):
    """Whether a part takes a supply's current or passes it on. Small ones don't, but resistors of 0.1 ohm or less do"""
    if p['kind'] == 'R':
        return two(p) and (v := ohms(p['value'])) is not None and v <= 0.1
    return p['kind'] not in ('C', 'RN', 'TP', 'H', 'MH', 'FID', 'JP', 'LOGO') and not p['dnp']


def carriers(d):
    """{ref: {nets}} by which a supply's current goes into and out of fuses, coils of converters, transistors, diodes and switches between two supplies,
    regulators, and connectors that nothing else on the board feeds"""
    out = {}
    fed = lambda n: d.supply(n) or any(d.parts[r]['kind'] in ('F', 'L') for r, _ in d.nets.get(n, []))
    for p in fitted(d):
        nets = {q['net'] for q in p['pins'] if q['net']}
        if p['kind'] == 'F' and len(nets) == 2:
            out[p['ref']] = nets
        elif p['kind'] == 'L' and len(nets) == 2:
            if any(q['type'] == 'power_output' or any(map(SWITCH.match, words(q['name']))) for n in nets if not is_ground(n) for r, q in d.nets.get(n, []) if d.parts[r]['kind'] in CHIP):
                out[p['ref']] = nets
        elif p['kind'] in ('D', 'SW', 'R') and len(nets) == 2 and takes(d, p) and not is_led(p):
            if all(fed(n) and not is_ground(n) for n in nets):
                out[p['ref']] = nets
        elif p['kind'] == 'Q':
            nets = {q['net'] for q in p['pins'] if q['net'] and not STEERS.match(q['name'].upper())}
            if any(map(d.supply, nets)):
                out[p['ref']] = nets
        elif p['kind'] in (*CHIP, 'VR', 'PS') and len(p['pins']) < 60 and feeding(d, p)[3]:
            out[p['ref']] = {q['net'] for q in p['pins'] if q['net'] and (q['type'] in ('power_input', 'power_output') or any(map(SWITCH.match, words(q['name']))))}
        elif plug(p):
            source = {n for n in nets if d.supply(n) and not any(r != p['ref'] and (d.parts[r]['kind'] in ('L', 'Q', 'D', 'FB') or q['type'] == 'power_output' or plug(d.parts[r]) or
                                                                                    d.parts[r]['kind'] == 'R' and takes(d, d.parts[r])) for r, q in d.nets.get(n, []))}
            if source:
                out[p['ref']] = source | {n for n in nets if is_ground(n)}
    return out


def small(d):
    """[(ref, supply, ground net)] of the capacitors for the fast currents of chips: 22 nF to 1 uF"""
    return [(c, net, end) for net in d.nets if d.supply(net) for c, v, end in d.capacitors(net)
            if end and is_ground(end) and (v is None or 2.1e-8 < v < 1.1e-6) and not ends(d.parts[c])]


def rated_amps(p):
    """What a fuse's value says"""
    said = re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s?(m?)A(?![A-Za-z])', p['value']) if p['kind'] == 'F' else None
    return float(said[1]) * (1e-3 if said[2] else 1) if said else None


def place(cut):
    """Where the copper is narrowest, as `currents` in read.py has it"""
    at = lambda p: f'{p[0]:.1f},{p[1]:.1f}'
    say = {'track': lambda w, layer, a, b: f'{w:g} mm of track on {layer} from {at(a)} to {at(b)}', 'via': lambda drill, p: f'a via of {drill:g} mm at {at(p)}', 'spokes': lambda pad: f'the spokes at {pad}', 'pad': lambda pad: f'pad {pad}'}
    return ' and '.join(say[kind](*rest) for kind, *rest in cut[:3]) + (f' and {len(cut) - 3} more' if len(cut) > 3 else '')


def carried(d):
    """{(ref, net): as `currents` in read.py has it, with `least` and `tracks` as mm of track on the front}"""
    t = d.board['copper'][0]['t'] if d.board else 1
    return {(c['ref'], c['net']): {**c, 'amps': carries(c['least'] * 1000, 1), 'least': c['least'] / t, 'tracks': c['tracks'] / t} for c in (d.board or {}).get('currents', [])}


@check
def thin(d):
    """A wide pad that a supply's current goes through, joined by little copper: less than its fuse lets through (which `kp power` doesn't ask), or than the same current has elsewhere."""
    all_ = carried(d)
    for (ref, net), c in all_.items():
        if any(kind == 'pad' for kind, *_ in c['cut']) or c['own'] < 1 or c['least'] > 0.4 * c['own']:
            continue
        p, least = d.parts[ref], c['least']
        most = lambda some: max(some, key=lambda o: o['least'], default={'least': 0})
        other = most([o for (r, n), o in all_.items() if r == ref and n != net and not is_ground(n) and not is_ground(net)])
        likes = most([o for (r, n), o in all_.items() if r != ref and n == net])
        text = f'{p["value"]}: all the current at {d.name(net)} goes through {place(c["cut"])}: {c["amps"]:.1f} A at +20 K'
        if (fuse := rated_amps(p)) and c['amps'] < 0.7 * fuse:
            yield 'odd', 'thin', ref, f'{text}, and the fuse lets {fuse:g} A through for ever'
        elif least > 0.6 or net in d.judged:
            continue
        elif other['least'] >= max(0.8, 2.5 * least):
            yield 'odd', 'thin', ref, f'{text}, though its pads are wide, and the same current has {other["least"] / least:.0f} times the copper on the other side, at {d.name(other["net"])}'
        elif likes['least'] >= max(1, 3 * least):
            yield 'odd', 'thin', ref, f'{text}, though its pads are wide, and the net has {likes["least"] / least:.0f} times the copper at {likes["ref"]}' + ('. Its heat takes that way too' if is_ground(net) else '')


@check
def single(d):
    """A supply's current through one via. Whether that matters hangs on the amperes: only where they are known, or the copper on both sides says they are many."""
    sure, others, all_ = [], [], carried(d)
    for (ref, net), c in all_.items():
        if not c['via'] or not c['via'][2] or net in d.judged:
            continue
        x, y, drill = c['via']
        copper = min(c['tracks'], max([o['least'] for (r, n), o in all_.items() if r == ref and n != net and not is_ground(n)], default=math.inf))  # what the same current has
        known = rated_amps(d.parts[ref]) or d.said(net).get('amps')
        text = f'{ref} {d.name(net)} ({drill:g} mm at {x:.1f},{y:.1f}'
        if known and known >= 1:
            sure.append((ref, f'{text}, {known:g} A)'))
        elif known is None and copper >= 1:
            sure.append((ref, f'{text}, wide copper on both sides)'))
        elif known is None and copper >= 0.5:
            others.append((-copper, ref, text + ')'))
    if sure:
        yield 'odd', 'single', 'one_via', f'all the current goes through one via, nothing beside it if that one fails: {"; ".join(t for _, t in sure[:12])}. From about 1 A on two are usual'
    if others:
        others.sort()
        yield 'number', 'single', 'one_via', f'all the current goes through one via: {"; ".join(t for *_, t in others[:12])}. More than 1 A anywhere there?'


@check
def ground_ends(d):
    """Small capacitors that begin a long way from the ground plane."""
    found = sorted(((mm, c, what) for c, (mm, what) in (d.board or {}).get('grounds', {}).items() if mm > 3), key=lambda f: (-f[0], natural(f[1])))
    if found:
        yield 'odd', 'ground_end', 'capacitors', (f'small capacitors whose ground pad is far from the next ground via, and from the ground pin of a chip they serve, through the copper on their side: '
                                                 f'{", ".join(f"{c} {mm:.1f} mm" if what else f"{c} over {mm:g} mm" for mm, c, what in found[:12])}{" ..." * (len(found) > 12)}. That way is part of the loop as the one to the supply pin is')


@check
def rings(d):
    """Signals that go two ways to the same place."""
    found = sorted(((r[0], net, r) for net, rs in (d.board or {}).get('rings', {}).items() for r in rs[:1]), key=lambda f: f[:2])
    if found:
        yield 'odd', 'ring', 'signals', ('signals whose tracks go two ways to the same place, so that one of the two is not needed (left over from another routing?): ' +
                                                   '; '.join(f'{d.name(net)}, {mm:.0f} mm all round, with the track on {layer} from {a[0]:.1f},{a[1]:.1f} to {b[0]:.1f},{b[1]:.1f}' for _, net, (mm, layer, a, b) in found[:8]) + ' ...' * (len(found) > 8))


def carries(width, um):
    """Amperes at +20 K, alone on the board: the cautious fit to IPC-2152 of `kp calc current`."""
    return (width * um / 1000 / 0.0254 ** 2 / (117.555 * 20 ** -0.913 + 1.15)) ** (1 / (0.84 * 20 ** -0.108 + 1.159))


@check
def currents(d):
    """What the tracks of each supply carry, against what the person said flows."""
    if not d.board:
        return
    b = d.board
    thick = {c['layer']: c['t'] * 1000 for c in b['copper']}
    inner = [c['t'] * 1000 for c in b['copper'][1:-1]]
    slim = []
    for net, layers in b['tracks'].items():
        if not d.supply(net):
            continue
        rows = collections.Counter()
        for layer, ws in layers.items():
            um = thick.get(layer) or (thick[b['copper'][0]['layer']] if layer in ('F.Cu', 'B.Cu') else min(inner, default=35))  # a layer the person renamed
            for w, n in ws.items():
                rows[float(w), um] += n
        if not rows:
            continue
        said = (d.supplies.get(net) or d.supplies.get(last(net)) or {}).get('amps')
        if net in d.judged:
            yield 'number', 'copper', d.name(net), (f'{said:g} A by PROJECT.power.toml' if said else 'its amperes are open in PROJECT.power.toml') + ': `kp power` tells whether its copper stands that'
            continue
        tell = ', '.join(f'{w:g} mm wide ({n:.0f} mm long): {carries(w, um):.1f} A' for (w, um), n in sorted(rows.items())[:4])
        filled = sum(b['zones'].get(net, {}).values())
        # most of it narrow, on the way from or to something that may draw more
        length = sum(rows.values())
        narrow = [(carries(w, um), w, n) for (w, um), n in rows.items() if carries(w, um) < 1.5]
        if not said and filled < max(2, 0.5 * length) and length > 2 and sum(n for *_, n in narrow) > 0.5 * length and any(
                plug(d.parts[r]) or d.parts[r]['kind'] in ('L', 'F', 'FB', 'JP', 'SW', 'Q') or q['type'] == 'power_output' for r, q in d.nets.get(net, [])):
            a, w, _ = min(narrow)
            slim.append((a, f'{d.name(net)} {w:g} mm ({a:.1f} A)'))
        thin = [w for (w, um), n in rows.items() if said and carries(w, um) < said and n > 1]
        text = f'its tracks carry at +20 K, each alone: {tell}' + (f'; it has filled areas too ({filled:.0f} mm²)' if filled > 1 else '')
        yield ('odd' if thin else 'number'), 'copper', d.name(net), (f'{said:g} A are said to flow; ' if said else '') + text + ('. Where the current goes, `kp drop` tells' if thin else '')
    if slim:
        yield 'odd', 'copper', 'supplies', f'laid mostly in narrow track, with little or no filled area; the narrowest and what it carries at +20 K: {", ".join(t for _, t in sorted(slim)[:12])}. Does more flow there? Add it up'


HOLD = re.compile(r'^[NX/#]?(EN\d?|ENA|ENABLE|CE\d?|SHDN|SHUTDOWN|SD|ON|ON/OFF|OE\d?|RESET|RST|RSTN|MR|MCLR|RUN|BOOT\d?|STBY|SLEEP|SLP|PWDN|PD|INH|DIS|WP|HOLD|CS\d?|SS|CSB|TEST\d?|MODE\d?|SEL\d?|ADDR?\d?|'
                  r'A[0-2]|EXT_RST|CTRL|SA\d|QOD|PDN|ILIM|ISET|PSEL|OTG|DFU|STRAP\d?)[#NB]?$')
TOLD = re.compile(r'^[NX/#]?(PG|PGOOD|INT\d?|IRQ|ALERT|FAULT|FLT|STAT\d?|ST|WAKE|RDY|DRDY|BUSY)[#NB]?$')


@check
def held(d):
    """What holds each enable, reset, strap, gate, and pulls up each output that only pulls down."""
    for p in fitted(d):
        gate = p['kind'] in ('Q', 'M', 'T')
        for q in p['pins']:
            names = {*words(q['name']), q['name'].upper()}
            hold, told = p['kind'] in CHIP and any(HOLD.match(w) for w in names) or gate and q['name'].upper() in ('G', 'G1', 'G2'), p['kind'] in CHIP and any(TOLD.match(w) for w in names)
            net, who = q['net'], f'{p["ref"]}.{q["num"]}'
            if not hold and not told:
                continue
            others = [(r, o) for r, o in d.nets.get(net, []) if r != p['ref'] and d.parts[r]['kind'] != 'TP'] if net else []
            if net and others and all(d.parts[r]['kind'] == 'C' for r, _ in others):
                continue  # a soft start or a bootstrap
            if not net:
                how = 'open' + (', marked so' if q['nc'] else ', NOT marked')
            elif is_ground(net) or d.supply(net):
                how = f'tied to {d.name(net)}'
            else:
                small = [f'{r} {d.parts[r]["value"]}>{d.name(far)}' for r, _, far in d.resistors(net) + d.capacitors(net) if far]
                how = ', '.join(small + [f'{r}.{o["num"]} {o["name"]}'.strip() for r, o in others if d.parts[r]['kind'] not in ('R', 'C')][:5]) or 'NOTHING'
                if hold and not others:
                    unfitted = [r for r, o in d.parts.items() if o['dnp'] and any(k['net'] == net for k in o['pins'])]
                    yield 'odd', 'held', who, (f'{q["name"]} is held by nothing (net {d.name(net)}' + (f'; {" ".join(unfitted)} there are not fitted' if unfitted else '') +
                                               '); some chips have a pull inside, or a meaning for open: see its data sheet')
                elif gate and not d.resistors(net) and all(plug(d.parts[r]) or o['type'] in ('bidirectional', 'tri_state') for r, o in others):
                    yield 'odd', 'held', who, f'the gate has no resistor: it floats until {", ".join(sorted({r for r, _ in others}, key=natural))} drives it'
            yield 'number', 'held', who, f'{q["name"]} ({p["value"]}): {how}'


@check
def drills(d):
    """Vias with a hole that nobody drills. DRC tells it too, among hundreds of lines, and the drill file is useless with them."""
    holes = collections.Counter()
    for sizes in (d.board or {}).get('vias', {}).values():
        holes.update({float(k): n for k, n in sizes.items()})
    none = sum(n for mm, n in holes.items() if mm < 0.05)
    if none:
        yield 'fault', 'drill', 'vias', f'{none} of {sum(holes.values())} vias have no drill to speak of ({min(holes):g} mm): the drill file will be useless, and layers stay unconnected'
    fine = {mm: n for mm, n in holes.items() if 0.05 <= mm < 0.15}
    if fine:
        yield 'odd', 'drill', 'vias', f'{sum(fine.values())} vias of {min(fine):g} mm: only a laser makes such holes, and only through one or two thin layers; does the fab offer that?'


@check
def doubled(d):
    """One track many times at the same place, of which the DRC says nothing. Twice is found on good boards."""
    nets = {}
    for net, layer, a, b, n in (d.board or {}).get('doubled', []):
        nets.setdefault(net, []).append((n, layer, a, b))
    for net, found in nets.items():
        n, layer, a, b = max(found)
        if n > 2:
            yield 'odd', 'doubled', d.name(net), (f'{sum(f[0] - 1 for f in found)} tracks too many, each on top of one just like it; the most: {n} times ({a[0]:g}, {a[1]:g}) to ({b[0]:g}, {b[1]:g}) '
                                                  f'on {layer}. Some tool lays them again and again: keep one of each')


@check
def classes(d):
    """Tracks much narrower than their net class asks, where that class is not the default one."""
    if not d.board:
        return
    b = d.board
    for net, layers in b['tracks'].items():
        c = b['classes'].get(net)
        if not c or c == 'Default' or not d.supply(net):
            continue
        ask = b['sizes'][c]['track']
        total = sum(n for ws in layers.values() for n in ws.values())
        less = sum(n for ws in layers.values() for w, n in ws.items() if float(w) < 0.7 * ask)
        if ask and total > 3 and less > 0.5 * total:
            yield 'odd', 'class', d.name(net), f'{less:.0f} of {total:.0f} mm of its track are much narrower than the {ask:g} mm of its net class {c} (down to {min(float(w) for ws in layers.values() for w in ws):g} mm)'


@check
def levels(d):
    """Signals between chips with different supplies."""
    runs = {}
    for p in fitted(d, *CHIP):
        v = {x for q in p['pins'] if q['net'] and (q['type'] == 'power_input' or VCC_PIN.match(q['name'].upper())) and (x := d.volts.get(q['net'])) and x > 0}
        if len(v) == 1:
            runs[p['ref']] = v.pop()
    pairs = collections.defaultdict(list)
    for net, on in d.nets.items():
        if not is_ground(net) and not d.supply(net):
            at = {r: q for r, q in on if r in runs}
            for a in at:
                for b in at:
                    if runs[a] > 1.15 * runs[b]:
                        pairs[a, b].append(f'{d.name(net)} ({at[a]["name"]}-{at[b]["name"]})')
    for (a, b), nets in pairs.items():
        yield 'number', 'levels', f'{a}-{b}', f'{d.parts[a]["value"]} at {volts(runs[a])} and {d.parts[b]["value"]} at {volts(runs[b])} share {", ".join(nets[:8])}'


@check
def behind(d):
    """The board against the schematic, in one line."""
    if not d.board or not d.parts:
        return
    bare = lambda n: '' if not n or n.startswith(('unconnected-', 'Net-(')) else n  # names KiCad makes itself change with any edit
    differ = [f'{r}.{q["num"]} (board {d.name(on[0]["net"]) or "nothing"}, schematic {d.name(q["net"] or "nothing")})' for r, p in d.parts.items() for q in p['pins']
              if (on := d.pads.get((r, q['num']))) and bare(on[0]['net']) != bare(q['net'])]
    if differ:
        yield 'odd', 'behind', 'board', f'has other nets than the schematic at {len(differ)} pins: {", ".join(sorted(differ, key=natural)[:16])}. Either the board is behind, or the schematic (a net, a symbol\'s pin numbers) was changed and is wrong: which one agrees with the data sheets (`kr pins`)?'


# Making the board. What is printed, placed and soldered: from the footprints alone (`board` in read.py), so a design read without a board has none.

TARGET = re.compile(r'fiducial|(^|[^a-z])fid', re.I)
BARE = re.compile(r'(^|:|_)(test_?-?point|mounting_?-?hole(?!s)|fiducial|(TP|FID)[_\d])', re.I)


def laid(d):
    """(ref, footprint, its part or None) of the footprints that a machine or a hand fits."""
    for ref, f in (d.board or {}).get('footprints', {}).items():
        p = d.parts.get(ref)
        if not f['dnp'] and not (p and p['dnp']) and not BARE.search(f['lib']):
            yield ref, f, p


def shares(f):
    """[(pad, the share of its copper that gets paste)] of the pads for paste"""
    if not any(q.get('paste') for q in f['pads']):
        return []
    windows = {q['num'] for q in f['pads'] if q.get('paste')}  # a pad may get its paste through smaller ones of its number that lie on it
    return [(q, q['paste'] / q['copper']) for q in f['pads'] if q.get('copper') and q['net'] and (q['paste'] or q['num'] not in windows)]


def odd_paste(f):
    """[(pad, share)]: the pads whose share is far from that of most pads of the footprint"""
    all_of = shares(f)
    usual = sorted(s for _, s in all_of)[len(all_of) // 2] if all_of else 0
    return [(q, s) for q, s in all_of if len(all_of) > 2 and abs(s - usual) > 0.1 * usual]


@check
def origins(d):
    """The position file gives a footprint's origin; the machine sets the part's middle there."""
    for ref, f, p in laid(d):
        if f['mount'] != 'smd' or f['no_pos'] or not f['middles'] or p and plug(p):
            continue
        off = {what: math.hypot(*at) for what, at in f['middles'].items()}
        if min(off.values()) > 0.3:
            yield 'odd', 'origin', ref, (f'{f["lib"].split(":")[-1]}: the footprint\'s origin is off the middle of the part, however one takes it: {", ".join(f"{mm:.2f} mm from that of its {what}" for what, mm in off.items())}. '
                                         'KiCad\'s own position file gives the origin, the machine sets the part\'s middle there')


@check
def paste(d):
    """Pads with another share of paste than their likes: the maker's stencil drawing says how much."""
    rows = collections.OrderedDict()
    for ref, f, _ in laid(d):
        for q, share in odd_paste(f):
            row = rows.setdefault((f['lib'].split(':')[-1], q['num'], round(q['copper'], 1), round(share, 1)), [set(), q])
            row[0].add(ref)
    for (lib, num, *_), (refs, q) in rows.items():
        text = f'{lib} pad {num}: paste {q["paste"]:.2f} mm² on {q["copper"]:.2f} mm² of copper ({100 * q["paste"] / q["copper"]:.0f} %), the other pads have another share'
        for ref in sorted(refs, key=natural):
            yield ('number', 'paste', ref, text) if q['paste'] else ('odd', 'paste', ref, f'{lib} pad {num} ({q["copper"]:.2f} mm² of copper) gets no paste, the other pads do: it is not soldered')
    for ref, f, _ in laid(d):
        pads = shares(f)
        if not pads:
            continue
        x0, y0, x1, y1 = geometry.box([([q['at'] for q, _ in pads], None)])
        for q, share in pads:
            if q['copper'] > 4 and math.dist(q['at'], ((x0 + x1) / 2, (y0 + y1) / 2)) < max(q['size']) and share > 0.9 and sum(o['copper'] < q['copper'] / 5 for o, _ in pads) >= 6:
                yield 'odd', 'paste', ref, f'{f["lib"].split(":")[-1]} pad {q["num"]}: {100 * share:.0f} % of its {q["copper"]:.1f} mm² get paste, under a part with small pads: it can float on so much solder. Usual are 50 to 80 %, in several windows'


@check
def wicks(d):
    """Vias that draw the solder off a pad. A cover of mask counts only beside the opening: in it there is none."""
    inside, beside, covered, close = [], [], [], collections.OrderedDict()
    for ref, f, _ in laid(d):
        special = [id(q) for q, _ in odd_paste(f)]
        sizes = sorted(q['copper'] for q in f['pads'] if q.get('copper'))
        heat = min(4, 5 * sizes[len(sizes) // 2]) if len(sizes) > 6 else 4  # mm² from which a pad is there for heat, and vias in it are meant
        for q in f['pads']:
            mm, x, y, cover = q.get('via') or (9, 0, 0, '')
            if cover == 'filled' or mm > 0.15:
                continue
            place = f'{ref}.{q["num"]}'
            if mm < 0:
                if q['copper'] < heat:
                    inside.append((mm, place))
            elif cover == 'open':
                beside.append((mm, place))
            elif mm < 0.095:
                covered.append((mm, place))
            if mm >= 0 and cover != 'open' and id(q) in special:
                close.setdefault((f['lib'].split(':')[-1], q['num']), []).append((mm, ref, x, y))
    say = lambda found: ', '.join(place for _, place in sorted(found)[:8]) + (' ...' if len(found) > 8 else '')
    if inside:
        yield 'odd', 'wick', 'in_pads', f'a via\'s hole in the opening of small pads ({len(inside)}: {say(inside)}), and the design doesn\'t say that it is filled and capped: the solder runs into it. Does the order ask the fab for that?'
    if beside:
        yield 'odd', 'wick', 'beside_pads', f'a via without mask over it within 0.15 mm of a pad\'s opening ({len(beside)}: {say(beside)}; nearest {min(beside)[0]:.2f} mm): the solder can run into it'
    if covered:
        yield 'odd', 'wick', 'thin_mask', (f'less than 0.1 mm between a pad\'s opening and the hole of a via under mask ({len(covered)}: {", ".join(f"{place} {abs(mm):.2f}" for mm, place in sorted(covered)[:8])}'
                                           f'{" ..." if len(covered) > 8 else ""}): most fabs can\'t hold so narrow a strip of mask, and without it the solder runs into the hole')
    for (lib, num), found in close.items():
        mm, ref, x, y = min(found)
        yield 'number', 'wick', ref, (f'{lib} pad {num}, whose paste is not the usual: only {mm:.2f} mm of mask between its opening and the hole of a via, at {x:g},{y:g}'
                                      + (f'; within 0.15 mm on {len(found)} such parts: {" ".join(r for _, r, *_ in sorted(found)[:12])}' if len(found) > 1 else '') + '. Must this solder stay where it is?')


def feeding(d, p):
    """(a chip's nets but ground, those it puts out, those behind a coil, a ferrite, 0 ohm or a resistor for measuring; whether it feeds a supply there)"""
    mine = {q['net'] for q in p['pins'] if q['net'] and not is_ground(q['net'])}
    out = {q['net'] for q in p['pins'] if q['net'] in mine and q['type'] == 'power_output'}
    behind = {d.other(r, net) for net in mine if not d.supply(net) for r, _ in d.nets.get(net, [])
              if d.parts[r]['kind'] == 'L' or net in out and (d.parts[r]['kind'] == 'FB' or d.parts[r]['kind'] == 'R' and (ohms(d.parts[r]['value']) or 0) <= 1)}
    return mine, out, behind, any(net and (d.supply(net) or any(q['type'] == 'power_input' and r != p['ref'] for r, q in d.nets.get(net, []))) for net in out | behind)


def burns(d, p):
    """What a linear regulator makes to heat, in words; '' if its volts are not known, or a coil is there."""
    mine, out, behind, gives = feeding(d, p)
    ins = {d.volts[q['net']] for q in p['pins'] if q['net'] in d.volts and q['type'] == 'power_input' and q['net'] not in out}
    outs = {d.volts[n] for n in out if n in d.volts}
    if not gives or len(ins) != 1 or len(outs) != 1 or any(d.parts[r]['kind'] == 'L' for n in mine for r, _ in d.nets.get(n, [])) or (drop := ins.pop() - (gets := outs.pop())) <= 0 or gets <= 0:
        return ''
    amps = next((s['amps'] for n in out if 'amps' in (s := d.said(n))), None)
    return f'. It loses {drop:g} V' + (f' at up to {amps:g} A: {drop * amps:.2g} W' if amps else f', so {drop:g} W for each ampere')


@check
def heat(d):
    """The large pad under a chip: joined at all, and by how many holes to which copper."""
    routed = d.board and any(d.board['tracks'].values())
    on = collections.Counter(q['net'] for f in (d.board or {}).get('footprints', {}).values() for q in {(q['num'], q['net']): q for q in f['pads']}.values())
    for p in fitted(d, *CHIP, 'Q', 'VR', 'PS'):
        for q in d.board['footprints'].get(p['ref'], {'pads': []})['pads'] if d.board else []:
            if not (h := q.get('heat')):
                continue
            pad = f'{p["value"]}: pad {q["num"]} below ({q["copper"]:.1f} mm²)'
            if not q['net'] or on[q['net']] < 2:
                meant = any(o['num'] == q['num'] and o['nc'] for o in p['pins'])
                yield 'number' if meant else 'odd', 'heat', p['ref'], (f'{pad} is joined to nothing' + (', marked as no-connect' if meant else ', and nothing says that it is meant') +
                                                                      ('. It is mostly the drain or the collector: what does the data sheet say?' if p['kind'] == 'Q' else
                                                                       '. Most chips want it on ground, for heat, some also as their only ground; a few want it left open: what does the data sheet say?'))
                continue
            if not routed:
                continue
            took = ', '.join(f'{layer} {area} mm²' for layer, area in h['planes'].items())
            side = f'{h["side"]} mm² of filled area on its own side' if h['side'] else 'no filled area on its own side' + ('' if h['tracks'] or h['within'] or h['beside'] else ' and no track: nothing leads to it')
            regulator = feeding(d, p)[3]
            holes = 'no via in it nor within 1 mm' if not h['within'] and not h['beside'] else f'{h["within"]} holes in it, {h["beside"]} more within 1 mm' + (f' ({", ".join(f"{mm:g}" for mm in h["drills"])} mm)' if h['drills'] else '')
            bare = p['kind'] != 'Q' and (is_ground(q['net']) or d.supply(q['net'])) and not h['within'] and (regulator or not h['beside'])
            yield 'odd' if bare else 'number', 'heat', p['ref'], (f'{pad}, on {d.name(q["net"])}: ' + ('no via in it' + (f', {h["beside"]} within 1 mm' if h['beside'] else ' nor within 1 mm') if bare else holes) +
                                                                  f'; {f"to {took}" if took else "to no filled area on another layer" if h["within"] or h["beside"] else "nothing takes its heat to another layer"}; {side}{burns(d, p)}' + ('. What does the layout page of its data sheet show?' if bare else ''))


@check
def returns(d):
    """Regulators whose ground reaches the plane only a long way through the copper beside them."""
    if not d.board:
        return
    x0, y0, x1, y1 = d.board['outline'] or (0, 0, 0, 0)
    for p in fitted(d, *CHIP, 'VR', 'PS'):
        f = d.board['footprints'].get(p['ref'])
        mine, _, behind, gives = feeding(d, p)
        if not f or not gives:
            continue
        grounds = [q for q in f['pads'] if 'ground' in q]
        planes = {q['net'] for q in grounds if any(area > 0.3 * (x1 - x0) * (y1 - y0) for layer, area in d.board['zones'].get(q['net'], {}).items() if layer != ('B.Cu' if f['side'] == 'back' else 'F.Cu'))}
        far = min((q['ground'] if q['ground'] >= 0 else 999 for q in grounds if q['net'] in planes), default=0)
        caps = {}
        for net in mine | behind - {None}:
            for c, _, end in d.capacitors(net):
                if end in planes and (mm := d.distance(p['ref'], c, net)) is not None and mm < 8:
                    caps[c] = max((q['ground'] if q['ground'] >= 0 else 999 for q in d.board['footprints'].get(c, {'pads': []})['pads'] if 'ground' in q), default=0)
        if far > 3:
            say = lambda mm: 'none at all' if mm == 999 else f'{mm:.1f} mm'
            off = sorted(((mm, c) for c, mm in caps.items() if mm > 3), reverse=True)
            yield 'odd', 'return', p['ref'], (f'{p["value"]}: from its ground pad to the nearest ground via that the copper on its side reaches: {say(far)}'
                                              + (f' ({", ".join(f"{c} {say(mm)}" for mm, c in off)})' if off else '') + '. The ground plane is on another layer: heat and current take that way to it')


# Metric screws, mm across: (head of a socket screw, ISO 4762, nominal; washer, ISO 7089). Pan heads (ISO 7045) lie between: up to 4, 5, 5.6, 8, 9.5
HEADS = {1.6: (3, 4), 2: (3.8, 5), 2.5: (4.5, 6), 3: (5.5, 7), 4: (7, 9), 5: (8.5, 10)}


def screw_of(hole):
    """3 for M3, by the name of a mounting hole or its size; None: a pin, a peg, or no metric screw"""
    said = re.search(r'(?<![A-Z0-9])M(\d(?:\.\d)?)(?![\d.])', f'{hole["value"]} {hole["lib"].split(":")[-1]}'.replace('_', ' '))
    size = float(said[1]) if said else next((m for m in HEADS if 0.1 <= hole['hole'] - m <= 0.35), None)
    return size if size in HEADS else None


@check
def heads(d):
    """What lies under the heads of screws: copper of other nets, as the mask wears through and head or washer joins them; and other parts."""
    under, beside, unknown = collections.defaultdict(list), collections.defaultdict(list), []
    for h in (d.board or {}).get('screws', []):
        if d.parts.get(h['ref'], {}).get('dnp'):
            continue
        size = screw_of(h)
        for layer in {**h['near'], **h.get('bodies', {})}:
            # ground around a hole that is on no net is what most people want there
            found = sorted([(mm, d.name(net)) for net, mm in h['near'].get(layer, {}).items() if net and not (is_ground(net) and not h['net'])] +
                           [(mm, f'the body of {ref}') for ref, mm in h.get('bodies', {}).get(layer, {}).items() if not d.parts.get(ref, {}).get('dnp')])
            say = lambda some: f'{h["ref"]} {layer}: ' + ', '.join(f'{what} {mm:.1f} mm' for mm, what in some[:4]) + (' ...' if len(some) > 4 else '')
            if not size:  # a pin, a peg, or no metric screw
                if some := [i for i in found if i[0] < h['hole'] / 2 + 1.5]:
                    unknown.append(f'{say(some)} (hole {h["hole"]:g})')
                continue
            head, washer = HEADS[size]
            if some := [i for i in found if i[0] < head / 2]:
                under[size].append(say(some))
            elif some := [i for i in found if i[0] < washer / 2]:
                beside[size].append(say(some))
    from_middle = 'how far from the middle of the hole it begins: '
    for size, found in under.items():
        yield 'odd', 'head', 'screws', (f'under the head of an M{size:g} screw ({HEADS[size][0]:g} mm across, its washer {HEADS[size][1]:g}) lies something else; {from_middle}'
                                        f'{"; ".join(found)}. Over copper only the mask is between; it wears through')
    for size, found in beside.items():
        yield 'number', 'head', 'washers', f'outside the smallest head of an M{size:g} screw ({HEADS[size][0]:g} mm across), but under its washer ({HEADS[size][1]:g} mm); {from_middle}{"; ".join(found)}. What goes on there?'
    if unknown:
        yield 'number', 'head', 'holes', f'mounting holes that fit no metric screw by name or size, with copper or a part less than 1.5 mm from their edge; {from_middle}{"; ".join(unknown)}. What goes through them?'


def side_of(way):
    """A direction on the board as one sees it on the screen, the front towards you"""
    return ('right' if way[0] > 0 else 'left') if abs(way[0]) > abs(way[1]) else ('bottom' if way[1] > 0 else 'top')


@check
def plugs(d):
    """What stands in the way of plug, cable and finger at a connector."""
    p = (d.board or {}).get('plugging')
    if not p:
        return
    far, flat, nail, beside = p['reach']
    unsure, upright = [], []
    tell = lambda a: f'{a["what"]} {a["mm"]:g} mm before it' + (f' and {a["aside"]:g} mm off its middle' if a['aside'] else '') + (f', {a["high"]:g} mm high ({a["why"]})' if a['high'] else ', height not known')
    more = lambda some, n: '; '.join(map(tell, some[:n])) + (f'; and {len(some) - n} more' if len(some) > n else '')
    for c in p['each']:
        ref, reach = c['ref'], flat if c['flat'] else far
        if c['kind'] == 'upright':
            if c['round']:
                upright.append(f'{ref}: ' + ', '.join(f'{what} {mm:g} mm off' + (f' ({high:g} high)' if high else ' (height not known)') for mm, what, high in c['round'][:3]))
            continue
        if c['kind'] == 'unsure':
            tall = [a for a in c['ahead'] if a['hit'] is not False and a['mm'] < 5]
            if tall:
                unsure.append(f'{ref}: ' + ' or '.join(f'{side_of(w)}: ' + (', '.join([f'{a["what"]} {a["mm"]:g} mm' for a in tall if a['way'] == w][:4]) or 'nothing within 5 mm') for w in c['ways']))
            continue
        plug = c['plug'] or {}
        where = f'its mouth looks to the {side_of(c["ways"][0])} (by {" and ".join(c["signs"])}); within {reach} mm of it'
        leaves = 'a flat cable leaves some 0.5 mm above the board and rises slowly' if c['flat'] else f'the {plug["name"]} is {plug["h"]:g} mm high' if plug.get('h') and c['high'] else \
            f'the connector is {c["high"]:g} mm high' if c['high'] else 'how high it is isn\'t known'
        sure, maybe = ([a for a in c['ahead'] if a['hit'] is h] for h in (True, None))
        if sure:
            yield 'odd', 'plug', ref, f'{where}: {more(sure, 4)}. In the way of plug, cable or fingers? {leaves[0].upper() + leaves[1:]}'
        elif maybe:
            yield 'number', 'plug', ref, f'{where}: {more(maybe, 4)}; {leaves}'
        if lying := [a for a in c['ahead'] if a['hit'] == 'lying']:
            yield 'number', 'plug_flat', ref, (f'in the way if the flat cable is to lie on the board (within {reach} mm before its mouth, higher than 0.6 mm): ' +
                                               ', '.join(f'{a["what"]} {a["high"]:g} mm high, {a["mm"]:g} mm before the mouth' for a in lying[:6]) + (f' and {len(lying) - 6} more' if len(lying) > 6 else ''))
        room = (plug.get('h') or 0) / 2 - (c['high'] or 0) / 2
        if c['edge'] and c['edge'] > 1 and c['high'] and room > 0.3 and not c['flat']:
            yield 'odd', 'plug_edge', ref, (f'the board goes on for {c["edge"]:.1f} mm before its mouth (by {" and ".join(c["signs"])}), and the {plug["name"]} ({plug["h"]:g} mm high, the connector {c["high"]:g}) reaches '
                                            f'{room:.1f} mm below the board\'s surface: does it go in all the way?')
        if c['flat'] and c['round']:
            yield 'number', 'latch', ref, f'taller parts within {nail} mm, for the finger nail at its latch, which opens in front or behind: ' + ', '.join(f'{what} {mm:g} mm off' + (f' ({high:g} high)' if high else ' (height not known)') for mm, what, high in c['round'][:5])
    for one, two, apart, need in p['rows']:
        if need and need > apart:
            yield 'odd', 'side_by_side', one, f'{one} and {two} look the same way, their middles {apart:g} mm apart: their plugs need {need:g}'
    if rows := [f'{one} and {two} {apart:g} mm' for one, two, apart, need in p['rows'] if not need]:
        yield 'number', 'side_by_side', 'plugs', f'connectors beside each other that look the same way, from middle to middle: {", ".join(rows)}. How wide are their plugs?'
    if unsure:
        yield 'number', 'plug', 'unsure', f'connectors whose mouth isn\'t sure, and what stands on the sides where it may be: {"; ".join(unsure)}'
    if upright:
        yield 'number', 'plug', 'upright', f'upright connectors with taller parts within {beside} mm, for the plug\'s body and the fingers: {"; ".join(upright)}'


@check
def fabrication(d):
    """What an assembly house asks for: marks to aim by, order numbers, a parts list without things nobody buys."""
    if not d.board:
        return
    placed = [(ref, f, p) for ref, f, p in laid(d) if f['mount'] == 'smd' and not f['no_pos']]
    fine = {}
    for ref, f, p in placed:
        at = [q['at'] for q in f['pads'] if 'copper' in q and q['num']]
        if 6 <= len(at) <= 1500 and (pitch := min(math.dist(a, b) for i, a in enumerate(at) for b in at[i + 1:i + 40])) <= 0.51 and pitch > 0.2:
            fine[ref] = pitch
    if fine and len(placed) >= 10 and not any(TARGET.search(f'{f["lib"]} {ref}') for ref, f in d.board['footprints'].items()):
        ref = min(fine, key=fine.get)
        yield 'odd', 'fiducials', 'board', f'no fiducial marks, but fine parts: {len(fine)} with pads 0.5 mm apart or closer (finest {ref}: {fine[ref]:.2f} mm): the machine aims by them. Does the assembler add them on its panel?'
    if len(placed) >= 10:
        number = re.compile(r'lcsc|jlc|mpn|part.?(no|num|#)|mouser|digi.?key|farnell|order|sku', re.I)
        bought = [p for _, _, p in laid(d) if p and p['pins'] and not p['no_bom']]
        none = [p for p in bought if not any(v.strip() and number.search(k) for k, v in p['fields'].items())]
        if none and len(none) < len(bought):
            yield 'odd', 'no_order', 'parts', f'{len(none)} of the {len(bought)} parts that are to be fitted without an order number: {" ".join(sorted((p["ref"] for p in none), key=natural)[:25])}' + (' ...' if len(none) > 25 else '')
        elif none:
            yield 'odd', 'no_order', 'parts', f'none of the {len(bought)} parts has an order number: who fits them can\'t tell what to buy'
    listed = [ref for ref, f in d.board['footprints'].items() if BARE.search(f['lib']) and not f['no_bom'] and ref in d.parts and not d.parts[ref]['no_bom'] and not d.parts[ref]['dnp']]
    if listed:
        yield 'odd', 'listed', 'parts', f'test points, holes or marks in the parts list, though nobody buys them ({len(listed)}): {" ".join(sorted(listed, key=natural)[:25])}' + (' ...' if len(listed) > 25 else '')
