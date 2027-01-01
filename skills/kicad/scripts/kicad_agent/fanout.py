"""`kc fanout PART`: a short track and a via, or a way out on its own layer, for all open pins of a part together. Runs on the copy, as `route.lay_open` does.

All pins are led to a ring round the part at once by the router, on another layer than their own, so that none closes the way of another; of each only
the piece up to its first via is kept. The rest has shown that a line can go on from there with all the others there too. An end on the pin's own
layer shows less: beside a pair that lies across, it may be a pocket."""
import collections
import math
import shlex

from kipy.board_types import Track, Via
from kipy.geometry import Vector2
from kipy.proto.board import board_rules_pb2, board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.common.types.base_types_pb2 import RuleSeverity

from .advice import fills
from .board import layer_name
from .advice import no_via_between
from .boardio import FILLED, MM, PAD, TRACK, Rules, alike, distance, inside, once, ratsnest, refill, snapshot
from .exits import lead_out
from .facts import names as some, short, violations
from .room import New, Room
from .route import BETTER, PASTE, SEEDS, VIA, box_of, copper, judged, keep_off, matching, other_of_pair, picture, power_layers, router, wishes, wrong_in
from .schematic import natural
from .session import Problem

RING, PITCH = 3.0, 0.4  # mm: how far outside the pads the ends are, and how far from each other
SITES = 0.2  # mm between the places for a via that are tried where a pin only has to reach a plane, or can't get to the ring
STEP = 0.05  # mm, the router's grid
PIN = 9000000  # numbers of the pins in the router's text; they are no nets of the board
ASIDE = 2.0  # mm: so far a via that gives way is put again
GIVES = 2.0  # mm from a pin that finds no way to vias that may give way to it
RETURN = 1.5  # mm round a via of a differential pair: vias there carry its return current, and never give way
BESIDE = 1.0  # mm round a pin: what is named if it finds no way
MATE = 1.0  # mm to a pin of the same net that can take this one along


def size_of(text, option):
    try:
        out = [float(x) for x in text.split('/')]
        assert len(out) == 2 and out[0] > out[1] > 0
    except (ValueError, AssertionError):
        raise Problem(f'{option} DIAMETER/DRILL in mm, such as 0.45/0.25, not {text!r}') from None
    return out


def resized(rules, groups, track=None, via=None, gap=None):
    """Gives net groups other sizes to use, within what the rules allow. gap: a clearance that they do not allow, to see what that would do"""
    for g in groups:
        for s in rules.sizes[g].values():
            for what, mm in (('track_width', track), ('via_diameter', via and via[0]), ('via_drill', via and via[1])):
                x = getattr(s, what)
                if mm and (mm * MM < x.min - 1 or x.HasField('max') and mm * MM > x.max + 1):
                    raise Problem(f'{what.replace("_", " ")} {mm:g} mm: the rules ask for {x.min / MM:g} at least' + (f' and {x.max / MM:g} at most' if x.HasField('max') else ''))
                if mm:
                    x.opt = round(mm * MM)
    if gap:
        for table in rules.rows.values():
            for (_, group, *_), rows in table.items():
                for key, (mm, *more) in rows.items():
                    if mm and mm > gap and (group in groups or key[0] == 'group' and key[1] in groups):
                        rows[key] = gap, *more
        rules.known.clear()


class Fan:
    def __init__(self, c, a, d):
        self.board, self.api, self.a, self.d = c.pcb, c.pcb.api, a, d
        self.part = next((p for p in self.board.parts() if p.ref == a.part), None)
        if not self.part:
            raise Problem(f'no part {a.part!r} on the board')
        self.layers = sorted((x for x in self.api.get_enabled_layers() if layer_name(x).endswith('.Cu')), key=lambda x: (x == bt.BL_B_Cu, x))
        self.planes, self.costs, self.via_cost, _ = wishes(a, self.board, power_layers(f'{c.project}.kicad_pcb', self.board))
        r = math.radians(self.part.angle)
        self.back = lambda x, y: (x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r))
        self.to = lambda u, v: (u * math.cos(r) + v * math.sin(r), v * math.cos(r) - u * math.sin(r))
        us, vs = zip(*(self.back(*p.at) for p in self.part.pads))
        self.box = min(us) - RING, min(vs) - RING, max(us) + RING, max(vs) + RING
        xs, ys = zip(*(self.to(u, v) for u in self.box[::2] for v in self.box[1::2]))
        self.window = min(xs) - 1.5, min(ys) - 1.5, max(xs) + 1.5, max(ys) + 1.5
        self.own = 0 if self.part.side == 'front' else len(self.layers) - 1
        self.runs, self.stuck = 0, {}  # pin id: whether there is no way even across the others
        self.hung = {}  # {id of a pin: (it, the pin beside that a track joins it to, the track)}

    def pins(self, wanted):
        """The open pads without copper, and where the line of each goes. wanted: names of nets, or none for all"""
        edges, layer = ratsnest(self.api), self.layers[self.own]
        goal = {}
        for e in edges:
            for one, other in ((e.start, e.end), (e.end, e.start)):
                goal.setdefault(one.item.value, []).append((other.position.x_nm / MM, other.position.y_nm / MM))
        pads = [p for p in self.part.pads if p.net and p.id in goal and (not wanted or p.net in wanted)]
        self.outline = self.outlines(pads)
        ends = collections.defaultdict(list)
        for x in copper(self.api).values():
            if isinstance(x, Via) or x.layer == layer:
                ends[x.net.name] += [(q.x / MM, q.y / MM) for q in ((x.position,) if isinstance(x, Via) else (x.start, x.end))]
        begun = [p for p in pads if any(inside(self.outline[p.id], q) for q in ends[p.net])]
        through = [p for p in pads if p.item.padstack.drill.diameter.x]
        self.pads = sorted((p for p in pads if p not in begun and p not in through), key=lambda p: natural(p.number))
        self.goal = {p.id: min(goal[p.id], key=lambda q: math.dist(p.at, q)) for p in self.pads}
        return begun, through

    def outlines(self, pads):
        shapes = self.api.get_pad_shapes_as_polygons([p.item for p in pads], self.layers[self.own]) if pads else []
        return {p.id: [(n.point.x / MM, n.point.y / MM) for n in s.outline.nodes] if s else [] for p, s in zip(pads, shapes)}

    # ---- the router

    def together(self, width):
        """Takes the pins out of `pads` that a straight track joins to a neighbour of their net which is led out, or has copper: [(pin, neighbour)]"""
        room, mates, own = Room(self.api, [p.item for p in self.board.parts()]), collections.defaultdict(list), {p.id for p in self.pads}
        for p in self.pads:
            for q in self.part.pads:
                if q.net == p.net and q.id != p.id and math.dist(p.at, q.at) <= MATE and not room.objections(New(self.track(p.net, self.own, width(p), p.at, q.at), room.copper)):
                    mates[p.id].append(q)
        out, led = [], [q for p in self.pads for q in mates[p.id] if q.id not in own]
        seen, waiting = {q.id for q in led}, list(self.pads)
        while led or waiting:
            if not led:  # none of the net has copper here: the first is led out
                p = waiting.pop(0)
                if p.id in seen:
                    continue
                seen.add(p.id)
                led.append(p)
            q = led.pop(0)
            for p in self.pads:
                if p.id not in seen and any(m.id == q.id for m in mates[p.id]):
                    seen.add(p.id)
                    out.append((p, q))
                    led.append(p)
        self.pads = [p for p in self.pads if p.id not in {p.id for p, _ in out}]
        return out

    def join(self, mates, widths, laid, gone):
        """Lays the tracks from pin to pin that `together` found, with the first of these widths that fits beside what is laid of the others. Returns those pins that none fits for:
        the router had not heard of these tracks, and may have put a via there"""
        room, barred = Room(self.api, [p.item for p in self.board.parts()], gone=gone), []
        for x in laid:
            room.add(x)
        for p, q in mates:
            tracks = (self.track(p.net, self.own, w, p.at, q.at) for w in widths(p))
            if t := next((t for t in tracks if not room.objections(New(t, room.copper))), None):
                room.add(t)
                self.hung[p.id] = p, q, t
            else:
                barred.append(p)
        return barred

    def track(self, net, layer, width, start, end):
        nm, x = lambda q: Vector2.from_xy(round(q[0] * MM), round(q[1] * MM)), Track()
        x.net, x.layer, x.width, x.start, x.end = self.nets[net], self.layers[layer], round(width * MM), nm(start), nm(end)
        return x

    def ends(self, p, how):
        """[(layer, place)] where the way of a pin may end. how: `near`, the half of the ring its line goes to, on another layer; `ring`, all of it;
        `own`, all of it on the pin's layer; `via`, any place for one"""
        u0, v0, u1, v1 = self.box
        steps = lambda a, b, by: [a + t * by for t in range(int((b - a) / by + 1e-6) + 1)]
        routable = [l for l, x in enumerate(self.layers) if layer_name(x)[:-3] not in self.planes]
        others = [l for l in routable if l != self.own]
        if planes := [x for (_, net), pieces in self.zones.items() if net == p.net for x in pieces]:  # the router enters no plane, but a via goes through all layers
            sites = [self.to(u, v) for u in steps(u0, u1, SITES) for v in steps(v0, v1, SITES)]
            return [(l, q) for l in others[-1:] for q in sites if math.dist(q, p.at) < RING and any(x.has(q) for x in planes)]
        if how == 'via':
            sites = [self.to(u, v) for u in steps(u0, u1, SITES) for v in steps(v0, v1, SITES)]
            return [(l, q) for l in others for q in sites if math.dist(q, p.at) < RING]
        ring = {(u, v) for u in steps(u0, u1, PITCH) for v in (v0, v1)} | {(u, v) for v in steps(v0, v1, PITCH) for u in (u0, u1)}
        ring = sorted((self.to(*q) for q in ring), key=lambda q: math.dist(q, self.goal[p.id]))
        return [(l, q) for q in (ring[:len(ring) // 2] if how == 'near' else ring) for l in (others if how != 'own' else [self.own] if self.own in routable else [])]

    def search(self, pins, rules, how, share, gone=(), kept=()):
        """Leads these pins out, past those that are led out already, which stay (kept). Returns {pin id: its items from the pad on}, with those"""
        numbers = {p.id: PIN + k for k, p in enumerate(self.pads)}
        text, by_net, _ = snapshot(self.api, STEP, self.planes, set(), self.costs, [], gone=gone, rules=rules, through=self.pads[0].at, window=self.window, as_net=numbers)
        rows = [w for w in map(str.split, text.split('\n')) if w and w[0] in ('net', 'layer')]
        cls = {w[3]: w[2] for w in rows if w[0] == 'net'}
        taking, number = [*pins, *(p for p in self.pads if p.id in kept)], {n: i for i, n in by_net.items()}
        out = [f'net {numbers[p.id]} {cls[p.net.replace(" ", "_")]} pin_{p.number}' for p in self.pads]
        for p in taking:
            i = numbers[p.id]
            outline = self.outline[p.id]
            out.append(f'term {i} 0 {1 << self.own} {p.at[0]:.5f} {p.at[1]:.5f} {len(outline)} {" ".join(f"{x:.5f} {y:.5f}" for x, y in outline)}')
            out += [f'term {i} 1 {1 << l} {x:.5f} {y:.5f} 0' for l, (x, y) in (self.ends(p, how) if p.id not in kept else [kept[p.id][1]])]
            if p.id in kept:
                out.append(f'laid {i} {kept[p.id][0]}')
        for p, q, t in self.hung.values():  # part of the way of the pin that it hangs on in the end
            while q.id in self.hung:
                q = self.hung[q.id][1]
            out.append(f'obs {numbers.get(q.id) or number[p.net]} {1 << self.own} b t {t.width / MM / 2} 2 {p.at[0]:.5f} {p.at[1]:.5f} {q.at[0]:.5f} {q.at[1]:.5f}')
        self.runs += 1
        seconds, threads = self.a.seconds * share, self.a.threads
        result = router(self.d, self.runs, text + '\n'.join(out) + '\n', [f'seconds={0.7 * seconds:.1f}', f'tidy={0.2 * seconds:.1f}', f'via={VIA * self.via_cost:g}', f'paste={PASTE}', f'better={BETTER}',
                                                                        *(['gentle=1'] if kept else [])], threads, SEEDS)
        grid = next(w for w in map(str.split, text.split('\n')) if w and w[0] == 'grid')
        place = lambda c: (float(grid[2]) + c[0] * float(grid[1]), float(grid[3]) + c[1] * float(grid[1]))
        by_number, items, got = {str(i): p for p in self.pads for i in (numbers[p.id],)}, collections.defaultdict(list), {}
        on = {w[1]: l for l, w in enumerate(w for w in rows if w[0] == 'layer')}
        for w in result:
            if w[0] == 'track':
                items[w[1]].append((on[w[2]], float(w[3]), (float(w[4]), float(w[5])), (float(w[6]), float(w[7]))))
            elif w[0] == 'via':
                items[w[1]].append((None, (float(w[2]), float(w[3])), (float(w[4]), float(w[5]))))
            elif w[0] == 'open' and w[1] in by_number:
                self.stuck[by_number[w[1]].id] = w[3] == 'no-way'
        for w in result:
            if w[0] == 'laid' and w[1] in by_number:
                p, corners = by_number[w[1]], [tuple(map(int, w[i:i + 3])) for i in range(3, len(w), 3)]
                far = max(corners[0], corners[-1], key=lambda c: math.dist(place(c), p.at))
                got[p.id] = ' '.join(w[2:]), (far[2], place(far)), self.first_piece(p, items[w[1]])
        return got

    def first_piece(self, p, items):
        """The tracks from the pad to the first via, with it, or all if there is none"""
        at, out, left = p.at, [], list(items)
        layer = self.own
        while left:
            ends = lambda x: x[2:]
            x = min(left, key=lambda x: (math.dist(at, min(ends(x), key=lambda q: math.dist(at, q))), x[0] is not None and x[0] != layer))
            left.remove(x)
            out.append(x)
            if x[0] is None:
                break
            at = max(ends(x), key=lambda q: math.dist(at, q))
        return out

    def made(self, p, items):
        """KiCad's items of what `first_piece` returns"""
        nm, out = lambda q: Vector2.from_xy(round(q[0] * MM), round(q[1] * MM)), []
        for layer, size, *ends in items:
            if layer is None:
                x = Via()
                x.position, x.diameter, x.drill_diameter = nm(ends[0]), round(size[0] * MM), round(size[1] * MM)
                x.net = self.nets[p.net]
            else:
                x = self.track(p.net, layer, size, *ends)
            out.append(x)
        return out

    # ---- vias that give way

    def loose_vias(self, nets):
        """Vias of these nets round the part that may stand elsewhere, not locked, in no group and not beside a pair's layer change: ({id: via} of those without a track, [(pin of the part,
        its tracks and via)] of those that only a pin's own short track leads to)"""
        grouped, all_ = {i.value for g in self.api.get_groups() for i in g.proto.items}, copper(self.api)
        at, free = lambda q: (q.x / MM, q.y / MM), lambda i, x: x.net.name in nets and not x.locked and i not in grouped
        touching = collections.defaultdict(list)  # (net, place): tracks that end there
        for x in all_.values():
            if not isinstance(x, Via) and x.net.name in nets:
                for q in (x.start, x.end):
                    touching[x.net.name, q.x, q.y].append(x)
        pairs = [at(v.position) for v in all_.values() if isinstance(v, Via) and other_of_pair(v.net.name, self.nets)]
        pins, stitching, led = [p for p in self.part.pads if p.net in nets and not p.item.padstack.drill.diameter.x], {}, []
        self.outline |= self.outlines(pins)
        (a, b, c, d) = self.window
        for i, v in all_.items():
            if not isinstance(v, Via) or not free(i, v) or not (a < at(v.position)[0] < c and b < at(v.position)[1] < d):
                continue
            if any(math.dist(at(v.position), q) < RETURN for q in pairs):
                continue
            items, q, came = [v], v.position, None
            while len(on := [t for t in touching[v.net.name, q.x, q.y] if t is not came]) == 1 and len(items) < 6:
                came = on[0]
                items.append(came)
                q = came.end if (came.start.x, came.start.y) == (q.x, q.y) else came.start
            if len(items) == 1 and not on:
                stitching[i] = v
            elif not on and all(free(x.id.value, x) for x in items) and (p := next((p for p in pins if inside(self.outline[p.id], at(q))), None)):
                led.append((p, items))
        once = collections.Counter(p.id for p, _ in led)
        return stitching, [(p, items) for p, items in led if once[p.id] == 1]

    def make_room(self, nets, got, rules_with):
        """The pins that are left once more, with the vias of these nets free to go elsewhere: (what is led out then, ids of what goes, the stitching vias to
        be put again, the pins led anew). All stays as it was if one of these pins would find no place"""
        stitching, led = self.loose_vias(nets)
        mine, left = list(self.pads), [p for p in self.pads if p.id not in got]
        near = lambda v: any(math.dist(p.at, (v.position.x / MM, v.position.y / MM)) < GIVES for p in left)
        stitching, led = {i: v for i, v in stitching.items() if near(v)}, [(p, items) for p, items in led if near(items[0])]
        for _ in range(2):
            if not stitching and not led:
                break
            sizes = collections.Counter((x.diameter / MM, x.drill_diameter / MM) for _, items in led for x in items[:1])
            wide = collections.Counter(x.width / MM for _, items in led for x in items[1:])
            rules = rules_with()
            if led:
                resized(rules, {rules.group[p.net] for p, _ in led} - {rules.group[p.net] for p in mine}, wide.most_common(1)[0][0], sizes.most_common(1)[0][0])
            self.pads = [*mine, *(p for p, _ in led)]
            self.goal |= {p.id: p.at for p, _ in led}
            gone = {*stitching, *(x.id.value for _, items in led for x in items)}
            more = self.search([*left, *(p for p, _ in led)], rules, 'ring', 0.3, gone=gone, kept=got)
            lost = [p.id for p, _ in led if p.id not in more]
            if not lost:
                return (more, gone, stitching, [p for p, _ in led]) if sum(p.id in more for p in left) else (got, set(), {}, [])
            led = [(p, items) for p, items in led if p.id not in lost]
        self.pads = mine
        return got, set(), {}, []

    def put_again(self, vias):
        """Back to where they were, those with something in the way beside it. Returns (moved, {id: the via as it was} of those without a place)"""
        room = Room(self.api, [p.item for p in self.board.parts()])
        at = lambda v: (v.position.x / MM, v.position.y / MM)
        stay = {i: v for i, v in vias.items() if not room.objections(New(v, room.copper))}
        self.api.create_items(list(stay.values()))
        for v in stay.values():
            room.add(v)
        moved, lost, new = {}, {}, []
        for i, v in vias.items():
            if i in stay:
                continue
            areas = [x for (_, net), pieces in fills(self.api, [layer_name(l)[:-3] for l in self.layers]).items() if net == v.net.name for x in pieces]
            place = min((q for x in areas if (q := room.free(New(v, room.copper), at(v), ASIDE, None, [x]))), key=lambda q: math.dist(q, at(v)), default=None)
            if not place:
                lost[i] = v
                continue
            w = Via()
            w.net, w.diameter, w.drill_diameter, w.position = v.net, v.diameter, v.drill_diameter, Vector2.from_xy(*(round(x * MM) for x in place))
            room.add(w)
            moved[i] = v
            new.append(w)
        if new:
            self.api.create_items(new)
        return moved, lost

    def at_fault(self, laid, before, errors_before):
        """{pin id: what KiCad's check says} of the fewest pins without whose new copper none of the errors is left that were not there before"""
        now, of = copper(self.api), collections.defaultdict(set)
        for i, items in laid.items():
            for x in items:
                of[alike(x)].add(i)
        fresh = [m for key, ms in judged(self.board).items() if key[1] == RuleSeverity.RS_ERROR for m in ms[len(errors_before.get(key, ())):]]
        by = [(m, pins) for m in fresh if (pins := {p for i in m.items if i.value in now and i.value not in before for p in of[alike(now[i.value])]})]
        out = {}
        while by:
            worst = collections.Counter(p for _, pins in by for p in sorted(pins)).most_common(1)[0][0]
            m = next(m for m, pins in by if worst in pins)
            out[worst] = f'{m.description} at {m.position.x_nm / MM:.2f},{m.position.y_nm / MM:.2f}'
            by = [(m, pins) for m, pins in by if worst not in pins]
        return out

    # ---- what is told

    def beside(self, p):
        """What lies round a pin, the nearest first"""
        near = []
        for x in copper(self.api).values():
            if x.net.name != p.net and (isinstance(x, Via) or x.layer == self.layers[self.own]):
                far = math.dist(p.at, (x.position.x / MM, x.position.y / MM)) - x.diameter / MM / 2 if isinstance(x, Via) else \
                    distance(p.at, (x.start.x / MM, x.start.y / MM), (x.end.x / MM, x.end.y / MM)) - x.width / MM / 2
                if far < BESIDE:
                    where = (x.position.x / MM, x.position.y / MM) if isinstance(x, Via) else None
                    near.append((far, f'via [{short(x.net.name)}] at {where[0]:.2f},{where[1]:.2f}' if where else f'track [{short(x.net.name)}]'))
        return list(dict.fromkeys(t for _, t in sorted(near)))[:4]


def fan(c, a, d):
    """What `plan` does on the copy for `kc fanout`, as `route.lay_open`"""
    board, api = c.pcb, c.pcb.api
    keep_off(board, a.keep_off)
    refill(api)
    every = {n.name: n for n in api.get_nets() if n.name}
    f = Fan(c, a, d)
    f.nets = every
    begun, through = f.pins(matching(a.nets, every) if a.nets else ())
    told = [f'{len(what)} pins {why}: {some([p.number for p in what], 12)}' for what, why in ((begun, 'have copper already and are left as they are'), (through, 'go through the board, so every layer reaches them')) if what]
    if not f.pads:
        return [f'nothing to lead out: {a.part} has no open pin on the surface without copper' + (' among these nets' if a.nets else ''), *told], None
    f.zones = {(l, n): pieces for (l, n), pieces in fills(api, [layer_name(l)[:-3] for l in f.layers if l != f.layers[f.own]]).items()}
    groups = lambda rules: {rules.group[p.net] for p in f.pads}
    via = size_of(a.via, '--via') if a.via else None

    def rules_with(track=a.track, via=via, gap=None):
        rules = Rules(api, f.layers)
        resized(rules, groups(rules), track, via, gap)
        return rules
    rules = rules_with()
    was_open, errors_before, before = collections.Counter(e.net.name for e in ratsnest(api)), judged(board), copper(api)

    size = lambda p: rules.size(rules.group[p.net], f.layers[f.own]).track_width
    widest = lambda p: max(size(p).opt, size(p).min) / MM
    of_pairs = set() if a.nets else {p.id for p in f.pads if other_of_pair(p.net, every)}  # they get room, but no copper: one by one would spoil the pair
    open_pins, mates = [p for p in f.pads if p.id not in of_pairs], f.together(widest)
    # All together, each towards where its line goes; who finds no way there any other
    got = f.search(f.pads, rules, 'near', 0.5)
    left = lambda: [p for p in f.pads if p.id not in got]
    if left():
        got = f.search(left(), rules, 'ring', 0.2, kept=got)
    gone, vias, anew, moved, lost = set(), {}, [], {}, {}
    if left() and a.may_move:
        got, gone, vias, anew = f.make_room(matching(a.may_move, every), got, rules_with)
    ringed = set(got)

    def rest(*ways):
        nonlocal got
        for how in ways:
            if left():
                was, got = got, f.search(left(), rules, how, 0.1, gone=gone, kept=got)
                ringed.update(got.keys() - was.keys() if how != 'via' else ())
    rest('own', 'via')
    led = lambda: {p.id: f.made(p, got[p.id][2]) for p in f.pads if p.id in got and p.id not in of_pairs}
    if mates and (barred := f.join(mates, lambda p: (widest(p), max(widest(p) / 2, size(p).min / MM)), [x for items in led().values() for x in items], gone)):
        f.pads += barred  # those need a way of their own
        rest('ring', 'own', 'via')

    if gone:
        api.remove_items([x for i, x in before.items() if i in gone])
    if of_pairs:
        some_room = [p for p in f.pads if p.id in of_pairs]
        told.append(f'{sum(p.id in got for p in some_room)} of {len(some_room)} open pins of differential pairs have room left for a via each, and nothing laid: `kc route --pairs` does. With --nets they are led out like the others')
        f.pads = [p for p in f.pads if p.id not in of_pairs]
        got = {i: x for i, x in got.items() if i not in of_pairs}
    laid = led()
    along = {p.id for p in f.pads if p.id not in got}  # with one that found no way those that hang on it
    for p, q, t in f.hung.values():
        if q.id in along or p.id in of_pairs:
            along.add(p.id)
        else:
            laid[p.id] = [t]
    if laid:
        api.create_items(once([x for items in laid.values() for x in items], copper(api).values()))
    refill(api)
    # No plan with errors of its own: a pin that KiCad's check has something against stays open, and is told
    back = {}  # {pin id: what the check says}
    while gone_too := f.at_fault(laid, before, errors_before):
        while more := {i: gone_too[q.id] for i, (_, q, _) in f.hung.items() if q.id in gone_too and i in laid and i not in gone_too}:
            gone_too |= more
        back |= gone_too
        those = {alike(x) for i in gone_too for x in laid.pop(i)} - {alike(x) for items in laid.values() for x in items}
        api.remove_items([x for i, x in copper(api).items() if i not in before and alike(x) in those])
        refill(api)
    if vias:
        moved, lost = f.put_again(vias)
        refill(api)
    led = lead_out(board, [x for i, x in copper(api).items() if i not in before])
    told += led.in_short()
    return report(c, a, d, f, led, told, got, [(p, q) for p, q, _ in f.hung.values() if p.id in laid], ringed, moved, lost, before, was_open, errors_before, rules_with, [p for p in open_pins if p.id not in laid], open_pins, anew, back)


def report(c, a, d, f, led, told, got, mates, ringed, moved, lost, before, was_open, errors_before, rules_with, left, open_pins, anew, back):
    board, api = c.pcb, c.pcb.api
    after, errors_after, edges = copper(api), judged(board) if led.errors is None else led.errors, ratsnest(api)
    new, removed = [x for i, x in after.items() if i not in before], [x for i, x in before.items() if i not in after]
    still = collections.Counter(e.net.name for e in edges)
    name = lambda p: f'{p.number} [{short(p.net)}]'
    f.pads = [p for p in f.pads if p not in anew and p.id not in back]
    with_via = [p for p in f.pads if p.id in got and got[p.id][2][-1][0] is None]
    alone = [p for p in f.pads if p.id in got and p not in with_via]
    lines = [f'{a.part}: {len(open_pins) - len(left)} of {len(open_pins)} open pins led out, {len(with_via)} to a via' + (f', {len(mates)} to a pin beside them of the same net' if mates else '') +
             (f', {len(alone)} on their own layer' if alone else ''), *told]
    if mates:
        lines.append('joined to the pin beside: ' + some([f'{p.number}-{q.number} [{short(p.net)}]' for p, q in mates], 12))
    if alone:
        lines.append(f'no via found, a track {RING:g} mm out on their own layer: {some(map(name, alone), 12)}. Look whether a line can go on there')
    if blind := [p for p in with_via if p.id not in ringed]:
        lines.append(f'from the vias of {some(map(name, blind), 12)} no way on was found: a line may be stuck there')
    if left:
        for p in left[:12]:
            lines.append(f'NO WAY OUT for {name(p)}' + (f": what was found is taken back, as KiCad's rule check says: {back[p.id]}" if p.id in back else '' if f.stuck.get(p.id) else ', the others took the room') + (f'. Beside it: {", ".join(near)}' if (near := f.beside(p)) else ''))
        if len(left) > 12:
            lines.append(f'NO WAY OUT for {len(left) - 12} more: {some(map(name, left[12:]), 30)}')
        lines += no_via_between([left[0].part], rules_with(), {p.net for p in left}) or smaller(f, a, rules_with, left)
    if anew:
        lines.append(f'{len(anew)} pins of {some(sorted({p.net for p in anew}))} gave way: their vias were laid anew, together with the others')
    if moved or lost:
        lines.append(f'{len(moved)} vias of {some(sorted({v.net.name for v in (*moved.values(), *lost.values())}))} gave way and stand up to {ASIDE:g} mm beside' +
                     (f'; {len(lost)} found NO PLACE and are gone: {some([f"{v.position.x / MM:.2f},{v.position.y / MM:.2f}" for v in lost.values()], 8)}' if lost else ''))
    fresh = [m for key, ms in errors_after.items() for m in ms[len(errors_before.get(key, ())):]]
    hanging = [m for m in fresh if m.error_type in (board_rules_pb2.DRCET_DANGLING_TRACK, board_rules_pb2.DRCET_DANGLING_VIA)]
    fresh = [m for m in fresh if m not in hanging]
    errors = sum(m.severity == RuleSeverity.RS_ERROR for m in fresh)
    lines.append(f'DRC, zones filled anew: {errors} errors and {len(fresh) - errors} warnings that were not there before' + (f', and {len(hanging)} for ends that no line has reached yet' if hanging else ''))
    if fresh:
        lines += ['  ' + x for x in violations(board, fresh)[0]]
    names = sorted({p.net for p in open_pins})
    lines.append(f'The lines are still to be laid, from these ends: `kc route --at {a.part} ...`')
    edits = editor_commands_pb2.ApplyEdits(as_read=[api.as_read(removed), api.as_read(new)]).SerializeToString()
    x1, y1, x2, y2 = f.window
    return lines, dict(edits=edits, swap=None, seconds=min(FILLED), names=names, nets={n: (was_open[n], still[n]) for n in sorted({*names, *was_open, *still})},
                       wrong=[wrong_in(errors_before), wrong_in(errors_after)], picture=picture(c, new, edges, set(names), (x1, y1, x2, y2), f'{d}/plan'),
                       errors=errors, open=sum(still[n] for n in names), new=[x.id.value for x in new], removed=[x.id.value for x in removed])


def smaller(f, a, rules_with, left):
    """Which of the pins that are left would get out with the smallest sizes that the rules allow, and with a smaller distance, which they do not"""
    rules, stuck, left = rules_with(), dict(f.stuck), [p for p in left if p in f.pads]
    if not left:
        return []
    sizes = [s for p in left for s in rules.sizes[rules.group[p.net]].values()]
    least = lambda what: max(getattr(s, what).min for s in sizes) / MM
    track, via = least('track_width'), (max(least('via_diameter'), least('via_drill') + 2 * least('annular_width')), least('via_drill'))
    now = lambda what: max(getattr(s, what).opt for s in sizes) / MM
    out, still = [], left
    if track < now('track_width') or via[0] < now('via_diameter'):
        more = f.search(still, rules_with(track, via), 'ring', 0.15)
        still = [p for p in still if p.id not in more]
        if more:
            out.append(f'with --track {track:g} --via {via[0]:g}/{via[1]:g}, the least the rules allow, {len(more)} more would get out: {some([p.number for p in left if p.id in more], 30)}')
    asked = max(rules.row(TRACK, g, (PAD, g, None), f.layers[f.own])[0] or 0 for g in {rules.group[p.net] for p in left})
    gap = a.gap or max(f.api.get_design_rules().rules.proto.constraints.min_clearance.value_nm / MM, 0.1)
    if still and gap < asked:
        more = f.search(still, rules_with(track, via, gap), 'ring', 0.15)
        if more:
            out.append(f'NOT ALLOWED by the rules, so not laid: with {gap:g} mm to other nets instead of {asked:g}, {len(more)} more would get out: {some([p.number for p in still if p.id in more], 30)}. '
                       'That takes a net class or a rule for these nets: the person decides')
    f.stuck = stuck
    return out
