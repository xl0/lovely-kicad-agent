"""A board as the text that the router (router/router.cpp) reads, and its result put on the board. Takes a kipy Board, open in any KiCad."""
import collections
import fnmatch
import math
import time

from kipy.board_types import Track, Via, Zone
from kipy.geometry import Vector2
from kipy.proto.board import board_routing_pb2, board_routing_rules_pb2 as rr, board_rules_pb2, board_types_pb2 as bt
from kipy.proto.common.types import base_types_pb2 as base

from . import progress

MM = 1e6
ROUND = 0.01  # mm: KiCad's rule check takes round openings in the solder mask by polygons that are up to so much larger
VERSION = 3  # of the snapshot, as router/router.cpp has it


BESIDE = 5  # pieces of a line from its pad on that may lie beside the router's grid
# Kinds of rules that the router keeps to where KiCad can't say in a table where they hold. All others are left to the DRC
APART = {'CLEARANCE', 'PHYSICAL_CLEARANCE', 'EDGE_CLEARANCE', 'HOLE_CLEARANCE', 'PHYSICAL_HOLE_CLEARANCE', 'HOLE_TO_HOLE'}
LIMITS = {'TRACK_WIDTH', 'VIA_DIAMETER', 'HOLE_SIZE', 'ANNULAR_WIDTH'}
TRACK, VIA, PAD, ZONE, SHAPE, EDGE, HOLE = (getattr(rr, f'RIK_{x}') for x in ('TRACK', 'VIA', 'PAD', 'ZONE', 'SHAPE', 'EDGE', 'HOLE'))


class Rules:
    """KiCad's table of the board's rules (GetRoutingRules), in mm.
    regions: (layers, polygons with their holes, reach). A region goes by its place in there, None is the rest of the board.
    everywhere: names of rules that hold in some places only and are taken to hold in all.
    unheeded: names of those that nothing here goes by, with their kind: the DRC has to find what breaks them."""

    def __init__(self, board, layers):
        self.layers = layers
        table = board.client.send(rr.GetRoutingRules(board=board.document), rr.RoutingRules)
        self.group = {net: i for i, g in enumerate(table.groups) for net in g.nets}
        self.item = {x.value: i for i, g in enumerate(table.items) for x in g.items}
        self.regions = [(set(r.layers or layers), [flat(line) for q in r.outline.polygons for line in (q.outline, *q.holes)], r.reach) for r in table.regions]
        region = lambda x: x.region if x.HasField('region') else None
        self.sizes = [{(region(s), layer): s for s in g.sizes for layer in s.layers or layers} for g in table.groups]
        self.spokes = {}  # by zone: that for all, and those of single pads
        for s in table.spokes:
            if not s.vias:
                general = self.spokes.setdefault(s.zone.value, [s, {}])
                general[1].update({p.value: s for p in s.pads})
        self.tied = {x.value: set(g.tied_nets) for g in table.items if g.tied_nets for x in g.items}  # nets that a net tie joins to an item: these may touch it
        self.rows, self.known = {r: collections.defaultdict(dict) for r in (rr.RNR_OTHER, rr.RNR_PARTNERS, rr.RNR_SAME)}, {}
        self.floor, self.limits, self.everywhere, self.unheeded = collections.Counter(), [], [], []
        self.holes_within = collections.Counter()  # hole to hole in one net, where that is a matter of its own: by what is there
        named = lambda rule: rule or 'a rule without a name'
        for c in table.clearances:
            if c.relation == rr.RNR_SAME and c.b.kind != rr.RIK_EDGE:  # the board's edge has no net: the others' entry says it all
                if c.copper.value_nm:
                    self.unheeded.append(f'{named(c.rule)} (physical_clearance within one net)')
                if c.hole.value_nm:  # KiCad names the rule for the copper only
                    self.unheeded.append('those for physical_hole_clearance, within one net')
                which = c.b.WhichOneof('which')
                key = c.b.kind, which, getattr(c.b, which) if which else 0
                self.holes_within[key] = max(self.holes_within[key], c.hole_to_hole.value_nm / MM)
            which = c.b.WhichOneof('which')
            for layer in c.layers or layers:
                self.rows[c.relation][c.a.kind, c.a.group, region(c.a), c.b.kind, region(c.b)][which, getattr(c.b, which) if which else 0, layer] = tuple(
                    getattr(c, k).value_nm / MM if c.HasField(k) else None for k in ('copper', 'hole', 'hole_to_hole'))
        for u in table.unresolved:
            kind = board_rules_pb2.CustomRuleConstraintType.Name(u.type)[5:]
            if kind in LIMITS:
                self.limits.append((kind, u))
            elif kind not in APART:
                self.unheeded.append(f'{named(u.rule)} ({kind.lower()})')
            elif u.value.HasField('min'):  # where it holds is not known here: everywhere, then.  Without a value it only allows more
                self.everywhere.append(named(u.rule))
                self.floor[kind] = max(self.floor[kind], u.value.min / MM)

    def on(self, region, layer):
        """The region, if it is on this layer"""
        return region if region is not None and layer in self.regions[region][0] else None

    def size(self, group, layer, region=None):
        return self.sizes[group].get((self.on(region, layer), layer)) or self.sizes[group][None, layer]

    def farthest(self):
        """No rule asks for more than this"""
        return max([*(v for table in self.rows.values() for rows in table.values() for row in rows.values() for v in row if v), *self.floor.values()], default=0)

    def row(self, kind, group, other, layer, region=None, theirs_in=None, relation=rr.RNR_OTHER):
        """(copper, hole, hole to hole), None where there is no such distance, from a new track or via of a net group in a region to
        other: (kind, net group, item group or None), if new in a region too. relation: of another net, of the partner in a differential
        pair, or of the same net"""
        region, theirs_in = self.on(region, layer), self.on(theirs_in, layer)
        key = kind, group, other, layer, region, theirs_in, relation
        if key not in self.known:
            what, theirs, item = other

            def find(table):
                rows = table.get((kind, group, region, what, theirs_in)) or table.get((kind, group, None, what, None), {})
                return next((x for which, k in (('item_group', item), ('group', theirs), (None, 0)) if k is not None if (x := rows.get((which, k, layer)))), None)
            found = find(self.rows[relation]) or find(self.rows[rr.RNR_OTHER]) or (None, None, None)
            floor = max(self.floor['EDGE_CLEARANCE' if what == EDGE else 'CLEARANCE'], self.floor['PHYSICAL_CLEARANCE'])
            hole = max(self.floor['HOLE_CLEARANCE'], self.floor['PHYSICAL_HOLE_CLEARANCE'])
            if relation == rr.RNR_SAME and what != EDGE:  # nothing but holes keeps apart from its own net, unless a rule says so
                found, floor, hole = (*(find(self.rows[relation]) or (None, None))[:2], found[2]), 0, 0
                found = found[0] or None, found[1] or None, found[2]
            self.known[key] = tuple(None if v is None else max(v, f) for v, f in zip(found, (floor, hole, self.floor['HOLE_TO_HOLE'])))
        return self.known[key]

    def hole_to_hole(self, group, what, layer, region=None, theirs_in=None):
        """From the hole of a new via, whatever the net"""
        kind, theirs, item = what
        return max(self.row(VIA, group, what, layer, region, theirs_in)[2] or 0, self.holes_within[kind, 'group', theirs],
                   self.holes_within[kind, 'item_group', item])

    def check(self, sizes):
        """sizes: (width by layer, via, drill). Those that would break a rule that KiCad can't say the place of are left to the DRC"""
        widths, via, drill = sizes
        for kind, u in self.limits:
            for v in {'TRACK_WIDTH': widths, 'VIA_DIAMETER': [via], 'HOLE_SIZE': [drill], 'ANNULAR_WIDTH': [(via - drill) / 2]}[kind]:
                if u.value.HasField('min') and v < u.value.min / MM - 1e-6 or u.value.HasField('max') and v > u.value.max / MM + 1e-6:
                    self.unheeded.append(f'{u.rule or "a rule without a name"} ({kind.lower()}, does not allow {v:g} mm)')


def alike(x):
    """The same for two tracks or vias of a net that lie at one place, however wide each is"""
    at = lambda p: (p.x, p.y)
    return (x.net.name, *at(x.position)) if isinstance(x, Via) else (x.net.name, x.layer, *sorted((at(x.start), at(x.end))), *([at(x.mid)] if hasattr(x, 'mid') else []))


def once(items, there=()):
    """These tracks and vias without those that have their like, as wide or wider, among `there` or the ones before them: KiCad takes any number at
    one place, and no rule check tells"""
    size, widest, out = lambda x: x.diameter if isinstance(x, Via) else x.width, {}, []
    for x in there:
        widest[alike(x)] = max(size(x), widest.get(alike(x), 0))
    for x in items:
        if size(x) > widest.get(alike(x), 0):
            widest[alike(x)] = size(x)
            out.append(x)
    return out


def ratsnest(board, nets=()):
    command = board_routing_pb2.GetRatsnest(board=board.document)
    for net in nets:
        command.nets.add(name=net)
    return list(board.client.send(command, board_routing_pb2.RatsnestResponse).edges)


FILLED = []  # how many seconds each refill() took. The first one on a board takes longest


def refill(board):
    progress.at('filling the zones')
    t = time.time()
    board.refill_zones(poll_interval_seconds=0.05)
    FILLED.append(time.time() - t)


def parts(r, turn):
    """In how many pieces an arc is no more than 0.001 mm off"""
    return max(2, math.ceil(abs(turn) / (2 * math.acos(1 - min(0.001 / r, 0.5))))) if r else 1


def arc_line(a, m, b):
    """The arc from a over m to b as a polyline"""
    d = 2 * (a[0] * (m[1] - b[1]) + m[0] * (b[1] - a[1]) + b[0] * (a[1] - m[1]))
    if abs(d) < 1e-9:
        return [a, b]
    s = [p[0] ** 2 + p[1] ** 2 for p in (a, m, b)]
    x = (s[0] * (m[1] - b[1]) + s[1] * (b[1] - a[1]) + s[2] * (a[1] - m[1])) / d
    y = (s[0] * (b[0] - m[0]) + s[1] * (a[0] - b[0]) + s[2] * (m[0] - a[0])) / d
    r, t = math.dist((x, y), a), [math.atan2(p[1] - y, p[0] - x) for p in (a, m, b)]
    turn = (t[2] - t[0]) % (2 * math.pi)
    if (t[1] - t[0]) % (2 * math.pi) > turn:
        turn -= 2 * math.pi
    n = parts(r, turn)
    return [(x + r * math.cos(t[0] + turn * k / n), y + r * math.sin(t[0] + turn * k / n)) for k in range(n + 1)]


def flat(polyline):
    points = []
    for node in polyline.nodes:
        if node.HasField('point'):
            points.append((node.point.x_nm / MM, node.point.y_nm / MM))
        else:
            points += arc_line(*((p.x_nm / MM, p.y_nm / MM) for p in (node.arc.start, node.arc.mid, node.arc.end)))
    return points


def in_board(footprint, points):
    """A footprint's children are in its own frame, unturned; on the back mirrored already"""
    if not footprint:
        return points
    x0, y0, a = footprint.position.x / MM, footprint.position.y / MM, math.radians(footprint.orientation.degrees)
    return [(x0 + x * math.cos(a) + y * math.sin(a), y0 - x * math.sin(a) + y * math.cos(a)) for x, y in points]


def shape_lines(shape):
    """A graphic shape as polylines, no more than 0.001 mm off"""
    kind = shape.WhichOneof('geometry')
    g, at = getattr(shape, kind), lambda v: (v.x_nm / MM, v.y_nm / MM)
    if kind == 'segment':
        return [[at(g.start), at(g.end)]]
    if kind == 'rectangle':
        (a, b), (c, d) = at(g.top_left), at(g.bottom_right)
        return [[(a, b), (c, b), (c, d), (a, d), (a, b)]]
    if kind == 'circle':
        (x, y), r = at(g.center), math.dist(at(g.center), at(g.radius_point))
        n = parts(r, 2 * math.pi)
        return [[(x + r * math.cos(2 * math.pi * k / n), y + r * math.sin(2 * math.pi * k / n)) for k in range(n + 1)]]
    if kind == 'arc':
        return [arc_line(at(g.start), at(g.mid), at(g.end))]
    if kind == 'polygon':
        return [(p := flat(q.outline)) + p[:1] for q in g.polygons]
    if kind == 'bezier':
        p = [at(getattr(g, k)) for k in ('start', 'control1', 'control2', 'end')]
        return [[tuple(sum(c * q[i] for c, q in zip(((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3), p)) for i in (0, 1))
                 for t in (k / 12 for k in range(13))]]
    raise ValueError(f'shape {kind}')


def snapshot(board, step, planes=(), only=None, costs=None, pairs=(), guides=(), gone=(), within=None, laid=(), widths=(), rules=None, soft=(), window=None, through=(0, 0), as_net=None, spare=None):
    """The text the router reads, the nets by number, and how many connections are open.

    planes: copper layers that take no tracks. only: names of nets to lay; a net with a zone that is whole now is joined again
    if the new tracks cut it, whether named or not. pairs: (one, other, mm), net classes or nets (with *) to keep apart where they can be. gone: ids of tracks and vias taken as not there. within: x0, y0, x1, y1 in mm,
    no new copper outside. through: a place on the grid. laid: (name, corners) of an earlier result. widths: (net with *, mm), the last that fits holds. rules: Rules, if
    they were read before. soft: groups of nets, pairs mostly, whose tracks may be crossed where there is no other way: the result then has
    `crossed`, the number of the group, a place, and for which nets; it has to be taken up. window: x0, y0, x1, y1 in mm, the router sees no more of the board,
    and of a net only the pieces that reach in there. as_net: {id of a pad: the number it goes by}, one of no net of the board: `kc route --swap` tells
    the router who may end there. spare: {net: what a mm of others' track costs in the filled copper of its zones, as it is now; 1: no more
    than elsewhere, but the router tells while it works how much is cut}"""
    progress.at('writing down for the router what is there')
    tracks, vias = ([x for x in items if x.id.value not in gone] for items in (board.get_tracks(), board.get_vias()))
    tracks, vias = once(sorted(tracks, key=lambda t: -t.width)), once(vias)
    layers = [x for x in board.get_enabled_layers() if bt.BoardLayer.Name(x).endswith('_Cu')]
    layers.sort(key=lambda x: (x == bt.BL_B_Cu, x))
    names = [bt.BoardLayer.Name(x)[3:-3] for x in layers]
    index = {x: i for i, x in enumerate(layers)}
    every = (1 << len(layers)) - 1
    rules = rules or Rules(board, layers)
    nets = board.get_nets()
    number = {n.name: i + 1 for i, n in enumerate(sorted(nets, key=lambda n: n.name)) if n.name}
    out = []

    # Classes of the router: net groups, and what the job tells apart in them by class and name
    asked = sorted({x for p in pairs for x in p[:2]})
    of = {n: c.constituents or c.name.split(',') for n, c in board.get_netclass_for_nets(nets).items()} if pairs else {}
    fits = lambda name, what: what in of.get(name, ()) or fnmatch.fnmatchcase(name, what) or fnmatch.fnmatchcase(name.split('/')[-1], what)
    kinds = {}
    for name in sorted(number):
        wide = next((mm for pattern, mm in reversed(widths) if fnmatch.fnmatchcase(name, pattern)), None)
        kinds.setdefault((rules.group[name], wide, *(fits(name, x) for x in asked)), []).append(name)
    others = [(kind, g, None) for kind in (TRACK, VIA, PAD, ZONE, SHAPE, EDGE, HOLE) for g in range(len(rules.sizes))] + \
        [(kind, None, x) for kind in (PAD, ZONE, SHAPE, EDGE, HOLE) for x in dict.fromkeys(rules.item.values())]

    # Where a track or via can be: outside, in a region, or on the border of any, where it keeps to all
    BORDER, regions = 'border', range(len(rules.regions))
    places = [None, *regions, *([BORDER] if regions else [])]
    all_in = lambda place: (None, *regions) if place == BORDER else (place,)

    def best(sizes, mm=None):
        """The size to use where all these limits hold; the first has the one wished for"""
        low = max((x.min for x in sizes if x.HasField('min')), default=0)
        high = min((x.max for x in sizes if x.HasField('max')), default=1e12)
        return min(max(mm or sizes[0].opt or sizes[0].min, low), high) / MM

    def sizes_in(name, g, place, wide=None):
        """(width by layer, via, drill) of a net group's tracks and vias in a place"""
        by_layer = [[rules.size(g, x, p) for p in all_in(place)] for x in layers]
        width = [best([x.track_width for x in sizes], wide and wide * MM) for sizes in by_layer]
        # A via is in the regions of all layers, and wishes count only in the region at hand
        here = [sizes for sizes, x in zip(by_layer, layers) if place in (None, BORDER) or rules.on(place, x) is not None]

        def via_best(what):
            """Smaller vias allowed in a region, without a word on the size to use, are there to be used"""
            of = [[getattr(x, what) for x in sizes] for sizes in here]
            if place in (None, BORDER):
                return max(map(best, of))
            outside = getattr(rules.size(g, layers[0]), what)
            return max(best(x, x[0].min if 0 < x[0].min < outside.min and x[0].opt == outside.opt else None) for x in of)
        drill = via_best('via_drill')
        via = max(via_best('via_diameter'), *(x.via_diameter.min / MM for sizes in by_layer for x in sizes),
                  drill + 2 * max(x.annular_width.min for sizes in by_layer for x in sizes) / MM)
        if wide and max(abs(w - wide) for w in width) > 1e-6:
            raise ValueError(f'{name}: the rules do not allow {wide} mm')
        rules.check((width, via, drill))
        return width, via, drill

    classes, class_of, group_of, told_of, seen, first, wide_of = [], {}, [], [], {}, {}, []
    for (g, wide, *told), names_ in kinds.items():
        # Groups that differ in nothing that matters here are one: the search needs a map for each
        table = tuple(rules.row(k, g, x, l, p) for k in (TRACK, VIA) for x in others for l in layers for p in (None, *regions)) + \
            tuple(rules.row(k, h, (kind, g, None), l, p, q) for k in (TRACK, VIA) for h in range(len(rules.sizes)) for kind in (TRACK, VIA, PAD)
                  for l in layers for p in (None, *regions) for q in ((None, *regions) if kind != PAD else (None,)))
        sizes = [sizes_in(names_[0], g, place, wide) for place in places]
        forbidden = tuple((s.no_tracks, s.no_vias) for s in (rules.size(g, x, p) for x in layers for p in (None, *regions)))
        key = (str(sizes), tuple(told), table, forbidden)
        if key not in seen:
            seen[key] = len(classes)
            classes.append(sizes[0])
            group_of.append(g)
            told_of.append(told)
            wide_of.append(wide)
        first.setdefault(g, seen[key])
        class_of.update(dict.fromkeys(names_, seen[key]))
    plain = len(classes)

    def narrower(width, g, place):
        return [round(max(w / 2, *(rules.size(g, x, p).track_width.min / MM for p in all_in(place))), 6) for w, x in zip(width, layers)]

    necks = {}  # class for the way to pads that a net's class can't reach: the class it is for
    for i in range(plain):
        if (thin := narrower(classes[i][0], group_of[i], None)) != classes[i][0]:
            out.append(f'neck {i} {len(classes)}')
            necks[len(classes)] = i
            classes.append((thin, *classes[i][1:]))
            group_of.append(group_of[i])
    fills = {}  # classes for the fills of zones: how near they come to others, and how narrow they get

    def fill_class(z):
        key = (z.min_thickness / MM, z.clearance / MM, rules.group[z.net.name], rules.item.get(z.id.value))
        if key not in fills:
            fills[key] = len(classes)
            classes.append(([key[0]] * len(layers), 0, 0))
            group_of.append(key[2])
        return fills[key]

    sizes_known = {}

    def in_place(i, place):
        """A class as it is in a place"""
        if place is None or plain <= i and i not in necks:
            return classes[i]
        if (i, place) not in sizes_known:
            width, via, drill = sizes_in('a net', group_of[i], place, wide_of[necks.get(i, i)])
            sizes_known[i, place] = (narrower(width, group_of[i], place) if i in necks else width), via, drill
        return sizes_known[i, place]

    # Rules of what is there already, by what they ask of each class. A via's hole counts from its edge
    asks, numbers = {}, {}

    def rule(what, layer, hole=False):
        """Number of the rules of an item, (kind, net group, item group), or of its hole"""
        if (what, layer, hole) in numbers:
            return numbers[what, layer, hole]
        out = {}
        for i in range(plain):
            for place in places:
                _, via, drill = in_place(i, place)
                track, copper = ([None if None in x else max(x) for x in zip(*(rules.row(kind, group_of[i], what, layer, p) for p in all_in(place)))]
                                 for kind in (TRACK, VIA))
                if hole or what[0] == HOLE:
                    out[i, place] = track[1], copper[1]
                else:
                    out[i, place] = track[0], None if copper[0] is None else max(copper[0], (copper[1] or 0) + (drill - via) / 2)
        numbers[what, layer, hole] = asks.setdefault(tuple(out.items()), len(asks) + 1)
        return numbers[what, layer, hole]

    def put(net, on, kind, what, radius, outline, hole=False):
        """An obstacle on the layers with these numbers"""
        masks = collections.defaultdict(int)
        for i in on:
            masks[rule(what, layers[i], hole)] |= 1 << i
        for q, mask in masks.items():
            out.append(f'obs {net} {mask} {kind} {q} {radius:.5f} {points(outline)}')

    to_hole = lambda what: max(rules.hole_to_hole(g, what, x, p) for g in group_of[:plain] for p in all_in(places[-1]) for x in layers)
    kind_of = lambda kind, item: (kind, rules.group.get(item.net.name if getattr(item, 'net', None) else '', 0), rules.item.get(item.id.value))
    between = max(rules.hole_to_hole(g, (VIA, h, None), x, p, q) for g in group_of[:plain] for h in group_of[:plain] for x in layers
                  for p in all_in(places[-1]) for q in all_in(places[-1]))
    for name, i in number.items():
        out.append(f'net {i} {class_of[name]} {name.replace(" ", "_") or "-"}')
    xs, ys = [], []

    def points(p):
        return f'{len(p)} ' + ' '.join(f'{x:.5f} {y:.5f}' for x, y in p)

    def lines(polylines, net, on, what, half):
        for line in polylines:
            for a, b in zip(line, line[1:]):
                put(net, on, 'b', what, half, [a, b])

    masks = {bt.BL_F_Mask: bt.BL_F_Cu, bt.BL_B_Mask: bt.BL_B_Cu}
    pad_at = [((p.position.x / MM, p.position.y / MM), number.get(p.net.name, 0) if p.net else 0, set(index if p.proto.type in (bt.PT_PTH, bt.PT_NPTH) else p.padstack.layers))
              for p in board.get_pads()]
    shapes, areas = [(s, None) for s in board.get_shapes()], []
    texts = []
    footprints = board.get_footprints()
    for f in footprints:
        for item in f.definition.items:
            if isinstance(item, Zone):
                areas.append((item, f))
            elif hasattr(item, 'layer') and (item.layer in index or item.layer == bt.BL_Edge_Cuts or item.layer in masks):
                if hasattr(item.proto, 'shape'):
                    shapes.append((item, f))
                else:
                    texts.append(item)
    for t in board.get_text():
        if t.layer in index or t.layer in masks:
            texts.append(t)
    for s, f in shapes:
        g = s.proto.shape
        drawn = [in_board(f, line) for line in shape_lines(g)]
        half = g.attributes.stroke.width.value_nm / MM / 2
        if s.layer == bt.BL_Edge_Cuts:
            for line in drawn:
                xs += [p[0] for p in line]
                ys += [p[1] for p in line]
            # Its middle counts, not its width. KiCad takes arcs that roughly
            lines(drawn, 0, range(len(layers)), kind_of(EDGE, s), 0.005 if g.WhichOneof('geometry') in ('arc', 'circle') else 0)
        elif s.layer in masks:  # copper laid bare there may be bridged by solder. A pad's own net may be in its opening
            for line in drawn:
                closed = len(line) > 3 and line[0] == line[-1]
                area = closed and g.attributes.fill.fill_type != base.GFT_UNFILLED
                nets_in = {n for p, n, on in pad_at if masks[s.layer] in on and inside(line, p)} if area else set()
                if len(nets_in) < 2:  # with more it bridges the pads already
                    for piece in [line[:-1]] if area else map(list, zip(line, line[1:])):
                        out.append(f'obs {max(nets_in, default=0)} {1 << index[masks[s.layer]]} b 0 {half + ROUND} {points(piece)}')
        elif s.layer in index:
            lines(drawn, number.get(s.net.name, 0) if getattr(s, 'net', None) else 0, [index[s.layer]], kind_of(SHAPE, s), half)
    for t, box in zip(texts, board.get_item_bounding_box(texts) if texts else []):
        if box:
            a, b, c, d = box.pos.x / MM, box.pos.y / MM, (box.pos.x + box.size.x) / MM, (box.pos.y + box.size.y) / MM
            if t.layer in masks:
                out.append(f'obs 0 {1 << index[masks[t.layer]]} b 0 {ROUND} {points([(a, b), (c, b), (c, d), (a, d)])}')
            else:
                put(0, [index[t.layer]], 'b', kind_of(SHAPE, t), 0, [(a, b), (c, b), (c, d), (a, d)])

    # Pads of one id, which some footprints have: KiCad gives all of them the outline of the first, or none if that is not on the layer
    pads = board.get_pads()
    count, twice = collections.Counter(), {i for i, n in collections.Counter(p.id.value for p in pads).items() if n > 1}
    key_of = {}
    for k, pad in enumerate(pads):
        count[pad.id.value] += 1
        key_of[k] = pad.id.value + (f'#{count[pad.id.value]}' if count[pad.id.value] > 1 else '')
    where = collections.defaultdict(int)

    polygons = collections.defaultdict(dict)
    for layer, i in index.items():
        for k, (pad, polygon) in enumerate(zip(pads, board.get_pad_shapes_as_polygons(pads, layer))):
            if not (layer in pad.padstack.layers or pad.proto.type == bt.PT_PTH) or polygon is None and pad.id.value not in twice or copperless(pad, layer):
                continue
            p = outline_of(pad, layer) if pad.id.value in twice else flat(polygon.proto.outline)
            if len(p) < 3:
                continue
            where[key_of[k]] |= 1 << i
            polygons[key_of[k]][i] = p
    items = {}
    for k, pad in enumerate(pads):
        drill, key = pad.padstack.drill.diameter, key_of[k]
        net = (as_net or {}).get(pad.id.value) or (number.get(pad.net.name, 0) if pad.proto.type != bt.PT_NPTH else 0)
        if drill.x:
            w, h, a = drill.x / MM, (drill.y or drill.x) / MM, math.radians(pad.padstack.angle.degrees)
            at, long = (pad.position.x / MM, pad.position.y / MM), abs(w - h) / 2
            u, v = (long * math.cos(a), -long * math.sin(a)) if w > h else (long * math.sin(a), long * math.cos(a))
            what = kind_of(PAD if where[key] else HOLE, pad)
            out.append(f'hole {at[0]} {at[1]} {max(w, h) / 2} {to_hole(what)}')
            put(net, range(len(layers)), 'b', what, min(w, h) / 2,
                [(at[0] - u, at[1] - v), (at[0] + u, at[1] + v)] if long else [at], hole=True)
        shapes_ = polygons[key]
        for i, p in shapes_.items():
            core, r = exact(pad, layers[i], p)
            put(net, [i], 'b', kind_of(PAD, pad), r, core)
            if not drill.x:
                out.append(f'obs 0 {1 << i} v 0 0 {points(p)}')  # no vias in pads
            if pasted(pad):
                out.append(f'paste {r} {points(core)}')
        items[key] = (net, where[key], (pad.position.x / MM, pad.position.y / MM), next(iter(shapes_.values()), []))
    for t in tracks:
        if hasattr(t, 'mid'):
            line = arc_line(*((p.x / MM, p.y / MM) for p in (t.start, t.mid, t.end)))
        else:
            line = [(p.x / MM, p.y / MM) for p in (t.start, t.end)]
        for a, b in zip(line, line[1:]):
            out.append(f'obs {number.get(t.net.name, 0)} {1 << index[t.layer]} b t {t.width / MM / 2} {points([a, b])}')
        items[t.id.value] = (number.get(t.net.name, 0), 1 << index[t.layer], line[0], [])
        items[t.id.value + '/'] = (number.get(t.net.name, 0), 1 << index[t.layer], line[-1], [])
    for v in vias:
        at = (v.position.x / MM, v.position.y / MM)
        out.append(f'obs {number.get(v.net.name, 0)} {every} b v {v.diameter / MM / 2} {points([at])}')
        out.append(f'hole {at[0]} {at[1]} {v.drill_diameter / MM / 2} {between}')
        # The distances between classes take a via's hole to be as far from its edge as in new ones
        ring = min(((d - hole) / 2 for _, d, hole in (in_place(class_of[v.net.name], p) for p in places)), default=0) if v.net.name in class_of else math.inf
        if (v.diameter - v.drill_diameter) / MM / 2 < ring - 1e-6:
            put(number.get(v.net.name, 0), range(len(layers)), 'b', kind_of(VIA, v), v.drill_diameter / MM / 2, [at], hole=True)
        items[v.id.value] = (number.get(v.net.name, 0), every, at, [])
    bans = set()

    def ban(kind, banned=range(plain)):
        """Number of the rules of a place without tracks (t) or vias (v) of these classes. Zones fill it all the same"""
        asked_of = tuple(((k, p), ((0, None) if kind == 't' else (None, 0)) if k in banned else (None, None)) for k in range(plain) for p in places)
        bans.add(q := asks.setdefault((kind, *asked_of), len(asks) + 1))
        return q
    pours = []
    for z, f in [(z, None) for z in board.get_zones()] + areas:
        if z.is_rule_area():
            s = z.proto.rule_area_settings
            mask = sum(1 << index[x] for x in z.layers if x in index)
            for q in z.proto.outline.polygons:
                for kind, on in (('t', s.keepout_tracks), ('v', s.keepout_vias)):
                    if on and mask:
                        out.append(f'obs 0 {mask} {kind} {0 if s.keepout_copper else ban(kind)} 0 {points(in_board(f, flat(q.outline)))}')
        elif z.net and z.net.name in number and z.proto.type == bt.ZT_COPPER:
            pours.append(z)

    # Where a rule forbids some nets tracks or vias: like a keep-out, for their classes only
    for what, kind in ('no_tracks', 't'), ('no_vias', 'v'):
        for place in (None, *regions):
            masks_of = collections.defaultdict(int)
            for i, x in enumerate(layers):
                if place is None or rules.on(place, x) is not None:
                    masks_of[tuple(k for k in range(plain) if getattr(rules.size(group_of[k], x, place), what))] |= 1 << i
            for banned, mask in masks_of.items():
                if banned:
                    for line in rules.regions[place][1] if place is not None else [[(-1e4, -1e4), (1e4, -1e4), (1e4, 1e4), (-1e4, 1e4)]]:
                        out.append(f'obs 0 {mask} {kind} {ban(kind, banned)} 0 {points(line)}')

    # What is still to be joined
    edges = ratsnest(board)
    broken = {e.net.name for e in edges}
    wanted = broken if only is None else set(only)
    by_net = collections.defaultdict(list)
    for key, (net, *_ ) in items.items():
        if '/' not in key:
            by_net[net].append(key)
    # What copper joins, without the zones (GetConnectedItems goes through them): a track by its ends, on pads, vias and other tracks
    touching, cells = collections.defaultdict(list), collections.defaultdict(list)
    ends = [(k.rstrip('/'), *items[k]) for k in items if not items[k][3]]
    for key, net, mask, at, _ in ends:
        cells[net, int(at[0]), int(at[1])].append((key, mask, at))
    widths = {t.id.value: t.width / MM / 2 for t in tracks} | {v.id.value: v.diameter / MM / 2 for v in vias}
    bodies = collections.defaultdict(list)
    for key, net, mask, at, _ in ends:
        if key + '/' in items:
            bodies[net].append((key, mask, items[key][2], items[key + '/'][2]))
    pads_at = collections.defaultdict(list)
    for key, (net, _, _, polygon) in items.items():
        if polygon:
            x, y = [p[0] for p in polygon], [p[1] for p in polygon]
            for i in range(int(min(x)), int(max(x)) + 1):
                for j in range(int(min(y)), int(max(y)) + 1):
                    pads_at[net, i, j].append(key)
    bodies_at = collections.defaultdict(list)
    for net, all_of in bodies.items():
        for body in all_of:
            (a, b), (c, d) = body[2:]
            n = max(1, int(math.dist((a, b), (c, d)) / 0.5))
            for cell in {(int(a + (c - a) * k / n) + i, int(b + (d - b) * k / n) + j) for k in range(n + 1) for i in (-1, 0, 1) for j in (-1, 0, 1)}:
                bodies_at[net, *cell].append(body)
    for key, net, mask, at, _ in ends:
        for x in (-1, 0, 1):
            for y in (-1, 0, 1):
                for other, m, p in cells[net, int(at[0]) + x, int(at[1]) + y]:
                    if other != key and m & mask and math.dist(p, at) < max(widths[key], widths[other]):
                        touching[key].append(other)
                        touching[other].append(key)
        for other, m, a, b in bodies_at[net, int(at[0]), int(at[1])]:
            if other != key and m & mask and distance(at, a, b) < widths[other]:
                touching[key].append(other)
                touching[other].append(key)
        for pad in pads_at[net, int(at[0]), int(at[1])]:
            _, m, p, polygon = items[pad]
            if m & mask and inside(polygon, at):
                touching[key].append(pad)
                touching[pad].append(key)

    pad_by_id = {key_of[k]: p for k, p in enumerate(pads)}
    pours = [z for z in pours if only is None or z.net.name in only or z.net.name not in broken]
    poured = collections.defaultdict(list)  # by net: (layers, outlines, how pads are joined) of each zone
    for z in pours:
        poured[z.net.name].append((sum(1 << index[x] for x in z.layers if x in index), [flat(q.outline) for q in z.proto.outline.polygons], rules.spokes.get(z.id.value)))
    for name in sorted({*wanted, *poured}):
        n = number[name]
        seen, cluster = set(), 0
        for start in by_net[n]:
            if start in seen:
                continue
            cluster += 1
            stack, group = [start], []
            while stack:
                k = stack.pop()
                if k in seen:
                    continue
                seen.add(k)
                group.append(k)
                stack += [x for x in touching[k] if x not in seen]
            for k in group:
                for key in (k, k + '/'):
                    if key in items and items[key][1]:
                        _, mask, at, polygon = items[key]
                        out.append(f'term {n} {cluster} {mask} {at[0]} {at[1]} {points(polygon)}')
                if k in pad_by_id and (on := [z for z in poured.get(name, ()) if z[0] & items[k][1]]):  # one zone may join it, another on other layers not
                    _, mask, at, _ = items[k]
                    out.append(spokes(pad_by_id[k], max(on, key=lambda z: any(inside(q, at) for q in z[1]))[2], n, at))
    for z in pours:
        for q in z.proto.outline.polygons:
            for layer in z.layers:
                if layer in index:
                    out.append(f'pour {number[z.net.name]} {index[layer]} {fill_class(z)} {z.priority} {points(flat(q.outline))}')
    piece = 0
    for z in board.get_zones() if spare else ():
        if z.net and z.net.name in spare and z.net.name in number and z.proto.type == bt.ZT_COPPER:
            for layer, polygons in z.filled_polygons.items():
                for p in polygons if layer in index else ():
                    piece += 1
                    out += [f'dear {piece} {number[z.net.name]} {index[layer]} {spare[z.net.name]:g} {points(flat(line))}' for line in (p.proto.outline, *p.proto.holes)]
    for name, layer, width, line in guides:
        out.append(f'guide {number[name]} {names.index(layer) if layer else -1} {width} {points(line)}')
    for name, corners in laid:
        if name in number:
            out.append(f'laid {number[name]} {corners}')
    for k, group in enumerate(soft):
        out += [f'soft {number[name]} {k + 1}' for name in group]
    if within:
        a, b, c, d = within
        for p in ((-1e4, -1e4, a, 1e4), (c, -1e4, 1e4, 1e4), (a, -1e4, c, b), (a, d, c, 1e4)):
            for kind in 'tv':
                out.append(f'obs 0 {every} {kind} {ban(kind)} 0 {points([(p[0], p[1]), (p[2], p[1]), (p[2], p[3]), (p[0], p[3])])}')
    costs = costs or {}
    if window:
        xs, ys = ([min(max(v, window[k]), window[k + 2]) for v in vs] for k, vs in enumerate((xs, ys)))
        out = in_window(out, window)
    head = [f'snapshot {VERSION}', ' '.join(['grid', str(step), *(f'{t + math.floor((min(v) - t) / step) * step:.9f}' for t, v in zip(through, (xs, ys))), f'{max(xs)} {max(ys)}'])]
    for x in names:
        cost, prefer = costs.get(x, (1, '-'))
        head.append(f'layer {x} {int(x not in planes)} {cost} {prefer}')

    # The classes, and how far they keep from each other, on all layers as on the strictest, and from what is there
    for i, (on, lines_, reach) in enumerate(rules.regions):
        mask = sum(1 << index[x] for x in on if x in index)
        head += [f'region {i + 1} {mask} {"tib"[(rr.RRR_TOUCHING, rr.RRR_INSIDE, rr.RRR_BOTH).index(reach)]} {points(line)}' for line in lines_]
    zones = {i: key for key, i in fills.items()}
    entries = [(i, None) for i in range(len(classes))]
    entries += [(i, place) for place in places[1:] for i in range(len(classes)) if i not in zones]
    for e, (i, place) in enumerate(entries):
        width, via, drill = in_place(i, place)
        head.append(f'class {e} {width[0]} {via} {drill}')
        head += [f'width {e} {k} {w}' for k, w in enumerate(width) if w != width[0]]
        if place is not None:
            head.append(f'in {i} {places.index(place)} {e}')
    head.append(f'h2h {between}')
    inset = lambda i: min((via - drill) / 2 for p in (places if i not in zones else [None]) for _, via, drill in [in_place(i, p)])  # from a via's edge to its hole

    def strictest(kind, i, what, k, place, theirs_in=None):
        on = [x for x in layers if all(p in (None, BORDER) or rules.on(p, x) is not None for p in (place, theirs_in))]
        return max(rules.row(kind, group_of[i], what, x, p, q)[k] or 0 for x in on or layers for p in all_in(place) for q in all_in(theirs_in))

    def distance_of(one, a, two, b):
        """From a track or via (a) of a class in a place to one (b) of another, or to its fill"""
        (i, p), (j, q) = one, two
        if j in zones:
            _, own, *what = zones[j]
            back = strictest(TRACK, j, (ZONE, *zones[i][2:]), 0, None) if i in zones else 0
            return max(own, back, strictest(a, i, (ZONE, *what), 0, p), strictest(a, i, (ZONE, *what), 1, p) - inset(i) if a == VIA else 0)
        copper, hole = (strictest(a, i, (b, group_of[j], None), k, p, q) for k in (0, 1))
        return max(copper, *(hole - inset(k) for k, x in ((i, a), (j, b)) if x == VIA), 0)
    known = {}
    for e, one in enumerate(entries):
        for f, two in list(enumerate(entries))[e:]:
            swap = one[0] in zones
            x, y = (two, one) if swap else (one, two)
            # Classes of one group and place that are as wide keep the same distances
            key = tuple((group_of[i], place, i if i in zones else inset(i)) for i, place in (x, y))
            if key not in known:
                known[key] = {(a, b): distance_of(x, a, y, b) for a in (TRACK, VIA) for b in (TRACK, VIA)}
            head.append(f'clr {e} {f} ' + ' '.join(f'{known[key][(b, a) if swap else (a, b)]:.6g}' for a in (TRACK, VIA) for b in (TRACK, VIA)))
    for i in range(plain):
        for j in range(i, plain):
            for x, y, mm in pairs:
                one, two = told_of[i], told_of[j]
                if one[asked.index(x)] and two[asked.index(y)] or one[asked.index(y)] and two[asked.index(x)]:
                    head.append(f'apart {i} {j} {mm}')
    for by_class, q in asks.items():
        by_class = dict(by_class[1:] if q in bans else by_class)
        for e, (i, place) in enumerate(entries):
            if q in bans and i in zones:
                continue
            track, via = by_class[i if i < plain else first[group_of[i]], place]
            if i in zones and track is not None:
                track = max(track, zones[i][1])
            if track is not None or via is not None:
                head.append(f'keep {q} {e} {-1e9 if track is None else track:.6g} {-1e9 if via is None else via:.6g}')
    return '\n'.join(head + out) + '\n', {i: n for n, i in number.items()}, len(edges)


def in_window(lines, window):
    """The lines of a snapshot without what lies outside, 3 mm round the window left, and without the pieces of nets that are nowhere in it"""
    first = {'obs': 7, 'hole': 1, 'paste': 3, 'term': 4, 'spokes': 2}  # where the corners begin, or the one place
    def near(w):
        at = first[w[0]]
        more = 0 if w[0] in ('term', 'spokes') else 3
        x, y = (list(map(float, w[at + k:at + 2 if w[0] in ('hole', 'term', 'spokes') else None:2])) for k in (0, 1))
        return min(x) <= window[2] + more and max(x) >= window[0] - more and min(y) <= window[3] + more and max(y) >= window[1] - more
    out = []
    for line in lines:
        kind = line.split(' ', 1)[0]
        if kind not in first or near(line.split()):
            out.append(line)
    return out


def bare_places(board, nets):
    """[(copper layer, outline in mm)] of what is drawn on the solder masks, for the pads aside: no copper of `nets` may be there. Openings
    with a pad of these in them are left out, and those that bridge several nets already."""
    copper = {bt.BL_F_Mask: bt.BL_F_Cu, bt.BL_B_Mask: bt.BL_B_Cu}
    drawn = [(s, None) for s in (*board.get_shapes(), *board.get_text())]
    drawn += [(i, f) for f in board.get_footprints() for i in f.definition.items]
    pads = [((p.position.x / MM, p.position.y / MM), p.net.name if p.net else '', None if p.proto.type in (bt.PT_PTH, bt.PT_NPTH) else set(p.padstack.layers)) for p in board.get_pads()]
    out, texts = [], []
    for item, f in drawn:
        layer = copper.get(getattr(item, 'layer', None))
        if layer is None:
            continue
        if not hasattr(item.proto, 'shape'):
            texts.append((layer, item))
            continue
        half = item.proto.shape.attributes.stroke.width.value_nm / MM / 2
        for line in shape_lines(item.proto.shape):
            line = in_board(f, line)
            xs, ys = [p[0] for p in line], [p[1] for p in line]
            filled = len(line) > 3 and line[0] == line[-1] and item.proto.shape.attributes.fill.fill_type != base.GFT_UNFILLED
            if filled:
                within = {n for p, n, on in pads if (on is None or layer in on) and inside(line, p)}
                if len(within) < 2 and not within & nets:
                    out.append((layer, line[:-1]))
                continue
            for (a, b), (c, d) in zip(line, line[1:]):
                n = math.hypot(c - a, d - b) or 1
                u, v = half * (c - a) / n, half * (d - b) / n
                if half and (u or v):
                    out.append((layer, [(a - u + v, b - v - u), (c + u + v, d + v - u), (c + u - v, d + v + u), (a - u - v, b - v + u)]))
    for (layer, _), box in zip(texts, board.get_item_bounding_box([t for _, t in texts]) if texts else []):
        if box:
            a, b, c, d = box.pos.x / MM, box.pos.y / MM, (box.pos.x + box.size.x) / MM, (box.pos.y + box.size.y) / MM
            out.append((layer, [(a, b), (c, b), (c, d), (a, d)]))
    return out


def copperless(pad, layer):
    """An unplated hole as large as its pad: KiCad tells an outline, but nothing is left of it"""
    s = next((x for x in pad.padstack.proto.copper_layers if x.layer == layer), pad.padstack.proto.copper_layers[0])
    d, round_ = pad.padstack.drill.diameter, (bt.PSS_CIRCLE, bt.PSS_OVAL)
    return pad.proto.type == bt.PT_NPTH and s.shape in round_ and not s.offset.x_nm and not s.offset.y_nm and d.x >= s.size.x_nm and (d.y or d.x) >= s.size.y_nm


def pasted(pad):
    """Whether it gets solder paste, which runs into holes that are too near. A heat pad's goes on in spots, and vias belong there"""
    return pad.proto.fab_property != bt.PFP_HEATSINK and not {bt.BL_F_Paste, bt.BL_B_Paste}.isdisjoint(pad.padstack.layers)


def simple(pad, layer, center=None):
    """A pad as a point, line or rectangle, and what lies round it; None if it has another shape. center: of its outline, if known"""
    stack = pad.padstack.proto.copper_layers
    s = next((x for x in stack if x.layer == layer), stack[0])
    w, h = s.size.x_nm / MM, s.size.y_nm / MM
    r = {bt.PSS_CIRCLE: 0.5, bt.PSS_OVAL: 0.5, bt.PSS_RECTANGLE: 0, bt.PSS_ROUNDRECT: s.corner_rounding_ratio}.get(s.shape, -1) * min(w, h)
    if r < 0:
        return None
    a = math.radians(pad.padstack.angle.degrees)
    turned = lambda x, y, p, q: (x + p * math.cos(a) + q * math.sin(a), y - p * math.sin(a) + q * math.cos(a))
    x, y = center or turned(pad.position.x / MM, pad.position.y / MM, s.offset.x_nm / MM, s.offset.y_nm / MM)
    u, v = w / 2 - r, h / 2 - r
    return [turned(x, y, p, q) for p, q in dict.fromkeys(((-u, -v), (u, -v), (u, v), (-u, v)))], r


def outline_of(pad, layer):
    """The outline from the pad's own figures; of a trapezoid or a custom shape what encloses it"""
    if known := simple(pad, layer):
        core, r = known
        if not r:
            return core
        # Round it: the hull of circles around the corners
        points = sorted({(x + r * math.cos(k * math.pi / 16), y + r * math.sin(k * math.pi / 16)) for x, y in core for k in range(32)})
    else:
        stack = pad.padstack.proto.copper_layers
        s = next((x for x in stack if x.layer == layer), stack[0])
        w, h, a = (s.size.x_nm + abs(s.trapezoid_delta.y_nm)) / MM / 2, (s.size.y_nm + abs(s.trapezoid_delta.x_nm)) / MM / 2, math.radians(pad.padstack.angle.degrees)
        cut, corners = s.chamfer_ratio * 2 * min(w, h), s.chamfered_corners
        points = [q for x, y, chamfered in ((-w, -h, corners.top_left), (w, -h, corners.top_right), (-w, h, corners.bottom_left), (w, h, corners.bottom_right))
                  for q in ([(x - math.copysign(cut, x), y), (x, y - math.copysign(cut, y))] if chamfered else [(x, y)])]
        for shape in s.custom_shapes:
            half = shape.shape.attributes.stroke.width.value_nm / MM / 2
            points += [(x + u, y + v) for line in shape_lines(shape.shape) for x, y in line for u in (-half, half) for v in (-half, half)]
        x, y = s.offset.x_nm / MM, s.offset.y_nm / MM
        points = sorted({(pad.position.x / MM + (p + x) * math.cos(a) + (q + y) * math.sin(a), pad.position.y / MM - (p + x) * math.sin(a) + (q + y) * math.cos(a)) for p, q in points})
    out = []
    for line in (points, points[::-1]):
        half = []
        for p in line:
            while len(half) > 1 and (half[-1][0] - half[-2][0]) * (p[1] - half[-2][1]) <= (half[-1][1] - half[-2][1]) * (p[0] - half[-2][0]):
                half.pop()
            half.append(p)
        out += half[:-1]
    return out


def exact(pad, layer, polygon):
    """A pad's outline as a point, line or rectangle and what lies round it, if that is what the polygon shows"""
    x0, x1, y0, y1 = (f(p[k] for p in polygon) for k in (0, 1) for f in (min, max))
    if known := simple(pad, layer, ((x0 + x1) / 2, (y0 + y1) / 2)):
        core, r = known
        sides = list(zip(core, core[1:] + core[:1]))
        if all(-0.006 < min(distance(p, *side) for side in sides) - r < 0.0015 for p in polygon):
            return core, r
    return polygon, inside_by(polygon)


def inside_by(polygon):
    """KiCad gives round outlines as polygons inside the true ones: by how much, from the corners that belong to arcs"""
    most, n = 0, len(polygon)
    for k in range(n):
        a, b, c = polygon[k - 1], polygon[k], polygon[(k + 1) % n]
        turn = abs((math.atan2(c[1] - b[1], c[0] - b[0]) - math.atan2(b[1] - a[1], b[0] - a[0]) + math.pi) % (2 * math.pi) - math.pi)
        if turn < math.radians(40):
            most = max(most, min(math.dist(a, b), math.dist(b, c)) / 2 * math.tan(turn / 4))
    return min(most, 0.005)


def hull(points, wider=0):
    """The convex polygon round these points, wider by so much"""
    points = sorted({(x + i * wider, y + j * wider) for x, y in points for i, j in ((1, 1), (1, -1), (-1, 1), (-1, -1))})
    half = []
    for line in (points, points[::-1]):
        way = []
        for p in line:
            while len(way) > 1 and (way[-1][0] - way[-2][0]) * (p[1] - way[-2][1]) <= (way[-1][1] - way[-2][1]) * (p[0] - way[-2][0]):
                way.pop()
            way.append(p)
        half += way[:-1]
    return half


def distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy or 1)))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def inside(polygon, p):
    odd, (x, y) = False, p
    for a, b in zip(polygon, polygon[-1:] + polygon[:-1]):
        if (a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
            odd = not odd
    return odd


def as_laid(board, items, head, strange=None):
    """[(net, corners)] of these tracks and vias, for `laid`: of those nets only that lie on the router's grid but for their ends on pads: a few pieces from a pad
    on that lie beside it, as `exits.lead_out` leaves them, are taken as if they lay on the grid's next lines, if one of them does or they end there.
    head: the first lines of a snapshot. strange: a dict that gets the other nets, with the first item of each that does not"""
    lines = [x.split() for x in head.split('\n')]
    step, x0, y0 = map(float, lines[1][1:4])
    index = {x[1]: i for i, x in enumerate(x for x in lines if x and x[0] == 'layer')}
    pads = {(p.net.name, p.position.x, p.position.y) for p in board.get_pads()}
    out, strange = collections.defaultdict(list), {} if strange is None else strange

    def cell(p):
        x, y = (p.x / MM - x0) / step, (p.y / MM - y0) / step
        return (round(x), round(y)) if abs(x - round(x)) < 1e-3 and abs(y - round(y)) < 1e-3 else None

    def on_line(p, q):
        """Whether a piece between these places, in nm, lies on a line of the grid"""
        ways = ((u * (p[0] / MM - x0) + v * (p[1] / MM - y0)) / step for u, v in ((1, 0), (0, 1), (1, 1), (1, -1)) if abs(u * (p[0] - q[0]) + v * (p[1] - q[1])) < 10)
        return any(abs(x - round(x)) < 1e-3 for x in ways)
    off = collections.defaultdict(list)  # {(net, layer, place): the tracks that end there}, of those that do not lie on it
    for t in items:
        if not isinstance(t, Via) and not hasattr(t, 'mid') and not (cell(t.start) and cell(t.end)):
            for p in (t.start, t.end):
                off[t.net.name, t.layer, p.x, p.y].append(t)
    beside = set()
    for (net, on, x, y), there in off.items():
        for t in there if (net, x, y) in pads else ():
            row, p = [], (x, y)
            while t and len(row) < BESIDE:
                row.append((p, p := next(q for q in ((t.end.x, t.end.y), (t.start.x, t.start.y)) if q != p), t))
                more = off.get((net, on, *p), ())
                t = None if (net, *p) in pads or len(more) != 2 else more[more[0] is t]
            if len(row) > 1 and (cell(Vector2.from_xy(*p)) or (net, *p) in pads and any(on_line(*x[:2]) for x in row)) and not any(id(t) in beside for *_, t in row):
                beside |= {id(t) for *_, t in row}
                near = lambda p: (round((p[0] / MM - x0) / step), round((p[1] / MM - y0) / step))
                layer = index[bt.BoardLayer.Name(on)[3:-3]]
                for p, q, _ in row:
                    (i, j), (k, l) = near(p), near(q)
                    slant = min(abs(k - i), abs(l - j))  # 45 degrees first, in the pad, then straight
                    m, n = i + (slant if k > i else -slant), j + (slant if l > j else -slant)
                    out[net] += [f'2 {a} {b} {layer} {c} {d} {layer}' for a, b, c, d in ((i, j, m, n), (m, n, k, l)) if (a, b) != (c, d)]
    for t in items:
        if not isinstance(t, Via):
            if id(t) in beside:
                continue
            a, b, layer = cell(t.start), cell(t.end), index[bt.BoardLayer.Name(t.layer)[3:-3]]
            if a and b and not hasattr(t, 'mid') and (a[0] == b[0] or a[1] == b[1] or abs(a[0] - b[0]) == abs(a[1] - b[1])):
                out[t.net.name].append(f'2 {a[0]} {a[1]} {layer} {b[0]} {b[1]} {layer}')
            elif not {(t.net.name, p.x, p.y) for p in (t.start, t.end)} & pads:
                strange.setdefault(t.net.name, t)
    for v in items:
        if isinstance(v, Via):
            if a := cell(v.position):
                out[v.net.name].append(f'2 {a[0]} {a[1]} 0 {a[0]} {a[1]} {len(index) - 1}')
            else:
                strange.setdefault(v.net.name, v)
    return [(net, x) for net, xs in out.items() if net not in strange for x in dict.fromkeys(xs)]


def grid_steps(board, items, head):
    """{net: the steps from cell to cell, and the places of vias, that the router knows these tracks and vias by}, of the nets that `as_laid` has"""
    out = collections.defaultdict(set)
    for net, corners in as_laid(board, items, head):
        _, i, j, layer, k, l, _ = map(int, corners.split())
        n = max(abs(k - i), abs(l - j))
        places = [(i + (k - i) * m // n, j + (l - j) * m // n) for m in range(n + 1)] if n else [(i, j)]
        out[net] |= {(layer, *sorted(x)) for x in zip(places, places[1:])} if n else {(i, j)}
    return out


def spokes(pad, joined, net, at):
    """How a pad joins a zone's fill. joined: of Rules.spokes"""
    how = joined[1].get(pad.id.value, joined[0]) if joined else rr.RoutingSpokes(style=bt.ZCS_NONE)
    n = {bt.ZCS_NONE: -1, bt.ZCS_FULL: 0}.get(how.style, how.min_spokes)
    angle = pad.padstack.zone_settings.proto.thermal_spokes.angle.value_degrees + pad.padstack.angle.degrees
    return f'spokes {net} {at[0]} {at[1]} {how.gap.value_nm / MM} {n} {angle}'


def lay(board, result, names, message='Route', gone=()):
    """Tracks and vias of a result file in one commit, which also takes up those with the ids in gone; then the zones filled (in the same commit once `route` has `refill_zones`)"""
    nets = {n.name: n for n in board.get_nets()}
    items = []
    for line in open(result):
        w = line.split()
        if w[0] == 'track':
            t = Track()
            t.net, t.layer, t.width = nets[names[int(w[1])]], bt.BoardLayer.Value(f'BL_{w[2]}_Cu'), round(float(w[3]) * MM)
            x = [round(float(v) * MM) for v in w[4:]]
            t.start, t.end = Vector2.from_xy(x[0], x[1]), Vector2.from_xy(x[2], x[3])
            items.append(t)
        elif w[0] == 'via':
            v = Via()
            v.net, v.position = nets[names[int(w[1])]], Vector2.from_xy(round(float(w[4]) * MM), round(float(w[5]) * MM))
            v.diameter, v.drill_diameter = round(float(w[2]) * MM), round(float(w[3]) * MM)
            items.append(v)
    commit = board.begin_commit()
    if gone:  # what comes back as it was keeps its id
        same = lambda x: (x.net.name, x.position.x, x.position.y, x.diameter) if isinstance(x, Via) else \
            (x.net.name, x.layer, x.width, *sorted(((x.start.x, x.start.y), (x.end.x, x.end.y))))
        new, old = {same(x) for x in items}, [x for x in (*board.get_tracks(), *board.get_vias()) if x.id.value in gone]
        there = {same(x) for x in old}
        items = [x for x in items if same(x) not in there]
        if old := [x for x in old if same(x) not in new]:
            board.remove_items(old)
    if items := once(items, [x for x in (*board.get_tracks(), *board.get_vias())]):
        board.create_items(items)
    board.push_commit(commit, message)
    refill(board)
    return items
