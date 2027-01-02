"""`kc teardrops`: teardrops on vias and pads, or off. Runs on the copy, as `route.lay_open` does.

KiCad makes them itself, from settings that each pad and via has; the command sets these, by the sizes of the board setup. KiCad fits a teardrop to the clearance of other copper,
but looks neither at keep-outs nor at what it takes from a fill: what its rule check finds that was not there before goes back, via by via and pad by pad."""
import collections
import fnmatch
import math
import re
import time
import uuid

from kipy.board_types import BoardCircle, BoardPolygon, Pad, Via
from kipy.geometry import Vector2
from kipy.proto.board import board_rules_pb2, board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.common.types.base_types_pb2 import KIID, RuleSeverity

from . import progress
from .board import layer_name
from .boardio import MM, distance, flat, inside, ratsnest, refill
from .facts import names as some, short, violations
from .look import cut, widened
from .room import Area, Room, line_of, radius, sides
from .route import OPEN, box_of, color, copper_layers, drawn, drawn_on, judged, matching, number_of, plan as planned, wrong_in
from .session import Problem
from .widen import ANTENNA, apart, cells

KINDS = {'vias': 'vias', 'holes': 'pads with a hole', 'smd': 'SMD pads'}
BALLS = 9  # round SMD pads that make a part one with solder balls
NO_DROPS = re.compile(r'\bno[ _-]*(teardrops?|td)\b', re.I)  # the name of a rule area that keeps them out
CHECKS = 8  # rounds of rule checks at most
FAR = 5.0  # mm: what is wrong so far from a new teardrop is not because of it
# Why there is none, the later the nearer it came to one
WHY = 'no track at it', 'its track is as wide as it is, or nearly', 'its track does not leave it', 'the fill of its zone joins it', 'too little room, or its track only grazes it'
number = lambda item: uuid.UUID(item.id.value).int


class Spot:
    """A via or pad that can have teardrops. was, now: its settings on the board and as the plan has them; drops: its teardrops, [Zone]"""

    def __init__(self, item, name, kind):
        self.item, self.name, self.kind, self.net, self.at, self.drops = item, name, kind, item.net.name, (item.position.x / MM, item.position.y / MM), []
        self.was = bt.PadTeardropSettings.FromString(item.proto.teardrop.SerializeToString())
        self.now = self.was

    def __str__(self):
        return f'{self.name} ({short(self.net)})'

    @property
    def size(self):
        """mm, its narrow side"""
        return min((min(x.size.x_nm, x.size.y_nm) for x in self.item.padstack.proto.copper_layers), default=0) / MM

    def far(self, p):
        """mm from a place to it or its teardrops"""
        return min([math.dist(p, self.at), *(distance(p, *side) for z in self.drops for q in z.proto.outline.polygons for side in sides(flat(q.outline)))])

    def with_settings(self, settings):
        x = type(self.item)(proto=self.item.proto)
        x.proto.teardrop.CopyFrom(settings)
        return x


def spots_of(board):
    """{number of its id: Spot} of all vias and pads with a net"""
    names = {p.id: str(p) for part in board.parts() for p in part.pads}
    out = {number(v): Spot(v, f'via {v.position.x / MM:.2f},{v.position.y / MM:.2f}', 'vias') for v in board.api.get_vias() if v.net.name}
    for p in board.api.get_pads():
        if p.net and p.net.name and p.proto.type != bt.PT_NPTH and p.id.value in names:
            out[number(p)] = Spot(p, names[p.id.value], 'holes' if p.proto.type == bt.PT_PTH else 'smd')
    return out


def meant(patterns, spots):
    """The spots that these mean: parts, pads, nets, `x,y` of a via or pad, boxes `x1,y1,x2,y2`"""
    out, nets = set(), {s.net for s in spots.values()}
    for p in patterns:
        try:
            numbers = [float(x) for x in p.split(',')]
        except ValueError:
            numbers = []
        if len(numbers) == 4:
            x1, y1, x2, y2 = box_of(p)
            found = {k for k, s in spots.items() if x1 <= s.at[0] <= x2 and y1 <= s.at[1] <= y2}
        elif len(numbers) == 2:
            found = {k for k, s in spots.items() if math.dist(numbers, s.at) <= s.size / 2}
            if not found:
                raise Problem(f'no via or pad of a net at {p}')
        else:
            found = {k for k, s in spots.items() if s.kind != 'vias' and (fnmatch.fnmatchcase(s.name.rpartition('.')[0], p) or fnmatch.fnmatchcase(s.name, p))}
            if not found:
                try:
                    of = matching([p], nets)
                except Problem:
                    raise Problem(f'no part, pad or net {p!r} on the board') from None
                found = {k for k, s in spots.items() if s.net in of}
        out |= found
    return out


def kept_out(api, spots):
    """The spots that touch a rule area named `no teardrops`, on a layer of it"""
    areas = [(set(z.proto.layers), flat(q.outline)) for z in api.get_zones() if z.is_rule_area() and NO_DROPS.search(z.name) for q in z.proto.outline.polygons]
    return {k for k, s in spots.items() if any(layers.intersection(s.item.padstack.layers) and
                                               (inside(line, s.at) or min(distance(s.at, *side) for side in sides(line)) < s.size / 2) for layers, line in areas)}


def settings_of(api, a):
    """{whether it is round: PadTeardropSettings}, those of the board setup but for what was asked for"""
    size = a.size and [number_of(v, '--size') / 100 for v in a.size.split(',')]
    if size and (len(size) != 2 or size[1] > 1):
        raise Problem(f'--size LENGTH,WIDTH in percent of the pad or via, the width no more than 100, not {a.size!r}')
    of, out = {x.target: x.params for x in api.get_design_rules().rules.proto.teardrops.target_params}, {}
    for key, p in ((True, of[board_rules_pb2.TDT_ROUND]), (False, of[board_rules_pb2.TDT_RECT])):
        out[key] = bt.PadTeardropSettings(
            mode=bt.PTM_ENABLED, curved_edges=p.curved_edges or a.curved, allow_multiple_track_segments=p.allow_two_tracks, prefer_zone_connection=not p.on_pads_in_zones,
            best_length_ratio=size[0] if size else p.best_length_ratio, best_width_ratio=size[1] if size else p.best_width_ratio, max_track_width_ratio=p.width_to_size_filter_ratio,
            max_length=p.max_length if p.HasField('max_length') else None, max_width=p.max_width if p.HasField('max_width') else None)
    return out


def is_round(spot):
    """As KiCad decides which of the sizes is for it"""
    return spot.kind == 'vias' or all(x.shape == bt.PSS_CIRCLE or x.shape == bt.PSS_OVAL and x.size.x_nm == x.size.y_nm for x in spot.item.padstack.proto.copper_layers)


def found_on(api, spots):
    """Puts the board's teardrops to their spots. Returns {id of one: its Spot's number, None for one between two tracks}. KiCad makes its id of those of the track and of the pad"""
    tracks, owner = collections.defaultdict(list), {}
    for t in api.get_tracks():
        tracks[t.net.name].append(number(t))
    for s in spots.values():
        s.drops = []
    for z in api.get_zones():
        if z.proto.type == bt.ZT_TEARDROP and z.proto.copper_settings.net.name:  # not that of a solder mask opening
            n = number(z)
            owner[z.id.value] = k = next((k for of in (n, n - 2) for t in tracks[z.net.name] if (k := of ^ t) in spots), None)  # a track across a pad has a second one
            if k is not None:
                spots[k].drops.append(z)
    return owner


def reasons(board, spots):
    """{number: number in WHY} of these spots, which have the setting but no teardrop"""
    grid, fills, out = collections.defaultdict(list), collections.defaultdict(list), dict.fromkeys(spots, 0)
    nets = {s.net for s in spots.values()}
    for t in board.api.get_tracks():
        if t.net.name in nets:
            line, r = line_of(t), radius(t)
            for c in {c for p, q in zip(line, line[1:]) for c in cells(*p, *q, r)}:
                grid[t.net.name, t.layer, c].append((t, line, r))
    for z in board.api.get_zones():
        if z.proto.type == bt.ZT_COPPER and z.net and z.net.name in nets:
            for layer, polygons in z.filled_polygons.items():
                fills[z.net.name, layer] += [side for p in polygons for line in (p.proto.outline, *p.proto.holes) for side in sides(flat(line))]
    fills = {k: Area(v) for k, v in fills.items()}
    for thing in Room(board.api, [p.item for p in board.parts()]).near((-math.inf, -math.inf, math.inf, math.inf)):
        if not isinstance(thing.item, (Pad, Via)) or thing.hole or (k := number(thing.item)) not in spots:
            continue
        s, shape = spots[k], sides(thing.core)
        has = lambda p: min(distance(p, *side) for side in shape) <= thing.r + 1e-6 or len(thing.core) > 2 and inside(thing.core, p)
        for layer in thing.layers:
            for t, line, r in {id(x): x for c in {c for p, q in shape for c in cells(*p, *q, thing.r)} for x in grid.get((s.net, layer, c), ())}.values():
                if not (has(line[0]) or has(line[-1]) or any(apart(*p, *q, *u, *v) < thing.r + r for p, q in zip(line, line[1:]) for u, v in shape)):
                    continue
                widest = min([s.size * s.now.best_width_ratio, s.size * s.now.max_track_width_ratio, *([s.now.max_width.value_nm / MM] if s.now.max_width.value_nm else [])])
                why = 1 if 2 * r >= widest - 1e-6 else 2 if has(line[0]) and has(line[-1]) else \
                    3 if s.kind != 'vias' and s.now.prefer_zone_connection and (s.net, layer) in fills and any(fills[s.net, layer].has(p) for p in (line[0], line[-1], tuple((u + v) / 2 for u, v in zip(line[0], line[-1])))) else 4
                out[k] = max(out[k], why)
    return out


def by_kind(spots):
    n = collections.Counter(s.kind for s in spots)
    return ', '.join(f'{n[k]} {words}' for k, words in KINDS.items() if n[k]) or 'nothing'


def plan(s, a):
    a.nets, a.may_move = (), ()  # `route.plan` takes no parts among the nets
    return planned(s, a, drops)


def drops(c, a, d):
    """What `route.plan` does on the copy for `kc teardrops`"""
    board, api = c.pcb, c.pcb.api
    with open(f'{c.project}.kicad_pcb') as f:
        if '(legacy_teardrops yes)' in f.read(5000):
            raise Problem('this board has teardrops of an old plugin, and KiCad makes none of its own as long as it is marked so. Only the dialog in its window changes that, '
                          'Edit > Edit Teardrops: ask the person')
    refill(api)
    spots = spots_of(board)
    owner = found_on(api, spots)
    had = [s for s in spots.values() if s.drops]
    there, n = f'{len(had)} vias and pads had teardrops before' + f' ({by_kind(had)})' * bool(had), sum(k is None for k in owner.values())
    there += f'; {n} teardrops more are where tracks change their width, by the board setup' * bool(n)
    asked = meant(a.which, spots) if a.which else set(spots)
    if a.area:
        asked &= meant([a.area], spots)
    asked -= meant(a.leave, spots)
    asked = {k for k in asked if spots[k].kind in (a.only or KINDS)}
    told, barred = [], set() if a.off else asked & kept_out(api, spots)
    asked -= barred
    taken = [spots[k] for k in barred if spots[k].was.mode == bt.PTM_ENABLED]
    if barred:
        told.append(f'left out, in a rule area named `no teardrops`: {by_kind([spots[k] for k in barred])}' +
                    f'; {len(taken)} of them had the setting, which comes off' * bool(taken))
    if not a.off:
        # What is better without, but for what is named itself
        named = lambda *names: any(fnmatch.fnmatchcase(n, p) for n in names for p in a.which)
        placed = meant([p for p in a.which if p.count(',') == 1], spots)
        part = lambda s: s.name.rpartition('.')[0]
        round_ = collections.Counter(part(s) for s in spots.values() if s.kind == 'smd' and is_round(s))
        balls = {k for k in asked - placed if (s := spots[k]).kind == 'smd' and is_round(s) and round_[part(s)] >= BALLS and not named(part(s), s.name)}
        antennas = {k for k in asked - placed if short(net := spots[k].net) != '-' and ANTENNA.search(net) and not named(net, net.split('/')[-1])}
        if balls:
            told.append(f'left out, pads for solder balls: {len(balls)} of {some(sorted({part(spots[k]) for k in balls}), 8)}. Copper that flares out within the opening of the mask takes solder from the '
                        'ball. Name such a part to have them there')
        if antennas:
            told.append(f'left out, an antenna\'s by the name: {some(sorted({short(spots[k].net) for k in antennas}), 8)}. Name such a net to have them there')
        asked -= balls | antennas
    sizes = settings_of(api, a)
    for k in asked | {number(s.item) for s in taken}:
        s = spots[k]
        if a.off or k in barred:
            s.now = bt.PadTeardropSettings.FromString(s.was.SerializeToString())
            s.now.mode = bt.PTM_DISABLED
        elif s.was.mode != bt.PTM_ENABLED or a.size or a.curved:
            s.now = sizes[is_round(s)]
    todo = {k for k in asked | barred if spots[k].now != spots[k].was}
    if not todo:
        return [f'nothing to do: {"none of these has the setting" if a.off else "all of these have the setting already, with sizes of their own"}. {there}', *told], None

    was_open, errors_before = collections.Counter(e.net.name for e in ratsnest(api)), judged(board)

    def keyed(markers):
        """{what is wrong with what: its markers}, a teardrop taken for the pad or via that it is at"""
        found = collections.defaultdict(list)
        for (kind, severity, ids, *_), ms in markers.items():
            found[kind, severity, tuple(sorted(spots[owner[i]].item.id.value if owner.get(i) is not None else i for i in ids))] += ms
        return found
    place = lambda m: (round(m.position.x_nm / 1e5), round(m.position.y_nm / 1e5))
    known, seconds, went_back, send = keyed(errors_before), None, {}, todo
    for k in range(CHECKS + 1):
        progress.at('making teardrops on the copy' if not a.off else 'taking teardrops off the copy')
        t = time.time()
        api.update_items([spots[i].with_settings(spots[i].now) for i in sorted(send)])
        refill(api)
        seconds = seconds or time.time() - t
        owner = found_on(api, spots)
        errors_after, edges = judged(board), ratsnest(api)
        still, fresh = collections.Counter(e.net.name for e in edges), []
        for key, ms in keyed(errors_after).items():
            if len(ms) > len(known[key]):
                places = set(map(place, known[key]))
                fresh += [m for m in ms if place(m) not in places] or ms
        torn = [e for e in edges if still[e.net.name] > was_open[e.net.name]]
        if not fresh and not torn or k == CHECKS or a.off:
            break
        blamed = {}

        def near(places):
            """Those that it may be: the nearest, in each round twice as many"""
            far = sorted((mm, i) for i in todo if spots[i].drops and (mm := min(map(spots[i].far, places))) < FAR)
            return [i for _, i in far[:2 ** k]]
        for m in fresh:
            own = [i for x in m.items if (i := owner.get(x.value)) in todo][:1]
            blamed.update(dict.fromkeys(own or near([(m.position.x_nm / MM, m.position.y_nm / MM)]), board_rules_pb2.DrcErrorType.Name(m.error_type).partition('_')[2].lower()))
        for e in torn:
            blamed.update(dict.fromkeys(near([(x.position.x_nm / MM, x.position.y_nm / MM) for x in (e.start, e.end)]), f'a line of {short(e.net.name)} that came open'))
        if not blamed:
            break
        for i, why in blamed.items():
            went_back[i], spots[i].now = why, spots[i].was
        send = set(blamed)
        todo -= send
    api.save()
    if not todo:
        return [f'nothing changed: the rule check has something against each of them. {there}', *told], None

    now = [s for s in spots.values() if s.drops]
    changed = [spots[i] for i in sorted(todo)]
    new = [s for s in changed if s.drops]
    summary = [f'teardrops come off {by_kind(changed)}; {len(now)} vias and pads still have some' if a.off or not new and taken else
               f'{sum(len(s.drops) for s in new)} teardrops at {by_kind(new)}, one for each track that leaves', there]
    if went_back:
        why = collections.defaultdict(list)
        for i, x in went_back.items():
            why[x].append(str(spots[i]))
        summary.append(f'{len(went_back)} left as they were, for what the rule check found with them: ' + '; '.join(f'{x}: {some(sorted(v), 12)}' for x, v in why.items()))
    summary += told
    if not a.off and (none := {i: spots[i] for i in todo - barred if not spots[i].drops}):
        why = collections.defaultdict(list)
        for i, n in reasons(board, none).items():
            why[n].append(spots[i].name)
        summary.append(f'{len(none)} more have the setting now but get none:')
        summary += [f'  {WHY[n]}: {len(v)}' + f', {some(sorted({*v}), 6)}' * (n > 1) for n, v in sorted(why.items())]
    if worse := {n: still[n] - was_open[n] for n in still if still[n] > was_open[n]}:
        summary.append('WORSE, new open lines in: ' + some(f'{n} ({k})' for n, k in sorted(worse.items())))
    errors = sum(m.severity == RuleSeverity.RS_ERROR for m in fresh)
    summary.append(f'DRC, zones filled anew: {errors} errors and {len(fresh) - errors} warnings that were not there before')
    summary += ['  ' + x for x in violations(board, fresh)[0]] if fresh else []
    names, ids = sorted({s.net for s in changed}), [s.item.id.value for s in changed]
    edits = editor_commands_pb2.ApplyEdits(as_read=[editor_commands_pb2.ItemsAsRead()] * 2).SerializeToString()  # none: --apply takes the items as they are then
    of = {s.item.id.value: dict(name=s.name, net=s.net, was=s.was.SerializeToString().hex(), now=s.now.SerializeToString().hex()) for s in changed}
    return summary, dict(verb=f'Teardrops {"off" if a.off else "on"}', edits=edits, swap=None, seconds=seconds, names=names, nets={n: (was_open[n], still[n]) for n in sorted({*names, *was_open, *still})},
                         wrong=[wrong_in(errors_before), wrong_in(errors_after)], picture=picture(c, new or changed, [spots[i] for i in went_back], f'{d}/plan'),
                         errors=errors, open=sum(still[n] for n in names), new=ids, removed=[], changed=ids, teardrops=of)


def settled(api, plan):
    """(what of the board is to be changed for a plan, as it is now but for the plan's settings, {why: names of vias and pads left out}). A pad goes alone, but one of a part that is turned
    by no right angle with its part: KiCad keeps its place in the part's own frame, and would round it to another nanometre"""
    there, out, left = {i.id.value: i for i in api.get_items_by_id([KIID(value=i) for i in plan['teardrops']])}, {}, collections.defaultdict(list)
    turned = {p.id.value: (f, p) for f in api.get_footprints() if f.orientation.degrees % 90 for p in f.definition.pads if p.id.value in plan['teardrops']}
    for i, x in plan['teardrops'].items():
        item = there.get(i)
        if why := 'gone' if not item else f'of {short(item.net.name)} now' if item.net.name != x['net'] else \
                'with other teardrop settings by now' if item.proto.teardrop != bt.PadTeardropSettings.FromString(bytes.fromhex(x['was'])) else '':
            left[why].append(x['name'])
            continue
        whole, item = turned.get(i, (item, item))
        item.proto.teardrop.ParseFromString(bytes.fromhex(x['now']))
        out[whole.id.value] = whole
    return list(out.values()), dict(left)


def shown(c, plan, out):
    """The `picture` of a plan that is on the board of which `c` has a copy"""
    spots = spots_of(c.pcb)
    found_on(c.pcb.api, spots)
    of = [s for s in spots.values() if s.item.id.value in plan['teardrops']]
    return picture(c, [s for s in of if s.drops] or of, [], out)


def picture(c, new, back, out):
    """Writes OUT.png: the board pale, the new teardrops in colour. Returns what it shows, in words"""
    progress.at('drawing the picture')
    api, shapes, used = c.pcb.api, [], set()
    for z in (z for s in new for z in s.drops):
        for q in z.proto.outline.polygons:
            s = BoardPolygon()
            s.proto.shape.polygon.polygons.append(q)
            s.layer, s.attributes.fill.filled, s.attributes.stroke.width = drawn_on(z.layers[0]), True, 0
            used.add(z.layers[0])
            shapes.append(s)
    for b in back:
        s = BoardCircle()
        s.center, s.layer, s.attributes.stroke.width = b.item.position, OPEN, round(0.15 * MM)
        s.radius_point = Vector2.from_xy(b.item.position.x + round((b.size / 2 + 0.5) * MM), b.item.position.y)
        shapes.append(s)
    layers = copper_layers(api)
    api.set_enabled_layers(len(layers), list({*api.get_enabled_layers(), *map(drawn_on, layers), OPEN}))
    if shapes:
        api.create_items(shapes)
    drawn(c, [], [], (), out)
    (x1, y1, x2, y2), scale = cut(out + '.pdf', widened([(*s.at, *s.at) for s in (*new, *back)], 3), 1600, out + '.png')
    colors = [f'{layer_name(x)} {color(layer_name(x))[0]}' for x in reversed(layers) if x in used]
    return f'x {x1:.2f}..{x2:.2f}, y {y1:.2f}..{y2:.2f} mm, {scale:.2f} pixels per mm. ' + '; '.join([*(['teardrops ' + ', '.join(colors)] if colors else []), *(['what stays without, pink rings'] if back else []), 'the board pale'])
