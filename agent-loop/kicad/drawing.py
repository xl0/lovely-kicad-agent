"""What the person sees of a client's edit, and can click on: compared on the screen."""
import tempfile
import time

from support import ok, part  # first: it finds kipy

from changes import MM, contents
from windows import PCB, window
from PIL import Image, ImageChops
from kipy.board_types import BoardText, Net, Track, Via
from kipy.geometry import Vector2
from kipy.proto.board import board_types_pb2 as bt

TITLE = 'PCB Editor'
CANVAS = 340, 121, 1651, 1017  # in a new window on a display of 1920 x 1080


class Canvas:
    """The board in a window, with a few items of its own in a free place below the parts"""

    def __init__(self, w):
        self.w, self.b = w, w.kicad.get_board()
        self.shots = 0
        text = max((t for t in self.b.get_text() if isinstance(t, BoardText)), key=lambda t: t.position.y).position
        self.x, self.y = text.x + 45 * MM, text.y
        self.net = next(p.net for f in self.b.get_footprints() for p in f.definition.pads if p.net.name)
        self.track, self.via, self.text = self.b.create_items([self.new_track(0), self.new_via(4), self.new_text(8)])

    def new_track(self, x):
        track = Track()
        track.start, track.end = Vector2.from_xy(self.x + x * MM, self.y), Vector2.from_xy(self.x + (x + 2) * MM, self.y)
        track.width, track.layer = MM // 2, bt.BL_F_Cu
        return track

    def new_via(self, x):
        via = Via()
        via.position, via.diameter, via.drill_diameter = Vector2.from_xy(self.x + x * MM, self.y), MM, MM // 2
        via.net = Net(name=self.net.name)
        return via

    def new_text(self, x):
        text = BoardText()
        text.value, text.layer, text.position = 'T', bt.BL_F_SilkS, Vector2.from_xy(self.x + x * MM, self.y)
        return text

    def fresh(self, item):
        return self.b.get_items_by_id(item.id)[0]

    def on_screen(self, x, y):
        """Of a place on the board"""
        left, top, right, bottom = CANVAS
        area, middle = self.b.get_view().visible_area, ((left + right) / 2, (top + bottom) / 2)
        scale = (right - left) / area.size.x_nm
        return (round(middle[0] + (x - area.position.x_nm - area.size.x_nm / 2) * scale),
                round(middle[1] + (y - area.position.y_nm - area.size.y_nm / 2) * scale))

    def shot(self):
        time.sleep(0.7)
        self.w.kicad.ping()
        self.shots += 1
        self.w.shot(out := f'{self.w.dir}/{self.shots}.png')
        return Image.open(out).crop(CANVAS)

    def click(self, x, y):
        """What a click there selects"""
        self.b.clear_selection()
        self.w.click(*self.on_screen(x, y))
        time.sleep(0.7)
        return [i.id.value for i in self.b.get_selection()]


def same(what, a, b, equal=True):
    box = ImageChops.difference(a, b).getbbox()
    ok(what, (box is None) == equal, f'they differ in {box}' if box else 'they are the same')


def move(item, dx=0, dy=MM):
    by = Vector2.from_xy(dx, dy)
    if isinstance(item, Track):
        item.start += by
        item.end += by
    else:
        item.position += by
    return item


def push(board, item):
    commit = board.begin_commit()
    board.update_items(item)
    board.push_commit(commit, 'client')


def selected(project):
    """A client changes what the person has selected: it is drawn as if it had been selected afterwards"""
    with window(project, PCB) as w:
        c = Canvas(w)
        b = c.b
        footprint = max((f for f in b.get_footprints() if f.definition.shapes), key=lambda f: len(f.definition.pads))

        def field():
            f = b.get_items_by_id(c.fresh(footprint).reference_field.text.id)[0]
            f.text.position += Vector2.from_xy(0, 5 * MM)
            return f

        def case(name, item, changed):
            b.clear_selection()
            b.add_to_selection([c.fresh(item)])
            base, before = contents(b), c.shot()
            push(b, changed())
            pushed = c.shot()
            b.clear_selection()
            b.add_to_selection([c.fresh(item)])
            same(f'{name}: seen', before, pushed, False)
            same('  as if selected afterwards', pushed, c.shot())
            w.undo(TITLE)
            ok('  undone', contents(b) == base)

        part(case, 'a track moved that is selected', c.track, lambda: move(c.fresh(c.track)))
        part(case, 'a field moved whose footprint is selected', footprint, field)


def undone_fill(project):
    """Vias and pads whose unused rings are removed have and lose them by what the zones fill: undone and done again, rings and airlines are drawn as they were"""
    from memory import without_rings
    with tempfile.TemporaryDirectory() as scratch, window(without_rings(project, scratch), PCB) as w:
        b = w.client(100000).get_board()
        zones = [z for z in b.get_zones() if not z.is_rule_area()]
        layer = max((l for z in zones for l in z.layers), key=lambda l: sum(l in z.layers for z in zones))
        b.set_visible_layers([layer])
        b.set_active_layer(layer)
        b.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=100)

        def shot():
            time.sleep(1.5)
            b.clear_selection()
            w.shot(out := f'{w.dir}/shot.png')
            return Image.open(out).crop((CANVAS[0], CANVAS[1] + 44, *CANVAS[2:])).copy()  # without the bar with a notice

        before = shot()
        for z in zones:
            z.clearance = 900000
        b.apply_edits([b.update_command(zones)], 'x', refill_zones=True)
        after = shot()
        same('zones with more clearance: seen', before, after, False)
        for turn in range(2):
            w.undo(TITLE)
            same('  undone: drawn as before', before, shot())
            w.undo(TITLE, redo=True)
            same('  done again: as after it', after, shot())


def text_of_a_removed(project):
    """A client deletes a symbol of which the person has a text or a pin selected: that goes out of the selection with it, and their
    Delete finds nothing. It would point into the undo list, and to nowhere once that forgets the symbol"""
    from busy import SHEET, editor, person
    with editor(project, SHEET) as w:
        p = person(w, SHEET)
        d = p.d
        s = d.for_sheet(next(d.iter_sheets()))
        r1 = lambda: next((i for i in s.get_symbols() if i.reference_field.text.value == 'R1'), None)

        def click():
            s.focus_on_items([r1()], 10 * MM)
            time.sleep(0.5)
            at = r1().value_field.text.position
            w.click(*p.on_screen(at.x, at.y), SHEET)
            time.sleep(0.7)

        def case(name, select):
            s.clear_selection()
            before = len(d.get_unsaved_changes().changes)
            select()
            ok(f'{name}: selected', len(s.get_selection()) == 1, s.get_selection())
            s.apply_edits([s.remove_command([r1().id])], 'Remove R1')
            ok('  not any more', not s.get_selection(), s.get_selection())
            w.focus(SHEET)
            w.key('Delete', SHEET)
            time.sleep(1)
            steps = [c.message for c in d.get_unsaved_changes().changes][before:]
            ok('  Delete does nothing', steps == ['Remove R1'], steps)
            while len(d.get_unsaved_changes().changes) > before:
                w.key('ctrl+z', SHEET)
                time.sleep(0.7)
            ok('  undone', r1() is not None)

        part(case, 'its value', click)
        part(case, 'a pin', lambda: s.add_to_selection([r1().definition.pins[0]]))


def hit(project):
    """The person selects what a client has moved where it is, not where it was"""
    with window(project, PCB) as w:
        c = Canvas(w)
        b = c.b
        for name, item in ('a track', c.track), ('a via', c.via), ('a text', c.text):
            item = c.fresh(item)
            at = (item.start + item.end) * 0.5 if isinstance(item, Track) else item.position
            ok(f'{name}: a click selects it', c.click(at.x, at.y) == [item.id.value])
            push(b, move(c.fresh(item), 0, 2 * MM))
            ok('  moved: a click where it is selects it', c.click(at.x, at.y + 2 * MM) == [item.id.value])
            ok('  one where it was does not', item.id.value not in c.click(at.x, at.y))
            x, y = c.on_screen(at.x, at.y + 2 * MM)
            w.drag(x - 30, CANVAS[3] - 15, x + 30, y - 25)  # from below the board: on it a drag moves what is there
            time.sleep(0.5)
            ok('  a box around it, too', item.id.value in [i.id.value for i in b.get_selection()])
            w.undo(TITLE)
            ok('  undone: selected where it was', c.click(at.x, at.y) == [item.id.value])
