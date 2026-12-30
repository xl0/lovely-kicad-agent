"""A board as the text that the placer (router/placer.cpp) reads: parts, pads, nets, what is fixed, and what belongs to what."""
import collections
import functools
import math
import re

from kipy.board_types import Pad, Via, Zone
from kipy.geometry import Angle, Vector2
from kipy.proto.board import board_pb2, board_types_pb2 as bt

from . import along
from .board import from_segment
from .room import partner
from .boardio import EDGE, HOLE, MM, PAD, TRACK, Rules, arc_line, bare_places, flat, hull, in_board, outline_of, pasted, ratsnest, shape_lines

VERSION = 7  # of the text, as router/placer.cpp has it
WIDER = 8  # mm: of a board only the piece round an area counts, wider by that much
YARD = {bt.BL_F_CrtYd: 0, bt.BL_B_CrtYd: 1}
FAB, SILK = {bt.BL_F_Fab: 0, bt.BL_B_Fab: 1}, {bt.BL_F_SilkS: 0, bt.BL_B_SilkS: 1}
GROUND = re.compile(r'(^|[/_])(A|D|P|S|C)?GND|(^|/)VSS|(^|/)(A|D|P)?EARTH', re.I)
SUPPLY = re.compile(r'(^|.*/)(\+|V(CC|DD|IN|BUS|OUT|SYS|BAT)|\d+V\d*)')
IN, OUT, PASSIVE, POWER_IN, POWER_OUT = 1, 2, 4, 8, 9  # KiCad's EPT_ numbers of pin types that matter here
SUPPLIES = re.compile(r'[APD]?V(I|IN|O|OUT|CC|DD|SYS|BUS|BAT)\d*')  # names of pins
PLUG = re.compile(r'conn(ector)?[_:-]|pin_?(header|socket)|(^|[_:-])(idc|dsub|d-sub|rj45|jst|molex|terminal_?block|barrel_?jack|usb_[abc])', re.I)  # names of footprints of connectors
PIN = 1.2  # mm: plated pads from this size on are those of wires, not of a chip's holes
DECOUPLE, SERIES = 3, 5  # mm: no farther from its pin should be the first capacitor of a supply and those of a crystal; a resistor in series and a crystal
BESIDE = 8  # mm from a pin: a part lies at it
DENSE, MANY, CROWDED, OUTER, DEEP = 40, 10, 0.8, 1.5, 3  # a chip with so many pads, of which so many lines leave by one edge, so many per mm of it: pads so near to the edge
# go there, and so deep before it the ground is theirs, mm
LINE, PAIR, LONE = 4, 60, 10  # mm of track that a mm2 there costs, for each line per mm; on the way of a pair; on that of one line
STRAPS = 3  # so many pulls at one chip are its straps
FAR = 15  # mm from its pin: a part that lies on the board and so far off may be meant for something else
REACHES = 1.0  # mm: a connector so near to the edge is plugged from outside
SHEET = 0.2  # weight of lying near the largest chip of the same sheet, where a line's length counts 1
FRAME = 3  # so many parts inside another without a courtyard: it is a frame or stands above them
LARGE = 47e-6  # F, or so many mm2: a capacitor for a whole net, at what feeds it
LARGE_BODY = 30
FEEDS = re.compile(r'V?OUT\d*|VO\d*|SW\d*|LX\d*|VREG|LDO\w*')  # names of pins that a supply comes from
PLANE = 0.3  # a net whose zones cover that much of the board on one layer is joined by vias: its lines count as none


def loops(lines):
    """Closed polygons from pieces of outline that meet end to end"""
    out, open_ = [], []
    for line in lines:
        (out if len(line) > 3 and math.dist(line[0], line[-1]) < 0.02 else open_).append(list(line))
    while open_:
        line = open_.pop()
        while math.dist(line[0], line[-1]) > 0.02 or len(line) < 4:
            k = next((k for k, o in enumerate(open_) if min(math.dist(line[-1], o[0]), math.dist(line[-1], o[-1])) < 0.02), None)
            if k is None:
                break
            o = open_.pop(k)
            line += (o if math.dist(line[-1], o[0]) < 0.02 else o[::-1])[1:]
        out.append(line)
    return [p[:-1] if math.dist(p[0], p[-1]) < 0.02 else p for p in out if len(p) > 2]


class Part:
    """What the placer has to know of a footprint. Its frame: unturned, on the back mirrored already"""

    def __init__(self, f):
        self.item, self.id = f, f.id.value
        self.ref, self.value = f.reference_field.text.value, f.value_field.text.value
        self.name = f'{f.definition.id.library}:{f.definition.id.name}'
        self.side, self.locked = int(f.layer == bt.BL_B_Cu), f.locked
        self.x, self.y, self.angle = f.position.x / MM, f.position.y / MM, f.orientation.degrees
        self.pads, drawn, self.keeps, fab, silk = [], collections.defaultdict(list), [], [], []
        for i in f.definition.items:
            if isinstance(i, Pad):
                self.pads.append(i)
            elif isinstance(i, Zone) and i.is_rule_area():
                self.keeps.append(i)
            elif getattr(i, 'layer', None) in YARD and hasattr(i.proto, 'shape'):
                drawn[YARD[i.layer]] += shape_lines(i.proto.shape)
            elif hasattr(i.proto, 'shape'):
                for layers, to in ((FAB, fab), (SILK, silk)):
                    if layers.get(i.layer) == self.side:
                        to += [p for line in shape_lines(i.proto.shape) for p in line]
        self.yards = {side: q for side, lines in drawn.items() if (q := loops(lines))}
        # The room it takes on its side, where no courtyard says so: the body as drawn for the assembly, or on the silkscreen, with its pads
        soldered = [p for q in self.pads for x in q.padstack.layers[:1] for p in corners(q, x)]
        self.body, self.drawn = None, 'Fab outline' if fab else 'silkscreen outline' if silk else 'pads'
        if fab or silk or soldered:
            self.body = hull((fab or silk) + soldered, 0.1 if fab else 0 if silk else 0.25)
            if fab and silk and size(more := hull(fab + silk + soldered, 0.1)) < 2.5 * size(self.body):  # its outline on the silkscreen, but no emblem beside it
                self.body = hull(self.body + more)
        self.letters = re.match(r'[A-Za-z]*', self.ref)[0].upper()
        self.nets = [p.net.name if p.net else '' for p in self.pads]
        two = len(self.pads) == 2 and self.letters not in ('CN', 'CON', 'CONN')
        self.is_c, self.is_r = (self.letters == x or two and self.letters[:1] == x for x in 'CR')  # also CB7, RC3


def corners(pad, layer):
    """The box of a pad in the frame of its footprint"""
    x, y, w, h, a = boxed(pad, layer)
    c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
    return [(x + i * w * c + j * h * s, y - i * w * s + j * h * c) for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def boxed(pad, layer):
    """(x, y, half width, half height, angle) of a pad in the frame of its footprint"""
    a = math.radians(pad.padstack.angle.degrees)
    c, s = math.cos(a), math.sin(a)
    p = [(x * c - y * s, x * s + y * c) for x, y in outline_of(pad, layer)]
    x0, x1, y0, y1 = (f(q[k] for q in p) for k in (0, 1) for f in (min, max))
    x, y = (x0 + x1) / 2, (y0 + y1) / 2
    return x * c + y * s, -x * s + y * c, (x1 - x0) / 2, (y1 - y0) / 2, math.degrees(a)


def segment_near(a, b, polygon, far):
    """Does the line a-b come so near to a polygon, or into it?"""
    n = max(1, int(math.dist(a, b) / far))
    sides = list(zip(polygon, polygon[1:] + polygon[:1]))
    for k in range(n + 1):
        x, y = (p + (q - p) * k / n for p, q in zip(a, b))
        if any(from_segment((x, y), *s) < far for s in sides) or sum((p[1] > y) != (q[1] > y) and x < (q[0] - p[0]) * (y - p[1]) / (q[1] - p[1]) + p[0] for p, q in sides) % 2:
            return True
    return False


def edges_of(board, footprints):
    out = [line for s in board.get_shapes() if s.layer == bt.BL_Edge_Cuts for line in shape_lines(s.proto.shape)]
    out += [in_board(f, line) for f in footprints for i in f.definition.items if getattr(i, 'layer', None) == bt.BL_Edge_Cuts and hasattr(i.proto, 'shape')
            for line in shape_lines(i.proto.shape)]
    return out


def size(p):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1]))) / 2


def outline_area(board, footprints):
    """mm2 inside the board's outline"""
    edges = edges_of(board, footprints)
    xs, ys = [p[0] for e in edges for p in e], [p[1] for e in edges for p in e]
    if not xs:
        raise ValueError('the board has no outline')
    return max(map(size, loops(edges)), default=0) or (max(xs) - min(xs)) * (max(ys) - min(ys))


def planes_of(board, area):
    """{net: 1 or 2} of nets that a zone joins nearly everywhere: 1: on an inner layer, 2: only between the tracks of the outer ones"""
    covered = collections.Counter()
    for z in board.get_zones():
        if z.net and z.net.name and z.proto.type == bt.ZT_COPPER:  # no teardrops
            for layer in z.layers:
                covered[z.net.name, layer] += sum(size(flat(q.outline)) for q in z.proto.outline.polygons)
    large = {k for k, mm2 in covered.items() if mm2 > PLANE * area}
    return {net: 1 if any(n == net and x not in (bt.BL_F_Cu, bt.BL_B_Cu) for n, x in large) else 2 for net, _ in large}


class Role:
    """What a part is for: `what` it does, `of` which part (reference), `pin`: (part, pad) by their places in the lists"""

    def __init__(self, what, of, pin, text, asked=None, within=0, grave=1):
        self.what, self.of, self.pin, self.text = what, of, pin, text
        self.within = within  # mm, from the middle of a pad to that of the other, that it should be no farther from its pin; 0: no such limit
        self.grave = grave  # where not all find room at their pins: how much more than for others a mm too far counts
        self.asked = asked  # the pin that the person is asked about

    def __str__(self):
        return self.text


def is_crystal(p):
    return p.letters in ('Y', 'XT') or bool(re.search('crystal|resonator|oscillator', p.name, re.I))


def is_connector(p):
    return len(p.pads) > 1 and not is_crystal(p) and (p.letters in ('J', 'P', 'CN', 'CON', 'USB', 'X') or bool(PLUG.search(p.name)))


def is_chip(p):
    return not is_connector(p) and (p.letters in ('U', 'IC', 'Q', 'A', 'M', 'MK', 'MIC', 'B', 'T', 'PS', 'VR') or len({n for n in p.nets if n}) > 4 and p.letters not in ('RN', 'SW', 'H', 'TP'))


def is_light(p):
    return p.letters == 'LED' or bool(re.search(r'(^|:)LED', p.name))


def farads(value):
    """The size of a capacitor by its value text (100n, 4u7, 0.1uF), None if it can't be read"""
    m = re.match(r'\s*(\d+)([.,]\d+)?\s*([pnuµμm])?(\d+)?', value)
    if not m:
        return None
    return float(m[1] + ((m[2] or '').replace(',', '.') or f'.{m[4] or 0}')) * {'p': 1e-12, 'n': 1e-9, 'm': 1e-3, None: 1e-6}.get(m[3], 1e-6)


def bodies(parts):
    """{place in the list: polygon} of the parts without a courtyard on their side: the room they take there. Not of a frame, with others inside as they lie"""
    out = {i: in_board(p.item, p.body) for i, p in enumerate(parts) if p.side not in p.yards and p.body}

    def holds(i, q):
        ring = out[i]
        return parts[q].side == parts[i].side and all((b[0] - a[0]) * (parts[q].y - a[1]) - (b[1] - a[1]) * (parts[q].x - a[0]) > 0 for a, b in zip(ring, ring[1:] + ring[:1]))
    return {i: parts[i].body for i in out if sum(q != i and holds(i, q) for q in range(len(parts))) < FRAME}


def depth(p, k):
    """mm from the middle of a pad to the nearest edge of the room its part takes, 0 if the pad reaches out of it"""
    at = p.pads[k].position.x / MM, p.pads[k].position.y / MM
    room = max(p.yards.get(p.side) or [p.body or []], key=len)
    inside = sum((a[1] > at[1]) != (b[1] > at[1]) and at[0] < (b[0] - a[0]) * (at[1] - a[1]) / (b[1] - a[1]) + a[0] for a, b in zip(room, room[1:] + room[:1])) % 2
    return min(from_segment(at, a, b) for a, b in zip(room, room[1:] + room[:1])) if inside else 0


def supplies(parts, planes):
    """({net: [(part, pad)]}, names of the grounds, of the supplies) by the names of nets, the pins of chips and the capacitors on them"""
    of_net = collections.defaultdict(list)
    for i, p in enumerate(parts):
        for k, net in enumerate(p.nets):
            if net:
                of_net[net].append((i, k))
    fed = lambda q: q.proto.symbol_pin.type in (POWER_IN, POWER_OUT) or SUPPLIES.fullmatch((q.proto.symbol_pin.name or '').upper())
    ground = {n for n in of_net if GROUND.search(n)}
    return of_net, ground, {n for n, pads in of_net.items() if n not in ground and (n in planes or any(fed(parts[i].pads[k]) for i, k in pads if is_chip(parts[i])) or SUPPLY.match(n)
                                                                                 or sum(parts[i].is_c and bool(set(parts[i].nets) & ground) for i, _ in pads) > 1)}


def roles(parts, planes, asked, lying=frozenset(), fetch=()):
    """What has to be near what, from the netlist: [(weight, part, pad, part, pad)] by their places in the lists, and {part: Role}. asked:
    {reference: a pad or part} to go by instead. lying: places in the list of those that lie on the board: somebody meant them so.
    fetch: references of parts to which all that belongs is to be brought, from wherever it lies"""
    of_net, ground, supply = supplies(parts, planes)
    kind = lambda i, k: parts[i].pads[k].proto.symbol_pin.type
    pin = lambda i, k: (parts[i].pads[k].proto.symbol_pin.name or '').upper()
    crystal, connector = (lambda i: is_crystal(parts[i])), (lambda i: is_connector(parts[i]))
    chip = lambda i: is_chip(parts[i])
    quartz = lambda i: parts[i].letters in ('Y', 'XT') or bool(re.search('crystal|resonator', parts[i].name, re.I))
    sheet = functools.cache(lambda i: tuple(x.value for x in parts[i].item.proto.symbol_path.path)[:-1])  # a message of all of the part each time
    large = lambda i: (farads(parts[i].value) or 0) >= LARGE or bool(parts[i].body) and size(parts[i].body) > LARGE_BODY
    # What a net comes from: outputs of regulators, coils of those that switch, else a plug
    feeding = lambda net: ([x for x in of_net[net] if chip(x[0]) and (kind(*x) == POWER_OUT or FEEDS.fullmatch(pin(*x)))] or [x for x in of_net[net] if parts[x[0]].letters == 'L']
                           or [x for x in of_net[net] if connector(x[0])] or [x for x in of_net[net] if parts[x[0]].letters in ('F', 'D')])
    terms, told = [], {}
    two = [i for i, p in enumerate(parts) if p.ref not in asked and len({n for n in p.nets if n}) == 2 and len(p.pads) in (2, 4)]

    far = lambda i, j: math.dist((parts[i].x, parts[i].y), (parts[j].x, parts[j].y))
    pin_at = lambda i, k: in_board(parts[i].item, [(parts[i].pads[k].position.x / MM, parts[i].pads[k].position.y / MM)])[0]
    to_pin = lambda i, g: min(math.dist(pin_at(i, k), pin_at(*g)) for k, n in enumerate(parts[i].nets) if n == parts[g[0]].nets[g[1]])
    # Of one between a plug and a chip: it lies at the plug, or nowhere yet: then where the line comes in
    at_plug = lambda i, plug, other: to_pin(i, plug) < min(to_pin(i, other), BESIDE) or i not in lying
    # Decoupling: each supply net's capacitors shared out over the supply pins of its chips, the smallest first, one a pin
    by_net = collections.defaultdict(list)
    for i in two:
        if parts[i].is_c:
            n = set(parts[i].nets)
            if n & ground and n & supply:
                net = next(iter(n & supply))
                if large(i) and (from_ := [x for x in feeding(net) if sheet(x[0]) == sheet(i)]):
                    j, m = from_[sum(r.what == 'bulk of' and r.of in {parts[x[0]].ref for x in from_} for r in told.values()) % len(from_)]
                    terms.append((1, i, parts[i].nets.index(net), j, m))
                    told[i] = Role('bulk of', parts[j].ref, (j, m), f'for all of {net}, at {parts[j].ref}.{parts[j].pads[m].number} that feeds it')
                else:
                    by_net[net].append(i)
    load, alike = collections.Counter(), collections.Counter((p.name, p.value) for p in parts)
    for net, caps in sorted(by_net.items()):
        # The pins to share them out over: of chips, neighbours nearer than 1.2 mm as one; then those of connectors
        def grouped(pins):
            groups = []
            for i, k in pins:
                at = lambda k: (parts[i].pads[k].position.x / MM, parts[i].pads[k].position.y / MM)
                if not any(g[0] == i and math.dist(at(g[1]), at(k)) < 1.2 for g in groups):
                    groups.append((i, k))
            return groups
        chips = grouped((i, k) for i, k in of_net[net] if chip(i) and (kind(i, k) != PASSIVE or len(parts[i].pads) > 3))
        chips = [g for g in chips if parts[g[0]].letters not in ('Q', 'T')] or chips
        plugs = grouped((i, k) for i, k in of_net[net] if connector(i))
        common = collections.Counter((parts[i].name, k) for i, k in of_net[net])  # chips that are the same get theirs at the same pin
        for big in (False, True):  # small ones first; one a pin of each kind, the rest stays free on its net
            groups, taken = [*chips, *plugs], set()
            of = {parts[g[0]].ref for g in chips}

            def serve(c, i, k):
                taken.add((i, k))
                load[i, net, big] += 1
                s, e = parts[c].nets.index(net), next(a for a, n in enumerate(parts[c].nets) if n in ground)
                terms.append((1 if big else 3, c, s, i, k))
                at = lambda a: (parts[i].pads[a].position.x, parts[i].pads[a].position.y)
                if grounds := [a for a, n in enumerate(parts[i].nets) if n == parts[c].nets[e]]:
                    terms.append((0.3 if big else 1, c, e, i, min(grounds, key=lambda a: math.dist(at(a), at(k)))))
                told[c] = Role('decouples', parts[i].ref, (i, k), f'decouples {parts[i].ref}.{parts[i].pads[k].number} ({net})')
            def lies_at(c, g):
                """How far from this chip it lies now, 0 beside it: somebody may have meant it so"""
                p, q = parts[c], parts[g[0]]
                r = max((math.dist((0, 0), x) for x in q.body or ()), default=0)
                return max(0, round((math.dist((p.x, p.y), (q.x, q.y)) - r) / 5))
            # What lies at a chip already is for the pin that is nearest; chips with their like get theirs at the same pins, below
            ours = [c for c in caps if ((farads(parts[c].value) or 1) >= 1e-6) == big]
            for _, c, g in sorted((to_pin(c, g) + (g in plugs) * BESIDE / 2, c, g) for c in ours for g in groups if alike[parts[g[0]].name, parts[g[0]].value] == 1 and (
                    to_pin(c, g) < BESIDE if g in plugs else not lies_at(c, g))):
                if c not in told and g not in taken:
                    serve(c, *g)
            for c in ours:  # more of them than pins
                if c not in told and (near := [g for g in chips if alike[parts[g[0]].name, parts[g[0]].value] == 1 and not lies_at(c, g)]):
                    serve(c, *min(near, key=lambda g: math.dist((parts[c].x, parts[c].y), pin_at(*g))))
            for c in sorted((i for i in caps if i not in told and ((farads(parts[i].value) or 1) >= 1e-6) == big), key=lambda i: (farads(parts[i].value) or 1, parts[i].ref)):
                left = [g for g in groups if g not in taken]
                if home_ := [g for g in chips if sheet(g[0]) == sheet(c)]:  # at a chip of its own sheet, if need be as the second there
                    left = [g for g in left if g in home_] or home_
                if all(g in plugs for g in left) and chips:  # rather a second one at a chip than one at a plug
                    left = chips
                if not left:
                    break
                i, k = min(left, key=lambda g: (g in plugs, sheet(g[0]) != sheet(c), min(lies_at(c, g), 2) if len(of) > 1 else 0, load[g[0], net, big], kind(*g) != POWER_IN, -common[parts[g[0]].name, g[1]], groups.index(g)))
                if (i, k) in taken and c in lying:
                    continue  # it lies on the board, and that pin has one: somebody meant it for something else
                serve(c, i, k)

    # Those that one chip alone uses: between two of its pins (charge pumps, bootstraps), or from a pin that only it has
    for i in two:
        if parts[i].is_c and i not in told:
            if any(quartz(j) for net in set(parts[i].nets) - ground for j, _ in of_net[net]):
                continue  # its load, below
            at = {net: {j: k for j, k in of_net[net] if j != i and chip(j)} for net in set(parts[i].nets) if net and net not in ground}
            both = set.intersection(*(set(x) for x in at.values())) if len(at) == 2 else set()
            alone = [(net, x) for net, x in at.items() if len(x) == 1 and net not in supply and net not in planes]
            if alone and (plugs := {j: k for j, k in of_net[alone[0][0]] if connector(j)}):  # from a line between a chip and a plug: at which it lies
                plug = min(plugs, key=lambda j: far(i, j))
                if at_plug(i, (plug, plugs[plug]), next(iter(alone[0][1].items()))):
                    alone[0] = alone[0][0], {plug: plugs[plug]}
            if len(both) == 1:
                j = min(both)
                ends = [(net, at[net][j]) for net in sorted(at)]
            elif alone:
                ends = [(net, x[j]) for net, x in alone[:1] for j in x]
                j = next(iter(alone[0][1]))
            else:
                continue
            terms += [(3, i, parts[i].nets.index(net), j, k) for net, k in ends]
            told[i] = Role('at', parts[j].ref, (j, ends[0][1]), 'between ' * (len(ends) > 1) + 'at ' * (len(ends) == 1) + ' and '.join(f'{parts[j].ref}.{parts[j].pads[k].number}' for _, k in ends) + f' ({ends[0][0]})')

    for net, pads in of_net.items():
        if net in ground or net in planes:
            continue
        chips = [(i, k) for i, k in pads if chip(i)]
        plugs = [(i, k) for i, k in pads if connector(i)]
        for i, k in pads:
            p = parts[i]
            if p.ref in asked or i in told and p.is_c or chip(i) or connector(i):
                continue
            if quartz(i):
                near = [x for x in chips][:1]
                weight, what = 10, 'crystal of'  # it and its way before all that hangs on the pins beside
            elif p.is_c and any(quartz(j) for j, _ in pads):
                near, weight, what = [x for x in pads if quartz(x[0])][:1], 3, 'load of'
            elif fb := [x for x in chips if re.match(r'(V?FB|ADJ|COMP|SENSE|V?SNS|ISEN|SS|RT|BST|BOOT|CB|SET|PROG|ISET|ILIM|REF|VREF|BIAS|RBIAS|RREF|REXT)', pin(*x)) and net not in supply]:
                near, weight, what = fb[:1], 3, 'at the sensitive pin of'
            elif p.is_c and len(chips) == 1 and len(pads) <= 3 and set(p.nets) & ground:  # a pin of its own, as of a regulator inside
                near, weight, what = chips, 3, 'decouples'
            elif p.letters in ('L', 'FB') and (sw := [x for x in chips if re.match(r'(SW|LX|PH|L\d?$|VSW)', pin(*x)) or parts[x[0]].letters in ('U', 'IC') and len(pads) <= 5 and net not in supply]):
                near, weight, what = sw[:1], 4, 'switched by'
            elif p.is_r and len(p.pads) == 2 and len(pads) == 2 and chips and (kind(*chips[0]) != IN or net.startswith('Net-(')) and \
                    not {n for n in p.nets if n != net} & (supply | ground | set(planes)):
                near, weight, what = chips, 1 if kind(*chips[0]) == IN else 2, 'in series at'  # the short side of a resistor in a line
            elif re.search(r'TVS|ESD|PRTR|USBLC|SRV0|TPD\d', p.value + p.name, re.I) and plugs:
                near, weight, what = plugs[:1], 3, 'protects'
            else:
                continue
            for j, m in near:
                if j != i:
                    terms.append((weight, i, k, j, m))
                    told.setdefault(i, Role(what, parts[j].ref, (j, m), f'{what} {parts[j].ref}.{parts[j].pads[m].number}'))
    # A line that joins only this and one larger part: at its pin, as a resistor from a plug's pin to a supply
    for i in two:
        if i not in told and parts[i].ref not in asked:
            for k, net in enumerate(parts[i].nets):
                others = [(j, m) for j, m in of_net[net] if j != i] if net and net not in ground | supply | set(planes) else []
                if len({j for j, _ in others}) == 1 and len(parts[others[0][0]].pads) > 2:
                    j, m = others[0]
                    terms.append((1, i, k, j, m))
                    told[i] = Role('at', parts[j].ref, (j, m), f'at {parts[j].ref}.{parts[j].pads[m].number} ({net})')
                    break
        # From a line between a plug and a chip to a supply or ground
        if i not in told and parts[i].ref not in asked:
            for k, net in enumerate(parts[i].nets):
                if net and net not in ground | supply | set(planes) and set(parts[i].nets) & (ground | supply | set(planes)):
                    plugs, chips = ([x for x in of_net[net] if test(x[0])] for test in (connector, chip))
                    if plugs and chips and len(of_net[net]) < 8 and at_plug(i, p_ := min(plugs, key=lambda x: to_pin(i, x)), min(chips, key=lambda x: to_pin(i, x))):
                        terms.append((1, i, k, *p_))
                        told[i] = Role('at', parts[p_[0]].ref, p_, f'at {parts[p_[0]].ref}.{parts[p_[0]].pads[p_[1]].number} ({net})')
                        break
    # Straps: pulls on lines from a chip to another belong to the one that has the most of them
    straps = [(i, k, net) for i in two if parts[i].is_r and i not in told and parts[i].ref not in asked
              for k, net in enumerate(parts[i].nets) if net and net not in ground | supply | set(planes) and set(parts[i].nets) & (ground | supply | set(planes))]
    pulls = collections.Counter(j for _, _, net in straps for j in {j for j, _ in of_net[net] if chip(j)})
    for i, k, net in straps:
        most = sorted(((pulls[j], -m, j) for j, m in of_net[net] if chip(j)), reverse=True)
        if most and most[0][0] >= STRAPS and (len(most) < 2 or most[1][0] < most[0][0] or most[1][2] == most[0][2]):
            j, m = most[0][2], -most[0][1]
            terms.append((1, i, k, j, m))
            told[i] = Role('strap of', parts[j].ref, (j, m), f'pulls {net} at {parts[j].ref}.{parts[j].pads[m].number}, with others there')
    # Those that lie anywhere, for the words only
    for i, p in enumerate(parts):
        if p.letters == 'TP' and i not in told:
            told[i] = Role('test', '', None, f'test point of {next((n for n in p.nets if n and n not in ground), "ground")}')
        if is_light(p) and i not in told:
            told[i] = Role('light', '', None, 'a light: where is it to be seen? Put it there and --fix it')
        if i in told or p.ref in asked or i not in two:
            continue
        for net, other in (p.nets[:2], p.nets[1::-1]):
            lamp = next((parts[j].ref for j, _ in of_net[net] if parts[j].letters in ('D', 'LED') and j != i), None) if p.is_r and len(of_net[net]) == 2 else None
            if lamp:
                told[i] = Role('serves', lamp, None, f'in series with {lamp}')
            elif p.is_r and other in supply | ground and net not in supply | ground:
                told.setdefault(i, Role('pulls', '', None, f'pulls {net} {"down" if other in ground else "up"}'))
            elif p.is_c and {net, other} & ground and {net, other} & supply:
                told.setdefault(i, Role('bulk', '', None, f'for all of {next(iter({net, other} & supply))}, at no pin'))
    # What stands on one sheet of the schematic belongs together: a weak pull to the largest chip there. Equal sheets become equal units by it
    sheets = collections.defaultdict(list)
    for i, p in enumerate(parts):
        sheets[sheet(i)].append(i)
    if len(sheets) > 1:
        held = {t[1] for t in terms}
        for path, members in sheets.items():
            head = max((i for i in members if chip(i) and path and parts[i].pads), key=lambda i: (len(parts[i].pads), size(parts[i].body or [(0, 0)]), parts[i].ref), default=None)
            terms += [(SHEET, i, 0, head, 0) for i in members if head is not None and parts[i].pads and i != head and i not in held and parts[i].ref not in asked and not connector(i)]
    # What a chip can't do without: the first capacitor of each of its supplies, also if it is a large one, and the resistor at a pin that drives a line
    first = {}
    for i, role in sorted(told.items(), key=lambda x: (farads(parts[x[0]].value) or 1, parts[x[0]].ref)):
        if role.what == 'decouples' and role.pin and chip(role.pin[0]):
            first.setdefault((role.pin[0], parts[role.pin[0]].nets[role.pin[1]]), i)
    for i in first.values():
        told[i].within, told[i].grave = DECOUPLE, 2
        ground_ = [k for k, n in enumerate(parts[i].nets) if n in ground]
        terms = [(max(t[0], 1 if t[2] in ground_ else 3), *t[1:]) if t[1] == i else t for t in terms]
    for role in told.values():
        if role.what in ('in series at', 'crystal of', 'strap of', 'at') or role.of in fetch and role.pin and not role.within:
            role.within = SERIES
        elif role.what == 'load of':  # at the crystal
            role.within = DECOUPLE
    for i, role in told.items():  # an oscillator with long lines may not start: before all others
        if role.what in ('crystal of', 'load of') or role.what == 'in series at' and any(quartz(j) for net in set(parts[i].nets) for j, _ in of_net[net]):
            role.grave = 4
    for i, role in told.items():  # as near as the bodies let it: a ball lies deep under its package
        if role.within and parts[role.pin[0]].side == parts[i].side:
            own = min((depth(parts[i], k) for k, n in enumerate(parts[i].nets) if n == parts[role.pin[0]].nets[role.pin[1]]), default=0)
            role.within = max(role.within, round(depth(parts[role.pin[0]], role.pin[1]) + own + 0.5, 1))
    # Of those that lie on the board: what is far from the pin that the netlist speaks for is a question to the person, no reason to carry it there
    for i in lying & set(told):
        if told[i].pin and told[i].of not in fetch and (far_ := to_pin(i, told[i].pin)) > FAR:
            j, k = told[i].pin
            pin_ = f'{parts[j].ref}.{parts[j].pads[k].number}'
            terms = [t for t in terms if t[1] != i]
            if told[i].what == 'strap of':  # anywhere on its line will do
                told[i] = Role('pulls', '', None, told[i].text.partition(' at ')[0])
                continue
            told[i] = Role('far from', parts[j].ref, None, f'lies {far_:.0f} mm from {pin_} ({parts[j].nets[k]}), the pin for it by the netlist: is it meant for that? `--near {parts[i].ref}={pin_}` brings it there', (j, k))
    for ref, target in asked.items():
        i = next((i for i, p in enumerate(parts) if p.ref == ref), None)
        to, _, pad = target.partition('.')
        j = next((j for j, p in enumerate(parts) if p.ref == to), None)
        if i is None or j is None or pad and pad not in [p.number for p in parts[j].pads]:
            raise ValueError(f'near {ref}={target}: no {ref if i is None else target} on the board')
        m = next((m for m, p in enumerate(parts[j].pads) if p.number == pad), None) if pad else next((m for m, n in enumerate(parts[j].nets) if n and n in parts[i].nets), 0)
        k = next((k for k, n in enumerate(parts[i].nets) if n and n == parts[j].nets[m]), 0)
        terms.append((4, i, k, j, m))
        told[i] = Role('near', to, (j, m), f'near {to}.{parts[j].pads[m].number}, as you said', within=SERIES)
    return terms, told


def dear_ground(board, parts, free, anew, window=None):
    """Ground that parts had better leave to lines that are not laid yet, [(cost of a mm2, sides, nets whose parts may be there, corners, words)]: before the edges of chips that many
    leave by, on the straight way of differential pairs, and on that of lines that leave the window, as their other end is missing in there. Only between
    parts that stay. anew: names of nets that are to be laid anew"""
    open_, side_of, out = ratsnest(board), lambda p: 1 << p.side, []
    names = {e.net.name for e in open_} | set(anew)
    at = {i: in_board(p.item, [(q.position.x / MM, q.position.y / MM) for q in p.pads]) for i, p in enumerate(parts) if p.pads and not free(p)}
    of_net = collections.defaultdict(list)
    for i, p in enumerate(parts):
        for k, n in enumerate(p.nets):
            if n in names:
                of_net[n].append((i, k))
    supply = lambda n: GROUND.search(n) or SUPPLY.match(n)

    def goals(i, net, seen=()):
        """The places of the pads on chips and plugs that a line leads to, through what has two pads"""
        for j, k in of_net[net]:
            if j != i and j not in seen:
                if len(parts[j].pads) > 2:
                    yield at[j][k] if j in at else None
                elif len(parts[j].pads) == 2 and not seen and (other := parts[j].nets[1 - k]) and not supply(other):
                    yield from goals(i, other, (j,))

    def band(a, b, wide, longer=0):
        d = math.dist(a, b) or 1
        u, v = (b[0] - a[0]) / d, (b[1] - a[1]) / d
        return [(x + s * longer * u + t * wide * v, y + s * longer * v - t * wide * u) for (x, y), s, t in ((a, -1, -1), (b, 1, -1), (b, 1, 1), (a, -1, 1))]
    # Edges
    for i in at:
        p = parts[i]
        if len(p.pads) < DENSE or not (is_chip(p) or is_connector(p)):
            continue
        frame = [(q.position.x / MM, q.position.y / MM) for q in p.pads]
        (x0, y0), (x1, y1) = (tuple(map(f, zip(*(p.body or frame)))) for f in (min, max))
        edges = {'left': (x0, y0, x0, y1, -1, 0), 'right': (x1, y0, x1, y1, 1, 0), 'upper': (x0, y0, x1, y0, 0, -1), 'lower': (x0, y1, x1, y1, 0, 1)}
        leave = collections.defaultdict(set)
        c, s = math.cos(math.radians(p.angle)), math.sin(math.radians(p.angle))
        for k, net in enumerate(p.nets):
            if net not in names or supply(net) or not (to := list(goals(i, net))):
                continue
            x, y = frame[k]
            far = {'left': x - x0, 'right': x1 - x, 'upper': y - y0, 'lower': y1 - y}
            near = min(far, key=far.get)
            if far[near] > OUTER:  # a ball further in: by where it goes to
                known = [q for q in to if q]
                if not known:
                    continue
                q = min(known, key=lambda q: math.dist(q, at[i][k]))
                dx, dy = q[0] - p.x, q[1] - p.y
                u, v = (dx * c - dy * s) / (x1 - x0), (dx * s + dy * c) / (y1 - y0)
                near = ('left' if u < 0 else 'right') if abs(u) > abs(v) else 'upper' if v < 0 else 'lower'
            leave[near].add(net)
        for name, those in leave.items():
            n = len(those)
            a, b, d, e, u, v = edges[name]
            wide = math.dist((a, b), (d, e))
            if n >= MANY and n / wide > CROWDED:
                corners_ = in_board(p.item, [(a, b), (d, e), (d + u * DEEP, e + v * DEEP), (a + u * DEEP, b + v * DEEP)])
                x, y = (sum(q[k] for q in corners_) / 4 for k in (0, 1))
                where = max((('left', p.x - x), ('right', x - p.x), ('upper', p.y - y), ('lower', y - p.y)), key=lambda w: w[1])[0]
                out.append((LINE * n / wide, side_of(p), those, corners_, f'before the {where} edge of {p.ref} ({n} lines leave there)'))
    # Pairs
    for net in sorted(names):
        other = partner(net)
        if other not in names or net > other:
            continue
        ends = []
        for i in {i for i, _ in of_net[net]} & {i for i, _ in of_net[other]} & set(at):
            one, two = ([at[i][k] for k, n in enumerate(parts[i].nets) if n == x] for x in (net, other))
            ends.append((min(((math.dist(a, b), ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)) for a in one for b in two))[1], i))
        if len(ends) < 2:
            continue
        c = board.get_netclass_for_nets([n for n in board.get_nets() if n.name == net])[net]
        mm = lambda v, other: v / MM if v else other
        wide = mm(c.diff_pair_track_width, mm(c.track_width, 0.2)) + mm(c.diff_pair_gap, 0.2) / 2 + mm(c.clearance, 0.2)
        joined, left = ends[:1], ends[1:]
        while left:
            a, b = min(((a, b) for a in joined for b in left), key=lambda x: math.dist(x[0][0], x[1][0]))
            left.remove(b)
            joined.append(b)
            out.append((PAIR, side_of(parts[a[1]]) | side_of(parts[b[1]]), (net, other), band(a[0], b[0], wide), f'on the way of the pair {net} from {parts[a[1]].ref} to {parts[b[1]].ref}'))
    # Lines that lead out of the window
    if window:
        ours = {n for p in parts if free(p) for n in p.nets}
        inside_ = lambda q: window[0] < q[0] < window[2] and window[1] < q[1] < window[3]
        for e in open_:
            a, b = ((x.position.x_nm / 1e6, x.position.y_nm / 1e6) for x in (e.start, e.end))
            if e.net.name not in ours and not (inside_(a) and inside_(b)):
                out.append((LONE, 3, (e.net.name,), band(a, b, 0.15), ''))
    return out


def copper_of(board, parts, nets):
    """{net: along.Net} of the copper of these nets as it lies, the pads called by (part, pad), their places in the list"""
    depths, deep = {}, 0
    for x in board.get_stackup().layers:
        if x.proto.enabled:
            deep += x.proto.thickness.value_nm / MM
            if x.proto.type == board_pb2.BSLT_COPPER:
                depths[x.proto.layer] = deep
    out = {n: along.Net(depths) for n in nets}
    xy = lambda p: (p.x / MM, p.y / MM)
    for t in board.get_tracks():
        if t.net.name in out:
            out[t.net.name].track(t.layer, arc_line(xy(t.start), xy(t.mid), xy(t.end)) if hasattr(t, 'mid') else [xy(t.start), xy(t.end)], t.width / MM)
    for v in board.get_vias():
        if v.net.name in out:
            out[v.net.name].via(xy(v.position), v.diameter / MM, set(v.padstack.layers))
    for z in board.get_zones():
        if z.proto.type == bt.ZT_COPPER and z.net and z.net.name in out:
            for layer, filled in z.filled_polygons.items():
                for p in filled:
                    out[z.net.name].fill(layer, flat(p.outline.proto), z.id.value)
    called = {q.id.value: (i, k) for i, p in enumerate(parts) for k, q in enumerate(p.pads)}
    pads = [q for q in board.get_pads() if q.net and q.net.name in out and q.id.value in called]
    shapes = collections.defaultdict(dict)
    for layer in depths:
        for q, shape in zip(pads, board.get_pad_shapes_as_polygons(pads, layer) if pads else ()):
            if shape is not None:
                shapes[q.id.value][layer] = flat(shape.proto.outline)
    for q in pads:
        out[q.net.name].pad(called[q.id.value], xy(q.position), shapes[q.id.value])
    return out


def listed(board):
    """The parts of a board, in the order that their places in lists mean"""
    return sorted((Part(f) for f in board.get_footprints()), key=lambda p: (p.ref, p.id))  # KiCad's order changes with every edit


def roles_on(board, parts, near=None, anew=False, fetch=()):
    """`roles` of all parts of a board. anew: where they lie now says nothing"""
    items = [p.item for p in parts]
    xs, ys = ([p[k] for e in edges_of(board, items) for p in e] for k in (0, 1))
    lying = {i for i, p in enumerate(parts) if min(xs) < p.x < max(xs) and min(ys) < p.y < max(ys)} if xs and not anew else set()
    return roles(parts, planes_of(board, outline_area(board, items)), near or {}, lying, fetch)


def elsewhere(terms, told, parts, others):
    """What `roles` told of `parts`, for a list in which some of them are missing"""
    now = {p.id: i for i, p in enumerate(others)}
    to = [now.get(p.id) for p in parts]
    at = lambda pin: pin and to[pin[0]] is not None and (to[pin[0]], pin[1]) or None
    return ([(w, to[a], j, to[b], k) for w, a, j, b, k in terms if None not in (to[a], to[b])],
            {to[i]: Role(role.what, role.of, at(role.pin), role.text, at(role.asked), role.within, role.grave) for i, role in told.items() if to[i] is not None})


def placement(board, free, taken=(), loose=False, area=None, near=None, turns=None, anew=False, fetch=(), through=(), joined=(), known=None, clear=(), dear=(), leave=()):
    """The text for the placer, the parts in its order, and {place in it: Role} of those that have one.
    free: tells for a Part whether it may move. taken: copper layers without tracks. loose: courtyards may overlap (the board's rules say
    so): then the bodies count, or of the parts that stay without one the pads. area: x0, y0, x1, y1, where the parts that move have to stay. near: {reference: pad}
    ('U3.7', or a part) that say more than the netlist does. turns: {id: ((x, y), step)}: these keep that point of their frame where it is and
    turn only, to multiples of step degrees. anew: where the parts lie now says nothing. fetch: as for `roles`.
    through: groups of nets that are joined by parts not there yet: for the lines each is one. joined: nets that are whole, whatever is missing here.
    known: (terms, told, parts) of `roles_on` for the board with all that is missing here. clear: x0, y0, x1, y1 each, where none that
    moves may be. dear: of `dear_ground`. leave: ids of parts that lie on something they short, or too near to it: that is not forgiven them."""
    parts = listed(board)
    footprints = [p.item for p in parts]
    mobile = [bool(free(p)) for p in parts]
    layers = [x for x in board.get_enabled_layers() if bt.BoardLayer.Name(x).endswith('_Cu')]
    layers.sort(key=lambda x: (x == bt.BL_B_Cu, x))
    index = {x: i for i, x in enumerate(layers)}
    edges = edges_of(board, footprints)
    planes = planes_of(board, outline_area(board, footprints))
    points = lambda p: f'{len(p)} ' + ' '.join(f'{x:.4f} {y:.4f}' for x, y in p)
    out = [f'placement {VERSION}']
    window = [v + (WIDER if k > 1 else -WIDER) for k, v in enumerate(area)] if area else None
    if area:
        out += ['window ' + ' '.join(map(str, window)), f'area 4 {area[0]} {area[1]} {area[2]} {area[1]} {area[2]} {area[3]} {area[0]} {area[3]}']

    def seen(points, r=0):
        """Is it in the window, by its box?"""
        box = [f(p[k] for p in points) for f in (min, max) for k in (0, 1)]
        return not window or box[0] < window[2] + r and box[1] < window[3] + r and box[2] > window[0] - r and box[3] > window[1] - r
    for i, x in enumerate(layers):
        out.append(f'layer {i} {bt.BoardLayer.Name(x)[3:-3]} {int(bt.BoardLayer.Name(x)[3:-3] not in taken)}')
    for e in edges:
        out += [f'edge {a[0]:.4f} {a[1]:.4f} {b[0]:.4f} {b[1]:.4f}' for a, b in zip(e, e[1:])]

    terms, told = elsewhere(*known, parts) if known else roles_on(board, parts, near, anew, fetch)
    nets = board.get_nets()
    number = {n.name: i + 1 for i, n in enumerate(sorted(nets, key=lambda n: n.name)) if n.name}
    wanted = {n for p, moves in zip(parts, mobile) if moves for n in p.nets if n}
    for group in through:
        number.update(dict.fromkeys(group, number[min(group)]))
        wanted |= set(group) if wanted & set(group) else set()
    shown = {i: name for name, i in reversed(number.items())}  # one name for each number
    open_lines = [e for e in ratsnest(board) if e.net.name not in joined]
    broken, loose_ends = {e.net.name for e in open_lines}, {end.item.value for e in open_lines for end in (e.start, e.end)}
    rules, classes = Rules(board, layers), board.get_netclass_for_nets(nets)
    mm = lambda v, other: v / MM if v else other
    apart = lambda g, kind, theirs, which: max((rules.row(TRACK, g, (kind, theirs, None), x)[which] or 0 for x in (layers[0], layers[-1])), default=0)
    for i, name in sorted(shown.items()):
        c, g = classes[name], rules.group.get(name, 0)
        how = planes.get(name, 0) if name in broken or name in wanted else 3
        out.append(f'net {i} {how} {mm(c.track_width, 0.2):g} {apart(g, PAD, g, 0) or mm(c.clearance, 0.2):g} {mm(c.via_diameter, 0.6):g} '
                   f'{apart(g, EDGE, 0, 0):g} {apart(g, HOLE, 0, 1):g} {name.replace(" ", "_")}')
    every, like = (1 << len(layers)) - 1, {}
    for p in parts:
        for what in ((p.name, p.value), p.name):
            like.setdefault(what, len(like))
    whole = {i for t in terms for i in (t[1], t[3])}  # `term` counts their pads
    body = bodies(parts)
    for i, p in enumerate(parts):
        out.append(f'part {i} {p.side} {int(mobile[i])} {p.x:.4f} {p.y:.4f} {p.angle:g} {p.ref.replace(" ", "_") or "-"} {like[p.name, p.value]} {like[p.name]}')
        if p.id in leave:
            out.append(f'leave {i}')
        if turns and p.id in turns:
            (x, y), step = turns[p.id][:2]
            out.append(f'turn {i} {x:.6f} {y:.6f} {step:g}')
        yards = {**p.yards, **({p.side: [body[i]]} if i in body else {})}
        if loose and p.body and p.drawn != 'pads':
            yards = {p.side: [p.body]}
        elif loose and not mobile[i]:
            yards = {}
        if is_connector(p) and p.body and any(segment_near(a, b, in_board(p.item, p.body), REACHES) for e in edges for a, b in zip(e, e[1:])):
            lugs = any(q.proto.type in (bt.PT_PTH, bt.PT_NPTH) for q in p.pads)
            for side in (0, 1) if lugs else (p.side,):  # behind a plug at the edge too, if it goes through the board
                yards.setdefault(side, [p.body])
        corners = in_board(p.item, [c for q in yards.values() for line in q for c in line]) or [(p.x, p.y)]
        there = mobile[i] or seen(corners, 5)
        for side, polygons in yards.items() if there else ():
            out += [f'yard {i} {side} {points(q)}' for q in polygons]
        for pad in p.pads:
            name, hole = pad.net.name if pad.net else '', pad.proto.type == bt.PT_NPTH
            if not there and i not in whole and name not in wanted:
                continue
            through = pad.proto.type in (bt.PT_PTH, bt.PT_NPTH)
            on = [x for x in layers if through or x in pad.padstack.layers]
            x, y, w, h, a = boxed(pad, on[0]) if on else (0, 0, 0, 0, 0)
            if hole:
                w, h = (max(v, d / MM / 2) for v, d in zip((w, h), (pad.padstack.drill.diameter.x, pad.padstack.drill.diameter.y or pad.padstack.drill.diameter.x)))
            joined = not mobile[i] and pad.id.value not in loose_ends
            out.append(f'pad {i} {0 if hole else number.get(name, 0)} {every if through else sum(1 << index[x] for x in on)} {x:.4f} {y:.4f} {w:.4f} {h:.4f} {a:.4f} {1 if hole else 2 if joined else 0} {int(pasted(pad))}')
            c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
            for side in (0, 1) if there else ():  # without a courtyard there the pads count
                if side not in yards and (through or side == p.side):
                    soldered = side != p.side and pad.proto.type == bt.PT_PTH and min(w, h) > PIN / 2  # from there the iron has to come
                    u, v = (x + (0.4 if soldered else 0.15) for x in (w, h))
                    out.append(f'yard {i} {side} ' + points([(x + j * c + k * s, y - j * s + k * c) for j, k in ((-u, -v), (u, -v), (u, v), (-u, v))]))
    for x in (*board.get_tracks(), *board.get_vias()):
        via, net = isinstance(x, Via), number.get(x.net.name, 0) if x.net else 0
        line = [(x.position.x / MM, x.position.y / MM)] * 2 if via else [(q.x / MM, q.y / MM) for q in ((x.start, x.mid, x.end) if hasattr(x, 'mid') else (x.start, x.end))]
        r = (x.diameter if via else x.width) / MM / 2
        if via and seen(line, 1):
            out.append(f'drill {line[0][0]:.4f} {line[0][1]:.4f} {x.drill_diameter / MM / 2:.4f}')
        out += [f'copper {net} {every if via else 1 << index[x.layer]} {r:.4f} {a[0]:.4f} {a[1]:.4f} {b[0]:.4f} {b[1]:.4f}' for a, b in zip(line, line[1:]) if seen((a, b), r)]
    for i, z in [(-1, z) for z in board.get_zones() if z.is_rule_area()] + [(i, z) for i, p in enumerate(parts) for z in p.keeps]:
        s = z.proto.rule_area_settings
        kinds = ''.join(k for k, on in (('p', s.keepout_footprints or s.keepout_pads), ('t', s.keepout_tracks), ('v', s.keepout_vias)) if on)
        mask = sum(1 << index[x] for x in z.layers if x in index)
        if kinds and mask:
            out += [f'keep {i} {kinds} {mask} {points(flat(q.outline))}' for q in z.proto.outline.polygons if i >= 0 or seen(flat(q.outline))]
    # Nothing goes where the solder mask is open, or where copper is drawn
    drawn = bare_places(board, set(number))
    drawn += [(x.layer, line) for x in board.get_shapes() if x.layer in index for line in shape_lines(x.proto.shape)]
    texts = [t for t in board.get_text() if t.layer in index]
    for t, box in zip(texts, board.get_item_bounding_box(texts) if texts else []):
        if box:
            a, b, c, d = box.pos.x / MM, box.pos.y / MM, (box.pos.x + box.size.x) / MM, (box.pos.y + box.size.y) / MM
            drawn.append((t.layer, [(a, b), (c, b), (c, d), (a, d)]))
    out += [f'keep -1 ptv {1 << index[layer]} {points(line)}' for layer, line in drawn if layer in index and seen(line)]
    out += [f'clear 4 {a} {b} {c} {b} {c} {d} {a} {d}' for a, b, c, d in clear]
    for cost, sides, own, line, _ in dear:
        if seen(line):
            own = sorted({number[n] for n in own if n in number})
            out.append(f'dear {cost:.2f} {sides} {len(own)} {" ".join(map(str, own))} {points(line)}')
    limit = {(i, role.pin): (role.grave, role.within) for i, role in told.items() if role.within and role.pin}
    out += ['term {} {} {} {} {} {} {}'.format(w, a, j, b, k, *limit.get((a, (b, k)), (1, 0))) for w, a, j, b, k in terms]
    return '\n'.join(out) + '\n', parts, told


def result_of(path):
    """({place in the list: (x, y, angle, unit, the part it belongs to)}, {figure: text}) of the placer's result"""
    places, figures = {}, {}
    with open(path) as f:
        for w in map(str.split, f):
            if w[0] == 'part':
                places[int(w[1])] = (*map(float, w[2:5]), w[6], int(w[7]))
            else:
                figures[w[1]] = ' '.join(w[2:])
    return places, figures


def put(board, places, parts, message='Place'):
    """Moves the parts to these places, as one undo step"""
    moved = []
    for i, (x, y, a, *_) in places.items():
        f = parts[i].item
        f.position, f.orientation = Vector2.from_xy(round(x * MM), round(y * MM)), Angle.from_degrees(a)
        moved.append(f)
    commit = board.begin_commit()
    board.update_items(moved)
    board.push_commit(commit, message)
