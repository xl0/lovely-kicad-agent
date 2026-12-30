"""PROJECT.power.toml, beside the project: what carries current. Standard library only, no solver: `kp power`, `kc route` and `kr` all read it here.

read(path) -> {'limits': {...}, 'assumed': [limits nobody gave], 'paths': [Path], 'protect': {ref: Surge or None}, 'skip': {net: why}}
bind(power, pads) -> Bound: the paths as currents into and out of each net, by the pads the board has now
needs(bound) -> what each net has to carry, and each end on it, with a first width and number of vias

Nothing here writes the file."""
import difflib
import math
import os
import re
import tomllib
from collections import namedtuple

from . import sums

LIMITS = {'drop': '3 %', 'rise': 10.0, 'pulse': 100.0, 'alone': 1.0}     # sources: references/power.md
GROUND = re.compile(r'(GND|VSS|EARTH|CHASSIS)|^0V$', re.I)               # as kicad-review has it
GATE = re.compile(r'^(G|GATE)\d*$', re.I)
UNITS = {'A': 1, 'mA': 1e-3, 's': 1, 'ms': 1e-3, 'us': 1e-6, 'µs': 1e-6}

# cont, peak: A, None: open ("?"); seconds: of the peak; None: open, 0: there is no peak
Amps = namedtuple('Amps', 'cont peak seconds')
Surge = namedtuple('Surge', 'amps seconds text')                  # seconds: of a square pulse with the same heat
End = namedtuple('End', 'part pads net')                          # pads: numbers, () for all on the net; net: None for the usual one
Path = namedtuple('Path', 'name cases way back source loads returns volts limits')
# way: (net, (parts), net, ...), back: likewise or None; loads: [(End, Amps)]; returns: {part: End}; limits: with the file's and the defaults


class Problem(Exception):
    pass


def path_of(project):
    return re.sub(r'\.kicad_pro$', '', project) + '.power.toml'


def last(net):
    """A net's name without its sheet, as KiCad shows it"""
    return net.split('/')[-1].replace('{slash}', '/')


def is_ground(net):
    return not net.startswith(('Net-(', 'unconnected-(')) and bool(GROUND.search(last(net)))


def pin_of(pad):
    """The name of the symbol's pin at a pad, without the pad's number that KiCad puts behind it, and without its subscripts"""
    name = re.sub(r'[_^]\{([^}]*)\}', r'\1', (pad.get('pin') or (0, ''))[1] or '')
    return name.removesuffix(f"_{pad['num']}")


def volts_of(net):
    """The voltage a net's name says (+3V3, 1V8, +5V, 3.3V), or None"""
    m = re.search(r'(\d+)V(\d+)|(\d+(?:\.\d+)?)V', net.split('/')[-1], re.I)
    return None if not m else float(f'{m.group(1)}.{m.group(2)}') if m.group(1) else float(m.group(3))


# ---- the file

def _quantity(text, units, what):
    """'22 A' -> 22.0, '5 ms' -> 0.005, '?' -> None; a bare number of amperes is amperes"""
    text = str(text).strip()
    if text == '?':
        return None
    m = re.fullmatch(r'(\d+(?:\.\d*)?|\.\d+)\s*([a-zµ]*A|[muµ]?s|)', text)
    if not m or (m[2] or units[0]) not in units:
        raise Problem(f'{what}: {text!r} is not a number of {" or ".join(units)}, nor "?"')
    return float(m[1]) * UNITS[m[2] or units[0]]


def amps_in(value, what):
    """0.6, "?", "15 A", "15 A, 31 A for 200 ms" """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise Problem(f'{what}: amps as 0.6, "15 A, 31 A for 200 ms" or "?"')
    cont, comma, peak = str(value).partition(',')
    cont = _quantity(cont, ('A', 'mA'), what)
    if not comma:
        if cont == 0:
            raise Problem(f'{what}: 0 A is no load')
        return Amps(cont, cont, 0)
    peak, word, seconds = peak.partition(' for ')
    peak = _quantity(peak, ('A', 'mA'), what)
    if not word:
        raise Problem(f'{what}: how long is the peak? "15 A, 31 A for 200 ms", or "for ?"')
    seconds = _quantity(seconds, ('s', 'ms', 'us', 'µs'), what)
    if seconds == 0 or peak == 0 or None not in (peak, cont) and peak < cont:
        raise Problem(f'{what}: the peak is no more than the continuous current, or lasts no time')
    return Amps(cont, peak, seconds)


def surge_in(value, what):
    """"40 A 10/1000" (rise and half time in µs), "5 A for 1 ms" """
    m = re.fullmatch(r'(.+?)\s+(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)', str(value).strip())
    if value == '?':
        return None
    if m:    # after the crest I exp(-t ln 2 / half): its square has the area of half / (2 ln 2)
        return Surge(_quantity(m[1], ('A',), what), float(m[3]) * 1e-6 / (2 * math.log(2)), value)
    amps, word, seconds = str(value).partition(' for ')
    if not word:
        raise Problem(f'{what}: a surge as "40 A 10/1000", "5 A for 1 ms" or "?"')
    return Surge(_quantity(amps, ('A',), what), _quantity(seconds, ('s', 'ms', 'us', 'µs'), what), value)


def end_in(text, what):
    """J1, J1.1,2, "J1.1@VBAT" """
    m = re.fullmatch(r'([^\s.,@]+)(?:\.([^@\s]+))?(?:@(.+))?', text.strip()) if isinstance(text, str) else None
    if not m:
        raise Problem(f'{what}: {text!r}: a part, or pads of one part: "J1", "J1.1,2", "J1@NET"')
    return End(m[1], tuple(x for x in (m[2] or '').split(',') if x), m[3])


def _way(value, what):
    """A net, or net, part, net ... -> (net, (parts), net, ...)"""
    v = [value] if isinstance(value, str) else value
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v) or len(v) % 2 == 0:
        raise Problem(f'{what}: a net, or nets with the part between each two: ["VBAT", "F1", "VBAT_F"]')
    return tuple(x.strip() if i % 2 == 0 else tuple(p.strip() for p in x.split(',')) for i, x in enumerate(v))


def _limits(table, what):
    out = {}
    for k, v in table.items():
        if k == 'drop':
            m = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(%|mV)', str(v))
            if not m or float(m[1]) == 0:
                raise Problem(f'{what}drop: {v!r}: "3 %" or "100 mV"')
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 or k == 'rise' and not 2 <= v <= 100:
            raise Problem(f'{what}{k}: {v!r}: ' + {'rise': 'K between 2 and 100, where the fits to IPC-2152 hold', 'pulse': 'K above 0'}.get(k, 'A above 0'))
        out[k] = v
    return out


def _known(table, keys, what):
    if not isinstance(table, dict):
        raise Problem(f'{what} is a table')
    for k in table:
        if k not in keys:
            near = difflib.get_close_matches(k, keys, 1)
            raise Problem(f'{what}: no such word: {k}' + (f'; {near[0]}?' if near else f'; there are {", ".join(keys)}'))


def read(path):
    try:
        with open(path, 'rb') as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise Problem(f'no {path}: `kp power --draft` prints a first one') from None
    except tomllib.TOMLDecodeError as e:
        raise Problem(f'{path}: {e}' + ('; a "?" needs its quotes' if re.search(r'=\s*\?', open(path).read()) else '')) from None
    limits = (*LIMITS, 'via')
    try:
        _known(data, ('limits', 'path', 'protect', 'skip'), 'the file')
        for k in data:
            _known(data[k], limits if k == 'limits' else tuple(data[k]), f'[{k}]')
        given = _limits(data.get('limits', {}), '[limits] ')
        paths = []
        for name, t in data.get('path', {}).items():
            at = f'[path.{name}]'
            _known(t, ('case', 'way', 'back', 'source', 'loads', 'returns', 'volts', *limits), at)
            for k in ('way', 'source', 'loads'):
                if not t.get(k):
                    raise Problem(f'{at}: no {k}')
            case, volts = t.get('case', []), t.get('volts')
            cases = [case] if isinstance(case, str) else case
            if not isinstance(cases, list) or not all(isinstance(c, str) and c for c in cases):
                raise Problem(f'{at} case: a word, or a list of them')
            if volts not in (None, '?') and (isinstance(volts, bool) or not isinstance(volts, (int, float)) or volts == 0):
                raise Problem(f'{at} volts: a number, or "?"')
            for k in ('loads', 'returns'):
                _known(t.get(k, {}), tuple(t.get(k, {})), f'{at} {k}')
            paths.append(Path(name, tuple(cases), _way(t['way'], f'{at} way'), _way(t['back'], f'{at} back') if 'back' in t else None,
                              None if t['source'] == '?' else end_in(t['source'], f'{at} source'),
                              [(end_in(k, f'{at} loads'), amps_in(v, f'{at} loads, {k}')) for k, v in t['loads'].items()],
                              {k: end_in(v, f'{at} returns') for k, v in t.get('returns', {}).items()},
                              None if volts == '?' else volts and abs(volts), {**LIMITS, **given, **_limits({k: v for k, v in t.items() if k in limits}, f'{at} ')}))
        return {'limits': {**LIMITS, **given}, 'assumed': [k for k in LIMITS if k not in given], 'paths': paths,
                'protect': {k: surge_in(v, f'[protect] {k}') for k, v in data.get('protect', {}).items()},
                'skip': {k: str(v) for k, v in data.get('skip', {}).items()}}
    except Problem as e:
        raise Problem(f'{os.path.basename(path)}: {e}') from None


# ---- the file against the board

# amps: None for one that is open. nets: {net: {contact: Amps, + into the net, - out of it}}; contact: indices of pads, one potential.
# loads: [(name, Amps as known: open ones 0, [(net, contacts in, contacts out), ... from the source through the load and back])]
Drawn = namedtuple('Drawn', 'path nets loads volts open')
Bound = namedtuple('Bound', 'drawn broken questions assumed cases')     # broken, questions: [(path's name, text)]


class _Broken(Exception):
    pass


class _Open(Exception):
    pass


class _Pads:
    def __init__(self, pads):
        self.pads, self.of, self.nets = pads, {}, {}
        for i, p in enumerate(pads):
            self.of.setdefault(p['ref'], []).append(i)
            if p['net']:
                self.nets.setdefault(p['net'], set()).add(p['ref'])

    def net(self, name, beside):
        """The board's net of that name, with its sheet or without. `beside`: the parts that the file has at it, to say where they are now"""
        if name in self.nets:
            return name
        found = [n for n in self.nets if name in (n.replace('{slash}', '/'), last(n))]
        if len(found) == 1:
            return found[0]
        if found:
            raise _Broken(f'{name} may be any of {", ".join(sorted(found))}: write it whole')
        on = {ref: self.where(ref) for ref in beside if ref in self.of}
        both = set.intersection(*map(set, on.values())) if on else set()
        both = {n for n in both if not is_ground(n)} or both
        raise _Broken(f'{name} is gone' + (f'; {" and ".join(on)} {"is" if len(on) == 1 else "are"} on {both.pop()} now' if len(both) == 1 else
                                           ''.join(f'; {ref} is on {", ".join(nets) or "no net"}' for ref, nets in on.items())))

    def where(self, ref):
        return sorted({self.pads[i]['net'] for i in self.of[ref] if self.pads[i]['net']})

    def on(self, end, net, need=True):
        """The pads of `end` on that net, as a contact"""
        if end.part not in self.of:
            raise _Broken(f'no part {end.part} on the board')
        for num in end.pads:
            there = {self.pads[i]['net'] for i in self.of[end.part] if self.pads[i]['num'] == num}
            if not there:
                raise _Broken(f'{end.part} has no pad {num}')
            if there != {net}:
                raise _Broken(f"{end.part}.{num} is on {', '.join(sorted(there)) if any(there) else 'no net'}, the file says {net}")
        got = tuple(i for i in self.of[end.part] if self.pads[i]['net'] == net and (not end.pads or self.pads[i]['num'] in end.pads))
        # holes of 0.5 mm and less in a part's pad of that number are vias, not leads: their copper is part of what is asked about
        flat = {self.pads[i]['num'] for i in got if not self.pads[i].get('drill')}
        got = tuple(i for i in got if not (0 < self.pads[i].get('drill', 0) <= 0.5 and self.pads[i]['num'] in flat))
        if got and all(GATE.match(pin_of(self.pads[i])) for i in got):
            raise _Broken(f'{end.part} is on {net} by its gate only')
        if not got and need:
            raise _Broken(f"{end.part} is not on {net}, it is on {', '.join(self.where(end.part)) or 'no net'}")
        return got


def bind(power, pads):
    """pads: [{ref, num, net, (pin: (type, name)), (drill)}], as dump.py has them. Paths whose names no longer fit the board are left
    out and told; amps that are open count as nothing, and their path is marked open"""
    board, drawn, broken, questions, assumed = _Pads(pads), [], [], [], []
    for p in power['paths']:
        try:
            drawn.append(_drawn(p, board, questions, assumed))
        except _Broken as e:
            broken.append((p.name, str(e)))
        except _Open as e:
            questions.append((p.name, str(e)))
    cases = list(dict.fromkeys(c for p in power['paths'] for c in p.cases)) or ['']
    return Bound(drawn, broken, questions, assumed, cases)


def _joined(way, first, final, board):
    """The nets of a way as the board names them, and for each part between two of them its pads on either"""
    nets = [board.net(n, (first if i == 0 else way[2 * i - 1]) + (final if 2 * i == len(way) - 1 else way[2 * i + 1])) for i, n in enumerate(way[::2])]
    return nets, [[(board.on(End(r, (), None), a), board.on(End(r, (), None), b)) for r in parts] for parts, a, b in zip(way[1::2], nets, nets[1:])]


def _place(end, nets, usual, board):
    """(which of the nets, contact) an end is at: the one it names, else the usual one"""
    if not end.net:
        return usual, board.on(end, nets[usual])
    net = board.net(end.net, (end.part,))
    if net not in nets:
        raise _Broken(f'{end.part}@{end.net}: that net is not on the way')
    return nets.index(net), board.on(end, net)


def _ground(p, board):
    """The net the current comes back on where the file has no `back`: the ground of the source, if it is clear which"""
    grounds = lambda ref: [n for n in board.where(ref) if is_ground(n)] if ref in board.of else []
    found = grounds(p.source.part)
    if len(found) > 1:
        found = [n for n in found if all(n in grounds(e.part) for e, _ in p.loads)]
    if not found and p.source.part in p.returns:
        e = p.returns[p.source.part]
        found = [board.net(e.net, (e.part,))] if e.net else grounds(e.part)
    if len(found) != 1:
        raise _Open(f"on which net does its current come back? {p.source.part} is on {', '.join(grounds(p.source.part)) or 'no ground net'}: "
                    + ('back = "NET"' if grounds(p.source.part) else f'begin the way at the part that has one, or returns = {{ {p.source.part} = "PART" }}'))
    return found[0]


def _drawn(p, board, questions, assumed):
    if p.source is None:
        raise _Open(f'which part feeds {p.way[0]}? (source)')
    nets, parts = _joined(p.way, (p.source.part,), tuple(e.part for e, _ in p.loads if not e.net), board)
    start = _place(p.source, nets, 0, board)
    if start[0]:
        raise _Broken(f'the source is not at the beginning of the way ({p.way[0]})')
    ends, is_open = [], False
    for e, amps in p.loads:
        name = e.part + ('.' + ','.join(e.pads) if e.pads else '')
        ends.append((name, *_place(e, nets, len(nets) - 1, board)))
        if amps.cont is None or amps.peak is None:
            questions.append((p.name, f'how many amps does {name} draw' + (', all the time?' if amps.cont is None else ' at its peak?')))
        if amps.seconds is None:
            questions.append((p.name, f'how long does the peak of {name} last?'))
        is_open |= None in amps
    back = p.back or (_ground(p, board),)
    home = p.returns.get(p.source.part, End(p.source.part, (), None))
    back_nets, back_parts = _joined(back, tuple(p.returns.get(e.part, e).part for e, _ in p.loads), (home.part,), board)
    if both := set(nets) & set(back_nets):
        raise _Broken(f"{', '.join(both)} is on the way there and on the way back")
    flows, loads = {}, []

    def flow(net, into, out, amps):
        for contacts, sign in ((into, 1), (out, -1)):
            for c in contacts:
                a = flows.setdefault(net, {}).get(c, Amps(0, 0, 0))
                flows[net][c] = Amps(a.cont + sign * amps.cont / len(contacts), a.peak + sign * amps.peak / len(contacts), max(a.seconds, amps.seconds))

    home = (len(back_nets) - 1, board.on(home, back_nets[-1], need=False))
    if not home[1]:
        raise _Open(f"by which pads does {p.source.part} take the current back? None of its pads is on {back[-1]}: returns = {{ {p.source.part} = \"PART\" }}")
    for (e, amps), (name, at, contact) in zip(p.loads, ends):
        r = p.returns.get(e.part, End(e.part, (), None))
        if r.net or r.pads or e.part in p.returns:
            r_at, r_contact = _place(r, back_nets, 0, board)
        else:
            r_at = next((i for i, n in enumerate(back_nets) if n in board.where(e.part)), None)
            if r_at is None:
                raise _Open(f"where does the current of {name} go on? It has no pad on {' or '.join(back[::2])}: returns = {{ {e.part} = \"PART\" }}")
            r_contact = board.on(r, back_nets[r_at])
        cont = amps.cont or 0
        known = Amps(cont, max(cont, amps.peak or 0), amps.seconds or 0)
        hops = []
        # from the source through the parts to the load, and from its return through the parts to the source's
        for where, links, a, b, first, final in ((nets, parts, 0, at, start[1], contact), (back_nets, back_parts, r_at, home[0], r_contact, home[1])):
            into = [first]
            for i in range(a, b + 1):
                out = [final] if i == b else [x for x, _ in links[i]]
                flow(where[i], into, out, known)
                hops.append((where[i], tuple(into), tuple(out)))
                into = [] if i == b else [y for _, y in links[i]]
        loads.append((name, known, hops))
    for group in p.way[1::2] + back[1::2]:
        if len(group) > 1:
            assumed.append(f"{' and '.join(group)} share the current evenly")
    volts = p.volts or next((v for n in reversed(nets) if (v := volts_of(n))), None)
    if volts is None and str(p.limits['drop']).endswith('%'):
        questions.append((p.name, f'how many volts has {p.way[-1]}? Until then its drop is told, not judged (volts = 12)'))
    return Drawn(p, flows, loads, volts, is_open)


def drop_limit(drawn):
    """V, or None if nobody knows the volts of which it is a percentage"""
    number, unit = re.fullmatch(r'([\d.]+)\s*(%|mV)', str(drawn.path.limits['drop'])).groups()
    return float(number) / 1000 if unit == 'mV' else drawn.volts and float(number) / 100 * drawn.volts


def together(bound, case):
    """{net: {contact: Amps}} of all paths of a case at once; contacts with pads in common are one"""
    out = {}
    for d in bound.drawn:
        if d.path.cases and case not in d.path.cases:
            continue
        for net, ends in d.nets.items():
            for c, a in ends.items():
                add(out.setdefault(net, {}), c, a)
    return out


def add(ends, contact, a):
    for other in [o for o in ends if set(o) & set(contact)]:
        b = ends.pop(other)
        contact, a = tuple(sorted({*contact, *other})), Amps(a.cont + b.cont, a.peak + b.peak, max(a.seconds, b.seconds))
    ends[contact] = a


# ---- before anything is laid

def _first(cont, peak, seconds, limits, copper, drill, plating):
    """The width on each copper thickness and the vias for a current, as `kp calc current` and `via` have them, and for its peak"""
    if not peak:
        return dict(width=[0.0 for _ in copper], vias=0)
    area = peak / sums.pulse_density(limits['pulse'], seconds) if seconds else 0
    wide = lambda t: max(area, sums.area_2152(cont, limits['rise']) if cont else 0, sums.width_brooks(cont, limits['rise'], t) * t) / t
    hole = sums.barrel(drill, plating)
    vias = max(cont / limits.get('via', sums.amps_2152(hole, limits['rise'])), area / hole)
    return dict(width=[wide(t) for t in copper], vias=max(math.ceil(vias - 1e-9), 2 if cont >= limits['alone'] else 1))


def needs(bound, pads, copper=(0.035, 0.0175), drill=0.3, plating=0.025):
    """{net: {cont, peak, seconds, width: [mm for each thickness of `copper`: outer, inner], vias, ends: [{part, pads, cont, peak, seconds, width,
    vias}]}}: the largest over the cases. A first width before anything is laid, for heat only (drops want the length); that of the net is
    what all of it carries, too much for its thinner branches: those go by their `ends`. Small amps give widths no fab makes: the net's own track
    width is the least"""
    limits, out = {}, {}
    for d in bound.drawn:
        for net in d.nets:
            l = limits.setdefault(net, dict(d.path.limits))
            l.update({k: min(v, l.get(k, v)) for k, v in d.path.limits.items() if k != 'drop'})
    for case in bound.cases:
        for net, ends in together(bound, case).items():
            n = out.setdefault(net, dict(cont=0, peak=0, seconds=0, ends={}))
            for c, a in [(None, Amps(sum(max(a.cont, 0) for a in ends.values()), sum(max(a.peak, 0) for a in ends.values()), max(a.seconds for a in ends.values()))),
                         *ends.items()]:
                e = n if c is None else n['ends'].setdefault((pads[c[0]]['ref'], tuple(sorted({pads[i]['num'] for i in c}))), dict(cont=0, peak=0, seconds=0))
                e.update(cont=max(e['cont'], abs(a.cont)), peak=max(e['peak'], abs(a.peak)), seconds=max(e['seconds'], a.seconds))
    for net, n in out.items():
        for e in (n, *n['ends'].values()):
            e.update(_first(e['cont'], e['peak'], e['seconds'], limits[net], copper, drill, plating))
        n['ends'] = [dict(part=ref, pads=list(nums), **e) for (ref, nums), e in n['ends'].items()]
    return out
