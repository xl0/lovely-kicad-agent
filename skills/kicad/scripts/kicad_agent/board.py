"""The open board: parts, pads and nets, and edits. Millimetres on the page, y down, as KiCad shows them; angles in
degrees, counterclockwise."""
import collections
import contextlib
import fnmatch
import functools
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid

from kipy.annotation import AnnotationMatchMode, ForwardAnnotationSettings
from kipy.board_types import (ArcTrack, BoardCircle, BoardLayer, ViaType, BoardRectangle, BoardSegment, BoardShape, BoardText, Field, FootprintInstance, Net, Pad, Track, Via, Zone,
                              to_concrete_board_shape, unwrap)
from kipy.errors import ApiError
from kipy.common_types import Text
from kipy.geometry import Angle, PolygonWithHoles, PolyLine, PolyLineNode, Vector2
from kipy.proto.board.board_commands_pb2 import FlipItemsResponse
from kipy.proto.board.board_rules_pb2 import DRCET_OVERLAPPING_FOOTPRINTS
from kipy.proto.board.board_types_pb2 import ZCS_FULL, ZCS_THERMAL, ZT_RULE_AREA, PadType
from kipy.proto.common.commands.editor_commands_pb2 import GetItems, GetItemsResponse, ItemStatusCode
from kipy.proto.common.commands.library_commands_pb2 import GetItemsFromLibrary
from kipy.proto.common.types.base_types_pb2 import KIID
from kipy.proto.common.types.enums_pb2 import KiCadObjectType, PathType
from kipy.proto.common.types.library_types_pb2 import LibraryType

from . import calllog
from .boardio import flat, hull
from .boardsetup import Setup
from .children import end_with_us, how, start, tidied, unbroken
from .fills import LONG, Fills
from .room import Reason
from .schematic import match_net, meet, mm, natural, net_classes_left, sheet_key, text_targets, vec
from .session import PCB, PREFIX, Busy, Document, Edit, Problem, client_at, describe, listens

F_CU, B_CU = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu
OTHER = {'front': 'back', 'back': 'front'}
OTHER_SIDE = {getattr(BoardLayer, f'BL_{a}_{x}'): getattr(BoardLayer, f'BL_{b}_{x}') for x in ('Cu', 'Mask', 'Paste', 'SilkS', 'Adhes', 'CrtYd', 'Fab') for a, b in ('FB', 'BF')}
FAR = 3  # mm: if the nearest free place for a part is farther away, what a nearer one costs is told
FEW = 20  # so many places are told
GROUPS = 6  # and so many lines about tracks and vias that a script deleted or changed itself
COPPER = Track, ArcTrack, Via
POWER = (8, 9)  # EPT_POWER_INPUT, EPT_POWER_OUTPUT: pins of supplies


def layer_name(layer):
    return BoardLayer.Name(layer)[3:].replace('_', '.')


def in_board(footprint, point):
    """Where a point of one of a footprint's children (pad, field, shape) is on the board, mm. The one place that knows their
    frame: the footprint's own, unturned; on the back it is mirrored already."""
    (x, y), (px, py), a = mm(point), mm(footprint.position), math.radians(footprint.orientation.degrees)
    return (round(px + x * math.cos(a) + y * math.sin(a), 6), round(py - x * math.sin(a) + y * math.cos(a), 6))


def mirrored(angle):
    """The angle of a footprint after a flip, left to right"""
    return 180 - angle if angle >= 0 else -180 - angle


def from_board(footprint, xy):
    """The reverse of `in_board`."""
    (px, py), a = mm(footprint.position), math.radians(footprint.orientation.degrees)
    x, y = xy[0] - px, xy[1] - py
    return vec((x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)))


class PadOf:
    """A pad of a placed footprint: `part`, `number`, `net`, `at`; `item`: kicad-python's Pad."""

    def __init__(self, part, item):
        self.part, self.item, self.id = part, item, item.id.value
        self.number, self.net, self.at = item.number, item.net.name, part.on_board(item.position)

    @property
    def layers(self):
        return {OTHER_SIDE.get(x, x) for x in on_layers(self.item)} if self.part.turned else on_layers(self.item)

    def __str__(self):
        return f'{self.part.ref}.{self.number}'

    __repr__ = __str__


class Footprint:
    """A placed footprint. `item`: kicad-python's object. `turned`: the block that is open is to flip it, as the last thing it sends: all here is told as it then is,
    `item` is as it goes to KiCad before that."""
    turned = False

    def __init__(self, item):
        self.item = item

    ref = property(lambda s: s.item.reference_field.text.value)
    value = property(lambda s: s.item.value_field.text.value)
    at = property(lambda s: mm(s.item.position))
    angle = property(lambda s: round(mirrored(s.item.orientation.degrees) if s.turned else s.item.orientation.degrees, 3))
    side = property(lambda s: 'back' if (s.item.layer == B_CU) != s.turned else 'front')

    text_at = property(lambda s: s.on_board(s.item.reference_field.text.position))  # the reference's

    def on_board(self, point):
        x, y = in_board(self.item, point)
        return (round(2 * self.at[0] - x, 6), y) if self.turned else (x, y)

    @property
    def lib(self):
        i = self.item.definition.id
        return f'{i.library}:{i.name}'

    @property
    def pads(self):
        return sorted((PadOf(self, i) for i in self.item.definition.items if isinstance(i, Pad)),
                      key=lambda p: natural(p.number))

    def corners(self):
        """The corners of the courtyard's shapes' boxes on the board, of a circle 32 points, or of boxes around its pads if it has no courtyard; its place if no pads."""
        yard = (BoardLayer.BL_F_CrtYd, BoardLayer.BL_B_CrtYd)
        points = []
        for i in self.item.definition.items:
            if getattr(i, 'layer', None) in yard and hasattr(i, 'attributes'):
                shape = to_concrete_board_shape(i)
                if isinstance(shape, BoardCircle):
                    (x, y), r = mm(shape.center), math.dist(mm(shape.center), mm(shape.radius_point))
                    points += [self.on_board(vec((x + r * math.cos(k * math.pi / 16), y + r * math.sin(k * math.pi / 16)))) for k in range(32)]
                elif shape and hasattr(shape, 'bounding_box'):
                    b = shape.bounding_box()
                    (x1, y1), (x2, y2) = mm(b.pos), mm(b.pos + b.size)
                    points += [self.on_board(vec(c)) for c in ((x1, y1), (x2, y1), (x1, y2), (x2, y2))]
        if not points:
            points = [c for p in self.pads for r in (reach(p.item),) for c in
                      ((p.at[0] - r, p.at[1] - r), (p.at[0] + r, p.at[1] - r), (p.at[0] - r, p.at[1] + r), (p.at[0] + r, p.at[1] + r))]
        return points or [self.at]

    def box(self):
        """(x1, y1, x2, y2), upright, around its courtyard, or around its pads if it has none."""
        return around([(*c, *c) for c in self.corners()])

    def hull(self):
        """The corners of the convex shape around `corners`."""
        points = sorted(set(self.corners()))
        return hull(points) if len(points) > 2 else points


    def __repr__(self):
        return f'{self.ref} {self.value}'


def reach(pad):
    """Half the longest side of a pad, mm."""
    sizes = [max(mm(l.size)) for l in pad.padstack.copper_layers]
    return max(sizes, default=0) / 2


def as_at_home(session, d):
    """Around a copy of the board in the directory `d` all that a rule check reads besides: the project's other files, its library tables and the person's"""
    home = os.path.dirname(os.path.realpath(session.project))
    for name in os.listdir(home):
        if name in ('fp-lib-table', 'sym-lib-table'):
            with open(f'{home}/{name}') as f, open(f'{d}/{name}', 'w') as g:
                g.write(re.sub(r'\$[{(]KIPRJMOD[})]', lambda _: home, f.read()))
        elif not name.startswith('.') and not name.endswith(('.lck', '.kicad_prl', '-cache')) and not os.path.lexists(f'{d}/{name}'):
            os.symlink(f'{home}/{name}', f'{d}/{name}')
    settings = session.client.get_paths()[PathType.PATH_USER_SETTINGS].rstrip('/')
    os.makedirs(copy := f'{d}/.aside/settings/{os.path.basename(settings)}')
    for name in os.listdir(settings):
        if os.path.isfile(f'{settings}/{name}') and not name.endswith('.lck'):
            shutil.copyfile(f'{settings}/{name}', f'{copy}/{name}')


@contextlib.contextmanager
def opened_aside(path, d, home=False):
    """kicad-python's Board of a file, in a KiCad without a window that ends with the block. Its settings are in the
    directory `d`; the fonts are the person's, as text in copper has its place in the fill. It leaves the person's window the first turn. home: what the person has installed for KiCad is there, too."""
    env = {k: v for k, v in os.environ.items() if k != 'KICAD_API_SOCKET'} | {'KICAD_CONFIG_HOME': f'{d}/settings', 'KICAD_CACHE_HOME': f'{d}/cache'} | (
        {} if home else {'KICAD_DOCUMENTS_HOME': f'{d}/data'})
    with open(f'{d}/log', 'w') as log:
        process = start([f'{PREFIX}/bin/kicad-cli', 'api-server', '--socket', f'{d}/sock'], lambda: os.nice(10), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        while not listens(f'{d}/sock'):
            if process.poll() is not None:
                with open(f'{d}/log') as log:
                    raise Problem(f'the KiCad to try the fill in did not start ({how(process)}): {log.read()[-500:]}')
            time.sleep(0.05)
        client = client_at(f'{d}/sock', process=process, log=f'{d}/log')
        client.open_document(path, PCB)
        yield client.get_board()
    finally:
        process.kill()
        process.wait()


def copper(zones, o):
    """What tells one fill of zones from another: by net and layer, the area of the copper and its first and second moments
    about the point o (mm). KiCad may cut the same copper into rings elsewhere than the last time, holes being drawn into
    the outline: these don't change with that, but with a hole that moved."""
    sums = collections.defaultdict(lambda: [0.0] * 6)
    for z in zones:
        for layer, polys in z.filled_polygons.items():
            out = sums[z.net.name if z.net else '', layer]
            for q in polys:
                for k, line in enumerate((q.proto.outline, *q.proto.holes)):
                    p = [(x - o[0], y - o[1]) for x, y in flat(line)]
                    ring = [0.0] * 6
                    for (a, b), (c, d) in zip(p, p[1:] + p[:1]):
                        w = a * d - c * b
                        for i, v in enumerate((w / 2, (a + c) * w / 6, (b + d) * w / 6, (a * a + a * c + c * c) * w / 12,
                                               (b * b + b * d + d * d) * w / 12, (a * d + 2 * a * b + 2 * c * d + c * b) * w / 24)):
                            ring[i] += v
                    sign = 1 if (ring[0] > 0) == (k == 0) else -1
                    for i in range(6):
                        out[i] += sign * ring[i]
    return sums


def same_copper(was, now):
    """Whether two fills (zones of a board) hold the same copper. A fill again with nothing changed differs by 1e-8 at most
    in `copper`'s sums, the least real change by far more than 1e-3."""
    o = next((flat(q.proto.outline)[0] for z in was for polys in z.filled_polygons.values() for q in polys), (0, 0))
    a, b = copper(was, o), copper(now, o)
    return all(abs(x - y) < 1e-3 for k in a.keys() | b.keys() for x, y in zip(a.get(k, [0] * 6), b.get(k, [0] * 6)))


def rings(text):
    """Of each via and pad whose unused rings are removed, in a board's text: the layers where a zone gives it one. KiCad keeps that apart from the fills"""
    return re.findall(r'\(zone_layer_connections\b[^)]*\)', text)


# of a footprint's attributes those that `sync` sets to what the symbol has: KiCad's name, kicad-python's
ATTRIBUTES = {'exclude from BOM': 'exclude_from_bill_of_materials', 'exclude from simulation': 'exclude_from_simulation',
              'Do not place': 'do_not_populate', 'exclude from position files': 'exclude_from_position_files'}


def own_of(part):
    """What `sync` may overwrite on a part without saying what: (the ATTRIBUTES' values, {field: text})."""
    fields = [part.item.datasheet_field, part.item.description_field, *(i for i in part.item.definition.items if isinstance(i, Field))]
    return tuple(getattr(part.item.attributes, a) for a in ATTRIBUTES.values()), {f.name: f.text.value for f in fields}


class Place(collections.namedtuple('Place', 'x y angle side spot ref near')):
    """Where a part can go: `e.move(p.ref, to=p, angle=p.angle)`, and `e.flip(p.ref)` after it if p.spot.flip. spot: how far (room.Spot)"""

    def __str__(self):
        s, near = self.spot, self.near if isinstance(self.near, str) else 'there'
        return f'{self.ref} at {self.x:g},{self.y:g} {self.angle:g}°' + (f', then flipped to the {self.side}' if s.flip else '') + ': ' + (f'pad {s.pad} {s.gap:.2f} mm from {near}, ' if s.pad else '') + \
            f'its middle {s.far:.2f}' + ('' if s.pad else f' mm from {near}') + {True: ', a straight track fits', False: ', no straight track', None: ''}[s.straight] + \
            (f'; it would lie on {", ".join(s.over[:FEW])}' + f' and {len(s.over) - FEW} more' * (len(s.over) > FEW) if s.over else '') + \
            (f'; SHUT IN: no track gets out of pad{"s" * (len(s.shut) > 1)} {", ".join(s.shut[:FEW])}, nor is there room for a via' if s.shut else '')

    __repr__ = __str__


class Board(Setup, Document):
    name = 'board'

    def __init__(self, session, api):
        super().__init__(session, api)
        self.fills = Fills(self)
        self._before = None  # the block that ended last, for what it had read

    def parts(self, found=None):
        found = sorted(found or map(Footprint, self.api.get_footprints()), key=lambda p: natural(p.ref))
        self._known = {p.ref: p.item.id for p in reversed(found)}  # of two the first, as `part` takes it
        calllog.note(parts=len(found))
        return found

    def part(self, ref):
        if ref in self._known:
            with contextlib.suppress(ApiError):  # it is gone
                p = Footprint(self.api.get_items_by_id([self._known[ref]])[0])
                if p.ref == ref:
                    return p
        for p in self.parts():
            if p.ref == ref:
                return p
        raise Problem(f'no {ref} on the board' + ('' if not self.session.sch else ' (`kc sync` brings it from the schematic)'))

    def pad(self, name):
        ref, _, number = name.partition('.')
        part = self.part(ref)
        for p in part.pads:
            if p.number == number:
                return p
        raise Problem(f'{ref} has no pad {number!r}: ' + ' '.join(p.number for p in part.pads))

    def net(self, name):
        return match_net(name, {n.name for n in self.api.get_nets()})

    def layer(self, name):
        """By KiCad's own name (F.Cu, In1.Cu, B.SilkS, Edge.Cuts) or the one it has on this board."""
        layer = self.api.get_layer_by_name(name)
        if layer == BoardLayer.BL_UNDEFINED:
            raise Problem(f'no layer {name!r}: ' + ' '.join(map(layer_name, self.api.get_enabled_layers())))
        return layer

    def routing(self, name):
        """What the net `name` is made of: dict(pads, groups (lists of pad names that copper joins), length, widths, layers,
        vias, zones, items)."""
        net = Net()
        net.name = name
        items = self.api.get_items_by_net(net)
        pads = [p for part in self.parts() for p in part.pads if p.net == name]
        groups, left = [], {p.id: p for p in pads}
        while left:
            first = next(iter(left.values()))
            joined = {i.id.value for i in self.api.get_connected_items(first.item)} | {first.id}
            groups.append([str(left.pop(i)) for i in list(left) if i in joined])
        tracks = [i for i in items if isinstance(i, (Track, ArcTrack))]
        return dict(pads=pads, groups=groups, length=sum(t.length() for t in tracks) / 1e6,
                    widths=sorted({t.width / 1e6 for t in tracks}), layers=sorted({t.layer for t in tracks}),
                    vias=sum(isinstance(i, Via) for i in items), items=items,
                    zones=sorted({l for z in items if isinstance(z, Zone) for l in z.layers}))

    def edges(self):
        """What is on Edge.Cuts"""
        return [i for i in self.api.get_shapes() if i.layer == BoardLayer.BL_Edge_Cuts]

    def outline(self, edges=None):
        """(x1, y1, x2, y2) around what is on Edge.Cuts, or None. edges: these shapes instead."""
        boxes = [s.bounding_box() for s in (self.edges() if edges is None else edges)]
        return around([upright(*mm(b.pos), *mm(b.pos + b.size)) for b in boxes]) if boxes else None

    def outline_polygon(self, inset=0, edges=None):
        """The corners of the board's outline, drawn in from the edge by `inset` mm: a rectangle, or lines that make one closed loop (the
        corners are mitred). No arcs. edges: these shapes instead of those on the board."""
        shapes = self.edges() if edges is None else edges
        if len(shapes) == 1 and isinstance(shapes[0], BoardRectangle):
            (x1, y1), (x2, y2) = mm(shapes[0].top_left), mm(shapes[0].bottom_right)
            loop = [(min(x1, x2), min(y1, y2)), (max(x1, x2), min(y1, y2)), (max(x1, x2), max(y1, y2)), (min(x1, x2), max(y1, y2))]
        elif shapes and all(isinstance(i, BoardSegment) for i in shapes):
            left = [(mm(i.start), mm(i.end)) for i in shapes]
            loop = [left[0][0], left[0][1]]
            left = left[1:]
            while left:
                nxt = next((l for l in left if math.dist(l[0], loop[-1]) < 1e-3 or math.dist(l[1], loop[-1]) < 1e-3), None)
                if nxt is None:
                    break
                left.remove(nxt)
                loop.append(nxt[1] if math.dist(nxt[0], loop[-1]) < 1e-3 else nxt[0])
            if left or math.dist(loop[0], loop[-1]) > 1e-3:
                raise Problem(f'the outline is not one closed loop of lines ({len(left)} of {len(shapes)} lines do not join): `kc drc` says where')
            loop.pop()
        else:
            raise Problem('the outline is ' + ('missing' if not shapes else 'not one rectangle or a loop of straight lines (arcs, circles?)'))
        if not inset:
            return loop
        area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(loop, loop[1:] + loop[:1]))
        side = 1 if area > 0 else -1  # which way is in, for a loop turning this way (y down)
        lines = []
        for a, b in zip(loop, loop[1:] + loop[:1]):
            length = math.dist(a, b)
            nx, ny = side * -(b[1] - a[1]) / length * inset, side * (b[0] - a[0]) / length * inset
            lines.append(((a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny)))
        corners = []
        for (a, b), (c, d) in zip(lines[-1:] + lines[:-1], lines):
            den = (b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0])
            if abs(den) < 1e-9:
                corners.append(c)  # in line
                continue
            t = ((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0])) / den
            corners.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        return corners

    def room_for(self, ref, near, within=10, angle=None, side=None, pad=None, few=5):
        """The free places for a part nearest to `near`, a pad or a point: [Place], the nearest first, each at least the part's width from the others. Free of
        courtyards on that side, tracks, vias, keep-outs, the pads of others and the edge, by the board's rules. Near is that pad of its own that is of
        the same net, or `pad`, else its middle. angle: this one only, else as it is and turned by 90, 180 and 270; side: 'front', 'back' or 'both', else that where it is.
        Places where no track gets out of one of its pads (`spot.shut`) come last."""
        from .room import Room
        if side not in (None, 'front', 'back', 'both'):
            raise Problem(f"side is 'front', 'back' or 'both', not {side!r}")
        parts = self.parts()
        name = ref.ref if isinstance(ref, Footprint) else ref
        part = next((p for p in parts if (p.item.id.value == ref.item.id.value if isinstance(ref, Footprint) else p.ref == ref)), None)
        if not part:
            raise Problem(f'no {name} on the board')
        point = self.pad(near).at if isinstance(near, str) else mm(near.position) if isinstance(near, Via) else (near[0], near[1])
        flips = [f for f in (False, True) if side == 'both' or f == (side not in (None, part.side))]
        room = Room(self.api, [p.item for p in parts])
        what = room, parts, part, near, point, within, [angle] if angle is not None else [(part.angle + k) % 360 for k in (0, 90, 180, 270)], flips, pad
        if found := self._spots(*what, few=few):
            return found
        blocked = self._spots(*what, copper=False)
        raise Problem(f'no free place for {name} within {within:g} mm of {near}' + (f'. But for copper: {blocked[0]}' if blocked else ', not even without tracks: courtyards, the edge or keep-outs are in the way'))

    def _spots(self, room, parts, part, near, point, within, angles, flips=(False,), pad=None, **more):
        from .room import New
        lead, net = None, next((q.net for p in parts for q in p.pads if str(q) == near), None) if isinstance(near, str) else None
        pads = [q for q in part.pads if (q.number == pad if pad is not None else net and q.net == net)]
        if pad is not None and not pads:
            raise Problem(f'{part.ref} has no pad {pad!r}')
        if net and all(q.net == net for q in pads) and pads:
            name, t = Net(), Track()
            name.name = net
            t.net, t.width, t.start, t.end = name, self.api.get_netclass_for_nets(name)[net].track_width, vec(point), vec(point)
            lead = New(t, room.copper)
            lead.layers = frozenset(room.copper) & {l for p in parts for q in p.pads if str(q) == near for l in on_layers(q.item)}
        spots = room.spots(part.item, [(p.item, F_CU if p.side == 'front' else B_CU, p.hull) for p in parts], point, within, angles, flips, {q.id for q in pads}, lead, **more)
        return [Place(*s.at, s.angle, OTHER[part.side] if s.flip else part.side, s, part.ref, near) for s in spots]

    def edit(self, message, clean=False, allow=()):
        """with pcb.edit('Place C9') as e: ... One undo step; see BoardEdit. `clean`: nothing at all is done if anything speaks against what the block
        moves or makes: what it tells with a `!`, or that parts overlap. `allow`: what may all the same: names of what may be that near ('GND', 'U5', 'U5.3',
        a keep-out's), with * and ?, or kinds of reasons: overlap, paste, edge, keep-out, size, layer, net."""
        before, self._before = self._before, None
        return BoardEdit(self, message, clean, allow, before and before.read.after(before))

    def first(self, message, *options, allow=()):
        """for e, at in pcb.first('Place C9', (100, 80), (100, 90)): e.move('C9', to=at). The block is judged with each option in turn as with `clean=True`:
        the first that nothing speaks against is made, and the loop ends. If there is none, nothing is done."""
        if not options:
            raise Problem(f'{message!r}: no options to try')
        refused = []
        for k, option in enumerate(options, 1):
            e = self.edit(message, True, allow)
            with contextlib.suppress(Unclean):
                with e:
                    judged = False
                    try:
                        yield e, option
                        judged = True
                    finally:
                        if not judged:  # by `break`, or a mistake in the block
                            print(f'{self.name}: {message}: the loop was left at option {k} of {len(options)}: NOTHING DONE. It ends by itself after the first clean one')
                    e.changes[:0] = [f'option {k} of {len(options)}: {in_short(option)}', *(f'  not {o}: {some_of(why, 1)}' for o, why in refused)]
                return
            refused.append((in_short(option), e.against))
        self._refused(message, f'none of {len(options)} options is clean', [f'{o}: {some_of(why, 3)}' for o, why in sorted(refused, key=lambda r: len(r[1]))])

    def _refused(self, message, why, lines):
        made = self.session.made
        raise Unclean('\n  '.join([f'NOTHING DONE for {message!r}, {why}:', *lines[:FEW], *[f'and {len(lines) - FEW} more'] * (len(lines) > FEW)]) +
                      "\nWhat is meant to be so, by the person's design or yours: allow=['U5', 'GND', 'overlap'], what may be that near or the kind of reason (kc's board.md)" +
                      (f'\nStill on the board, from before it in this script: {", ".join(map(repr, made[-3:]))}' + f' and {len(made) - 3} more' * (len(made) > 3) +
                       ('' if self.session.headless else ', `kc undo` takes that back') if made else ''))

    def outdated(self, check=None):
        """Whether filling the zones would change the copper. KiCad does not know: its marks miss a fill that was cancelled and a
        footprint that was moved. So a copy is filled, not the open board, where a fill makes an undo step, ends the redo list and
        counts as a change even if all stays as it was. A board that is filled can still be written otherwise: see `copper`. Not looked
        for if nothing has changed since it was seen last (`Fills.proven`). check: called with the copy, its zones filled."""
        self.fills.settle()
        filled = self.fills.proven() or all(z.is_rule_area() for z in self.api.get_zones())
        if filled and not check:
            return False
        stale, saved = False, []
        with self.aside(lambda path: saved.append(self.fills.after(lambda: self.api.save_as(path))), bool(check)) as board:
            if not filled:
                before, was = board.get_as_string(), board.get_zones()
                board.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=LONG)
                now = board.get_as_string()
                stale = now != before and (rings(now) != rings(before) or not same_copper(was, board.get_zones()))
            if check:
                check(board)
        if not stale:
            self.fills.note(saved[0][1])
        return stale

    @contextlib.contextmanager
    def aside(self, save, home=False):
        """kicad-python's Board of a copy, which `save` writes to the path it is given, in a KiCad without a window that ends with the block. home: with all that a rule check reads"""
        with tempfile.TemporaryDirectory(prefix='kc-') as d:
            path, aside = f'{d}/{os.path.basename(self.session.project)}.kicad_pcb', f'{d}/.aside'
            os.mkdir(aside)
            save(path)
            if home:
                as_at_home(self.session, d)
            with end_with_us(), opened_aside(path, aside, home) as board:
                if variant := self.api.get_current_variant():
                    board.set_current_variant(variant)
                yield board

    @unbroken()
    def refill(self, join=False, stale=None):
        """Fills all zones anew if that changes anything, and tells whether it did. An edit does that for those it touches: this is for
        after `sync` and for what the person left to do. `join`: `undo` takes it back together with what `kc` did before. `stale`: what `outdated` said."""
        if not (self.outdated() if stale is None else stale):
            return False
        self.writable()
        step = str(uuid.uuid4())
        with self.session.steps.under_way(self, step, 'Fill Zone(s)', join):
            _, basis = self.fills.after(lambda: self.api.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=LONG, commit_id=KIID(value=step)), step)
        if not self.session.headless and step not in [c.id.value for c in self.api.get_unsaved_changes().changes]:
            raise Busy('the person cancelled the fill')
        self.fills.note(basis)
        self.session.steps.add(self, step, 'Fill Zone(s)', join)
        return True

    def fill_first(self, check=None):
        """For what judges or draws the copper: fills the zones if they are out of date, as KiCad's own dialogs do. Returns lines to tell. check: as for `outdated`"""
        try:
            if self.read_only():
                return ['WARNING: zones are not as this KiCad fills them, and the board is read-only: what is said or drawn of them can be '
                        'wrong'] if self.outdated() else []
            return ['(zones were out of date: filled anew)'] if self.refill(join=True, stale=self.outdated(check)) else []
        except Busy as e:
            return [f'WARNING: zones may be out of date, so this can be wrong about them: {e}']

    def no_net(self):
        """Tracks, vias and copper zones without a net."""
        return [i for i in [*self.api.get_tracks(), *self.api.get_vias(), *(z for z in self.api.get_zones() if not z.is_rule_area())]
                if not (i.net and i.net.name)]

    def drc(self, parity=False, show=False):
        """The markers of KiCad's rule check of the board as it stands, its zones filled up to date, and lines to tell about that. `show`: they
        take the place of those in the person's editor. Else a copy is checked, as the person's window stands still during a check; not if it is to be compared
        with a schematic that isn't on disk as it is in the editor."""
        if not (self.session.headless or show or self.read_only() or parity and (not self.session.sch or self.session.sch.modified())):
            found = []
            told = self.fill_first(lambda copy: found.append(copy.run_drc(test_schematic_parity=parity, report_only=True)))
            if found:  # else the person is at something
                return found[0], told
        told = self.fill_first()
        proven = self.fills.proven()
        markers, basis = self.fills.after(lambda: self.api.run_drc(test_schematic_parity=parity, report_only=not show))
        if proven:  # a check changes the board's revision, but nothing else
            self.fills.note(basis)
        if show:
            self.left_markers(bool(markers))
        return markers, told

    def in_library(self, parts):
        """{'library:name': the library's footprint} of these parts, if there is one"""
        names, found = {}, {}
        for library, _, name in {p.lib.partition(':') for p in parts}:
            names.setdefault(library, []).append(name)
        for library in names:  # a request for each: KiCad reads all files of a library anew for it, and the person's window stands still meanwhile
            command = GetItemsFromLibrary(type=LibraryType.LT_FOOTPRINT, document=self.api.document)
            for name in names[library]:
                command.item_ids.add(library_nickname=library, entry_name=name)
            with contextlib.suppress(ApiError):  # it has none of them: `sync` says
                found |= {f'{library}:{i.id.name}': i for i in map(unwrap, self.session.client._client.send(command, GetItemsResponse).items)}
        return found

    def differing(self, known=()):
        """References of the parts whose footprint is not the library's any more: other pads (number, sizes, drill, and where, on the front),
        3D models, or number of shapes. KiCad's `lib_footprint_mismatch` of `kc drc` says it exactly, but only after a whole check. known: what `in_library` has given just now"""
        def key(footprint, front):
            items, models = footprint.items, footprint.models
            pads = sorted((p.number, tuple(sorted((round(mm(l.size)[0], 3), round(mm(l.size)[1], 3)) for l in p.padstack.copper_layers)),
                           tuple(round(v, 3) for v in mm(p.padstack.drill.diameter)), PadType.Name(p.pad_type), *([tuple(round(v, 3) for v in mm(p.position))] if front else []))
                          for p in items if isinstance(p, Pad))
            return pads, sum(isinstance(i, BoardShape) for i in items), sorted((m.filename, str(m.offset), str(m.scale), str(m.rotation)) for m in models)
        found, parts = [], self.parts()
        library = dict(known) | self.in_library([p for p in parts if p.lib not in known])
        for p in parts:
            front = p.side == 'front'
            if p.lib in library and key(p.item.definition, front) != key(library[p.lib], front):
                found.append(p.ref)
        return found

    def _relink(self, dry_run):
        """The footprints whose symbol was taken to another sheet: it kept its id, but a footprint knows it by the ids of its sheets, too, and KiCad's update
        would take it for another part. They get the new path. KiCad knows a part of several units by those on the sheet with the lowest
        page number that has any. Returns the references."""
        where, first, moved = {}, {}, {}
        for p in sorted(self.session.sch.parts(), key=lambda p: natural(p.sheet.page_number)):
            where.setdefault(p.item.id.value, []).append(p)
            path = sheet_key(p.sheet)[1:]
            if first.setdefault(p.ref, (path, []))[0] == path:
                first[p.ref][1].append(p.item.id.value)
        for f in self.parts():
            path = tuple(i.value for i in f.item.proto.symbol_path.path)
            if path and len(now := where.get(path[-1], [])) == 1 and now[0].ref == f.ref and not f.item.attributes.not_in_schematic:
                sheet, units = first[f.ref]
                if path[:-1] != sheet or path[-1] not in units:
                    moved[f.ref] = f, (*sheet, path[-1] if path[-1] in units else units[0])
        if moved and not dry_run:
            with self.edit('Follow symbols to their sheets') as e:
                for f, path in moved.values():
                    del f.item.proto.symbol_path.path[:]
                    for i in path:
                        f.item.proto.symbol_path.path.add(value=i)
                    e.update(f.item)
        return [*moved]

    @unbroken()
    def sync(self, dry_run=False, by_reference=False, verbose=False, anew=False, keep=False):
        """KiCad's "Update PCB from Schematic", both as they stand in the editors. Returns (what changed, in KiCad's words; the new
        footprints' references; what it could not do, one line each, or [] if it all went through). What KiCad reports of the parts
        it adds (fields, pins, metadata) is counted in one line, unless `verbose`: what it does to parts that were there stays in full.
        Nothing is done if footprints would be deleted and added anew with the same reference and footprint, or come a second time
        beside one that is marked 'not in schematic', unless `anew`. `keep`: the parts that are there keep their groups and the
        attributes of ATTRIBUTES, which are the symbols' else."""
        unlinked, doubled = 'LINK LOST: ', "MARKED 'NOT IN SCHEMATIC': "
        if not (dry_run or anew) and (first := [l for l in self.sync(True, by_reference)[0] if l.startswith((unlinked, doubled))]):
            raise Problem('nothing changed. ' + ' '.join(first))
        if not dry_run:
            self.writable()
        moved = [] if by_reference else self._relink(dry_run)
        parts = self.parts()
        before = {p.ref for p in parts}
        had, groups = {p.item.id.value: own_of(p) for p in parts}, self.api.get_groups()
        grouped = lambda groups: {i.value for g in groups for i in g.proto.items}
        lost_classes = net_classes_left(self.api.get_project(), {str(q): q.net for p in parts for q in p.pads},
                                        {str(q): n for n, pins in self.session.sch.net_pins().items() for q in pins})
        settings = ForwardAnnotationSettings()
        settings.match_mode = AnnotationMatchMode.AMM_REFERENCE if by_reference else AnnotationMatchMode.AMM_UUID
        settings.dry_run = dry_run
        settings.delete_extra_footprints = settings.update_footprints = settings.update_fields = True
        settings.transfer_groups = not keep
        with tidied(lambda: os.write(2, b'kc: KiCad was at the update of the board and may still make it: `kc status` tells\n')):
            result = self.session.client.update_board_from_schematic(settings, self.api.document, self.session.sch.api.document)
        lines = [l for l in dict.fromkeys(result.report.splitlines()) if l.strip() and not l.startswith(('Processing', 'Total'))]
        attributes, regrouped = {}, []  # (came on, name): references; references
        errors = result.error_count
        if moved:  # in a dry run KiCad takes each for a part that goes and one that comes
            cannot = lambda l: l.startswith('Cannot add ') and l.split()[2] in moved  # its library is not there: it isn't needed
            errors -= sum(map(cannot, lines))
            lines = [l for l in lines if not cannot(l) and not (
                (m := re.match(r'(?:Remove unused footprint|Cannot remove unused footprint|Add|Remove) (\S+?)\.?(?: \(|$| from group)', l)) and m[1] in moved)]
            lines.insert(0, f'{len(moved)} parts are on another sheet now, their footprints stay as they are: {" ".join(sorted(moved, key=natural)[:30])}' + ' ...' * (len(moved) > 30))
        if not verbose:  # pads and copper of nets that only have another name: a line for all
            names = {l: m.groups() for l in lines if (m := re.fullmatch(r'Reconnect(?:ed)? (?:\S+ pin \S+|\d+ tracks and shapes|via) from (.*) to (.*)\.', l))}
            known, pairs = set(self.session.sch.nets(fresh=True).values()), set(names.values())
            one = lambda k, name: sum(p[k] == name for p in pairs) == 1
            renamed = {(a, b) for a, b in pairs if a not in known and one(0, a) and one(1, b)}
            unknown = {f'Via connected to unknown net ({a}).' for a, _ in renamed}  # only in a dry run: the new one is not there yet
            unused = {f'Removed unused net {a.replace("/", "{slash}") if not a.startswith("/") else a}.' for a, _ in renamed}
            lines = [l for l in lines if names.get(l) not in renamed and l not in unused and not (dry_run and l in unknown)]
            if renamed:
                some = sorted(renamed, key=lambda p: natural(p[0]))
                lines.append(f'{len(some)} net{"s have" * (len(some) > 1) or " has"} another name, pads and copper with it: ' + ', '.join(f'{a} -> {b}' for a, b in some[:12]) + ' ...' * (len(some) > 12))
            for l in list(lines):
                if (m := re.match(r"(Add|Remove)(?:ed|d)? (\S+) '(.*)' (?:fabrication )?attribute\.$", l)) and m[3] in ATTRIBUTES:
                    attributes.setdefault((m[1] == 'Add', m[3]), []).append(m[2])
                elif m := re.match(r"Removed? (\S+) from group '.*'\.$", l):
                    regrouped.append(m[1])
                else:
                    continue
                lines.remove(l)
            # KiCad's wordings (board_netlist_updater.cpp), "Add" in a dry run and "Added" in a real one: VERB[d] REF what...; REF is first
            add = lambda l: re.match(r'Add(?:ed)? (\S+) \(footprint', l)
            new_ref = {m[1] for l in lines if (m := add(l))}
            of = lambda l: (m := re.match(r'(?:Add|Update|Connect|Reconnect|Disconnect|Remove|Change)(?:ed|d)? (?:REF\*\* reference designator to )?(\S+?)\.?(?: |$)', l)) and m[1]
            nets = [m[1] for l in lines if (m := re.match(r'Add(?:ed)? net (.*)\.$', l))]
            routine = [l for l in lines if not add(l) and of(l) in new_ref]
            filed = [l for l in lines if re.match(r'Update(?:d)? \S+ (sheetname|sheetfile|unit metadata)', l) and l not in routine]
            adds = [l for l in lines if add(l)]
            lines = [l for l in lines if l not in routine and l not in filed and l not in adds and not re.match(r'Add(?:ed)? net ', l)]
            lines += adds
            if nets:
                lines.append(f'{len(nets)} new nets: {" ".join(nets[:30])}{" ..." if len(nets) > 30 else ""}')
            if routine:
                lines.append(f'{len(routine)} lines about the fields and pins of the new parts left out, `--verbose` has them')
            if filed:
                lines.append(f'{len(filed)} lines of sheet names and unit metadata of parts that were there left out, `--verbose` has them')
        listed = lambda refs: ' '.join(sorted(refs, key=natural)[:40]) + f' and {len(refs) - 40} more' * (len(refs) > 40)
        kept = keep and not dry_run
        for (on, name), refs in attributes.items():
            if keep:
                lines.append(f"kept as on the board: '{name}' is {'not ' * on}on {listed(refs)}, unlike on the symbol{'s' * (len(refs) > 1)}")
            elif on:
                lines.append(f"'{name}' {'would be' if dry_run else 'was'} put on {listed(refs)}: the symbols have it")
            else:
                lines.append(f"'{name}' {'would come' if dry_run else 'came'} off {listed(refs)}: the symbols don't have it")
        if not dry_run:
            now, left = self.parts(), self.api.get_groups()
            if not verbose and not keep:  # KiCad names none of those that go because their group, one short, is dissolved
                out = grouped(groups) - grouped(left)
                regrouped = list(dict.fromkeys(regrouped + [p.ref for p in now if p.item.id.value in out]))
        if regrouped:
            its = 'its group' if len(regrouped) == 1 else 'their groups'
            lines.append(f"{listed(regrouped)} {'would leave' if dry_run else 'left'} {its}: the groups are the schematic's")
        if not dry_run:
            if keep:
                changed = [(p, was) for p in now if (was := had.get(p.item.id.value)) and was[0] != own_of(p)[0]]
                if changed:
                    with self.edit("Keep the board's attributes") as e:
                        for p, was in changed:
                            for attribute, value in zip(ATTRIBUTES.values(), was[0]):
                                setattr(p.item.attributes, attribute, value)
                            e.update(p.item)
                    lines.append('the attributes were put back in an undo step of their own: to take the sync back, `kc undo` twice')
            texts = {}  # field: references
            for p in now:
                if was := had.get(p.item.id.value):
                    for field, text in own_of(p)[1].items():
                        if field in was[1] and was[1][field] != text:
                            texts.setdefault(field, []).append(p.ref)
            for field, refs in texts.items():
                lines.append(f"the field {field} of {listed(refs)} has the symbol's text now")
            if gone := len(groups) - len(left):
                lines.append(f'{gone} group{"s" * (gone > 1)} of the board {"are" if gone > 1 else "is"} gone')
        if (attributes or regrouped) and not keep:
            lines.append("`kc sync --keep` leaves the board's attributes and groups as they are" if dry_run else
                         "to have the board's attributes and groups: `kc undo`, then `kc sync --keep`")
        lines += lost_classes
        if errors:
            lines.append(f'{errors} errors')
        if result.copper_net_changed_count:
            lines.append(f'{result.copper_net_changed_count} tracks, vias and zones went to another net with their pads')
        if result.copper_net_lost_count:
            lines.append(f'WARNING: {result.copper_net_lost_count} of them have NO NET now: give them one, `e.assign(pcb.no_net(), NET)`, or remove them')
        if result.commit_id.value:
            self.session.steps.add(self, result.commit_id.value, 'Update Netlist')
        removed = {m[1] for l in lines if (m := re.match(r'Removed? unused footprint (\S+)\.$', l))}
        there = {(p.ref, p.lib) for p in parts}
        if same := sorted({m[1] for l in lines if (m := re.match(r"Add(?:ed)? (\S+) \(footprint '(.*)'\)", l)) and m[1] in removed and (m[1], m[2]) in there}, key=natural):
            if dry_run and not by_reference:
                lines.insert(0, f'{unlinked}{" ".join(same[:20])}' + f' and {len(same) - 20} more' * (len(same) > 20) + ' would be deleted and added anew, beside the board, though reference and footprint stay the same. `kc sync --by-reference` keeps them where they are and links them again; `--anew` if they are other parts')
        marked = {m[1] for l in lines if (m := re.match(r"Found a footprint matching (\S+), but the footprint's 'Not in schematic'", l))}
        if twice := sorted({m[1] for l in lines if (m := re.match(r'Add (\S+) \(footprint', l)) and m[1] in marked}, key=natural):
            ref = twice[0]
            lines.insert(0, f"{doubled}{listed(twice)} on the board and in the schematic: a second footprint of each would be added beside the "
                         f"board. If the footprint on the board is that part, take the mark off it and sync (`with pcb.edit('In the schematic') "
                         f"as e: p = pcb.part('{ref}'); p.item.attributes.not_in_schematic = False; e.update(p.item)`); if it stands apart, "
                         "set 'exclude from board' on the symbol; `--anew` adds the second one all the same")
        failed = [f'{m[1]}: {m[2]}' for l in lines if (m := re.match(r'Cannot add (\S+) \((.*)\)\.?$', l))]
        return lines, sorted({p.ref for p in self.parts()} - before, key=natural), failed


class Reading:
    """What blocks read of the board: once for all of a script, as long as the board stays the same; after a change only what is another now is made anew, as to make
    kicad-python's objects of KiCad's answers takes far longer than to ask. For `Room` it stands for the board: what it does not have is the API's."""

    def __init__(self, document, before=None, changed=()):
        """before: an older Reading, its objects of the items with these ids aside"""
        self.pcb, self.revision = document, document.api.revision()  # first: a change from here on makes it out of date
        self.room = None  # (the Room, of what state, what of it KiCad has not got), see `BoardEdit._room`
        self._pads, self._hulls, self._squares = {}, {}, {}  # by id() of a part; by net
        self._got, self._nets, self._classes = {}, None, {}
        self._known = {(m.type_url, m.value): i for items in before._got.values() for i in items if i.id.value not in changed for m in [i._as_read]} if before else {}
        self._wrapped = {id(p.item): (p, before._pads.get(id(p)), before._hulls.get(id(p))) for p in before.__dict__.get('parts', ())} if before else {}

    def __getattr__(self, name):
        return getattr(self.pcb.api, name)

    def _items(self, *types):
        if types not in self._got:
            command = GetItems(types=types)
            command.header.document.CopyFrom(self.pcb.api.document)
            found = self.pcb.api.client.send(command, GetItemsResponse).items
            self._got[types] = [self._known.get((m.type_url, m.value)) or self.pcb.api._item_from_message(m) for m in found]
        return self._got[types]

    get_footprints = lambda self: self._items(KiCadObjectType.KOT_PCB_FOOTPRINT)
    get_tracks = lambda self: self._items(KiCadObjectType.KOT_PCB_TRACE, KiCadObjectType.KOT_PCB_ARC)
    get_vias = lambda self: self._items(KiCadObjectType.KOT_PCB_VIA)
    get_pads = lambda self: self._items(KiCadObjectType.KOT_PCB_PAD)
    get_shapes = lambda self: self._items(KiCadObjectType.KOT_PCB_SHAPE)
    get_text = lambda self: self._items(KiCadObjectType.KOT_PCB_TEXT, KiCadObjectType.KOT_PCB_TEXTBOX)
    tracks, vias = property(get_tracks), property(get_vias)

    @functools.cached_property
    def parts(self):
        out = []
        for i in self.get_footprints():
            p, pads, line = self._wrapped.get(id(i)) or (Footprint(i), None, None)
            out.append(p)
            if pads:
                self._pads[id(p)] = pads
            if line:
                self._hulls[id(p)] = line
        return self.pcb.parts(out)

    def net(self, name):
        self._nets = self._nets or {n.name for n in self.get_nets()}
        return match_net(name, self._nets)

    def net_class(self, name):
        if name not in self._classes:
            net = Net()
            net.name = name
            self._classes[name] = self.get_netclass_for_nets(net)[name]
        return self._classes[name]

    @functools.cached_property
    def zones(self):
        """Those of copper, for their outlines"""
        with self.pcb.fills.outlines():
            return [z for z in self.get_zones() if not z.is_rule_area() and z.net]

    @functools.cached_property
    def ends(self):
        """[(a track's id, which end, x, y, layer)]"""
        return [(t.id.value, e, *mm(getattr(t, e)), t.layer) for t in self.tracks for e in ('start', 'end')]

    @functools.cached_property
    def nets(self):
        """{net: [its tracks and vias]}"""
        out = collections.defaultdict(list)
        for i in (*self.tracks, *self.vias):
            out[i.net.name].append(i)
        return out

    def squares(self, net):
        """`by_squares` of the net's tracks and vias"""
        if net not in self._squares:
            self._squares[net] = by_squares(self.nets.get(net, ()))
        return self._squares[net]

    def pads(self, part):
        """[(at, reach, net, layers)] of a part of these, as it was read"""
        if id(part) not in self._pads:
            self._pads[id(part)] = pads_of(part)
        return self._pads[id(part)]

    def hull(self, part):
        if id(part) not in self._hulls:
            self._hulls[id(part)] = part.hull()
        return self._hulls[id(part)]

    def after(self, edit):
        """What there is to read after a block: the same, what that one has changed as it was, or, if the board is another now, by it or by anybody, that"""
        changed = {i.id.value for i in (*(i for _, i in (*edit.touched.values(), *edit.updated.values(), *edit.removed.values())), *(p.item for p in edit._flips))} - {''}
        if self.pcb.api.revision() != self.revision:
            return Reading(self.pcb, self, changed)
        again = lambda items: [self._item_from_message(i._as_read) if i.id.value in changed else i for i in items]
        if parts := self.__dict__.get('parts'):
            for p in parts:
                if p.item.id.value in changed:
                    self._pads.pop(id(p), None), self._hulls.pop(id(p), None)
            self.parts = [p if p.item.id.value not in changed else Footprint(*again([p.item])) for p in parts]
        for types, items in self._got.items():
            if any(i.id.value in changed for i in items):
                self._got[types] = again(items)
                if any(isinstance(i, COPPER) for i in items):
                    self._squares = {}
                    self.__dict__.pop('ends', None), self.__dict__.pop('nets', None)
        if any(z.id.value in changed for z in self.__dict__.get('zones', ())):
            self.zones = again(self.zones)
        self.room = edit._around
        return self


class BoardEdit(Edit):
    """What can be done inside `with pcb.edit(...) as e`. A point is `'U2.1'` (a pad) or (x, y) in mm."""

    def __init__(self, document, message, clean=False, allow=(), read=None):
        super().__init__(document, message)
        if allow and not clean:
            raise Problem('`allow=` goes with `clean=True`: without that nothing is refused')
        self._clean, self._allow = clean, [allow] if isinstance(allow, str) else list(allow)
        self.against = []  # a Reason (room.py) for each thing that speaks against the block
        self._over = []  # (a part that it moves, one that this overlaps)
        self._placed, self._named = set(), set()  # ids of the parts that it puts somewhere, also where they are; of the pads that it names
        self.read = read or Reading(document)
        self._every = list(self.read.parts)  # some have no reference, or one twice
        self._parts = {p.ref: p for p in self._every}
        self._flips, self._to_back = [], []  # to_back: new ones of `part`, which are made on the front
        self._left = {}  # part's id: (reference, its pads as they were, take along what hangs there)
        self._tracks = self.read.tracks
        calllog.note(tracks=len(self._tracks))
        self._gone = set()  # ids of what is deleted
        self._by_script = {}  # id: (track or via that the script itself deleted or changed, whether deleted), see _told_copper
        self._around = self.read.room  # see _room
        self._sizes = {}  # those that `_new_via` took from a net class, or gave to many at once: {(net, diameter, drill): a via of it}
        self._texts = None  # the texts of their own, once `text` has read them

    def repeat(self, src, dst, at, angle, margin=1.0, same_nets=False):
        """A group placed and routed once, again: the parts `dst` take the places of `src` (same order, same pad numbers), the group turned to
        `angle` (that of its first part) with its first part at `at`, and the tracks and vias of the group's own nets are copied: those whose
        name is another in the copy. `same_nets`: of nets of one name in both too. All such copper in the group's box, `margin` wide, is
        taken; arcs, zones and what lies outside are not."""
        board = self.document
        a = self._part(src[0])
        turn = math.radians(angle - a.angle)
        P = lambda p: (at[0] + (p[0] - a.at[0]) * math.cos(turn) + (p[1] - a.at[1]) * math.sin(turn),
                       at[1] - (p[0] - a.at[0]) * math.sin(turn) + (p[1] - a.at[1]) * math.cos(turn))
        nets, boxes = {}, []
        for s, d in zip(src, dst, strict=True):
            ps, pd = self._part(s), self._part(d)
            boxes.append(ps.box())
            for x in ps.pads:
                if x.net:
                    nets[x.net] = next(q for q in pd.pads if q.number == x.number).net
            self.move(d, to=P(ps.at), angle=(ps.angle + angle - a.angle) % 360)
        x1, y1 = (min(b[i] for b in boxes) - margin for i in (0, 1))
        x2, y2 = (max(b[i] for b in boxes) + margin for i in (2, 3))
        inside = lambda p: x1 <= p[0] <= x2 and y1 <= p[1] <= y2
        wanted = lambda n: n in nets and (same_nets or nets[n] != n)
        refs = {p.ref if isinstance(p, Footprint) else p for p in (*src, *dst)}
        foreign = [f'{p} ({p.net})' for q in board.parts() if q.ref not in refs for p in q.pads if wanted(p.net) and inside(p.at)]
        named = {n.name: n for n in board.api.get_nets()}
        made = 0
        for t in board.api.get_tracks():
            if wanted(t.net.name) and inside(mm(t.start)) and inside(mm(t.end)):
                c = Track()
                c.proto.CopyFrom(t.proto)
                c.proto.ClearField('id')
                c.start, c.end = vec(P(mm(t.start))), vec(P(mm(t.end)))
                c.net = named[nets[t.net.name]]
                self.create(c, say=False)
                made += 1
        for v in board.api.get_vias():
            if wanted(v.net.name) and inside(mm(v.position)):
                c = Via()
                c.proto.CopyFrom(v.proto)
                c.proto.ClearField('id')
                c.position = vec(P(mm(v.position)))
                c.net = named[nets[v.net.name]]
                self.create(c, say=False)
                made += 1
        self.changes.append(f'+ {made} tracks and vias of the group at {at[0]:g},{at[1]:g}, {angle:g} degrees')
        if foreign:
            self.changes.append(f"! pads of these nets that are not the group's, in its box: {', '.join(foreign[:9])}. Copper that leads to them is copied too")

    def _part(self, ref):
        if isinstance(ref, Footprint):
            for k, p in enumerate(self._every):
                if p.item.id.value == ref.item.id.value and p.item is not ref.item:  # read by the script itself: what is judged has to be what is changed
                    self._every[k] = ref
                    if self._parts.get(p.ref) is p:
                        self._parts[p.ref] = ref
            return ref
        if ref not in self._parts:
            raise Problem(f'no {ref} on the board')
        return self._parts[ref]

    def _pad(self, name):
        ref, _, number = name.partition('.')
        for p in self._part(ref).pads:
            if p.number == number:
                self.relies_on(p)
                self._named.add(p.id)
                return p
        raise Problem(f'{ref} has no pad {number!r}')

    def _point(self, p):
        return self._pad(p).at if isinstance(p, str) else mm(p.position) if isinstance(p, Via) else (p[0], p[1])

    def delete(self, item, scope=None, say=True):
        """The report tells which tracks and vias go, by net, unless `say` is False: for calls that tell it themselves"""
        super().delete(item, scope)
        self._gone |= {item.id.value} - {''}  # none: made in this block
        self._note(item, True, say)

    def _note(self, item, gone, say):
        if isinstance(item, COPPER) and item.id.value:
            self._by_script.pop(item.id.value, None)
            if say:
                self._by_script[item.id.value] = item, gone

    def _edges(self):
        """The board's edge as the block leaves it so far"""
        made = {id(i): i for _, i in (*self.new.values(), *self.created) if getattr(i, 'layer', None) == BoardLayer.BL_Edge_Cuts}
        return [i for i in self.document.edges() if i.id.value not in self._gone] + list(made.values())

    def _room(self):
        """What is on the board as the block leaves it so far (room.py)"""
        from .room import Room
        changed = [i for _, i in (*self.touched.values(), *self.updated.values()) if i.id.value not in self._gone]
        made = [i for _, i in (*self.new.values(), *self.created)]
        parts = [p.item for p in self._every if p.item.id.value not in self._gone]
        moved = {p.id.value for p in parts if any(p is i for i in changed)}
        redrawn = [i for i in changed if i.id.value not in moved]
        state = self._gone | {i.id.value for i in redrawn}, [(p.id.value, *mm(p.position), p.orientation.degrees) for p in parts if p.id.value in moved], \
            {p.item.id.value for p in self._flips}, [i.proto.SerializeToString() for i in redrawn + made]
        room, known, had = self._around or (None, None, ())
        if room and self._around is self.read.room:  # that of the block before this one: without what that made
            if all(isinstance(i, COPPER) for i in (*had, *redrawn, *made)):
                theirs = {id(i) for i in had}
                room.entries.without(theirs)
                room.made = {id(i) for i in made}
                for i in redrawn + made:
                    room.add(i)
                known = *known[:3], state[3]
            else:
                room = None
        if room and (known[0], *known[2:]) == (state[0], *state[2:]):  # parts only, moved since, or read anew
            other = {i for i, *_ in {*state[1]} ^ {*known[1]}} | {p.id.value for f, p in zip(room.footprints, parts) if f is not p}
            if all([room.shift(p) for p in parts if p.id.value in other]):
                known = state
        if not room or known[:3] != state[:3] or known[3] != state[3][:len(known[3])] or not all(isinstance(i, (Track, ArcTrack, Via)) for i in (redrawn + made)[len(known[3]):]):
            with self.document.fills.outlines():  # `Room.fills` reads them anew
                room = Room(self.read, parts, moved, state[2], state[0], redrawn + made)
        else:
            for i in (redrawn + made)[len(known[3]):]:
                room.add(i)
        self._around = room, state, redrawn + made
        return room

    def part(self, lib, ref, at, angle=0, side='front', value=None):
        """Puts a footprint of the library ('Fiducial:Fiducial_1mm_Mask2mm') on the board that no symbol stands for: fiducials, mounting holes, logos. It is marked
        "not in schematic", so that `kc sync` leaves it alone; its pads have no net. What has a symbol comes by `kc sync`."""
        if ref in {p.ref for p in self._every}:
            raise Problem(f'there is a {ref} already')
        try:
            made = self.document.session.client.get_library_footprint(lib, self.document.api._doc)
        except ApiError as e:
            raise Problem(f'{lib}: {e}') from None
        i = FootprintInstance()
        i.proto.id.value = str(uuid.uuid4())
        i.proto.definition.CopyFrom(made.proto)
        i.proto.attributes.CopyFrom(made.proto.attributes)
        i.proto.reference_field.CopyFrom(made.proto.reference_field)
        i.proto.value_field.CopyFrom(made.proto.value_field)
        i.definition.items = made.items
        i.position, i.layer, i.orientation = vec(self._point(at)), self.document.layer('F.Cu'), Angle.from_degrees((180 - angle) % 360 if side == 'back' else angle)  # flipping mirrors it
        i.reference_field.text.value, i.attributes.not_in_schematic = ref, True
        if value is not None:
            i.value_field.text.value = value
        self.changes.append(f'+ {ref} ({lib}) at {mm(i.position)[0]:g},{mm(i.position)[1]:g} {angle:g}° {side}')
        self.create(i, say=False)
        if side == 'back':
            self._to_back.append(i)
        return i

    def move(self, ref, to=None, by=None, near=None, angle=None, stubs=False, pad=None, of=None):
        """Moves a part: `to` a point, `by` (dx, dy), or to the free place `near`est a point; turns it to `angle`.
        `pad='3'`: it is that pad that goes to the point, or by (dx, dy); with an `angle` alone it stays where it is, the part turns about it.
        Tracks stay where they are: what then hangs loose is told or, with `stubs`, removed. Says what it overlaps when the block ends. A list of
        parts moves them together `by` (dx, dy) (and turns each to `angle`). `of='U3'`: `to` and `angle` are as seen from that part, unturned and from its origin:
        so a cell round a chip is written down once and lies right however the chip does."""
        if of is not None:
            if to is None or isinstance(to, str) or by is not None or near is not None or isinstance(ref, (list, tuple)):
                raise Problem('of= goes with one part and to=(x, y), as seen from that part')
            base, turned = self._part(of).item, self._part(of).turned
            if turned or self._part(of).side != self._part(ref).side:
                raise Problem(f'{ref} and {of} are on two sides: e.flip first, in a block of its own')
            to, angle = in_board(base, vec(to)), (base.orientation.degrees + (angle or 0)) % 360
        if isinstance(ref, (list, tuple)):
            if to is not None or near is not None or pad is not None:
                raise Problem('several parts move together `by=(dx, dy)`: not `to`, `near` or `pad`')
            return [self.move(r, by=by, angle=angle, stubs=stubs) for r in ref]
        part = self._part(ref)
        self._placed.add(part.item.id.value)
        self._leave(part, stubs)
        joined = self._ends_at(part)
        pad = self._pad(f'{part.ref}.{pad}') if pad is not None else None
        here = pad.at if pad else part.at
        if near is not None:
            place, dearer = self._free(part, near, part.angle if angle is None else angle, pad)
            to = place
        if angle is not None:
            part.item.orientation = Angle.from_degrees(mirrored(angle) if part.turned else angle)
        if by is not None:
            to = here[0] + by[0], here[1] + by[1]
        if pad and to is None and angle is not None:
            to = here
        if to is not None:
            to = self._point(to)
            if pad and near is None:  # where the origin must lie for the pad to lie at `to`, the part turned as it is to be
                at = PadOf(part, pad.item).at
                to = to[0] - at[0] + part.at[0], to[1] - at[1] + part.at[1]
            part.item.position = vec(to)
        super().update(part.item)
        self.changes.append(f'{part.ref} to {part.at[0]:g},{part.at[1]:g} {part.angle:g}°' +
                            (f', pad {pad.number} at {PadOf(part, pad.item).at[0]:g},{PadOf(part, pad.item).at[1]:g}' if pad else '') +
                            (f', {place.spot.gap:.2f} mm from {near if isinstance(near, str) else "there"}' if near is not None else ''))
        if near is not None and dearer:
            self.changes.append(dearer)
        self.changes.append(part)  # what it overlaps is judged when the block ends, as parts may change places in it
        loose = joined - self._ends_at(part)
        if loose:
            self.changes.append(f'  {len(loose)} track ends that were on its pads are not any more')
        return part

    def text(self, ref, to=None, by=None, angle=None, visible=None, field='reference', free=False, words=None, size=None, thickness=None,
             remove=False):
        """Texts. `ref`: parts, by reference, 'R*' or a list: their 'reference' or 'value' (`field`), or 'texts', those drawn in the footprint
        (of these only `size`, `thickness` and `angle`). Or texts of their own: by their
        words ('rev*'), by the place (x, y) of one, or as read from `pcb.api`. `to` a point (one text) or `by` (dx, dy), `angle`, `visible`,
        `size` mm high, the line then 0.15 of it unless `thickness` says. `free`: a part's text to the first place round the part where it covers no pad, courtyard or other text (told if
        there is none: it stays; parts moved in the same block count where they were). Texts of their own also: `words`, `remove`."""
        def own():
            if self._texts is None:
                self._texts = [(t.value, mm(t.top_left if hasattr(t, 'top_left') else t.position), t) for t in self.document.api.get_text()]
            return self._texts
        found, texts = text_targets(ref, lambda: self._every, own)
        name = field.lower()
        if found and name not in ('reference', 'value', 'texts'):
            raise Problem(f"a part's texts are 'reference', 'value' and 'texts' (those drawn in its footprint), not {field!r}")
        if found and name == 'texts' and (to is not None or by is not None or visible is not None or free):
            raise Problem("of a footprint's own texts only `size`, `thickness` and `angle`")

        def styled(attributes):
            if size is not None:
                attributes.size = vec((size, size))
            if size is not None or thickness is not None:
                attributes.stroke_width = round((size * 0.15 if thickness is None else thickness) * 1e6)
            if angle is not None:
                attributes.angle = angle
        if to is not None and len(found) + len(texts) > 1:
            raise Problem(f'`to` is for one text, these are {len(found) + len(texts)}: `by`')
        if found and (words is not None or remove):
            raise Problem("the words of a part's text are the schematic's (`e.set`, `kc sync`); `visible=False` hides one")
        if texts and (visible is not None or free):
            raise Problem('a text of its own cannot be hidden (`remove=True`), and `free` is for the texts of parts')
        same, changes = 0, len(self.changes)
        for part in found if name == 'texts' else ():
            items = list(part.item.definition.items)
            drawn = [i for i in items if isinstance(i, BoardText)]
            before = [i.proto.SerializeToString() for i in drawn]
            for text in drawn:
                styled(text.attributes)
            if [i.proto.SerializeToString() for i in drawn] == before:
                same += len(drawn)
                continue
            part.item.definition.items = items
            self.update(part.item)
            self.changes.append(f'{len(drawn)} text{"s" * (len(drawn) > 1)} in the footprint of {part.ref}')
        for part in found if name != 'texts' else ():
            field = part.item.reference_field if name == 'reference' else part.item.value_field

            def state():
                attributes = field.text.attributes
                return in_board(part.item, field.text.position), attributes.angle, attributes.size.x, attributes.stroke_width, field.visible
            before, target = state(), to
            if free:
                target = self._free_text(part, field)
                if target is None:
                    self.changes.append(f'{part.ref}: no room for its {name}, left where it is')
                    continue
            if by is not None:
                target = before[0][0] + by[0], before[0][1] + by[1]
            if target is not None:
                field.text.position = from_board(part.item, self._point(target))
            styled(field.text.attributes)
            if visible is not None:
                field.visible = visible
            if state() == before:
                same += 1
                continue
            self.update(part.item)  # never the field alone: KiCad would read its position in another frame
            x, y = in_board(part.item, field.text.position)
            self.changes.append(f'{name} {part.ref} at {x:g},{y:g}' + ('' if field.visible else ', hidden'))
        for had, at, item in texts:
            if remove:
                self.delete(item)
                self.changes.append(f'- text {had!r} at {at[0]:g},{at[1]:g}')
                continue
            box = hasattr(item, 'top_left')
            attributes = item.attributes
            state = lambda: (mm(item.top_left if box else item.position), attributes.angle, attributes.size.x, attributes.stroke_width, item.value)
            before = state()
            if words is not None:
                item.value = words
            styled(attributes)
            if by is not None or to is not None:
                dx, dy = by if by is not None else (self._point(to)[0] - at[0], self._point(to)[1] - at[1])
                for corner in ('top_left', 'bottom_right') if box else ('position',):
                    x, y = mm(getattr(item, corner))
                    setattr(item, corner, vec((x + dx, y + dy)))
            if state() == before:
                same += 1
                continue
            self.update(item)
            x, y = state()[0]
            self.changes.append(f'text {item.value!r} at {x:g},{y:g}')
        if same:
            self.changes.append(f'texts: {"nothing to change, " if len(self.changes) == changes else ""}{same} {"is" if same == 1 else "are"} so already')

    def _hulls(self):
        """Reads `_yards` and `_pads`, once a block"""
        if hasattr(self, '_yards'):
            return
        from .placeio import Part as Body
        self._yards = {}  # id: (on the back?, box, hull): the courtyard, or what is drawn of a part without one
        for o in self._parts.values():
            body = Body(o.item)
            hull = o.hull() if body.side in body.yards or not body.body else [o.on_board(vec(c)) for c in body.body]
            self._yards[o.item.id.value] = int(o.side == 'back'), around([(*c, *c) for c in hull]), hull
        self._pads = [(p.layers, (p.at[0] - r, p.at[1] - r, p.at[0] + r, p.at[1] + r)) for o in self._parts.values() for p in o.pads for r in (reach(p.item),)]

    def _free_text(self, part, field):
        """The nearest place round the part (a point, the text's middle) where a text meets no pad, courtyard or other text; None if no.
        An aslant text is taken as a square as wide as it is long."""
        extents = self.__dict__.setdefault('_extents', {})

        def room(o, f, at):
            t = Text(f.text.as_text().proto)  # KiCad says how big it is, in its font: the box of the text upright
            t.position, t.attributes.angle = Vector2.from_xy(0, 0), 0
            key = t.value, t.attributes.proto.SerializeToString()
            if key not in extents:
                extents[key] = mm(self.document.session.client.get_text_extents(t).size)
            w, h = (v + 0.1 for v in extents[key])
            turned = (o.item.orientation.degrees + f.text.attributes.angle) % 180
            w, h = (w, h) if min(turned, 180 - turned) < 1 else (h, w) if abs(turned - 90) < 1 else (max(w, h),) * 2
            return (at[0] - w / 2, at[1] - h / 2, at[0] + w / 2, at[1] + h / 2)
        self._hulls()
        back, copper = int(part.item.layer == B_CU), part.item.layer
        edge, (x1, y1, x2, y2) = self.document.outline(self._edges()), self._yards[part.item.id.value][1]
        w, h = (2 * v for v in room(part, field, (0, 0))[2:])
        s = max(w, h)
        around_it = (x1 - 1.5 - 2 * s, y1 - 1.5 - 2 * s, x2 + 1.5 + 2 * s, y2 + 1.5 + 2 * s)  # no place that is tried lies farther off
        pads = [b for on, b in self._pads if copper in on and meet(b, around_it)]
        yards = [(box, hull) for side, box, hull in self._yards.values() if side == back and meet(box, around_it)]
        texts = [(o, f, o.on_board(f.text.position)) for o in self._parts.values() for f in (o.item.reference_field, o.item.value_field)
                 if f.visible and f is not field and f.text.value and f.layer == field.layer]
        texts = [b for o, f, at in texts if around_it[0] - 20 < at[0] < around_it[2] + 20 and around_it[1] - 20 < at[1] < around_it[3] + 20
                 for b in (room(o, f, at),) if meet(b, around_it)]
        for gap in (0.1, 0.3, 0.6, 1.0):
            for side in ('top', 'bottom', 'right', 'left'):
                length = (x2 - x1 + w) if side in ('top', 'bottom') else (y2 - y1 + h)
                for k in range(int(length / 2 / 0.25) + 1):
                    for sign in ((1,) if k == 0 else (1, -1)):
                        along = sign * k * 0.25
                        c = {'top': ((x1 + x2) / 2 + along, y1 - gap - h / 2), 'bottom': ((x1 + x2) / 2 + along, y2 + gap + h / 2),
                             'right': (x2 + gap + w / 2, (y1 + y2) / 2 + along), 'left': (x1 - gap - w / 2, (y1 + y2) / 2 + along)}[side]
                        b = (c[0] - w / 2, c[1] - h / 2, c[0] + w / 2, c[1] + h / 2)
                        if edge and not (edge[0] < b[0] and edge[1] < b[1] and b[2] < edge[2] and b[3] < edge[3]):
                            continue
                        poly = [(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])]
                        if not any(meet(b, o) for o in pads) and not any(meet(b, o) for o in texts) and not any(
                                meet(b, box) and crossing(poly, hull) for box, hull in yards):
                            return (round(c[0], 3), round(c[1], 3))
        return None

    def turn_over(self):
        """Turns the whole board over, as a sheet of paper about the vertical middle line of its outline's box: every part to the other side
        at the mirrored place, tracks, vias and zones mirrored with their layers swapped (inner ones too), so the same board seen from behind. Drawings and
        texts of their own turn too, and the outline. Zones are filled anew."""
        self._check()
        box = self.document.outline()
        if box is None:
            raise Problem('no outline: it says where the middle of the board is')
        x = lambda v: 2 * (box[0] + box[2]) / 2 - v
        copper = sorted((l for l in self.document.api.get_enabled_layers() if BoardLayer.Name(l).endswith('_Cu')), key=lambda l: (l == B_CU, l))
        swap = dict(zip(copper, reversed(copper)))
        for part in self._parts.values():
            part.item.position = vec((x(part.at[0]), part.at[1]))
            self.update(part.item)
        for t in self._tracks:
            for end in ('start', 'end', 'mid'):
                if hasattr(t, end):
                    p = mm(getattr(t, end))
                    setattr(t, end, vec((x(p[0]), p[1])))
            t.layer = swap[t.layer]
            self.update(t, say=False)
        vias = self.document.api.get_vias()
        if blind := [v for v in vias if v.type != ViaType.VT_THROUGH]:
            raise Problem(f'{len(blind)} vias are blind or buried (at {places(blind)}): not turned here. Nothing was done')
        for v in vias:
            p = mm(v.position)
            v.position = vec((x(p[0]), p[1]))
            self.update(v, say=False)
        zones = self.document.api.get_zones()
        for z in zones:
            for ring in (z.outline.outline, *z.outline.holes):
                for node in ring.nodes:
                    if not node.has_point or node.has_arc:
                        raise Problem(f'a zone has arcs in its outline (at {places([z])}): not turned here. Nothing was done')
                    p = mm(node.point)
                    node.point = vec((x(p[0]), p[1]))
            z.layers = [swap[l] for l in z.layers]
            self.update(z)
        pairs = {l: next((m for m in BoardLayer.values() if BoardLayer.Name(m) == 'BL_B_' + BoardLayer.Name(l)[5:]), l) for l in BoardLayer.values()
                 if BoardLayer.Name(l).startswith('BL_F_')}
        pairs |= {b: f for f, b in pairs.items()} | swap  # silk, mask, paste, fab, courtyard, copper
        own = 0
        for i in [*self.document.api.get_shapes(), *self.document.api.get_text()]:
            i.layer = pairs.get(i.layer, i.layer)
            if isinstance(i, BoardText):
                i.position = vec((x(mm(i.position)[0]), mm(i.position)[1]))
                i.attributes.mirrored = not i.attributes.mirrored
            elif isinstance(i, BoardRectangle):
                (l, u), (r, d) = mm(i.top_left), mm(i.bottom_right)
                i.top_left, i.bottom_right = vec((x(max(l, r)), min(u, d))), vec((x(min(l, r)), max(u, d)))
            elif hasattr(i, 'center') and hasattr(i, 'radius_point'):
                for name in ('center', 'radius_point'):
                    p = mm(getattr(i, name))
                    setattr(i, name, vec((x(p[0]), p[1])))
            elif hasattr(i, 'start') and hasattr(i, 'end'):
                for name in ('start', 'mid', 'end'):
                    if hasattr(i, name):
                        p = mm(getattr(i, name))
                        setattr(i, name, vec((x(p[0]), p[1])))
            elif hasattr(i, 'polygons'):
                for polygon in i.polygons:
                    for ring in (polygon.outline, *polygon.holes):
                        for node in ring.nodes:
                            p = mm(node.point)
                            node.point = vec((x(p[0]), p[1]))
            else:
                raise Problem(f'a drawing of a kind not turned here ({type(i).__name__}): nothing was done')
            self.update(i)
            own += 1
        for part in self._parts.values():
            self._turn(part)
        self.changes.append(f'the board turned over about x = {(box[0] + box[2]) / 2:g}: {len(self._parts)} parts, {len(self._tracks)} tracks, {len(vias)} vias, '
                            f'{len(zones)} zones, {own} drawings and texts of its own')

    def flip(self, ref, stubs=False):
        """Puts a part on the other side, where it is, mirrored left to right: 30 degrees are 150 then. What follows in the block takes it as it is then: `move`, tracks
        and vias at its pads. Its texts before it."""
        self._check()
        part = self._part(ref)
        self._leave(part, stubs)
        joined = self._ends_at(part)
        self._turn(part)
        if loose := joined - self._ends_at(part):
            self.changes.append(f'{part.ref} flipped: {len(loose)} track ends that were on its pads are not any more')

    def _turn(self, part):
        part.turned = not part.turned
        self._flips = [p for p in self._flips if p is not part] + [part] * part.turned
        self._placed.add(part.item.id.value)

    def update(self, item, scope=None, say=True):
        if any(p.item is item for p in self._flips):
            raise Problem(f'{item.reference_field.text.value}: its texts, and what you change of it yourself, before e.flip, or in the next block')
        if isinstance(item, Field):  # has no id of its own to send it by; a pad or shape kicad-python refuses at the end
            raise Problem(f'the field {item.name} is in the coordinates of its footprint: update the footprint, or use e.text()')
        if isinstance(item, FootprintInstance):
            self._part(Footprint(item))
        self._note(item, False, say)
        return super().update(item, scope)

    def _ends_at(self, part):
        pads = [(at, r, layers) for at, r, _, layers in pads_of(part)]
        if not pads:
            return set()
        x1, y1, x2, y2 = around([(x - r, y - r, x + r, y + r) for (x, y), r, _ in pads])
        return {(i, e) for i, e, x, y, layer in self.read.ends if x1 < x < x2 and y1 < y < y2 and any(layer in layers and math.dist((x, y), at) < r for at, r, layers in pads)}

    def _pads_there(self, nets=None):
        """[(at, reach, net, layers)] of all pads with a net, or of these nets, as the block leaves them"""
        ours = self._as_read()
        return [q for p in self._every if p.item.id.value not in self._gone for q in (self.read.pads(p) if id(p) in ours else pads_of(p)) if q[2] and (nets is None or q[2] in nets)]

    def _as_read(self):
        """id() of the parts that are as they were read: the block does not change them"""
        changed = {i.id.value for _, i in (*self.updated.values(), *self.touched.values())} | self._placed
        return {id(p) for p in self.read.parts if p.item.id.value not in changed}

    def _free(self, part, near, angle, pad=None):
        """The free Place for the part, turned to `angle`, nearest to `near`, and in words what a nearer one costs if it is far away. `pad`: the one that is to be near; see `Board.room_for`"""
        there = [p for p in self._every if p.item.id.value not in self._gone]
        what = self._room(), there, part, near, self._point(near), 50, [angle], (False,), pad and pad.number
        found = self.document._spots(*what)
        nearer = [p for p in self.document._spots(*what, copper=False) if p.spot.over] if not found or found[0].spot.gap > FAR else []
        if not found:
            raise Problem(f'no free place for {part.ref} within 50 mm of {near}' + (f'. But for copper: {nearer[0]}' if nearer else ''))
        shut = found[0].spot.shut
        words = [f'  nearer only on copper of others: {nearer[0]}'] if nearer else []
        words += [f'  SHUT IN: no track gets out of its pad{"s" * (len(shut) > 1)} {", ".join(shut)}, nor is there room for a via; no better place was found near there'] if shut else []
        return found[0], '\n'.join(words)

    def track(self, *points, layer=None, width=None, net=None):
        """Track from point to point, straight, on one layer: that of the first pad named if it is on one copper layer only, else F.Cu. The net is
        that of the first pad named, or `net`; the width that of the net's class."""
        net = self._net(points, net)
        line = [self._point(p) for p in points]
        copper = lambda p: sorted(layer_name(l) for l in self._pad(p).layers if BoardLayer.Name(l).endswith('_Cu'))
        pads = [(p, copper(p)) for p in points if isinstance(p, str)]
        layer = layer or next((c[0] for _, c in pads if len(c) == 1), 'F.Cu')
        width, on = width or self._class(net).track_width / 1e6, self.document.layer(layer)
        warned = [f'  ! {p} is on {" ".join(c)}, the track on {layer}: they do not touch' for p, c in pads if layer not in c]
        again = False
        for a, b in zip(line, line[1:]):
            t = Track()
            t.start, t.end, t.layer, t.net = vec(a), vec(b), on, net
            t.width = round(width * 1e6)
            for _, old in list(self.created):  # a segment laid again, as that of e.via(near=): the last one stays
                if isinstance(old, Track) and (old.net.name, old.layer) == (net.name, on) and {(q.x, q.y) for q in (old.start, old.end)} == {(q.x, q.y) for q in (t.start, t.end)}:
                    self.delete(old)
                    again = True
            self.create(t, say=False)
        self.changes.append(f'+ track {net.name} {layer} {width:g}: ' + ' - '.join(f'{x:g},{y:g}' for x, y in line) + ', in place of the one laid before' * again)
        self.changes += warned
        self.against += [Reason('layer', {p}, f'{p} is on {" ".join(c)}, the track on {layer}') for p, c in pads if layer not in c]

    def via(self, at=None, net=None, diameter=None, drill=None, near=None, within=5):
        """A via `at` a point, or at the free place nearest to `near`, at most `within` mm away: legal by the board's rules and in no pad for
        soldering. `near` a pad: the via and a track from the pad to it, straight or, where that fits nowhere, with one bend; both or neither."""
        if (at is None) == (near is None):
            raise Problem('a via goes `at` a point, or `near` one: e.via((x, y), net=...) or e.via(near=...)')
        of = at if at is not None else near
        taken = f' (the net of {of})' if net is None and isinstance(of, str) else ''
        net = self._net([of], net)
        if not net.name:
            raise Problem(f'no net for the via{taken}: KiCad would give it that of whatever copper comes to lie on it. Name one: e.via(..., net=...)')
        v, pad = self._new_via(net, diameter, drill), None
        if at is None:
            from .room import New
            point, pad, lead, turn = self._point(near), self._pad(near) if isinstance(near, str) else None, None, []
            room = self._room()
            if pad:
                layers = pad.layers & set(room.copper)
                if why := f'is of {pad.net or "no net"}, the via of {net.name}' if pad.net != net.name else f'has copper on {len(layers)} layers, not one side' if len(layers) != 1 else '':
                    raise Problem(f'no via: {near} {why}, so no track leads from it. A via alone: near=(x, y), net=...')
                lead = Track()
                lead.net, lead.layer, lead.width = net, *layers, self._class(net).track_width
                lead.start = lead.end = vec(point)
            at = room.free(New(v, room.copper), point, within, lead and New(lead, room.copper))
            if lead and not at and (found := room.free(New(v, room.copper), point, within, New(lead, room.copper), bent=True)):
                *turn, at = found
            if not at:
                raise Problem(f'no room for a via {net.name} of {v.diameter / 1e6:g} mm within {within:g} mm of {near}' + (', or none that a track from there reaches, straight or with one bend' if lead else '') +
                              ''.join(f'; {x}' for x in room.limits(New(v, room.copper), None)))
            on = [layer_name(l) for l, areas in room.fills(net.name).items() if any(a.has(at) for *_, a in areas)]
            told = f', {math.dist(at, point):.2f} mm from {near if pad else "there"}' + (', by one bend: nothing straight fits' if turn else '') + (f'; on the zone of {" ".join(on)}' if on else '')
        else:
            at, told = self._point(at), ''
        v.position = vec(at)
        self.changes.append(f'+ via {net.name} at {mm(v.position)[0]:g},{mm(v.position)[1]:g}{taken}{told}')
        self.create(v, say=False)
        if pad:
            self.track(near, *turn, mm(v.position), net=net.name)
        return v

    def _new_via(self, net, diameter=None, drill=None, many=False):
        c, v = self._class(net), Via()
        v.net, v.diameter, v.drill_diameter = net, round(diameter * 1e6) if diameter else c.via_diameter, round(drill * 1e6) if drill else c.via_drill
        if many or not (diameter or drill):
            self._sizes[net.name, v.diameter, v.drill_diameter] = v
        return v

    def vias_in(self, pad, pitch=None, count=None, diameter=None, drill=None, in_paste=False):
        """Vias in a large pad on one side, as under a chip ('U26.6'): a grid along the pad, `pitch` mm apart (1), or at most `count`
        spread over it. Size of the net's class, or diameter=, drill=. Each via lies wholly in the pad, its hole off the pad's paste
        windows, and is legal by the board's rules with what is on every side of the board; a place that is not is moved, by at most
        half the way to the next, or left out and said. `in_paste`: the holes may be under the paste too, as KiCad's `ThermalVias`
        footprints have them, where the windows leave no room."""
        from .boardio import outline_of
        from .room import PASTE, New, apart, inside, sides
        if pitch is not None and count is not None:
            raise Problem('say pitch= or count=, not both')
        target, room, api = self._pad(pad), self._room(), self.document.api
        if not target.net:
            raise Problem(f'{pad} has no net')
        part = self._part(pad.partition('.')[0]).item
        ours = {i.id.value for i in part.definition.items if isinstance(i, Pad)}
        there = [p for p in api.get_pads() if p.id.value in ours]  # as KiCad has them: a part that this block moved, `room` moves along
        item = next(p for p in there if p.id.value == target.id)
        layers = on_layers(item) & set(room.copper)
        if len(layers) != 1:
            raise Problem(f'{pad} goes through the board already: no vias go into it')
        layer, = layers
        paste = {BoardLayer.BL_F_Paste, BoardLayer.BL_B_Paste}
        outline = outline_of(item, layer)
        windows = [outline_of(p, layer) for p in there if on_layers(p) & paste and not on_layers(p) & set(room.copper)]
        v = self._new_via(self._net([], target.net), diameter, drill)
        r, hole, new = v.diameter / 2e6, v.drill_diameter / 2e6, New(v, room.copper)
        size = room.ever(new)  # judged when the block ends
        a = math.radians(item.padstack.angle.degrees)
        x0, y0 = item.position.x / 1e6, item.position.y / 1e6
        along = [((x - x0) * math.cos(a) - (y - y0) * math.sin(a), (x - x0) * math.sin(a) + (y - y0) * math.cos(a)) for x, y in outline]
        low, high = [min(p[k] for p in along) for k in (0, 1)], [max(p[k] for p in along) for k in (0, 1)]
        wide, mid = [h - l for l, h in zip(low, high)], [(h + l) / 2 for l, h in zip(low, high)]
        reach = [w / 2 - r for w in wide]  # of a via's middle, from the pad's
        if min(reach) < -1e-4:
            raise Problem(f'a via of {2 * r:g} mm is wider than {pad}, {wide[0]:g} x {wide[1]:g} mm')
        if count is None:
            pitch = pitch or 1
            n = [int(2 * max(0, x) / pitch + 1e-6) + 1 for x in reach]
            grid = [[(i - (n[k] - 1) / 2) * pitch for i in range(n[k])] for k in (0, 1)]
        else:  # the most that `count` allows, their cells as square as can be
            n = max(((i, count // i) for i in range(1, count + 1)), key=lambda n: (n[0] * n[1], -abs(math.log(wide[0] / n[0] / (wide[1] / n[1])))))
            grid = [[max(-reach[k], min(reach[k], (i + 0.5) * wide[k] / n[k] - wide[k] / 2)) for i in range(n[k])] for k in (0, 1)]
            pitch = min(wide[k] / n[k] for k in (0, 1))
        steps = range(-int(pitch / 2 / 0.05), int(pitch / 2 / 0.05) + 1)
        offsets = sorted(((i * 0.05, j * 0.05) for i in steps for j in steps if math.hypot(i, j) * 0.05 <= pitch / 2 + 1e-9), key=lambda o: math.hypot(*o))

        moved = lambda q: room._moved(part, [q])[0] if part.id.value in room.was or part.id.value in room.flipped else q

        def against(q):
            """What speaks against a via at q, a place as KiCad has the pad, in words; None if nothing does"""
            if not inside(sides(outline), q) or apart([q], outline)[0] > -r + 1e-4:
                return 'outside the pad'
            if not in_paste and any(apart([q], w)[0] < hole for w in windows):
                return 'on a paste window'
            at = moved(q)
            if any(math.dist(at, m) < 2 * r for m in made):
                return 'on another of these'
            if wrong := [x for x in room.objections(new.at(at)) if x not in size]:
                return wrong[0]
            # copper for soldering on the other side, of its own net too
            return next((f'solder paste would run in from {t.name}' for t in room.near((at[0] - r, at[1] - r, at[0] + r, at[1] + r))
                         if t.item.id.value != target.id and room.pasted(t) and apart([at], t.core)[0] - t.r < hole + PASTE), None)

        made, missed = [], collections.Counter()
        for gx in grid[0]:
            for gy in grid[1]:
                why = None
                for dx, dy in offsets:
                    u, w = gx + mid[0] + dx, gy + mid[1] + dy
                    q = x0 + u * math.cos(a) + w * math.sin(a), y0 - u * math.sin(a) + w * math.cos(a)
                    if not (found := against(q)):
                        via = Via()
                        via.proto.CopyFrom(v.proto)
                        via.position = vec(moved(q))
                        self.create(via, say=False)
                        room.add(via)
                        made.append(moved(q))
                        break
                    why = why or found  # what is wrong with the place of the grid itself
                else:
                    missed[why] += 1
        refused = '; '.join(f'{k} {"places" if k > 1 else "place"}: {why}' for why, k in missed.most_common(3))
        under = 'in_paste=True (holes under the paste too)' if windows and not in_paste else None
        if not made:
            raise Problem(f'no room for a via of {2 * r:g} mm with a {2 * hole:g} mm hole in {pad} ({wide[0]:g} x {wide[1]:g} mm' +
                          (f', {len(windows)} paste windows' if windows else '') + f'): {refused}. ' + (f'{under}, ' if under else '') +
                          'a smaller diameter= and drill=, another pitch=, or `e.via` by hand where it may be')
        self.changes.append(f'+ {len(made)} via{"s" if len(made) > 1 else ""} {target.net} in {pad}' + (f'; none at {refused}' if missed else '') +
                            (f': {under} has room for more' if under and missed and len(made) == 1 else '') +
                            (self._drained(item, outline, windows, len(made), hole) if in_paste else ''))

    def stitch(self, net, box=None, pitch=5, diameter=None, drill=None, under=False):
        """Vias that join the zones of a net on two layers and more, in a grid `pitch` mm apart, in `box` (x1, y1, x2, y2) or wherever two of its fills lie
        over each other, as they are now. Each is legal by the board's rules, wholly in the fills of two layers at least, not within half a pitch of a via of the
        net, on no pad and in no courtyard (`under=True`: there too, but on no pad). Fill the zones first: `pcb.refill()`."""
        from .room import New, apart, meet
        if not pitch > 0:
            raise Problem(f'pitch={pitch}: mm between the vias')
        room, name = self._room(), self._net([], net).name
        v = self._new_via(self._net([], net), diameter, drill, many=True)
        r, new = v.diameter / 2e6, New(v, room.copper)
        fills = {l: areas for l, areas in room.fills(name).items() if l in room.copper}
        if len(fills) < 2:
            raise Problem(f'{name} has filled zones on {len(fills)} copper layers: vias join two or more. `pcb.refill()` fills them')
        reach = [b for areas in fills.values() for _, b, _ in areas]
        x0, y0, x1, y1 = box or (min(b[0] for b in reach), min(b[1] for b in reach), max(b[2] for b in reach), max(b[3] for b in reach))
        x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        size = room.ever(new)
        self._hulls()
        yards = [(b, hull) for _, b, hull in self._yards.values()]
        there = [(q.position.x / 1e6, q.position.y / 1e6) for q in self.document.api.get_vias() if q.net.name == name]

        def in_fill(q, areas):
            return any(b[0] <= q[0] <= b[2] and b[1] <= q[1] <= b[3] and area.has(q) and
                       all(apart([q], s)[0] >= r for s in area.sides((q[0] - r, q[1] - r, q[0] + r, q[1] + r))) for _, b, area in areas)

        def against(q):
            if sum(in_fill(q, areas) for areas in fills.values()) < 2:
                return ''  # not a place for one at all
            if any(math.dist(q, p) < pitch / 2 for p in there):
                return 'a via of the net is near'
            around_ = q[0] - r, q[1] - r, q[0] + r, q[1] + r
            if any(isinstance(t.item, Pad) and apart([q], t.core)[0] - t.r < r for t in room.near(around_)):
                return 'on a pad'
            if not under and any(meet(b, around_) and crossing([(around_[i], around_[j]) for i, j in ((0, 1), (2, 1), (2, 3), (0, 3))], hull) for b, hull in yards):
                return 'in a courtyard'
            return next((x for x in room.objections(new.at(q)) if x not in size), None)

        made, missed = 0, collections.Counter()
        n = [int((b - a) / pitch + 1e-6) for a, b in ((x0, x1), (y0, y1))]
        for i in range(n[0] + 1):
            for j in range(n[1] + 1):
                q = tuple(round(((a + b) / 2 + (k - m / 2) * pitch), 3) for a, b, k, m in ((x0, x1, i, n[0]), (y0, y1, j, n[1])))
                if why := against(q):
                    missed[why] += 1
                elif why is None:
                    via = Via()
                    via.proto.CopyFrom(v.proto)
                    via.position = vec(q)
                    self.create(via, say=False)
                    room.add(via)
                    there.append(q)
                    made += 1
        why = '; '.join(f'{k}: {w}' for w, k in missed.most_common(4))
        if not made:
            raise Problem(f'no place for a via of {name} between {x0:g},{y0:g} and {x1:g},{y1:g}, {pitch:g} mm apart' + (f' ({why})' if why else ': its fills on two layers lie nowhere over each other there'))
        self.changes.append(f'+ {made} via{"s" if made > 1 else ""} {name}, {pitch:g} mm apart, between its zones on {" ".join(layer_name(l) for l in fills)}' + (f'; left out: {why}' if why else ''))

    def _drained(self, pad, outline, windows, count, hole):
        """What `count` open holes of radius `hole` under the pad's paste can take of its solder, in words; '' if it gets no paste"""
        from .room import inside, pasted, sides
        area = lambda line: abs(sum(a * d - c * b for (a, b), (c, d) in zip(line, line[1:] + line[:1]))) / 2
        edge = sides(outline)
        paste = sum(area(w) for w in windows if inside(edge, [sum(c) / len(w) for c in zip(*w)])) + (area(outline) if pasted(pad) else 0)
        if not paste:
            return ''
        copper = [l for l in self.document.api.get_stackup().layers if l.proto.enabled]
        first, last = [k for k, l in enumerate(copper) if l.layer in self._room().copper][::len(self._room().copper) - 1]
        holes = count * math.pi * hole ** 2 * sum(l.thickness for l in copper[first:last + 1]) / 1e6
        # solder is what is left of the paste: about half its volume, printed 0.1 to 0.12 mm thick
        low, high = (100 * holes / (paste * t * 0.5) for t in (0.12, 0.1))
        share = 'all' if low >= 100 else f'{low:.0f} to {min(high, 100):.0f} %'
        return (f'; the {count} hole{"s" if count > 1 else ""} under paste can take {share} of the solder unless closed: small ones '
                '(0.2 to 0.3 mm), closed or tented on the other side, or filled by the fab')

    def return_vias(self, *nets, within=1, diameter=None, drill=None):
        """Where a track of these nets ('CLK*'; '*': all but supplies) changes layers and its return current planes: a via between the two planes,
        if none is `within` mm. Says where there is no room, and where the planes are of two nets, which no via joins."""
        from .room import Area, New
        from .route import matching
        room, api = self._room(), self.document.api
        if not nets:
            raise Problem("name the nets: e.return_vias('CLK*', 'USB_*'), or '*' for all but supplies")
        supplies = {z.net.name for z in room.zones if z.net} | {p.net for part in self._every for p in part.pads if p.item.proto.symbol_pin.type in POWER}
        changes = room.changes(matching(nets, {n.name for n in api.get_nets() if n.name} - supplies))
        room.read([(x - r, y - r, x + r, y + r) for r in [3 * within + 1] for x, y in (c.at for c in changes)])
        there, made, fills = 0, collections.Counter(), {}
        tight, apart = [], collections.defaultdict(list)
        for c in changes:
            where, planes = f'{c.net} at {c.at[0]:g},{c.at[1]:g}', collections.defaultdict(list)
            for layer, net in c.planes:
                planes[net].append(layer)
            if len(planes) > 1:
                apart[' / '.join(sorted(planes))].append(where)
            for name, layers in planes.items():
                if len(layers) < 2:
                    continue
                if room.joins(name, layers, c.at, within):
                    there += 1
                    continue
                if name not in fills:
                    fills[name] = {l: Area([s for *_, a in areas for s in a.all]) for l, areas in room.fills(name).items()}
                v = self._new_via(self._net([], name), diameter, drill, many=True)
                at = room.free(New(v, room.copper), c.at, 3 * within, areas=[fills[name][l] for l in layers])
                if at and math.dist(at, c.at) <= within:
                    v.position = vec(at)
                    self.create(v, say=False)
                    room.add(v)
                    made[name] += 1
                else:
                    tight.append(f'{where} ({name}' + (f': the nearest place is {math.dist(at, c.at):.2f} mm off)' if at else ')'))
        self.changes.append(f'{len(changes)} places where the return current changes planes: {there} had a via within {within:g} mm' +
                            ''.join(f', + {n} via{"s" if n > 1 else ""} {name}' for name, n in made.items()))
        if tight:
            self.changes.append(f'  ! no room at {len(tight)}: ' + '; '.join(tight[:FEW]) + (f'; and {len(tight) - FEW} more' if len(tight) > FEW else ''))
        if apart:
            pairs = sorted(apart.items(), key=lambda x: -len(x[1]))
            self.changes.append(f'  {sum(map(len, apart.values()))} between planes of two nets, which a capacitor joins there, not a via: ' + '; '.join(
                f'{nets}: {len(where)} ({", ".join(where[:2])}{" ..." if len(where) > 2 else ""})' for nets, where in pairs[:5]) + (' ...' if len(pairs) > 5 else ''))

    def zone(self, net, layers, points, clearance=None, min_width=None, priority=None, name=None, keepout=None, inset=0.5, solid=False, thermal=(0.5, 0.5)):
        """A copper zone of `net` on a layer name or a list of them, inside the straight lines through `points` (corners: pads or (x, y)).
        `solid=True`: it joins its pads with all of their edge, not by thermal spokes: for pins that carry amperes, which are then harder to solder by hand.
        `thermal=(gap, width)` of these spokes, mm; KiCad's own to begin with.
        Filled with the rest of the block's edits. `keepout='copper tracks vias'` (also `pads`, `footprints`) makes it a keep-out area instead:
        it has no net (`None`) and no fill; `'teardrops'` alone: an area that only `kc teardrops` goes by, which knows it by its name. `points='outline'`: the board's outline (a new one of this block, if it has one), drawn in by `inset` mm (0.5), a rectangle or a closed loop of lines."""
        layers = [layers] if isinstance(layers, str) else layers
        zone, line = Zone(), PolyLine()
        corners = self.document.outline_polygon(inset, self._edges()) if points == 'outline' else [self._point(p) for p in points]
        for c in corners:
            line.append(PolyLineNode.from_point(vec(c)))
        zone.outline = PolygonWithHoles()
        zone.outline.outline = line
        zone.layers = [self.document.layer(l) for l in layers]
        if keepout:
            if net is not None:
                raise Problem('a keep-out has no net: e.zone(None, layers, points, keepout=...)')
            kinds = keepout.split()
            if bad := [k for k in kinds if k not in ('copper', 'tracks', 'vias', 'pads', 'footprints', 'teardrops')]:
                raise Problem(f'keepout {" ".join(bad)}: say copper, tracks, vias, pads, footprints or teardrops')
            if 'teardrops' in kinds:
                kinds.remove('teardrops')
                name = f'{name}, no teardrops' if name else 'no teardrops'
            zone.proto.type = ZT_RULE_AREA
            zone.proto.ClearField('copper_settings')
            for k in kinds:
                setattr(zone.proto.rule_area_settings, f'keepout_{k}', True)
        else:
            zone.net = net = self._net([], net)
            connection = zone.proto.copper_settings.connection
            # Left out, an older KiCad joins the pads solidly, and by spokes once the file is read again (kicad-cli)
            connection.zone_connection = ZCS_FULL if solid else ZCS_THERMAL
            connection.thermal_spokes.gap.value_nm, connection.thermal_spokes.width.value_nm = (round(v * 1e6) for v in thermal)  # left out they are 0
        for attribute, value in (('clearance', clearance), ('min_thickness', min_width)):
            if value is not None:
                setattr(zone, attribute, round(value * 1e6))
        if priority is not None:
            zone.priority = priority
        if name:
            zone.name = name
        self.changes.append(f'+ {"keep-out " + keepout if keepout else "zone " + net.name} {" ".join(layers)}{", solid to its pads" if solid else ""}: {len(corners)} corners ' +
                            ' - '.join(f'{x:g},{y:g}' for x, y in corners))
        return self.create(zone, say=False)

    def outline(self, *points, layer='Edge.Cuts', width=0.1, replace=False):
        """Lines on a layer, default the board's edge: two points are the corners of a rectangle, more are a closed loop through them. The board
        has one outline: if there is one already (or one made in this block) it says so, and `replace=True` takes the old one away."""
        corners, on = [self._point(p) for p in points], self.document.layer(layer)
        if len(corners) < 2:
            raise Problem('an outline needs two corners (a rectangle) or three points or more (a loop)')
        if layer == 'Edge.Cuts':
            old = self._edges()
            if old and not replace:
                box = self.document.outline(old)
                raise Problem(f'the board has an outline already ({len(old)} shapes on Edge.Cuts, {box[0]:g},{box[1]:g} - {box[2]:g},{box[3]:g}): `replace=True` takes it away, or give a `layer=` for other lines. Nothing was done')
            for i in old:
                self.delete(i)
            if old:
                self.changes.append(f'- the old outline: {len(old)} shapes')
        shapes = [BoardRectangle()] if len(corners) == 2 else [BoardSegment() for _ in corners]
        for shape, a, b in zip(shapes, corners, corners[1:] + corners[:1]):
            shape.layer, shape.attributes.stroke.width = on, round(width * 1e6)
            if len(corners) == 2:
                shape.top_left, shape.bottom_right = vec(a), vec(b)
            else:
                shape.start, shape.end = vec(a), vec(b)
            self.create(shape, say=False)
        self.changes.append(f'+ {"rectangle" if len(corners) == 2 else "loop"} on {layer}: ' + ' - '.join(f'{x:g},{y:g}' for x, y in corners))

    def note(self, text, at, layer='F.SilkS', size=1.0, angle=0):
        """A text of its own on the board (not a part's: that is `e.text`), `size` mm high; on a back layer it reads mirrored from the front."""
        t = BoardText()
        t.value, t.position, t.layer = text, vec(self._point(at)), self.document.layer(layer)
        t.attributes.size, t.attributes.angle, t.attributes.mirrored = vec((size, size)), angle, layer.startswith('B.')
        t.attributes.stroke_width = round(size * 0.15 * 1e6)
        self.changes.append(f'+ text {text!r} on {layer} at {mm(t.position)[0]:g},{mm(t.position)[1]:g}')
        return self.create(t, say=False)

    def _net(self, points, name):
        if name is None:
            name = next((self._pad(p).net for p in points if isinstance(p, str)), None)
        if name is None:
            raise Problem('name the net, or a pad to take it from')
        net = Net()
        net.name = self.read.net(name)
        return net

    def _class(self, net):
        return self.read.net_class(net.name)

    def unroute(self, net, what=(Track, ArcTrack, Via)):
        """Removes a net's tracks and vias."""
        n = self._net([], net)
        with self.document.fills.outlines():
            items = [i for i in self.document.api.get_items_by_net(n) if isinstance(i, what)]
        for i in items:
            self.delete(i, say=False)
        self.changes.append(f'- {counted(items) or "no tracks or vias"} of {n.name}' + (f', at {places(items)}' if items else ''))

    def _copper(self, nets):
        """Tracks and vias, all that have a net or those of `nets` (names, globs)"""
        copper = [i for i in (*self._tracks, *self.document.api.get_vias()) if i.net.name]
        if nets is None:
            return copper
        known, wanted = {i.net.name for i in copper}, set()
        for w in [nets] if isinstance(nets, str) else nets:
            wanted |= set(fnmatch.filter(known, w)) or {match_net(w, known)}
        return [i for i in copper if i.net.name in wanted]

    def remove_double(self, nets=None, area=None, dry=False):
        """Removes tracks that lie wholly in another one of the same net and layer, and vias that lie on another of their net: what they join, that one
        joins too. Of two alike one stays. nets, area, dry: as in `remove_loose`. Locked ones stay, and arcs"""
        from .boardio import distance
        self._check()
        copper, cells, gone = self._copper(nets), collections.defaultdict(list), {}
        both = lambda t: (mm(t.start), mm(t.end))
        inside = lambda p: not area or min(area[0], area[2]) <= p[0] <= max(area[0], area[2]) and min(area[1], area[3]) <= p[1] <= max(area[1], area[3])
        tracks = sorted((t for t in copper if isinstance(t, Track)), key=lambda t: (not t.locked, -t.width, -math.dist(*both(t))))
        for t in tracks:  # the widest and longest first: what one lies in has been before it
            (a, b), found = both(t), None
            for o in cells[t.net.name, t.layer, round(a[0]), round(a[1])]:
                if max(distance(p, *both(o)) for p in (a, b)) <= (o.width - t.width) / 2e6 + 1e-6:
                    found = o
                    break
            if found and not t.locked and inside(a) and inside(b):
                gone[t.id.value] = t
                continue
            n = max(1, math.ceil(math.dist(a, b) * 2))
            for cell in {(round(a[0] + (b[0] - a[0]) * k / n) + i, round(a[1] + (b[1] - a[1]) * k / n) + j) for k in range(n + 1) for i in (-1, 0, 1) for j in (-1, 0, 1)}:
                cells[t.net.name, t.layer, *cell].append(t)
        first = {}
        for v in sorted((v for v in copper if isinstance(v, Via)), key=lambda v: (not v.locked, -v.diameter)):
            if first.setdefault((v.net.name, v.position.x, v.position.y, v.drill_diameter, frozenset(on_layers(v))), v) is not v and not v.locked and inside(mm(v.position)):
                gone[v.id.value] = v
        count = collections.Counter(i.net.name for i in gone.values())
        self.changes.append(f'{"would remove" if dry else "-"} {len(gone)} tracks and vias that lie in others of their net' + (': ' + ', '.join(f'{n} {k}' for n, k in count.most_common(8)) if gone else ''))
        if not dry:
            for i in gone.values():
                self.delete(i, say=False)

    def remove_loose(self, nets=None, area=None, dry=False):
        """Removes tracks and vias that lead nowhere: of all nets or `nets` (names, globs), all over or inside `area` (x1, y1, x2, y2).
        It stops at a pad, a branch, a via in use and a zone. Locked ones stay, and vias in a pad. Tried on a copy first, zones filled:
        a net whose pads would not be joined to each other and to their zones as before is left as it is, and said. `dry`: only says.
        In a block of its own."""
        if self.removed or self.created or self.new:
            raise Problem('`remove_loose` goes first in a block: it is tried on a copy of the board as it was')
        copper = self._copper(nets)
        pads, near = collections.defaultdict(list), {}  # {net: [its pads]}, {id() of a track or via: [pads of its net that it may touch]}
        for p in self._pads_there():
            pads[p[2]].append(p)

        def may(i):
            ends = [mm(i.position)] if isinstance(i, Via) else [mm(i.start), mm(i.end)]
            if i.locked or area and not all(area[0] <= x <= area[2] and area[1] <= y <= area[3] for x, y in ends):
                return False
            # a via in a pad carries heat, whatever else it does
            return not (isinstance(i, Via) and any(math.dist(ends[0], p[0]) < p[1] for p in near[id(i)]))

        by_net, taken = collections.defaultdict(list), {}
        for i in copper:
            by_net[i.net.name].append(i)
        for net, items in by_net.items():
            planes = [z for z in self.read.zones if z.net.name == net]
            # who touches whom, asked only of what shares a square of 2 mm: a ground net has thousands
            cells, around = collections.defaultdict(list), collections.defaultdict(list)
            for p in pads[net]:
                for c in squares(p[0], p[0], p[1]):
                    cells[c].append(p)
            for i in items:
                its = cells_of(i)
                near[id(i)] = list({id(x): x for c in its for x in cells[c]}.values())
                for c in its:
                    cells[c].append(i)
            for i in items:
                for o in near[id(i)]:
                    if not isinstance(o, tuple) and touching(i, o):
                        around[id(i)].append(o)
                        around[id(o)].append(i)
                near[id(i)] = [o for o in near[id(i)] if isinstance(o, tuple)]
            alive = {id(i): i for i in items}

            def served(i):
                return places_served(i, [o for o in around[id(i)] if id(o) in alive], near[id(i)], planes)
            gone, todo = [], list(items)
            while todo:
                i = todo.pop()
                if id(i) in alive and may(i) and served(i) < 2:
                    gone.append(alive.pop(id(i)))
                    todo += around[id(i)]
            rest = set(alive)  # and what is joined to no pad and no zone at all, as a ring
            while rest:
                piece, ahead = [], [alive[rest.pop()]]
                while ahead:
                    i = ahead.pop()
                    piece.append(i)
                    for o in around[id(i)]:
                        if id(o) in rest:
                            rest.remove(id(o))
                            ahead.append(o)
                if all(may(i) and not places_served(i, [], near[id(i)], planes) for i in piece):
                    gone += piece
            if gone:
                taken[net] = gone
        refused = self._parting(taken)
        for net in refused:
            del taken[net]
        for net, items in sorted(taken.items(), key=lambda t: natural(t[0])):
            if not dry:
                for i in items:
                    self.delete(i)
            self.changes.append(f'{"would go" if dry else "-"}: {counted(items)} of {net}, at {places(items)}')
        if refused:
            self.changes.append(f'left as they are, as removing what seems loose would part pads or a pad from its zone: {" ".join(sorted(refused, key=natural))}')
        if not taken and not refused:
            self.changes.append('nothing that leads nowhere')

    def _parting(self, taken):
        """The nets of `taken` ({net: tracks and vias}) whose pads would be joined otherwise without them: KiCad's own word, on a copy of
        the board with its zones filled."""
        if not taken:
            return set()
        with tempfile.TemporaryDirectory(prefix='kc-') as d:
            path = f'{d}/copy.kicad_pcb'
            self.document.api.save_as(path)
            with end_with_us(), opened_aside(path, d) as board:
                def joined():
                    board.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=LONG)
                    pads = [i for f in board.get_footprints() for i in f.definition.items if isinstance(i, Pad) and i.net.name in taken]
                    anchors = {p.id.value for p in pads} | {z.id.value for z in board.get_zones()}
                    groups, seen = collections.defaultdict(set), set()
                    for p in pads:
                        if p.id.value not in seen:  # all pads of a group have the same: asked once
                            found = board.get_connected_items(p, [KiCadObjectType.KOT_PCB_PAD, KiCadObjectType.KOT_PCB_ZONE])
                            group = frozenset({i.id.value for i in found} & anchors | {p.id.value})
                            groups[p.net.name].add(group)
                            seen |= group
                    return groups
                before = joined()
                board.remove_items_by_id([i.id for items in taken.values() for i in items])
                after = joined()
        return {net for net in taken if before[net] != after[net]}

    def assign(self, items, net):
        """Gives tracks, vias or zones (`pcb.no_net()`, or read from `pcb.api`) a net."""
        items, net = list(items), self._net([], net)
        for i in items:
            i.net = net
            self.update(i, say=False)
        self.changes.append(f'{counted(items)} to {net.name}')

    def remove(self, what, stubs=False):
        """A part by reference, or any item read from `pcb.api`, or a list. A part's tracks and vias stay: those that served nothing
        else are told or, with `stubs`, removed too."""
        if isinstance(what, (list, tuple)):
            for w in what:
                self.remove(w, stubs)
            return
        part = self._part(what) if isinstance(what, (str, Footprint)) else None
        if part:
            self._leave(part, stubs)
        self.delete(part.item if part else what)
        if not isinstance(what, COPPER):
            self.changes.append(f'- {part.ref if part else describe(what)}')

    def _leave(self, part, stubs):
        pads = [(p.at, reach(p.item), p.net, p.layers, str(p)) for p in part.pads]
        ref, pads, before = self._left.get(part.item.id.value, (part.ref, pads, False))
        self._left[part.item.id.value] = ref, pads, before or stubs

    def _hanging(self):
        """What served only pads that are gone: [(track or via, the part's reference, take along)]. From where a pad was, along
        tracks that touch something else at one end at most, back to the next pad, branch or zone. A pad that joined two
        ways (often on two layers) carried a connection of others: those stay, and `changes` tells where it is open."""
        gone = set(self.removed)
        nets = {net for _, pads, _ in self._left.values() for _, _, net, _, _ in pads if net}
        made = [i for _, i in self.created if isinstance(i, COPPER) and i.net.name in nets]
        left = {id(i): i for i in (*(i for n in nets for i in self.read.nets.get(n, ())), *made) if i.id.value not in gone}
        order, new = {k: n for n, k in enumerate(left)}, by_squares(made)
        pads, zones = ({n: [x for x in some if of(x) == n] for n in nets} for some, of in ((self._pads_there(nets), lambda p: p[2]), (self.read.zones, lambda z: z.net.name)))

        def near(net, cells):
            """What is left of the net in these squares, in the order of `left`"""
            about = {id(o): o for c in cells for o in (*self.read.squares(net).get(c, ()), *new.get(c, ())) if id(o) in left and o.net.name == net}
            return sorted(about.values(), key=lambda o: order[id(o)])

        def serving(i):
            return places_served(i, [o for o in near(i.net.name, cells_of(i)) if o is not i], pads[i.net.name], zones[i.net.name])

        def run(start):
            taken, todo = [], [start]
            while todo:
                i = todo.pop()
                if id(i) in left and id(i) not in kept and serving(i) < 2:
                    taken.append(left.pop(id(i)))
                    todo += [o for o in near(i.net.name, cells_of(i)) if touching(i, o)]
            return taken

        found, kept = [], set()
        for ref, places, stubs in sorted(self._left.values(), key=lambda l: not l[2]):
            for at, r, net, layers, name in places:
                starts = [i for i in (near(net, squares(at, at, r)) if net else ()) if (
                    math.dist(mm(i.position), at) < r if isinstance(i, Via) else
                    i.layer in layers and min(math.dist(mm(i.start), at), math.dist(mm(i.end), at)) < r)]
                runs = [run(i) for i in starts]
                through = [t for t in runs if any(serving(i) for i in t)]
                broken = through and len(through) + any(id(i) in left for i in starts) > 1
                if broken:
                    for i in (i for t in through for i in t):
                        left[id(i)] = i
                        order[id(i)] = len(order) + len(kept)  # now the last
                        kept.add(id(i))
                    self.changes.append(f'  {name} joined tracks of {net} that nothing else joins there: open now at {at[0]:g},{at[1]:g} '
                                        '(a via or track closes it)')
                found += [(i, ref, stubs) for t in runs if not broken or t not in through for i in t]
        return found

    def _stands(self, part, as_read=False):
        """(side, the corners of its courtyard) as the block leaves it. as_read: the block has not changed it"""
        return part.side, self.read.hull(part) if as_read else part.hull()

    def _judged(self):
        """The report as told: what each moved part overlaps by where all stand at the end; texts that were moved or hidden counted."""
        last = {id(c): i for i, c in enumerate(self.changes) if isinstance(c, Footprint)}
        lines, texts, stand = [], [], {}
        if last or self._flips:
            every = {id(p): p for p in (*self._parts.values(), *self._flips, *(c for c in self.changes if isinstance(c, Footprint)))}
            ours = self._as_read()
            stand = {i: (p, side, line, around([(*c, *c) for c in line])) for i, p in every.items() for side, line in [self._stands(p, i in ours)]}

        def over(part):
            _, side, line, box = stand[id(part)]
            others = [p for p, its, corners, b in stand.values() if p is not part and its == side and meet(box, b) and crossing(line, corners)]
            self._over += [(part, p) for p in others]
            return ', '.join(p.ref for p in others)
        for i, c in enumerate(self.changes):
            if isinstance(c, Footprint):
                if last[id(c)] == i and (others := over(c)):
                    lines.append(f'  overlaps {others} (by the corners of their courtyards)')
            elif re.match(r'(reference|value) \S+ at ', c):
                texts.append(c)
            else:
                lines.append(c)
        lines += [f'{p.ref}, flipped, overlaps {others} (by the corners of their courtyards)' for p in self._flips if id(p) not in last and (others := over(p))]
        if len(texts) > 5:  # not a line for each of 130
            shown = sum(not c.endswith(', hidden') for c in texts)
            lines.append(f'{len(texts)} texts of parts: {shown} shown, {len(texts) - shown} hidden')
        else:
            lines += texts
        self.changes = lines

    def finish(self):
        told = {}
        for item, ref, stubs in self._hanging() if self._left else ():
            if stubs:
                self.delete(item, say=False)
            told.setdefault((ref, stubs, item.net.name), []).append(item)
        for (ref, stubs, net), items in told.items():
            self.changes.append(f'  removed with {ref}: {counted(items)} of {net}, at {places(items)}' if stubs else
                                f'  left hanging by {ref}: {counted(items)} of {net}, at {places(items)} (stubs=True takes them along)')
        self._judged()
        self._told_copper()
        self._each_once()
        self._on_old_fill()
        self._too_near()
        if self._clean:
            self._refuse()
        if self._to_back:
            self.then(self.document.api.flip_command([i.id for i in self._to_back]), self._to_back)
        for part in self._flips:
            self.then(self.document.api.flip_command([part.item.id]), [part.item], told=functools.partial(self._flipped, part))

    def _on_old_fill(self):
        """Refuses a via or track that only a zone of this block joins to its net, on the fill of another as it is still: KiCad gives it that one's net, before it fills"""
        from .room import Area, New, sides
        zones = [(z, [Area(sides(flat(p.outline))) for p in z.proto.outline.polygons]) for _, z in (*self.new.values(), *self.created) if isinstance(z, Zone) and not z.is_rule_area() and z.net]
        room, lost = self._room() if zones else None, []
        for i in [i for _, i in (*self.new.values(), *self.created) if isinstance(i, (Track, Via))] if zones else ():
            if not i.net or not any(z.net.name == i.net.name and any(a.has(mm(i.position if isinstance(i, Via) else i.start)) for a in areas) for z, areas in zones):
                continue
            new = New(i, room.copper)
            ends = [mm(i.position)] if isinstance(i, Via) else [mm(i.start), mm(i.end)]
            on = lambda net, areas: any(net and n != net and a.has(p) for l in new.layers for n, _, a in areas.get(l, ()) for p in ends)
            touches = any(t.item is not i and t.net == i.net.name for p in ends for t in room.near((p[0] - 0.01, p[1] - 0.01, p[0] + 0.01, p[1] + 0.01)))
            if not touches and on(i.net.name, room.fills()):
                lost.append(i)
        if lost:
            raise Problem(f'nothing done: {", ".join(drawn(i) for i in lost[:6])}{" ..." if len(lost) > 6 else ""}: only a zone of this block joins {"it" if len(lost) == 1 else "them"} to {lost[0].net.name}, and the copper of another net lies there '
                          'still, whose net KiCad would give. The zone in a block of its own first, then these; or a track to a pad of the net with them')

    def _told_copper(self):
        """Tells what the script itself deleted or changed of tracks and vias: how many of which net, where, and what is another"""
        groups = collections.defaultdict(list)
        for i, gone in self._by_script.values():
            if gone:
                groups[i.net.name, ''].append(i)
            elif i._as_read and (was := self.document.api._item_from_message(i._as_read)).proto != i.proto:
                size = lambda x: f'{x.diameter / 1e6:g}/{x.drill_diameter / 1e6:g}' if isinstance(x, Via) else f'{x.width / 1e6:g}'
                on = lambda x: '' if isinstance(x, Via) else layer_name(x.layer)
                at = lambda x: [(p.x, p.y) for p in ([x.position] if isinstance(x, Via) else [x.start, x.end])]
                words = [f'{f(was)} -> {f(i)}{unit}' for f, unit in ((size, ' mm'), (on, ''), (lambda x: x.net.name or 'no net', '')) if f(was) != f(i)] + ['moved'] * (at(was) != at(i))
                groups[was.net.name, ', '.join(words) or 'changed'].append(i)
        lines = [describe(items[0]) if len(items) == 1 and not what else f'{counted(items)} of {net or "no net"}{what and ": " + what}, at {places(items)}' for (net, what), items in groups.items()]
        lines = [f'{"~" if what else "-"} {line}' for line, (_, what) in zip(lines, groups)]
        self.changes += lines[:GROUPS]
        if rest := list(groups.items())[GROUPS:]:
            nets = list(dict.fromkeys(net or 'no net' for (net, _), _ in rest))
            self.changes.append(f'and {counted([i for _, items in rest for i in items])} more, deleted or changed, of {", ".join(nets[:GROUPS])}' + f' and {len(nets) - GROUPS} more nets' * (len(nets) > GROUPS))

    def _each_once(self):
        """Leaves out new tracks and vias that lie there already"""
        from .boardio import distance, once
        copper = lambda i: isinstance(i, COPPER)
        if new := [i for _, i in self.created if copper(i)]:
            changed = {i.id.value for _, i in (*self.updated.values(), *self.touched.values())} | set(self.removed)
            about = {id(o): o for n in new for c in cells_of(n) for o in self.read.squares(n.net.name).get(c, ())}
            there = [i for i in about.values() if i.id.value not in changed]
            there += [i for _, i in (*self.updated.values(), *self.new.values()) if copper(i)]
            kept = {id(i) for i in once(new, there)}
            if len(kept) < len(new):
                self.created = [(s, i) for s, i in self.created if not copper(i) or id(i) in kept]
                self.changes.append(f'  {len(new) - len(kept)} of the new tracks and vias lie there already, as wide or wider: not laid again')
            over = collections.defaultdict(list)
            for t in new:
                if isinstance(t, Track) and id(t) in kept:
                    over[t.net.name, t.layer].append((mm(t.start), mm(t.end), t.width))
            under = [o for o in there if over and isinstance(o, Track) and not o.locked and any(
                all(distance(mm(p), a, b) <= (width - o.width) / 2e6 + 1e-6 for p in (o.start, o.end)) for a, b, width in over.get((o.net.name, o.layer), ()))]
            for net in dict.fromkeys(o.net.name for o in under):
                self.changes.append(f'  {counted([o for o in under if o.net.name == net])} of {net} that lay there before lie wholly in the new, and stay: e.remove_double({net!r}) takes them')

    def _too_near(self):
        """Tells what the new tracks and vias come too near to, and what new keep-outs, edges and places of parts do"""
        from .room import PASTE, New
        self._drawn = [i for _, i in (*self.new.values(), *self.created) if isinstance(i, (Track, ArcTrack, Via))]
        areas = [i for _, i in (*self.new.values(), *self.created, *self.touched.values(), *self.updated.values()) if isinstance(i, Zone) and i.is_rule_area() or getattr(i, 'layer', None) == BoardLayer.BL_Edge_Cuts]
        moved = any(p.at != mm(was.position) or p.angle != round(was.orientation.degrees, 3) for _, i in (*self.touched.values(), *self.updated.values()) if isinstance(i, FootprintInstance)
                    for p, was in [(Footprint(i), self.document.api._item_from_message(i._as_read))])
        if not self._drawn and not areas and not moved and not self._placed:
            return
        try:
            room = self._room()
            ours = self._as_read()
            upset = room.upset([(p.item, F_CU if p.side == 'front' else B_CU, lambda p=p: self._stands(p, id(p) in ours)[1]) for p in self._every if p.item.id.value not in self._gone],
                               self._placed, self.against)
        except ApiError as e:
            self.against.append(Reason('unjudged', set(), f'what the new comes near to could not be looked at: {e}'))
            self.changes.append(f'! what the new comes near to was not looked at: {e}')
            return
        for cause, found in upset.items():
            of = collections.Counter(m[1] for what in found if (m := re.match(r'pad (.*)\.', what)))
            words = {}
            for what, at in found.items():
                many = (m := re.match(r'pad (.*)\.', what)) and of[m[1]] > 3
                words.setdefault(f'{of[m[1]]} pads of {m[1]}' if many else what, f' at {at[0][0]:.6g},{at[0][1]:.6g}' + f' and {len(at) - 1} more' * (len(at) > 1 and not many))
            words = [what + where for what, where in words.items()]
            self.changes.append(f'! {cause}: ' + '; '.join(words[:FEW]) + f'; and {len(words) - FEW} more' * (len(words) > FEW))
        self._sizes_hold(room)
        told, judged, sizes, news = [], set(), collections.defaultdict(list), [New(i, room.copper) for i in self._drawn]
        room.read([room.reaches(new) for new in news])
        for i, new in zip(self._drawn, news):
            reasons = room.reasons(new, judged)
            judged.add(id(i))
            size = set(room.limits(new, None))  # that of its class, most often: told once for all
            for x in size:
                sizes[x].append(i)
            reasons += [Reason('paste', {pad.split()[1], pad.split()[1].rpartition('.')[0]}, f'its hole {d:.2g} mm from {pad}: solder paste runs into it ({PASTE} at least)')
                        for d, pad in (room.beside_paste(new) if new.drill else ())]
            wrong, hint = [r.text for r in reasons if r.text not in size], ''
            if wrong and new.drill and len(told) < FEW:
                at = room.free(new, new.line[0], 2)
                hint = f'room at {at[0]:g},{at[1]:g}' if at else 'no room within 2 mm'
            self.against += [r._replace(text=f'{drawn(i)}: {r.text}' + f'; {hint}' * bool(hint and k == 0)) for k, r in enumerate(reasons)]
            if wrong:
                words = wrong[:3] + [f'and {len(wrong) - 3} more'] * (len(wrong) > 3)
                told.append(f'! {drawn(i)}: ' + '; '.join(words + [hint] * bool(hint)))
        self.changes += [f'! {x}: ' + (drawn(which[0]) if len(which) == 1 else counted(which)) for x, which in sizes.items()]
        self.changes += told[:FEW] + [f'! and {len(told) - FEW} more that are too near to something'] * (len(told) > FEW)
        if unseen := room.unseen():
            self.changes.append(f'not looked at, `kc drc` does: {", ".join(unseen)}')

    def _sizes_hold(self, room):
        """Refuses vias of a size that the board's limits allow nowhere, before any is made, if nobody chose it for them or they are many (`_sizes`): a grid is soon
        laid, and which other size it is to be is for the person to say, or their fab. With `clean` it is a reason like the others"""
        from .room import New, number
        for (net, d, h), v in self._sizes.items():
            new = New(v, room.copper)
            if not (wrong := sorted(room.ever(new))) or not any(isinstance(i, Via) and (i.net.name, i.diameter, i.drill_diameter) == (net, d, h) for i in self._drawn):
                continue
            c, holding = self.read.net_class(net), [tuple(map(number, x)) for x in room.holding(new)]
            own = (d, h) == (c.via_diameter, c.via_drill) and (c.constituents or [c.name])[0]
            words = (f"vias of {number(d / 1e6)} mm with a hole of {number(h / 1e6)}" + f', the size of the net class {own},' * bool(own) + f" break the board's limits (Board Setup > Constraints) wherever they lie: {'; '.join(wrong)}. " +
                     (f'These hold: {" or ".join(f"diameter={a}, drill={b}" for a, b in holding)}' + f'; for all of the class pcb.net_class({own!r}, via={holding[0][0]}, drill={holding[0][1]})' * bool(own) +
                      '. Which, is for the person or their fab to say' if holding else 'No size near it holds them all'))
            if not self._clean:
                raise Problem(f'nothing done: {words}')
            self.against.append(Reason('size', set(), words))

    def _refuse(self):
        """With `clean`: raises Unclean if anything that is not allowed speaks against the block"""
        room = self._around and self._around[0]
        if room:
            self.against += self._adrift(room)
            self.changes += [f'! already so before this, and not cured by it: {x}' for x in self._there_already(room)]
            if DRCET_OVERLAPPING_FOOTPRINTS not in room.ignored:
                self.against += [Reason('overlap', {o.ref}, f'{p.ref} overlaps {o.ref}') for p, o in self._over if not any({p.item.id.value, o.item.id.value} <= pair for pair in room.excluded)]
        self.against = [r for r in dict.fromkeys(map(lambda r: r._replace(names=frozenset(r.names)), self.against)) if not any(fnmatch.fnmatchcase(n, a) for a in self._allow for n in (r.kind, *r.names))]
        if self.against:
            everywhere = [f'({x} is taken to hold everywhere, as KiCad cannot say where)' for x in dict.fromkeys(room.rules.everywhere)] if room else []
            self.document._refused(self.message, f'{len(self.against)} reason{"s" * (len(self.against) > 1)}', [r.text for r in self.against] + everywhere)

    def _adrift(self, room):
        """New tracks and vias that join nothing of their net and lie in a zone of another: KiCad would give them that one's net, and no check says so"""
        if not self._drawn:
            return []
        out, todo, new = [], list(self._drawn), {id(i) for i in self._drawn}
        x1, y1, x2, y2 = around([e[0] for e in room.entries if id(e[2]) in new])
        there = [e[2] for e in room.entries.meeting((x1 - 0.01, y1 - 0.01, x2 + 0.01, y2 + 0.01)) if isinstance(e[2], COPPER) and id(e[2]) not in new]
        pads = self._pads_there({i.net.name for i in todo})
        while todo:
            group, more = [], [todo.pop()]
            while more:
                group.append(i := more.pop())
                joined = [o for o in todo if o.net.name == i.net.name and touching(i, o)]
                more += joined
                todo = [o for o in todo if not any(o is j for j in joined)]
            net = group[0].net.name
            if any(places_served(i, [o for o in there if o.net.name == net], [p for p in pads if p[2] == net], ()) for i in group):
                continue
            spots = [(mm(p), l) for i in group for p in ([i.position] if isinstance(i, Via) else [i.start, i.end]) for l in (room.copper if isinstance(i, Via) else [i.layer])]
            zones = [z for z in room.zones if z.net and any(l in z.layers and within(p, z) for p, l in spots)]
            if zones and not any(z.net.name == net for z in zones):
                out.append(Reason('net', {zones[0].net.name}, f'{drawn(group[0])} joins no pad of {net}: it would get the net of the zone it lies in, {zones[0].net.name}. Join it in the same block'))
        return out

    def _there_already(self, room):
        """What the pads that the block names, of parts that it does not move, were too near to before it, in words"""
        from .room import TRACK, solid
        out, made = [], {id(i) for _, i in (*self.new.values(), *self.created)}
        entries = [e for e in room.entries if isinstance(e[2], Pad) and e[2].id.value in self._named and (f := room.owner(e[2])) and f.id.value not in self._placed]
        room.read([e[0] for e in entries])
        for _, things, pad in entries:
            for t in things:
                if t.hole:
                    continue
                for h in room.hits(solid(TRACK, t.net, t.layers, t.core, t.r)):  # judged as a track would be
                    if h.short > 0.002 and id(h.thing.item) not in made and room.owner(h.thing.item) is not room.owner(pad):
                        out.append(f'{t.name} is ' + (f'in {h.thing.name}' if isinstance(h.thing.rule, set) else f'on {h.thing.name}' if h.gap <= 0 else f'{h.gap:.3f} mm from {h.thing.name} ({h.asked:g} asked)') +
                                   f' at {h.at[0]:g},{h.at[1]:g}')
        return list(dict.fromkeys(out))[:FEW]

    def __exit__(self, *why):
        try:
            done = super().__exit__(*why)
        except Unclean:
            self.document._before = self
            raise
        if not why[0]:  # else what it has read may be changed halfway
            self.document._before = self
        return done

    def report(self):
        self.read, self._around = self.read.after(self), None
        if self._drawn:  # one that hangs on nothing of its net takes that of the copper it lies on, and no rule check says so
            place = lambda i: (type(i), *([i.position.x, i.position.y] if isinstance(i, Via) else [i.layer, *sorted(((i.start.x, i.start.y), (i.end.x, i.end.y)))]))
            now = {place(i): i.net.name for i in (*self.read.tracks, *self.read.vias)}
            for i in self._drawn:
                if (net := now.get(place(i), i.net.name)) != i.net.name:
                    self.changes.append(f'! {drawn(i)} is of {net or "no net"} now: it joins that, and no pad of {i.net.name}. Join it in the same block')

    def _flipped(self, part, response):
        result, = FlipItemsResponse.FromString(response.value).flipped_items
        if result.status.code == ItemStatusCode.ISC_OK:
            part.item, part.turned = self.document.api._item_from_message(result.item), False
            self.changes.append(f'{part.ref} to the {part.side}, now {part.angle:g}°')


class Unclean(Problem):
    """Refused by `clean=True`"""


def in_short(option):
    return f'{option[0]:g},{option[1]:g}' if type(option) is tuple and len(option) == 2 and all(isinstance(x, (int, float)) for x in option) else str(option) if len(str(option)) < 80 else str(option)[:77] + '...'


def some_of(reasons, few):
    return '; '.join(r.text for r in reasons[:few]) + f'; and {len(reasons) - few} more' * (len(reasons) > few)


def drawn(item):
    if isinstance(item, Via):
        return f'via {item.net.name} at {mm(item.position)[0]:g},{mm(item.position)[1]:g}'
    return f'track {item.net.name} {layer_name(item.layer)} ' + ' - '.join(f'{x:g},{y:g}' for x, y in (mm(item.start), mm(item.end)))


def pads_of(part):
    """[(at, reach, net, layers)] of a part's pads"""
    return [(q.at, reach(q.item), q.net, q.layers) for q in part.pads]


def on_layers(pad):
    """The copper layers a pad is on."""
    return set(pad.padstack.layers)


def touching(i, o):
    """Where two tracks or vias touch."""
    if isinstance(i, Via) and isinstance(o, Via):
        return [mm(i.position)] if math.dist(mm(i.position), mm(o.position)) < (i.diameter + o.diameter) / 2e6 else []
    if isinstance(i, Via) or isinstance(o, Via):
        via, track = (i, o) if isinstance(i, Via) else (o, i)
        near = from_segment(mm(via.position), mm(track.start), mm(track.end)) < (via.diameter + track.width) / 2e6 - 1e-4
        return [mm(via.position)] if near else []
    if i.layer != o.layer:
        return []
    return ([e for e in (mm(o.start), mm(o.end)) if from_segment(e, mm(i.start), mm(i.end)) < i.width / 2e6] +
            [e for e in (mm(i.start), mm(i.end)) if from_segment(e, mm(o.start), mm(o.end)) < o.width / 2e6])


def cells_of(i):
    """The squares that a track or via reaches: two that touch have one in common"""
    ends = (mm(i.position),) * 2 if isinstance(i, Via) else (mm(i.start), mm(i.end))
    return squares(*ends, (i.diameter if isinstance(i, Via) else i.width) / 2e6)


def by_squares(items):
    out = collections.defaultdict(list)
    for i in items:
        for c in cells_of(i):
            out[c].append(i)
    return out


def squares(a, b, r):
    """The squares of a grid of 2 mm that the line a-b, `r` to each side, may reach."""
    steps = int(math.dist(a, b)) + 1
    points = ((a[0] + (b[0] - a[0]) * n / steps, a[1] + (b[1] - a[1]) * n / steps) for n in range(steps + 1))
    return {(x, y) for px, py in points for x in range(int((px - r - 0.5) // 2), int((px + r + 0.5) // 2) + 1)
            for y in range(int((py - r - 0.5) // 2), int((py + r + 0.5) // 2) + 1)}


def places_served(i, others, pads, zones):
    """At how many places a track or via touches anything of its net, a zone's layer counted as one. `others`: tracks and vias of the
    net; `pads`: (at, reach, net, layers); `zones`."""
    net = i.net.name
    if isinstance(i, Via):
        c = mm(i.position)
        held = sum(bool(touching(i, o)) for o in others) + sum(p[2] == net and math.dist(c, p[0]) < p[1] for p in pads)
        planes = len({l for z in zones if z.net.name == net and within(c, z) for l in z.layers})
        return held + planes if held or planes > 1 else 0  # a via down to one plane, from nothing
    ends = mm(i.start), mm(i.end)
    at = [p for o in others for p in touching(i, o)]
    at += [e for e in ends for p in pads if p[2] == net and i.layer in p[3] and math.dist(e, p[0]) < p[1]]
    at += [e for e in ends for z in zones if z.net.name == net and i.layer in z.layers and within(e, z)]
    # a pad that the track runs over on its way
    at += [p[0] for p in pads if p[2] == net and i.layer in p[3] and min(math.dist(e, p[0]) for e in ends) >= p[1]
           and from_segment(p[0], *ends) < i.width / 2e6]
    near = [min(ends, key=lambda e: math.dist(e, p)) for p in at]
    return len({e if math.dist(e, p) <= i.width / 1e6 else p for e, p in zip(near, at)})


def counted(items):
    kinds = collections.Counter('via' if isinstance(i, Via) else 'zone' if isinstance(i, Zone) else 'track' for i in items)
    return ', '.join(f'{n} {k}{"s" if n > 1 else ""}' for k, n in kinds.items())


def places(items, few=3):
    at = [mm(i.position if isinstance(i, Via) else i.start) for i in items if not isinstance(i, Zone)]
    return ' '.join(f'{x:g},{y:g}' for x, y in at[:few]) + (' ...' if len(at) > few else '') or 'zones'


def from_segment(p, a, b):
    """The distance of a point from the line a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy) if dx or dy else 0
    t = min(1, max(0, t))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def within(p, zone):
    """Whether a point is inside a zone's outline."""
    points = [mm(n.point) for n in zone.outline.outline.nodes if n.has_point]
    return sum((a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]
               for a, b in zip(points, points[1:] + points[:1])) % 2 == 1


def crossing(a, b):
    """Whether two convex shapes (lists of corners) overlap by more than a hair: no line along a side of one has the other wholly beyond it."""
    for shape in (a, b):
        for p, q in zip(shape, shape[1:] + shape[:1]):
            nx, ny = q[1] - p[1], p[0] - q[0]
            if not nx and not ny:
                continue
            ours = [nx * x + ny * y for x, y in a]
            theirs = [nx * x + ny * y for x, y in b]
            if max(ours) <= min(theirs) + 1e-6 * math.hypot(nx, ny) or max(theirs) <= min(ours) + 1e-6 * math.hypot(nx, ny):
                return False
    return True


def upright(x1, y1, x2, y2):
    """kicad-python's boxes of turned shapes have negative sizes."""
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def around(boxes):
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)

