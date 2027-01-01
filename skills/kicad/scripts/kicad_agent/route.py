"""`kc route`: lays the open lines of some nets with the router (router/ of the repository) on a copy of the open board, in a KiCad of its
own without a window. The open board stays as it is. What comes out is a plan: the copy with the new copper, judged by KiCad's rule
check, and a picture. Plans are in a directory that only this user can read, and go after a day."""
import collections
import contextlib
import fcntl
import fnmatch
import functools
import glob
import hashlib
import importlib.util
import itertools
import json
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import time

from . import progress, session as sessions
from .calllog import timed
from .children import all_there, end, end_with_us, how, needed, start
from .schematic import natural
from .session import PCB, PREFIX, Problem

ROUTER = f'{PREFIX}/bin/kicad-router'
if not os.path.exists(ROUTER) or not importlib.util.find_spec('kipy.proto.board.board_routing_rules_pb2'):
    raise Problem(f'the KiCad at {PREFIX} is older than `kc route`: it needs one from build/build.sh with GetRoutingRules, GetRatsnest and '
                  'bin/kicad-router')

from kipy.board_jobs import PlotSettings  # noqa: E402
from kipy.board_types import ArcTrack, BoardCircle, BoardSegment, BoardText, Track, Via, Zone, unwrap  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.errors import ApiError  # noqa: E402
from kipy.proto.board import board_routing_pb2, board_rules_pb2, board_types_pb2 as bt  # noqa: E402
from kipy.proto.common.commands import editor_commands_pb2  # noqa: E402
from kipy.proto.common.types.base_types_pb2 import RuleSeverity  # noqa: E402
from kipy.proto.common.types.enums_pb2 import HorizontalAlignment, VerticalAlignment  # noqa: E402

from .board import crossing, layer_name, on_layers, within as in_zone  # noqa: E402
from .boardio import FILLED, MM, PAD, VIA as NEW_VIA, Rules, alike, as_laid, bare_places, distance, flat, grid_steps, inside, lay, once as each_once, ratsnest, refill, simple, snapshot  # noqa: E402
from . import advice, bundle, current, steer as steering  # noqa: E402
from .facts import names as some, short, violations  # noqa: E402
from .look import cut, widened  # noqa: E402
from .pairs import lay_all, like_pairs, match, net_lengths  # noqa: E402
from .room import AHEAD, BETTER, PASTE, New, Room, around, line_of  # noqa: E402

ROOT = f'{tempfile.gettempdir()}/kicad-route-{os.getuid()}'
KEPT = 24 * 3600  # seconds a plan is there
STEPS, CELLS = (0.05, 0.1), 3e6  # mm, the router's grid: the finer one, which saves vias, if the board has no more cells than that
VIA = 4  # what the router takes a via for, in mm of track
LONG_OVER, THIN = 3, 0.5  # mm: along the track of another net on the next copper layer; laminate that is thin enough for that to matter (0.48: what KiCad takes for four layers if nobody has set it)
FAR = 10  # times the straight way, and 30 mm more than it: such a line is left open
FULL, DEAR = 0.5, 5  # an inner layer that zones fill more than that gets no tracks, unless it is a signal layer with a pour (POUR): that dear, as is an outer one declared a power plane
CUT_ANEW = 2  # mm that a net of --from may lie in copper of --spare and still begin as it is
NEAR = 2.5  # mm: whose tracks may close in an open line's pin
FIRST, LEAST = 0.75, 2  # what the first search gets of --seconds, as later ones and KiCad's router lay lines too; and seconds that any gets
PUSH, PUSHED = 8, 25  # seconds for a line that KiCad's router pushes for, and for how many it is asked
SPARED = 4  # what a mm of track costs in copper that --spare names, if it says no number
POUR = 10  # mm of other nets' tracks per cm2: on the demos planes have 8 at most, signal layers with a pour 13 at least
WAY = 3  # mm: so near to a pad a free place for its via is looked for
MANY, NEAR = 500, 5  # open lines of nets with a zone: of more only those are heeded that end so near to a new line, mm
ROOM = 1.0  # mm between nets that are to be of one length: meanders need it
TRIED = 10  # pieces of a net that nobody asked for: so many are tried without, each takes a filling of the zones
AT = 0.1  # mm to each side of a place where a rule is broken: nothing is laid there in the next plan
FEW = 12  # open lines told in full
OFF_GRID = "not on the router's grid of {step:.4g} mm"
A_PAIR = 'differential pairs among the nets to lay'
ANEW = 'Name them among the nets to lay, with --again: then they are laid anew'
# Why a net of --may-move stays, and what to do about it
STAYS = {'open themselves': 'Name them among the nets to lay', OFF_GRID: ANEW, 'an arc': ANEW, 'too near to something there': ANEW + '. Or move what is there',
         'in a group at least in part': 'Whoever made the group has to say if it may go', 'locked at least in part': 'Whoever locked them has to say if they may go',
         A_PAIR: 'With --single they are two tracks as any others', 'kept by --leave': 'Without that they may'}
LONG = 1.5  # seconds that KiCad may stand still without a word: most of it is the filling of the zones


def standstill(seconds):
    """How long KiCad with a window takes for what takes one without that many seconds, as test_apply.py --large measures it"""
    return 1.2 * seconds + 0.5


SEEDS, SMALL = 4, 5e6  # so many tries side by side, on boards of up to so many cells: each takes 200 bytes a cell


# ---- the plans' files

def plans(project, root=ROOT):
    """The directory of a project's plans. Those past their time go, of every project. root: `kc place` has its own"""
    os.makedirs(root, 0o700, exist_ok=True)
    s = os.lstat(root)
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise Problem(f'{root} is not a directory that only you can read: designs do not go there. Remove it')
    for d in glob.glob(f'{glob.escape(root)}/*/*/'):
        with contextlib.suppress(FileNotFoundError):  # another command has just taken it away
            if os.path.getmtime(d) < time.time() - KEPT:
                shutil.rmtree(d, ignore_errors=True)
    d = f'{root}/{os.path.basename(project)[:30]}-{hashlib.sha1(os.path.realpath(project).encode()).hexdigest()[:6]}'
    os.makedirs(d, exist_ok=True)
    return d


def kept(project, root=ROOT):
    """{number: directory} of the plans that are finished"""
    return {int(os.path.basename(os.path.dirname(p))): os.path.dirname(p) for p in sorted(glob.glob(f'{glob.escape(plans(project, root))}/*/plan.json'))}


def listed(project, root=ROOT):
    lines = []
    for number, d in sorted(kept(project, root).items()):
        with open(f'{d}/plan.json') as f:
            plan = json.load(f)
        lines += [f'{time.strftime("%H:%M", time.localtime(plan["made"]))} {plan["told"][0]}', f'  {plan["command"]}', f'  {d}/plan.png']
    return lines or ['no plans']


def dropped(project, number, root=ROOT):
    there = kept(project, root)
    if number != 'all' and (not number.isdigit() or int(number) not in there):
        raise Problem(f'no plan {number}; there are: {some(map(str, sorted(there))) or "none"}')
    for n, d in there.items():
        if number in ('all', str(n)):
            shutil.rmtree(d)


@contextlib.contextmanager
def new_plan(project, root=ROOT):
    """(number, directory) of a new plan. If it comes to nothing, nothing of it stays."""
    root = plans(project, root)
    with open(f'{root}/last', 'a+') as f:  # a number is not given twice, though its plan may be gone
        fcntl.flock(f, fcntl.LOCK_EX)  # another agent makes one too
        f.seek(0)
        number = int(f.read() or 0) + 1
        f.truncate(0)
        f.write(str(number))
    try:
        with end_with_us(lambda: shutil.rmtree(f'{root}/{number}', ignore_errors=True)):
            os.mkdir(f'{root}/{number}', 0o700)
            yield number, f'{root}/{number}'
    except BaseException:
        shutil.rmtree(f'{root}/{number}', ignore_errors=True)
        raise


def copied(s, path):
    """Writes the open board as it is now, its settings and rules as a new project `path`. Returns KiCad's revision of it, which is never a
    later one than what was written"""
    progress.at('copying the open board')
    mark = '' if s.headless else s.pcb.api.get_changes_since('').now
    s.pcb.api.save_as(path + '.kicad_pcb')
    revision = s.pcb.api.revision()  # saving a copy raises it, so it is asked for now, and the board read again after that
    if mark and (since := s.pcb.api.get_changes_since(mark)).complete and not since.changes:
        return revision  # not read again, which holds up the person's window for longer than saving it
    with open(path + '.kicad_pcb', 'w') as f:
        f.write(s.pcb.api.get_as_string())
    return revision


def rules_of(path):
    """The custom rules beside the project or copy `path`, as a copy gets them: from the disk, though KiCad may not have loaded a change yet, as
    when it asks the person whose version is to hold"""
    try:
        with open(path + '.kicad_dru') as f:
            return f.read()
    except FileNotFoundError:
        return ''


@contextlib.contextmanager
def opened(project, d):
    """The Session of a KiCad without a window that has the project, a copy in `d`. Its settings are there too: the person's are left alone."""
    progress.at('opening the copy in a KiCad of its own')
    os.makedirs(ROOT, 0o700, exist_ok=True)
    home, socket = f'{d}/settings', f'{ROOT}/agent-{os.getpid()}.sock'  # a socket's path must be short
    colors = f'{home}/{sessions.version()}/colors'
    os.makedirs(colors)
    with open(f'{colors}/plan.json', 'w') as f:
        json.dump(theme(), f)
    env = {k: v for k, v in os.environ.items() if k != 'KICAD_API_SOCKET'} | {
        'KICAD_CONFIG_HOME': home, 'XDG_DATA_HOME': f'{home}/data', 'XDG_CACHE_HOME': f'{home}/cache'}
    with open(f'{d}/kicad.log', 'w') as log:
        process = start([f'{PREFIX}/bin/kicad-cli', 'api-server', '--socket', socket], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    try:
        while not sessions.listens(socket):
            if process.poll() is not None:
                with open(f'{d}/kicad.log') as log:
                    raise Problem(f'the KiCad for the copy did not start ({how(process)}): {log.read()[-500:]}')
            time.sleep(0.05)
        client = sessions.client_at(socket, process=process, log=f'{d}/kicad.log')
        client.open_document(project + '.kicad_pcb', PCB)
        yield sessions.Session(project, socket, client)
    finally:
        needed.pop(process, None)
        end(process)
        shutil.rmtree(home, ignore_errors=True)


# ---- what is asked for

def pairs_in(text, what):
    """[(name, value)] of 'NAME=VALUE' each"""
    out = []
    for t in text:
        name, equals, value = t.rpartition('=')
        if not equals:
            raise Problem(f'{what}: write NAME=VALUE, not {t!r}')
        out.append((name, value))
    return out


def number_of(value, what):
    try:
        x = float(value)
    except ValueError:
        x = 0
    if not 0 < x < math.inf:
        raise Problem(f'{what}: {value!r} is not a number above 0')
    return x


def dearer(value):
    """What --spare NET=... says"""
    if (x := number_of(value, '--spare')) < 1:
        raise Problem(f'--spare: {value} would draw tracks into that copper; 1 only tells of them, 4 is usual, 20 is strict')
    return x


def matching(patterns, every):
    """The names among `every` that the patterns mean, a pattern being all of a name or its last part. A name as it stands comes first: it may have [ ] in it"""
    out = set()
    for p in patterns:
        found = {n for n in every if p in (n, n.split('/')[-1])} or {n for n in every if fnmatch.fnmatchcase(n, p) or fnmatch.fnmatchcase(n.split('/')[-1], p)}
        if not found:
            raise Problem(f'no net {p!r} on the board')
        out |= found
    return out


def box_of(text, option='--area'):
    try:
        a, b, c, d = map(float, text.split(','))
    except ValueError:
        raise Problem(f'{option} x1,y1,x2,y2 in mm, not {text!r}') from None
    return min(a, c), min(b, d), max(a, c), max(b, d)


def other_of_pair(name, every):
    """The other net of a differential pair, as KiCad tells them: names alike but for the last P and N, or + and -"""
    m = re.fullmatch(r'(.*)([PN+-])([\d_]*)', name)
    other = m and m[1] + dict(zip('PN+-', 'NP-+'))[m[2]] + m[3]
    return other if other in every else None


def wishes(a, board, rules_planes):
    """(planes, costs by layer as `snapshot` takes them, cost of a via, the layers treated so of our own accord) of --planes, --cost, --prefer"""
    plain = lambda name: layer_name(board.layer(name)).removesuffix('.Cu')
    copper = [layer_name(x).removesuffix('.Cu') for x in board.api.get_enabled_layers() if layer_name(x).endswith('.Cu')]

    def layer(name, what):
        if (found := plain(name)) not in copper:
            raise Problem(f'{what}: {name} is no copper layer')
        return found
    cost, via, prefer = {}, 1, {}
    for name, value in pairs_in(a.cost, '--cost'):
        if name == 'via':
            via = number_of(value, '--cost')
        else:
            cost[layer(name, '--cost')] = number_of(value, '--cost')
    for name, value in pairs_in(a.prefer, '--prefer'):
        if value not in ('h', 'v'):
            raise Problem(f'--prefer {name}: h or v, not {value!r}')
        prefer[layer(name, '--prefer')] = value
    if a.planes is None:
        planes, dear = rules_planes
        dear = {x: why for x, why in dear.items() if x not in cost}
    else:
        planes, dear = [layer(x, '--planes') for x in a.planes.split(',') if x and x != 'none'], {}
    why = {x: planes[x] for x in planes if x not in cost} if a.planes is None else {}
    planes = [x for x in planes if x not in cost]  # who gives it a price wants tracks there
    if not set(copper) - set(planes):
        raise Problem('no layer is left for tracks')
    cost.update(dict.fromkeys(dear, DEAR))
    return planes, {x: (cost.get(x, 1), prefer.get(x, '-')) for x in copper}, via, (why, dear)


def power_layers(pcb, board):
    """({inner layer that is a plane: why it is taken for one}, {layer that tracks better avoid: why}: outer ones that the board declares as power planes, where the
    parts' pads are, and inner signal layers with a pour between their tracks).
    A plane is what the board declares so, or what zones fill for the most part: KiCad calls each new layer `signal`, and few change that"""
    from .placeio import outline_area  # it needs this module
    with open(pcb) as f:  # the API does not tell a layer's type. The file is our own copy
        head = f.read(20000)
    power = [m[1].removesuffix('.Cu') for m in re.finditer(r'\(\d+ "([\w.]+\.Cu)" power\b', head)]
    filled = collections.defaultdict(collections.Counter)
    for z in board.api.get_zones():
        if z.proto.type == bt.ZT_COPPER:
            for layer, polygons in z.filled_polygons.items():
                filled[layer_name(layer).removesuffix('.Cu')][short(z.net.name) if z.net and z.net.name else 'no net'] += sum(area(flat(p.proto.outline)) - sum(area(flat(h)) for h in p.proto.holes) for p in polygons)
    whole = outline_area(board.api, board.api.get_footprints()) if board.outline() else math.inf
    planes = {x: 'declared a power plane' for x in power if x.startswith('In')}
    dear = {x: 'declared a power plane' for x in power if not x.startswith('In')}
    theirs = collections.defaultdict(collections.Counter)  # what other nets have there
    for t in board.api.get_tracks():
        if (x := layer_name(t.layer).removesuffix('.Cu')) in filled and short(t.net.name) not in filled[x]:
            theirs[x][t.net.name] += t.length() / MM
    for x, nets in filled.items():
        if x.startswith('In') and x not in planes and sum(nets.values()) > FULL * whole:
            of, mm = ' and '.join(n for n, v in nets.most_common(2) if v > 0.1 * whole), sum(theirs[x].values())
            if mm > POUR * whole / 100:
                dear[x] = f'has {mm:.0f} mm of tracks of {len(theirs[x])} nets in its {of} and is taken for a signal layer; if it is a plane: --planes {x}.Cu'
            else:
                planes[x] = f'a plane of {of}'
    return planes, dear


def area(p):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1]))) / 2


def lattice(part):
    """(pitch, {(column, row): pad}, from the part's frame to the board, back) of a part with a grid of pads, as a BGA; None if it is no such part"""
    a = math.radians(part.angle)
    back = lambda x, y: (x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a))
    to = lambda u, v: (u * math.cos(a) + v * math.sin(a), v * math.cos(a) - u * math.sin(a))
    turned = {tuple(round(v, 3) for v in back(*p.at)): p for p in part.pads}
    us, vs = (sorted({q[k] for q in turned}) for k in (0, 1))
    if len(us) < 4 or len(vs) < 4:
        return None
    pitch, across = (min((b - a for a, b in zip(s, s[1:]) if b - a > 0.05), default=0) for s in (us, vs))
    if not pitch or abs(pitch - across) > 0.005:
        return None
    return pitch, {(round((u - us[0]) / pitch), round((v - vs[0]) / pitch)): p for (u, v), p in turned.items()}, to, back


def via_places(part, rules, layers):
    """(pitch, places) between four pads each of a part with a grid of pads, where a via has little play: [(x, y, how far off its middle may
    be, mm)]. None if it is no such part"""
    if not (found := lattice(part)):
        return None
    pitch, index, *_ = found
    groups = {rules.group[p.net] for p in part.pads if p.net}
    layer = layers[0 if part.side == 'front' else -1]
    region = next((k for k, (on, lines, _) in enumerate(rules.regions) if layer in on and inside(lines[0], part.pads[0].at)), None)
    size = [rules.size(g, layer, region).via_diameter for g in groups]
    via = min(((x.min if region is not None else 0) or x.opt or x.min for x in size), default=0) / MM  # a region's least one is there to be used
    out = []
    for i, j in index:
        four = [index.get((i + di, j + dj)) for di in (0, 1) for dj in (0, 1)]
        if all(four):
            gap = min(rules.row(NEW_VIA, g, (PAD, rules.group.get(p.net, 0), None), layer, region)[0] or 0 for g in groups for p in four)
            half = max(shape[1] if (shape := simple(p.item, layer)) else 0 for p in four)  # a round pad's radius
            out.append((sum(p.at[0] for p in four) / 4, sum(p.at[1] for p in four) / 4, pitch / math.sqrt(2) - half - via / 2 - gap))
    return (pitch, out) if len(out) >= 9 and max(o[2] for o in out) >= 0 else None


def fitted(parts, rules, layers, step):
    """(step, a place on the grid, lines to tell): the grid of `step` through 0, 0, or if vias don't fit on it between the pads of a BGA, as one is
    turned by 45 degrees or has an odd pitch, a finer one laid through these places"""
    dense = {p.ref: (p, *found) for p in parts if len(p.pads) >= 16 and (found := via_places(p, rules, layers))}

    def hits(step, through, places):
        off = lambda v, t: abs((v - t) / step - round((v - t) / step)) * step
        return sum(math.hypot(off(x, through[0]), off(y, through[1])) <= play for x, y, play in places)
    grids = [(step, (0, 0), None)]
    for ref, (part, pitch, places) in dense.items():
        if part.angle % 45 == 0:  # else no upright grid goes through all
            way = pitch / 2 / (math.sqrt(2) if part.angle % 90 else 1)
            n = math.ceil(way / step - 1e-9)
            grids.append((way / n, places[0][:2], ref))
    count = lambda g: sum(hits(*g[:2], places) for _, _, places in dense.values())
    best = max(grids, key=lambda g: (count(g), g[2] is None))
    if count(best) < 1.1 * count(grids[0]):
        best = grids[0]
    told = []
    if best[2]:
        places = dense[best[2]][2]
        told.append(f'the grid is {best[0]:.4f} mm, laid through {best[2]}: it has {hits(*best[:2], places)} of the {len(places)} places for a via between the pads there, that of {step} mm has {hits(step, (0, 0), places)}')
    told += [f'{ref}: only {k} of {len(places)} places for a via between its pads are on the grid' + (f', which follows {best[2]}' if best[2] else '') + ('' if part.angle % 45 == 0 else f', as it is turned by {part.angle:g} degrees')
             for ref, (part, _, places) in dense.items() if ref != best[2] and (k := hits(*best[:2], places)) < 0.8 * sum(o[2] >= 0 for o in places)]
    return *best[:2], told


# ---- the work

def copper(board):
    return {x.id.value: x for x in (*board.get_tracks(), *board.get_vias())}


def off_the_zone(api, items, zones):
    """{id: [places]} of those pads, tracks and vias of a net, {id: item}, that are not joined to the largest part of it that is on one of its zones"""
    joined = lambda x: {i.id.value for i in api.get_connected_items(x)} | {x.id.value}
    left = items.keys() & {i for z in zones for i in joined(z)}
    home = set()
    while len(left) > len(home):  # a zone is one item in KiCad's eyes, its filled pieces may be several
        part = joined(items[min(left)]) & items.keys()
        left, home = left - part, max(home, part, key=len)
    return {i: [(p.x / MM, p.y / MM) for p in ((x.position,) if hasattr(x, 'position') else (x.start, x.end))] for i, x in items.items() if i not in home}


def in_pieces(items):
    """New tracks and vias of a net as lists of those that hang together by their ends"""
    pieces = []  # (places, items)
    for x in items:
        at = {(p.x, p.y) for p in ((x.position,) if isinstance(x, Via) else (x.start, x.end))}
        touched = [p for p in pieces if p[0] & at]
        pieces = [p for p in pieces if not p[0] & at] + [(at.union(*(p[0] for p in touched)), [x, *(y for p in touched for y in p[1])])]
    return [p[1] for p in pieces]


def as_it_lies(item):
    """Where a track or via lies and how large it is: to tell whether it has been moved"""
    return (item.position.x, item.position.y, item.diameter) if isinstance(item, Via) else (*sorted(((item.start.x, item.start.y), (item.end.x, item.end.y))), item.layer, item.width)


def pushed_through(api, edge, layers, width=None, seconds=PUSH):
    """Has KiCad's interactive router lay this open line, pushing others aside. Returns whether it did"""
    r = board_routing_pb2.RouteConnection(mode=board_routing_pb2.RM_SHOVE, max_seconds=seconds)
    r.header.document.CopyFrom(api.document)
    r.start.item.CopyFrom(edge.start.item)
    r.end.item.CopyFrom(edge.end.item)
    r.net.name = edge.net.name
    r.layers.extend(layers)
    if width:
        r.track_width.value_nm = round(width * MM)
    try:
        return api.client.send(r, board_routing_pb2.RouteConnectionResponse).status == board_routing_pb2.RTS_OK
    except ApiError:  # an end that it can't begin at
        return False


def along(item):
    """Places on a track or via, no more than NEAR apart, mm"""
    ends = [(p.x / MM, p.y / MM) for p in ((item.position,) if isinstance(item, Via) else (item.start, item.end))]
    n = math.ceil(math.dist(ends[0], ends[-1]) / NEAR) or 1
    return [tuple(p + (q - p) * k / n for p, q in zip(ends[0], ends[-1])) for k in range(n + 1)]


def middle(item):
    return tuple(sum(v) / 2 for v in zip(*(along(item)[k] for k in (0, -1))))


def cell(x, y):
    return int(x / NEAR), int(y / NEAR)


def cells_round(places):
    """The cells of these places, and those next to them"""
    return {(i + di, j + dj) for i, j in {cell(*p) for p in places} for di in (-1, 0, 1) for dj in (-1, 0, 1)}


def free(board, nets, within=None):
    """Ids of the tracks and vias that may be laid anew: of these nets, not locked, in no group, all of it inside"""
    grouped = {i.value for g in board.get_groups() for i in g.proto.items}
    ok = lambda p: not within or (within[0] <= p.x / MM <= within[2] and within[1] <= p.y / MM <= within[3])
    return {i for i, x in copper(board).items() if x.net.name in nets and not x.locked and i not in grouped
            and all(map(ok, (x.position,) if isinstance(x, Via) else (x.start, x.end)))}


@timed('tools')
def router(d, k, text, options, threads, seeds):
    """Runs it, behind what the person does: with several seeds side by side, since chance decides about the last lines. Returns the
    lines of the best result, split, and leaves it in `d`/result`k`"""
    with open(f'{d}/snapshot{k}', 'w') as f:
        f.write(text)
    threads = threads or max(1, len(os.sched_getaffinity(0)) // 2)
    seeds = min(seeds, threads)
    ear = steering.listening(d, k, text, [w[1] for w in (x.split() for x in text[:4000].split('\n')) if w and w[0] == 'layer'])
    running, done, t0, until = {}, {}, time.time(), math.inf

    def far():
        """How far the tries are, and what comes of it as it looks now: who sees that it cuts what it may not need not wait for the end"""
        with open(max(glob.glob(f'{glob.escape(d)}/router{k}.*.log'), key=os.path.getmtime)) as f:
            return f'{len(running)} tries at work, one of them: {steering.state(f.read())}'
    progress.at('searching', far)
    try:
        for seed in range(1, seeds + 1):
            with open(f'{d}/router{k}.{seed}.log', 'w') as log:
                running[seed] = start(['nice', '-n', '10', ROUTER, f'{d}/snapshot{k}', f'{d}/result{k}.{seed}', f'seed={seed}', f'threads={threads // seeds}', f'steer={ear}', *options],
                                                 stderr=log)
        while running and time.time() < until:
            time.sleep(0.05)
            all_there()
            for seed, process in list(running.items()):
                if process.poll() is not None:
                    del running[seed]
                    with open(f'{d}/router{k}.{seed}.log') as f:
                        log = f.read()
                    m = re.search(r'polished: (\d+) open, (\d+) starved, ([\d.e+]+) mm, (\d+) vias', log)
                    if process.returncode or not m:
                        raise Problem(f'the router failed: {log.strip()[-500:] or f"signal {-process.returncode}"}')
                    crossed = re.search(r'(\d+) of the soft ones have to go', log)
                    done[int(m[1]) + 2 * int(crossed[1] if crossed else 0), int(m[2]), float(m[3]) + 4 * VIA * int(m[4])] = seed
                    if m[1] == '0':  # the others get half as long again to do it better
                        until = min(until, time.time() + (time.time() - t0) / 2)
    finally:
        for process in running.values():
            process.kill()
            process.wait()
    progress.at('laying what was found')
    os.replace(f'{d}/result{k}.{done[min(done)]}', f'{d}/result{k}')
    with open(f'{d}/result{k}') as f:
        return [line.split() for line in f]


def judged(board, accepted=False):
    """KiCad's markers by what they are about. Open lines are not among them: those are counted by `ratsnest`. accepted: with those the person has accepted, of
    the severity RS_EXCLUSION. KiCad knows these by their place: where that is another afterwards, they are errors like others"""
    progress.at('checking the rules')
    out = collections.defaultdict(list)
    for m in board.api.run_drc(report_all_track_errors=True, require_zones_filled=True, report_only=True):
        if (accepted or not m.excluded) and m.error_type != board_rules_pb2.DRCET_UNCONNECTED_ITEMS:
            out[m.error_type, m.severity, tuple(sorted(i.value for i in m.items)), round(m.position.x_nm / 1e5), round(m.position.y_nm / 1e5)].append(m)
    return out


def plan(s, a, work=None):
    """Makes a plan for the project of Session `s`, by the arguments `a` of `kc route`, or of another command that has its own `work` to do on the copy.
    Returns the lines to tell."""
    work = work or lay_open
    if work is lay_open and not (a.nets or a.at or a.area or a.all or a.bundle or a.start):
        raise Problem("say what to lay: nets ('SPI_*' CLK), --at U3, --area x1,y1,x2,y2, --bundle, --from PLAN or --all")
    if work is lay_open and a.inside and not a.area:
        raise Problem('--inside goes with --area')
    matching([*a.nets, *a.may_move, *(a.single if work is lay_open else ())], {n.name for n in s.pcb.api.get_nets() if n.name})  # before anything is copied
    a.power = f'{s.project}.power.toml'
    name, t0 = os.path.basename(s.project), time.time()
    with progress.told(a.command, 'copying the open board'), new_plan(s.project) as (number, d):
        copy = f'{d}/{name}'
        revision = copied(s, copy)
        read_only = s.pcb.read_only()
        with opened(copy, d) as c:
            try:
                told, made = work(c, a, d)
            except ValueError as e:  # of boardio: a rule that can't be kept to
                raise Problem(f'nothing laid: {e}') from None
        if made is None:
            shutil.rmtree(d)
            return told
        told[0] = f'plan {number}: {told[0]}, {time.time() - t0:.0f} s' + (f', {made.pop("searched"):.0f} of them searching' if 'searched' in made else '')
        if read_only:
            told.append("the open board is read-only, in an older format: this plan can go on it only after converting the project for good, which the "
                        'person decides: ask them')
        told.append(f'{d}/plan.png\n  {made.pop("picture")}')
        command = shlex.join(['kc', *a.line])
        told.append(f'The open board is as it was. This plan came from: {command}' + ('' if read_only else '\nNothing was laid: there is nothing to put on it' if not made['new'] and not made['removed'] else f'\n`kc route --apply {number}` puts it on the board' + (', WITH ITS ERRORS' if made.get('errors') else '') + (f'; KiCad stands still for some {standstill(made["seconds"]):.0f} s then, so tell the person first' if standstill(made['seconds']) > LONG else '')))
        with open(f'{d}/edits.pb', 'wb') as f:
            f.write(made.pop('edits'))
        with open(f'{d}/plan.json', 'w') as f:
            json.dump(dict(made=time.time(), command=command, told=told, revision=revision, rules=rules_of(copy), **made), f)
        return told


def keep_off(board, areas):
    """The boxes of --keep-off as rule areas. On the copy only: so the router, KiCad's pairs and meanders and the rule check all go by them"""
    if not areas:
        return
    with board.edit('keep off') as e:
        for text in areas:
            place, _, on = text.partition(':')
            on, _, what_ = on.partition(':')
            if what_ not in ('', 'tracks'):
                raise Problem(f'--keep-off {text}: after the layers only `:tracks`, which lets vias through')
            x1, y1, x2, y2 = box_of(place, '--keep-off')
            e.zone(None, on.split(',') if on else [layer_name(x) for x in board.api.get_enabled_layers() if layer_name(x).endswith('.Cu')], [(x1, y1), (x2, y1), (x2, y2), (x1, y2)], keepout=what_ or 'tracks vias')


def lay_open(c, a, d):
    """What `plan` does on the copy, open in Session `c`. Returns the lines to tell, and what is to be kept (None: there was nothing to lay)"""
    board, api = c.pcb, c.pcb.api
    keep_off(board, a.keep_off)
    refill(api)
    every = {n.name for n in api.get_nets() if n.name}
    parts = {p.ref: p for p in board.parts()}
    pads = [p for part in parts.values() for p in part.pads]
    edges = ratsnest(api)
    was_open = collections.Counter(e.net.name for e in edges)
    box = box_of(a.area) if a.area else None

    # Which nets
    asked = matching([*a.nets, *(x for t in a.bundle for x in t.split(','))], every)
    begin, replaced = [], set()  # what --from has laid, and the ids of what it takes up for that
    if a.start:
        if a.pairs or a.match or a.bundle or a.swap or a.inside:
            raise Problem('--from goes with none of --pairs, --match, --bundle, --swap and --inside')
        there = f'{os.path.dirname(d)}/{a.start}'
        if not os.path.exists(f'{there}/plan.json'):
            raise Problem(f'--from {a.start}: no such plan of this project, see `kc route --plans`')
        with open(f'{there}/edits.pb', 'rb') as f:
            begin = [unwrap(x) for x in editor_commands_pb2.ApplyEdits.FromString(f.read()).as_read[1].items]
        with open(f'{there}/plan.json') as f:
            was = json.load(f)
        replaced = set(was['removed'])
        if not asked and not a.at and not box and not a.all:
            asked = set(was['names']) & every
    for t in a.at:
        found = [p for p in pads if str(p) == t or p.part.ref == t]
        if not found:
            raise Problem(f'no part or pad {t!r} on the board')
        asked |= {p.net for p in found if p.net}
    if box:
        asked |= {p.net for p in pads if p.net and box[0] <= p.at[0] <= box[2] and box[1] <= p.at[1] <= box[3]}
    if a.all:
        asked |= set(was_open)
    singles = matching(a.single, every) if a.single else set()
    in_bundles = {n for n in matching([x for t in a.bundle for x in t.split(',')], every) if other_of_pair(n, every)} - singles if a.bundle else set()
    singles |= in_bundles  # who names them there wants them there
    twins = {m for n in asked - singles if other_of_pair(n, every) for m in (n, other_of_pair(n, every))}
    poured = {z.net.name for z in api.get_zones() if z.proto.type == bt.ZT_COPPER and z.net and z.net.name}
    names = asked - twins
    if not a.again:
        names = {n for n in names if was_open[n]}
    told = []
    open_twins, pairs = sorted(n for n in twins if was_open[n]), []
    if a.pairs:
        if not hasattr(board_routing_pb2, 'RouteDiffPair'):
            raise Problem(f'the KiCad at {PREFIX} cannot lay pairs: --pairs needs one with RouteDiffPair')
        if a.may_move or a.inside:
            raise Problem('--pairs does not go with --may-move or --inside yet')
        pairs = sorted({tuple(sorted((n, other_of_pair(n, every)), key=lambda x: x[-1] in 'N-' or 'N' in x[-3:])) for n in (twins if a.again else open_twins)})
        if single := sorted(asked - twins - singles) if a.nets else ():
            told.append(f'no pairs by their names, so laid as single tracks: {some(single, 8)}. KiCad knows a pair by names that differ in the last P and N, or + and -, only')
    elif skipped := sorted(twins) if a.again else open_twins:
        told.append(f'left alone, differential pairs: {some(skipped)}. --pairs lays them side by side; as two single tracks: --single')
    for x, y, how in like_pairs([(p.net, p.part.ref, p.at) for p in pads if p.net]):
        if {x, y} & (asked - singles):
            told.append(f'{short(x)} and {short(y)} look like a differential pair. KiCad knows one only by P and N, or + and -, at the end of the names: `{how}`, then --pairs lays them side by side')
    if not names and not pairs:
        return ['nothing to lay: ' + ('all that is asked for are differential pairs, and those go with --pairs only' if twins and (a.again or open_twins) and asked <= twins else
                                      'all of these nets are whole' + (' but the pairs' if open_twins else '')), *told], None
    within = box if a.inside else None
    give = matching(a.may_move, every) - names - twins if a.may_move else set()
    of_pairs = {n for p in pairs for n in p}

    # On what terms
    own_planes = power_layers(f'{c.project}.kicad_pcb', board)
    planes, costs, via, (of_power, dear) = wishes(a, board, own_planes)
    whole_planes = advice.fills(api, own_planes[0])
    from .placeio import GROUND  # it needs this module
    supplies = {(k, n): v for (k, n), v in advice.fills(api, {layer_name(x).removesuffix('.Cu') for x in api.get_enabled_layers()}).items() if not GROUND.search(n)}
    costly = {}  # {net: what a mm in its filled copper costs others}
    for t in a.spare:
        name, equals, times = t.rpartition('=')
        costly |= dict.fromkeys(matching([name if equals else t], every), dearer(times) if equals else SPARED)
    loaded, unfit_ = current.carried(a.power, parts.values())
    told += unfit_
    if of_file := sorted({n for _, n in supplies if n not in costly and n in loaded and max(loaded[n]['cont'], loaded[n]['peak']) >= current.LEAST}):
        costly |= dict.fromkeys(of_file, SPARED)
        told.append(f'spared, as by {os.path.basename(a.power)} they carry current: {some([f"{short(n)} ({current.amps(loaded[n])})" for n in of_file], 8)}')
    if bare_ := sorted(n for n in costly if n not in {x for _, x in supplies} and not GROUND.search(n)):
        raise Problem(f'--spare {some(bare_)}: no filled copper of it on the board')
    widths = [(n, number_of(v, '--width')) for pattern, v in pairs_in(a.width, '--width') for n in matching([pattern], every)]
    apart, keep_apart = [], []
    for both, v in pairs_in(a.apart, '--apart'):
        if both.count(',') != 1:
            raise Problem(f"--apart 'ONE,OTHER=MM', not {both!r}")
        one, other = (matching([x], every) for x in both.split(','))
        apart.append((both, one, other, number_of(v, '--apart')))
        keep_apart.append((*both.split(','), apart[-1][-1]))
    groups = []  # to be of one length: (as asked, nets, mm)
    for what, v in pairs_in(a.match, '--match'):
        if not hasattr(board_routing_pb2, 'MatchLengths'):
            raise Problem(f'the KiCad at {PREFIX} cannot match lengths: --match needs one with MatchLengths')
        group = matching(what.split(','), every)
        if bad := sorted(group & twins or group & poured):
            raise Problem(f'--match: {some(bad)}: not for pairs, nor for nets with a zone')
        if len(group) < 2 or not group <= names:
            raise Problem(f'--match {what!r}: it takes two nets or more, all of them to be laid now; with --again if they lie already')
        groups.append((what, group, number_of(v, '--match')))
        keep_apart += [(x, y, ROOM) for i, x in enumerate(what.split(',')) for y in what.split(',')[i:]]
    of_groups = {n for _, group, _ in groups for n in group}
    layers = [x for x in api.get_enabled_layers() if layer_name(x).endswith('.Cu')]
    rules = Rules(api, sorted(layers, key=lambda x: (x == bt.BL_B_Cu, x)))
    if by_amps := current.as_wide(loaded, names - poured - {n for n, _ in widths}, parts.values(), rules):
        widths += by_amps.items()
        told.append(f'as wide as their current wants, by {os.path.basename(a.power)}: {some([f"{short(n)} {w:g} mm ({current.amps(loaded[n])})" for n, w in sorted(by_amps.items())], 8)}. --width says otherwise')
    x1, y1, x2, y2 = board.outline() or (0, 0, 1e3, 1e3)
    cells = lambda s: (x2 - x1) * (y2 - y1) / s ** 2 * len(layers)
    step = next((s for s in STEPS if cells(s) <= CELLS), STEPS[-1])
    step, through, fits = fitted([p for p in parts.values() if any(q.net in names | give for q in p.pads)], rules, rules.layers, step)
    told += fits
    job = lambda gone=(), nets=None, near=False, on=None, **more: snapshot(api, step, planes if on is None else [layer_name(x)[:-3] for x in rules.layers if x != on], names - of_groups if nets is None else nets, costs, [] if near else keep_apart, gone=gone, within=within, widths=widths, rules=rules, through=through, spare=dict.fromkeys({n for _, n in supplies}, 1) | costly, **more)

    spent = [0]  # seconds of searching

    def search(k, text, share, seeds, *more, aside=()):
        """aside: nets that take part, but what is laid of them is left away again"""
        t = time.time()
        result = router(d, k, text, [f'seconds={0.7 * share:.1f}', f'tidy={0.2 * share:.1f}', f'via={VIA * via:g}', f'paste={PASTE}', f'better={BETTER}', *more], a.threads, seeds)
        spent[0] += time.time() - t
        if aside:
            names_ = {n.replace(' ', '_') for n in aside}  # as they are in the router's text
            ids = {w[1] for w in map(str.split, text.split('\n')) if w and w[0] == 'net' and w[3] in names_}
            result = [w for w in result if w[0] not in ('track', 'via', 'open') or w[1] not in ids]
            with open(f'{d}/result{k}', 'w') as f:
                f.writelines(' '.join(w) + '\n' for w in result)
        return result

    if a.bundle and (a.pairs or a.match or a.may_move or a.swap):
        raise Problem('--bundle goes with none of --pairs, --match, --may-move and --swap: lay the bundle in a plan of its own first')
    exchange, moved_to = None, {}
    if a.swap:
        from .swap import Swap, asked as exchanged
        if a.pairs or a.match or a.again or a.may_move or a.inside:
            raise Problem('--swap goes with none of --pairs, --match, --again, --may-move and --inside: lay the rest in a plan of its own afterwards')
        groups_, part = exchanged(a.swap, a.fix, names, parts)
        series = [p for r, p in parts.items() if any(fnmatch.fnmatchcase(r, x) for x in a.series)]
        if a.series and not series:
            raise Problem(f'--series: no part {some(a.series)} on the board')
        plugged = matching(a.plug, every) if a.plug else {z.net.name for z in api.get_zones() if z.proto.type == bt.ZT_COPPER and z.net and z.net.name and rules.layers[0 if part.side == 'front' else -1] not in z.layers} - names
        threads = a.threads or max(1, len(os.sched_getaffinity(0)) // 2)
        fit = int(os.sysconf('SC_AVPHYS_PAGES') * os.sysconf('SC_PAGE_SIZE') / 2 / (200 * cells(step)))  # so many tries have room in memory

        def best(name, text, share, many, tidy, *more):
            seeds = max(1, min(threads if many else SEEDS if cells(step) <= SMALL else threads // 7, fit))
            return search(f'-{name}', text, a.seconds * share, seeds, f'seconds={(0.9 - tidy) * share * a.seconds:.0f}', f'tidy={tidy * share * a.seconds:.0f}', *more)
        exchange = Swap(board, groups_, part, names, {p.net for p in part.pads} & plugged, series, rules, rules.layers, lattice, lambda nets, as_net: job(nets=nets, as_net=as_net)[0], best)
        moved_to = exchange.run()
        exchange.give()
        refill(api)
        parts = {p.ref: p for p in board.parts()}
        pads, edges, rules = [p for part in parts.values() for p in part.pads], ratsnest(api), Rules(api, rules.layers)
        was_open = collections.Counter(e.net.name for e in edges)
        told += exchange.told(moved_to)

    errors_before, before = judged(board), copper(api)
    if bad := [m for ms in errors_before.values() for m in ms if m.error_type == board_rules_pb2.DRCET_INVALID_OUTLINE]:
        raise Problem(f'the board outline is malformed ({bad[0].description} at {bad[0].position.x_nm / 1e6:.2f},{bad[0].position.y_nm / 1e6:.2f}): a plan on it '
                      'would be checked against nothing. Mend it first, `kc drc` says where')
    boxes = [box_of(x, '--leave') for x in a.leave if x.count(',') == 3]
    of_them = matching([x for x in a.leave if x.count(',') != 3], every)

    def in_a_box(x):
        line = line_of(x)
        return any(any(b[0] <= p[0] <= b[2] and b[1] <= p[1] <= b[3] for p in line) or any(crossing([p, q], [(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])]) for p, q in zip(line, line[1:])) for b in boxes)
    stays = {i for i, x in before.items() if x.net.name in of_them or in_a_box(x)}
    loosen = lambda nets, within=None: free(api, nets, within) - stays
    gone, laid, head = loosen(names | of_pairs, within) if a.again else set(), [], ''
    if exchange:
        laid = exchange.paths
        api.create_items(each_once(exchange.items(), copper(api).values()))
        refill(api)
    lie = {x.net.name for x in before.values()}
    held = dict.fromkeys(matching(a.may_move, every) & twins & lie if a.may_move else (), (A_PAIR, None))  # nets of --may-move that stay: {net: (why, where or None)}
    if give:
        may = loosen(give)
        # What lies on something since a part was put there has to go anyway, piece by piece; the router joins what is left of the net
        amiss = board_rules_pb2.DRCET_CLEARANCE, board_rules_pb2.DRCET_SHORTING_ITEMS, board_rules_pb2.DRCET_HOLE_CLEARANCE, board_rules_pb2.DRCET_TRACKS_CROSSING
        on_others = {i for kind, _, items, *_ in errors_before if kind in amiss for i in items if i in may and before[i].net.name not in poured | of_pairs}
        if on_others:
            names |= (under := {before[i].net.name for i in on_others})
            give -= under
            gone |= on_others
            told.append(f'taken up, as they lay on something else or too near to it: {len(on_others)} tracks and vias of {some(sorted(under))}')
        strange = {}
        for i, x in before.items():
            if x.net.name in give and i not in may:
                held.setdefault(x.net.name, ('kept by --leave' if i in stays else 'locked at least in part' if x.locked else 'in a group at least in part', middle(x)))
        give -= set(held)
        laid = as_laid(api, [x for x in (*before.values(), *begin) if x.net.name in give and x.id.value not in replaced], head := job(gone)[0][:4000], strange)
        held |= {n: ('an arc' if hasattr(x, 'mid') else OFF_GRID, middle(x)) for n, x in strange.items()}
        # Those that the router can't take as they lie stay where they are: it would have to find another way for them, and might not
        text, numbers, _ = job(gone | loosen({n for n, _ in laid}), names - of_groups | {n for n, _ in laid})
        text += ''.join(f'laid {i} {corners}\n' for net, corners in laid for i, n in numbers.items() if n == net)
        unfit = {numbers[int(w[1])]: (float(w[2]), float(w[3])) if len(w) > 2 else None for w in search('fit', text, 0, 1, 'gentle=1', 'tidy=0', 'polish=0') if w[0] == 'unfit'}
        held |= {n: ('open themselves', None) if was_open[n] else ('too near to something there', at) if at else (OFF_GRID, None) for n, at in unfit.items()}
        laid = [(n, x) for n, x in laid if n not in unfit]
        held |= dict.fromkeys((give & lie) - {n for n, _ in laid} - set(held), (OFF_GRID, None))
        give = {n for n, _ in laid}
        gone |= loosen(give)

    came = {x.id.value: x for x in (*before.values(), *begin) if x.id.value not in replaced}.values()
    if begin:
        begin = [x for x in begin if x.net.name in names]
        cut = advice.lies_in({(k, n): v for (k, n), v in supplies.items() if n in costly}, begin)
        anew = {n for n, mm in cut.items() if mm >= CUT_ANEW}
        begun = as_laid(api, [x for x in begin if x.net.name not in anew], head := job()[0][:4000])
        laid = laid + begun
        told.append(f'FROM PLAN {a.start}: {len({n for n, _ in begun})} of {len(names)} nets begin as they lie there' + (f'; anew, as they cut what --spare names: {some(sorted(anew, key=lambda n: -cut[n]), 12)}' if anew else ''))

    came = [x for x in came if x.net.name in {n for n, _ in laid}] if head else []  # the nets that are `laid`, as they lie

    # The filled zones lose something to the tracks: what that opens is laid in the next round. What the router found no way for is not
    # tried again: the first round's copper is fixed then
    stuck, rivals, spare, detours = {}, collections.defaultdict(set), [], {}
    late, unasked = set(), 0  # nets whose turn did not come, and how many were not asked if they can do with fewer vias

    def heed(result, numbers):
        """Why lines stayed open, and where vias could be spared"""
        nonlocal late, unasked
        by_word = {n.replace(' ', '_'): n for n in numbers.values()}  # as they are in the router's text
        late, unasked = {numbers[int(w[1])] for w in result if w[0] == 'open' and w[3] == 'no-time'}, sum(int(w[1]) for w in result if w[0] == 'unasked')
        for w in result:
            if w[0] == 'open' and w[3] != 'no-time':  # that is tried again in the next round
                stuck.setdefault(numbers[int(w[1])], (w[3] == 'no-way', [(float(x), float(y)) for x, y in zip(w[4::2], w[5::2])]))
            elif w[0] == 'far':
                detours[numbers[int(w[1])]] = f'{float(w[2]):.0f} mm with {w[3]} vias for {float(w[4]):.1f} mm'
            elif w[0] == 'clash':
                rivals[by_word[w[3]]].update(by_word[x] for x in w[4:])
            elif w[0] == 'vias' and int(w[3]) < int(w[2]):
                spare.append((float(w[4]), numbers[int(w[1])], int(w[2]), int(w[3])))

    def back(nets=None, to=before):
        """The copper as it was, of these nets or all; `to`: as `copper` told it"""
        now = copper(api)
        ours = lambda x: nets is None or x.net.name in nets
        changed = {i for i, x in now.items() if i in to and (x.net.name != to[i].net.name or as_it_lies(x) != as_it_lies(to[i]))}  # a via that was pushed keeps its id
        api.remove_items([x for i, x in now.items() if i in changed or i not in to and ours(x)])
        api.create_items([x for i, x in to.items() if i in changed or i not in now and ours(x)])
        refill(api)

    # Open nets with a zone that are not asked for: their pads still need a via, and new lines may close them in
    room_for = set() if a.no_keep_room else {n for n in poured if was_open[n]} - names
    nets = {n.name: n for n in api.get_nets()}

    # Of nets with a zone that nobody asked for only what the new lines cut off is joined again: what was open before is told, not laid
    by_net, zones_of = collections.defaultdict(dict), collections.defaultdict(list)
    for x in (*api.get_pads(), *copper(api).values(), *api.get_zones()):
        if x.net and x.net.name in poured - names - of_pairs and was_open[x.net.name]:
            zones_of[x.net.name].append(x) if isinstance(x, Zone) else by_net[x.net.name].update({x.id.value: x})
    were_apart = {n: off_the_zone(api, items, zones_of[n]) for n, items in by_net.items()}
    old = lambda e: any(x.item.value in were_apart.get(e.net.name, ()) for x in (e.start, e.end))

    def cut_only(text, numbers):
        """The router's text without the places of these"""
        there = {str(i): {(round(x, 3), round(y, 3)) for places in were_apart[n].values() for x, y in places} for i, n in numbers.items() if n in were_apart}
        return '\n'.join(line for line in text.split('\n') if not line.startswith('term ') or (w := line.split(None, 6))[1] not in there or (round(float(w[4]), 3), round(float(w[5]), 3)) not in there[w[1]])

    def only_near(cells, text, numbers, but=()):
        """The router's text without those pads of them that are elsewhere, or at the places `but`: each takes a search"""
        ids = {str(i) for i, n in numbers.items() if n in room_for}
        return '\n'.join(line for line in text.split('\n') if not line.startswith('term ') or (w := line.split(None, 6))[1] not in ids or
                         cell(*(at := (float(w[4]), float(w[5])))) in cells and (round(at[0], 3), round(at[1], 3)) not in but)

    def with_vias(room, ends):
        """(tracks and vias, ends without): for each of these ends, (net, place, layers), a via to the largest piece of its zone on some layer with a
        straight track to it, where there is a free place. What is given to one is taken for the next"""
        room.read([around([at], WAY + AHEAD) for _, at, _ in ends])
        out, made = [], []
        for n, at, on in ends:
            big = lambda x: (x[1][2] - x[1][0]) * (x[1][3] - x[1][1])
            planes_ = sorted((max(pieces, key=big) for pieces in room.fills(n).values() if pieces), key=big, reverse=True)  # the largest piece on each layer: any of them will do
            size = lambda k, layers: max(max(getattr(s, k).opt, getattr(s, k).min) for s in (rules.size(rules.group[n], x) for x in layers))
            for layer, plane in itertools.product(on, planes_):
                v, t = Via(), Track()
                v.net = t.net = nets[n]
                v.diameter, v.drill_diameter, t.layer, t.width = size('via_diameter', room.copper), size('via_drill', room.copper), layer, size('track_width', [layer])
                t.start = t.end = Vector2.from_xy(*(round(x * MM) for x in at))
                if place := room.free(New(v, room.copper), at, WAY, New(t, room.copper), [plane[2]]):
                    v.position = t.end = Vector2.from_xy(*(round(x * MM) for x in place))
                    room.add(v)
                    room.add(t)
                    made += [v, t]
                    break
            else:
                out.append((n, at, on))
        return made, out

    def loose_ends(edges, on_pieces=False):
        """[(net, place, layers)] of the ends of these open lines that are no zones. on_pieces: for one that is a cut off piece of a fill the pad on it, too"""
        zones = {z.id.value: z for z in api.get_zones()}
        ends = [(e.net.name, (x.position.x_nm / MM, x.position.y_nm / MM), tuple(y for y in x.layers if y in layers)) for e in edges for x in (e.start, e.end) if x.item.value not in zones]
        outlines = functools.cache(lambda net: [(layer, line, abs(area(line))) for z in zones.values() if z.net and z.net.name == net for layer, ps in z.filled_polygons.items() for p in ps for line in [flat(p.proto.outline)]])
        for e in edges if on_pieces else ():
            for x in (e.start, e.end):
                if x.item.value in zones:
                    at, found = (x.position.x_nm / MM, x.position.y_nm / MM), []
                    for p in pads:
                        # the piece round a pad is the smallest whose outline has it: spokes leave the pad itself free
                        if p.net == e.net.name and (round_ := [(size, layer, line) for layer, line, size in outlines(p.net) if layer in on_layers(p.item) and inside(line, p.at)]):
                            size, layer, line = min(round_)
                            if size < max(s for *_, s in outlines(p.net)) and min(distance(at, a, b) for a, b in zip(line, line[1:] + line[:1])) < 0.05:
                                found.append((math.dist(p.at, at), (p.net, p.at, (layer,))))
                    ends += [end for _, end in sorted(found)[:1]]
        return list(dict.fromkeys(ends))

    def in_doubt(near):
        """(where something open of them in these cells has no such place, where the router is not to look). A bent track may still join that, which
        the router tells. On a large board it can't tell in time of many: there only what had such a place on the board as it was is in doubt"""
        ends = [x for x in loose_ends(ratsnest(api, sorted(room_for))) if cell(*x[1]) in near]
        lost = with_vias(Room(api, [p.item for p in board.parts()]), ends)[1] if ends else []
        never = with_vias(as_it_was, lost)[1] if lost and as_it_was else []
        return [at for n, at, on in lost if (n, at, on) not in never], {(round(x, 3), round(y, 3)) for _, (x, y), _ in never}

    def shut_in(places, never):
        """How many of their lines find no way as the board is: those in doubt, laid with their neighbours, which need room too"""
        if not places:
            return 0
        text, numbers, _ = job(nets=room_for)
        return sum(int(w[2]) for w in search('shut', only_near(cells_round(places), text, numbers, never), min(20, max(5, a.seconds / 6)), 1, 'tidy=0', 'polish=0') if w[0] == 'open' and w[3] != 'no-time' and numbers[int(w[1])] in room_for)

    if gone and (pairs or groups or a.bundle):
        api.remove_items([x for i, x in copper(api).items() if i in gone])
        refill(api)
        gone = set()

    # Bundles first: they need room side by side, and nothing moves them afterwards
    bundles = []  # (as asked, its lanes, {net: tracks}, layer, nets without a place)
    for k, (what, group) in enumerate(bundle.groups(a.bundle, names, matching)):
        if not (lanes := bundle.lanes(group, board.parts())):
            raise Problem(f'--bundle {what}: no two of these nets go between the same two parts')
        side = lambda p: rules.layers[0 if p.part.side == 'front' else -1]
        found = []  # (lines laid, mm by what a layer costs), best first; layer, numbers
        for on in rules.layers:
            plain = layer_name(on)[:-3]
            if plain in planes or any(on != side(p) and not p.item.padstack.drill.diameter.x for lane in lanes for p in (lane.a, lane.b)):
                continue
            text, numbers, _ = job(nets=group, on=on, window=bundle.around(lanes))
            wide = max(s.track_width.opt or s.track_width.min for s in (rules.size(rules.group[lane.net], on) for lane in lanes)) / MM
            text, joined = bundle.in_text(text, numbers, lanes, 2 * wide if a.gap is None else a.gap)
            if len(lanes) - len(joined) < 2:
                raise Problem(f'--bundle {what}: these lines are joined already; with --again they are laid anew')
            tracks = [w for w in search(f'-bundle{k}{plain}', text, 10, 1, 'seconds=5', 'tidy=0', 'polish=0', 'gentle=1') if w[0] == 'track']
            mm = sum(math.dist((float(w[4]), float(w[5])), (float(w[6]), float(w[7]))) for w in tracks) * costs.get(plain, (1, ''))[0]
            found.append((-len({w[1] for w in tracks}), mm, len(found), on, numbers))
        if not found:
            raise Problem(f'--bundle {what}: its pads are on no one layer that takes tracks')
        count, *_, on, numbers = min(found)
        items = collections.defaultdict(list)
        for x in lay(api, f'{d}/result-bundle{k}{layer_name(on)[:-3]}', numbers) if count < -1 else ():
            items[x.net.name].append(x)
        bundles.append((what, lanes, items, on, sorted(group - set(items))))
    lying, bundled = copper(api), {n for _, _, items, *_ in bundles for n in items}

    # Those of one length first, while each can still go the short way: the longest is what all the others are drawn out to
    off, tries, label_of = {}, collections.defaultdict(list), {p.id: f'pad {p}' for p in pads}
    for k, (what, group, mm) in enumerate(groups):
        best = None
        for again in range(3):
            for near in (False, True):  # so far apart, or if there is no room for that, as near as the rules allow
                if todo := group & {e.net.name for e in ratsnest(api)}:
                    text, numbers, _ = job(nets=todo, near=near)
                    search(f'g{k}', text, a.seconds / 8, SEEDS if cells(step) <= SMALL else 1)
                    lay(api, f'{d}/resultg{k}', numbers)
            answer = match(api, sorted(group), mm, min(max(a.seconds, 20), 100))  # the client gives up after 120
            wrong = {n: p for n, p in zip(sorted(group), answer.paths) if p.status not in (board_routing_pb2.LMS_WITHIN, board_routing_pb2.LMS_TUNED)}
            now = copper(api)
            beside_it = {n: [now[i.value].net.name if i.value in now else label_of.get(i.value) for i in p.obstacles] for n, p in wrong.items()}
            tries[what].append(f'{len(group) - len(wrong)}')
            if best is None or len(wrong) < len(best[0]):
                best = wrong, [x for i, x in copper(api).items() if x.net.name in group and i not in before], beside_it
            # Who has no room beside the meanders of the others is laid once more, away from these. Beside pads or the like it would go the same way
            crowded = {n for n, p in wrong.items() if p.status == board_routing_pb2.LMS_NO_ROOM and group & set(beside_it[n])}
            if not crowded or again == 2:
                break
            loose = loosen(crowded) - set(before)
            api.remove_items([x for i, x in copper(api).items() if i in loose])
            refill(api)
        if len(wrong) > len(best[0]):  # back to the best try
            api.remove_items([x for i, x in copper(api).items() if x.net.name in group and i not in before])
            api.create_items(best[1])
        off[what] = {n: p.message or board_routing_pb2.LengthMatchStatus.Name(p.status)[4:].lower().replace('_', ' ') + (f' Beside it: {some(list(dict.fromkeys(filter(None, best[2][n]))), 5)}' if any(best[2][n]) else '')
                     for n, p in best[0].items()}
        refill(api)

    if pairs:
        def turn(gone, laid, k, soft):
            # A zone that a pair cuts is to be joined as well
            cut_off = set(poured) & {e.net.name for e in ratsnest(api)}
            text, numbers, _ = job(gone, names - of_groups | cut_off, laid=laid, soft=soft)
            search(k, cut_only(text, numbers), a.seconds / 4, SEEDS if cells(step) <= SMALL else 1)
            return f'{d}/result{k}', numbers
        steps = []
        *_, result = lay_all(api, pairs, turn, lambda: judged(board), bare_places(api, of_pairs), steps.append, seconds=a.seconds)
        with open(result) as f:
            heed([line.split() for line in f], job()[1])
    searched = [0, 0]  # seconds: for the lines asked for; for the room of others' vias
    freed = closed = paid = 0  # lines of `room_for`: with room after all, and shut in; lines of `names` that this leaves open
    until = spent[0] + a.seconds  # so far all searches together may go but for that room: the first takes FIRST of it at most, each later one half of what is left
    ended = collections.Counter()  # mm of single tracks in nets of pairs, for pads that both can't reach side by side
    as_it_was = Room(api, [p.item for p in board.parts()]) if room_for and not pairs and not groups and cells(step) > SMALL else None
    for k in range(1 if pairs else 0, 3):
        now_open = collections.Counter(e.net.name for e in ratsnest(api))
        begun = {x.net.name for i, x in copper(api).items() if i not in before} if pairs else set()
        ends_of = {n for p in pairs if begun.issuperset(p) for n in p if now_open[n] and n not in stuck}
        cut_off = {n for n in poured if now_open[n] > was_open[n]}
        todo = ({n for n in names if now_open[n] and n not in stuck} | cut_off) - of_pairs | ends_of if k else names - of_groups | give
        if not todo:
            break

        def once(k, aside=(), laid=laid):
            share = a.seconds * (0.5 if aside else FIRST) if k in (0, 'free') else max(LEAST, min(a.seconds / 4, (until - spent[0]) / (1 if k == 'again' else 2)))
            text, numbers, _ = job(gone, {*todo, *aside})
            text = cut_only(text, numbers) if not aside else only_near(near, text, numbers) if sum(was_open[n] for n in aside) > MANY else text
            text += ''.join(f'laid {i} {corners}\n' for net, corners in laid for i, n in numbers.items() if n == net)
            result = search(k, text, share, SEEDS if k in (0, 'free') and cells(step) <= SMALL else 1, *(['gentle=1'] if laid and give else []), *([] if a.far else [f'far={FAR}']), aside=aside)
            return result, numbers, lay(api, f'{d}/result{k}', numbers, 'Route', gone), sum(int(w[2]) for w in result if w[0] == 'open')
        t = time.time()
        result, numbers, new, opened_ = once(k)
        searched[0] += time.time() - t
        t, before_it = time.time(), spent[0]
        near = cells_round(p for t in (*new, *(x for _, _, items, *_ in bundles for ts in items.values() for x in ts)) for p in along(t)) if not k and room_for and not groups else ()
        if near and (shut := shut_in(*(doubt := in_doubt(near)))):
            back(to=lying)
            if shut > (already := 0 if as_it_was else shut_in(*doubt)):  # once more, with them: they may cost the others some room, if more lines than that are joined for it
                other = once('free', room_for, as_laid(api, new, job()[0][:4000]))  # from what lies: only round these pads something has to change
                near |= cells_round(p for t in other[2] for p in along(t))
                if (left := shut_in(*in_doubt(near))) + other[3] < shut + opened_:
                    result, numbers, new, more_open = other
                    freed, shut, paid = shut - left, left, more_open - opened_
                else:
                    back(to=lying)
                    lay(api, f'{d}/result0', numbers, 'Route', gone)
                closed = shut - already
            else:
                lay(api, f'{d}/result0', numbers, 'Route', gone)
        searched[1] += time.time() - t
        until += spent[0] - before_it
        heed(result, numbers)
        for x in new:
            if x.net.name in ends_of and not isinstance(x, Via):
                ended[x.net.name] += x.length() / MM
        gone, laid = set(), []

    # What is open then goes to KiCad's own router, which pushes neighbours aside by a hair where ours looks for whole ways: it is another chance for the last lines
    pushed, unpushed = [], 0
    if not a.inside:
        ours = names | give
        mine = lambda: [e for e in ratsnest(api) if e.net.name in names and e.net.name not in poured and e.net.name not in of_pairs]
        waiting = sorted(mine(), key=lambda e: e.length.value_nm)
        if len(waiting) <= PUSHED:
            progress.at('pushing for the last lines')
            on = [x for x in layers if layer_name(x).removesuffix('.Cu') not in planes]
            until_then = until - a.seconds / 8 * bool(give)  # what --may-move tears may need another search
            for k, e in enumerate(waiting):
                if (seconds := until_then - spent[0]) < 1:
                    unpushed = len(waiting) - k
                    break
                state, t = copper(api), time.time()
                done = pushed_through(api, e, on, max([w for n, w in widths if n == e.net.name], default=None), min(PUSH, seconds))
                spent[0] += time.time() - t
                if done:
                    now = copper(api)
                    if any(x.net.name not in ours for i, x in state.items() if i not in now or as_it_lies(x) != as_it_lies(now[i])):  # nobody else's copper is touched
                        back(to=state)
                    else:
                        pushed.append(e.net.name)
            if pushed:
                refill(api)
                told.append(f'by pushing others of this plan aside, where no way was free: {some(pushed)}')

    # What was joined and is not any more goes back to where it was, and with it what is new and can't be there then: `cost` says for whom.
    # Then what is open is tried once more in the room that this leaves
    def torn(every=False):
        """Open lines that were joined: [(net, edge)]. But for `every` without those of nets with a zone that nobody asked for: a pad that has lost its fill needs a
        via, which is a matter for the person, no reason to throw all away"""
        now, out = collections.Counter(), []
        for e in sorted(ratsnest(api), key=lambda e: not old(e)):
            now[e.net.name] += 1
            if now[e.net.name] > was_open[e.net.name] and (every or e.net.name not in poured or e.net.name in names | give):
                out.append((e.net.name, e))
        return out

    def in_the_way(known):
        """[(net of what is new, the net that it costs something)], as the board is now"""
        now, out = copper(api), []
        for i, x in now.items():  # a loose track gets the net of what touches it
            if i in before and x.net.name != before[i].net.name:
                out.append((x.net.name, before[i].net.name))
        for key, ms in judged(board).items():
            if len(ms) > known[key]:
                fresh, old = ({now[i].net.name for i in key[2] if i in now and (i in before) == there} for there in (False, True))
                out += [(n, next(iter(old - {n}), n)) for n in fresh]
        for net, e in torn():
            if net in poured:  # a zone cut in two: by what is new and nearest
                ends = [(p.position.x_nm / MM, p.position.y_nm / MM) for p in (e.start, e.end)]
                near = [(min(math.dist(p, q) for p in along(x) for q in ends), x.net.name) for i, x in now.items() if i not in before and x.net.name != net]
                out += [(n, net) for _, n in sorted(near)[:1]]
        return out

    # A pad that lost its fill needs no more than a via to where its zone still is: the router did not see it, its grid is coarser than KiCad's filling
    mended, was_torn = [], collections.Counter()
    for _ in range(2):
        if not (cut_off := [(n, e) for n, e in torn(True) if n in poured]):
            break
        was_torn = was_torn or collections.Counter(n for n, _ in cut_off)
        made, _ = with_vias(Room(api, [p.item for p in board.parts()]), loose_ends([e for _, e in cut_off], True))
        if not made:
            break
        mended += api.create_items(made)
        refill(api)
    if mended:
        there = copper(api)
        mended = [x for x in mended if x.id.value in there]
        ended_so = was_torn - collections.Counter(n for n, _ in torn(True))
        told.append(f'{sum(ended_so.values())} pads that lost their fill got a via of their own: {some(f"{n} ({k})" for n, k in ended_so.items())}' if ended_so else 'vias for pads that lost their fill did not help')

    kept, cost = set(), {}
    with_twin = lambda nets: nets | {n for p in pairs if nets & set(p) for n in p}
    if torn() and set(before) - set(copper(api)):
        known = collections.Counter({key: len(ms) for key, ms in errors_before.items()}) | collections.Counter({key: len(ms) for key, ms in judged(board).items()})
        lost = collections.Counter(n for n, _ in torn())
        up = lambda: {before[i].net.name for i in set(before) - set(copper(api))}  # nets of which something was taken up
        more = with_twin(up() & set(lost))
        while more:
            kept |= more
            back(kept)
            found = [(n, of) for n, of in in_the_way(known) if n not in kept]
            for n, of in found:
                cost.setdefault(n, of)
            more = with_twin({n for n, _ in found} | {n for n, _ in torn()} & up()) - kept
        if torn() or in_the_way(known):
            kept = {x.net.name for i, x in copper(api).items() if i not in before} | up() | kept
            back()
        elif a.may_move and any(was_open[e.net.name] for e in ratsnest(api) if e.net.name in names):
            state, stay = copper(api), kept - names
            gone, laid = set(), as_laid(api, [x for x in copper(api).values() if x.net.name in (names | give) - stay], job()[0][:4000])
            gone, todo = loosen({n for n, _ in laid}), names | {n for n, _ in laid}
            stuck.clear()
            detours.clear()
            result, numbers, *_ = once('again')
            if torn() or in_the_way(known):
                back(to=state)
            else:
                heed(result, numbers)
                still = {e.net.name for e in ratsnest(api)}
                cost = {n: of for n, of in cost.items() if n in still}
                kept -= {x.net.name for i, x in copper(api).items() if i not in before}
        told.append(f'NO BETTER WAY, so left as they were: {some(sorted(kept & (names | of_pairs | give) - {n for n in names if was_open[n]}))}. The new way left lines open that are joined now: ' +
                    some(f'{n} ({k})' for n, k in sorted(lost.items())))
        ended = {n: mm for n, mm in ended.items() if n not in kept}
    if give and names <= {e.net.name for e in ratsnest(api)} and len(ratsnest(api)) >= sum(was_open.values()):
        back()
        told.append('NOTHING GAINED, so nothing is moved')

    # In other nets the router joins what it takes for cut off from a zone. KiCad's filling is finer: what holds without that goes again
    joins = collections.defaultdict(list)
    for i, x in copper(api).items():
        if i not in before and x.net.name not in names | of_pairs | give:
            joins[x.net.name].append(x)
    if joins:
        with_them = collections.Counter(e.net.name for e in ratsnest(api))
        api.remove_items([x for items in joins.values() for x in items])
        refill(api)
        without = collections.Counter(e.net.name for e in ratsnest(api))
        joins = {n: sorted(in_pieces(items), key=len, reverse=True) for n, items in joins.items() if without[n] > with_them[n]}
        if joins:
            api.create_items([x for pieces in joins.values() for piece in pieces for x in piece])
            many = max(map(len, joins.values()))
            for k in range(min(TRIED, many) if many > 1 else 0):  # one piece of each net at a time
                now, out = {alike(x): x for i, x in copper(api).items() if i not in before}, {n: pieces[k] for n, pieces in joins.items() if len(pieces) > k}
                api.remove_items([now[alike(x)] for items in out.values() for x in items if alike(x) in now])
                refill(api)
                without = collections.Counter(e.net.name for e in ratsnest(api))
                back_ = {n: items for n, items in out.items() if without[n] > with_them[n]}
                api.create_items([x for items in back_.values() for x in items])
                for n in out.keys() - back_.keys():
                    joins[n][k] = []
            refill(api)
        joins = {n: [x for piece in pieces for x in piece] for n, pieces in joins.items()}
    # Would what is open have a way if a bundle did not lie there?
    barred = set()
    if bundled and (left := {e.net.name for e in ratsnest(api)} & names - bundled):
        text, numbers, _ = job({i for i, x in copper(api).items() if i not in before and x.net.name in bundled}, left)
        barred = left - {numbers[int(w[1])] for w in search('-without', text, max(LEAST, min(a.seconds / 4, until - spent[0])), 1) if w[0] == 'open'}
    # The router knows a line that lies a little beside its grid, as `lead_out` leaves it at a pad, only as lying on it. Whom it left alone stays as it was, to the nm
    lies = lambda x: (alike(x), x.diameter if isinstance(x, Via) else x.width)
    if came:
        state = copper(api)
        was, now = grid_steps(api, came, head), grid_steps(api, state.values(), head)
        instead = {}  # {net: (what the router made of it, as it was)}
        for n, there in was.items():
            one, other = ([x for x in items if x.net.name == n] for items in (state.values(), came))
            if there == now.get(n) and set(map(lies, one)) != set(map(lies, other)):
                instead[n] = one, other

        def put(nets, k):
            """These nets one way or the other"""
            api.remove_items([x for x in copper(api).values() if x.net.name in nets])
            api.create_items([x for n in nets for x in instead[n][k]])
            refill(api)
        if instead:
            put(instead, 1)
            of = {i: x.net.name for i, x in copper(api).items()}
            # What is new was laid past the line on the grid, and may be too near to the real one
            if near_ := {of[i] for key, ms in judged(board).items() if len(ms) > len(errors_before.get(key, ())) for i in key[2] if of.get(i) in instead}:
                put(near_, 0)
    from .exits import lead_out  # it needs this module
    led = lead_out(board, [x for i, x in copper(api).items() if i not in before], same=of_groups)
    told += led.in_short()
    now = copper(api)
    anew = {lies(x): x for i, x in now.items() if i not in before and not isinstance(x, Via)}
    if as_before := {i: anew[lies(x)] for i, x in before.items() if i not in now and not isinstance(x, Via) and lies(x) in anew}:  # what came to lie where it was keeps its id
        api.remove_items(list(as_before.values()))
        api.create_items([before[i] for i in as_before])
    after, errors_after = copper(api), judged(board) if as_before or led.errors is None else led.errors
    api.save()

    names |= of_pairs

    # What came of it
    same = {i for i, x in after.items() if i in before and as_it_lies(x) == as_it_lies(before[i])}  # what KiCad's router pushed aside keeps its id
    new, removed = [x for i, x in after.items() if i not in same], [x for i, x in before.items() if i not in same]
    tracks, vias = [x for x in new if not isinstance(x, Via)], [x for x in new if isinstance(x, Via)]
    left = ratsnest(api)
    still = collections.Counter(e.net.name for e in left)
    wanted = sum(1 for e in edges if e.net.name in names)
    lines_left = sum(still[n] for n in names)
    straight = sum(e.length.value_nm for e in edges if e.net.name in names) / MM
    spared = {n: of for n, of in cost.items() if n in names and still[n] and n not in of_pairs}
    lines = [f'{len(names)} net{"s" * (len(names) > 1)}, ' + (f'{wanted} lines: {max(wanted - lines_left, 0)} laid, {lines_left} open' if wanted else f'laid again, {lines_left} open') +
             f'. {sum(t.length() for t in tracks) / MM:.0f} mm' + (f' (straight {straight:.0f})' if wanted else '') + f', {len(vias)} vias']
    has_drops = lambda x: isinstance(x, Via) and x.proto.teardrop.mode == bt.PTM_ENABLED
    if any(map(has_drops, before.values())) and (bare := sum(not has_drops(x) for x in vias)):
        lines.append(f'{bare} of these vias have no teardrops, as others here do: last of all `kc teardrops` gives them some')
    more_mm = sum(t.length() for t in tracks if t.net.name not in names) / MM
    if more_mm > max(30, 0.2 * sum(t.length() for t in tracks if t.net.name in names) / MM):
        lines.append(f'{more_mm:.0f} mm OF IT IN OTHER NETS, not asked for: the new tracks cut their zones, and this joins the pieces again: {some(sorted({t.net.name for t in tracks} - names))}. '
                     'A layer less (--planes), or a --keep-off over these areas, spares them')
    if in_bundles:
        lines.append(f'laid as single lines of the bundle, though KiCad knows them as differential pairs: {some(sorted(in_bundles))}. --gap says how far apart; coupled as pairs: --pairs instead')
    lines += [bundle.told(what, lanes, items, layer_name(on), aside) for what, lanes, items, on, aside in bundles]
    if barred:
        lines.append(f'open, but there would be a way if the bundle did not lie there: {some(sorted(barred))}. Lay them before it, or give it another --gap')
    for lanes in bundle.alike(names - of_pairs - poured - {lane.net for _, lanes, *_ in bundles for lane in lanes}, board.parts()):
        those = {lane.net for lane in lanes}
        lacks, holes = sum(still[n] for n in those), sum(x.net.name in those for x in vias)
        if lacks or holes:
            lines.append(f'{len(lanes)} lines from {lanes[0].a.part.ref} to {lanes[0].b.part.ref} stand in the same order at both ends, ' + (f'{lacks} of them open' if lacks else f'with {holes} vias') +
                         f': --bundle {shlex.quote(bundle.pattern(those, every, matching))} lays such a bus side by side on one layer, before the rest')
    if spared:
        lines.append(f'{len(spared)} of these nets stay open, as they would have cost others a line that is joined now: {some(sorted(set(spared.values())))}')
    label = {p.id: str(p) for p in pads}
    is_open = [e for e in left if e.net.name in names and e.net.name not in of_pairs]
    if within:
        ends_in = lambda e: all(within[0] <= p.position.x_nm / MM <= within[2] and within[1] <= p.position.y_nm / MM <= within[3] for p in (e.start, e.end))
        if out := [e for e in is_open if not ends_in(e)]:
            lines.append(f'{len(out)} of the open lines lead out of the area')
        is_open = [e for e in is_open if ends_in(e)]
    if narrow := sorted({e.net.name for e in is_open if e.net.name in dict(widths) and stuck.get(e.net.name, (False,))[0]}):
        lines.append(f'laid as wide as asked, and no way at all for a line of {some(narrow)}: a smaller --width may get to its pads; `kc widen` then makes wider what has room')
    for e in is_open[:FEW]:
        lines.append('open: ' + reason(e, stuck.get(e.net.name), e.net.name in late, rivals[e.net.name], label, pads, after, {x.id.value for x in new}, cost.get(e.net.name, e.net.name if e.net.name in kept else ''), e.net.name in poured, detours.get(e.net.name)))
    if len(is_open) > FEW:
        lines.append(f'open: {len(is_open) - FEW} more, in {some(sorted({e.net.name for e in is_open[FEW:]}))}')
    by_id = {p.id: p for p in pads}
    on_net = collections.defaultdict(set)
    for p in pads:
        if p.net in names:
            on_net[p.net].add(p.part.ref)
    on_net = list(on_net.values())
    lines += filter(None, (advice.hang_on([([p.part for x in (e.start, e.end) if (p := by_id.get(x.item.value))], e.length.value_nm / MM, None) for e in is_open], 'open lines', on_net),
                           advice.hang_on(advice.long_ways(pads, after.values(), {t.net.name for t in tracks} - poured - of_groups - set(still)), 'lines that go a long way round', on_net)))
    if is_open:
        lines += advice.no_via_between(parts.values(), rules, {e.net.name for e in is_open})
        ends = [(x.position.x_nm / MM, x.position.y_nm / MM) for e in is_open for x in (e.start, e.end)] + [p for e in is_open if e.net.name in stuck for p in stuck[e.net.name][1]]
        near = {}
        for i in loosen({x.net.name for x in before.values()} - names - poured - of_pairs - give - {''}) & set(after):
            line = line_of(after[i])
            far = min(distance(p, line[0], line[-1]) for p in ends)
            if far < NEAR:
                near[after[i].net.name] = min(far, near.get(after[i].net.name, NEAR))
        if near:
            lines.append(f'within {NEAR} mm of where these begin, end or got stuck lie, neither locked nor of this plan: --may-move {shlex.join(sorted(near, key=near.get)[:15])}')
    if words := steering.said(d):
        lines.append(f'STEERED while it searched: {"; ".join(words)}')
    if a.keep_off and is_open and (inside_ := [e for e in is_open if any(b[0] <= p.position.x_nm / MM <= b[2] and b[1] <= p.position.y_nm / MM <= b[3] for b in (box_of(x.partition(':')[0]) for x in a.keep_off) for p in (e.start, e.end))]):
        lines.append(f'{len(inside_)} of the open lines end in a --keep-off')
    if hurried := {n: still[n] for n in late & names if still[n] and n not in stuck}:
        lines.append(f'NOT LOOKED FOR to the end, as the time was up: {sum(hurried.values())} open lines in {some(sorted(hurried))}. Give more --seconds than {a.seconds}, or fewer nets at once')
    if unpushed and is_open:
        lines.append(f'{unpushed} of the open lines were not tried with KiCad\'s own router, which pushes others aside, as the time was up: --from this plan, or more --seconds')
    if more := {n: still[n] - was_open[n] for n in still if n not in names and still[n] > was_open[n]}:
        of_place = {p.at: str(p) for p in pads}
        at_ = [f'{n}: {of_place.get(at, f"{at[0]:.2f},{at[1]:.2f}")}' for n, at, _ in loose_ends([e for n, e in torn(True) if n in more], True)]
        lines.append('WORSE, new open lines in: ' + some(f'{n} ({k})' for n, k in sorted(more.items())) + f'. They are {some(at_, 12)}. A via beside each to where the zone still is mends that; `--apply N --anyway` puts the plan on the board as it is')
    if joins:
        lines.append('also new, where the tracks cut zones apart: ' + some(f'{n} ({len(items)} tracks and vias)' for n, items in sorted(joins.items())) +
                     (f'. What was open of them before is not laid: {some(f"{n} ({was_open[n]})" for n in sorted(joins) if was_open[n])}' if any(was_open[n] for n in joins) else ''))
    if searched[1] >= 3:
        lines.append(f'{searched[0]:.0f} s to lay these lines, {searched[1]:.0f} s more to see that pads of {some(sorted(room_for))} keep room for their vias: --no-keep-room leaves that out')
    if freed > 0:
        lines.append(f'laid so that {freed} lines of {some(sorted(room_for))}, still open, keep room for their vias, which the shortest way would have closed in: lay them next' + (f'. FOR THAT {paid} more of the lines asked for stay open' if paid > 0 else ''))
    if closed > 0:
        lines.append(f'CLOSES IN {closed} lines of {some(sorted(room_for))}, still open: no way for them was found with these nets laid. Lay them first, or all together')
    lines += told
    if groups:
        length = {n.net.name: n.total.value_nm / MM for n in net_lengths(api, sorted(of_groups))}
    for what, group, mm in groups:
        off[what] |= dict.fromkeys(group & kept - set(off[what]), '')
        there = [length[n] for n in group if n not in off[what]]
        lines.append(f'{what}: {len(there)} of {len(group)} nets of one length within {mm:g} mm' + (f', {min(there):.2f} to {max(there):.2f} mm' if there else '') + (f' (tries: {", ".join(tries[what])})' if off[what] else ''))
        lines += [f'  NOT MATCHED: {short(n)}, {length[n]:.2f} mm: {"as it was, no better way" if n in kept else why}' for n, why in off[what].items()]
    if pairs:
        apart_ = [p for p in pairs if still[p[0]] or still[p[1]] or p[0] in kept]
        length = {n.net.name: n.total.value_nm / MM for n in net_lengths(api, sorted(of_pairs))}
        lines.append(f'{len(pairs) - len(apart_)} of {len(pairs)} differential pairs laid, the most skew first: ' + some([f'{p[0]} {length[p[0]]:.1f} mm, skew {length[p[0]] - length[p[1]]:+.2f}' for p in sorted(pairs, key=lambda p: -abs(length[p[0]] - length[p[1]])) if p not in apart_], 8))
        if apart_:
            lines.append(f'NO WAY FOUND for the pairs {some([p[0] for p in apart_])}, though what was in their way was laid elsewhere where it could be. ' +
                         ('Move a part, or let other nets be laid anew with them' if a.again else
                          'If older tracks are named below, it may help to lay these nets anew together with the pair (--again); else move a part'))
            # Side by side it can't even leave its pads then
            classes_, tight = api.get_netclass_for_nets([nets[n] for p in apart_ for n in p]), []
            for one, other in apart_:
                if (of := classes_.get(one)) and (needs := ((of.diff_pair_track_width or 0) + (of.diff_pair_gap or 0)) / MM):
                    at, pitch = min(((str(p), math.dist(p.at, q.at)) for p in pads for q in p.part.pads if p.net == one and q.net == other), key=lambda x: x[1], default=('', math.inf))
                    if pitch < needs - 0.005:
                        tight.append(f'{short(one)} at {at}: {pitch:.2f} mm from pad to pad, {needs:.2f} from track to track')
            if tight:
                lines.append(f'WIDER than the pitch of the pads it starts from: {some(tight)}. A rule area at the part with a smaller gap or width, or other sizes for the pair, would let it out')
        if ended:
            lines.append('single tracks to pads that the pair does not reach side by side: ' + some(f'{n} {mm:.1f} mm' for n, mm in sorted(ended.items())))
        if lines_left or apart_:
            lines += ['what was tried with the pairs, step by step:', *(f'  {s.strip()}' for s in steps[-FEW:])]
    if removed:
        old = sum(x.length() for x in removed if not isinstance(x, Via)) / MM, sum(isinstance(x, Via) for x in removed)
        lines.append(f'takes up {sum(not isinstance(x, Via) for x in removed)} tracks, {old[0]:.0f} mm, and {old[1]} vias that are there, of {some(sorted({x.net.name for x in removed}))}')
        planned = set()
        for f in glob.glob(f'{glob.escape(os.path.dirname(d))}/*/plan.json'):
            with open(f) as g:
                planned |= set(json.load(g)['new'])
        if by_hand := [x for x in removed if x.id.value not in planned]:
            lines.append(f'{sum(x.length() for x in by_hand if not isinstance(x, Via)) / MM:.0f} mm and {sum(isinstance(x, Via) for x in by_hand)} vias of that no plan of the last day has laid: a hand has, or an older plan. '
                         '--leave NET or --leave X1,Y1,X2,Y2 spares what is to stay')
        if not wanted and (more := [f'{x - y:.0f} {what}' for x, y, what in ((sum(t.length() for t in tracks) / MM, old[0], 'mm'), (len(vias), old[1], 'vias')) if x - y >= 1]):
            lines.append(f'MORE THAN WAS THERE: {" and ".join(more)}. Joins no more than that did, so apply it only if it is better in another way')
    if moved := sorted({x.net.name for x in removed} & give):
        lines.append(f'moved to make room: {some(moved)}')
    for why, cure in STAYS.items():
        if those := {n: at for n, (reason_, at) in sorted(held.items()) if reason_ == why}:
            lines.append(f'could not be moved, {why.format(step=step)}: {some([n + (f" ({at[0]:.4g},{at[1]:.4g})" if at else "") for n, at in those.items()], 8)}. {cure}')
    zones = [z for z in api.get_zones() if z.proto.type == bt.ZT_COPPER and z.net and z.net.name]
    for n in sorted(names & poured):
        own = [x for x in new if x.net.name == n]
        unreached = [str(p) for p in pads if p.net == n and not any(z.net.name == n and set(z.layers) & on_layers(p.item) and in_zone(p.at, z) for z in zones)]
        lines.append((f'{n} has a zone, which joins its pads' if not unreached else f'{n} has a zone, which does not reach {some(unreached, 8)} (outside it, or on another layer)') +
                      ': ' + (f'{sum(isinstance(x, Via) for x in own)} vias and {sum(not isinstance(x, Via) for x in own)} tracks' + (' to it' if not unreached else '')
                              if own else 'nothing to add'))
    if own := [x for x in vias if x.net.name not in poured]:
        lines.append(f'{len(own)} vias in nets without a zone; ' + ('with the other lines as they lie, fewer would do in ' + some(
            [f'{n} ({least} for {has}, {more:.0f} mm more)' for more, n, has, least in sorted(spare)], 8) if spare else 'no net can do with fewer as the other lines lie') + f'. {unasked} nets were not asked, the time was up' * bool(unasked))
    if hopping := advice.hops(new, after.values(), names - poured):
        lines.append('WIDE LINES THAT HOP over thin ones: ' + some([f'{n} ({w:g} mm): {k} vias in a row from {a[0]:.1f},{a[1]:.1f} to {b[0]:.1f},{b[1]:.1f}, {mm:.0f} mm of track' for n, w, k, a, b, mm in hopping], 6) +
                     '. Lay such a line first and alone, or by hand, and the thin ones after it; or a higher --cost via')
    if small := [New(v, layers) for v in vias if (v.diameter - v.drill_diameter) / MM / 2 < PASTE]:  # the copper of the others keeps their hole off
        room = Room(api, [p.item for p in board.parts()])
        if near := [f'{v.net} at {v.line[0][0]:g},{v.line[0][1]:g} ({found[0][0]:.2g} mm from {found[0][1]})' for v in small if (found := room.beside_paste(v))]:
            lines.append(f'{len(near)} of {len(vias)} vias have their hole nearer than {PASTE} mm to a pad, whose solder paste runs into it; no better place was found: {some(near, 6)}')
    by_layer = collections.Counter()
    for t in tracks:
        by_layer[layer_name(t.layer).removesuffix('.Cu')] += t.length() / MM
    if tracks:
        lines.append('by layer: ' + ', '.join(f'{x}.Cu {by_layer[x]:.0f} mm' for x in costs if by_layer[x]))
    asked_, thin = dict(widths), collections.defaultdict(list)
    for t in tracks:
        if t.width / MM < asked_.get(t.net.name, 0) - 0.0005:
            thin[t.net.name].append(t)
    if thin:
        lines.append('NARROWER than --width, near pads that such a track does not reach: ' + some(
            [f'{n} {"/".join(f"{w:g}" for w in sorted({t.width / MM for t in ts}))} mm for {sum(t.length() for t in ts) / MM:.1f} of {sum(t.length() for t in tracks if t.net.name == n) / MM:.1f} mm'
             for n, ts in sorted(thin.items())], 8))
    if of_power:
        lines.append(f'no tracks on {", ".join(f"{x}.Cu ({why})" for x, why in of_power.items())}: ' + (f'LEFT ALONE, THOUGH {lines_left} LINE{"S STAY" if lines_left > 1 else " STAYS"} OPEN. ' if lines_left else '') +
                     f'--cost {next(reversed(of_power))}.Cu=3 opens one to tracks, which cut it; --planes none opens all')
    if dear:
        lines.append('tracks avoid ' + ', '.join(f'{x}.Cu ({why})' for x, why in dear.items()) + f': {sum(by_layer[x] for x in dear):.0f} mm went there all the same')
    lines += advice.cuts(supplies, tracks, costly, SPARED) + current.too_thin(loaded, tracks, poured)
    if loaded and new:
        api.save_as(f'{d}/after.kicad_pcb')
        lines.append(f'whether what carries current still holds: kp power -p {shlex.quote(a.power.removesuffix(".power.toml"))}.kicad_pro --board {d}/after.kicad_pcb')
    lines += advice.slots(whole_planes, advice.fills(api, own_planes[0]), tracks)
    thin_between = {k: mm for k, mm in laminates(api).items() if mm <= THIN}
    if over := [x for x in upon(tracks, after.values(), thin_between, poured) if x[0] >= LONG_OVER]:
        lines.append(f'{len(over)} pairs of lines run over one another on neighbouring copper layers, with nothing but laminate between, for {LONG_OVER} mm and more: ' +
                     some([f'{short(a)} on {layer_name(k)} {mm:.1f} mm over {short(b)} on {layer_name(m)} ({h:.2g} mm between)' for mm, a, k, b, m, h in over], 6) +
                     '. They couple there; clocks and fast lines should cross others instead: --prefer gives each layer its direction')
    for both, one, other, mm in apart:
        if near := beside(tracks, after.values(), one, other, mm):
            lines.append(f'nearer than {mm:g} mm, asked for {both}: ' + some(f'{x} and {y} for {length:.1f} mm' for length, x, y in near))
    forbidden = collections.defaultdict(list)
    for what in 'tracks', 'vias':
        for n in sorted(names):
            if on := [layer_name(x) for x in layers if getattr(rules.size(rules.group[n], x), f'no_{what}')]:
                forbidden[f'no {what}' + (f' on {", ".join(on)}' if what == 'tracks' else '')].append(n)
    lines += [f'a rule allows {what} in: {some(nets, 8)}' for what, nets in forbidden.items()]
    if rules.everywhere:
        lines.append(f'rules that hold in some places only and were kept to everywhere: {some(sorted(set(rules.everywhere)))}')
    if rules.unheeded:
        lines.append(f'rules that the router does not go by, only the rule check does: {some(sorted(set(rules.unheeded)))}')
    fresh = [m for key, ms in errors_after.items() for m in ms[len(errors_before.get(key, ())):]]
    errors = sum(m.severity == RuleSeverity.RS_ERROR for m in fresh)
    lines.append(f'DRC, zones filled anew: {errors} errors and {len(fresh) - errors} warnings that were not there before')
    if fresh:
        lines += ['  ' + x for x in violations(board, fresh)[0]]
    if errors:
        lines[0] += f', {errors} ERRORS OF ITS OWN'
        at = [(m.position.x_nm / 1e6, m.position.y_nm / 1e6) for m in fresh if m.severity == RuleSeverity.RS_ERROR]
        begun_so = '' if a.pairs or a.match or a.bundle or a.swap or a.inside else f' --from {os.path.basename(d)}'
        lines.append(f'NOT TO BE APPLIED with these errors: this command again with{begun_so} --keep-off {" ".join(dict.fromkeys(f"{x - AT:.2f},{y - AT:.2f},{x + AT:.2f},{y + AT:.2f}" for x, y in at[:6]))} lays what is there elsewhere' + ', or a smaller --width' * bool(widths))
    if groups:
        lines.append('on the open board the meanders will be plain tracks, not tuning patterns that KiCad can change')
    # What `--apply` needs: the items as KiCad gave them, and what was open and wrong before and after
    edits = editor_commands_pb2.ApplyEdits(as_read=[api.as_read(removed), api.as_read(new)]).SerializeToString()
    swapped = dict(part=exchange.part.ref, nets=exchange.nets_at, moves={parts[r].item.id.value: (r, *at) for r, at in moved_to.items()}) if exchange else None
    if exchange:
        was = {p.number: p.net for p in exchange.pads}
        with open(f'{d}/swap.csv', 'w') as f:
            f.write('pad,net,was\n' + ''.join(f'{k},{n},{was[k]}\n' for k, n in sorted(exchange.nets_at.items(), key=lambda i: natural(i[0]))))
        lines.append(f'The list as a table: {d}/swap.csv. Nothing in the schematic is changed: give these pads of {exchange.part.ref} these nets there, then `kc sync`. '
                     'Only then does --apply take this plan')
    return lines, dict(edits=edits, swap=swapped, seconds=min(FILLED), names=sorted(names), nets={n: (was_open[n], still[n]) for n in sorted({*names, *was_open, *still})},
                       wrong=[wrong_in(errors_before), wrong_in(errors_after)], picture=picture(c, new, left, names, box, f'{d}/plan'),
                       errors=errors, open=lines_left, searched=spent[0], new=[x.id.value for x in new], removed=[x.id.value for x in removed],
                       changed=[i for i in after if i in before and i not in same])


def wrong_in(markers):
    """[(kind, ids of the items, how many)] of `judged`: errors, and copper that ends in nothing"""
    out = collections.Counter()
    for (kind, severity, items, *_), ms in markers.items():
        if severity == RuleSeverity.RS_ERROR or severity != RuleSeverity.RS_EXCLUSION and kind in (board_rules_pb2.DRCET_DANGLING_TRACK, board_rules_pb2.DRCET_DANGLING_VIA):
            out[kind, items] += len(ms)
    return [(kind, items, n) for (kind, items), n in out.items()]


def reason(edge, stuck, late, rivals, label, pads, items, new, back, zone, detour):
    """An open line and what stands in its way, in words. stuck: (whether no way was found even across other lines, places where searches
    began in vain). late: whether its turn did not come. rivals: nets that wanted the same room. back: the net that it would have cost a line,
    for which what was laid of it was taken back; itself, if it is not known. zone: whether it has one.
    detour: what the way was like that was found for a line of it, and not taken"""
    at = lambda p: (p.x_nm / MM, p.y_nm / MM)
    end = lambda e: label.get(e.item.value) or '{:.2f},{:.2f}'.format(*at(e.position))
    text = f'{edge.net.name} from {end(edge.start)} to {end(edge.end)}: '
    if detour:
        return text + f'left open, as the way found is a detour: {detour}. Make room, or lay it so all the same with --far'
    if not stuck and late:
        return text + 'not looked for to the end'
    if not stuck:
        return text + (('laid, but it went back' + (f': it would have cost {back} a line that is joined now' if back != edge.net.name else ' with the rest: NO BETTER WAY, below')) if back else 'laid, but KiCad does not take it for joined' + ': the zone does not reach it' * zone)
    no_way, places = stuck
    if back:
        text += f'it would have cost {back} a line that is joined now, and no other way was found: ' if back != edge.net.name else 'what was laid of the net went back (NO BETTER WAY, below). '
    text += 'no way through, even across the other new lines' if no_way else 'other lines took the room' + (f': {some(sorted(rivals), 6)}' if rivals else '')
    if not places:
        return text
    place = min(places, key=lambda p: min(math.dist(p, at(e.position)) for e in (edge.start, edge.end)))
    near = [(max(0, math.dist(place, p.at) - max(p.item.padstack.copper_layers[0].size.x, p.item.padstack.copper_layers[0].size.y) / MM / 2), f'pad {p} [{short(p.net) or "-"}]')
            for p in pads if p.net != edge.net.name]
    for i, x in items.items():
        if x.net.name != edge.net.name:
            far = math.dist(place, (x.position.x / MM, x.position.y / MM)) if isinstance(x, Via) else \
                distance(place, (x.start.x / MM, x.start.y / MM), (x.end.x / MM, x.end.y / MM))
            near.append((far, f'{"new " * (i in new)}{"via" if isinstance(x, Via) else "track"} [{short(x.net.name)}]' + ('' if isinstance(x, Via) else f' {layer_name(x.layer)}')))
    around = list(dict.fromkeys(what for far, what in sorted(near) if far < 1.5))[:4]
    return text + '; stuck at {:.2f},{:.2f}'.format(*place) + (f' near {", ".join(around)}' if around else '')


def laminates(board):
    """{(copper layer, the next one below): mm between them}"""
    out, above, mm = {}, None, 0
    for x in (x for x in board.get_stackup().layers if x.proto.enabled):
        if bt.BoardLayer.Name(x.layer).endswith('_Cu'):
            if above is not None:
                out[above, x.layer] = mm
            above, mm = x.layer, 0
        else:
            mm += x.thickness / MM
    return out


def upon(new, items, between, quiet):
    """[(mm, net, layer, net, layer, mm between)]: how far new tracks run along tracks of other nets on the next copper layer, at most their width beside
    them. between: `laminates`; quiet: nets that don't matter, as supplies"""
    ends = lambda t: ((t.start.x / MM, t.start.y / MM), (t.end.x / MM, t.end.y / MM))
    pieces = lambda a, b, long: ((tuple(p + (q - p) * k / n for p, q in zip(a, b)), tuple(p + (q - p) * (k + 1) / n for p, q in zip(a, b))) for n in (max(1, math.ceil(math.dist(a, b) / long)),) for k in range(n))
    next_to, cells, out = collections.defaultdict(dict), collections.defaultdict(list), collections.Counter()
    for (one, other), mm in between.items():
        next_to[one][other] = next_to[other][one] = mm
    for t in items:
        if not isinstance(t, Via) and t.layer in next_to and t.net.name not in quiet:
            for p, q in pieces(*ends(t), 1):
                cells[t.layer, int(p[0]), int(p[1])].append((t.net.name, t.width / MM, p, q))
    for t in new:
        if t.net.name in quiet:
            continue
        for p, q in pieces(*ends(t), 0.25) if t.layer in next_to else ():
            long, (x, y) = math.dist(p, q), ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
            for layer in next_to[t.layer]:
                met = {n for i in (-2, -1, 0, 1, 2) for j in (-2, -1, 0, 1, 2) for n, w, a, b in cells[layer, int(x) + i, int(y) + j]
                       if n != t.net.name and long and abs((q[0] - p[0]) * (b[0] - a[0]) + (q[1] - p[1]) * (b[1] - a[1])) > 0.9 * long * math.dist(a, b) > 0
                       and distance((x, y), a, b) < w + t.width / MM}
                for n in met:
                    out[(t.net.name, t.layer), (n, layer)] += long
    # Two new ones have met from both sides
    return sorted(((mm, *a, *b, next_to[a[1]][b[1]]) for (a, b), mm in out.items() if (mm, a) >= (out.get((b, a), 0), b)), reverse=True)


def beside(new, items, one, other, gap):
    """[(mm, net, net)]: how far new tracks run nearer than gap to tracks of the other side of a pair of net sets, on the same layer"""
    ends = lambda t: ((t.start.x / MM, t.start.y / MM), (t.end.x / MM, t.end.y / MM))
    out, cells = collections.Counter(), collections.defaultdict(list)
    for t in items:
        if not isinstance(t, Via) and t.net.name in one | other:
            a, b = ends(t)
            for k in range(n := max(1, int(math.dist(a, b)))):
                p, q = [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in (k, k + 1)]
                cells[t.layer, int(p[0]), int(p[1])].append((t.net.name, t.width / MM, p, q))
    reach = range(-2 - math.ceil(gap), 3 + math.ceil(gap))
    for t in new:
        for mine, theirs in ((one, other), (other, one)):
            if t.net.name in mine:
                a, b = ends(t)
                for k in range(n := max(1, round(math.dist(a, b) / 0.2))):
                    p = (a[0] + (b[0] - a[0]) * (k + 0.5) / n, a[1] + (b[1] - a[1]) * (k + 0.5) / n)
                    for who in {m for x in reach for y in reach for m, w, c, e in cells[t.layer, int(p[0]) + x, int(p[1]) + y]
                                if m in theirs and m != t.net.name and distance(p, c, e) < (w + t.width / MM) / 2 + gap - 0.001}:
                        out[tuple(sorted((t.net.name, who)))] += math.dist(a, b) / n
    return sorted(((v, *k) for k, v in out.items() if v > 0.05), reverse=True)


# ---- the picture: the board as it was in pale colours, the new copper over it in full ones, on layers that the board does not use

COLORS = {'F.Cu': ('red', (200, 0, 0)), 'B.Cu': ('blue', (0, 60, 220)), 'In1.Cu': ('green', (0, 140, 50)), 'In2.Cu': ('orange', (225, 120, 0)),
          'In3.Cu': ('purple', (150, 0, 180)), 'In4.Cu': ('turquoise', (0, 150, 160)), 'In5.Cu': ('brown', (120, 70, 20)), 'In6.Cu': ('olive', (120, 125, 0))}
VIAS, OPEN = bt.BL_User_44, bt.BL_User_45
OTHERS, MOVED = (bt.BL_User_10, bt.BL_User_9), (bt.BL_User_11, bt.BL_User_8)  # outlines and references of parts, front and back, for `kc place`


def drawn_on(copper_layer):
    """The user layer for the new tracks of a copper layer"""
    name = layer_name(copper_layer)
    return bt.BoardLayer.Value(f'BL_User_{ {"F.Cu": 43, "B.Cu": 12}.get(name) or 12 + int(name[2:-3]) }')


def color(name):
    return COLORS.get(name) or COLORS[f'In{(int(name[2:-3]) - 1) % 6 + 1}.Cu']


def theme():
    """KiCad's settings of the colours"""
    rgb = lambda c: 'rgb({}, {}, {})'.format(*c)
    pale = lambda c: rgb([round(255 - (255 - x) * 0.22) for x in c])
    board = {'background': 'rgb(255, 255, 255)', 'edge_cuts': 'rgb(0, 0, 0)', 'f_mask': 'rgb(190, 190, 190)', 'b_mask': 'rgb(215, 215, 215)',
             'f_silks': 'rgb(110, 110, 110)', 'via_hole': 'rgb(255, 255, 255)', 'user_44': 'rgb(0, 0, 0)', 'user_45': 'rgb(255, 0, 255)', 'user_10': 'rgb(120, 120, 120)', 'user_9': 'rgb(150, 140, 170)', 'user_11': 'rgb(0, 130, 60)', 'user_8': 'rgb(130, 40, 200)', 'copper': {}}
    for name in ('F.Cu', 'B.Cu', *(f'In{i}.Cu' for i in range(1, 31))):
        board['copper'][name[:-3].lower()] = pale(color(name)[1])
        board[bt.BoardLayer.Name(drawn_on(bt.BoardLayer.Value(f'BL_{name[:-3]}_Cu')))[3:].lower()] = rgb(color(name)[1])
    return {'meta': {'name': 'plan', 'version': 5}, 'board': board}


def drawn(c, new, left, names, out, parts=()):
    """Writes OUT.pdf, the board at 1:1 with what is new in colour. parts: [(polygon in mm, reference, whether it moves, 1 on the back)] in place of the silkscreen. The
    copy gets the drawing for that long, unsaved. Returns the places of what is new and open"""
    if not shutil.which('pdftoppm'):
        raise Problem('pdftoppm is missing (package poppler-utils)')
    api, shapes = c.pcb.api, []

    def segment(a, b, width, layer):
        s = BoardSegment()
        s.start, s.end, s.layer, s.attributes.stroke.width = a, b, layer, round(width)
        shapes.append(s)
    for x in new:
        if isinstance(x, Via):
            s = BoardCircle()
            s.center, s.layer = x.position, VIAS
            s.radius_point = Vector2.from_xy(x.position.x + round(x.diameter / 2), x.position.y)
            s.attributes.fill.filled = True
            shapes.append(s)
        else:
            segment(x.start, x.end, x.width, drawn_on(x.layer))
    missing = [e for e in left if e.net.name in names]
    for e in missing:
        segment(Vector2(e.start.position), Vector2(e.end.position), 0.15 * MM, OPEN)
    for polygon, ref, moves, side in parts:
        layer = (MOVED if moves else OTHERS)[side]
        corners = [Vector2.from_xy(round(x * MM), round(y * MM)) for x, y in polygon]
        for a, b in zip(corners, corners[1:] + corners[:1]):
            segment(a, b, (0.12 if moves else 0.06) * MM, layer)
        (x0, y0), (x1, y1) = (tuple(map(f, zip(*polygon))) for f in (min, max))
        long, short = max(x1 - x0, y1 - y0), min(x1 - x0, y1 - y0)
        height = max(0.35, min(1.6, 0.7 * short, long / len(ref)))
        t = BoardText()
        t.value, t.position, t.layer = ref, Vector2.from_xy(round((x0 + x1) / 2 * MM), round((y0 + y1) / 2 * MM)), layer
        t.attributes.size, t.attributes.stroke_width, t.attributes.angle = Vector2.from_xy(round(height * MM), round(height * MM)), round(0.14 * height * MM), 90 if y1 - y0 > 1.3 * (x1 - x0) else 0
        t.attributes.horizontal_alignment, t.attributes.vertical_alignment = HorizontalAlignment.HA_CENTER, VerticalAlignment.VA_CENTER
        shapes.append(t)
    enabled = api.get_enabled_layers()
    layers = copper_layers(api)
    own = [*map(drawn_on, layers), *([*OTHERS, *MOVED] if parts else []), VIAS, OPEN]
    api.set_enabled_layers(len(layers), [*(x for x in enabled if x not in layers and x not in own), *own])
    made = api.create_items(shapes) if shapes else []
    settings = PlotSettings()
    settings.layers = [*layers, bt.BL_B_Mask, bt.BL_F_Mask, *([] if parts else [bt.BL_F_SilkS]), *own, bt.BL_Edge_Cuts]
    settings.scale, settings.color_theme, settings.plot_reference_designators = 1, 'plan', True
    result = api.export_pdf(out + '.pdf', settings, single_document=False)
    if not os.path.exists(out + '.pdf'):
        raise Problem(f'KiCad exported nothing: {result.proto.message}')
    if parts and made:
        api.remove_items(made)
    return [(p.x / MM, p.y / MM) for x in new for p in ((x.position,) if isinstance(x, Via) else (x.start, x.end))] + \
        [(p.position.x_nm / MM, p.position.y_nm / MM) for e in missing for p in (e.start, e.end)]


def copper_layers(api):
    """From the back to the front, as they are drawn"""
    return sorted((x for x in api.get_enabled_layers() if layer_name(x).endswith('.Cu')), key=lambda x: (x != bt.BL_B_Cu, x == bt.BL_F_Cu, -x))


def what_is_new(api, new, missing):
    used = {layer_name(x.layer) for x in new if not isinstance(x, Via)}
    return ', '.join([*(f'{x} {color(x)[0]}' for x in map(layer_name, reversed(copper_layers(api))) if x in used), 'vias black', *(['open lines pink'] if missing else [])]) + '; what was there is pale'


def picture(c, new, left, names, box, out):
    """Writes OUT.png and returns what it shows, in words"""
    progress.at('drawing the picture')
    ends = drawn(c, new, left, names, out)
    shown, scale = cut(out + '.pdf', box or widened([(*p, *p) for p in ends], 3) if ends else None, 1600, out + '.png')
    os.remove(out + '.pdf')
    return 'x {:.2f}..{:.2f}, y {:.2f}..{:.2f} mm, {:.2f} pixels per mm'.format(shown[0], shown[2], shown[1], shown[3], scale) + \
        '. New: ' + what_is_new(c.pcb.api, new, any(e.net.name in names for e in left))
