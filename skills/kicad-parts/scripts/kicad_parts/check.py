"""`kb check`: a design's parts list against what its order numbers buy. `design` is what read.py writes."""
import collections
import re
import textwrap
from dataclasses import replace

from . import live, package, spec, volts
from .data import KIND, age, count, key, price
from .search import CERAMIC, Query, maker, search

ORDER_FIELD = re.compile(r'lcsc|jlc|supplier|order', re.I)
ORDER = re.compile(r'C\d{2,11}')
MPN_FIELD = re.compile(r'(mpn|mp|p/n|pn|part[ _-]?(number|no\.?)|(mfr|mfg|manufacturer)\.?[ _-]?(p/?n|#|part([ _-]?(number|no\.?|#))?))', re.I)
SPEC_FIELD = re.compile(r'volt|toler|dielec|temp.*coef|power|watt|rating', re.I)
TEXT_FIELD = re.compile(r'(part[ _])?desc.*', re.I)
NOT_BOUGHT = re.compile(r'Plain_Hole|PCB_trace|TestPoint|MountingHole|Fiducial|NetTie|SolderJumper|Logo', re.I)
# names of footprints that are copper drawn on the board
DRAWN = re.compile(r'(^|:)PCB_|copper', re.I)
MARGIN = 1.3    # a rating under this many times the net's volts is worth a look
CLASS = {'R': 'R', 'C': 'C', 'L': 'L', 'FB': 'bead'}
WORD = {'R': 'resistor', 'C': 'capacitor', 'L': 'inductor', 'bead': 'ferrite bead'}
UNIT = {'R': 'Ω', 'C': 'F', 'L': 'H'}
VALUE = {'R': spec.ohms, 'C': spec.farads, 'L': spec.henries}
# in this order in the answer
SECTIONS = (('wrong', 'WRONG: the order would not be what the design says'),
            ('look', 'LOOK: cannot be said from here, or contradicts itself'),
            ('short', "SHORT OF STOCK (by figures that may be old, unless said to be today's)"),
            ('none', 'NO ORDER NUMBER'),
            ('fits', 'FITS  (? = probable, for the reason given; v = the volts of its net are not known, see the end)'))


def ref_order(ref):
    return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', ref)]


def alnum(text):
    return re.sub(r'[^A-Z0-9]', '', (text or '').upper())


class Line:
    """One kind of part of the design: the same value, footprint and fields."""

    def __init__(self, ref, part):
        self.refs, self.part = [ref], part
        self.why = collections.defaultdict(list)    # section: reasons
        self.row = None
        self.by_name = ''
        self.probable = []
        self.notes = []
        self.prefix = re.match(r'[A-Za-z]*', ref)[0].upper()
        self.cls = CLASS.get(self.prefix)
        fields, board = part.get('fields', {}), part.get('board', {})
        self.fields = {**board, **{k: v for k, v in fields.items() if v}}
        self.orders = self.numbers(fields) or self.numbers(board)
        self.mpns = self.named(fields) or self.named(board)
        for what, mine, theirs in (('order number', self.numbers(fields), self.numbers(board)), ('part number', self.named(fields), self.named(board))):
            if mine and theirs and {alnum(x) for x in mine} != {alnum(x) for x in theirs}:
                self.why['look'].append(f'{what} {"/".join(mine)} in the schematic, {"/".join(theirs)} on the board')
        self.where = '' if self.numbers(fields) or self.named(fields) or not (self.orders or self.mpns) else ' (on the board\'s footprint only)'

    @staticmethod
    def numbers(fields):
        """The first is the one to buy: 'LCSC' goes before 'LCSC_alt'."""
        return list(dict.fromkeys(v.strip().upper() for k, v in sorted(fields.items(), key=lambda i: (len(i[0]), i[0])) if ORDER_FIELD.search(k) and ORDER.fullmatch(v.strip().upper())))

    @staticmethod
    def named(fields):
        return sorted({v.strip() for k, v in fields.items() if MPN_FIELD.fullmatch(k) and v.strip() not in ('', '-', '~')})

    def drawn(self):
        """Whether it is copper of the board and no part: nothing to buy, nothing rated."""
        return not (self.orders or self.mpns) and bool(self.part.get('copper') or DRAWN.search(self.part['footprint']))

    def says(self):
        """{what: [(value asked, where the design says it)]}"""
        out = collections.defaultdict(list)
        texts = [('value', self.part['value'])] + [(k, v) for k, v in self.fields.items() if TEXT_FIELD.fullmatch(k)]
        fields = [(k, v) for k, v in self.fields.items() if SPEC_FIELD.search(k) and not TEXT_FIELD.fullmatch(k)]
        for where, text in texts + fields:
            plain = (where, text) in texts
            if self.cls == 'C':
                volts = spec.rating(text) or (spec.rating(text + 'V') if re.search('volt|rating', where, re.I) else None)
                if volts:
                    out['volts'].append((volts, where))
                if d := spec.dielectric(text):
                    out['diel'].append((d, where))
            if self.cls in ('R', 'C', 'L') and (plain or re.search('toler', where, re.I)) and (t := spec.percent(text)) is not None:
                out['tol'].append((t, where))
            if self.cls == 'R' and (w := spec.watts(text)):
                out['watts'].append((w, where))
            if self.cls in VALUE and plain and (v := VALUE[self.cls](text)) is not None:
                out['value'].append((v, where))
        return out

    def asked(self):
        """The strictest of what the design says, as a Query; a design that says two things is told."""
        says, q = self.says(), Query(cls=self.cls or '')
        self.asker = {}    # {what: where the design says it}
        for what, pick, unit in (('value', None, UNIT.get(self.cls, '')), ('volts', max, 'V'), ('tol', min, '%'), ('watts', max, 'W'), ('diel', None, '')):
            found = says.get(what)
            if not found:
                continue
            first = found[0][0]
            differ = [f'{spec.eng(v, unit) if unit not in ("%", "") else f"{v}{unit}"} ({w})' for v, w in found]
            if any(v != first if what == 'diel' else not spec.same(v, first) for v, _ in found):
                text = f'the design says {" and ".join(dict.fromkeys(differ))}'
                if text not in self.why['look']:
                    self.why['look'].append(text)
            setattr(q, what, pick(v for v, _ in found) if pick else first)
            self.asker[what] = next(w for v, w in found if v == getattr(q, what))
        chip = package.parse(self.part['footprint'], footprint=True).get('chip')
        q.package = chip
        return q


def taken(p, need):
    return f'take C{p["lcsc"]} {p["mfr"]} ({brief(p)}, {KIND[p["basic"]]}, stock {count(p["stock"])} {age(p)} days ago)'


def enough(parts, need):
    """By today's figure, where the part page was asked."""
    return [('stock', lambda o: parts.today.get(o['lcsc'], o['stock']) >= need)]


def suggest(parts, line, q, need):
    """A part for a passive, by what the design says and the volts its net is known or allowed to have."""
    if line.cls not in VALUE or q.value is None or not q.package:
        return None
    note = []
    on, net, tvs = line.across or (None, None, None)
    if line.cls == 'C':
        if on and not q.volts:
            q.volts = 2 * on
            note.append(f'≥{2 * on:g} V taken: twice net {net}')
        elif on:
            q.volts = max(q.volts, MARGIN * on)
        elif tvs and tvs[2] * 1.001 > (q.volts or 0):
            q.volts = tvs[2]
            note.append(f'≥{tvs[2]:g} V taken: {tvs[0]} on {net} stands off that much')
        elif not q.volts:    # not the cheapest there is, which is often 6.3 V
            q.volts = 16 if search(parts, replace(q, volts=16), need)[0] else None
            note.append(f'volts not said by the design{": ≥16 V taken" if q.volts else ""}: check the net')
    good, _ = search(parts, q, need, extra=enough(parts, need))
    if not good:
        return f'nothing in the snapshot does all that is asked with {need} in stock'
    return taken(good[0], need) + ''.join(f'; {n}' for n in note)


def substitute(parts, line, q, need):
    """What to take where the picked part has not the stock: at least as good by the data, or another listing of the same number."""
    p = line.row
    if line.cls in VALUE and p['cls'] == line.cls and p['value'] is not None and q.package:
        on, _, tvs = line.across or (None, None, None)
        least = MARGIN * on if on else tvs[2] if tvs and on is None else 0
        want = Query(cls=p['cls'], value=p['value'], package=q.package, tol=p['tol'], diel=p['diel'], watts=p['watts'], amps=p['amps'],
                     volts=max(p['volts'] or 0, q.volts or 0, least if p['cls'] == 'C' else 0) or None)
        if p['cls'] == 'C':
            want.watts = want.amps = None
            if p['sub'] != CERAMIC:
                return f'no substitute offered for a {p["sub"]}: `kb find`'
        good, _ = search(parts, want, need, extra=enough(parts, need))
        if good:
            return 'instead ' + taken(good[0], need)
    else:
        other = [o for o in parts.named(p['mfr']) if o['lcsc'] != p['lcsc'] and o['stock'] >= need
                 and package.fits(o['pkg'], line.part['footprint'])[0] != 'no']
        if other:
            o = max(other, key=lambda o: (o['basic'], o['stock']))
            return f'the same number also as C{o["lcsc"]} ({o["maker"].split("(")[0].strip()[:24]}, {o["pkg"]}, stock {count(o["stock"])} {age(o)} days ago)'
    return 'no substitute by the data: `--live` for today\'s stock, or `kb find`'


def rate(line):
    """A capacitor's, fuse's or resistor's volts against those of its nets. `line.rated` is left at (volts or None, net) where they are not known."""
    line.rated = None
    if line.drawn() or line.across is None or line.cls != 'C' and line.cls != 'R' and line.prefix != 'F':
        return
    on, net, tvs = line.across
    p, rating = line.row, None
    if p and p['cls'] == line.cls and p['volts']:
        rating = p['volts']
    elif line.cls == 'C':
        rating = max((v for v, _ in line.says().get('volts', [])), default=None)
    elif line.prefix == 'F':
        rating = spec.rating(line.part['value'])
    if on is None:
        if line.cls != 'R':    # a resistor's volts matter too rarely to list them all
            if rating and tvs and rating < tvs[2]:
                line.why['look'].append(f'rated {rating:g} V on {net}, where {tvs[0]} ({tvs[1]}) stands off {tvs[2]:g} V: can the net reach that?')
            else:
                line.rated = rating, net
    elif rating and rating < on:
        line.why['wrong'].append(f'rated {rating:g} V, and {net} is {on:g} V')
    elif rating and rating < MARGIN * on and line.cls == 'C':
        line.why['look'].append(f'rated {rating:g} V on {net} of {on:g} V: under {MARGIN} times')
    elif rating and line.cls == 'C' and p and p['diel'] not in (None, 'C0G') and on >= rating / 2:
        line.notes.append(f'{on:g} V of {rating:g} V rated: much less capacitance there, see the maker\'s sheet')
    elif not rating and line.cls == 'C':
        line.notes.append(f'its rating is not known, {net} is {on:g} V')


def brief(p):
    unit = UNIT.get(p['cls'])
    if not unit or p['value'] is None:    # who makes it: a number may buy another maker's copy
        return f'{p["pkg"]}, {maker(p) or "maker not named"}'
    return ' '.join(x for x in (spec.eng(p['value'], unit), f'{p["volts"]:g}V' if p['volts'] and p['cls'] == 'C' else '', p['diel'] or '',
                                f'±{p["tol"]:.2g}%' if p['tol'] is not None else '', p['pkg']) if x)


def identify(parts, line, need):
    """Sets line.row, or says why there is none."""
    if line.orders:
        if len(line.orders) > 1:
            line.why['look'].append(f'several order numbers, only the first is looked at here: {" ".join(line.orders)}')
        line.row = parts.get(int(line.orders[0][1:]))
        if not line.row:
            line.why['look'].append(f'{line.orders[0]}{line.where} is not in the snapshot, which does not mean it is not sold: `kb show {line.orders[0]} --live` says what it is')
        elif line.mpns and not any(key(m) == line.row['key'] for m in line.mpns):
            a, b = alnum(line.mpns[0]), alnum(line.row['mfr'])
            if not (a.startswith(b) or b.startswith(a)):
                line.why['look'].append(f'{line.orders[0]} buys {line.row["mfr"]}, the part number field says {line.mpns[0]}')
    elif line.mpns:
        found = parts.named(line.mpns[0])
        if found:
            line.row = max(found, key=lambda p: (p['stock'] >= need, p['basic'], -(price(p, need) or 1e9)))
            line.by_name = f'by part number{line.where}, no order number in the design' + (f', {len(found)} listings' if len(found) > 1 else '')
        else:
            near = parts.near(line.mpns[0])
            line.why['look'].append(f'part number {line.mpns[0]}{line.where} is not in the snapshot (that does not mean it is not sold)' +
                                    (': close: ' + ', '.join(f'C{p["lcsc"]} {p["mfr"]}' for p in near) if near else ''))


def looks_like_a_number(value):
    """The words of a value that may be a part number: none of a symbol's name ('Conn_01x04'), a frequency or a rating."""
    if re.match(r'(Conn|SW|LED|USB_C_Receptacle|SolderJumper|TestPoint|Screw)[_ ]|.*\d\s?[kMG]?Hz', value, re.I):
        return []
    return [t for t in re.split(r'[_\s]', value) if len(t) >= 5 and re.search(r'[A-Za-z]', t) and re.search(r'\d', t)
            and not re.fullmatch(r'\d+(\.\d+)?([pnumkMG]?[AVWFHR]?|%)([-/]\d+(\.\d+)?[AVW])?', t)]


def on_footprint(pkg, mfr, part, about=''):
    """(verdict, why) of a package on a part's footprint: by the two names; where they don't say, by the pads, or by the
    footprint being named for this very part. `about`: the data's words on the part, for a header."""
    verdict, reason = package.fits(pkg, part['footprint'])
    if verdict != 'unsure':
        return verdict, reason
    if header := package.header(f'{about} {pkg}', part['footprint'], part.get('land')):
        return header
    pads = package.by_pads(pkg, part.get('land'), part.get('fab'))
    if pads and pads[0] == 'probable':
        return pads
    short, mine = part['footprint'].split(':')[-1], alnum(mfr)
    if len(mine) >= 6 and mine in alnum(short) or any(len(a := alnum(t)) >= 6 and a in alnum(short) and mine.startswith(a) for t in re.split(r'[_ ]', short)):
        return 'probable', 'the footprint is named for this part'
    return pads or (verdict, reason)


def compare(line, q):
    """What the part behind the number is, against what the design says."""
    p, part, why = line.row, line.part, line.why
    name = f'C{p["lcsc"]} ({p["mfr"]})'
    if line.cls:
        if p['cls'] != line.cls and not (line.cls == 'L' and p['cls'] == 'bead'):
            if not p['cls']:
                why['look'].append(f'{name}{line.where} is listed as "{p["sub"] or "nothing"}" ({textwrap.shorten(p["descr"], 60, placeholder=" ...")}): a {WORD[line.cls]}?')
            else:
                why['wrong'].append(f'{name}{line.where} is a {p["sub"]} ({brief(p)}), not a {WORD[line.cls]}')
                return
        elif line.cls in VALUE:
            if q.value is None and any(alnum(t) == alnum(p['mfr']) for t in looks_like_a_number(part['value'])):
                pass    # the value is the part number
            elif q.value is None:
                why['look'].append(f'value "{part["value"]}" not read as a number: {name} is {brief(p)}')
            elif p['value'] is None:
                why['look'].append(f'the data do not say the value of {name}')
            elif not spec.same(p['value'], q.value):
                why['wrong'].append(f'{name}{line.where} is {spec.eng(p["value"], UNIT[line.cls])}, the design says {spec.eng(q.value, UNIT[line.cls])}')
        for what, has, ok, unit in (('volts', p['volts'], lambda a, b: a >= b, 'V'), ('tol', p['tol'], lambda a, b: a <= b, '%'),
                                    ('watts', p['watts'], lambda a, b: a >= b * 0.98, 'W'), ('diel', p['diel'], spec.dielectric_does, '')):
            asked = getattr(q, what)
            if asked is None:
                continue
            label = {'volts': 'rated volts', 'tol': 'tolerance', 'watts': 'power', 'diel': 'dielectric'}[what]
            if has is None:
                why['look'].append(f'the design asks {asked}{unit}, the data do not say the {label} of {name}')
            elif not ok(has, asked):
                why['wrong'].append(f'{label} of {name}: {has:.3g}{unit}' if unit else f'{label} of {name}: {has}')
                why['wrong'][-1] += (f', the design says {asked:.3g}{unit}' if unit else f', the design says {asked}') + f' ({line.asker[what]})'
    else:
        tokens = looks_like_a_number(part['value'])
        mine = alnum(p['mfr'])
        if tokens and not any((a := alnum(t)) in mine or mine in a or len(prefix(a, mine)) >= max(5, len(a) * 7 // 10) for t in tokens):
            why['look'].append(f'value says {part["value"]}, {name} is {p["mfr"]}: the same part?')
        if p['cls'] in ('xtal', 'osc') and p['value'] and (hz := spec.hertz(part['value'])) and not spec.same(hz, p['value']):
            why['wrong'].append(f'{name} is {spec.eng(p["value"], "Hz")}, the value says {spec.eng(hz, "Hz")}')
        colours = [c for c in ('red', 'green', 'blue', 'yellow', 'white', 'orange') if part['value'].lower() == c]
        if p['cls'] == 'led' and colours and p['colour'] and colours[0] not in p['colour'].lower():
            why['wrong'].append(f'{name} is {p["colour"]}, the value says {part["value"]}')

    footprint = part['footprint']
    if not footprint:
        why['look'].append('no footprint')
        return
    verdict, reason = on_footprint(p['pkg'], p['mfr'], part, f'{p["sub"]} {p["attrs"]} {p["descr"]}')
    short = footprint.split(':')[-1]
    if verdict == 'no':
        why['wrong'].append(f'{name} does not go on this footprint: {reason}')
    elif verdict == 'unsure':
        why['look'].append(f'package: {reason} (C{p["lcsc"]})')
    elif verdict == 'probable':
        line.probable.append(reason)
    if 'drawn' in part:
        why['look'].append(f'the schematic names footprint {part["drawn"].split(":")[-1]}, the board has {short}')


def prefix(a, b):
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return a[:n]


def alternative(parts, line, q, need):
    """A basic or preferred part, or a much cheaper one, that does all the picked one does and all the design asks."""
    p = line.row
    if p['cls'] not in ('R', 'C') or line.cls != p['cls'] or p['value'] is None or line.why['wrong'] or not q.package:
        return None
    if p['cls'] == 'C' and (p['sub'] != CERAMIC or not p['volts'] or not p['diel'] or p['tol'] is None):
        return None
    if p['cls'] == 'R' and (p['tol'] is None and p['value'] or 'Chip Resistor' not in p['sub']):
        return None
    want = Query(cls=p['cls'], value=p['value'], package=q.package, tol=p['tol'], diel=p['diel'])
    if p['cls'] == 'C':
        want.volts = max(p['volts'], q.volts or 0)
    else:
        want.watts = p['watts']
    good, _ = search(parts, want, need, extra=enough(parts, need))
    mine = price(p, need) or 0
    for o in good:
        if o['lcsc'] == p['lcsc'] or package.fits(o['pkg'], line.part['footprint'])[0] == 'no':
            continue
        theirs = price(o, need)
        if theirs is None:
            continue
        saved = (mine - theirs) * need
        fee = p['basic'] == 0 and o['basic'] > 0
        if fee or o['basic'] >= p['basic'] and saved >= 1 and theirs < 0.8 * mine:
            return (f'C{p["lcsc"]} ({KIND[p["basic"]]}, ${mine:.3g}) -> C{o["lcsc"]} {o["mfr"]} ({brief(o)}, {KIND[o["basic"]]}, ${theirs:.3g}, '
                    f'stock {count(o["stock"])} {age(o)} days ago)' + (f', saves ${saved:.2f}' if saved >= 1 else '') + (', no fee for its kind' if fee else '') +
                    (', maker not named' if maker(p) and not maker(o) else ''))


def lines_of(design, told=None):
    lines, skipped, nets = {}, collections.Counter(), volts.Nets(design['parts'], told)
    for ref in sorted(design['parts'], key=ref_order):
        part = design['parts'][ref]
        if part['dnp']:
            skipped['not populated'] += 1
        elif part['no_bom']:
            skipped['not in the parts list'] += 1
        elif NOT_BOUGHT.search(part['footprint'] + ' ' + part['value']):
            skipped['test points, holes, jumpers, logos'] += 1
        else:
            line = Line(ref, part)
            line.across = nets.across(part)
            same = (line.prefix, part['value'], part['footprint'], part.get('drawn'), tuple(line.orders), tuple(line.mpns), line.where,
                    tuple(sorted((k, v) for k, v in line.fields.items() if SPEC_FIELD.search(k) or TEXT_FIELD.fullmatch(k))),
                    tuple(sorted(tuple(w) for w in line.why.values())),                     line.across and (line.cls == 'C' or line.prefix == 'F' or (line.across[0] or 0) >= 25) and (line.across[0], line.across[2] and line.across[2][2]),
                    part.get('copper'))
            if same in lines:
                lines[same].refs.append(ref)
                lines[same].nets.append(line.across and line.across[1])
            else:
                lines[same] = line
                line.nets = [line.across and line.across[1]]    # of each of `refs`
    return list(lines.values()), skipped


def listed(refs):
    """All of a line's references, on as many lines as they need."""
    return '\n      '.join(textwrap.wrap(' '.join(refs), 96, break_long_words=False, break_on_hyphens=False))


def money(lines, needs, boards, answers):
    """What the parts cost, for one board and for all, each number at the price step of its whole count; and the lines that
    are not in the sums. `answers` {number: what its page said}: its prices go before the snapshot's."""
    sums, out_of, counted, fresh = {1: 0.0, boards: 0.0}, [], set(), {}
    for line in lines:
        if line.drawn():
            continue
        lcsc, p = number(line), line.row
        if (got := answers.get(lcsc)) and got['price']:
            p = fresh[lcsc] = got
        if not lcsc or not p or price(p, 1) is None:
            out_of += line.refs
            continue
        if lcsc not in counted:
            counted.add(lcsc)
            for n in sums:
                count_of = needs[lcsc] // boards * n
                sums[n] += price(p, count_of) * count_of
    text = [f'Parts only (no attrition, assembly or fees): ${sums[1]:.2f} for one board' + (f', ${sums[boards]:.2f} for {boards}' if boards != 1 else '') + '.']
    if fresh:
        text.append(textwrap.fill(f'At today\'s price, from the part page: {" ".join(f"C{n}" for n in fresh)}.', 110, subsequent_indent='  '))
    if priceless := [n for n, got in answers.items() if not got['price'] and n in counted]:
        text.append(f'The page gave no price for {" ".join(f"C{n}" for n in priceless)}: the snapshot\'s is in the sum.')
    if out_of:
        refs = ' '.join(sorted(out_of, key=ref_order))
        text.append(textwrap.fill(f'Not in the sum, {len(out_of)} part{"s" * (len(out_of) != 1)} without a price (no number, or neither the snapshot nor an asked page has one): {refs}', 110,
                                  subsequent_indent='  ', break_long_words=False, break_on_hyphens=False))
    return text


def number(line):
    """The number a line is ordered by, or None."""
    return line.row['lcsc'] if line.row else int(line.orders[0][1:]) if line.orders else None


def today(line, got, need, said):
    """What the part page said of a line's number: (section, text) to add. `said` {number: line}: where its text stands."""
    lcsc = number(line)
    has = f'{need} needed, {got["stock"]} in stock'
    short = got['stock'] < need
    if p := line.row:
        then = f'a figure {age(p)} days old said {p["stock"]}'
        return ('short', f'C{lcsc}: short today: {has} ({then})') if short else (None, f'C{lcsc}: enough today: {got["stock"]} for {need} ({then})')
    first = said.setdefault(lcsc, line)
    footprint = ''
    if got['package'] and line.part['footprint'] and (first is line or first.part['footprint'] != line.part['footprint']):
        verdict, why = on_footprint(got['package'], got['mfr'] or '', line.part, got['described'] or '')
        footprint = f'; on this footprint: {verdict}' + (f' ({why})' if why else '')
    text = f'C{lcsc}{line.where} is not in the snapshot; its page today: {"short, " if short else ""}{has}'
    if first is not line:
        text += f'; the part as said at {first.refs[0]}'
    else:
        text += f', {got["kind"]}' if got['kind'] else ''
        if got['described']:
            text += f'; {got["mfr"] or "maker not named"}, {got["described"].removesuffix(" ROHS")}'
        if not got['price']:
            text += '; the page gives no price'
    return 'short' if short else 'look', text + footprint


def check(parts, design, boards, told=None, ask=None, most=live.MOST):
    """The answer's lines, and {ref: (section, reasons, C number)} for the tests. most: so many numbers are asked about, None: all"""
    lines, skipped = lines_of(design, told)
    better, results, unseen = [], {}, collections.defaultdict(list)
    kinds, ages = {}, []
    needs = collections.Counter()    # {number: of all lines together}
    for line in lines:
        identify(parts, line, len(line.refs) * boards)
        if number(line):
            needs[number(line)] += len(line.refs) * boards
    # what to ask first: the numbers the snapshot lacks, then the short ones, the shortest first; then the lowest in stock, which may have none left
    stock = {number(x): x.row['stock'] for x in lines if x.row}
    short = lambda n: n not in stock or stock[n] < needs[n]
    order = sorted(needs, key=lambda n: (n in stock, not short(n), stock.get(n, 0) / (needs[n] if short(n) else 1), n))
    answers, silent, said = {}, [], {}
    for lcsc, got, wrong in ask(order[:most]) if ask and order else ():
        if got:
            answers[lcsc] = got
        else:
            silent.append(f'C{lcsc}: {wrong}')
    parts.today = {n: got['stock'] for n, got in answers.items()}
    for line in lines:
        need = needs[number(line)] or len(line.refs) * boards
        q = line.asked()
        p = line.row
        if re.search(r'(^|[_ ])(NM|NC|DNP|DNF|DNI)$', line.part['value']):
            line.why['look'].append(f'value {line.part["value"]} reads as "not to be mounted", but the part is not marked DNP')
        if p:
            compare(line, q)
        rate(line)
        if got := answers.get(number(line)):
            section, text = today(line, got, need, said)
            if not p and got['kind']:
                kinds[number(line)] = 2 if got['kind'] == 'basic' else 0
            if not p:    # in place of "is not in the snapshot"
                line.why['look'] = [r for r in line.why['look'] if 'is not in the snapshot' not in r]
            if section:
                line.why[section].append(text)
            else:
                line.notes.append(text)
            if section == 'short' and not p and (instead := suggest(parts, line, line.asked(), need)):
                line.why['short'].append(instead if instead.startswith('nothing') else f'instead {instead}')
        if line.rated:
            for ref, net in zip(line.refs, line.nets):
                unseen[line.rated[0], net].append(ref)
        if p:
            if line.why.get('wrong') and (instead := suggest(parts, line, line.asked(), need)):
                line.why['wrong'].append(instead if instead.startswith('nothing') else f'instead {instead}')
            ages.append(age(p))
            got = answers.get(p['lcsc'])
            if (got['stock'] if got else p['stock']) < need:
                if not got:
                    line.why['short'].append(f'C{p["lcsc"]}: short by a figure {age(p)} days old: {need} needed, {p["stock"]} in stock then')
                if not line.why.get('wrong'):
                    line.why['short'].append(substitute(parts, line, line.asked(), need))
            kinds[p['lcsc']] = p['basic']
            if other := alternative(parts, line, q, need):
                better.append((line, other))
        elif line.drawn():
            why = 'its pads have no paste and no holes' if line.part.get('copper') else 'its footprint is named as copper of the board'
            line.why['none'].append(f'likely no part to buy ({why}): exclude it from the BOM?')
        elif not line.orders and not line.mpns:
            text = suggest(parts, line, q, need)
            if not text:
                guess = [(t, f) for t in looks_like_a_number(re.sub(r'_C\d+$', '', line.part['value'])) + [line.part['value']] if (f := parts.named(t))]
                if guess:
                    best = max(guess[0][1], key=lambda o: (o['stock'] >= need, o['basic'], o['stock']))
                    fit, reason = package.fits(best['pkg'], line.part['footprint'])
                    text = f'the value reads as a part number: C{best["lcsc"]} {best["mfr"]} ({best["pkg"]}; footprint: {fit}{": " + reason if reason else ""})'
                elif near := next((found for t in looks_like_a_number(line.part['value']) if (found := parts.near(t))), None):
                    text = 'no part has exactly this number; these begin with it: ' + ', '.join(f'C{o["lcsc"]} {o["mfr"]} ({o["pkg"]})' for o in near)
            line.why['none'].append(text or 'nothing to go by: pick one with `kb find`')
    by = collections.defaultdict(list)
    for line in lines:
        section = next((s for s, _ in SECTIONS if line.why.get(s)), 'fits')
        reasons = [r for s, _ in SECTIONS for r in line.why.get(s, [])] + line.notes
        if line.by_name:
            reasons.append(line.by_name)
        if section == 'fits' and line.probable:
            reasons = [f'? {r}' for r in line.probable] + reasons
        refs, who = line.refs, listed(line.refs)
        head = f'{who}  {line.part["value"]}  {line.part["footprint"].split(":")[-1][:40] or "(no footprint)"}'
        if section == 'fits':
            p = line.row
            mark = '?' if line.probable else ' '
            text = f' {mark}{"v" if line.rated else " "} {head}  = C{p["lcsc"]} {p["mfr"]} ({brief(p)}, {KIND[p["basic"]]})' + (': ' + '; '.join(reasons) if reasons else '')
        else:
            text = f'  {head}\n      ' + '\n      '.join(dict.fromkeys(reasons))
        by[section].append(text)
        for ref in refs:
            results[ref] = (section, reasons, line.row and line.row['lcsc'])
    name = design['project'].split('/')[-1]
    out = [f'{name}: {sum(len(x.refs) for x in lines)} parts to buy on {len(lines)} lines, for {boards} board{"s" * (boards != 1)}.  ' +
           ', '.join(f'{s} {len(by[s])}' for s, _ in SECTIONS),
           'FITS: the number buys what the design says and goes on the footprint; not that it is right for the circuit.']
    for section, title in SECTIONS:
        if by[section]:
            out += ['', title, *by[section]]
    if better:
        out += ['', 'BASIC OR CHEAPER, as good by the data (ask the person before changing, and `kb show C.. --live` before that)']
        out += [f'  {listed(line.refs)}  {other}' for line, other in better]
    if unseen:
        groups = '; '.join(f'{f"{v:g} V" if v else "rating not known"} on {net}: {" ".join(sorted(refs, key=ref_order))}' for (v, net), refs in sorted(unseen.items(), key=lambda i: ('Net-(' in i[0][1], i[0][1], i[0][0] or 0)))
        out += ['', textwrap.fill(f'VOLTS NOT KNOWN from the nets\' names, so these ratings are not checked (find out what feeds them; `--volts NET=V`): {groups}', 110,
                                 subsequent_indent='  ', break_long_words=False, break_on_hyphens=False)]
    out += ['', *money(lines, needs, boards, answers)]
    extended = sum(1 for b in kinds.values() if b == 0)
    out.append(f'{len(kinds)} kinds of part, {extended} of them extended (a fee each).')
    have = {x.row['lcsc']: (x.row['stock'], f'{age(x.row)} d old') for x in lines if x.row}
    have |= {n: (got['stock'], 'today') for n, got in answers.items()}
    much = [f'C{n} {needs[n]} of {s} ({when})' for n, (s, when) in have.items() if needs[n] <= s < 10 * needs[n]]
    if much:
        out.append(textwrap.fill(f'Takes more than a tenth of the stock: {"; ".join(much)}.', 110, subsequent_indent='  '))
    doubtful = sum(map(short, order))
    if silent:
        out.append('Asked live, without an answer: ' + '; '.join(silent))
    if ask and (left := [n for n in order if n not in answers and not any(s.startswith(f'C{n}:') for s in silent)]):
        out.append(textwrap.fill(f'Asked today: {len(answers) + len(silent)} of {len(order)} numbers, those most in doubt. NOT ASKED, so by the old figure only, and any of them may have none left today '
                                 f'(`--live-all` asks about all): {" ".join(f"C{n}" for n in left)}', 110, subsequent_indent='  '))
    elif order and not ask:
        out.append(f'`--live` asks the part page today about {min(len(order), live.MOST)} number{"s" * (len(order) != 1)}: ' + (f'the {doubtful} short or not in the snapshot first, then ' if doubtful else '') + 'the lowest in stock.' + ' `--live-all`: about all, before an order' * (len(order) > live.MOST))
    if ages:
        out.append(f'Stock is {min(ages)} to {max(ages)} days old: what was in stock then may have none today' + ('.' if ask else ', and nothing here tells it.'))
    if skipped:
        out.append('Left out: ' + ', '.join(f'{n} {what}' for what, n in skipped.items()) + '.')
    out.append('Not checked: lifecycle (the data have none), capacitance under DC bias, volts of diodes, transistors and ICs, pinout and polarity '
               'against the footprint, data sheets.')
    return out, results
