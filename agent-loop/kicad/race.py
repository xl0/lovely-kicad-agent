"""A person and a client at work on the same board: what one does must leave the other's tools, selection and undo steps right."""
import os
import random
import time

# A dangling pointer is to end KiCad here, not to pass
if 'ASAN_OPTIONS' not in os.environ:  # it has a malloc of its own, and does not start with another
    os.environ |= {'GLIBC_TUNABLES': 'glibc.malloc.check=3:glibc.malloc.perturb=165', 'LD_PRELOAD': 'libc_malloc_debug.so.0'}

from support import ApiError, ok, part, refused, same  # first: it finds kipy

from changes import MM, contents, create_in, shifted
from windows import BOARD_SETUP, FOOTPRINT, PCB, REVERT, window
from PIL import Image
from kipy import KiCad
from kipy.board_types import BoardSegment, BoardText, Group, Track
from kipy.geometry import Vector2
from kipy.proto.board import board_types_pb2 as bt
from kipy.proto.common.types import DocumentType, KiCadObjectType

TITLE = 'PCB Editor'
DROPPED = 'commit was dropped'


def ordered(items):
    return sorted(items, key=lambda i: i.id.value)


class Race:
    """The board in a window. `b` is the client's, `eyes` another's, who selects and looks; the person has the keys."""

    def __init__(self, w):
        self.w, self.b = w, w.kicad.get_board()
        self.eyes = KiCad(socket_path=f'ipc://{w.dir}/tmp/kicad/api.sock', client_name='eyes', timeout_ms=20000).get_board()
        self.footprints = ordered(f for f in self.b.get_footprints() if f.definition.shapes)
        self.tracks = ordered(t for t in self.b.get_tracks() if type(t) is Track)

    def fresh(self, item):
        return self.eyes.get_items_by_id(item.id)[0]

    def now(self):
        return contents(self.eyes)

    def select(self, *items):
        self.eyes.clear_selection()
        if items:
            self.eyes.add_to_selection([self.fresh(i) for i in items])

    def press(self, *keys):
        for key in keys:
            self.w.key(key, TITLE)
            time.sleep(0.4)
        self.w.kicad.ping()

    def right_end(self):
        """On the display: of the horizontal line that is selected, white, and as wide as the view"""
        out = f'{self.w.dir}/shot.png'
        self.w.shot(out)
        image = Image.open(out)
        white = lambda x, y: min(image.getpixel((x, y))) > 250
        rows = [y for y in range(200, 950) if white(1100, y)]
        middle = (rows[0] + rows[-1]) // 2
        x = next(x for x in range(1640, 1100, -1) if white(x, middle))  # not from the left: its handle is not all white
        return x - len(rows) // 2, middle

    def undo(self, times=1, redo=False):
        for _ in range(times):
            self.press('ctrl+y' if redo else 'ctrl+z')

    def ended(self, what, reason):
        """The client hears of it at each edit, and at the end of the commit; the next commit is a new one"""
        before = self.now()
        for name, call in (('the next edit', self.widen_other), ('  the one after', self.widen_other),
                           ('  the end of the commit', lambda: self.b.push_commit(self.commit, 'late'))):
            try:
                call()
                ok(f'{what}: {name} is refused', False)
            except ApiError as e:
                ok(f'{what}: {name} is refused', reason in str(e), e)
        same('  and changed nothing', before, self.now())
        self.b.drop_commit(self.b.begin_commit())

    def begin(self):
        self.commit = self.b.begin_commit()

    def push(self, change):
        """The client's edit, whole"""
        self.begin()
        change()
        self.b.push_commit(self.commit, 'client')

    def group(self, name, *members):
        group = Group()
        group.proto.name, group.item_ids = name, [m.id for m in members]
        return self.b.create_items(group)[0]

    def widen(self, track):
        track = self.fresh(track)
        track.width += 100000
        self.b.update_items(track)

    def widen_other(self):
        self.widen(self.tracks[-1])

    def value(self, footprint):
        field = self.b.get_items_by_id(self.fresh(footprint).value_field.text.id)[0]
        field.text.value = 'CLIENT'
        self.b.update_items(field)

    def add_child(self, footprint):
        text = BoardText()
        text.value, text.layer, text.position = 'CLIENT', bt.BL_F_SilkS, self.fresh(footprint).position
        create_in(self.b, text, footprint.id)


def not_busy(board):
    try:
        board.drop_commit(board.begin_commit())
        return True
    except ApiError:
        return False


def while_moving(project):
    """A client's commit cannot end while the person is moving something, and the move stays"""
    with window(project, PCB) as w:
        r = Race(w)
        b, base = r.b, r.now()
        r.begin()
        r.widen(r.tracks[0])
        r.select(r.footprints[0])
        w.key('m', TITLE)
        time.sleep(0.5)
        refused('the person is moving something: dropping waits', lambda: b.drop_commit(r.commit))
        for key in 'Right', 'Right', 'Return':
            w.key(key, TITLE)
            time.sleep(0.3)
        # On a loaded machine Return comes before the move that is to end with it listens
        w.wait(lambda: ended(r, b), 'the move to end', 10)
        ok('  moved, then dropped: the move stays', base != r.now())
        r.undo()
        same('  undone', base, r.now())


def ended(r, board):
    try:
        board.drop_commit(r.commit)
        return True
    except ApiError:
        r.press('Return')
        return False


def points_follow(project, replaced=False):
    """The point editor has its handles on a child of a footprint that gets other children. `replaced`: by an update of the
    whole footprint, too; not in CHECKS, as our KiCad then loses the selection"""
    with window(project, PCB) as w:
        r = Race(w)
        b, footprint, base = r.b, r.footprints[0], r.now()
        line = next(s for s in footprint.definition.shapes if hasattr(s, 'end') and s.start.y == s.end.y)
        cases = [('a field changed, dropped', lambda: r.value(footprint), lambda: b.drop_commit(r.commit)),
                 ('a field changed, pushed', lambda: r.value(footprint), lambda: b.push_commit(r.commit, 'client')),
                 ('a field changed, undone', lambda: r.value(footprint), lambda: (b.push_commit(r.commit, 'client'), r.undo()))]
        if replaced:
            cases.append(('replaced, pushed', lambda: b.update_items(r.fresh(footprint)), lambda: b.push_commit(r.commit, 'client')))
        for name, change, end in cases:
            r.select(line)
            w.kicad.run_action('common.Control.zoomFitSelection')
            time.sleep(0.5)
            r.begin()
            change()
            end()
            selected = [i.id.value for i in r.eyes.get_selection()]
            ok(f'{name}: a selected child stays selected', selected == [line.id.value], selected)
            x, y = r.right_end()

            def handle_seen():
                w.shot(f'{w.dir}/shot.png')
                image = Image.open(f'{w.dir}/shot.png').convert('RGB')
                return any(min(image.getpixel((x + i, y + j))) < 200 for i in range(-10, 11) for j in range(-10, 11))

            w.wait(handle_seen, f'{name}: its handle to be seen, with the mouse at rest', 10)
            before, after = r.fresh(line), None
            w.drag(x, y, x, y + 300)  # farther than the grid can pull it back

            def dragged():
                nonlocal after
                after = r.fresh(line)
                return (after.start, after.end) != (before.start, before.end) and not_busy(r.eyes)

            w.wait(dragged, f'{name}: its corner to be dragged', 10)
            # Without handles that are its own, the drag moves the whole line
            ok('  its corner can be dragged, alone', (after.start == before.start) != (after.end == before.end),
               f'{before.start} {before.end} -> {after.start} {after.end}')
            r.undo(2 if 'pushed' in name else 1)
            same('  undone', base, r.now())
        w.kicad.run_action('common.Control.zoomFitScreen')
        r.select(footprint.definition.shapes[0])
        r.push(lambda: b.remove_items([r.fresh(footprint)]))
        selected = [i.id.value for i in r.eyes.get_selection()]
        ok('its footprint deleted, pushed: nothing is selected', not selected, selected)
        r.undo()
        same('  undone', base, r.now())


def nested(project):
    """The person's tools on a selected group with another in it, just after an undo or a client's edit: as at any other time"""
    with window(project, PCB) as w:
        r = Race(w)
        one, two, other = r.tracks[:3]
        outer = r.group('G', r.group('H', one, r.footprints[0]), two)
        base = r.now()

        def ungroup():
            w.kicad.run_action('common.Interactive.ungroup')
            time.sleep(0.5)

        for name, tool in ('flipped', lambda: r.press('f')), ('turned', lambda: r.press('r')), ('ungrouped', ungroup):
            r.select(outer)
            tool()
            alone = r.now()
            ok(f'a group with another in it is {name}: something happens', alone != base)
            r.undo()
            same('  undone', base, r.now())
            r.select(other)
            r.press('Delete')
            r.select(outer)
            r.undo()
            tool()
            same('  just after an undo: the same', alone, r.now())
            r.undo()
            same('  undone', base, r.now())
            r.push(lambda: r.widen(other))
            r.select(outer)
            tool()
            alone = r.now()
            r.undo(2)
            r.select(outer)
            r.push(lambda: r.widen(other))
            tool()
            same('  selected before a client\'s edit: the same as after it', alone, r.now())
            r.undo(2)
            same('  undone', base, r.now())


def intact(board):
    """What is wrong with the groups: each member must be there, in one group only, and know that, which loses it when it is
    deleted"""
    listed = [m.value for group in board.get_groups() for m in group.proto.items]
    wrong = [f'{m} is in {listed.count(m)} groups' for m in sorted(set(listed)) if listed.count(m) > 1]
    for group in board.get_groups():
        for member in group.proto.items:
            try:
                item = board.get_items_by_id(member)[0]
            except ApiError:
                wrong.append(f'{group.name} lists {member.value}, which is gone')
                continue
            c = board.begin_commit()
            board.remove_items([item])
            if member in board.get_items_by_id(group.id)[0].proto.items:
                wrong.append(f'{member.value} does not know that it is in {group.name}')
            board.drop_commit(c)
    return wrong


def chance(project, seeds):
    """Random edits of nested groups and what is in them, some in one commit: all of it can be dropped, or undone and done
    again, and the groups are right after each step"""
    with window(project, PCB) as w:
        r = Race(w)
        b = r.b
        parts = [*r.footprints[:2], *r.tracks[:4]]
        middle = r.group('g1', r.group('g0', parts[0], parts[2]), parts[3])
        r.group('g2', parts[1], parts[4])
        r.group('g3', middle, parts[5])
        base = r.now()

        def there():
            found = sorted(b.get_groups(), key=lambda g: g.name)  # a seed is to give the same again
            for item in parts:
                try:
                    found += b.get_items_by_id(item.id)
                except ApiError:
                    pass
            return found

        def change(dice):
            items = there()
            if not items:
                return 'nothing left'
            item, some = dice.choice(items), dice.sample(items, min(len(items), dice.randint(1, 3)))
            groups = [i for i in items if isinstance(i, Group)]
            what = dice.choice(('delete', 'delete a group', 'regroup', 'regroup', 'group', 'edit', 'edit'))
            if what == 'delete':
                b.remove_items([item])
            elif what == 'delete a group' and groups:
                b.remove_items([dice.choice(groups)])
            elif what == 'regroup' and groups:
                item = dice.choice(groups)
                item.item_ids = [i.id for i in some]
                b.update_items(item)
            elif what == 'group':
                r.group(f'n{dice.randint(0, 99)}', *some)
            elif isinstance(item, Group):
                item.proto.name += 'x'
                b.update_items(item)
            elif isinstance(item, Track):
                item.width += MM // 10
                b.update_items(item)
            else:
                b.update_items(shifted(item))
            return what

        def case(seed):
            dice = random.Random(seed)
            r.begin()
            story = []
            for _ in range(dice.randint(2, 5)):
                try:
                    story.append(change(dice))
                except ApiError as e:  # a refusal is an answer, too
                    story.append(f'refused: {str(e)[:40]}')
            if dice.random() < 0.3:
                b.drop_commit(r.commit)
                same(f'{seed}: dropped', base, r.now())
                wrong = intact(r.eyes)
            else:
                b.push_commit(r.commit, 'client')
                after, wrong, steps = r.now(), intact(r.eyes), int(r.now() != base)
                r.undo(steps)
                same(f'{seed}: undone', base, r.now())
                wrong += intact(r.eyes)
                r.undo(steps, redo=True)
                same('  done again', after, r.now())
                wrong += intact(r.eyes)
                r.undo(steps)
                same('  and undone', base, r.now())
            ok('  the groups are right after each step', not wrong, f'{wrong[:3]} {story}')

        for seed in seeds:
            part(case, seed)


def first_net(project):
    """Not in CHECKS: becomes a test of the lock. A person's tool takes an item that an open commit has changed, deleted or
    replaced: all of that commit is taken back"""
    with window(project, PCB) as w:
        r = Race(w)
        b, footprint, track = r.b, r.footprints[0], r.tracks[0]
        shape = footprint.definition.shapes[0]
        clients = {
            'a track changed': (track, lambda: r.widen(track)),
            'a track deleted': (track, lambda: b.remove_items([r.fresh(track)])),
            'a footprint replaced': (footprint, lambda: b.update_items(shifted(r.fresh(footprint)))),
            'a footprint deleted': (footprint, lambda: b.remove_items([r.fresh(footprint)])),
            'a field changed': (footprint, lambda: r.value(footprint)),
            'a child added': (footprint, lambda: r.add_child(footprint)),
            'a child changed, another taken': (shape, lambda: r.value(footprint)),
            'a footprint replaced, a child taken': (shape, lambda: b.update_items(shifted(r.fresh(footprint)))),
        }
        base, alone = r.now(), {}
        for key in 'r', 'Delete':
            for name, (item, change) in clients.items():
                if (key, item.id.value) not in alone:
                    r.select(item)
                    r.press(key)
                    alone[key, item.id.value] = r.now()
                    ok(f'{key} on its own does something', alone[key, item.id.value] != base)
                    r.undo()
                    same('  undone', base, r.now())
                what = f'{name}, {key}'
                r.begin()
                r.widen_other()
                change()
                r.select(item)
                r.press(key)
                same(f'{what}: as without the client', alone[key, item.id.value], r.now())
                r.ended('  ' + what, DROPPED)
                r.undo()
                same('  undone in one step', base, r.now())
                r.undo(redo=True)
                same('  done again', alone[key, item.id.value], r.now())
                r.undo()


def freed(project):
    """Not in CHECKS: becomes a test of the lock. Items that a client's open commit has changed are freed by something that is
    no commit: that one is dropped first"""
    with window(project, PCB) as w:
        r = Race(w)
        b, k = r.b, w.kicad

        def line(y):
            s = BoardSegment()
            s.start, s.end, s.layer = Vector2.from_xy(120 * MM, y * MM), Vector2.from_xy(140 * MM, y * MM), bt.BL_F_Adhes
            return s

        def to_silkscreen(s):
            s.layer = bt.BL_F_SilkS
            return s

        base = r.now()
        lines = b.create_items([line(y) for y in (70, 80, 90)])
        r.begin()
        b.update_items([to_silkscreen(r.fresh(s)) for s in lines])
        w.dialog('Board Setup', BOARD_SETUP, TITLE)
        time.sleep(1)
        for at in (91, 78), (290, 182), (918, 601):  # Board Editor Layers, F.Adhesive, OK
            w.click(*at, 'Board Setup')
            time.sleep(1)
        for question in 'Confirmation', 'Warning':  # footprints have something on it, too; the lines will be deleted
            w.wait(lambda: question in w.titles(), question, 10)
            time.sleep(0.5)
            w.key('Return', question)
        w.wait(lambda: 'Board Setup' not in w.titles(), 'Board Setup to close', 15)
        r.ended('a layer removed', DROPPED)
        there = {s.id.value for s in b.get_shapes()}
        ok('  with the lines that were on it', not any(s.id.value in there for s in lines))
        ok('  and the layer', bt.BL_F_Adhes not in b.get_enabled_layers())
        r.undo()
        ok('  nothing to undo', base != r.now() and not any(s.id.value in {x.id.value for x in b.get_shapes()} for s in lines))

        title = 'Footprint Editor'
        k.open_editor(FOOTPRINT)
        k.wait_for_libraries()
        k.open_library_item(*str(k.get_library_footprints()[0]).split(':', 1), DocumentType.DOCTYPE_FOOTPRINT)
        f = k.get_footprint()
        pads = lambda: sorted(f.get_items(types=[KiCadObjectType.KOT_PCB_PAD]), key=lambda p: p.number)
        places = [(p.position.x, p.position.y) for p in pads()]

        def reverted(how, revert):
            f.update_items(shifted(pads()[0], 3 * MM))  # so that there is something to revert
            commit = f.begin_commit()
            f.update_items([shifted(p) for p in pads()])
            revert()
            ok(f'a footprint reverted {how}: as saved', places == [(p.position.x, p.position.y) for p in pads()])
            try:
                f.push_commit(commit, 'late')
                ok('  the client is told', False)
            except ApiError as e:
                ok('  the client is told', DROPPED in str(e), e)

        def by_hand():
            before = w.titles()
            w.key(REVERT, title)
            w.wait(lambda: len(w.titles()) > len(before), 'the question', 10)
            time.sleep(0.5)
            w.key('Return')
            w.wait(lambda: len(w.titles()) == len(before), 'the question to close', 10)

        reverted('by the person', by_hand)
        reverted('by another client', lambda: KiCad(socket_path=f'ipc://{w.dir}/tmp/kicad/api.sock', client_name='eyes',
                                                    timeout_ms=20000).get_footprint().revert())
        k.close_editor(FOOTPRINT, force=True)
