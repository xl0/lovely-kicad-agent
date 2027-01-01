"""`kc place`: places parts with the placer (router/placer.cpp) on a copy of the open board, in a KiCad of its own without a window. The open
board stays as it is. Several tries; the best three are routed, and the one that routes best is the plan: a cost alone has been wrong."""
import base64
import collections
import concurrent.futures
import contextlib
import fnmatch
import json
import math
import os
import re
import shlex
import tempfile
import time

from . import children, progress
from .room import PASTE, around, inside, sides
from .route import PREFIX, VIA, box_of, copied, copper, free, judged, drawn, kept, new_plan, opened, power_layers, router, rules_of, what_is_new, wrong_in
from .apply import copy_of
from .board import BoardEdit, crossing, from_segment, on_layers, reach, within
from .boardio import MM, flat, lay, pasted, ratsnest, refill, snapshot
from .facts import names as some, short, violations
from .look import side_by_side, widened
from .placeio import GROUND, LARGE, SUPPLY, Part, bodies, corners, farads, hull, in_board, is_chip, is_connector, is_light, dear_ground, listed, outline_area, placement, planes_of, put, result_of, roles_on, copper_of, size
from .schematic import natural
from .session import Problem
from .stepwise import Watch, groups, walk

from google.protobuf.any_pb2 import Any
from kipy.board_types import Via, unwrap
from kipy.geometry import Angle, Vector2
from kipy.proto.board import board_rules_pb2, board_types_pb2 as bt
from kipy.proto.common.types.base_types_pb2 import KIID, RuleSeverity

PLACER = f'{PREFIX}/bin/kicad-placer'
ROOT = f'{tempfile.gettempdir()}/kicad-place-{os.getuid()}'
CANDIDATES = 3  # so many are routed
DEAR = 5  # an inner layer that zones mostly fill
MUCH = 0.8  # with an estimate of this part of the cost of what is there, places from nothing are routed to tell of them
SAME = 0.01  # so much more or less copper is no difference
EARNS = 3  # mm of track that a move has to be good for, by the router's result and by how much nearer the part is to its pin
WIDEST = 30  # mm: larger chips and plugs are shown only where the parts belong
STEEP = 10  # mm of track that each mm is worth by which a part is too far from its pin, as in router/placer.cpp
BRACKETS = 'straight, in brackets along the copper of the plan and its proof, filled areas free, - where none joins them'
ACROSS, BENDS, LONG = 20, 2, 2  # mm that a plane bridges; along the copper so many times the straight distance is allowed; and what each mm beyond is worth, mm of track
HAIR = 0.3  # mm: so little is no move worth making
ROUNDS = 5  # of putting back what does not route
KIND = 0.03  # each further kind of unit has to route that much better
FULL = 40  # parts told one by one; of more those in units are told together
STEPS = 90, 45, 15  # degrees, of --turn
AWAY = 700  # mm
ROUND = 3  # mm: what is so near to the parts that move counts as at them
PACKED = 0.6  # so much of the free ground under parts is what the search still copes with
MEMORY = 3e9  # bytes for all tries together
SILK = {board_rules_pb2.DRCET_SILK_CLEARANCE, board_rules_pb2.DRCET_SILK_MASK_CLEARANCE, board_rules_pb2.DRCET_SILK_EDGE_CLEARANCE}
# What a place can cause. Of all others KiCad tells the first some hundred: with a few gone, some that were always there come into its list
BEYOND, FEW, WINDOW = 10, 12, 0.5  # of `needed`: mm, pads of a net that all count, and so much of a board is worth being cut out
BY_PLACE = SILK | {getattr(board_rules_pb2, f'DRCET_{x}') for x in (
    'CLEARANCE', 'COPPER_OUTSIDE_BOARD', 'CREEPAGE', 'DRILLED_HOLES_COLOCATED', 'DRILLED_HOLES_TOO_CLOSE', 'EDGE_CLEARANCE', 'HOLE_CLEARANCE', 'ALLOWED_ITEMS',
    'NPTH_IN_COURTYARD', 'PTH_IN_COURTYARD', 'OVERLAPPING_FOOTPRINTS', 'SHORTING_ITEMS', 'SOLDERMASK_BRIDGE', 'TRACKS_CROSSING', 'TEXT_ON_EDGECUTS', 'ASSERTION_FAILURE')}
COPPER = {getattr(board_rules_pb2, f'DRCET_{x}') for x in ('CLEARANCE', 'SHORTING_ITEMS', 'TRACKS_CROSSING', 'HOLE_CLEARANCE', 'DRILLED_HOLES_TOO_CLOSE', 'DRILLED_HOLES_COLOCATED')}  # no part stays for these
LISTED = 199  # so many of a kind KiCad tells, no more
STAYS = ('J', 'P', 'CN', 'CON', 'H', 'MH', 'USB', 'SW', 'BT', 'BAT', 'FID', 'LOGO', 'ANT', 'KEY', 'TP')  # not taken by --area alone


# ---- which parts

def chosen(board, a):
    """({ids of the footprints to move}, lines about those left out)"""
    parts, box = board.parts(), box_of(a.area) if a.area else None
    outline = board.outline()
    beside = lambda p: outline and not (outline[0] < p.at[0] < outline[2] and outline[1] < p.at[1] < outline[3])
    fits = lambda p, patterns: any(fnmatch.fnmatchcase(p.ref, x) for x in patterns)
    for x in [*a.parts, *a.fix]:
        if not any(fits(p, [x]) for p in parts):
            raise Problem(f'no part {x!r} on the board')
    asked = [p for p in parts if fits(p, a.parts) or a.new and beside(p)]
    if not a.parts and not a.new and box:
        within = lambda b: box[0] <= b[0] and box[1] <= b[1] and b[2] <= box[2] and b[3] <= box[3]  # all of it
        asked = [p for p in parts if within(p.box()) and re.match('[A-Za-z]*', p.ref)[0].upper() not in STAYS]
    left = []
    if lights := [p for p in asked if is_light(Part(p.item)) and not beside(p) and p.ref not in a.parts]:
        left.append(f'lights, which a person wants to see where they are, so they stay: {some(sorted((p.ref for p in lights), key=natural))}. To move them name them in full')
        asked = [p for p in asked if p not in lights]
    if over := [p for p in asked if p.ref not in a.parts and outline and hangs_over(Part(p.item), outline)]:
        left.append(f'their body hangs over the edge of the board, so they stay: {some(sorted((p.ref for p in over), key=natural))}. To move them name them in full')
        asked = [p for p in asked if p not in over]
    locked = [p.ref for p in asked if p.item.locked and not fits(p, a.fix)]
    grouped = {i.value for g in board.api.get_groups() for i in g.proto.items}
    in_group = [p.ref for p in asked if p.item.id.value in grouped and not p.item.locked and not fits(p, a.fix)]
    if locked:
        left.append(f'locked, so they stay: {some(sorted(locked, key=natural))}')
    if in_group:
        left.append(f'in a group, so they stay: {some(sorted(in_group, key=natural))}')
    return {p.item.id.value for p in asked if not p.item.locked and p.item.id.value not in grouped and not fits(p, a.fix) and any(q.net for q in p.pads)}, left


def turning(board, a):
    """{id: ((x, y) in the part's frame, step in degrees, words for the point)} of --turn, and lines about what can't"""
    out, notes, parts = {}, [], board.parts()
    grouped = {i.value for g in board.api.get_groups() for i in g.proto.items}
    for text in a.turn:
        name, _, step = text.partition('=')
        pattern, _, number = name.partition('.')
        if step not in ('', *map(str, STEPS)):
            raise Problem(f'--turn {text}: steps of {", ".join(map(str, STEPS))} degrees, not {step}')
        found = [p for p in parts if fnmatch.fnmatchcase(p.ref, pattern)]
        if not found:
            raise Problem(f'--turn: no part {pattern!r} on the board')
        for p in found:
            pads = [q.item for q in p.pads if q.number == number] if number else []
            if number and not pads:
                raise Problem(f'--turn {text}: {p.ref} has no pad {number!r}')
            if p.item.locked or p.item.id.value in grouped:
                notes.append(p.ref)
            else:
                at = (pads[0].position.x / MM, pads[0].position.y / MM) if number else (0, 0)
                out[p.item.id.value] = at, int(step or 90), f'pad {number}' if number else 'origin'
    return out, [f'locked or in a group, so they do not turn: {some(sorted(notes, key=natural))}'] if notes else []


def with_their_chips(board, a, ids):
    """--at: the parts that belong to these, by what the netlist says"""
    parts = {p.ref for p in board.parts()}
    for x in a.at:
        if x not in parts:
            raise Problem(f'no part {x!r} on the board')
    every = listed(board.api)
    _, told = roles_on(board.api, every)
    out = set(ids)
    for i, role in told.items():
        if role.of in a.at and not every[i].locked:
            out.add(every[i].id)
    return out


# ---- the work

def needed(edge, every, ids, nets, box, pins, belong):
    """x0, y0, x1, y1 of the piece of the board that these parts' lines can need: the parts, what they are joined to, the nearest of it if the net has
    many pads, and BEYOND round that; None if that is most of the board. box: of --area. pins: places that they shall be near. belong: ids of those that have such
    a place; of the others beside the board nobody knows where on their nets they will be"""
    there = collections.defaultdict(list)
    for p in every:
        for q in p.pads:
            if q.net in nets and p.item.id.value not in ids:
                there[q.net].append(q.at)
    out = [(*x, *x) for x in pins] + ([box] if box else [])
    for p in every:
        b = p.box()
        if p.item.id.value not in ids:
            continue
        lost = not (edge[0] < p.at[0] < edge[2] and edge[1] < p.at[1] < edge[3])
        out += [] if lost and not box else [b]
        for q in p.pads:
            others = there.get(q.net, ())
            if others and (len(others) <= FEW or lost and p.item.id.value not in belong and not GROUND.search(q.net)):
                out += [(*x, *x) for x in others]
            elif others:
                x = min(others, key=lambda x: math.dist(x, q.at))
                out.append((*x, *x))
    if not out:
        return None
    out = [max(edge[k], min(b[k] for b in out) - BEYOND) if k < 2 else min(edge[k], max(b[k] for b in out) + BEYOND) for k in range(4)]
    size = lambda b: (b[2] - b[0]) * (b[3] - b[1])
    return out if size(out) < WINDOW * size(edge) else None


def cut_out(api, every, window, ids, nets, poured):
    """Takes from the copy the parts, tracks, vias and zones outside the window, but for what reaches into it of `nets`, to its ends, and all
    of those that no zone joins: every fill and rule check after that is quick. The zones are to be filled again after that. Returns the names of the nets that were whole before"""
    whole = {n.name for n in api.get_nets()} - {e.net.name for e in ratsnest(api)} - nets
    zones = [z for z in api.get_zones() if z.proto.type == bt.ZT_COPPER and z.net]
    lines = nets - {z.net.name for z in zones}
    partly = nets - lines - poured  # where a zone is not everywhere a track may go on from these parts to others
    apart = lambda b, r=0: b[0] > window[2] + r or b[1] > window[3] + r or b[2] < window[0] - r or b[3] < window[1] - r
    ends = lambda x: [(p.x / MM, p.y / MM) for p in ((x.position,) if isinstance(x, Via) else (x.start, x.end))]
    around = lambda ps: tuple(f(p[k] for p in ps) for f in (min, max) for k in (0, 1))
    there = copper(api)
    out = {i: x for i, x in there.items() if x.net.name not in lines and apart(around(ends(x)), 5)}  # on the way to its via to a plane it may leave the window
    pads = [(q.at, reach(q.item), on_layers(q.item), q.net, p.item.id.value) for p in every for q in p.pads if q.net in partly]
    stay = set(ids)
    for group, marks in pieces([x for x in there.values() if x.net.name in partly], pads):
        if not group <= out.keys():
            stay |= marks
            for i in group & out.keys():
                del out[i]
    gone = [p.item for p in every if p.item.id.value not in stay and apart(p.box()) and lines.isdisjoint(q.net for q in p.pads)] + [*out.values()]
    gone += [z for z in zones if z.net.name not in nets and all(apart(around(flat(q.outline))) for q in z.proto.outline.polygons)]
    api.remove_items(gone)
    return whole


def hanging(board, ids):
    """Tracks and vias that serve nothing but the pads of these parts, such as a pad's via to a plane"""
    edit = BoardEdit(board, 'look')
    for p in edit._every:
        if p.item.id.value in ids:
            edit._leave(p, True)
            p.item.position = Vector2.from_xy(p.item.position.x + round(5000 * MM), p.item.position.y)
    return {i.id.value for i, *_ in edit._hanging()}


def pieces(copper_, pads):
    """[(ids of the tracks and vias, marks of the pads they end at)] of joined copper. pads: [(place, reach, layers, net, mark)]"""
    xy, out = lambda v: (v.x / MM, v.y / MM), []
    by, pads_of = collections.defaultdict(list), collections.defaultdict(list)
    for x in copper_:
        by[x.net.name].append(x)
    for *pad, net, mark in pads:
        pads_of[net].append((*pad, mark))
    for net, items in by.items():
        lines = [(xy(x.position),) * 2 if isinstance(x, Via) else (xy(x.start), xy(x.end)) for x in items]
        half = [(x.diameter if isinstance(x, Via) else x.width) / MM / 2 for x in items]
        on = [None if isinstance(x, Via) else x.layer for x in items]
        up = list(range(len(items)))

        def root(i):
            while up[i] != i:
                up[i] = up[up[i]]
                i = up[i]
            return i
        left, right = ([f(a[0], b[0]) + sign * h for (a, b), h in zip(lines, half)] for f, sign in ((min, -1), (max, 1)))
        active = []
        for i in sorted(up, key=left.__getitem__):  # only those that overlap in x are compared
            active = [j for j in active if right[j] >= left[i]]
            for j in active:
                if (on[i] is None or on[j] is None or on[i] == on[j]) and root(i) != root(j) and min(
                        *(from_segment(e, *lines[j]) for e in lines[i]), *(from_segment(e, *lines[i]) for e in lines[j])) < max(half[i], half[j]):
                    up[root(i)] = root(j)
            active.append(i)
        ids, marks = collections.defaultdict(set), collections.defaultdict(set)
        for i, x in enumerate(items):
            ids[root(i)].add(x.id.value)
        for at, r, layers, mark in pads_of[net]:
            for i, line in enumerate(lines):
                if (on[i] is None or on[i] in layers) and from_segment(at, *line) < r + half[i]:
                    marks[root(i)].add(mark)
        out += [(ids[k], marks[k]) for k in ids]
    return out


def taken_up(board, parts, ids, may_go, nets, poured, area, anew=False):
    """Takes up on the copy what serves nothing but the pads of the parts that move: back to the next branch, pad or zone. What lies wholly outside
    the box round these parts (and `area`) stays, if it leads to anything there, and so does what holds a zone or another part.
    The zones are to be filled again after that. anew: all of the lines that lead to these parts goes there, but for poured nets: what is left would be in the way.
    Returns ({ids that are gone}, [nets where something stays for that], None if nothing was touched, {ids that would go, but are locked or in a group})"""
    api, there = board.api, copper(board.api)
    pads = [(q.at, reach(q.item), on_layers(q.item), q.net, p.item.id.value in ids) for p in board.parts() for q in p.pads if q.net in nets]
    ours = [x for x in there.values() if x.net.name in nets]
    whole = set().union(*(group for group, marks in pieces(ours, pads) if marks == {True} or anew and True in marks and there[min(group)].net.name not in poured))  # what joins no pad at all is nobody's, as vias that stitch planes
    # What ends in a small zone may carry a current from there to another: it is not only theirs
    small = [z for z in api.get_zones() if z.proto.type == bt.ZT_COPPER and z.net and z.net.name in nets - poured]
    for group, _ in pieces([there[i] for i in whole], pads):
        ends = [((p.x / MM, p.y / MM), x) for x in map(there.get, group) for p in ((x.position,) if isinstance(x, Via) else (x.start, x.end))]
        if any(z.net.name == x.net.name and (isinstance(x, Via) or x.layer in z.layers) and within(at, z) for z in small for at, x in ends):
            whole -= group
    boxes = [p.box() for p in board.parts() if p.item.id.value in ids] + ([area] if area else [])
    near = [f(b[k] for b in boxes) + d for k, f, d in ((0, min, -ROUND), (1, min, -ROUND), (2, max, ROUND), (3, max, ROUND))]

    def outside(x):
        ends = [(p.x / MM, p.y / MM) for p in ((x.position,) if isinstance(x, Via) else (x.start, x.end))]
        return any(all(sign * e[k % 2] > sign * near[k] for e in ends) for k, sign in enumerate((-1, -1, 1, 1)))
    at = {i: (p.x, p.y, p.angle) for i, p in enumerate(parts) if p.id in ids}
    api.remove_items([there[i] for i in whole & may_go])
    gone = whole | hanging(board, ids)
    if not gone:
        return set(), None, set()
    far = {i for i in gone if outside(there[i])}
    stays = [(q[0], *q[1:]) for q in pads if not q[-1]]
    far = set().union(*(group for group, marks in pieces([there[i] for i in far], stays) if marks))
    gone, fast = (gone - far) & may_go, gone - far - may_go
    if back := whole & may_go & far:
        api.create_items([there[i] for i in back])
    # With the parts out of the way: what is open then is open among the others
    broken = lambda: collections.Counter(e.net.name for e in ratsnest(api, sorted(nets)))
    put(api, {i: (x + (AWAY if x < 500 else -AWAY), y, a) for i, (x, y, a) in at.items()}, parts)
    if whole & gone:
        api.create_items([there[i] for i in whole & gone])
    refill(api)
    was = broken()
    api.remove_items([there[i] for i in gone])
    refill(api)
    now = broken()
    holding = sorted((n for n in (nets & poured if anew else nets) if now[n] > was[n]), key=natural)
    if back := {i for i in gone if there[i].net.name in holding}:
        api.create_items([there[i] for i in back])
    put(api, at, parts)
    return gone - back, holding, fast


def set_up(board, parts, was, places, there, most, nets, poured, bare, base):
    """Makes the copy the board as a try has it: only what leads to parts that really move is taken up, of `most`, and what lies where they go now. bare: the
    try began from nothing. Returns ({ids of tracks and vias that are gone}, new errors, solder that runs into vias, in words)"""
    api = board.api
    now = copper(api)
    api.create_items([x for i, x in there.items() if i not in now])
    put(api, was, parts)
    moves = {parts[i].id for i, to in places.items() if shifted(was[i], to)}
    ours = moves | {q.id.value for p in parts if p.id in moves for q in p.pads}
    gone = taken_up(board, parts, moves, most, nets, poured, None, bare)[0] if most and moves else set()
    put(api, places, parts)
    for _ in range(3):
        refill(api)
        wrong, paste = fresh_errors(judged(board, True), base, ours), in_paste(board, moves)
        lies = ({i.value for m in wrong if m.error_type not in SILK for i in m.items} | {i for i, _ in paste}) & (most - gone)
        if not lies:
            break
        api.remove_items([there[i] for i in lies])
        gone |= lies
    return gone, wrong, [x for _, x in paste]


def run(d, seeds, threads, seconds, more=(), board='board'):
    """The placer's tries: [(file, places, figures)], the best first"""
    out = f'{d}/place-{board}'
    command = ['nice', '-n', '10', PLACER, f'{d}/{board}', out, f'seeds={seeds}', f'threads={threads}', f'seconds={seconds}', *more]
    progress.at('searching for places')
    code, said = children.run(command)
    if code:
        raise Problem(f'the placer failed: {said.strip()[-500:] or f"signal {-code}"}')
    files = [out] if seeds == 1 or 'moves=0' in more else [f'{out}.{k + 1}' for k in range(seeds)]
    return [(f, *result_of(f)) for f in files]


def tied(parts, was, places):
    """{part that moves: those that go back to where they were if it does}: what lies there now, and all copies of a unit"""
    body = lambda i, at: hull([(at[0] + x * math.cos(math.radians(at[2])) + y * math.sin(math.radians(at[2])), at[1] - x * math.sin(math.radians(at[2])) + y * math.cos(math.radians(at[2])))
                               for x, y in max(parts[i].yards.get(parts[i].side, []), key=len, default=None) or parts[i].body or [(0, 0)]])
    moved_ = [i for i, to in places.items() if shifted(was[i], to)]
    now, old = {i: body(i, places[i]) for i in moved_}, {i: body(i, was[i]) for i in moved_}
    far = lambda p, q: any(max(x[k] for x in p) < min(x[k] for x in q) or max(x[k] for x in q) < min(x[k] for x in p) for k in (0, 1))
    return {i: {j for j in moved_ if j != i and (places[j][3] == places[i][3] not in ('-', 'single') or parts[j].side == parts[i].side and not far(old[i], now[j]) and crossing(old[i], now[j]))}
            for i in moved_}


def bound(ties, sorry):
    """Which parts go back if these do. ties: of `tied`"""
    todo, back = list(sorry), set()
    while todo:
        i = todo.pop()
        if i not in back:
            back.add(i)
            todo += ties[i] - back
    return back


def few(tries):
    """The tries to be routed: the best, and then rather another number of kinds of units than one more of the same. None that leaves a part
    lying on something, if there are others; but one that mends is always among them, as its parts can go back to where they were"""
    mended = [t for t in tries if t[2]['kept'] == '1']
    tries = [t for t in tries if t[2]['lying'] == '0'] or tries
    if mended and not any(t in mended for t in tries):
        tries = [*tries, mended[0]]
    out = tries[:1]
    out += [t for t in tries[1:] if t[2]['kept'] == '1' != tries[0][2]['kept']][:1]  # one that began with the places as they are
    for t in sorted((t for t in tries[1:] if t not in out), key=lambda t: sum(t[2]['kinds'] == o[2]['kinds'] for o in out)):
        if len(out) < CANDIDATES:
            out.append(t)
    return out


def pad_at(parts, i, k, places=None):
    """Where a pad lies on the board, by these places"""
    p, q = parts[i], parts[i].pads[k].position
    x, y, a = places[i][:3] if places and i in places else (p.x, p.y, p.angle)
    a = math.radians(a)
    return x + q.x / MM * math.cos(a) + q.y / MM * math.sin(a), y - q.x / MM * math.sin(a) + q.y / MM * math.cos(a)


def loops(parts, among, places=None):
    """{part: mm} round the loop of each small capacitor of `among` between ground and a pin of a chip or plug: that nearest pin with its net, its pads, the
    nearest ground pin there. By the netlist and the places alone, not by what a plan takes them for: so all plans count the same ones"""
    at = lambda i, k: pad_at(parts, i, k, places)
    pins, out = collections.defaultdict(list), {}
    for j, p in enumerate(parts):
        if (is_chip(p) or is_connector(p)) and len(p.pads) > 3:
            for k, n in enumerate(p.nets):
                pins[n].append((j, k))
    for i in among:
        nets = parts[i].nets
        if parts[i].is_c and len(nets) == 2 and all(nets) and sum(bool(GROUND.search(n)) for n in nets) == 1 and (farads(parts[i].value) or 0) < LARGE:
            g = next(k for k, n in enumerate(nets) if GROUND.search(n))
            ways = [math.dist(at(j, m), at(i, 1 - g)) + min(math.dist(at(i, g), at(j, k)) for o, k in pins[nets[g]] if o == j)
                    for j, m in pins[nets[1 - g]] if any(o == j for o, _ in pins[nets[g]])]
            if ways:
                out[i] = min(ways) + math.dist(at(i, 0), at(i, 1))
    return out


def in_paste(board, ids):
    """[(id of a via, words)] of vias whose hole is nearer than PASTE to a pad with solder paste of these parts, or in it: it would run in. The pad's box counts"""
    holes = collections.defaultdict(list)
    for v in board.api.get_vias():
        x, y = v.position.x / MM, v.position.y / MM
        holes[int(x // 2), int(y // 2)].append((x, y, v.drill_diameter / MM / 2, v))
    out = []
    for p in board.parts():
        for q in p.pads if p.item.id.value in ids else ():
            if not pasted(q.item):
                continue
            box = in_board(p.item, corners(q.item, q.item.padstack.layers[0]))
            reach_ = [int((f(c[k] for c in box) + sign * 1.5) // 2) for k in (0, 1) for f, sign in ((min, -1), (max, 1))]
            for cell in ((i, j) for i in range(reach_[0], reach_[1] + 1) for j in range(reach_[2], reach_[3] + 1)):
                for x, y, r, v in holes.get(cell, ()):
                    inside = sum((a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0] for a, b in zip(box, box[1:] + box[:1])) % 2
                    far = 0 if inside else max(0, min(from_segment((x, y), a, b) for a, b in zip(box, box[1:] + box[:1])) - r)
                    if far < PASTE - 0.005:
                        out.append((v.id.value, f'pad {q} [{short(q.net)}] {"on" if inside else f"{far:.2f} mm from"} the hole of the via [{short(v.net.name)}] at {x:.2f},{y:.2f}'))
    return out


def on_bodies(parts, ids):
    """{(reference, reference)}: pairs of which one moves and that lie on each other by what is drawn of them. KiCad sees only courtyards"""
    room = bodies(parts)
    at = {i: q for i, p in enumerate(parts) if (q := [in_board(p.item, y) for y in ([room[i]] if i in room else p.yards.get(p.side, []))])}
    boxes = {i: tuple(f(c[k] for y in q for c in y) for k in (0, 1) for f in (min, max)) for i, q in at.items()}
    return {tuple(sorted((parts[i].ref, parts[j].ref))) for i in boxes if parts[i].id in ids for j in boxes if i != j and parts[i].side == parts[j].side
            and boxes[i][0] < boxes[j][1] and boxes[j][0] < boxes[i][1] and boxes[i][2] < boxes[j][3] and boxes[j][2] < boxes[i][3]
            and any(covers(x, y) for x in at[i] for y in at[j])}


def covers(p, q):
    """Whether two polygons, hollow ones too, lie on each other by more than a hair"""
    ring = lambda r: list(zip(r, r[1:] + r[:1]))
    side = lambda a, b, c: (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if any(side(a, b, c) * side(a, b, d) < -1e-4 and side(c, d, a) * side(c, d, b) < -1e-4 for a, b in ring(p) for c, d in ring(q)):
        return True
    inside = lambda x, r: sum((a[1] > x[1]) != (b[1] > x[1]) and x[0] < (b[0] - a[0]) * (x[1] - a[1]) / (b[1] - a[1]) + a[0] for a, b in ring(r)) % 2
    middle = lambda r: tuple(sum(c[k] for c in r) / len(r) for k in (0, 1))
    return bool(inside(middle(p), q) or inside(middle(q), p))


def weighed(lines):
    """{net: [open lines, mm, vias]} of a router's result"""
    out = collections.defaultdict(lambda: [0, 0, 0])
    for w in lines:
        if w[0] == 'open':
            out[int(w[1])][0] = int(w[2])
        elif w[0] == 'track':
            out[int(w[1])][1] += math.dist(map(float, w[4:6]), map(float, w[6:8]))
        elif w[0] == 'via':
            out[int(w[1])][2] += 1
    return out


def fresh_errors(now, base, ours):
    """KiCad's error markers in `now` that are not in `base`, both as of `judged` with the accepted ones, and that places can cause; of the silkscreen the warnings too.
    What a part had before, accepted or not, counts as the same wherever it stands now. Of a kind that fills its list only those count that name `ours`, the ids of what moves"""
    had, lists, out = collections.Counter(), (collections.Counter(), collections.Counter()), []
    for k, ms in base.items():
        had[k[0], k[2]] += len(ms)
    for of, count in zip((base, now), lists):
        for k, ms in of.items():
            count[k[0]] += len(ms)
    for k, ms in sorted(now.items(), key=lambda x: x[0][1] != RuleSeverity.RS_EXCLUSION):  # what is accepted still is not the one that is new
        if k[1] == RuleSeverity.RS_EXCLUSION:
            had[k[0], k[2]] = max(0, had[k[0], k[2]] - len(ms))
        elif (k[1] == RuleSeverity.RS_ERROR or k[0] in SILK and k[1] == RuleSeverity.RS_WARNING) and k[0] in BY_PLACE and (max(x[k[0]] for x in lists) < LISTED or ours & set(k[2])):
            out += ms[had[k[0], k[2]]:]
            had[k[0], k[2]] = max(0, had[k[0], k[2]] - len(ms))
    return out


def shorts(now, owner):
    """{part's id: [KiCad's error markers]} of `judged`: what its pads touch or are too near to that is not its own. owner: {pad's id: its part's}"""
    out = collections.defaultdict(list)
    for (kind, severity, ids, *_), ms in now.items():
        if kind in COPPER and severity == RuleSeverity.RS_ERROR and len({owner.get(i, i) for i in ids}) > 1:
            for p in {owner[i] for i in ids if i in owner}:
                out[p] += ms
    return out


def covered(board, ids):
    """Ids of other parts on whose reference or value one of these lies now"""
    silk = {bt.BL_F_SilkS: 0, bt.BL_B_SilkS: 1}
    parts = [Part(f) for f in board.api.get_footprints()]
    lie = [(p.side, hull(in_board(p.item, p.body))) for p in parts if p.id in ids and p.body]
    texts = [(p.id, silk[f.layer], f.text) for p in parts if p.id not in ids and not p.locked for f in (p.item.reference_field, p.item.value_field) if f.visible and f.text.value and f.layer in silk]
    out = set()
    for (i, side, _), b in zip(texts, board.api.get_item_bounding_box([t for *_, t in texts]) if texts else []):
        if b:
            x0, y0, x1, y1 = b.pos.x / MM, b.pos.y / MM, (b.pos.x + b.size.x) / MM, (b.pos.y + b.size.y) / MM
            if any(side == at and crossing([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], q) for at, q in lie):
                out.add(i)
    return out


def lettered(board, ids):
    """Puts the visible references and values of these parts, and those of others that they cover now, to free places beside them. ({id: {'reference': (x, y in the part's frame, angle)}}, those without
    a free place: they keep to their old place beside the part)"""
    out, crowded = collections.defaultdict(dict), []
    ids = ids | covered(board, ids)
    with contextlib.redirect_stdout(None), board.edit('Texts') as e:
        for p in e._every:
            for name in ('reference', 'value') if p.item.id.value in ids else ():
                field = getattr(p.item, f'{name}_field')
                if field.visible and field.text.value and field.layer in (bt.BL_F_SilkS, bt.BL_B_SilkS):
                    angle, lies = field.text.attributes.angle, (field.text.position.x, field.text.position.y)
                    for turned in (angle, (angle + 90) % 180, None):
                        if turned is None:
                            crowded.append(p.ref)
                            field.text.attributes.angle, field.text.position = angle, Vector2.from_xy(*lies)
                            break
                        told, field.text.attributes.angle = len(e.changes), turned
                        e.text(p, field=name, free=True)
                        if not any('no room' in str(x) for x in e.changes[told:]):
                            break
                    e.update(p.item)
                    out[p.item.id.value][name] = field.text.position.x, field.text.position.y, field.text.attributes.angle
    return out, crowded


def plan(s, a):
    """Makes a plan for the project of Session `s`, by the arguments `a` of `kc place`. Returns the lines to tell."""
    if not os.path.exists(PLACER):
        raise Problem(f'the KiCad at {PREFIX} is older than `kc place`: it needs one from build/build.sh with bin/kicad-placer')
    if not (a.parts or a.at or a.area or a.new or a.turn):
        raise Problem("say which parts: 'C*' R7, --at U3 for those that belong to it, --new for those beside the board, --area x1,y1,x2,y2")
    t0, name = time.time(), os.path.basename(s.project)
    with progress.told('place', 'copying the open board'), new_plan(s.project, ROOT) as (number, d):
        copy = f'{d}/{name}'
        revision = copied(s, copy)
        read_only = s.pcb.read_only()
        with opened(copy, d) as c:
            try:
                told, made = work(c, a, d)
            except ValueError as e:  # of boardio and placeio
                raise Problem(f'nothing placed: {e}') from None
        told[0] = f'plan {number}: {told[0]}, {time.time() - t0:.0f} s'
        if drawing := made.pop('picture'):
            told.append(f'{d}/plan.png\n  {drawing}')
        told += [f'The open board is as it was. This plan came from: {shlex.join(["kc", *a.line])}']
        if made['parts']:
            told.append('the open board is read-only, in an older format: this plan can go on it only after converting the project for good, which the person '
                        'decides: ask them' if read_only else f'`kc place --apply {number}` puts the parts there, as one undo step; then `kc route`')
        with open(f'{d}/plan.json', 'w') as f:
            json.dump(dict(made=time.time(), command=shlex.join(['kc', *a.line]), told=told, revision=revision, rules=rules_of(copy), **made), f)
        return told


def work(c, a, d):
    """What `plan` does on the copy, open in Session `c`. Returns the lines to tell, and what is to be kept"""
    board, api = c.pcb, c.pcb.api
    planes, dear = power_layers(f'{c.project}.kicad_pcb', board)
    ids, notes = chosen(board, a)
    if a.at:
        ids = with_their_chips(board, a, ids)
    turns, more = turning(board, a)
    ids, notes = ids | set(turns), notes + more
    if not ids:
        raise Problem('no part is left to place' + ''.join(f'; {x}' for x in notes))
    ignored = {x.rule_type for x in api.get_design_rules().rules.proto.severities if x.severity == RuleSeverity.RS_IGNORE}
    loose = board_rules_pb2.DRCET_OVERLAPPING_FOOTPRINTS in ignored
    near = dict(near_of(x) for x in a.near)
    stray = near and sorted(set(near) - {p.ref for p in board.parts() if p.item.id.value in ids})
    if stray:
        raise Problem(f'--near: {some(stray)} is not among the parts to be placed')

    footprints = [Part(f) for f in api.get_footprints()]
    boxes = [(b, p.id) for p in footprints if p.id in ids and (b := on_board(p, board.outline()))]

    # What lies beside the board and stays there says nothing about it, and no line can go there; but where its lines go on to counts
    through, every = [], board.parts()
    if edge := board.outline():
        on = lambda b: b[0] < edge[2] and b[2] > edge[0] and b[1] < edge[3] and b[3] > edge[1]
        beside = [p for p in every if p.item.id.value not in ids and not on(p.box())]
        if beside:
            through, by = seen_through([Part(p.item) for p in beside], {n for p in every if p not in beside for n in (q.net for q in p.pads) if n})
            api.remove_items([p.item for p in beside])
            every = [p for p in every if p not in beside]
            notes.append(f'left out of account, as they lie beside the board and stay there: {some(sorted((p.ref for p in beside), key=natural))}')
            if by:
                notes.append(f'but lines go on through {some(sorted(by, key=natural))} of these: what lies behind them draws too. The proof does not lay those lines')

    # What is laid to these parts has to go: it leads to where they were
    moving = [p for p in every if p.item.id.value in ids]
    footprints = api.get_footprints()
    poured = set(planes_of(api, outline_area(api, footprints)))  # joined by a via wherever a part lies
    nets = {q.net for p in moving for q in p.pads if q.net}
    box, joined = box_of(a.area) if a.area else None, ()
    parts = listed(api)
    known = *roles_on(api, parts, near, a.anew, a.at), parts  # of all parts: which one serves which pin
    pins = {parts[i].id: pad_at(parts, *pin) for i, role in known[1].items() if parts[i].id in ids and (pin := role.pin or role.asked)}
    # Who may not get to its pin, as --area says, is not to push others about for it
    beyond = []
    for i, role in known[1].items():
        if box and role.within and role.pin and parts[i].id in ids and parts[role.pin[0]].id not in ids:
            x, y = pad_at(parts, *role.pin)
            if math.dist((x, y), (min(max(x, box[0]), box[2]), min(max(y, box[1]), box[3]))) > role.within:
                role.within = 0
                beyond.append(f'{parts[i].ref} ({parts[role.pin[0]].ref}.{parts[role.pin[0]].pads[role.pin[1]].number})')
    if beyond:
        notes.append(f'THEIR PIN LIES OUTSIDE --area, so they cannot come near it: {some(beyond)}. Place these apart, without --area or with one round that pin')
    if box:  # by places 0.5 mm apart, on each side
        for side in (0, 1):
            ours_ = [p for p in parts if p.id in ids and p.side == side]
            taken = lambda p: p.yards.get(side) or [p.body] * bool(p.body)
            there_ = [(around(line), sides(line)) for p in parts if p.id not in ids and p.side == side for line in (in_board(p.item, q) for q in taken(p))]
            spots = [(box[0] + 0.5 * i + 0.25, box[1] + 0.5 * j + 0.25) for i in range(int(2 * (box[2] - box[0]))) for j in range(int(2 * (box[3] - box[1])))]
            free_ = sum(not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] and inside(line, (x, y)) for b, line in there_) for x, y in spots) / 4
            asked_ = sum(size(q) for p in ours_ for q in taken(p))
            if ours_ and asked_ > PACKED * free_:
                notes.append(f'THE --area IS {"TOO SMALL" if asked_ > 0.9 * free_ else "ALL BUT FULL"} on the {("front", "back")[side]}: these parts take {asked_:.0f} mm2, {free_:.0f} are free, and tracks need room too. Fewer parts or a larger one, else some lie on others or far from their pins')
    window = needed(edge, every, ids, nets, box, pins.values(), pins) if edge else None
    clear = [box_of(x, '--keep-free') for x in a.keep_free]
    lanes = dear_ground(api, parts, lambda p: p.id in ids, nets, window)
    near_by = lambda x, y: not window or window[0] < x < window[2] and window[1] < y < window[3]
    if edges := [words for *_, line, words in lanes if words.startswith('before') and any(near_by(*q) for q in line)]:
        notes.append('the ground was left to lines where parts had another place: ' + ', '.join(edges[:6]) + f' and {len(edges) - 6} more' * (len(edges) > 6))
    if window:
        joined = cut_out(api, every, window, ids, nets, poured)
        notes.append('looked at x {}..{}, y {}..{} only, all that these lines can need: what lies outside was not there for the search, the rule check and the proof'.format(*(round(window[k]) for k in (0, 2, 1, 3))))
        footprints = api.get_footprints()
    refill(api)
    there, base = copper(api), judged(board, True)
    ours = ids | {q.item.id.value for p in moving for q in p.pads}
    owner = {q.item.id.value: p.item.id.value for p in moving for q in p.pads}
    amiss = shorts(base, owner)
    may_go = free(api, nets)
    ground = lambda: placement(api, lambda p: p.id in ids, planes, loose, box or window, near, turns, a.anew, a.at, through, joined, known, clear, lanes, amiss)
    # What begins from nothing needs the lines out of its way; what is mended keeps those that others use too
    wide, wide_text = set(), None
    if a.unroute and not a.anew:
        wide = taken_up(board, [Part(f) for f in footprints], ids, may_go, nets, poured, box, True)[0]
        refill(api)
        wide_text = ground()[0]
        api.create_items([there[i] for i in wide])
    removed, holding, fast = taken_up(board, [Part(f) for f in api.get_footprints()], ids, may_go, nets, poured, box, a.anew)
    if holding is not None:
        refill(api)
    by_net = lambda items: some([f'{n} {k}' for n, k in collections.Counter(there[i].net.name for i in items).most_common()])
    if removed and not a.unroute:
        raise Problem(f'nothing placed: {len(removed)} tracks and vias lead to these parts and to nothing else: {by_net(removed)}. With --unroute the plan takes them up; '
                      'what is locked or in a group stays')
    if small := sorted({z.net.name for z in api.get_zones() if z.proto.type == bt.ZT_COPPER and z.net and z.net.name in nets - poured}, key=natural):
        notes.append(f'zones of {some(small)} were drawn for the parts as they lay: look whether they still fit')
    if holding:
        notes.append(f'tracks and vias of {some(holding)} at these parts stay: without them a zone or another part would come off')
    if fast:
        notes.append(f'{len(fast)} tracks and vias that lead to these parts are locked or in a group: they stay, and may lead nowhere')
    text, parts, told = ground()
    # On a board that somebody placed only what was asked for is brought to its pin at any price
    asked = {i for i, role in told.items() if parts[i].ref in near or role.of in a.at}
    must = {i for i, p in enumerate(parts) if p.id in ids and p.body for x0, y0, x1, y1 in clear if covers(in_board(p.item, p.body), [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])}  # lie in a strip that is to be free
    eased = text if a.anew else ''.join(line if not line.startswith('term ') or int(line.split()[2]) in asked else line.rpartition(' ')[0] + ' 0\n' for line in text.splitlines(True))
    for name, words in (('board', eased), ('bare', wide_text or text)):
        with open(f'{d}/{name}', 'w') as f:
            f.write(words)
    was = {i: (p.x, p.y, p.angle) for i, p in enumerate(parts) if p.id in ids}
    amiss = {p: left for p, ms in amiss.items() if (left := [m for m in ms if not removed & {i.value for i in m.items}])}  # what the plan takes up shorts nothing
    unwell = {i for i in was if parts[i].id in amiss}
    if bare := collections.Counter(p.drawn for p in parts if p.side not in p.yards and p.pads):
        notes.append(f'{sum(bare.values())} of {len(parts)} parts have no courtyard, so KiCad\'s check is blind to what lies on them. Their room was taken from their ' + ', '.join(f'{k} ({n})' for k, n in bare.most_common()))
    outline = board.outline()
    if not outline:
        raise Problem('the board has no outline')
    outside = [p.ref for i, p in enumerate(parts) if i in was and not on_board(p, outline)]

    threads = a.threads or max(1, len(os.sched_getaffinity(0)) // 2)
    seen = box or window
    w, h = (seen[2] - seen[0] + 16, seen[3] - seen[1] + 16) if seen else (outline[2] - outline[0], outline[3] - outline[1])
    layers = api.get_copper_layer_count() - len(planes)
    seeds = max(2, min(threads, 8, int(MEMORY / (30 * w * h / 0.15 ** 2 * layers))))
    old_ = run(d, 1, 1, 0, ['moves=0'])[0][2]
    mends = 0 if a.anew or outside else max(1, seeds // 3)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:  # some mend what lies there, some begin from nothing
        both = [pool.submit(run, d, n, max(1, min(threads, seeds) * n // seeds), a.seconds, [f'keep={keep}'], name)
                for n, keep, name in ((mends, 1, 'board'), (seeds - mends, 0, 'bare')) if n]
        tries = sorted((t for x in both for t in x.result()), key=lambda t: float(t[2]['cost']))
    idle_ = lambda places: not any(shifted(was[i], to) for i, to in places.items())
    tries = few(list({(t[2]['kept'], *((i, *(round(v, 3) for v in to[:3])) for i, to in sorted(t[1].items()))): t for t in tries[::-1]}.values())[::-1])
    tries.sort(key=lambda t: t[2]['kept'] == '1' and idle_(t[1]))  # one that found nothing better than what is there comes last: it is routed with that

    for _, places, _ in tries:  # the point that stays, stays to the nanometre
        for i, (x, y, angle, *more) in places.items():
            if parts[i].id in turns:
                places[i] = (*pinned(parts[i], turns[parts[i].id][0], angle), angle, *more)

    def stand(places, bare=a.anew):
        return set_up(board, parts, was, places, there, wide or removed if bare else removed, nets, poured, bare, base)

    # Where copper joins a part and its pin, its length counts, not the straight line. Also for those that --fix keeps
    fixed = [i for i, p in enumerate(parts) if any(fnmatch.fnmatchcase(p.ref, x) for x in a.fix)]
    pins = {i: pin for i in {*was, *fixed} if i in told and (pin := told[i].pin or told[i].asked) and pin[0] != i}
    joining, ways = {parts[j].nets[m] for j, m in pins.values()} - {n for n in nets if GROUND.search(n)}, []
    # The router's word on each, and the rule check's. What counts is all the copper of these nets in the end, old and new
    costs = {x: (DEAR, '-') for x in dear}
    texts, fresh, solder, gone, laid = [], [], [], [], []
    step = 0.1
    options = [f'seconds={a.routing}', f'tidy={max(2, a.routing // 4)}', f'via={VIA}']

    def judge(places_):
        """Routes these, side by side: a line in each of the lists above"""
        n, coppers = len(texts), []
        for places, bare in places_:
            g, wrong, paste = (set(), [], []) if places is was and not texts and holding is None else stand(places, bare)  # so it stands already
            gone.append(g)
            solder.append(paste)
            fresh.append([m for m in wrong if m.error_type not in SILK])
            texts.append(snapshot(api, step, planes, nets, costs, window=window))
            coppers.append(copper_of(api, parts, joining))
        with concurrent.futures.ThreadPoolExecutor(len(places_)) as pool:
            each = max(1, threads // len(places_))
            for k, result in enumerate(pool.map(lambda k: router(d, k, texts[k][0], options, each, 2), range(n, len(texts))), n):
                ways.append(reached(coppers[k - n], result, texts[k][1], pins, parts))
                all_ = collections.defaultdict(lambda: [0, 0, 0], {texts[k][1][n]: v for n, v in weighed(result).items()})
                for i, x in there.items():
                    if x.net.name in nets and i not in gone[k]:
                        if isinstance(x, Via):
                            all_[x.net.name][2] += 1
                        else:
                            all_[x.net.name][1] += x.length() / MM
                laid.append((*map(sum, zip([0, 0, 0], *all_.values())), all_))
    def as_it_was():
        for x in (texts, fresh, solder, gone, laid, ways):
            x.append(x[0])
    if unwell and unwell == set(was) and not outside and all(t[2]['lying'] != '0' for t in tries):  # no better place for any
        tries = [(None, {i: (*was[i], '-', *x[4:]) for i, x in tries[0][1].items()}, {**tries[0][2], 'kept': '1', 'crossings': old_['crossings']})]
    before, still = 0 if outside else 1, not outside and tries[-1][2]['kept'] == '1' and idle_(tries[-1][1])
    others = tries[:-1] if still else tries
    if still and not others:
        judge([(was, False)])
    elif still and not unwell and not any(t[2]['kept'] == '1' for t in others):
        judge([(was, False)])
        if not laid[0][0] and not solder[0] and all(float(t[2]['cost']) > MUCH * float(old_['cost']) for t in others):
            tries, others = tries[-1:], []  # places from nothing would count only if lines stayed open
        if others:
            judge([(t[1], True) for t in others])
    else:
        judge([(was, False)] * before + [(t[1], t[2]['kept'] == '0') for t in others])
    if still:
        as_it_was()
    first = laid[0] if before else None
    # What the router can't know: lines that go on through parts not there yet, and what lies too far from its pin
    unseen = lambda places, ways: sum(tree(parts, group, places) for group in through) + LONG * sum(x[3] for x in far_along(parts, places, places, told, ways)) + (0 if first and not a.anew else STEEP * sum(over for i, _, over in too_far(parts, places, told) if places[i][3] in ('-', 'single')))
    rank = lambda k: (tries[k][2]['lying'] != '0', bool(solder[k + before]) or any(ours & {i.value for i in m.items} for m in fresh[k + before]), laid[k + before][0],
                      bool(first) and not a.anew and tries[k][2]['kept'] == '0',  # what lies on the board was meant so: all anew only for fewer open lines, or if asked
                      (laid[k + before][1] + VIA * laid[k + before][2] + unseen(tries[k][1], ways[k + before])) * (1 + KIND * (float(tries[k][2]['kinds']) - 1)))
    # The router has the last word: after mending, those go back to where they were whose nets it lays worse than before
    worth = lambda v: 1000 * v[0] + v[1] + VIA * v[2]
    k = min((k for k in range(len(tries)) if tries[k][2]['kept'] == '1'), key=rank, default=None)
    idle = set()  # tries with moves that are good for nothing, where one without these leaves no more lines open
    for _ in range(ROUNDS if first and k is not None else 0):
        to = tries[k][1]
        on = collections.Counter(n for i in to if shifted(was[i], to[i]) for n in set(parts[i].nets))  # what a net gains or loses is shared by those that move on it
        gain = {n: (worth(first[3][n]) - worth(laid[k + 1][3][n])) / max(1, on[n]) for n in nets - poured}

        def better(i, to):
            """What the move of part i was good for, in mm of track: its lines, and how much nearer it is to its pin"""
            if i in told and told[i].what in ('bulk', 'far from'):
                return 0  # nothing says that it is better off elsewhere: somebody may know why it lies there
            sum_ = sum(gain.get(n, 0) for n in set(parts[i].nets))
            if i in told and told[i].pin and (net := parts[told[i].pin[0]].nets[told[i].pin[1]]) in parts[i].nets:
                own = parts[i].nets.index(net)
                far = [math.dist(pad_at(parts, i, own, x), pad_at(parts, *told[i].pin, x)) for x in (None, to)]
                if far[1] > far[0] + HAIR:
                    return 0  # farther from its pin: whatever the lines save, nobody wants that
                sum_ += 2 * (far[0] - far[1])
            return sum_
        lying = set(tries[k][2]['lying'].split()[1:])
        well = must | {i for i in unwell if parts[i].ref.replace(' ', '_') not in lying}
        good = {i: better(i, to) for i in to if shifted(was[i], to[i]) and i not in asked | well}  # what was asked for has nothing to prove, nor what lay on copper of others
        sorry = {i for i in good if good[i] < EARNS or not shifted(was[i], to[i], HAIR) or parts[i].ref.replace(' ', '_') in lying}
        if not sorry and (laid[k + 1][0], laid[k + 1][1] + VIA * laid[k + 1][2]) > (first[0], (1 + SAME) * (first[1] + VIA * first[2])):  # each good for itself, but not together
            sorry = set(sorted(good, key=good.get)[:(len(good) + 1) // 2])
        ties = tied(parts, was, to)
        together = {i: bound(ties, {i}) for i in sorry}  # one that makes room for others is worth what they gain
        sorry = {i for i in sorry if parts[i].ref.replace(' ', '_') in lying or len(together[i]) < 2 or sum(good.get(j, EARNS) for j in together[i]) < EARNS * len(together[i])}
        sorry = {i for i in sorry if not together[i] & well}
        gone_back = bound(ties, sorry)
        if not gone_back:
            break
        back = {i: (*was[i], '-', *x[4:]) if i in gone_back else x for i, x in to.items()}
        if idle_(back):
            tries.append((None, back, {**tries[k][2], 'crossings': old_['crossings'], 'lying': '0'}))
            from_, k = k, len(tries) - 1
            as_it_was()
            if rank(k)[:3] <= rank(from_)[:3]:
                idle.add(from_)
            continue
        with open(f'{d}/board', 'w') as f:  # for its figures
            f.writelines(' '.join([*w[:4], *map(str, back[int(w[1])][:3]), *w[7:]]) + '\n' if (w := line.split())[0] == 'part' and int(w[1]) in back else line for line in eased.splitlines(True))
        lying = [x for x in tries[k][2]['lying'].split()[1:] if x in {parts[i].ref.replace(' ', '_') for i, to in back.items() if shifted(was[i], to)}]
        tries.append((None, back, {**tries[k][2], 'crossings': run(d, 1, 1, 0, ['moves=0'])[0][2]['crossings'], 'lying': ' '.join([str(len(lying)), *lying])}))
        from_, k = k, len(tries) - 1
        judge([(back, False)])
        if rank(k)[:3] <= rank(from_)[:3]:
            idle.add(from_)
    with open(f'{d}/tries', 'w') as f:  # to look into
        f.writelines(f'{"was  " if k < before else "mends" if tries[k - before][2]["kept"] == "1" else "anew "} open, mm, vias {laid[k][:3]}, new errors {dict(collections.Counter(board_rules_pb2.DrcErrorType.Name(m.error_type)[6:] for m in fresh[k]))}, '
                     + f'too far along the copper {sum(x[3] for x in far_along(parts, was, tries[k - before][1] if k >= before else None, told, ways[k])):.0f} mm, '
                     + (f'{sum(shifted(was[i], to) for i, to in tries[k - before][1].items())} moved, lying {tries[k - before][2]["lying"]}' if k >= before else '') + '\n' for k in range(len(laid)))
    best = min((k for k in range(len(tries)) if k not in idle), key=rank)
    _, places, figures = tries[best]
    best += before
    moved_ = {i for i, to in places.items() if shifted(was[i], to)}
    ids = {parts[i].id for i in moved_}
    if moved_:
        stand(was)
        drawn(c, [], [], (), f'{d}/before', marked([Part(f) for f in api.get_footprints()], ids))
        removed, _, runs = stand(places, figures['kept'] == '0')
        letters, crowded = lettered(board, ids)
        refill(api)
        after = judged(board, True)
        wrong = fresh_errors(after, base, ours)
        api.save()
        result = f'{d}/result{best}'
        proof = lay(api, result, texts[best][1], 'Tracks as a proof')
        open_ = ratsnest(api)
        footprints = [Part(f) for f in api.get_footprints()]
        drawn(c, proof, open_, nets, f'{d}/after', marked(footprints, ids))
        for i in moved_:  # with the pins they belong to, and the chips if these are no larger than a hand's breadth on the screen
            for j, k in ([told[i].pin or told[i].asked] if i in told and (told[i].pin or told[i].asked) else nearest(parts, i, places)):
                x, y = pad_at(parts, j, k, places)
                chip = on_board(next(p for p in footprints if p.id == parts[j].id), board.outline())
                boxes += [((x, y, x, y), parts[i].id)] + [(chip, parts[i].id)] * bool(chip and max(chip[2] - chip[0], chip[3] - chip[1]) < WIDEST)
        area, scale, beside = side_by_side([f'{d}/before.pdf', f'{d}/after.pdf'], widened(([b for b, i in boxes if i in ids] or [b for b, _ in boxes]) + [b for p in footprints if p.id in ids and (b := on_board(p, board.outline()))], ROUND), 1600, f'{d}/plan.png')
        drawing = 'as it is {}, the plan {}, both x {:.2f}..{:.2f}, y {:.2f}..{:.2f} mm, {:.1f} pixels per mm. The parts that move are green, on the back violet, the others grey. New: '.format(
            *(('left', 'right') if beside else ('above', 'below')), area[0], area[2], area[1], area[3], scale) + what_is_new(api, proof, any(e.net.name in nets for e in open_))
    else:  # nothing to show or to lay
        removed, runs, letters, crowded, wrong, after, drawing, footprints = set(), solder[best], {}, [], [], base, None, parts
    left = {n: v[0] for n, v in laid[best][3].items() if v[0]}

    # In words
    all_, turned = len(places) - len(turns), sum(parts[i].id in turns for i in moved_)
    lines = [f'{len(moved_) - turned} parts placed{f", {turned} turned where they are" if turns else ""}{f", {all_ + turned - len(moved_)} best left where they are" if all_ + turned > len(moved_) else ""}, the best of {seeds} tries, {len(tries)} of them routed' + (', by mending the places as they were' if figures['kept'] == '1' else '')]
    say = lambda r: f'{r[0]} open, {r[1]:.0f} mm, {r[2]} vias'
    if first:
        cost, now = (x[1] + VIA * x[2] for x in (laid[best], first))
        if not moved_ and not unwell:
            lines[0] = f'NOTHING TO GAIN: all parts are best where they are. {lines[0]}'
        elif unwell:
            pass  # that they lie on copper of others is no measure
        elif laid[best][0] > first[0] or laid[best][0] == first[0] and cost > (1 + SAME) * now:
            lines[0] = f'AS IT LIES IS BETTER by what the router says. {lines[0]}'
        elif laid[best][0] == first[0] and cost > (1 - SAME) * now:
            lines[0] = f'FOR THE ROUTER IT IS AS GOOD AS IT LIES. {lines[0]}'
    lines.append(f'routed as a proof, all copper of {len(nets)} nets: {say(laid[best])}' + (f'; as the parts lie now: {say(first)}' if first else f'; not compared with how they lie now, as {some(outside, 12)} lies beside the board'))
    if figures['kept'] == '1':
        sum_ = lambda k: (laid[k][0], laid[k][1] + VIA * laid[k][2])
        other = min((k + before for k, t in enumerate(tries) if t[2]['kept'] == '0' and t[2]['lying'] == '0' and not solder[k + before] and not any(ours & {i.value for i in m.items} for m in fresh[k + before])), key=sum_, default=None)
        if other is not None and sum_(other)[0] <= laid[best][0] and sum_(other)[1] < (1 - SAME) * sum_(best)[1]:
            lines.append(f'placed from nothing, all parts elsewhere, it came to {say(laid[other])}: `--anew` plans that')
    if left:
        lines.append(f'LINES STAY OPEN: {some([f"{n} ({k})" if k > 1 else n for n, k in sorted(left.items(), key=lambda x: natural(x[0]))])}. More time (--seconds, --routing), more room, or a layer more')
    round_, now_ = (loops(parts, places, x) for x in (places, None))
    if round_:
        say_ = lambda x: f'on average {sum(x.values()) / len(x):.1f} mm, the longest {max(x.values()):.1f} ({parts[max(x, key=x.get)].ref})'
        lines.append(f'loops of the {len(round_)} small capacitors to ground, in straight lines: {say_(round_)}' + ('' if outside else f'; as they lie now: {say_(now_)}'))
    lines.append(f'straight lines that cross: {figures["crossings"]}' + ('' if outside else f', now {old_["crossings"]}'))
    silk = [m for m in wrong if m.error_type in SILK]
    if len(wrong) > len(silk):
        lines += ['DRC, ERRORS THAT WERE NOT THERE BEFORE:', *('  ' + x for x in violations(board, [m for m in wrong if m not in silk], True)[0])]
    elif not runs:
        lines.append('DRC: no new error by the places of the parts')
    if runs:
        lines += [f'SOLDER WOULD RUN INTO VIAS that stay, which KiCad does not check ({PASTE} mm at least): move the via or the part', *('  ' + x for x in runs)]
    room = bodies(footprints)
    for _, on_sides, own, (a_, b_, c_, d_), words in lanes:
        band = [tuple((3 * x + y) / 4 for x, y in zip(p, q)) for p, q in ((a_, d_), (b_, c_), (c_, b_), (d_, a_))]  # half as wide: a corner beside the tracks is no matter
        way = [p.ref for i, p in enumerate(footprints) if p.id in ids and on_sides >> p.side & 1 and not set(own) & set(p.nets) and (q := [room[i]] if i in room else p.yards.get(p.side)) and any(covers(in_board(p.item, y), band) for y in q)]
        if way and words.startswith('on the way'):
            lines.append(f'IN THE WAY OF A PAIR that is not laid yet: {some(sorted(way, key=natural))}, {words}')
    if crowded:
        lines.append(f'no free place beside the part for the text of {some(sorted(set(crowded), key=natural))}: move or hide it')
    if silk:
        worse = sum(m.severity == RuleSeverity.RS_ERROR for m in silk)
        lines.append(f'silkscreen only: {len(silk)} new places where texts and outlines lie on each other or on pads ({worse} errors, {len(silk) - worse} warnings)')
        known = lambda x: getattr(getattr(x, 'id', None), 'value', None)  # that of a field is a number
        of = {known(x): p.ref for p in board.parts() for x in (p.item, *p.item.definition.items, p.item.reference_field.text, p.item.value_field.text)}
        pairs = collections.Counter(' and '.join(sorted({of.get(i.value, 'a drawing') for i in m.items}, key=natural)) for m in silk)
        lines.append('  ' + some([f'{x} ({n}),' for x, n in pairs.most_common()], 12).rstrip(','))
    if figures['lying'] != '0':
        names = set(figures['lying'].split()[1:])
        same = {n for n in names if n not in {parts[i].ref.replace(' ', '_') for i in moved_}}
        lines += [f'NO FREE PLACE FOUND: {some(sorted(names - same, key=natural))}'] * bool(names - same)
        lines += [f'stay as they are, though they lie on something or too near to it: {some(sorted(same, key=natural))}'] * bool(same)
    if removed:
        ends = [(p.x / MM, p.y / MM) for i in removed for p in ((there[i].position,) if isinstance(there[i], Via) else (there[i].start, there[i].end))]
        (x0, y0), (x1, y1) = (map(f, zip(*ends)) for f in (min, max))
        lines.append(f'takes up {len(removed)} tracks and vias, in x {x0:.0f}..{x1:.0f}, y {y0:.0f}..{y1:.0f}: {by_net(removed)}')
    now_far = too_far(parts, places, told, ways[best])
    seen_ = collections.Counter(places[i][3] for i, *_ in now_far)
    by_copper = lambda i: f' in a straight line, {ways[best][i].mm:.1f} along the copper' if i in ways[best] else ' in a straight line, no copper joins them'
    for i, far, _ in (x for x in now_far if x[0] in moved_):
        unit = places[i][3]
        if unit not in ('-', 'single'):  # one line for all copies
            if seen_.pop(unit, 0):
                lines.append(f'the unit has {parts[i].ref} {far:.1f} mm from its pin, farther than the {told[i].within:g} it should be, and so its copies')
            continue
        lines.append(f'FAR FROM ITS PIN, no room nearer was found: {parts[i].ref}, {told[i]}, {far:.1f} mm{by_copper(i)}; it should be within {told[i].within:g}. '
                     + (f'Round that pin lie {some(in_the_way(parts, i, places, told), 8)}' if in_the_way(parts, i, places, told) else 'No part lies at that pin: other lines drew it away'))
    long_ = [x for x in far_along(parts, {*pins}, places, told, ways[best]) if x[0] not in {i for i, *_ in now_far}]
    say_far = lambda xs: '; '.join(f'{parts[i].ref}, {told[i]}, {far:.1f} mm straight, {mm:.1f} along it' for i, far, mm, _ in xs[:8]) + f' and {len(xs) - 8} more' * (len(xs) > 8)
    if xs := [x for x in long_ if x[0] in moved_]:
        lines.append(f'FAR ALONG THE COPPER of the proof, though near in a straight line: {say_far(xs)}. Lay these first, by the short way')
    if xs := [x for x in long_ if x[0] not in moved_]:
        lines.append(f'FAR ALONG THE COPPER, and they stay where they are: {say_far(xs)}. What a pin draws at once has to come that way')
    why = {i: moved_told(parts, i, was, places, told, first and first[3], laid[best][3], nets - poured, ways[0] if first else {}, ways[best]) for i in moved_ if parts[i].id not in turns}
    lines += each_moved(parts, places, why)
    lines[1:1] = [n for n in notes if '--area' in n.partition(':')[0]]  # they explain what follows
    lines += [n for n in notes if n not in lines] + angles(parts, places, turns) + units(parts, places) + roles_told(parts, {i: p for i, p in places.items() if parts[i].id not in turns and i not in why}, told, ways[best])
    ref_ = {p.id: p.ref for p in parts}
    if amiss:
        on = {i: f'{"via" if isinstance(x, Via) else "track"} {x.net.name}' for i, x in there.items()} | {q.item.id.value: f'pad {q}' for p in every for q in p.pads}
        ended = shorts(after, owner)
        for i in sorted(unwell, key=lambda i: natural(parts[i].ref), reverse=True):
            p = parts[i].id
            what = some([f'{x},' for x in sorted({on.get(x.value, 'a drawing or hole') for m in amiss[p] for x in m.items if owner.get(x.value) != p}, key=natural)], 6).rstrip(',')
            lines.insert(0, f'{parts[i].ref} LIES ON COPPER OF OTHERS NOW OR TOO NEAR TO IT, {len(amiss[p])} error{"s" * (len(amiss[p]) > 1)} in the rule check: {what}. '
                         + ('The plan ends that' if p not in ended else f'NO FREE PLACE FOUND for it: `pcb.room_for({parts[i].ref!r}, near=...)` looks farther, or take those tracks up'))
    if labels := sorted((ref_[i] for i in letters if i not in ids), key=natural):
        lines.append(f'the texts of {some(labels)} go aside, as a part comes to lie there')
    heads = belonging(parts, moved_, places, told)
    keep = [dict(id=parts[i].id, ref=parts[i].ref, group=heads.get(i, ''), side=parts[i].side, was=was[i], to=places[i][:3], texts=letters.get(parts[i].id, {}), why=why.get(i, '')) for i in sorted(moved_)]
    return lines, dict(picture=drawing, asked=sorted((parts[i].ref for i in places), key=natural), parts=keep, removed=sorted(removed), open=laid[best][0], wrong=[wrong_in(after)], solder=runs, bare=figures['kept'] == '0', labels=[dict(id=i, ref=ref_[i], texts=x) for i, x in letters.items() if i not in ids])


def belonging(parts, among, places, told):
    """{part: the reference of what it belongs to}, a chip mostly: by its role, on from there (a crystal's capacitor to the chip of the crystal); without
    one the nearest chip that it shares a line with. A chip belongs to itself; what belongs to nothing is not in it"""
    ref, out = {p.ref: i for i, p in enumerate(parts)}, {}
    chips = [j for j, p in enumerate(parts) if is_chip(p)]
    near = lambda i, j: math.dist(*(places[k][:2] if k in places else (parts[k].x, parts[k].y) for k in (i, j)))
    for i in among:
        j, passed = i, set()
        while not is_chip(parts[j]) and j not in passed and j in told and (k := told[j].pin[0] if told[j].pin else ref.get(told[j].of)) is not None:
            passed.add(j)
            j = k
        if j == i and not is_chip(parts[i]):
            lines = {n for n in parts[i].nets if n and not GROUND.search(n) and not SUPPLY.match(n)}
            j = min((c for c in chips if lines.intersection(parts[c].nets)), key=lambda c: near(i, c), default=i)
        if j != i or is_chip(parts[i]):
            out[i] = parts[j].ref
    for i in among:  # such as a lamp, to which its resistor belongs
        if i not in out and parts[i].ref in out.values():
            out[i] = parts[i].ref
    return out


def nearest(parts, i, places):
    """[(part, pad)]: for each line of a part without a role, but those of large nets, the pad of another part it leads to"""
    out = []
    for k, net in enumerate(parts[i].nets):
        others = [(j, m) for j, p in enumerate(parts) if j != i for m, n in enumerate(p.nets) if n == net] if net else []
        if 0 < len(others) < 8:
            out.append(min(others, key=lambda x: math.dist(pad_at(parts, i, k, places), pad_at(parts, *x, places))))
    return out


def moved_told(parts, i, was, places, told, before, after, nets, now, then):
    """What a part's move does, in half a line: how far it is from its pin, before and after, or how its lines change. now, then: of `reached`, before and after"""
    p, role = parts[i], told.get(i)
    lay_ = was[i] if before else None  # it lay on the board
    if role and (at := role.pin or role.asked) and (net := parts[at[0]].nets[at[1]]) in p.nets:
        far = [say_way(parts, i, at, x, ways) for x, ways in ([(None, now)] if lay_ else []) + [(places, then)]]
        return f'{role.text if role.pin else f"near {parts[at[0]].ref}.{parts[at[0]].pads[at[1]].number}"}: ' + ' -> '.join(far) + ' mm'
    lines = [n for n in dict.fromkeys(p.nets) if n in nets]
    what = role.text if role else f'by its lines {some([short(n) for n in lines])}'
    if lay_ and lines:
        a, b = ([sum(x[n][k] for n in lines) for k in (1, 2)] for x in (before, after))
        return f'{what}: its nets {a[0]:.0f} -> {b[0]:.0f} mm' + (f', {a[1]} -> {b[1]} vias' if a[1] != b[1] else '')
    return what


def each_moved(parts, places, why):
    """A line for each part that moves; of those that lie the same in units one for all"""
    out, together = [], collections.defaultdict(list)
    for i in sorted(why, key=lambda i: natural(parts[i].ref)):
        unit = places[i][3]
        together[unit if len(why) > FULL and unit not in ('-', 'single') else i].append(i)
    for all_ in together.values():
        out.append(f'  {parts[all_[0]].ref}: {why[all_[0]]}' + (f'; {len(all_) - 1} more lie the same way: {some([parts[i].ref for i in all_[1:]], 6)}' if len(all_) > 1 else ''))
    if len(out) > 3 * FULL:
        out = [*out[:3 * FULL], f'  and {len(out) - 3 * FULL} more: `--show N` has them all']
    return ['what moves (mm from pad to pin' + ', before -> after' * any('->' in x for x in out) + f'; {BRACKETS}' * any('[' in x for x in out) + '):', *out] if out else []


def seen_through(beside, there):
    """([{nets}], [references]): nets that are one line but for parts with two pads, resistors in series say, that still lie beside the board. there: the nets of
    the parts on it. A supply or ground is no line"""
    groups, by = [], []
    for p in beside:
        two = {n for n in p.nets if n}
        if len(p.pads) == 2 and len(two) == 2 and not any(GROUND.search(n) or SUPPLY.match(n) for n in two):
            joined = [g for g in groups if g & two]
            groups = [g for g in groups if not g & two] + [two.union(*joined)]
            by.append((p.ref, two))
    groups = [g & there for g in groups if len(g & there) > 1]
    return groups, [ref for ref, two in by if any(g & two for g in groups)]


def tree(parts, nets, places):
    """mm of the shortest straight lines that join all pads of these nets"""
    left = [pad_at(parts, i, k, places) for i, p in enumerate(parts) for k, n in enumerate(p.nets) if n in nets]
    if len(left) < 2:
        return 0
    far, sum_ = {i: math.dist(left[0], left[i]) for i in range(1, len(left))}, 0
    while far:
        i = min(far, key=far.get)
        sum_ += far.pop(i)
        for j in far:
            far[j] = min(far[j], math.dist(left[i], left[j]))
    return sum_


def reached(nets, lines, names, pins, parts):
    """{part: along.Way from its pin} where copper joins them. nets: of `copper_of`; lines: a router's result, which is laid too, its nets by `names`"""
    every = lambda n: set(nets[n].depths)
    for w in lines:
        if w[0] in ('track', 'via') and (n := names[int(w[1])]) in nets:
            if w[0] == 'track':
                x = list(map(float, w[4:8]))
                nets[n].track(bt.BoardLayer.Value(f'BL_{w[2]}_Cu'), [(x[0], x[1]), (x[2], x[3])], float(w[3]))
            else:
                nets[n].via((float(w[4]), float(w[5])), float(w[2]), every(n))
    out, asked = {}, {}
    for i, (j, m) in pins.items():
        net = parts[j].nets[m]
        if (j, m) not in asked:
            asked[j, m] = nets[net].ways((j, m))
        if ways := [asked[j, m][i, k] for k, n in enumerate(parts[i].nets) if n == net and (i, k) in asked[j, m]]:
            out[i] = min(ways, key=lambda w: w.mm)
    return out


def straight(parts, i, pin, places):
    """mm from a part's pad to its pin"""
    net = parts[pin[0]].nets[pin[1]]
    return min((math.dist(pad_at(parts, i, k, places), pad_at(parts, *pin, places)) for k, n in enumerate(parts[i].nets) if n == net), default=0)


def say_way(parts, i, pin, places, ways):
    """mm from a part to its pin, straight and along the copper"""
    return f'{straight(parts, i, pin, places):.1f} [{f"{ways[i].mm:.1f}" if i in ways else "-"}]'


def counts(way, far):
    """Whether the way along the copper says how near a part is. By a plane only up to ACROSS mm: beyond, it is no longer next to nothing"""
    return bool(way) and not (way.areas and far > ACROSS)


def far_along(parts, among, places, told, ways):
    """[(part, mm straight, mm along the copper, mm more than BENDS times what is allowed straight)] of those that are too far from their pins that way"""
    out = []
    for i in among:
        if i in ways and told[i].within and told[i].pin and counts(ways[i], far := straight(parts, i, told[i].pin, places)) and ways[i].mm > BENDS * told[i].within:
            out.append((i, far, ways[i].mm, ways[i].mm - BENDS * told[i].within))
    return sorted(out, key=lambda x: -x[2])


def too_far(parts, places, told, ways=None):
    """[(part, mm from its pin, mm more than it should be)] of those that have to be near one, in a straight line. ways: those that are near along the copper are left out"""
    out = []
    for i in places:
        if i in told and told[i].within and told[i].pin:
            far = straight(parts, i, told[i].pin, places)
            if far > told[i].within + 0.3 and not (ways and counts(ways.get(i), far) and ways[i].mm <= BENDS * told[i].within):
                out.append((i, far, far - told[i].within))
    return sorted(out, key=lambda x: -x[2])


def in_the_way(parts, i, places, told):
    """References of what lies round the pin of part i, nearer than it should be"""
    j, m = told[i].pin
    x, y = pad_at(parts, j, m, places)
    out = []
    for k, p in enumerate(parts):
        if k not in (i, j) and p.side == parts[i].side and p.body:
            at = places[k][:3] if k in places else (p.x, p.y, p.angle)
            c, s = math.cos(math.radians(at[2])), math.sin(math.radians(at[2]))
            body = [(at[0] + u * c + v * s, at[1] - u * s + v * c) for u, v in p.body]
            if min(from_segment((x, y), a, b) for a, b in zip(body, body[1:] + body[:1])) < told[i].within or covers([(x, y), (x + 0.02, y), (x, y + 0.02)], body):
                out.append(p.ref)
    return sorted(out, key=natural)


def shifted(was, to, by=1e-3):
    return math.dist(was[:2], to[:2]) > by or abs(math.remainder(was[2] - to[2], 360)) > 1e-2


def marked(parts, ids):
    """[(outline on the board, reference, whether it moves, whether it is on the back)] for a drawing"""
    return [(in_board(p.item, p.body), p.ref, p.id in ids, p.side) for p in sorted(parts, key=lambda p: p.id in ids) if p.body and p.pads and p.ref]


def on_board(p, edge):
    """The box of a part, None if it lies beside the board"""
    (x0, y0), (x1, y1) = (tuple(map(f, zip(*(in_board(p.item, p.body) if p.body else [(p.x, p.y)])))) for f in (min, max))
    return (x0, y0, x1, y1) if edge and x0 < edge[2] and x1 > edge[0] and y0 < edge[3] and y1 > edge[1] else None


def hangs_over(p, edge):
    """Whether all of its pads are on the board and its body is not, by more than a mm"""
    out = lambda points, by: any(x < edge[0] - by or x > edge[2] + by or y < edge[1] - by or y > edge[3] + by for x, y in in_board(p.item, points))
    return bool(p.pads and p.body) and out(p.body, 1) and not out([c for q in p.pads for x in q.padstack.layers[:1] for c in corners(q, x)], 0)


def near_of(text):
    ref, equals, pad = text.partition('=')
    if not equals or not ref or not pad:
        raise Problem(f'--near: write PART=PAD, as C5=U3.7, not {text!r}')
    return ref, pad


def pinned(p, point, angle):
    """Where a part's origin lies when it is turned to `angle` about a point of its frame"""
    if point == (0, 0):
        return p.x, p.y
    out = [p.x, p.y]
    for sign, a in ((1, math.radians(p.angle)), (-1, math.radians(angle))):
        out[0] += sign * (point[0] * math.cos(a) + point[1] * math.sin(a))
        out[1] += sign * (point[1] * math.cos(a) - point[0] * math.sin(a))
    return tuple(out)


def angles(parts, places, turns):
    """Lines on the angles that were chosen for those that only turn"""
    by = collections.defaultdict(list)
    for i, (_, _, angle, *_) in places.items():
        if parts[i].id in turns:
            by[parts[i].name.rpartition(':')[2], turns[parts[i].id][2], round(angle, 2) % 360].append(parts[i].ref)
    kinds = collections.defaultdict(list)
    for (name, point, angle), refs in sorted(by.items(), key=lambda x: -len(x[1])):
        kinds[name, point].append(f'{angle:g} degrees: {len(refs)} ({some(sorted(refs, key=natural), 12)})')
    return [f'turned about their {point}, {name}: ' + '; '.join(x) for (name, point), x in kinds.items()]


def units(parts, places):
    """Lines on what repeats"""
    slots, singles, chips = collections.defaultdict(list), [], collections.defaultdict(set)
    ref = lambda i: parts[i].ref
    for i, (*_, unit, head) in places.items():
        if unit == 'single':
            singles.append(i)
        elif unit != '-':
            slots[unit, head].append(i)
            chips[head].add(unit)
    kinds = collections.defaultdict(list)
    for chip, of in chips.items():
        kinds[frozenset(of)].append(chip)
    out = []
    for of, heads in sorted(kinds.items(), key=lambda x: -len(x[1])):
        if len(heads) > 1:
            first, *more = sorted(map(ref, heads), key=natural)
            head = next(h for h in heads if ref(h) == first)
            with_it = sorted((ref(i) for u in of for i in slots[u, head]), key=natural)
            out.append(f'unit: {some(with_it)} round {first}, the same round {len(more)} more: {some(more)}')
    if singles:
        out.append(f'no room for the unit, so placed on their own: {some([f"{ref(i)} ({ref(places[i][4])})" for i in sorted(singles, key=lambda i: natural(ref(i)))])}')
    return out


def roles_told(parts, places, told, ways):
    """Half a line for each part: what it was taken for, and how far it is from its pin"""
    far = lambda i: f'{say_way(parts, i, told[i].pin, places, ways)} mm' if told[i].pin else ''
    out, together = [], collections.defaultdict(list)
    for i in sorted(places, key=lambda i: natural(parts[i].ref)):
        if i in told:
            line = f'{parts[i].ref}: {told[i]}' + f': {far(i)}' * bool(told[i].pin)
        else:
            line = f'{parts[i].ref}: no role found, by its lines and its sheet: {some([short(n) for n in dict.fromkeys(parts[i].nets) if n])}'
        if len(places) > FULL and places[i][3] not in ('-', 'single'):
            together[places[i][3].split('.')[0]].append(line)
        else:
            out.append(line)
    more = [f'{x[0]}, and {len(x) - 1} more alike' if len(x) > 1 else x[0] for x in together.values()]
    if len(out) > FULL:  # by what they are for, a line for each
        kinds = collections.defaultdict(list)
        for i in sorted(places, key=lambda i: natural(parts[i].ref)):
            role = told.get(i)
            if role and role.what == 'far from':
                more.append(f'{parts[i].ref}: {role}')
            elif places[i][3] in ('-', 'single'):
                kinds[f'{role.what} {role.of}'.strip() if role else 'no role found, by their lines and sheets'].append(parts[i].ref + (f' (pin {parts[role.pin[0]].pads[role.pin[1]].number}, {far(i)})' if role and role.pin else ''))
        out = [f'{k}: {some(v)}' for k, v in kinds.items()]
    return ["what the parts that stay were taken for (wrong? `--near C5=U3.7` says it" + f'; mm to that pin; {BRACKETS}' * any(told[i].pin for i in places if i in told) + '):', *('  ' + x for x in more + out)] if more or out else []


# ---- on the open board

def plan_of(s, number):
    """(the directory of plan `number`, what was kept of it)"""
    there = kept(s.project, ROOT)
    if not number.isdigit() or int(number) not in there:
        raise Problem(f'no plan {number}; there are: {some(map(str, sorted(there))) or "none"}')
    with open(f'{there[int(number)]}/plan.json') as f:
        return there[int(number)], json.load(f)


def apply(s, number, but=(), back=False, pause=None, view=False):
    """Puts plan `number` on the board of Session `s`, without the parts named by `but`, or with `back` takes it from there: all as one undo step or nothing.
    pause: group by group, each an undo step, so many seconds between; view: what the person sees follows. Of a plan that stopped on the way the rest.
    Returns whether all is done"""
    s.pcb.writable()
    watch = Watch(s.pcb) if pause is not None else None
    d, made = plan_of(s, number)
    reverse, again = f'{d}/back.json', f'\nMake the plan anew: {made["command"]}'
    done = []  # what takes back each step that was taken
    if os.path.exists(reverse):
        with open(reverse) as f:
            done = json.load(f)
        done = done if isinstance(done, list) else [done]
        if not back and not lies(s.pcb, [y for x in done for y in x['parts']], 'was', any):  # all taken back, or the board opened again without it
            done = []
    begun, fewer, alone = bool(done) and not back, False, []
    if back:
        if not done:
            raise Problem(f'nothing to take back: `kc place --apply {number}` was not the last that was done with this plan')
        done = [x for x in done if not lies(s.pcb, x['parts'], 'to')]  # but what the person took back
        if not done:
            raise Problem(f'nothing to take back: the parts of plan {number} are where they were before it')
        made, again = {**{k: [y for x in done for y in x[k]] for k in ('parts', 'labels', 'add', 'lying')}, 'removed': [], 'wrong': [[]], 'solder': []}, ''
    elif begun:
        made, undone, theirs, blocked = rest(s.pcb, made, done, pause is not None)
        done = [x for x in done if not lies(s.pcb, x['parts'], 'to')]
        undone, fewer = undone if pause is not None else [], bool(theirs or blocked or undone and pause is not None)
        alone = [f'undone, so left alone: {some(undone)}; `kc place --apply {number}` without --steps places these too'] * bool(undone) + \
            [f'moved or locked meanwhile, so left alone: {some(theirs)}'] * bool(theirs) + [f'and with them those that were to go where they lie: {some(blocked)}'] * bool(blocked)
        if not made['parts']:
            raise Problem('; '.join([f'nothing is left of plan {number} to be placed', *alone]))
        print('\n'.join(alone), end='\n' * bool(alone))
    if not made['parts']:
        raise Problem(f'plan {number} moves nothing')
    if why := misfit(s.pcb, made):
        raise Problem(f'nothing done: the board has changed, and plan {number} does not fit it any more: {some(why)}{again}')
    if but or back or begun or s.pcb.api.revision() != made['revision'] or rules_of(s.project) != made['rules']:
        with copy_of(s, d) as (c, _):
            made, wrong = tried(c.pcb, made, but, back, fewer)
        if wrong:
            why = 'without these parts' if but else 'with what has changed on the board'
            raise Problem(f'nothing done: {why}, plan {number}{" taken back" if back else ""} would now make errors there\n  ' + '\n  '.join(wrong) + again)

    def take(step, message, more=''):
        """One undo step; what takes it back is noted before it, as we may be ended right after"""
        before = undoing(s.pcb, step)
        kept_ = [] if back else [*done, before]
        if not back:
            noted(reverse, kept_)
        try:
            moved(s.pcb, step, message, more)
        except Exception:  # not a signal: that comes while KiCad does it
            if not back:
                noted(reverse, done)
            raise
        done[:] = kept_
    if pause is None:
        way = '' if back else f'to take it back: `kc place --back {number}`' if s.headless else 'to take it back: `kc undo`'
        take(made, f'{"Take back" if back else "Place"} {len(made["parts"])} parts (plan {number})', way)
        if back:
            os.remove(reverse)
        return True

    steps, s.steps_apart = groups(s.pcb, made), True
    with children.end_with_us():
        n, why = walk(s.pcb, steps, lambda g: take(g, f'Place {g["name"]}'), pause, watch, view)
    names = lambda gs: '; '.join(g['name'] for g in gs)
    undo = '' if s.headless else ' `kc undo` takes back the last,'
    if not why:
        print(f'{"what was left of " if begun else ""}plan {number} is on the board{", but for those named above" if alone else ""}, in {n} steps.{undo} `kc place --back {number}` all of them')
        return True
    print(f'STOPPED after {n} of {len(steps)} steps: {why}\nplaced: {names(steps[:n]) or "nothing"}\nNOT placed: {names(steps[n:])}\n'
          f'Ask the person. To go on: `kc place --apply {number} --steps`, which leaves alone what they undid, moved or locked. `kc place --apply {number}` places all that is left at once, what they '
          f'undid too.' + (f'{undo} `kc place --back {number}` all that is placed' if done else ''))
    return False


def noted(path, what):
    with open(f'{path}.new', 'w') as f:
        json.dump(what, f)
    os.replace(f'{path}.new', path)


def lies(board, parts, where, how=all):
    """Whether all (or any) of these are now where the plan has them by `where`, 'was' or 'to'"""
    now = {f.id.value: f for f in board.api.get_items_by_id([KIID(value=x['id']) for x in parts])}
    return how(x['id'] in now and at_place(now[x['id']], x[where]) for x in parts)


def at_place(f, to):
    return math.dist((f.position.x / MM, f.position.y / MM), to[:2]) < 1e-3 and abs(math.remainder(f.orientation.degrees - to[2], 360)) < 1e-3


def rest(board, made, done, steps):
    """(what is left of a plan of which some steps were taken, [references of those that the person undid], [of those they moved or locked], [of those whose
    new places are taken by any of these]). steps: without what they undid"""
    now, there = {p.item.id.value: p.item for p in board.parts()}, copper(board.api)
    every = [x for x in made['parts'] if x['id'] in now]
    taken = {x['id'] for g in done for x in g['parts']}
    was = {x['id'] for x in every if at_place(now[x['id']], x['was'])}
    undone = {x['id'] for x in every if x['id'] in taken & was}
    theirs = {x['id'] for x in made['parts'] if x['id'] not in taken and (x['id'] not in was or now[x['id']].locked)}
    stay = [k for k, x in enumerate(every) if x['id'] in theirs or steps and x['id'] in undone]
    lie = lambda f: (f.position.x / MM, f.position.y / MM, f.orientation.degrees)
    ties = tied([Part(now[x['id']]) for x in every], {k: lie(now[x['id']]) if x['id'] in theirs else x['was'] for k, x in enumerate(every)}, {k: (*x['to'], '-') for k, x in enumerate(every)})
    blocked = {every[k]['id'] for k in bound(ties, stay)} - taken - theirs
    out = blocked | theirs | (undone if steps else set())
    gone = {x['id'] for g in done if not {x['id'] for x in g['parts']} <= undone for x in g['labels']}  # texts that lie aside already
    refs = lambda ids: sorted((x['ref'] for x in made['parts'] if x['id'] in ids), key=natural)
    return {**made, 'parts': [x for x in every if x['id'] in was - out], 'removed': [i for i in made['removed'] if i in there],
            'labels': [x for x in made.get('labels', []) if x['id'] not in gone]}, refs(undone), refs(theirs), refs(blocked)


def tried(board, made, but, back, fewer=False):
    """Puts a plan on a copy of the board as it is now. Returns (the plan, without the parts named by `but` and what is taken up only for these; new errors).
    fewer: the plan has fewer parts already than it was made for"""
    api = board.api
    left = [x for x in made['parts'] if not any(fnmatch.fnmatchcase(x['ref'], b) for b in but)]
    for b in but:
        if not any(fnmatch.fnmatchcase(x['ref'], b) for x in made['parts']):
            raise Problem(f'--but {b}: no such part among those that the plan moves: {some([x["ref"] for x in made["parts"]])}')
    if not left:
        raise Problem('--but: nothing is left of the plan')
    made = {**made, 'parts': left}
    parts, ids = [Part(f) for f in api.get_footprints()], {x['id'] for x in left}
    base, lying = judged(board, True), on_bodies(parts, ids) | set(map(tuple, made.get('lying', ())))
    if but or fewer:
        place_ = {p.id: i for i, p in enumerate(parts)}
        was, to = ({place_[x['id']]: tuple(x[k]) for x in left} for k in ('was', 'to'))
        nets = {n for i in was for n in parts[i].nets if n}
        poured = set(planes_of(api, outline_area(api, api.get_footprints())))
        made['removed'] = sorted(set_up(board, parts, was, to, copper(api), set(made['removed']), nets, poured, made['bare'], base)[0])
    else:
        with contextlib.redirect_stdout(None):
            moved(board, made, 'try')
        refill(api)
    known = {(kind, tuple(items)) for kind, items, _ in made['wrong'][0]}  # what the plan told of itself
    now = [Part(f) for f in api.get_footprints()]
    ours = ids | {q.id.value for p in now if p.id in ids for q in p.pads}
    wrong = [m for m in fresh_errors(judged(board, True), base, ours) if m.error_type not in SILK and (m.error_type, tuple(sorted(i.value for i in m.items))) not in known]
    lines = violations(board, wrong, True)[0] if wrong else []
    lines += [] if back else [f'solder: {x}' for _, x in in_paste(board, ids) if x not in made['solder']]
    lines += [f'{a} and {b} lie on each other, by what is drawn of them' for a, b in sorted(on_bodies(now, ids) - lying)]
    return made, lines


def undoing(board, made):
    """The plan that takes this one back: the parts to where they are now, with their texts, and the tracks and vias that it takes up"""
    now, there = {p.item.id.value: p for p in board.parts()}, copper(board.api)
    out, add = [], []
    for x in made['parts']:
        item = now[x['id']].item
        out.append({**x, 'was': x['to'], 'to': (item.position.x / MM, item.position.y / MM, item.orientation.degrees), 'texts': texts_of(item, x['texts'])})
    labels = [{**x, 'texts': texts_of(now[x['id']].item, x['texts'])} for x in made.get('labels', ()) if x['id'] in now]
    for i in made['removed']:
        packed = Any()
        packed.Pack(there[i].proto)
        add.append(base64.b64encode(packed.SerializeToString()).decode())
    return dict(parts=out, labels=labels, removed=[], add=add, wrong=[[]], solder=[], lying=sorted(on_bodies([Part(f) for f in board.api.get_footprints()], {x['id'] for x in out})))


def shown(s, number):
    """The places of plan `number` as text"""
    d, made = plan_of(s, number)
    say = lambda x, y, a: f'{x:.3f},{y:.3f} {a % 360:g} degrees'
    return [made['told'][0], *(f'  {p["ref"]}: from {say(*p["was"])} to {say(*p["to"])}' + (f'; {p["why"]}' if p['why'] else '') for p in sorted(made['parts'], key=lambda p: natural(p['ref']))),
            f'{d}/plan.png']


def misfit(board, made):
    """Why the parts are not as the plan found them, [] if they are"""
    now, out = {p.item.id.value: p for p in board.parts()}, []
    for x in made['parts']:
        p = now.get(x['id'])
        if p is None:
            out.append(f'{x["ref"]} is gone')
        elif p.item.locked:
            out.append(f'{x["ref"]} is locked now')
        elif math.dist(p.at, x['was'][:2]) > 1e-3 or abs(math.remainder(p.item.orientation.degrees - x['was'][2], 360)) > 1e-3 or (p.side == 'back') != bool(x['side']):
            out.append(f'{x["ref"]} was moved')
    left = copper(board.api)
    if gone := [i for i in made['removed'] if i not in left]:
        out.append(f'{len(gone)} of the tracks and vias that it takes up are gone')
    return out


def labelled(item, texts):
    for name, (x, y, angle) in texts.items():
        text = getattr(item, f'{name}_field').text
        text.position, text.attributes.angle = Vector2.from_xy(x, y), angle


def texts_of(item, names):
    """{name: (x, y, angle)} as `labelled` takes them"""
    return {name: (t.position.x, t.position.y, t.attributes.angle) for name in names for t in (getattr(item, f'{name}_field').text,)}


def moved(board, made, message, more=''):
    left = {i.id.value: i for i in board.api.get_items_by_id([KIID(value=i) for i in made['removed']])} if made['removed'] else {}
    with board.edit(message) as e:
        now = {p.item.id.value: p.item for p in e._every}  # what the edit itself looks at, for what comes too near
        for x in made['parts']:
            item, (px, py, angle) = now[x['id']], x['to']
            item.orientation, item.position = Angle.from_degrees(angle), Vector2.from_xy(round(px * MM), round(py * MM))
            labelled(item, x['texts'])
            e.update(item)
        for x in made.get('labels', ()):
            if x['id'] in now and not now[x['id']].locked:
                labelled(now[x['id']], x['texts'])
                e.update(now[x['id']])
        for i in made['removed']:
            e.delete(left[i], say=False)
        for x in made.get('add', ()):
            e.create(unwrap(Any.FromString(base64.b64decode(x))), say=False)
        e.changes.append(f'{len(made["parts"])} part{"s" * (len(made["parts"]) != 1)} moved' + (f', {len(made["removed"])} tracks and vias taken up' if made['removed'] else '') + (f', {len(made["add"])} laid as they were' if made.get('add') else ''))
        e.changes += [more] if more else []
