"""`kc route --apply N`: puts a plan on the open board, all of it as one undo step or nothing.

The person may have gone on since the plan was made. If KiCad's revision of the board and the custom rules are still the plan's, it goes
there at once. Else it is tried on a fresh copy, with the zones filled and the rules checked, and goes on the board only if it fits there as
well as it did, and the board has not changed again meanwhile (`unchanged_since`). What the plan takes up must be as it was read then
(`as_read`)."""
import collections
import contextlib
import json
import os
import shutil
import tempfile
import time
import uuid

from kipy.board_types import Via
from kipy.errors import ConnectionError
from kipy.geometry import Angle, Vector2
from kipy.proto.board import board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2 as ec
from kipy.proto.common.types.base_types_pb2 import KIID

from . import progress
from .boardio import ratsnest, refill
from .children import end_with_us
from .facts import names as some, violations
from .route import LONG, copied, copper, judged, kept, opened, picture, rules_of, standstill, wrong_in
from .session import Busy, Problem
from .teardrops import settled, shown

TRIES = 3  # so often the person may change the board while we look whether the plan fits
FEW, MOST = 6, 12  # nets and items told in full; reasons


def apply(s, number, anyway=False):
    """Puts plan `number` on the board of Session `s` and tells about it. Returns whether all is as the plan said. anyway: also if it leaves
    lines open that are joined now"""
    there = kept(s.project)
    if not number.isdigit() or int(number) not in there:
        raise Problem(f'no plan {number}; there are: {some(map(str, sorted(there))) or "none"}')
    s.pcb.writable()
    d, api = there[int(number)], s.pcb.api
    with open(f'{d}/plan.json') as f:
        plan = json.load(f)
    if 'rules' not in plan:
        raise Problem(f'plan {number} is from an older kc: make it anew')
    with open(f'{d}/edits.pb', 'rb') as f:
        old, new = ec.ApplyEdits.FromString(f.read()).as_read
    if swap := plan.get('swap'):
        now = {p.number: p.net for p in s.pcb.part(swap['part']).pads}
        if other := [f'{k} has {now.get(k) or "no net"}, not {n}' for k, n in swap['nets'].items() if now.get(k) != n]:
            raise Problem(f'nothing done: {len(other)} pads of {swap["part"]} have not the nets yet that plan {number} gives them: {some(other, FEW)}. Change them in the '
                          f'schematic by {d}/swap.csv, then `kc sync`, then this again')
    if not plan['new'] and not plan['removed']:
        raise Problem(f'plan {number} has laid nothing')
    if (worse := [f'{n} ({still - was})' for n, (was, still) in plan['nets'].items() if still > was]) and not anyway:
        raise Problem(f'nothing done: plan {number} leaves lines open that are joined now: {some(worse)}. If the person wants it all the same: --anyway')
    if not set(plan['new']).difference(plan.get('changed', ())).isdisjoint(copper(api)):
        raise Problem(f'plan {number} is on the board already, or a part of it')
    if plan.get('teardrops') and not settled(api, plan)[0]:
        raise Problem(f'nothing done: none of the vias and pads of plan {number} is as it was, or it is on the board already')
    message = f'{plan.get("verb", "Route")} {plan["names"][0] if len(plan["names"]) == 1 else str(len(plan["names"])) + " nets"} (plan {number})'
    step, seconds, base = KIID(value=str(uuid.uuid4())), plan['seconds'], counted(plan['wrong'][0])

    with progress.told('route --apply', 'looking whether the plan still fits'), end_with_us():
        revision = api.revision() if rules_of(s.project) == plan['rules'] else ''
        for _ in range(TRIES):
            if revision != plan['revision']:
                with copy_of(s, d) as (c, revision):
                    why, seconds, base = tried(c.pcb, plan, old, new)
                if why:
                    raise Problem(f'nothing done: the board has changed, and plan {number} does not fit it any more\n  ' + '\n  '.join(why[:MOST] + [f'{len(why) - MOST} more'] * (len(why) > MOST)) +
                                  f'\nMake the plan anew: {plan["command"]}')
            if standstill(seconds) > LONG:
                print(f'(KiCad will stand still for some {standstill(seconds):.0f} s)', flush=True)
            t = time.time()
            progress.at('laying the plan on the open board')
            with s.steps.under_way(s.pcb, step.value, message):
                answer = sent(api, plan, old, new, message, step, revision)
                if answer.changed:
                    s.steps.add(s.pcb, step.value, message)
            seconds = time.time() - t
            if answer.status != ec.AES_DOCUMENT_CHANGED:
                break
            revision = ''
        else:
            raise Problem(f'nothing done: the board was changed again each of the {TRIES} times that the plan was checked against it. If the person is '
                          'at work there, ask them to pause for a moment, or try later')
        if why := refusal(answer):
            raise Problem(f'nothing done: {why}')
        changed = plan.get('changed')
        print(f'plan {number} is on the board, in {seconds:.1f} s: ' + (by_kind(plan) if plan.get('teardrops') else (f'{len(changed)} tracks and vias changed, ' if changed else '') +
              f'{len(plan["new"]) - len(changed or ())} tracks and vias new, {len(plan["removed"]) - len(changed or ())} taken up') +
              ('' if s.headless else f'. One undo step, {message!r}: `kc undo` takes it back'), flush=True)  # now: the check may fail
        if answer.zones_stale:
            print('THE ZONES ARE STILL FILLED AS BEFORE: the person has cancelled that, or it failed. `kc refill` does it; what follows is with them filled')
        with copy_of(s, d) as (c, _):
            told, good = looked_at(c, plan, base, f'{d}/applied')
        print('\n'.join(told))
        return good


@contextlib.contextmanager
def copy_of(s, d):
    """(a Session with a copy of the board as it is now, zones filled, in a KiCad without a window; KiCad's revision of it). Each time a new
    one: KiCad would not write the settings and rules over those of an earlier copy"""
    d = tempfile.mkdtemp(dir=d)
    try:
        path = f'{d}/{os.path.basename(s.project)}'
        revision = copied(s, path)
        with opened(path, d) as c:
            refill(c.pcb.api)
            yield c, revision
    finally:
        shutil.rmtree(d)


def by_kind(plan):
    """What a plan of teardrops has changed, and whom it left out"""
    left = plan['left_out']
    done = collections.Counter('vias' if x['name'].startswith('via ') else 'pads' for x in plan['teardrops'].values())
    done.subtract('vias' if name.startswith('via ') else 'pads' for names in left.values() for name in names)
    return ' and '.join(f'{n:,} {kind}' for kind, n in sorted(done.items(), reverse=True) if n) + ' changed' + ''.join(f'; left out, {why}: {some(names, FEW)}' for why, names in left.items())


def sent(api, plan, old, new, message, step, revision=''):
    """The answer to the plan as one ApplyEdits"""
    if plan.get('teardrops'):
        items, plan['left_out'] = settled(api, plan)
        edits, read = [api.update_command(items)], [api.as_read(items)]
        return once(lambda: api.apply_edits(edits, message, read, refill_zones=True, id=step, unchanged_since=revision))
    changed = set(plan.get('changed', ()))  # tracks that keep their ids: of both `removed` and `new`
    remove, create, update = api.remove_command([KIID(value=i) for i in plan['removed'] if i not in changed]), api.create_command([]), api.update_command([])
    for item, i in zip(new.items, plan['new']):
        (update if i in changed else create).items.append(item)
    read = ec.ItemsAsRead(items=as_there(api, old.items))
    read.header.document.CopyFrom(api.document)
    edits = [e for e, there in ((remove, len(plan['removed']) > len(changed)), (update, changed), (create, create.items)) if there]
    if moves := (plan.get('swap') or {}).get('moves'):  # parts in series, before the tracks that lead to them
        there = api.get_items_by_id([KIID(value=i) for i in moves])
        for f in there:
            _, x, y, angle = moves[f.id.value]
            f.position, f.orientation = Vector2.from_xy(round(x * 1e6), round(y * 1e6)), Angle.from_degrees(angle)
        edits.insert(0, api.update_command(there))

    return once(lambda: api.apply_edits(edits, message, [read] if old.items else [], refill_zones=True, id=step, unchanged_since=revision))


def once(send):
    """What KiCad answers to an edit. If the connection is lost it is asked again: it knows the edit by its id"""
    with contextlib.suppress(ConnectionError):
        return send()
    try:  # KiCad knows the id: what it has done it doesn't do again, but tells
        return send()
    except (ConnectionError, Busy) as e:
        raise Problem(f'{e}. Whether the plan is on the board is not known: look (`kc status`) before anything else') from None


def what_it_is(via):
    """What makes a via the same one: not how its message is filled"""
    stack = via.pad_stack
    return (via.position.x_nm, via.position.y_nm, via.net.name, via.type, via.locked, stack.type, stack.unconnected_layer_removal, stack.drill.start_layer, stack.drill.end_layer,
            stack.drill.diameter.x_nm, *((x.layer, x.size.x_nm) for x in stack.copper_layers))


def as_there(api, items):
    """The items as they were read from the copy, but each via that is still the same as KiCad has it on this board. One made through the API lacks
    what a board file does not hold either (`drill.shape`, `custom_anchor_shape`), and has it once KiCad has read it from a file: from a copy, say"""
    now, out = {v.id.value: v for v in api.get_vias()}, []
    for item in items:
        via = bt.Via()
        there = now.get(via.id.value) if item.Unpack(via) else None
        out.append(there._as_read if there and what_it_is(there.proto) == what_it_is(via) else item)
    return out


def refusal(answer):
    """Why KiCad did not do it, in words; '' if it did"""
    if answer.status in (ec.AES_OK, ec.AES_ALREADY_APPLIED):
        return ''
    if answer.changed_items:
        return 'of what the plan takes up, ' + some([f'{c.description} was deleted' if c.deleted else f'{c.description} is another now (' + '; '.join(
            f'{f.field}: {f.as_read or "nothing"} -> {f.now or "nothing"}' for f in c.fields) + ')' for c in answer.changed_items], FEW)
    if answer.unknown_nets:
        return f'the board has no more: {some(answer.unknown_nets)}: renamed or deleted'
    return answer.message


def counted(wrong):
    return collections.Counter({(kind, tuple(items)): n for kind, items, n in wrong})


def tried(board, plan, old, new):
    """Puts the plan on a copy of the board as it is now. Returns (why it does not fit, [] if it does; the seconds it took KiCad; what was
    wrong on the board before, as `counted`)"""
    api, why = board.api, []
    now, base = collections.Counter(e.net.name for e in ratsnest(api)), counted(wrong_in(judged(board)))
    grouped = {i.value for g in api.get_groups() for i in g.proto.items}
    if n := len(grouped.intersection(plan['removed'])):
        why.append(f'{n} tracks or vias that it takes up are in a group now')
    for n in plan['names'] if not plan.get('teardrops') else ():
        if now[n] < plan['nets'][n][0]:
            why.append(f'{n}: {now[n]} lines are open there, no longer {plan["nets"][n][0]}: laid meanwhile, or pads are gone')
    theirs, t = copper(api), time.time()
    if refused := refusal(sent(api, plan, old, new, 'try', KIID(value=str(uuid.uuid4())))):
        return [*why, refused], 0, base
    seconds = time.time() - t
    # A loose track gets the net of what comes to touch it: the rule check has nothing to say about that
    for i, x in copper(api).items():
        if i in theirs and x.net.name != theirs[i].net.name:
            p = x.position if isinstance(x, Via) else x.start
            why.append(f'a {"via" if isinstance(x, Via) else "track"} of {theirs[i].net.name or "no net"} at {p.x / 1e6:.2f},{p.y / 1e6:.2f} is in the way: it would become {x.net.name}')
    left = collections.defaultdict(list)
    for e in ratsnest(api):
        left[e.net.name].append(e)
    label = {p.id: str(p) for part in board.parts() for p in part.pads}
    for n, edges in left.items():
        was, planned = plan['nets'].get(n, (0, 0))
        if len(edges) > planned + max(0, now[n] - was):
            why.append(f'{n}: would be open from {some([ends(e, label) for e in edges], FEW)}')
    return why + wrongs(board, judged(board), counted(plan['wrong'][1]) | base)[0], seconds, base


def ends(edge, label):
    return ' to '.join(label.get(e.item.value) or f'{e.position.x_nm / 1e6:.2f},{e.position.y_nm / 1e6:.2f}' for e in (edge.start, edge.end))


def wrongs(board, markers, known):
    """(lines about those `markers`, as of `judged`, that are not `known`, the number of errors in them)"""
    more, fresh = counted(wrong_in(markers)) - known, []
    for (kind, _, items, *_), ms in markers.items():
        fresh += ms[:max(0, more[kind, items])]
        more[kind, items] -= len(ms)
    return violations(board, fresh, True) if fresh else ([], 0)


def looked_at(c, plan, base, out):
    """(lines about the board with the plan on it, whether that is as the plan said). `c`: a Session with a copy of it"""
    board, left = c.pcb, ratsnest(c.pcb.api)
    label = {p.id: str(p) for part in board.parts() for p in part.pads}
    still = [e for e in left if e.net.name in plan['names']] if not plan.get('teardrops') else []  # these join nothing, and `tried` has looked whether they tear a fill
    lines = [] if plan.get('teardrops') else [f'open: {e.net.name} from {ends(e, label)}' for e in still[:FEW]] + [f'open: {len(still) - FEW} more'] * (len(still) > FEW) or ['nothing open in these nets']
    markers = judged(board)
    fresh, errors = wrongs(board, markers, base)
    lines += [f'DRC of a copy of the board as it is now, zones filled: {errors} errors that were not there before', *('  ' + x for x in fresh)]
    if good := not wrongs(board, markers, counted(plan['wrong'][1]) | base)[0] and len(still) <= plan['open']:
        lines.append('as the plan said')
    else:
        lines.append('NOT AS THE PLAN SAID: something came in between. Look at it, or `kc undo`')
    words = shown(c, plan, out) if plan.get('teardrops') else picture(c, [x for i, x in copper(board.api).items() if i in set(plan['new'])], left, plan['names'], None, out)
    return [*lines, f'{out}.png\n  {words}'], good
