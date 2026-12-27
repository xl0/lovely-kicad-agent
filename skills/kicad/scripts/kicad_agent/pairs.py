"""Differential pairs and the rest of a board, laid so that both find room. KiCad lays the pairs (RouteDiffPair), the batch router all
other nets around them. A pair does not know what others will need, so there is a way back: then the pairs may be crossed where nothing
else helps; those are taken up and laid again around what the others needed, and what then keeps a pair from its way is laid again in
turn. A few rounds at most, and the best of them stays.

Also nets of equal length: KiCad draws out the short ones (MatchLengths)."""
import collections
import contextlib
import math
import re
import shlex
import time

from kipy.board_types import Zone
from kipy.errors import ApiError
from kipy.geometry import Vector2
from kipy.proto.board import board_routing_pb2 as pb, board_rules_pb2, board_types_pb2 as bt

from .boardio import MM, lay, ratsnest, refill

ROUNDS = 4  # ways back, at most
LONG = 20  # seconds for one of them
SHORT = 2  # seconds for a connection of a pair past the zones: who finds none goes on without heed to them
DISTANCES = {getattr(board_rules_pb2, f'DRCET_{x}') for x in ('CLEARANCE', 'SHORTING_ITEMS', 'TRACKS_CROSSING', 'HOLE_CLEARANCE', 'DRILLED_HOLES_TOO_CLOSE',
                                                              'EDGE_CLEARANCE', 'SOLDERMASK_BRIDGE', 'COPPER_SLIVER') if hasattr(board_rules_pb2, f'DRCET_{x}')}

CUSTOMS = ('P', 'M'), ('(?:(?<=_)|(?<=CAN))H', 'L'), ('POS', 'NEG'), ('p', 'n'), ('p', 'm')  # how others than KiCad end the names of a pair


def like_pairs(pads):
    """[(net, other, commands that rename them)] of nets that are pairs by another custom than KiCad's, which takes only P and N, or + and -, at the end (and
    digits after them), and that have pads side by side on some part. pads: [(net, part, (x, y))], all of the board"""
    parts, every, out = collections.defaultdict(list), {net for net, *_ in pads}, []
    for net, part, at in pads:
        parts[part].append((net, at))
    called = lambda net: net if sum(n.split('/')[-1] == net.split('/')[-1] for n in every) > 1 else net.split('/')[-1]

    def side_by_side(a, b):
        for all_ in parts.values():
            theirs = [at for net, at in all_ if net == b]
            for at in (at for net, at in all_ if net == a and theirs):
                if min(math.dist(at, x) for x in theirs) <= 1.5 * min(d for _, x in all_ if (d := math.dist(at, x))):
                    return True
    for a in sorted(every):
        for positive, negative in CUSTOMS:
            if m := re.fullmatch(rf'(.*){positive}([\d_]*)', a):
                b, new = m[1] + negative + m[2], (m[1] + 'P' + m[2], m[1] + 'N' + m[2])
                if b in every and not (set(new) - {a}) & every and side_by_side(a, b):
                    out.append((a, b, ' && '.join(f'kc rename {shlex.quote(called(x))} {shlex.quote(y.split("/")[-1])}' for x, y in zip((a, b), new) if x != y)))
    return out


def copper(board):
    return {x.id.value: x for x in (*board.get_tracks(), *board.get_vias())}


def of_nets(board, nets):
    return {i for i, x in copper(board).items() if x.net.name in nets}


def take_up(board, ids):
    if items := [x for i, x in copper(board).items() if i in ids]:
        board.remove_items(items)


def lay_pair(board, names, ignore_zones=False, seconds=None):
    """Joins the pads of a pair (P, N), the nearest first. By default no zone is cut apart. Returns what went wrong, a line each, and the ids
    that were in the way. Where one net is joined there already (parts with several pads of a net have that) the other is left open, for a
    single track: `route` lays that"""
    pads = [p for p in board.get_pads() if p.net.name == names[0]]
    group = {p.id.value: i for i, p in enumerate(pads)}
    wrong, blocking = [], set()
    for a, b in sorted(((a, b) for i, a in enumerate(pads) for b in pads[:i]), key=lambda e: (e[0].position - e[1].position).length()):
        old, new = group[a.id.value], group[b.id.value]
        if old == new:
            continue
        command = pb.RouteDiffPair(ignore_zones=ignore_zones)
        command.header.document.CopyFrom(board.document)
        command.start.item.CopyFrom(a.id)
        command.end.item.CopyFrom(b.id)
        if seconds:
            command.max_seconds = seconds
        try:
            answer = board.client.send(command, pb.RouteDiffPairResponse)
        except ApiError as e:
            wrong.append(str(e))
            continue
        if answer.status in (pb.RTS_OK, pb.RTS_ALREADY_CONNECTED):
            group = {k: new if g == old else g for k, g in group.items()}
        else:
            if answer.status != pb.RTS_BLOCKED or answer.obstacles:
                wrong.append(f'{pb.RouteStatus.Name(answer.status)[4:].lower()}: {answer.message}')
            blocking |= {i.value for i in answer.obstacles}
    return list(dict.fromkeys(wrong)), blocking


def net_lengths(board, nets):
    command = pb.GetNetLengths(board=board.document)
    for n in nets:
        command.nets.add(name=n)
    return list(board.client.send(command, pb.NetLengthsResponse).lengths)


@contextlib.contextmanager
def kept_bare(board, bare):
    """RouteDiffPair does not know that solder bridges what is laid bare: for that long the places `bare` [(layer, outline in mm)] are kept out.
    Fills the zones after it"""
    areas = []
    for layer, outline in bare:
        z = bt.Zone(type=bt.ZT_RULE_AREA, layers=[layer], name='kept bare')
        z.rule_area_settings.keepout_tracks = z.rule_area_settings.keepout_vias = True
        line = z.outline.polygons.add().outline
        for x, y in outline:
            line.nodes.add().point.CopyFrom(Vector2.from_xy(round(x * MM), round(y * MM)).proto)
        line.closed = True
        areas.append(Zone(z))
    kept_out = board.create_items(areas) if areas else []
    try:
        yield
    finally:
        if kept_out:
            board.remove_items(kept_out)
        refill(board)


def lay_all(board, pairs, route, judged, bare=(), tell=print, rounds=ROUNDS, seconds=math.inf):
    """Lays the pairs [(P, N)] and then all that `route` lays.

    route(gone, laid, k, soft): runs the router for all nets but the pairs, with these as in boardio.snapshot; returns the path of its
    result and {number: net}. judged(): KiCad's markers by what they are about. bare: see `kept_bare`. seconds: for the
    rounds; none begins after that. Returns the pairs that are not whole, the number of open lines, and the last result of the router on the board."""
    of = {n: p for p in pairs for n in p}
    was, before, lines, best, result = set(copper(board)), judged(), {}, None, None

    def state():
        """The nets that are open, and the pairs that are not whole. Best is what has fewest open lines and new errors"""
        nonlocal best
        left = collections.Counter(e.net.name for e in ratsnest(board))
        broken = sorted({of[n] for n in left if n in of})
        errors = sum(max(0, len(ms) - len(before.get(key, ()))) for key, ms in judged().items() if key[0] in DISTANCES)
        score = errors + sum(left.values()), len(broken)
        if best is None or score < best[0]:
            best = score, [x for i, x in copper(board).items() if i not in was], broken, sum(left.values()), result
        return left, broken, score

    def others(k, soft=()):
        """The router's turn, for all but the pairs; what it laid before may move. The pairs in `soft` may be crossed where nothing else
        helps: they are taken up then, and returned with the nets that needed it"""
        nonlocal result
        now = copper(board)
        gone = {i for i in set(now) - was if now[i].net.name not in of}
        laid = [(n, corners) for n, all_of in lines.items() for corners in all_of]
        result, numbers = route(gone, laid, k, soft)
        found, crossed = collections.defaultdict(list), {}
        for w in map(str.split, open(result)):
            if w[0] == 'laid':
                found[numbers[int(w[1])]].append(' '.join(w[2:]))
            elif w[0] == 'crossed':
                crossed[soft[int(w[1]) - 1]] = w[4:]
        lines.clear()
        lines.update(found)
        take_up(board, of_nets(board, {n for p in crossed for n in p}) - was)
        lay(board, result, numbers, gone=gone)
        return crossed

    first, hopeless = set(), set()  # nets that go before the pairs; pairs that find no way though nothing could be moved for them

    def settle(queue):
        """Lays these pairs, now without heed to the zones: the router joins the pieces. What is in the way of one gives way: other pairs come after it, the nets are
        the router's again"""
        queue, turns = list(queue), collections.Counter()
        with kept_bare(board, bare):
            for pair in queue:  # grows
                turns[pair] += 1
                wrong, blocking = lay_pair(board, pair, True)
                if wrong and turns[pair] < 3:
                    now = copper(board)
                    nets = {now[i].net.name for i in blocking - was if i in now} - set(pair)
                    give = [p for p in pairs if set(p) & nets]
                    nets |= {n for p in give for n in p}
                    if not nets:
                        hopeless.add(pair)
                        fixed = sorted({now[i].net.name for i in blocking & was if i in now})
                        tell(f'  {pair[0]}: {"; ".join(wrong)}. ' + (f'In the way, and not to be moved: tracks of {", ".join(fixed)}' if fixed else 'No tracks are in the way'))
                        continue
                    queue += give
                    take_up(board, of_nets(board, nets) - was)
                    first.difference_update(nets)
                    wrong, _ = lay_pair(board, pair, True)
                    tell(f'  {pair[0]}: {", ".join(sorted(nets))} gave way, ' + ('; '.join(wrong) or 'laid'))

    # By name: neighbours there are mostly neighbours on the board. First with the zones, which keeps pairs from walling pads in
    with kept_bare(board, bare):
        refused = [pair for pair in sorted(pairs) if lay_pair(board, pair, seconds=SHORT)[0]]
    if refused:
        settle(refused)
    others(0)
    left, broken, score = state()
    until = time.time() + seconds
    idle = 0
    tell(f'pairs first: {len(broken)} pairs not whole, {sum(left.values())} lines open on the whole board')
    for k in range(1, rounds + 1):
        if not any(score) or time.time() > until:
            break
        began = time.time()
        crossed = others(f'{k}soft', sorted(pairs))
        for pair, nets in crossed.items():
            tell(f'round {k}: {pair[0]} is in the way of {", ".join(nets)}')
            first.update(nets)
        # Those stay as they are now, these pairs go around them, and all the rest around both
        again = sorted({*crossed, *broken} - hopeless)
        if not again:  # no pair is in anyone's way, and for the broken ones nothing can be moved
            break
        so_far, now = best[0], copper(board)
        take_up(board, {i for i, x in now.items() if x.net.name not in first and (x.net.name not in of or of[x.net.name] in again)} - was)
        settle(again)
        others(k)
        left, broken, score = state()
        tell(f'  {len(broken)} pairs not whole, {sum(left.values())} lines open on the whole board')
        # The last lines are often found only in the second or third round; where a round takes long, one without a gain is enough
        idle = idle + 1 if score >= so_far else 0
        if idle == 2 or idle and time.time() - began > LONG:
            break
    best_score, items, broken, still, result = best
    if score > best_score:  # a round before was better
        take_up(board, set(copper(board)) - was)
        board.create_items(items)
        refill(board)
    return broken, still, result


def match(board, nets, tolerance, seconds):
    """Brings nets to one length, within the tolerance in mm: the answer, with a status and what is in the way for each net"""
    command = pb.MatchLengths()
    command.header.document.CopyFrom(board.document)
    for n in nets:
        command.paths.add().nets.add(name=n)
    command.tolerance.value_nm, command.max_seconds = round(tolerance * MM), seconds
    return board.client.send(command, pb.MatchLengthsResponse)
