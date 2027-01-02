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
from kipy.board_types import BoardCircle, BoardSegment, BoardText, Track, Via, Zone, unwrap  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.errors import ApiError  # noqa: E402
from kipy.proto.board import board_routing_pb2, board_rules_pb2, board_types_pb2 as bt  # noqa: E402
from kipy.proto.common.commands import editor_commands_pb2  # noqa: E402
from kipy.proto.common.types.base_types_pb2 import RuleSeverity  # noqa: E402
from kipy.proto.common.types.enums_pb2 import HorizontalAlignment, VerticalAlignment  # noqa: E402

from .board import crossing, layer_name, on_layers  # noqa: E402
from .boardio import FILLED, MM, PAD, VIA as NEW_VIA, Rules, alike, as_laid, bare_places, distance, flat, grid_steps, inside, lay, once as each_once, ratsnest, refill, simple, snapshot  # noqa: E402
from . import advice, bundle, current, steer as steering  # noqa: E402
from .facts import names as some, short, violations  # noqa: E402
from .look import cut, widened  # noqa: E402
from .pairs import lay_all, match, net_lengths  # noqa: E402
from .room import AHEAD, BETTER, PASTE, New, Room, around, line_of  # noqa: E402

ROOT = f'{tempfile.gettempdir()}/kicad-route-{os.getuid()}'
KEPT = 24 * 3600  # seconds a plan is there
STEPS, CELLS = (0.05, 0.1), 3e6  # mm, the router's grid: the finer one, which saves vias, if the board has no more cells than that
VIA = 4  # what the router takes a via for, in mm of track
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
    """(step, a place on the grid): the grid of `step` through 0, 0, or if vias don't fit on it between the pads of a BGA, as one is
    turned by 45 degrees or has an odd pitch, a finer one laid through these places"""
    dense = [(p, *found) for p in parts if len(p.pads) >= 16 and (found := via_places(p, rules, layers))]

    def hits(step, through, places):
        off = lambda v, t: abs((v - t) / step - round((v - t) / step)) * step
        return sum(math.hypot(off(x, through[0]), off(y, through[1])) <= play for x, y, play in places)
    grids = [(step, (0, 0))]
    for part, pitch, places in dense:
        if part.angle % 45 == 0:  # else no upright grid goes through all
            way = pitch / 2 / (math.sqrt(2) if part.angle % 90 else 1)
            n = math.ceil(way / step - 1e-9)
            grids.append((way / n, places[0][:2]))
    count = lambda g: sum(hits(*g, places) for *_, places in dense)
    best = max(grids, key=count)
    return best if count(best) >= 1.1 * count(grids[0]) else grids[0]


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
    work = Laying(c, a, d)
    if nothing := work.which():
        return nothing
    work.terms()
    work.exchanged()
    work.set_out()
    work.bundled()
    work.matched()
    if work.pairs:
        work.coupled()
    work.rounds()
    work.push()
    work.mend()
    work.put_back()
    work.spared_joins()
    work.left_alone()
    work.finish()
    return work.tell()


class Laying:
    """One plan of `kc route` on the copy, its steps in the order of `lay_open`"""

    def __init__(self, c, a, d):
        self.c, self.board, self.api, self.a, self.d, self.told = c, c.pcb, c.pcb.api, a, d, []
        keep_off(self.board, self.a.keep_off)
        refill(self.api)
        self.every = {n.name for n in self.api.get_nets() if n.name}
        self.parts = {p.ref: p for p in self.board.parts()}
        self.pads = [p for part in self.parts.values() for p in part.pads]
        self.edges = ratsnest(self.api)
        self.was_open = collections.Counter(e.net.name for e in self.edges)
        self.box = box_of(self.a.area) if self.a.area else None

    def which(self):
        """Which nets. Returns what `lay_open` does if there is nothing to lay"""
        asked = matching([*self.a.nets, *(x for t in self.a.bundle for x in t.split(','))], self.every)
        self.begin, self.replaced = [], set()  # what --from has laid, and the ids of what it takes up for that
        if self.a.start:
            if self.a.pairs or self.a.match or self.a.bundle or self.a.swap or self.a.inside:
                raise Problem('--from goes with none of --pairs, --match, --bundle, --swap and --inside')
            there = f'{os.path.dirname(self.d)}/{self.a.start}'
            if not os.path.exists(f'{there}/plan.json'):
                raise Problem(f'--from {self.a.start}: no such plan of this project, see `kc route --plans`')
            with open(f'{there}/edits.pb', 'rb') as f:
                self.begin = [unwrap(x) for x in editor_commands_pb2.ApplyEdits.FromString(f.read()).as_read[1].items]
            with open(f'{there}/plan.json') as f:
                was = json.load(f)
            self.replaced = set(was['removed'])
            if not asked and not self.a.at and not self.box and not self.a.all:
                asked = set(was['names']) & self.every
        for t in self.a.at:
            found = [p for p in self.pads if str(p) == t or p.part.ref == t]
            if not found:
                raise Problem(f'no part or pad {t!r} on the board')
            asked |= {p.net for p in found if p.net}
        if self.box:
            asked |= {p.net for p in self.pads if p.net and self.box[0] <= p.at[0] <= self.box[2] and self.box[1] <= p.at[1] <= self.box[3]}
        if self.a.all:
            asked |= set(self.was_open)
        singles = matching(self.a.single, self.every) if self.a.single else set()
        singles |= matching([x for t in self.a.bundle for x in t.split(',')], self.every) if self.a.bundle else set()  # who names them there wants them there
        self.twins = {m for n in asked - singles if other_of_pair(n, self.every) for m in (n, other_of_pair(n, self.every))}
        self.poured = {z.net.name for z in self.api.get_zones() if z.proto.type == bt.ZT_COPPER and z.net and z.net.name}
        self.names = asked - self.twins
        if not self.a.again:
            self.names = {n for n in self.names if self.was_open[n]}
        open_twins, self.pairs = sorted(n for n in self.twins if self.was_open[n]), []
        if self.a.pairs:
            if not hasattr(board_routing_pb2, 'RouteDiffPair'):
                raise Problem(f'the KiCad at {PREFIX} cannot lay pairs: --pairs needs one with RouteDiffPair')
            if self.a.may_move or self.a.inside:
                raise Problem('--pairs does not go with --may-move or --inside yet')
            self.pairs = sorted({tuple(sorted((n, other_of_pair(n, self.every)), key=lambda x: x[-1] in 'N-' or 'N' in x[-3:])) for n in (self.twins if self.a.again else open_twins)})
        elif skipped := sorted(self.twins) if self.a.again else open_twins:
            self.told.append(f'left alone, differential pairs: {some(skipped)}. --pairs lays them side by side; as two single tracks: --single')
        if not self.names and not self.pairs:
            return ['nothing to lay: ' + ('all that is asked for are differential pairs, and those go with --pairs only' if self.twins and (self.a.again or open_twins) and asked <= self.twins else
                                          'all of these nets are whole' + (' but the pairs' if open_twins else '')), *self.told], None

    def terms(self):
        """On what terms: layers, prices, widths, lengths"""
        self.within = self.box if self.a.inside else None
        self.give = matching(self.a.may_move, self.every) - self.names - self.twins if self.a.may_move else set()
        self.of_pairs = {n for p in self.pairs for n in p}
        own_planes = power_layers(f'{self.c.project}.kicad_pcb', self.board)
        self.planes, self.costs, self.via, (self.of_power, self.dear) = wishes(self.a, self.board, own_planes)
        self.whole_planes = advice.fills(self.api, own_planes[0])
        from .placeio import GROUND  # it needs this module
        self.supplies = {(k, n): v for (k, n), v in advice.fills(self.api, {layer_name(x).removesuffix('.Cu') for x in self.api.get_enabled_layers()}).items() if not GROUND.search(n)}
        self.costly = {}  # {net: what a mm in its filled copper costs others}
        for t in self.a.spare:
            name, equals, times = t.rpartition('=')
            self.costly |= dict.fromkeys(matching([name if equals else t], self.every), dearer(times) if equals else SPARED)
        self.loaded, unfit_ = current.carried(self.a.power, self.parts.values())
        self.told += unfit_
        if of_file := sorted({n for _, n in self.supplies if n not in self.costly and n in self.loaded and max(self.loaded[n]['cont'], self.loaded[n]['peak']) >= current.LEAST}):
            self.costly |= dict.fromkeys(of_file, SPARED)
            self.told.append(f'spared, as by {os.path.basename(self.a.power)} they carry current: {some([f"{short(n)} ({current.amps(self.loaded[n])})" for n in of_file], 8)}')
        if bare_ := sorted(n for n in self.costly if n not in {x for _, x in self.supplies} and not GROUND.search(n)):
            raise Problem(f'--spare {some(bare_)}: no filled copper of it on the board')
        self.widths = [(n, number_of(v, '--width')) for pattern, v in pairs_in(self.a.width, '--width') for n in matching([pattern], self.every)]
        self.keep_apart = []
        self.groups = []  # to be of one length: (as asked, nets, mm)
        for what, v in pairs_in(self.a.match, '--match'):
            if not hasattr(board_routing_pb2, 'MatchLengths'):
                raise Problem(f'the KiCad at {PREFIX} cannot match lengths: --match needs one with MatchLengths')
            group = matching(what.split(','), self.every)
            if bad := sorted(group & self.twins or group & self.poured):
                raise Problem(f'--match: {some(bad)}: not for pairs, nor for nets with a zone')
            if len(group) < 2 or not group <= self.names:
                raise Problem(f'--match {what!r}: it takes two nets or more, all of them to be laid now; with --again if they lie already')
            self.groups.append((what, group, number_of(v, '--match')))
            self.keep_apart += [(x, y, ROOM) for i, x in enumerate(what.split(',')) for y in what.split(',')[i:]]
        self.of_groups = {n for _, group, _ in self.groups for n in group}
        self.layers = [x for x in self.api.get_enabled_layers() if layer_name(x).endswith('.Cu')]
        self.rules = Rules(self.api, sorted(self.layers, key=lambda x: (x == bt.BL_B_Cu, x)))
        if by_amps := current.as_wide(self.loaded, self.names - self.poured - {n for n, _ in self.widths}, self.parts.values(), self.rules):
            self.widths += by_amps.items()
            self.told.append(f'as wide as their current wants, by {os.path.basename(self.a.power)}: {some([f"{short(n)} {w:g} mm ({current.amps(self.loaded[n])})" for n, w in sorted(by_amps.items())], 8)}. --width says otherwise')
        self.step = next((s for s in STEPS if self.cells(s) <= CELLS), STEPS[-1])
        self.step, self.through = fitted([p for p in self.parts.values() if any(q.net in self.names | self.give for q in p.pads)], self.rules, self.rules.layers, self.step)
        self.spent = 0  # seconds of searching

    def cells(self, step):
        x1, y1, x2, y2 = self.board.outline() or (0, 0, 1e3, 1e3)
        return (x2 - x1) * (y2 - y1) / step ** 2 * len(self.layers)

    def job(self, gone=(), nets=None, near=False, on=None, **more):
        """The board as the router reads it, on these terms. near: as near to each other as the rules allow; on: this layer only"""
        return snapshot(self.api, self.step, self.planes if on is None else [layer_name(x)[:-3] for x in self.rules.layers if x != on], self.names - self.of_groups if nets is None else nets,
                        self.costs, [] if near else self.keep_apart, gone=gone, within=self.within, widths=self.widths, rules=self.rules, through=self.through,
                        spare=dict.fromkeys({n for _, n in self.supplies}, 1) | self.costly, **more)

    def search(self, k, text, share, seeds, *more, aside=()):
        """aside: nets that take part, but what is laid of them is left away again"""
        t = time.time()
        result = router(self.d, k, text, [f'seconds={0.7 * share:.1f}', f'tidy={0.2 * share:.1f}', f'via={VIA * self.via:g}', f'paste={PASTE}', f'better={BETTER}', *more], self.a.threads, seeds)
        self.spent += time.time() - t
        if aside:
            names_ = {n.replace(' ', '_') for n in aside}  # as they are in the router's text
            ids = {w[1] for w in map(str.split, text.split('\n')) if w and w[0] == 'net' and w[3] in names_}
            result = [w for w in result if w[0] not in ('track', 'via', 'open') or w[1] not in ids]
            with open(f'{self.d}/result{k}', 'w') as f:
                f.writelines(' '.join(w) + '\n' for w in result)
        return result

    def exchanged(self):
        """--swap: which net takes which pad"""
        if self.a.bundle and (self.a.pairs or self.a.match or self.a.may_move or self.a.swap):
            raise Problem('--bundle goes with none of --pairs, --match, --may-move and --swap: lay the bundle in a plan of its own first')
        self.exchange = None
        if self.a.swap:
            from .swap import Swap, asked as exchanged
            if self.a.pairs or self.a.match or self.a.again or self.a.may_move or self.a.inside:
                raise Problem('--swap goes with none of --pairs, --match, --again, --may-move and --inside: lay the rest in a plan of its own afterwards')
            groups_, part = exchanged(self.a.swap, self.a.fix, self.names, self.parts)
            plugged = {z.net.name for z in self.api.get_zones() if z.proto.type == bt.ZT_COPPER and z.net and z.net.name and self.rules.layers[0 if part.side == 'front' else -1] not in z.layers} - self.names
            threads = self.a.threads or max(1, len(os.sched_getaffinity(0)) // 2)
            fit = int(os.sysconf('SC_AVPHYS_PAGES') * os.sysconf('SC_PAGE_SIZE') / 2 / (200 * self.cells(self.step)))  # so many tries have room in memory

            def best(name, text, share, many, tidy, *more):
                seeds = max(1, min(threads if many else SEEDS if self.cells(self.step) <= SMALL else threads // 7, fit))
                return self.search(f'-{name}', text, self.a.seconds * share, seeds, f'seconds={(0.9 - tidy) * share * self.a.seconds:.0f}', f'tidy={tidy * share * self.a.seconds:.0f}', *more)
            self.exchange = Swap(self.board, groups_, part, self.names, {p.net for p in part.pads} & plugged, self.rules, self.rules.layers, lattice, lambda nets, as_net: self.job(nets=nets, as_net=as_net)[0], best)
            self.exchange.run()
            self.exchange.give()
            refill(self.api)
            self.parts = {p.ref: p for p in self.board.parts()}
            self.pads, self.edges, self.rules = [p for part in self.parts.values() for p in part.pads], ratsnest(self.api), Rules(self.api, self.rules.layers)
            self.was_open = collections.Counter(e.net.name for e in self.edges)
            self.told += self.exchange.told()

    def set_out(self):
        """What is taken up, and what lies there and goes in as `laid`: of --again, --may-move and --from"""
        self.errors_before, self.before = judged(self.board), copper(self.api)
        if bad := [m for ms in self.errors_before.values() for m in ms if m.error_type == board_rules_pb2.DRCET_INVALID_OUTLINE]:
            raise Problem(f'the board outline is malformed ({bad[0].description} at {bad[0].position.x_nm / 1e6:.2f},{bad[0].position.y_nm / 1e6:.2f}): a plan on it '
                          'would be checked against nothing. Mend it first, `kc drc` says where')
        boxes = [box_of(x, '--leave') for x in self.a.leave if x.count(',') == 3]
        of_them = matching([x for x in self.a.leave if x.count(',') != 3], self.every)

        def in_a_box(x):
            line = line_of(x)
            return any(any(b[0] <= p[0] <= b[2] and b[1] <= p[1] <= b[3] for p in line) or any(crossing([p, q], [(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])]) for p, q in zip(line, line[1:])) for b in boxes)
        self.stays = {i for i, x in self.before.items() if x.net.name in of_them or in_a_box(x)}
        self.gone, self.laid, self.head = self.loosen(self.names | self.of_pairs, self.within) if self.a.again else set(), [], ''
        if self.exchange:
            self.laid = self.exchange.paths
            self.api.create_items(each_once(self.exchange.items(), copper(self.api).values()))
            refill(self.api)
        lie = {x.net.name for x in self.before.values()}
        self.held = dict.fromkeys(matching(self.a.may_move, self.every) & self.twins & lie if self.a.may_move else (), (A_PAIR, None))  # nets of --may-move that stay: {net: (why, where or None)}
        if self.give:
            may = self.loosen(self.give)
            # What lies on something since a part was put there has to go anyway, piece by piece; the router joins what is left of the net
            amiss = board_rules_pb2.DRCET_CLEARANCE, board_rules_pb2.DRCET_SHORTING_ITEMS, board_rules_pb2.DRCET_HOLE_CLEARANCE, board_rules_pb2.DRCET_TRACKS_CROSSING
            on_others = {i for kind, _, items, *_ in self.errors_before if kind in amiss for i in items if i in may and self.before[i].net.name not in self.poured | self.of_pairs}
            if on_others:
                self.names |= (under := {self.before[i].net.name for i in on_others})
                self.give -= under
                self.gone |= on_others
                self.told.append(f'taken up, as they lay on something else or too near to it: {len(on_others)} tracks and vias of {some(sorted(under))}')
            strange = {}
            for i, x in self.before.items():
                if x.net.name in self.give and i not in may:
                    self.held.setdefault(x.net.name, ('kept by --leave' if i in self.stays else 'locked at least in part' if x.locked else 'in a group at least in part', middle(x)))
            self.give -= set(self.held)
            self.head = self.job(self.gone)[0][:4000]
            self.laid = as_laid(self.api, [x for x in (*self.before.values(), *self.begin) if x.net.name in self.give and x.id.value not in self.replaced], self.head, strange)
            self.held |= {n: ('an arc' if hasattr(x, 'mid') else OFF_GRID, middle(x)) for n, x in strange.items()}
            # Those that the router can't take as they lie stay where they are: it would have to find another way for them, and might not
            text, numbers, _ = self.job(self.gone | self.loosen({n for n, _ in self.laid}), self.names - self.of_groups | {n for n, _ in self.laid})
            text += ''.join(f'laid {i} {corners}\n' for net, corners in self.laid for i, n in numbers.items() if n == net)
            unfit = {numbers[int(w[1])]: (float(w[2]), float(w[3])) if len(w) > 2 else None for w in self.search('fit', text, 0, 1, 'gentle=1', 'tidy=0', 'polish=0') if w[0] == 'unfit'}
            self.held |= {n: ('open themselves', None) if self.was_open[n] else ('too near to something there', at) if at else (OFF_GRID, None) for n, at in unfit.items()}
            self.laid = [(n, x) for n, x in self.laid if n not in unfit]
            self.held |= dict.fromkeys((self.give & lie) - {n for n, _ in self.laid} - set(self.held), (OFF_GRID, None))
            self.give = {n for n, _ in self.laid}
            self.gone |= self.loosen(self.give)

        self.came = {x.id.value: x for x in (*self.before.values(), *self.begin) if x.id.value not in self.replaced}.values()
        if self.begin:
            self.begin = [x for x in self.begin if x.net.name in self.names]
            cut = advice.lies_in({(k, n): v for (k, n), v in self.supplies.items() if n in self.costly}, self.begin)
            anew = {n for n, mm in cut.items() if mm >= CUT_ANEW}
            self.head = self.job()[0][:4000]
            begun = as_laid(self.api, [x for x in self.begin if x.net.name not in anew], self.head)
            self.laid = self.laid + begun
            self.told.append(f'FROM PLAN {self.a.start}: {len({n for n, _ in begun})} of {len(self.names)} nets begin as they lie there' + (f'; anew, as they cut what --spare names: {some(sorted(anew, key=lambda n: -cut[n]), 12)}' if anew else ''))

        self.came = [x for x in self.came if x.net.name in {n for n, _ in self.laid}] if self.head else []  # the nets that are `laid`, as they lie

        # The filled zones lose something to the tracks: what that opens is laid in the next round. What the router found no way for is not
        # tried again: the first round's copper is fixed then
        self.stuck, self.rivals, self.detours = {}, collections.defaultdict(set), {}
        self.late = set()  # nets whose turn did not come

        # Open nets with a zone that are not asked for: their pads still need a via, and new lines may close them in
        self.room_for = set() if self.a.no_keep_room else {n for n in self.poured if self.was_open[n]} - self.names
        self.nets = {n.name: n for n in self.api.get_nets()}

        # Of nets with a zone that nobody asked for only what the new lines cut off is joined again: what was open before is told, not laid
        by_net, zones_of = collections.defaultdict(dict), collections.defaultdict(list)
        for x in (*self.api.get_pads(), *copper(self.api).values(), *self.api.get_zones()):
            if x.net and x.net.name in self.poured - self.names - self.of_pairs and self.was_open[x.net.name]:
                zones_of[x.net.name].append(x) if isinstance(x, Zone) else by_net[x.net.name].update({x.id.value: x})
        self.were_apart = {n: off_the_zone(self.api, items, zones_of[n]) for n, items in by_net.items()}

    def loosen(self, nets, within=None):
        return free(self.api, nets, within) - self.stays

    def heed(self, result, numbers):
        """Why lines stayed open"""
        by_word = {n.replace(' ', '_'): n for n in numbers.values()}  # as they are in the router's text
        self.late = {numbers[int(w[1])] for w in result if w[0] == 'open' and w[3] == 'no-time'}
        for w in result:
            if w[0] == 'open' and w[3] != 'no-time':  # that is tried again in the next round
                self.stuck.setdefault(numbers[int(w[1])], (w[3] == 'no-way', [(float(x), float(y)) for x, y in zip(w[4::2], w[5::2])]))
            elif w[0] == 'far':
                self.detours[numbers[int(w[1])]] = f'{float(w[2]):.0f} mm with {w[3]} vias for {float(w[4]):.1f} mm'
            elif w[0] == 'clash':
                self.rivals[by_word[w[3]]].update(by_word[x] for x in w[4:])

    def back(self, nets=None, to=None):
        """The copper as it was, of these nets or all; `to`: as `copper` told it, else as it was at first"""
        to = self.before if to is None else to
        now = copper(self.api)
        ours = lambda x: nets is None or x.net.name in nets
        changed = {i for i, x in now.items() if i in to and (x.net.name != to[i].net.name or as_it_lies(x) != as_it_lies(to[i]))}  # a via that was pushed keeps its id
        self.api.remove_items([x for i, x in now.items() if i in changed or i not in to and ours(x)])
        self.api.create_items([x for i, x in to.items() if i in changed or i not in now and ours(x)])
        refill(self.api)

    def cut_only(self, text, numbers):
        """The router's text without the places of these"""
        there = {str(i): {(round(x, 3), round(y, 3)) for places in self.were_apart[n].values() for x, y in places} for i, n in numbers.items() if n in self.were_apart}
        return '\n'.join(line for line in text.split('\n') if not line.startswith('term ') or (w := line.split(None, 6))[1] not in there or (round(float(w[4]), 3), round(float(w[5]), 3)) not in there[w[1]])

    def only_near(self, cells, text, numbers, but=()):
        """The router's text without those pads of them that are elsewhere, or at the places `but`: each takes a search"""
        ids = {str(i) for i, n in numbers.items() if n in self.room_for}
        return '\n'.join(line for line in text.split('\n') if not line.startswith('term ') or (w := line.split(None, 6))[1] not in ids or
                         cell(*(at := (float(w[4]), float(w[5])))) in cells and (round(at[0], 3), round(at[1], 3)) not in but)

    def with_vias(self, room, ends):
        """(tracks and vias, ends without): for each of these ends, (net, place, layers), a via to the largest piece of its zone on some layer with a
        straight track to it, where there is a free place. What is given to one is taken for the next"""
        room.read([around([at], WAY + AHEAD) for _, at, _ in ends])
        out, made = [], []
        for n, at, on in ends:
            big = lambda x: (x[1][2] - x[1][0]) * (x[1][3] - x[1][1])
            planes_ = sorted((max(pieces, key=big) for pieces in room.fills(n).values() if pieces), key=big, reverse=True)  # the largest piece on each layer: any of them will do
            size = lambda k, layers: max(max(getattr(s, k).opt, getattr(s, k).min) for s in (self.rules.size(self.rules.group[n], x) for x in layers))
            for layer, plane in itertools.product(on, planes_):
                v, t = Via(), Track()
                v.net = t.net = self.nets[n]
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

    def loose_ends(self, edges, on_pieces=False):
        """[(net, place, layers)] of the ends of these open lines that are no zones. on_pieces: for one that is a cut off piece of a fill the pad on it, too"""
        zones = {z.id.value: z for z in self.api.get_zones()}
        ends = [(e.net.name, (x.position.x_nm / MM, x.position.y_nm / MM), tuple(y for y in x.layers if y in self.layers)) for e in edges for x in (e.start, e.end) if x.item.value not in zones]
        outlines = functools.cache(lambda net: [(layer, line, abs(area(line))) for z in zones.values() if z.net and z.net.name == net for layer, ps in z.filled_polygons.items() for p in ps for line in [flat(p.proto.outline)]])
        for e in edges if on_pieces else ():
            for x in (e.start, e.end):
                if x.item.value in zones:
                    at, found = (x.position.x_nm / MM, x.position.y_nm / MM), []
                    for p in self.pads:
                        # the piece round a pad is the smallest whose outline has it: spokes leave the pad itself free
                        if p.net == e.net.name and (round_ := [(size, layer, line) for layer, line, size in outlines(p.net) if layer in on_layers(p.item) and inside(line, p.at)]):
                            size, layer, line = min(round_)
                            if size < max(s for *_, s in outlines(p.net)) and min(distance(at, a, b) for a, b in zip(line, line[1:] + line[:1])) < 0.05:
                                found.append((math.dist(p.at, at), (p.net, p.at, (layer,))))
                    ends += [end for _, end in sorted(found)[:1]]
        return list(dict.fromkeys(ends))

    def in_doubt(self, near):
        """(where something open of them in these cells has no such place, where the router is not to look). A bent track may still join that, which
        the router tells. On a large board it can't tell in time of many: there only what had such a place on the board as it was is in doubt"""
        ends = [x for x in self.loose_ends(ratsnest(self.api, sorted(self.room_for))) if cell(*x[1]) in near]
        lost = self.with_vias(Room(self.api, [p.item for p in self.board.parts()]), ends)[1] if ends else []
        never = self.with_vias(self.as_it_was, lost)[1] if lost and self.as_it_was else []
        return [at for n, at, on in lost if (n, at, on) not in never], {(round(x, 3), round(y, 3)) for _, (x, y), _ in never}

    def shut_in(self, places, never):
        """How many of their lines find no way as the board is: those in doubt, laid with their neighbours, which need room too"""
        if not places:
            return 0
        text, numbers, _ = self.job(nets=self.room_for)
        return sum(int(w[2]) for w in self.search('shut', self.only_near(cells_round(places), text, numbers, never), min(20, max(5, self.a.seconds / 6)), 1, 'tidy=0', 'polish=0') if w[0] == 'open' and w[3] != 'no-time' and numbers[int(w[1])] in self.room_for)

    def bundled(self):
        """Bundles first: they need room side by side, and nothing moves them afterwards"""
        if self.gone and (self.pairs or self.groups or self.a.bundle):
            self.api.remove_items([x for i, x in copper(self.api).items() if i in self.gone])
            refill(self.api)
            self.gone = set()

        self.bundles = []  # (as asked, its lanes, {net: tracks}, layer, nets without a place)
        for k, (what, group) in enumerate(bundle.groups(self.a.bundle, self.names, matching)):
            if not (lanes := bundle.lanes(group, self.board.parts())):
                raise Problem(f'--bundle {what}: no two of these nets go between the same two parts')
            side = lambda p: self.rules.layers[0 if p.part.side == 'front' else -1]
            found = []  # (lines laid, mm by what a layer costs), best first; layer, numbers
            for on in self.rules.layers:
                plain = layer_name(on)[:-3]
                if plain in self.planes or any(on != side(p) and not p.item.padstack.drill.diameter.x for lane in lanes for p in (lane.a, lane.b)):
                    continue
                text, numbers, _ = self.job(nets=group, on=on, window=bundle.around(lanes))
                wide = max(s.track_width.opt or s.track_width.min for s in (self.rules.size(self.rules.group[lane.net], on) for lane in lanes)) / MM
                text, joined = bundle.in_text(text, numbers, lanes, 2 * wide if self.a.gap is None else self.a.gap)
                if len(lanes) - len(joined) < 2:
                    raise Problem(f'--bundle {what}: these lines are joined already; with --again they are laid anew')
                tracks = [w for w in self.search(f'-bundle{k}{plain}', text, 10, 1, 'seconds=5', 'tidy=0', 'polish=0', 'gentle=1') if w[0] == 'track']
                mm = sum(math.dist((float(w[4]), float(w[5])), (float(w[6]), float(w[7]))) for w in tracks) * self.costs.get(plain, (1, ''))[0]
                found.append((-len({w[1] for w in tracks}), mm, len(found), on, numbers))
            if not found:
                raise Problem(f'--bundle {what}: its pads are on no one layer that takes tracks')
            count, *_, on, numbers = min(found)
            items = collections.defaultdict(list)
            for x in lay(self.api, f'{self.d}/result-bundle{k}{layer_name(on)[:-3]}', numbers) if count < -1 else ():
                items[x.net.name].append(x)
            self.bundles.append((what, lanes, items, on, sorted(group - set(items))))
        self.lying = copper(self.api)

    def matched(self):
        """Those of one length, while each can still go the short way: the longest is what all the others are drawn out to"""
        self.off, self.tries, label_of = {}, collections.defaultdict(list), {p.id: f'pad {p}' for p in self.pads}
        for k, (what, group, mm) in enumerate(self.groups):
            best = None
            for again in range(3):
                for near in (False, True):  # so far apart, or if there is no room for that, as near as the rules allow
                    if todo := group & {e.net.name for e in ratsnest(self.api)}:
                        text, numbers, _ = self.job(nets=todo, near=near)
                        self.search(f'g{k}', text, self.a.seconds / 8, SEEDS if self.cells(self.step) <= SMALL else 1)
                        lay(self.api, f'{self.d}/resultg{k}', numbers)
                answer = match(self.api, sorted(group), mm, min(max(self.a.seconds, 20), 100))  # the client gives up after 120
                wrong = {n: p for n, p in zip(sorted(group), answer.paths) if p.status not in (board_routing_pb2.LMS_WITHIN, board_routing_pb2.LMS_TUNED)}
                now = copper(self.api)
                beside_it = {n: [now[i.value].net.name if i.value in now else label_of.get(i.value) for i in p.obstacles] for n, p in wrong.items()}
                self.tries[what].append(f'{len(group) - len(wrong)}')
                if best is None or len(wrong) < len(best[0]):
                    best = wrong, [x for i, x in copper(self.api).items() if x.net.name in group and i not in self.before], beside_it
                # Who has no room beside the meanders of the others is laid once more, away from these. Beside pads or the like it would go the same way
                crowded = {n for n, p in wrong.items() if p.status == board_routing_pb2.LMS_NO_ROOM and group & set(beside_it[n])}
                if not crowded or again == 2:
                    break
                loose = self.loosen(crowded) - set(self.before)
                self.api.remove_items([x for i, x in copper(self.api).items() if i in loose])
                refill(self.api)
            if len(wrong) > len(best[0]):  # back to the best try
                self.api.remove_items([x for i, x in copper(self.api).items() if x.net.name in group and i not in self.before])
                self.api.create_items(best[1])
            self.off[what] = {n: p.message or board_routing_pb2.LengthMatchStatus.Name(p.status)[4:].lower().replace('_', ' ') + (f' Beside it: {some(list(dict.fromkeys(filter(None, best[2][n]))), 5)}' if any(best[2][n]) else '')
                         for n, p in best[0].items()}
            refill(self.api)

    def coupled(self):
        def turn(gone, laid, k, soft):
            # A zone that a pair cuts is to be joined as well
            cut_off = set(self.poured) & {e.net.name for e in ratsnest(self.api)}
            text, numbers, _ = self.job(gone, self.names - self.of_groups | cut_off, laid=laid, soft=soft)
            self.search(k, self.cut_only(text, numbers), self.a.seconds / 4, SEEDS if self.cells(self.step) <= SMALL else 1)
            return f'{self.d}/result{k}', numbers
        self.steps = []
        *_, result = lay_all(self.api, self.pairs, turn, lambda: judged(self.board), bare_places(self.api, self.of_pairs), self.steps.append, seconds=self.a.seconds)
        with open(result) as f:
            self.heed([line.split() for line in f], self.job()[1])

    def rounds(self):
        """All the rest, and then what that has opened, two times at most"""
        self.searched = [0, 0]  # seconds: for the lines asked for; for the room of others' vias
        self.freed = self.closed = self.paid = 0  # lines of `room_for`: with room after all, and shut in; lines of `names` that this leaves open
        self.until = self.spent + self.a.seconds  # so far all searches together may go but for that room: the first takes FIRST of it at most, each later one half of what is left
        self.as_it_was = Room(self.api, [p.item for p in self.board.parts()]) if self.room_for and not self.pairs and not self.groups and self.cells(self.step) > SMALL else None
        for k in range(1 if self.pairs else 0, 3):
            now_open = collections.Counter(e.net.name for e in ratsnest(self.api))
            begun = {x.net.name for i, x in copper(self.api).items() if i not in self.before} if self.pairs else set()
            ends_of = {n for p in self.pairs if begun.issuperset(p) for n in p if now_open[n] and n not in self.stuck}
            cut_off = {n for n in self.poured if now_open[n] > self.was_open[n]}
            todo = ({n for n in self.names if now_open[n] and n not in self.stuck} | cut_off) - self.of_pairs | ends_of if k else self.names - self.of_groups | self.give
            if not todo:
                break

            self.entered = self.laid
            t = time.time()
            result, numbers, new, opened_ = self.once(k, todo, self.laid)
            self.searched[0] += time.time() - t
            t, before_it = time.time(), self.spent
            near = cells_round(p for t in (*new, *(x for _, _, items, *_ in self.bundles for ts in items.values() for x in ts)) for p in along(t)) if not k and self.room_for and not self.groups else ()
            if near and (shut := self.shut_in(*(doubt := self.in_doubt(near)))):
                self.back(to=self.lying)
                if shut > (already := 0 if self.as_it_was else self.shut_in(*doubt)):  # once more, with them: they may cost the others some room, if more lines than that are joined for it
                    other = self.once('free', todo, as_laid(self.api, new, self.job()[0][:4000]), self.room_for, near)  # from what lies: only round these pads something has to change
                    near |= cells_round(p for t in other[2] for p in along(t))
                    if (left := self.shut_in(*self.in_doubt(near))) + other[3] < shut + opened_:
                        result, numbers, new, more_open = other
                        self.freed, shut, self.paid = shut - left, left, more_open - opened_
                    else:
                        self.back(to=self.lying)
                        lay(self.api, f'{self.d}/result0', numbers, 'Route', self.gone)
                    self.closed = shut - already
                else:
                    lay(self.api, f'{self.d}/result0', numbers, 'Route', self.gone)
            self.searched[1] += time.time() - t
            self.until += self.spent - before_it
            self.heed(result, numbers)
            self.gone, self.laid = set(), []

    def once(self, k, todo, laid, aside=(), near=()):
        """One search for the nets `todo`, which begins with what is `laid`. Returns (the router's lines, its numbers, what is new, how many stay open).
        aside: nets that take part, by their pads in the cells `near`, but get nothing"""
        share = self.a.seconds * (0.5 if aside else FIRST) if k in (0, 'free') else max(LEAST, min(self.a.seconds / 4, (self.until - self.spent) / (1 if k == 'again' else 2)))
        text, numbers, _ = self.job(self.gone, {*todo, *aside})
        text = self.cut_only(text, numbers) if not aside else self.only_near(near, text, numbers) if sum(self.was_open[n] for n in aside) > MANY else text
        text += ''.join(f'laid {i} {corners}\n' for net, corners in laid for i, n in numbers.items() if n == net)
        result = self.search(k, text, share, SEEDS if k in (0, 'free') and self.cells(self.step) <= SMALL else 1, *(['gentle=1'] if laid and self.give else []), f'far={FAR}', aside=aside)
        return result, numbers, lay(self.api, f'{self.d}/result{k}', numbers, 'Route', self.gone), sum(int(w[2]) for w in result if w[0] == 'open')

    def push(self):
        """What is open then goes to KiCad's own router, which pushes neighbours aside by a hair where ours looks for whole ways: it is another chance for the last lines"""
        pushed = []
        if not self.a.inside:
            ours = self.names | self.give
            mine = lambda: [e for e in ratsnest(self.api) if e.net.name in self.names and e.net.name not in self.poured and e.net.name not in self.of_pairs]
            waiting = sorted(mine(), key=lambda e: e.length.value_nm)
            if len(waiting) <= PUSHED:
                progress.at('pushing for the last lines')
                on = [x for x in self.layers if layer_name(x).removesuffix('.Cu') not in self.planes]
                until_then = self.until - self.a.seconds / 8 * bool(self.give)  # what --may-move tears may need another search
                for e in waiting:
                    if (seconds := until_then - self.spent) < 1:
                        break
                    state, t = copper(self.api), time.time()
                    done = pushed_through(self.api, e, on, max([w for n, w in self.widths if n == e.net.name], default=None), min(PUSH, seconds))
                    self.spent += time.time() - t
                    if done:
                        now = copper(self.api)
                        if any(x.net.name not in ours for i, x in state.items() if i not in now or as_it_lies(x) != as_it_lies(now[i])):  # nobody else's copper is touched
                            self.back(to=state)
                        else:
                            pushed.append(e.net.name)
                if pushed:
                    refill(self.api)

    def torn(self, every=False):
        """Open lines that were joined: [(net, edge)]. But for `every` without those of nets with a zone that nobody asked for: a pad that has lost its fill needs a
        via, which is a matter for the person, no reason to throw all away"""
        now, out = collections.Counter(), []
        for e in sorted(ratsnest(self.api), key=lambda e: not any(x.item.value in self.were_apart.get(e.net.name, ()) for x in (e.start, e.end))):  # those that were apart count first
            now[e.net.name] += 1
            if now[e.net.name] > self.was_open[e.net.name] and (every or e.net.name not in self.poured or e.net.name in self.names | self.give):
                out.append((e.net.name, e))
        return out

    def in_the_way(self, known):
        """[(net of what is new, the net that it costs something)], as the board is now"""
        now, out = copper(self.api), []
        for i, x in now.items():  # a loose track gets the net of what touches it
            if i in self.before and x.net.name != self.before[i].net.name:
                out.append((x.net.name, self.before[i].net.name))
        for key, ms in judged(self.board).items():
            if len(ms) > known[key]:
                fresh, old = ({now[i].net.name for i in key[2] if i in now and (i in self.before) == there} for there in (False, True))
                out += [(n, next(iter(old - {n}), n)) for n in fresh]
        for net, e in self.torn():
            if net in self.poured:  # a zone cut in two: by what is new and nearest
                ends = [(p.position.x_nm / MM, p.position.y_nm / MM) for p in (e.start, e.end)]
                near = [(min(math.dist(p, q) for p in along(x) for q in ends), x.net.name) for i, x in now.items() if i not in self.before and x.net.name != net]
                out += [(n, net) for _, n in sorted(near)[:1]]
        return out

    def mend(self):
        """A pad that lost its fill needs no more than a via to where its zone still is: the router did not see it, its grid is coarser than KiCad's filling"""
        mended, was_torn = [], collections.Counter()
        for _ in range(2):
            if not (cut_off := [(n, e) for n, e in self.torn(True) if n in self.poured]):
                break
            was_torn = was_torn or collections.Counter(n for n, _ in cut_off)
            made, _ = self.with_vias(Room(self.api, [p.item for p in self.board.parts()]), self.loose_ends([e for _, e in cut_off], True))
            if not made:
                break
            mended += self.api.create_items(made)
            refill(self.api)
        if mended:
            there = copper(self.api)
            mended = [x for x in mended if x.id.value in there]
            ended_so = was_torn - collections.Counter(n for n, _ in self.torn(True))
            self.told.append(f'{sum(ended_so.values())} pads that lost their fill got a via of their own: {some(f"{n} ({k})" for n, k in ended_so.items())}' if ended_so else 'vias for pads that lost their fill did not help')

    def put_back(self):
        """What was joined and is not any more goes back to where it was, and with it what is new and can't be there then: `cost` says for whom.
        Then what is open is tried once more in the room that this leaves"""
        self.kept, self.cost = set(), {}
        with_twin = lambda nets: nets | {n for p in self.pairs if nets & set(p) for n in p}
        if self.torn() and set(self.before) - set(copper(self.api)):
            known = collections.Counter({key: len(ms) for key, ms in self.errors_before.items()}) | collections.Counter({key: len(ms) for key, ms in judged(self.board).items()})
            lost = collections.Counter(n for n, _ in self.torn())
            up = lambda: {self.before[i].net.name for i in set(self.before) - set(copper(self.api))}  # nets of which something was taken up
            more = with_twin(up() & set(lost))
            while more:
                self.kept |= more
                self.back(self.kept)
                found = [(n, of) for n, of in self.in_the_way(known) if n not in self.kept]
                for n, of in found:
                    self.cost.setdefault(n, of)
                more = with_twin({n for n, _ in found} | {n for n, _ in self.torn()} & up()) - self.kept
            if self.torn() or self.in_the_way(known):
                self.kept = {x.net.name for i, x in copper(self.api).items() if i not in self.before} | up() | self.kept
                self.back()
            elif self.a.may_move and any(self.was_open[e.net.name] for e in ratsnest(self.api) if e.net.name in self.names):
                state, stay = copper(self.api), self.kept - self.names
                lie = {n for n, _ in as_laid(self.api, [x for x in copper(self.api).values() if x.net.name in (self.names | self.give) - stay], self.job()[0][:4000])}
                self.gone, todo = self.loosen(lie), self.names | lie
                self.stuck.clear()
                self.detours.clear()
                result, numbers, *_ = self.once('again', todo, self.entered)
                if self.torn() or self.in_the_way(known):
                    self.back(to=state)
                else:
                    self.heed(result, numbers)
                    still = {e.net.name for e in ratsnest(self.api)}
                    self.cost = {n: of for n, of in self.cost.items() if n in still}
                    self.kept -= {x.net.name for i, x in copper(self.api).items() if i not in self.before}
            self.told.append(f'NO BETTER WAY, so left as they were: {some(sorted(self.kept & (self.names | self.of_pairs | self.give) - {n for n in self.names if self.was_open[n]}))}. The new way left lines open that are joined now: ' +
                        some(f'{n} ({k})' for n, k in sorted(lost.items())))
        if self.give and self.names <= {e.net.name for e in ratsnest(self.api)} and len(ratsnest(self.api)) >= sum(self.was_open.values()):
            self.back()
            self.told.append('NOTHING GAINED, so nothing is moved')

    def spared_joins(self):
        """In other nets the router joins what it takes for cut off from a zone. KiCad's filling is finer: what holds without that goes again"""
        self.joins = collections.defaultdict(list)
        for i, x in copper(self.api).items():
            if i not in self.before and x.net.name not in self.names | self.of_pairs | self.give:
                self.joins[x.net.name].append(x)
        if self.joins:
            with_them = collections.Counter(e.net.name for e in ratsnest(self.api))
            self.api.remove_items([x for items in self.joins.values() for x in items])
            refill(self.api)
            without = collections.Counter(e.net.name for e in ratsnest(self.api))
            self.joins = {n: sorted(in_pieces(items), key=len, reverse=True) for n, items in self.joins.items() if without[n] > with_them[n]}
            if self.joins:
                self.api.create_items([x for pieces in self.joins.values() for piece in pieces for x in piece])
                many = max(map(len, self.joins.values()))
                for k in range(min(TRIED, many) if many > 1 else 0):  # one piece of each net at a time
                    now, out = {alike(x): x for i, x in copper(self.api).items() if i not in self.before}, {n: pieces[k] for n, pieces in self.joins.items() if len(pieces) > k}
                    self.api.remove_items([now[alike(x)] for items in out.values() for x in items if alike(x) in now])
                    refill(self.api)
                    without = collections.Counter(e.net.name for e in ratsnest(self.api))
                    back_ = {n: items for n, items in out.items() if without[n] > with_them[n]}
                    self.api.create_items([x for items in back_.values() for x in items])
                    for n in out.keys() - back_.keys():
                        self.joins[n][k] = []
                refill(self.api)
            self.joins = {n: [x for piece in pieces for x in piece] for n, pieces in self.joins.items()}

    def left_alone(self):
        """The router knows a line that lies a little beside its grid, as `lead_out` leaves it at a pad, only as lying on it. Whom it left alone stays as it was, to the nm"""
        if self.came:
            state = copper(self.api)
            was, now = grid_steps(self.api, self.came, self.head), grid_steps(self.api, state.values(), self.head)
            lies = lambda x: (alike(x), x.diameter if isinstance(x, Via) else x.width)
            instead = {}  # {net: (what the router made of it, as it was)}
            for n, there in was.items():
                one, other = ([x for x in items if x.net.name == n] for items in (state.values(), self.came))
                if there == now.get(n) and set(map(lies, one)) != set(map(lies, other)):
                    instead[n] = one, other

            def put(nets, k):
                """These nets one way or the other"""
                self.api.remove_items([x for x in copper(self.api).values() if x.net.name in nets])
                self.api.create_items([x for n in nets for x in instead[n][k]])
                refill(self.api)
            if instead:
                put(instead, 1)
                of = {i: x.net.name for i, x in copper(self.api).items()}
                # What is new was laid past the line on the grid, and may be too near to the real one
                if near_ := {of[i] for key, ms in judged(self.board).items() if len(ms) > len(self.errors_before.get(key, ())) for i in key[2] if of.get(i) in instead}:
                    put(near_, 0)

    def finish(self):
        """Tracks lead out over the ends of their pads, and what came to lie where it was keeps its id. Then KiCad has the last word"""
        from .exits import lead_out  # it needs this module
        lines, errors = lead_out(self.board, [x for i, x in copper(self.api).items() if i not in self.before], same=self.of_groups)
        self.told += lines
        now = copper(self.api)
        lies = lambda x: (alike(x), x.width)
        anew = {lies(x): x for i, x in now.items() if i not in self.before and not isinstance(x, Via)}
        if as_before := {i: anew[lies(x)] for i, x in self.before.items() if i not in now and not isinstance(x, Via) and lies(x) in anew}:
            self.api.remove_items(list(as_before.values()))
            self.api.create_items([self.before[i] for i in as_before])
        self.after, self.errors_after = copper(self.api), judged(self.board) if as_before or errors is None else errors
        self.api.save()
        self.names |= self.of_pairs

    def tell(self):
        """(the lines to tell, what is to be kept)"""
        same = {i for i, x in self.after.items() if i in self.before and as_it_lies(x) == as_it_lies(self.before[i])}  # what KiCad's router pushed aside keeps its id
        self.new, self.removed = [x for i, x in self.after.items() if i not in same], [x for i, x in self.before.items() if i not in same]
        self.tracks, vias = [x for x in self.new if not isinstance(x, Via)], [x for x in self.new if isinstance(x, Via)]
        self.left = ratsnest(self.api)
        self.still = collections.Counter(e.net.name for e in self.left)
        wanted = sum(1 for e in self.edges if e.net.name in self.names)
        self.lines_left = sum(self.still[n] for n in self.names)
        straight = sum(e.length.value_nm for e in self.edges if e.net.name in self.names) / MM
        lines = [f'{len(self.names)} net{"s" * (len(self.names) > 1)}, ' + (f'{wanted} lines: {max(wanted - self.lines_left, 0)} laid, {self.lines_left} open' if wanted else f'laid again, {self.lines_left} open') +
                 f'. {sum(t.length() for t in self.tracks) / MM:.0f} mm' + (f' (straight {straight:.0f})' if wanted else '') + f', {len(vias)} vias']
        lines += [bundle.told(what, lanes, items, layer_name(on), aside) for what, lanes, items, on, aside in self.bundles]
        lines += [*self.of_open(), *self.told, *self.of_lengths(), *self.of_copper()]
        fresh = [m for key, ms in self.errors_after.items() for m in ms[len(self.errors_before.get(key, ())):]]
        errors = sum(m.severity == RuleSeverity.RS_ERROR for m in fresh)
        lines.append(f'DRC, zones filled anew: {errors} errors and {len(fresh) - errors} warnings that were not there before')
        if fresh:
            lines += ['  ' + x for x in violations(self.board, fresh)[0]]
        if errors:
            lines[0] += f', {errors} ERRORS OF ITS OWN'
            at = [(m.position.x_nm / 1e6, m.position.y_nm / 1e6) for m in fresh if m.severity == RuleSeverity.RS_ERROR]
            begun_so = '' if self.a.pairs or self.a.match or self.a.bundle or self.a.swap or self.a.inside else f' --from {os.path.basename(self.d)}'
            lines.append(f'NOT TO BE APPLIED with these errors: this command again with{begun_so} --keep-off {" ".join(dict.fromkeys(f"{x - AT:.2f},{y - AT:.2f},{x + AT:.2f},{y + AT:.2f}" for x, y in at[:6]))} lays what is there elsewhere' + ', or a smaller --width' * bool(self.widths))
        # What `--apply` needs: the items as KiCad gave them, and what was open and wrong before and after
        edits = editor_commands_pb2.ApplyEdits(as_read=[self.api.as_read(self.removed), self.api.as_read(self.new)]).SerializeToString()
        swapped = dict(part=self.exchange.part.ref, nets=self.exchange.nets_at) if self.exchange else None
        if self.exchange:
            was = {p.number: p.net for p in self.exchange.pads}
            with open(f'{self.d}/swap.csv', 'w') as f:
                f.write('pad,net,was\n' + ''.join(f'{k},{n},{was[k]}\n' for k, n in sorted(self.exchange.nets_at.items(), key=lambda i: natural(i[0]))))
            lines.append(f'The list as a table: {self.d}/swap.csv. Nothing in the schematic is changed: give these pads of {self.exchange.part.ref} these nets there, then `kc sync`. '
                         'Only then does --apply take this plan')
        return lines, dict(edits=edits, swap=swapped, seconds=min(FILLED), names=sorted(self.names), nets={n: (self.was_open[n], self.still[n]) for n in sorted({*self.names, *self.was_open, *self.still})},
                           wrong=[wrong_in(self.errors_before), wrong_in(self.errors_after)], picture=picture(self.c, self.new, self.left, self.names, self.box, f'{self.d}/plan'),
                           errors=errors, open=self.lines_left, searched=self.spent, new=[x.id.value for x in self.new], removed=[x.id.value for x in self.removed],
                           changed=[i for i in self.after if i in self.before and i not in same])

    def of_open(self):
        """Lines about what is open and why, and what was opened in other nets"""
        lines = []
        label = {p.id: str(p) for p in self.pads}
        is_open = [e for e in self.left if e.net.name in self.names and e.net.name not in self.of_pairs]
        if self.within:
            ends_in = lambda e: all(self.within[0] <= p.position.x_nm / MM <= self.within[2] and self.within[1] <= p.position.y_nm / MM <= self.within[3] for p in (e.start, e.end))
            if out := [e for e in is_open if not ends_in(e)]:
                lines.append(f'{len(out)} of the open lines lead out of the area')
            is_open = [e for e in is_open if ends_in(e)]
        for e in is_open[:FEW]:
            lines.append('open: ' + reason(e, self.stuck.get(e.net.name), e.net.name in self.late, self.rivals[e.net.name], label, self.pads, self.after, {x.id.value for x in self.new}, self.cost.get(e.net.name, e.net.name if e.net.name in self.kept else ''), e.net.name in self.poured, self.detours.get(e.net.name)))
        if len(is_open) > FEW:
            lines.append(f'open: {len(is_open) - FEW} more, in {some(sorted({e.net.name for e in is_open[FEW:]}))}')
        if is_open:
            lines += advice.no_via_between(self.parts.values(), self.rules, {e.net.name for e in is_open})
            ends = [(x.position.x_nm / MM, x.position.y_nm / MM) for e in is_open for x in (e.start, e.end)] + [p for e in is_open if e.net.name in self.stuck for p in self.stuck[e.net.name][1]]
            near = {}
            for i in self.loosen({x.net.name for x in self.before.values()} - self.names - self.poured - self.of_pairs - self.give - {''}) & set(self.after):
                line = line_of(self.after[i])
                far = min(distance(p, line[0], line[-1]) for p in ends)
                if far < NEAR:
                    near[self.after[i].net.name] = min(far, near.get(self.after[i].net.name, NEAR))
            if near:
                lines.append(f'within {NEAR} mm of where these begin, end or got stuck lie, neither locked nor of this plan: --may-move {shlex.join(sorted(near, key=near.get)[:15])}')
        if words := steering.said(self.d):
            lines.append(f'STEERED while it searched: {"; ".join(words)}')
        if self.a.keep_off and is_open and (inside_ := [e for e in is_open if any(b[0] <= p.position.x_nm / MM <= b[2] and b[1] <= p.position.y_nm / MM <= b[3] for b in (box_of(x.partition(':')[0]) for x in self.a.keep_off) for p in (e.start, e.end))]):
            lines.append(f'{len(inside_)} of the open lines end in a --keep-off')
        if hurried := {n: self.still[n] for n in self.late & self.names if self.still[n] and n not in self.stuck}:
            lines.append(f'NOT LOOKED FOR to the end, as the time was up: {sum(hurried.values())} open lines in {some(sorted(hurried))}. Give more --seconds than {self.a.seconds}, or fewer nets at once')
        if more := {n: self.still[n] - self.was_open[n] for n in self.still if n not in self.names and self.still[n] > self.was_open[n]}:
            of_place = {p.at: str(p) for p in self.pads}
            at_ = [f'{n}: {of_place.get(at, f"{at[0]:.2f},{at[1]:.2f}")}' for n, at, _ in self.loose_ends([e for n, e in self.torn(True) if n in more], True)]
            lines.append('WORSE, new open lines in: ' + some(f'{n} ({k})' for n, k in sorted(more.items())) + f'. They are {some(at_, 12)}. A via beside each to where the zone still is mends that; `--apply N --anyway` puts the plan on the board as it is')
        if self.joins:
            lines.append('also new, where the tracks cut zones apart: ' + some(f'{n} ({len(items)} tracks and vias)' for n, items in sorted(self.joins.items())) +
                         (f'. What was open of them before is not laid: {some(f"{n} ({self.was_open[n]})" for n in sorted(self.joins) if self.was_open[n])}' if any(self.was_open[n] for n in self.joins) else ''))
        if self.searched[1] >= 3:
            lines.append(f'{self.searched[0]:.0f} s to lay these lines, {self.searched[1]:.0f} s more to see that pads of {some(sorted(self.room_for))} keep room for their vias: --no-keep-room leaves that out')
        if self.freed > 0:
            lines.append(f'laid so that {self.freed} lines of {some(sorted(self.room_for))}, still open, keep room for their vias, which the shortest way would have closed in: lay them next' + (f'. FOR THAT {self.paid} more of the lines asked for stay open' if self.paid > 0 else ''))
        if self.closed > 0:
            lines.append(f'CLOSES IN {self.closed} lines of {some(sorted(self.room_for))}, still open: no way for them was found with these nets laid. Lay them first, or all together')
        return lines

    def of_lengths(self):
        """Lines about the nets of one length and the pairs"""
        lines = []
        if self.groups:
            length = {n.net.name: n.total.value_nm / MM for n in net_lengths(self.api, sorted(self.of_groups))}
        for what, group, mm in self.groups:
            self.off[what] |= dict.fromkeys(group & self.kept - set(self.off[what]), '')
            there = [length[n] for n in group if n not in self.off[what]]
            lines.append(f'{what}: {len(there)} of {len(group)} nets of one length within {mm:g} mm' + (f', {min(there):.2f} to {max(there):.2f} mm' if there else '') + (f' (tries: {", ".join(self.tries[what])})' if self.off[what] else ''))
            lines += [f'  NOT MATCHED: {short(n)}, {length[n]:.2f} mm: {"as it was, no better way" if n in self.kept else why}' for n, why in self.off[what].items()]
        if self.pairs:
            apart_ = [p for p in self.pairs if self.still[p[0]] or self.still[p[1]] or p[0] in self.kept]
            length = {n.net.name: n.total.value_nm / MM for n in net_lengths(self.api, sorted(self.of_pairs))}
            lines.append(f'{len(self.pairs) - len(apart_)} of {len(self.pairs)} differential pairs laid, the most skew first: ' + some([f'{p[0]} {length[p[0]]:.1f} mm, skew {length[p[0]] - length[p[1]]:+.2f}' for p in sorted(self.pairs, key=lambda p: -abs(length[p[0]] - length[p[1]])) if p not in apart_], 8))
            if apart_:
                lines.append(f'NO WAY FOUND for the pairs {some([p[0] for p in apart_])}, though what was in their way was laid elsewhere where it could be. ' +
                             ('Move a part, or let other nets be laid anew with them' if self.a.again else
                              'If older tracks are named below, it may help to lay these nets anew together with the pair (--again); else move a part'))
                # Side by side it can't even leave its pads then
                classes_, tight = self.api.get_netclass_for_nets([self.nets[n] for p in apart_ for n in p]), []
                for one, other in apart_:
                    if (of := classes_.get(one)) and (needs := ((of.diff_pair_track_width or 0) + (of.diff_pair_gap or 0)) / MM):
                        at, pitch = min(((str(p), math.dist(p.at, q.at)) for p in self.pads for q in p.part.pads if p.net == one and q.net == other), key=lambda x: x[1], default=('', math.inf))
                        if pitch < needs - 0.005:
                            tight.append(f'{short(one)} at {at}: {pitch:.2f} mm from pad to pad, {needs:.2f} from track to track')
                if tight:
                    lines.append(f'WIDER than the pitch of the pads it starts from: {some(tight)}. A rule area at the part with a smaller gap or width, or other sizes for the pair, would let it out')
            if apart_:
                lines += ['what was tried with the pairs, step by step:', *(f'  {s.strip()}' for s in self.steps[-FEW:])]
        return lines

    def of_copper(self):
        """Lines about what goes, what had to stay, and what lies where"""
        lines = []
        if self.removed:
            mm, old_vias = sum(x.length() for x in self.removed if not isinstance(x, Via)) / MM, sum(isinstance(x, Via) for x in self.removed)
            lines.append(f'takes up {len(self.removed) - old_vias} tracks, {mm:.0f} mm, and {old_vias} vias that are there, of {some(sorted({x.net.name for x in self.removed}))}')
        if moved := sorted({x.net.name for x in self.removed} & self.give):
            lines.append(f'moved to make room: {some(moved)}')
        for why, cure in STAYS.items():
            if those := {n: at for n, (reason_, at) in sorted(self.held.items()) if reason_ == why}:
                lines.append(f'could not be moved, {why.format(step=self.step)}: {some([n + (f" ({at[0]:.4g},{at[1]:.4g})" if at else "") for n, at in those.items()], 8)}. {cure}')
        by_layer = collections.Counter()
        for t in self.tracks:
            by_layer[layer_name(t.layer).removesuffix('.Cu')] += t.length() / MM
        if self.tracks:
            lines.append('by layer: ' + ', '.join(f'{x}.Cu {by_layer[x]:.0f} mm' for x in self.costs if by_layer[x]))
        asked_, thin = dict(self.widths), collections.defaultdict(list)
        for t in self.tracks:
            if t.width / MM < asked_.get(t.net.name, 0) - 0.0005:
                thin[t.net.name].append(t)
        if thin:
            lines.append('NARROWER than --width, near pads that such a track does not reach: ' + some(
                [f'{n} {"/".join(f"{w:g}" for w in sorted({t.width / MM for t in ts}))} mm for {sum(t.length() for t in ts) / MM:.1f} of {sum(t.length() for t in self.tracks if t.net.name == n) / MM:.1f} mm'
                 for n, ts in sorted(thin.items())], 8))
        if self.of_power:
            lines.append(f'no tracks on {", ".join(f"{x}.Cu ({why})" for x, why in self.of_power.items())}: ' + (f'LEFT ALONE, THOUGH {self.lines_left} LINE{"S STAY" if self.lines_left > 1 else " STAYS"} OPEN. ' if self.lines_left else '') +
                         f'--cost {next(reversed(self.of_power))}.Cu=3 opens one to tracks, which cut it; --planes none opens all')
        if self.dear:
            lines.append('tracks avoid ' + ', '.join(f'{x}.Cu ({why})' for x, why in self.dear.items()) + f': {sum(by_layer[x] for x in self.dear):.0f} mm went there all the same')
        lines += advice.cuts(self.supplies | self.whole_planes, self.tracks, self.costly, SPARED) + current.too_thin(self.loaded, self.tracks, self.poured)
        if self.loaded and self.new:
            self.api.save_as(f'{self.d}/after.kicad_pcb')
            lines.append(f'whether what carries current still holds: kp power -p {shlex.quote(self.a.power.removesuffix(".power.toml"))}.kicad_pro --board {self.d}/after.kicad_pcb')
        forbidden = collections.defaultdict(list)
        for what in 'tracks', 'vias':
            for n in sorted(self.names):
                if on := [layer_name(x) for x in self.layers if getattr(self.rules.size(self.rules.group[n], x), f'no_{what}')]:
                    forbidden[f'no {what}' + (f' on {", ".join(on)}' if what == 'tracks' else '')].append(n)
        lines += [f'a rule allows {what} in: {some(nets, 8)}' for what, nets in forbidden.items()]
        if self.rules.unheeded:
            lines.append(f'rules that the router does not go by, only the rule check does: {some(sorted(set(self.rules.unheeded)))}')
        return lines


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
        return text + f'left open, as the way found is a detour: {detour}. Make room'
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
