"""`kc place --apply N --steps`: a plan goes on the open board group by group, a chip with what belongs to it, each an undo step of its own, with a pause
between, for a person who watches. It stops as soon as they take something in hand, change or undo something: what was done stays, and can be gone on from."""
import collections
import math
import time

from kipy.board_types import Via
from kipy.proto.common.types.base_types_pb2 import KIID

from .board import crossing, from_segment, reach
from .placeio import MM, Part, hull
from .schematic import natural
from .session import Busy, Problem, others

MOST = 25  # groups; of more, those whose chips are alike go together
NEAR = 0.3  # mm between a pad and a track that is in its way


class Stopped(Exception):
    """The person took over, in words"""


class Watch:
    """Whether the person has done or begun something on the board since it was made"""

    def __init__(self, document):
        self.document = document
        self.mark = '' if document.session.headless else document.api.get_changes_since().now

    def look(self):
        if self.document.session.headless:
            return
        begun = [self.document.api.get_view().busy_with]
        if begun[0] and 'ends by itself' not in begun[0]:
            time.sleep(0.3)  # not the moment between a click and its release
            begun.append(self.document.api.get_view().busy_with)
        answer = self.document.api.get_changes_since(self.mark)
        self.mark = answer.now
        if not answer.complete:
            raise Stopped('the board was opened again, or more has happened than KiCad keeps')
        if done := [x for x in others(self.document, answer.changes) if 'is no undo step' not in x]:
            raise Stopped('; '.join(done))
        if len(begun) > 1 and all(begun):
            raise Stopped(begun[1])

    def wait(self, seconds):
        end = time.time() + seconds
        while True:
            self.look()
            if (left := end - time.time()) <= 0:
                return
            time.sleep(min(left, 0.15))


def pose(p, at, points):
    """Points of a part's frame on the board, with the part at (x, y, angle)"""
    c, s = math.cos(math.radians(at[2])), math.sin(math.radians(at[2]))
    return [(at[0] + x * c + y * s, at[1] - x * s + y * c) for x, y in points]


def name_of(head, refs, every):
    """'U7 and its 9 parts', 'the 9 parts of U7', 'the 16 parts of 8 chips like U1'. head: the references of its chips"""
    own, rest = [r for r in head if r in refs], len(set(refs) - set(head))
    parts = f'{rest} part{"s" * (rest != 1)}'
    if not head:
        return refs[0] if len(refs) == 1 else f'{len(refs)} parts' + ' that belong to no chip' * (every > 1)
    if len(head) > 1:
        return f'{len(own)} chips like {head[0]}' + f' and their {parts}' * bool(rest) if own else f'the {parts} of {len(head)} chips like {head[0]}'
    return f'{head[0]}' + f' and its {parts}' * bool(rest) if own else f'{refs[0]} at {head[0]}' if rest == 1 else f'the {parts} of {head[0]}'


def groups(board, made):
    """The steps of a plan, in the order to take them: [{name, chips: [footprint], parts, labels, removed}]. One after the other as they lie, but first those
    whose new places are free: so they seldom pass through each other. What is taken up goes with the first that has to have it gone"""
    every = {p.item.id.value: p.item for p in board.parts()}
    by_ref = {f.reference_field.text.value: f for f in every.values()}
    parts = {x['id']: Part(every[x['id']]) for x in made['parts']}
    of = collections.defaultdict(list)
    for x in made['parts']:
        of[x.get('group', '')].append(x)
    for head in [h for h, xs in of.items() if h and len(xs) == 1 and xs[0]['ref'] == h and len(parts[xs[0]['id']].pads) <= 4]:  # small, and alone
        of[''] += of.pop(head)
    heads = {(h,): xs for h, xs in of.items() if h and h in by_ref}
    alone = [x for h, xs in of.items() if not h or h not in by_ref for x in xs]
    if len(heads) > MOST:
        alike = collections.defaultdict(list)
        for (h,), xs in heads.items():
            alike[by_ref[h].definition.id.name, by_ref[h].value_field.text.value].append(h)
        heads = {tuple(sorted(hs, key=natural)): [x for h in hs for x in of[h]] for hs in alike.values()}
    if alone:
        heads[()] = alone
    out = []
    for head, xs in heads.items():
        xs.sort(key=lambda x: natural(x['ref']))
        out.append(dict(name=name_of(head, [x['ref'] for x in xs], len(heads)), chips=[by_ref[h] for h in head], parts=xs, labels=[], removed=[]))
    if len(out) < 2:
        return [{**x, 'labels': made.get('labels', []), 'removed': made['removed']} for x in out]

    room = lambda x, at: hull(pose(parts[x['id']], at, max(parts[x['id']].yards.get(x['side'], []), key=len, default=None) or parts[x['id']].body or [(0, 0)]))
    old, new = ([[(x['side'], room(x, x[k])) for x in g['parts']] for g in out] for k in ('was', 'to'))
    box = lambda q: [f(p[k] for p in q) for f in (min, max) for k in (0, 1)]
    apart = lambda p, q: p[0] > q[2] or p[1] > q[3] or q[0] > p[2] or q[1] > p[3]
    meet = lambda ps, qs: any(s == t and not apart(box(p), box(q)) and crossing(p, q) for s, p in ps for t, q in qs)
    blocked = {i: {j for j in range(len(out)) if j != i and meet(new[i], old[j])} for i in range(len(out))}  # by those that lie there still
    middle = [tuple(sum(x['to'][k] for x in g['parts']) / len(g['parts']) for k in (0, 1)) for g in out]
    left, order = set(range(len(out))), []
    while left:
        free = [i for i in left if not blocked[i] & left] or left
        i = min(free, key=lambda i: (math.dist(middle[i], middle[order[-1]]) if order else -len(out[i]['parts']), i))
        order.append(i)
        left.remove(i)
    out = [out[i] for i in order]

    # Tracks and vias: with the group they led to, or with an earlier one that comes to lie on them
    pads = []
    for n, g in enumerate(out):
        for x in g['parts']:
            p = parts[x['id']]
            for q in p.pads:
                at = [(q.position.x / MM, q.position.y / MM)]
                pads.append((n, q.net.name if q.net else '', reach(q), pose(p, x['was'], at)[0], pose(p, x['to'], at)[0]))
    for item in board.api.get_items_by_id([KIID(value=i) for i in made['removed']]):
        ends = [(p.x / MM, p.y / MM) for p in ((item.position,) * 2 if isinstance(item, Via) else (item.start, item.end))]
        wide = (item.diameter if isinstance(item, Via) else item.width) / MM / 2
        own = min((x for x in pads if x[1] == item.net.name), key=lambda x: from_segment(x[3], *ends), default=(0,))[0]
        out[min([own, *(n for n, net, r, _, to in pads if n < own and net != item.net.name and from_segment(to, *ends) < r + wide + NEAR)])]['removed'].append(item.id.value)
    for x in made.get('labels', []):
        if x['id'] in every:
            at = every[x['id']].position
            min(out, key=lambda g: min(math.dist((at.x / MM, at.y / MM), y['to'][:2]) for y in g['parts']))['labels'].append(x)
    return out


def follow(board, group):
    """Brings where a group will be into view: its chips, or its parts where they are, with their new places round them"""
    items = group['chips'] or board.api.get_items_by_id([KIID(value=x['id']) for x in group['parts']])
    xs, ys = ([f.position.x / MM for f in items], [f.position.y / MM for f in items])
    far = max(max(min(xs) - x['to'][0], x['to'][0] - max(xs), min(ys) - x['to'][1], x['to'][1] - max(ys), 0) for x in group['parts'])
    board.api.focus_on_items(items, round((far + 3) * MM))


def walk(board, steps, take, pause, watch, view):
    """Takes the steps, `take(step)` each. Returns (how many are done, why no more, '' if all are)"""
    for n, g in enumerate(steps):
        try:
            watch.wait(pause if n else 0)
            if view and not board.session.headless:
                follow(board, g)
            take(g)
            print(end='', flush=True)
        except Stopped as e:
            return n, str(e)
        except (Busy, Problem) as e:  # they were quicker: it was changed or begun between the look and the step
            return n, str(e)
    return len(steps), ''
