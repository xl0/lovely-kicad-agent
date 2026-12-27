#!/usr/bin/env python3
"""What `e.track`, `e.via` and `e.via(near=)` say (kicad_agent/room.py) against KiCad's rule check: tracks and vias at random places of a
board, most of them beside something, with any net and at any angle, half of them at the very limit; then vias where it says there is room, and parts (`pcb.room_for`, --places). Counts what only one of the two finds.

    KICAD_AGENT_PREFIX=dist/NAME test_room.py [--source KICAD_SOURCE_TREE] [--seed N] [--tracks 400] [--free 100] [--upset 0] [--places 0] [--rules FILE.kicad_dru ...] [--show] [--boards BOARD ...]

BOARD: a project below the demos. Ends with 1 if the two differ in more than one of a hundred places or a place called free is none."""
import argparse
import collections
import concurrent.futures
import math
import os
import random
import shutil
import sys
import tempfile
import time

import lab
from kicad_agent.board import Footprint, within
from kicad_agent.boardio import MM
from kicad_agent.room import New, Room, called, reference, xy
from kipy.board_types import BoardRectangle, Pad, Track, Via, Zone
from kipy.geometry import Angle, PolygonWithHoles, PolyLine, PolyLineNode, Vector2
from kipy.proto.board import board_rules_pb2, board_types_pb2 as bt

BOARDS = ['stickhub/StickHub', 'interf_u/interf_u', 'pic_programmer/pic_programmer', 'cm5_minima/CM5_MINIMA_3', 'royalblue54L_feather/RoyalBlue54L-Feather',
          'tiny_tapeout/tinytapeout-demo', 'openair-max/One-Air-Max', 'kit-dev-coldfire-xilinx_5213/kit-dev-coldfire-xilinx_5213', 'video/video', 'vme-wren/vme-wren',
          'jetson-agx-thor-baseboard/jetson-agx-thor-baseboard']
# What is judged. All else that the check says of a new item is counted by kind, for what is not seen
KINDS = 'CLEARANCE SHORTING_ITEMS TRACKS_CROSSING HOLE_CLEARANCE DRILLED_HOLES_TOO_CLOSE DRILLED_HOLES_COLOCATED EDGE_CLEARANCE ALLOWED_ITEMS TRACK_WIDTH VIA_DIAMETER ' \
    'ANNULAR_WIDTH DRILL_OUT_OF_RANGE COPPER_OUTSIDE_BOARD'.split()
KINDS = {getattr(board_rules_pb2, f'DRCET_{x}') for x in KINDS}
SIZES = {getattr(board_rules_pb2, f'DRCET_{x}') for x in ('VIA_DIAMETER', 'ANNULAR_WIDTH', 'DRILL_OUT_OF_RANGE')}  # no matter of the place
AREAS = {getattr(board_rules_pb2, f'DRCET_{x}') for x in ('EDGE_CLEARANCE', 'ALLOWED_ITEMS', 'COPPER_OUTSIDE_BOARD')}
LIMIT = 199  # errors of a kind that KiCad's check tells (ERROR_LIMIT, drc_engine.cpp)
JOINING = {getattr(board_rules_pb2, f'DRCET_{x}') for x in ('DANGLING_TRACK', 'DANGLING_VIA', 'UNCONNECTED_ITEMS')}  # new items lead nowhere: of course


def kind_name(k):
    return board_rules_pb2.DrcErrorType.Name(k)[6:].lower()


class Bed:
    def __init__(self, board, seed):
        self.board, self.random = board, random.Random(seed)
        self.nets = sorted((n for n in board.get_nets() if n.name), key=lambda n: n.name)
        self.classes = board.get_netclass_for_nets(self.nets)
        self.layers = [x for x in board.get_enabled_layers() if bt.BoardLayer.Name(x).endswith('_Cu')]
        r = self.random
        spots = [xy(p.position) for p in board.get_pads()] + [xy(v.position) for v in board.get_vias()]
        spots += [(xy(t.start)[0] + k * (xy(t.end)[0] - xy(t.start)[0]), xy(t.start)[1] + k * (xy(t.end)[1] - xy(t.start)[1])) for t in board.get_tracks() for k in [r.random()]]
        edges = [b for s in board.get_shapes() if s.layer == bt.BL_Edge_Cuts for b in [s.bounding_box()]]
        spots += [(b.pos.x / MM + r.random() * b.size.x / MM, b.pos.y / MM + r.random() * b.size.y / MM) for b in edges for _ in range(max(1, len(spots) // 20 // len(edges)))]
        self.spots = spots

    def beside(self, far):
        r, (x, y) = self.random, self.random.choice(self.spots)
        d, a = far * r.random(), 2 * math.pi * r.random()
        return x + d * math.cos(a), y + d * math.sin(a)

    def item(self):
        r = self.random
        net = r.choice(self.nets)
        c = self.classes[net.name]
        if r.random() < 0.4:
            v = Via()
            v.net, v.position, v.diameter, v.drill_diameter = net, vector(self.beside(1)), c.via_diameter, c.via_drill
            if r.random() < 0.1:
                v.diameter, v.drill_diameter = round(v.diameter * 0.7), round(v.drill_diameter * 0.7)
            return v
        t = Track()
        a, length, angle = self.beside(1.2), 0.2 * 40 ** r.random(), r.choice((r.random() * 360, 45 * r.randrange(8)))
        t.net, t.layer, t.width = net, r.choice(self.layers), round(c.track_width * r.choice((0.5, 1, 1, 1, 1, 1, 1, 1, 1, 2)))
        t.start, t.end = vector(a), vector((a[0] + length * math.cos(math.radians(angle)), a[1] + length * math.sin(math.radians(angle))))
        return t


def grazing(item, room, r):
    """Moves it to where, along some way, it begins or ceases to fit, give or take a few micrometres"""
    a, way = New(item, room.copper), r.random() * 2 * math.pi
    there = lambda d: [(x + d * math.cos(way), y + d * math.sin(way)) for x, y in a.line]
    fits = lambda d: not room.objections(a.at(*there(d)))
    first = fits(0)
    high = next((k / 10 for k in range(1, 40) if fits(k / 10) != first), None)
    if high:
        low = high - 0.1
        while high - low > 0.0005:
            middle = (low + high) / 2
            low, high = (middle, high) if fits(middle) == first else (low, middle)
        line = there(low + r.uniform(-0.004, 0.004))
        if isinstance(item, Via):
            item.position = vector(line[0])
        else:
            item.start, item.end = map(vector, line)


def vector(p):
    return Vector2.from_xy(round(p[0] * MM), round(p[1] * MM))


def checked(board, items, each_other=False, blind=()):
    """[{the other item's id: marker}] of KINDS for each of the items put on the board, and what other kinds those have that have none of these. each_other: also what is between them.
    blind: kinds that tell nothing, as the board has too many of them by itself"""
    made = board.create_items(items) if items else []
    board.refill_zones(poll_interval_seconds=0.05)
    place, out, others, kinds = {m.id.value: k for k, m in enumerate(made)}, [{} for _ in made], collections.defaultdict(set), collections.Counter()
    now = {x.id.value: x.net.name for x in (*board.get_tracks(), *board.get_vias())}
    for k, (m, x) in enumerate(zip(made, items)):
        if now[m.id.value] != x.net.name:  # it hangs on nothing of its net, so KiCad gives it that of what it touches: no error then, and wrong all the same
            out[k]['net'] = None
    for m in board.run_drc(report_all_track_errors=True):
        kinds[m.error_type] += 1
        ids = [i.value for i in m.items]
        for i in ids:
            if sum(x in place for x in ids) > 1 and not each_other:
                continue
            if i in place and m.error_type in KINDS - blind:
                out[place[i]].setdefault(next((place.get(x, x) for x in ids if x != i), ''), m)
            elif i in place and m.error_type not in JOINING:
                others[place[i]].add(kind_name(m.error_type))
    if made:
        board.remove_items(made)
    if len(items) > 1 and any(kinds[k] >= LIMIT for k in KINDS - blind):  # KiCad stops there
        half = len(items) // 2
        (a, x), (b, y) = checked(board, items[:half], each_other, blind), checked(board, items[half:], each_other, blind)
        return a + b, x + y
    return out, collections.Counter(kind for k, found in others.items() if not out[k] for kind in found)


def describe(new):
    return f'{"via" if len(new.line) == 1 else "track"} {new.net} ' + ' - '.join(f'{x:.4f},{y:.4f}' for x, y in new.line) + (
        '' if len(new.line) == 1 else f' {bt.BoardLayer.Name(new.item.layer)}')


def upsets(board, bed, a):
    """What `Room.upset` says of new keep-outs, new outlines and moved parts, against what the check finds more than before. By the names of what
    was there: a name that both have counts as one"""
    r, lines, count = bed.random, [], collections.Counter()
    parts, pads = board.get_footprints(), board.get_pads()
    of = {i.id.value: reference(f) for f in parts for i in f.definition.items if isinstance(i, Pad)}
    names = {p.id.value: f'a hole of {of.get(p.id.value)}' if p.proto.type == bt.PT_NPTH else f'pad {of.get(p.id.value)}.{p.number}' + f' ({p.net.name})' * bool(p.net.name) for p in pads} | {f.id.value: reference(f) for f in parts}
    names |= {x.id.value: called(x) for x in (*board.get_tracks(), *board.get_vias())}
    seen = lambda: [(m.error_type, *sorted(i.value for i in m.items)) for m in board.run_drc(report_all_track_errors=True) if m.error_type in KINDS]
    before = seen()
    for k in range(a.upset):
        what, made, gone, moved, was = ('keep-out', 'edge', 'part')[k % 3], [], [], [], None
        (x, y), w, h = r.choice(bed.spots), r.uniform(1, 12), r.uniform(1, 12)
        if what == 'keep-out':
            z, line, kinds = Zone(), PolyLine(), r.sample(['tracks', 'vias', 'pads', 'footprints'], r.randrange(1, 5))
            for c in ((x, y), (x + w, y + h / 3), (x + w, y + h), (x, y + h)):
                line.append(PolyLineNode.from_point(vector(c)))
            z.outline = PolygonWithHoles()
            z.outline.outline = line
            z.layers = r.sample(bed.layers, r.randrange(1, len(bed.layers) + 1))
            z.proto.type = bt.ZT_RULE_AREA
            z.proto.ClearField('copper_settings')
            for kind in kinds:
                setattr(z.proto.rule_area_settings, f'keepout_{kind}', True)
            made, told = [z], f'keep-out {" ".join(kinds)} at {x:.2f},{y:.2f}'
        elif what == 'edge':
            gone = [s for s in board.get_shapes() if s.layer == bt.BL_Edge_Cuts]
            box = [b for s in gone for b in [s.bounding_box()]]
            x1, y1 = (min(getattr(b.pos, c) for b in box) / MM for c in 'xy')
            x2, y2 = (max(getattr(b.pos, c) + getattr(b.size, c) for b in box) / MM for c in 'xy')
            rectangle, cut = BoardRectangle(), [r.uniform(0, 0.08) * (x2 - x1) for _ in range(4)]
            rectangle.layer, rectangle.attributes.stroke.width = bt.BL_Edge_Cuts, 100000
            rectangle.top_left, rectangle.bottom_right = vector((x1 + cut[0], y1 + cut[1])), vector((x2 - cut[2], y2 - cut[3]))
            made, told = [rectangle], f'edge in by {[round(c, 2) for c in cut]}'
        else:
            f = r.choice([f for f in parts if any(isinstance(i, Pad) for i in f.definition.items)])
            was, told = (Vector2.from_xy(f.position.x, f.position.y), Angle.from_degrees(f.orientation.degrees)), f'{reference(f)} to {x:.2f},{y:.2f}'
            f.position, f.orientation, moved = vector((x, y)), Angle.from_degrees(r.choice((0, 90, r.uniform(0, 360)))), [f]
        t = time.time()
        room = Room(board, parts, {f.id.value for f in moved}, (), {g.id.value for g in gone}, made)
        ours = {n: cause for cause, found in room.upset([(f, f.layer, Footprint(f).hull) for f in parts]).items() for n in found}
        count['ms'] += round(1000 * (time.time() - t))
        if gone:
            board.remove_items(gone)
        new = board.create_items(made) if made else []
        if moved:
            board.update_items(moved)
        board.refill_zones(poll_interval_seconds=0.05)
        mine = {i.id.value for f in moved for i in f.definition.items if isinstance(i, (Pad, Zone))} | {f.id.value for f in moved}
        theirs = {}
        after = seen()
        for m in set(after) - (set(before) if what != 'edge' else {m for m in before if m[0] not in AREAS}):  # what was beyond the old edge may be beyond the new one
            on_area = m[0] in AREAS
            theirs |= {names[i]: kind_name(m[0]) for i in m[1:] if i in names and (on_area or i not in mine and mine & set(m[1:]))}
        if new:
            board.remove_items(new)
        if gone:
            board.create_items(gone)
        if moved:
            f.position, f.orientation = was
            board.update_items(moved)
        full = max(collections.Counter(m[0] for m in after).values(), default=0) >= LIMIT  # KiCad has not told all then
        missed, false = set(theirs) - set(ours), set() if full else {n for n in set(ours) - set(theirs) if not n.startswith(('a text', 'a drawing'))}  # those have no name in `names`
        if what == 'part' and not board.get_design_rules().rules.proto.constraints.hole_clearance.value_nm:  # KiCad says nothing of a pad in another's hole then; it is none the better
            bare = {reference(p) for p in parts if any(isinstance(i, Pad) and i.proto.type == bt.PT_NPTH for i in p.definition.items)}
            untold = {n for n in false if n[:4] == 'pad ' and reference(f) in bare or n.startswith('a hole of ')}
            false -= untold
            count['part: in a hole, KiCad silent'] += len(untold)
        count.update({f'{what}s': 1, f'{what}: both': len(set(ours) & set(theirs)), f'{what}: missed': len(missed), f'{what}: false': len(false)})
        if a.show and (missed or false):
            lines.append(f'    {told}: MISSED {[(n, theirs[n]) for n in sorted(missed)][:4]} FALSE {[(n, ours[n]) for n in sorted(false)][:4]}')
    return [f'    what upsets: {dict(sorted(count.items()))}'] + lines, sum(v for k, v in count.items() if 'missed' in k or 'false' in k) > sum(v for k, v in count.items() if 'both' in k) / 50


def places(board, bed, a):
    """`Room.spots`: parts put to places that it calls free, on either side, and then a little nearer to where they should be, against what the check finds more than before"""
    r, lines, count = bed.random, [], collections.Counter()
    parts, where, kinds = board.get_footprints(), {p.id.value: xy(p.position) for p in board.get_pads()}, KINDS - SIZES | {board_rules_pb2.DRCET_OVERLAPPING_FOOTPRINTS}
    pads = {f.id.value: [i for i in f.definition.items if isinstance(i, Pad)] for f in parts}
    room, shapes = Room(board, parts), [(f, f.layer, Footprint(f).hull) for f in parts]
    nets = {x.id.value: x.net.name for x in (*board.get_tracks(), *board.get_vias())}
    names = {x.id.value: f'{called(x)} {xy(getattr(x, "position", None) or x.start)}' for x in (*board.get_tracks(), *board.get_vias())}
    names |= {p.id.value: f'pad {reference(f)}.{p.number}' for f in parts for p in pads[f.id.value]} | {s.id.value: 'a drawing' for s in board.get_shapes()}
    seen = lambda: {(m.error_type, *sorted(i.value for i in m.items)): m.description for m in board.run_drc(report_all_track_errors=True) if m.error_type in kinds}
    before = seen()
    for _ in range(a.places):
        f = r.choice([f for f in parts if 0 < len(pads[f.id.value]) < 50])
        i, was = f.id.value, (Vector2.from_xy(f.position.x, f.position.y), Angle.from_degrees(f.orientation.degrees))
        mine = [(q, where[p.id.value]) for q in pads[i] for g in parts if g is not f and q.net.name for p in pads[g.id.value] if p.net.name == q.net.name]
        point = r.choice(mine)[1] if mine else r.choice(bed.spots)
        t = time.time()
        found = room.spots(f, shapes, point, 10, [(was[1].degrees + k) % 360 for k in (0, 90, 180, 270)], (False, True), {q.id.value for q, _ in mine}, few=2)
        count['ms'] += round(1000 * (time.time() - t))
        count['none within 10 mm'] += not found

        def wrong(at, angle, flip):
            """What the check has against it there, and where its middle is then"""
            f.position, f.orientation = vector(at), Angle.from_degrees(angle)
            board.update_items([f])
            if flip:
                board.flip_items_by_id([f.id])
            board.refill_zones(poll_interval_seconds=0.05)
            now, = board.get_items_by_id([f.id])
            others = {x.id.value for x in (*board.get_tracks(), *board.get_vias()) if x.net.name != nets[x.id.value]}  # left hanging by the part, they took the net of what they touch
            own, (x1, y1, x2, y2) = {i, *(p.id.value for p in pads[i])}, Footprint(now).box()
            out = [f'{kind_name(k[0])} {text}: {", ".join(sorted(names.get(x, "?") for x in k[1:]))}' for k, text in seen().items() if k not in before and own & set(k[1:]) and not others & set(k[1:])]
            if flip:
                board.flip_items_by_id([f.id])
            f.position, f.orientation = was
            board.update_items([f])
            return out, ((x1 + x2) / 2, (y1 + y2) / 2)
        for s in found:
            told, (x, y) = wrong(s.at, s.angle, s.flip)
            count['free'] += 1
            count['NOT FREE'] += bool(told)
            if told:
                lines.append(f'    NOT FREE {reference(f)} at {s.at} {s.angle:g}{" flipped" * s.flip}: {told[:3]}')
            k = r.random() * min(1, 0.5 / (s.gap or 1))
            dx, dy = round(k * (point[0] - x), 4), round(k * (point[1] - y), 4)
            at = round(s.at[0] + dx, 4), round(s.at[1] + dy, 4)
            free, told = room.spots(f, shapes, (x + dx, y + dy), 0, [s.angle], [s.flip]), wrong(at, s.angle, s.flip)[0]
            count['a little nearer: ' + ('both free' if free and not told else 'FREE BY THE ROOM ONLY' if free else 'free by the check only' if not told else 'both not')] += 1
            if a.show and bool(free) is bool(told):
                lines.append(f'    {reference(f)} at {at} {s.angle:g}{" flipped" * s.flip}: ' + (f'free but for {told[:3]}' if free else
                             f'the check has nothing against it, the room {[x.over for x in room.spots(f, shapes, (x + dx, y + dy), 0, [s.angle], [s.flip], copper=False)] or "courtyards, edges or keep-outs"}'))
    board.refill_zones(poll_interval_seconds=0.05)
    return [f'    places for {a.places} parts: {dict(count)}'] + lines, count['NOT FREE'] + count['a little nearer: FREE BY THE ROOM ONLY']


def tried(name, rules, a):
    demo = f'{a.source}/demos/{name}.kicad_pro'
    out = tempfile.mkdtemp(prefix='b', dir=lab.LAB)
    shutil.copytree(os.path.dirname(demo), out, dirs_exist_ok=True, ignore=shutil.ignore_patterns('*.kicad_sch', '*-backups', '*.step', '*.wrl', '*.kicad_prl', '*.png', '.git'))
    pcb = f'{out}/{os.path.basename(name)}.kicad_pcb'
    if rules:
        shutil.copy(rules, pcb.replace('.kicad_pcb', '.kicad_dru'))
    lab.cli('pcb', 'upgrade', pcb)
    lines, bad, taken, zoned, unknown, wrong = [], 0, 0, 0, 0, collections.Counter()
    with lab.opened(pcb) as board:
        bed = Bed(board, a.seed)
        board.refill_zones(poll_interval_seconds=0.05)
        blind = {None}
        while blind:  # KiCad tells no more than LIMIT of a kind: what breaks the rules by itself goes until there are fewer
            markers = board.run_drc(report_all_track_errors=True)
            blind = {k for k, n in collections.Counter(m.error_type for m in markers).items() if n >= LIMIT} & KINDS
            bad_ones = {i.value for m in markers if m.error_type in blind for i in m.items}
            gone = [x for x in (*board.get_tracks(), *board.get_vias()) if x.id.value in bad_ones]
            if not gone:
                break
            board.remove_items(gone)
            board.refill_zones(poll_interval_seconds=0.05)
        items = [bed.item() for _ in range(a.tracks)]
        t0 = time.time()
        room = Room(board, board.get_footprints())
        read = time.time() - t0
        for x in items[::2]:
            grazing(x, room, bed.random)
        t1, news = time.time(), [New(x, room.copper) for x in items]
        room.read([room.reaches(n) for n in news])
        ours = [room.objections(n) for n in news]
        t2 = time.time()
        found, others = [], collections.Counter()
        for k in range(0, len(items), 50):  # few, as they are not judged against each other
            f, o = checked(board, items[k:k + 50], blind=blind)
            found, others = found + f, others + o
        for new, theirs, words in zip(news, found, ours):
            taken += 'net' in theirs
            if 'net' in theirs and not words:  # that of a zone: no matter of room
                zoned += 1
                continue
            if words and not theirs and blind:
                unknown += 1
                continue
            if theirs and not words or words and not theirs:
                m = next((x for x in theirs.values() if x), None)
                wrong['MISSED' if theirs else 'FALSE'] += 1
                if a.show:
                    lines.append(f'    {"MISSED" if theirs else "FALSE"} {describe(new)}: {m.description + " " + kind_name(m.error_type) if m else "; ".join(words)}')
        lines.insert(0, f'{name}{" with " + os.path.basename(rules) if rules else ""}: {len(items)} at random, {sum(map(bool, found))} with errors by KiCad ({taken} of them took another net, {zoned} of these that of a zone and are not judged); {wrong["MISSED"]} missed, {wrong["FALSE"]} false; '
                     f'read {read:.2f} s, judged {t2 - t1:.2f} s; but for these: {dict(others)}' + f'; {unknown} not judged, KiCad stops at {LIMIT} of {", ".join(map(kind_name, blind))}' * bool(blind))
        bad += wrong.total() > len(items) / 100

        # Vias where there is room, one after the other, and the zones filled round them
        vias, far, t = [], [], time.time()
        for _ in range(a.free):
            point, v = bed.beside(0.5), Via()
            net = bed.random.choice([z.net for z in room.zones if z.net and within(point, z)] or bed.nets)
            v.net, v.diameter, v.drill_diameter = net, bed.classes[net.name].via_diameter, bed.classes[net.name].via_drill
            v.position = vector(point)
            if at := room.free(New(v, room.copper), point, 3):
                v.position = vector(at)
                vias.append(v)
                room.add(v)
                far.append(math.dist(at, point))
        t = time.time() - t
        found, others = checked(board, vias, True, blind)
        taken = {k for k, x in enumerate(found) if 'net' in x}  # by a zone of another net, whose rules hold then
        found = [{} if k in taken else {i: m for i, m in x.items() if i not in taken and m.error_type not in SIZES} for k, x in enumerate(found)]
        lines.insert(1, f'    {len(vias)} of {a.free} vias put where there is room within 3 mm, {sum(far) / max(1, len(far)):.2f} mm away on average: {sum(map(bool, found))} with errors, {len(taken)} took another net; '
                     f'searched {t:.2f} s; but for these: {dict(others)}')
        bad += any(found)
        if a.upset:
            more, wrong_ = upsets(board, bed, a)
            lines += more
            bad += wrong_
        if a.places:
            more, wrong_ = places(board, bed, a)
            lines += more
            bad += wrong_
        for v, theirs in zip(vias, found):
            for m in list(theirs.values())[:1]:
                len(lines) < 60 and lines.append(f'    NOT FREE {v.net.name} {xy(v.position)}: {kind_name(m.error_type)} {m.description}: ' + ' '.join(map(str, theirs)))
    return lines, bad


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--boards', nargs='+', default=BOARDS)
    p.add_argument('--source', default=f'{lab.HERE}/../../kicad')
    p.add_argument('--seed', type=int, default=1)
    p.add_argument('--tracks', type=int, default=400)
    p.add_argument('--free', type=int, default=100)
    p.add_argument('--upset', type=int, default=0, help='so many new keep-outs, outlines and moved parts, against what was there')
    p.add_argument('--places', type=int, default=0, help='so many parts put where `Room.spots` says there is a free place')
    p.add_argument('--rules', nargs='+', default=[None], help='custom rules instead of those of the board')
    p.add_argument('--show', action='store_true', help='each place where the two differ')
    p.add_argument('--jobs', type=int, default=2)
    a = p.parse_args()
    bad = 0
    with tempfile.TemporaryDirectory(prefix='kl-') as lab.LAB, concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
        for lines, n in pool.map(lambda x: tried(*x, a), [(b, r) for b in a.boards for r in a.rules]):
            print('\n'.join(lines), flush=True)
            bad += n
    sys.exit(bool(bad))


if __name__ == '__main__':
    main()
