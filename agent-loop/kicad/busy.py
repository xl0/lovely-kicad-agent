#!/usr/bin/python3
"""What a client can do while the person has a tool, a menu or a dialog in the editor.

    busy.py [--build DIR] [--check tools|drawn|table] [--editor board|schematic] [--only WORD...]      the checks `window-busy*` of check.py run the same

Every tool in two states, by mouse and keys in a bed: switched on, and with something begun. In each a read and an edit are tried.
`table` prints what KiCad answers, without a judgement. `drawn`: what the person draws after such an edit.
`late`: what they draw while KiCad does not answer. `quick`: what they do before KiCad has got to what they did just now.
`slow`: what they drag while KiCad gets a quarter of its time, as on a busy computer, or stands. `--times 10`: `quick` and `slow`, each scene as often.
`waits`: an edit lets the person's hand go first. `box`: what is begun by key while a box is drawn.
"""
import argparse
import contextlib
import json
import os
import random
import re
import signal
import sys
import threading
import time
import types
import uuid

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--build')
    p.add_argument('--check', choices=['table', 'tools', 'drawn', 'chance', 'notice', 'freed', 'late', 'quick', 'slow', 'waits', 'box'], default='tools')
    p.add_argument('--only', nargs='+')
    p.add_argument('--times', type=int)
    p.add_argument('--editor', choices=['board', 'schematic'])
    arguments = p.parse_args()
    if arguments.build:
        os.environ['KICAD_AGENT_PREFIX'] = os.path.abspath(arguments.build)

from support import REPO, ApiError, bed, note, ok, own_library, part, same  # first: it finds kipy

from PIL import Image
from Xlib import XK, X
from Xlib.ext import xtest

from changes import MM, contents
from windows import PCB, SCH, SYMBOL, window
from kipy.common_types import Commit
from kipy.geometry import Vector2
from kipy.proto.common.types import DocumentType
from kipy.proto.common.types.base_types_pb2 import KIID
from kipy.proto.common.types.enums_pb2 import KiCadObjectType

BOARD, SHEET = 'PCB Editor', 'Schematic Editor'
CANVAS = {BOARD: (340, 121, 1651, 1017), SHEET: (340, 83, 1886, 1017)}  # in a new window on a display of 1920 x 1080
IDLE = 'common.InteractiveSelection.selectionTool'
DRAW, PLACE, ROUTE, EDIT = 'pcbnew.InteractiveDrawing.', 'pcbnew.EditorControl.', 'pcbnew.InteractiveRouter.', 'pcbnew.InteractiveMove.'
SDRAW, WIRE, SMOVE = 'eeschema.InteractiveDrawing.', 'eeschema.InteractiveDrawingLineWireBus.', 'eeschema.InteractiveMove.'


class Person:
    """At one editor. `d` is the document as the client has it."""

    def __init__(self, w, title):
        self.w, self.title = w, title
        self.d = w.kicad.get_board() if title == BOARD else w.kicad.get_schematic()
        self.view = self.d.get_view
        w.focus(title)

    def look(self):
        """Where things are now, for when it can't be asked"""
        self.found = self.part()

    def on_screen(self, x, y):
        left, top, right, bottom = CANVAS[self.title]
        area, middle = self.view().visible_area, ((left + right) / 2, (top + bottom) / 2)
        scale = (right - left) / area.size.x_nm
        return (round(middle[0] + (x - area.position.x_nm - area.size.x_nm / 2) * scale),
                round(middle[1] + (y - area.position.y_nm - area.size.y_nm / 2) * scale))

    def free(self, i):
        """The i-th of the places on the display where nothing is drawn: to the right of the board or sheet, 9 of them"""
        left, top, right, bottom = CANVAS[self.title]
        return right - 200 + 70 * (i % 3), top + 200 + 70 * (i // 3)

    def place_at(self, i):
        """free(i), in the document"""
        left, top, right, bottom = CANVAS[self.title]
        area, (x, y) = self.view().visible_area, self.free(i)
        scale = area.size.x_nm / (right - left)
        grid = 1270000 if self.title == SHEET else MM
        return Vector2.from_xy(*(round((a + b * scale) / grid) * grid for a, b in
                                 ((area.position.x_nm, x - left), (area.position.y_nm, y - top))))

    def point(self, x, y):
        """The pointer goes there, in steps as by hand"""
        for step in 2, 1, 0:
            xtest.fake_input(self.w.x, X.MotionNotify, x=x + 3 * step, y=y + 2 * step)
            self.w.x.sync()
            time.sleep(0.05)
        time.sleep(0.15)

    def click(self, x, y, button=1, double=False):
        self.point(x, y)
        self.w.click(x, y, button=button, double=double)
        time.sleep(0.35)

    def key(self, *keys):
        for k in keys:
            self.w.key(k, self.title)
            time.sleep(0.3)

    def take(self, action):
        """Switches a tool on"""
        self.key(KEYS[self.title][action].lower())
        end = time.time() + 5
        while self.tool() != action and time.time() < end:
            time.sleep(0.1)
        if self.tool() != action:
            raise SystemExit(f'{action} is not on, but {self.tool()}')

    def tool(self):
        return self.view().active_tool

    def settled(self, begun):
        """Keys and clicks reach KiCad by another way than requests, on a loaded machine later"""
        end = time.time() + 5
        while hasattr(self.view(), 'busy_with') and bool(self.busy_with()) != begun and time.time() < end:
            time.sleep(0.1)

    def busy_with(self):
        return getattr(self.view(), 'busy_with', '')  # a KiCad that knows nothing of it is to fail, not to end the check

    def dialogs(self):
        return [t for t in self.w.titles() if not re.search('Editor|KiCad 1|^$', t)]

    def rest(self):
        """Puts everything down"""
        for _ in range(6):
            for title in self.dialogs():
                self.w.key('Escape', title)
                time.sleep(0.4)
            self.key('Escape')
            if self.tool() == IDLE and not self.dialogs():
                break
        self.key('Escape')


    def hold(self, x, y, to_x, to_y):
        """The button goes down, and the pointer moves with it"""
        self.point(x, y)
        xtest.fake_input(self.w.x, X.ButtonPress, 1)
        self.w.x.sync()
        time.sleep(0.4)
        for step in range(1, 9):
            xtest.fake_input(self.w.x, X.MotionNotify, x=x + (to_x - x) * step // 8, y=y + (to_y - y) * step // 8)
            self.w.x.sync()
            time.sleep(0.08)
        time.sleep(0.3)

    def let_go(self, cancel=False):
        """`cancel`: with Escape first, so that nothing is moved for good"""
        if cancel:  # not key(): the bed takes none while a button is down
            for press in X.KeyPress, X.KeyRelease:
                xtest.fake_input(self.w.x, press, self.w.x.keysym_to_keycode(XK.XK_Escape))
            self.w.x.sync()
            time.sleep(0.3)
        xtest.fake_input(self.w.x, X.ButtonRelease, 1)
        self.w.x.sync()
        time.sleep(0.4)

    def part(self):
        """The footprint or symbol that is taken in hand, and where to grab it on the display"""
        if self.title == BOARD:
            f = next(f for f in self.d.get_footprints() if f.reference_field.text.value == 'C2')
            return f, self.on_screen(f.position.x, f.position.y)
        s = next(s for s in self.d.get_symbols() if s.reference_field.text.value == 'D9')
        return s, self.on_screen(s.position.x, s.position.y)

    def select(self, *items):
        self.d.clear_selection()
        if items:
            self.d.add_to_selection(list(items))

    # What the client tries

    def text(self):
        return next(t for t in sorted(self.d.get_text(), key=lambda t: t.id.value) if hasattr(t, 'position'))

    def read(self):
        return f'{len(self.d.get_items_by_id(self.text_id))} item' if len(self.d.get_as_string()) > 1000 else 'nothing'

    def edit(self):
        text = self.d.get_items_by_id(self.text_id)[0]
        text.position = Vector2.from_xy(text.position.x + self.step, text.position.y)
        self.step_id = new_id()
        return self.d.apply_edits([self.d.update_command([text])], 'client', id=self.step_id)

    def undo_edit(self):
        self.d.undo_commit(Commit(self.step_id))


def new_id():
    return KIID(value=str(uuid.uuid4()))


def said(call):
    """'yes', or why not"""
    try:
        call()
        return 'yes'
    except ApiError as e:
        return str(e)


# Begin steps, each a function of the Person

def clicks(*places):
    def do(p):
        for i in places:
            p.click(*p.free(i))
        p.point(*p.free(places[-1] + 1))
    return do


def answered(title, *keys, then=None, place=0):
    """A click brings a dialog up; it is answered with OK"""
    def do(p):
        p.click(*p.free(place))
        p.w.wait(p.dialogs, f'{title}', 10)
        time.sleep(0.4)
        if keys:
            p.w.type(''.join(keys))
        p.w.key('ctrl+Return', p.dialogs()[0])
        time.sleep(0.7)
        if then:
            then(p)
        p.point(*p.free(5))
    return do


def in_hand(key):
    def do(p):
        p.select(p.found[0])
        p.point(*p.found[1])
        p.key(key)
        p.point(*p.free(4))
    return do


def dragged(p):
    p.select(p.found[0])
    x, y = p.found[1]
    p.hold(x, y, x + 60, y + 90)


def boxed(p):
    p.hold(*p.free(0), *p.free(8))


def on_part(p):
    p.click(*p.found[1])
    p.point(*p.free(4))


def over_part(p):
    p.point(*p.found[1])


def menu(p):
    p.click(*p.free(0), button=3)


def menu_there(p):
    """On a pad: which of the things there is meant, the part, the pad or the track?"""
    p.click(*p.found[1], button=3)


def menu_of_part(p):
    p.select(p.found[0])
    menu_there(p)


def typed_value(p):
    """In the first field of the properties panel that takes a text"""
    p.select(p.found[0])
    time.sleep(0.5)
    p.click(*FIELD[p.title])
    p.w.key('ctrl+a')
    p.w.type('12')
    time.sleep(0.3)


FIELD = {BOARD: (220, 206), SHEET: (220, 247)}  # Position X in the properties panel, part() being selected


def keyed(*keys):
    return lambda p: p.key(*keys)


def dialog(key, title):
    def do(p):
        p.w.key(key, p.title)
        p.w.wait(lambda: any(title in t for t in p.w.titles()), title, 10)
        time.sleep(0.4)
    return do


FREE = ''  # nothing in it that an edit would disturb

# (name, the tool's action or None, what begins something with it or None, what KiCad calls that or FREE)
TOOLS = {
    BOARD: [
        ('select', None, None, None), ('rubber band', None, boxed, FREE),
        ('move', None, in_hand('m'), 'a move'), ('drag with the mouse', None, dragged, 'a move'), ('drag 45', None, in_hand('d'), 'a track'),
        ('zone', DRAW + 'zone', answered('Zone', then=clicks(1)), 'a zone outline'),
        ('rule area', DRAW + 'ruleArea', answered('Rule Area', then=clicks(1)), 'a rule area'),
        ('zone dialog', DRAW + 'zone', clicks(0), 'the dialog'),
        ('track', ROUTE + 'SingleTrack', clicks(0), 'a track'), ('pair', ROUTE + 'DiffPair', None, None),
        ('tuning', 'pcbnew.LengthTuner.TuneSingleTrack', None, None),
        ('via', DRAW + 'via', over_part, FREE), ('via stack', None, dialog('ctrl+alt+v', 'Microvia Stack'), 'the dialog'),
        ('line', DRAW + 'line', clicks(0), 'a line'), ('rectangle', DRAW + 'rectangle', clicks(0), 'a rectangle'),
        ('circle', DRAW + 'circle', clicks(0), 'a circle'), ('arc', DRAW + 'arc', clicks(0), 'an arc'),
        ('bezier', DRAW + 'bezier', clicks(0), 'a curve'), ('polygon', DRAW + 'graphicPolygon', clicks(0, 1), 'a polygon'),
        ('dimension', DRAW + 'alignedDimension', clicks(0), 'a dimension'), ('leader', DRAW + 'leader', clicks(0), 'a dimension'),
        ('text', DRAW + 'text', answered('Text', 'x'), 'a text'), ('text box', DRAW + 'textbox', clicks(0), 'a text box'),
        ('table', DRAW + 'drawTable', clicks(0), 'a table'), ('point', DRAW + 'placePoint', None, None),
        ('barcode', DRAW + 'barcode', None, None), ('footprint', PLACE + 'placeFootprint', None, None),
        ('grid item', 'pcbnew.GridItem.place', clicks(0), 'a sub-grid'), ('board characteristics', None, keyed('ctrl+alt+c'), 'a move'),
        ('delete tool', 'common.Interactive.deleteTool', over_part, FREE),
        ('measure', 'common.Interactive.measureTool', clicks(0), 'a measurement'), ('trim', 'pcbnew.GraphicEdit.trim', None, None),
        ('grid origin', 'common.Control.gridSetOrigin', None, None), ('drill origin', PLACE + 'drillOrigin', None, None),
        ('local ratsnest', 'pcbnew.Control.localRatsnestTool', on_part, FREE), ('zoom to selection', 'common.Control.zoomTool', None, None),
        ('properties typed in', None, typed_value, 'a value is being typed'),
        ('context menu', None, menu, FREE), ('context menu of a part', None, menu_of_part, FREE), ('menu of what is there', None, menu_there, 'a menu'),
        ('context menu in a tool', DRAW + 'zone', menu, 'a menu'),
        ('find dialog', None, dialog('ctrl+f', 'Find'), FREE), ('page settings, modal', None, dialog('ctrl+alt+p', 'Page Settings'), 'the dialog'),
        ('3D viewer', None, dialog('alt+3', '3D Viewer'), FREE),
    ],
    SHEET: [
        ('select', None, None, None), ('rubber band', None, boxed, FREE),
        ('move', None, in_hand('m'), 'a move'), ('drag', None, in_hand('g'), 'a move'), ('drag with the mouse', None, dragged, 'a move'),
        ('wire', WIRE + 'drawWires', clicks(0), 'a wire'), ('bus', WIRE + 'drawBuses', clicks(0), 'a bus'), ('line', WIRE + 'drawLines', clicks(0), 'a line'),
        ('symbol', SDRAW + 'placeSymbol', None, None), ('power symbol', SDRAW + 'placePowerSymbol', None, None),
        ('symbol chooser', SDRAW + 'placeSymbol', clicks(0), 'the dialog'),
        ('no connect', SDRAW + 'placeNoConnect', None, None), ('junction', SDRAW + 'placeJunction', None, None),
        ('label', SDRAW + 'placeLabel', answered('Label', 'L1'), 'a label'), ('global label', SDRAW + 'placeGlobalLabel', answered('Label', 'G1'), 'a label'),
        ('label dialog', SDRAW + 'placeLabel', clicks(0), 'the dialog'),
        ('text', SDRAW + 'placeSchematicText', answered('Text', 'x'), 'a text'), ('text box', SDRAW + 'drawTextBox', clicks(0), 'a text box'),
        ('table', SDRAW + 'drawTable', clicks(0), 'a table'), ('sheet', SDRAW + 'drawSheet', clicks(0), 'a sheet'),
        ('sheet pin', SDRAW + 'placeSheetPin', None, None),
        ('rectangle', SDRAW + 'drawRectangle', clicks(0), 'a rectangle'), ('circle', SDRAW + 'drawCircle', clicks(0), 'a circle'),
        ('arc', SDRAW + 'drawArc', clicks(0), 'an arc'), ('bezier', SDRAW + 'drawBezier', clicks(0), 'a curve'),
        ('polygon', SDRAW + 'drawPolygon', clicks(0, 1), 'a polygon'), ('rule area', SDRAW + 'drawRuleArea', clicks(0, 1), 'a rule area'),
        ('delete tool', 'common.Interactive.deleteTool', over_part, FREE), ('highlight nets', 'eeschema.EditorControl.highlightNetTool', on_part, FREE),
        ('zoom to selection', 'common.Control.zoomTool', None, None),
        ('properties typed in', None, typed_value, 'a value is being typed'),
        ('context menu', None, menu, FREE), ('context menu of a part', None, menu_of_part, FREE), ('context menu in a tool', WIRE + 'drawWires', menu, 'a menu'),
        ('find dialog', None, dialog('ctrl+f', 'Find'), FREE), ('page settings, modal', None, dialog('ctrl+alt+p', 'Page Settings'), 'the dialog'),
    ]}


def at(i, double=False):
    return lambda p: p.click(*p.free(i), double=double)


def escape(p):
    p.key('Escape')


EDIT_HERE = object()  # the client's turn
# What is drawn, by which tool: the person's steps, and between them the client's edits
DRAWN = {
    BOARD: {
        'a zone': (DRAW + 'zone', EDIT_HERE, answered('Zone'), at(1), at(4), at(3), at(0)),
        'two lines': (DRAW + 'line', EDIT_HERE, at(0), at(1), escape, EDIT_HERE, at(3), at(5)),
        'a rectangle': (DRAW + 'rectangle', EDIT_HERE, at(0), at(4)),
        'two vias': (DRAW + 'via', EDIT_HERE, at(0), EDIT_HERE, at(4)),
        'two tracks': (ROUTE + 'SingleTrack', EDIT_HERE, at(0), at(1, True), EDIT_HERE, at(3), at(5, True)),
        'a dimension': (DRAW + 'alignedDimension', EDIT_HERE, at(3), at(4), at(1)),
        'a text': (DRAW + 'text', EDIT_HERE, answered('Text', 'x'), at(4)),
    },
    SHEET: {
        'two wires': (WIRE + 'drawWires', EDIT_HERE, at(0), at(1), keyed('End'), EDIT_HERE, at(3), at(5), keyed('End')),
        'two crosses': (SDRAW + 'placeNoConnect', EDIT_HERE, at(0), EDIT_HERE, at(4)),
        'a label': (SDRAW + 'placeLabel', EDIT_HERE, answered('Label', 'L1'), at(4)),
        'a rectangle': (SDRAW + 'drawRectangle', EDIT_HERE, at(0), at(4)),
        'a text': (SDRAW + 'placeSchematicText', EDIT_HERE, answered('Text', 'x'), at(4)),
    }}


# A key for each of the tools
KEYS = {title: {action: f'{"Ctrl+Alt+Shift" if i < 26 else "Alt+Shift"}+{chr(65 + i % 26)}'
                for i, action in enumerate(dict.fromkeys(action for _, action, *_ in tools if action))} for title, tools in TOOLS.items()}


PICTURE = {BOARD: DRAW + 'placeReferenceImage', SHEET: SDRAW + 'placeImage'}
for _title, _action in PICTURE.items():
    KEYS[_title][_action] = 'Alt+Shift+Y'


def editor(project, title, immediate=False, **inputs):
    """window(). `immediate`: a hotkey begins at the pointer at once, as KiCad has it by default; else it only takes the tool up, as a
    click on its button does, or Escape in the dialog that it begins with. `inputs`: more of KiCad's input settings"""
    plain = bed.settings

    def with_input(directory, version, *more):
        plain(directory, version, *more)
        with open(path := f'{directory}/{version}/kicad_common.json') as f:
            common = json.load(f)
        common['input'] = {**common.get('input', {}), 'immediate_actions': immediate, **inputs}
        with open(path, 'w') as f:
            json.dump(common, f)

    bed.settings = with_input
    try:
        return window(project, PCB if title == BOARD else SCH, keys=f'{DRAW}viaStack\tCtrl+Alt+V\n{DRAW}placeCharacteristics\tCtrl+Alt+C\n' + ''.join(f'{a}\t{k}\n' for a, k in KEYS[title].items()))
    finally:
        bed.settings = plain


def person(w, title):
    p = Person(w, title)
    p.step = MM if title == BOARD else 1270000
    p.text_id = p.text().id
    p.point(*p.free(0))
    p.key('F2', 'F2')
    time.sleep(0.5)
    return p


def states(project, title, only=(), half=None):
    """Goes through all of them: yields (the person, name, 'on' or 'begun', what it is called)"""
    with editor(project, title) as w:
        p = person(w, title)
        for name, action, begin, called in TOOLS[title][half::2] if half is not None else TOOLS[title]:
            if only and not any(o in name for o in only):
                continue
            for state in ('on', 'begun'):
                if (state == 'on' and not action and name != 'select') or (state == 'begun' and not begin):
                    continue
                try:
                    p.rest()
                    p.select()
                    p.look()
                    p.point(*p.free(8))
                    if action:
                        p.take(action)
                    if state == 'begun':
                        begin(p)
                    yield p, name, state, called
                    if os.environ.get('SHOTS'):
                        w.shot(f'{os.environ["SHOTS"]}/{title[:3]}-{name}-{state}.png'.replace(' ', '_'))
                except (ApiError, SystemExit) as e:
                    ok(f'{name}, {state}: reached', False, e)
                finally:
                    p.let_go(begin in (boxed, dragged))
        p.rest()


def table(project, title, only=()):
    print(f'\n{title}\n' + ' | '.join(('what', 'state', 'read', 'edit', 'the tool then', 'what KiCad says')))
    for p, name, state, _ in states(project, title, only):
        before = p.tool()
        read, edit = said(p.read), said(p.edit)
        after = p.tool()
        print(' | '.join((name, state, 'yes' if read == 'yes' else 'NO', 'yes' if edit == 'yes' else 'NO', 'the same' if after == before else f'{before} -> {after}',
                          '' if edit == 'yes' else edit)), flush=True)


def tools(project, title, half=None, only=()):
    """A tool that is on with nothing begun keeps nobody out and stays on; what is begun keeps edits out, is named, and is still there"""
    for p, name, state, called in states(project, title, only, half):
        p.settled(state == 'begun' and called != FREE)
        tool, base = p.tool(), contents(p.d)
        ok(f'{name}, {state}: a read goes in', (r := said(p.read)) == 'yes', r)
        answer = said(p.edit)
        if state == 'on' or called == FREE:
            ok('  an edit goes in', answer == 'yes', answer)
            ok('  the tool is as before', p.tool() == tool, f'{tool} -> {p.tool()}')
            if answer == 'yes':
                if state == 'begun':  # a tool that waits for more of the mouse takes no undo
                    p.let_go(name == 'rubber band')
                    p.rest()
                    tool = p.tool()
                p.undo_edit()
                same('  it was one undo step, and nothing of the person\'s went with it', base, contents(p.d))
            ok('  the tool is as before', p.tool() == tool, f'{tool} -> {p.tool()}')
        else:
            ok('  an edit is refused, and told what is begun and the way out', called in answer and re.search('press Esc|close it', answer), answer)
            ok('  KiCad says so when asked what the person sees', p.busy_with() and p.busy_with() in answer, p.busy_with())
            same('  nothing changed', base, contents(p.d))


def drawn(project, title, only=()):
    """What the person draws after an edit has gone in under the waiting tool is what they would have drawn without it"""
    with editor(project, title) as w:
        p = person(w, title)
        for name, (action, *steps) in DRAWN[title].items():
            if only and not any(o in name for o in only):
                continue
            made = []
            for between in False, True:
                p.rest()
                p.select()
                p.look()
                base = contents(p.d)
                p.take(action)
                for step in steps:
                    if between and step is EDIT_HERE:
                        p.settled(False)
                        ok(f'{name}: the edit goes in', (r := said(p.edit)) == 'yes', r)
                    elif step is not EDIT_HERE:
                        step(p)
                p.rest()
                if between:
                    ids = {i.id.value for i in p.d.get_items_by_id(p.text_id)}
                    ok('  the edit is there', len(ids) == 1)
                made.append(new_in(base, contents(p.d), p.text_id.value))
                for _ in range(12):  # so that both are drawn on the same document, and to see that it all can be taken back
                    if contents(p.d) == base:
                        break
                    p.key('ctrl+z')
                same(f'{name}{", with the edit" if between else ""}: the person takes it all back', base, contents(p.d))
            ok('  something is drawn', made[0])
            same('  it is the same as without the edit', *('\n'.join(m).encode() for m in made))


class Hand:
    """The mouse and keys of a person, `pause` seconds between one thing and the next, and nothing asked of KiCad"""

    def __init__(self, p, pause=0.35):
        self.p, self.x, self.pause = p, p.w.x, pause

    def send(self, kind, detail=0, wait=0.01, **at):
        xtest.fake_input(self.x, kind, detail, **at)
        self.x.sync()
        time.sleep(wait)

    def at(self):
        here = self.x.screen().root.query_pointer()
        return here.root_x, here.root_y

    def go(self, x, y, steps=(0.2, 0.4, 0.6, 0.8, 1), wait=0.01):
        """`steps`: which parts of the way are gone"""
        a, b = self.at()
        for s in steps:
            self.send(X.MotionNotify, x=round(a + (x - a) * s), y=round(b + (y - b) * s), wait=wait)
        time.sleep(self.pause)

    def by(self, x, y, **how):
        a, b = self.at()
        self.go(a + x, b + y, **how)

    def down(self):
        self.send(X.ButtonPress, 1)
        time.sleep(min(self.pause, 0.05))  # held for longer without a move, it asks which of the things there is meant

    def up(self):
        self.send(X.ButtonRelease, 1)
        time.sleep(self.pause)

    def click(self, held=lambda: None, button=1, times=1):
        """`held`: called while the button is down"""
        for _ in range(times):
            self.send(X.ButtonPress, button)
            held()
            self.send(X.ButtonRelease, button)
        time.sleep(self.pause)

    def type(self, text):
        for c in text:
            code = self.x.keysym_to_keycode(ord(c))
            shifted = self.x.keycode_to_keysym(code, 0) != ord(c)
            if shifted:
                self.send(X.KeyPress, self.x.keysym_to_keycode(XK.XK_Shift_L))
            self.send(X.KeyPress, code)
            self.send(X.KeyRelease, code)
            if shifted:
                self.send(X.KeyRelease, self.x.keysym_to_keycode(XK.XK_Shift_L))

    def key(self, name):  # not w.key(): that asks KiCad for the focus
        code = self.x.keysym_to_keycode(XK.string_to_keysym(name))
        self.send(X.KeyPress, code)
        self.send(X.KeyRelease, code)
        time.sleep(self.pause)


@contextlib.contextmanager
def stands(w):
    """KiCad's process is stopped for as long: what the person does is there at once when it goes on"""
    os.kill(w.pid, signal.SIGSTOP)
    try:
        time.sleep(0.05)
        yield
    finally:
        os.kill(w.pid, signal.SIGCONT)


@contextlib.contextmanager
def slowed(w, run=0.02, stop=0.06):
    """KiCad's process gets `run` of every `run` + `stop` seconds, the person all of theirs"""
    going = threading.Event()
    going.set()

    def halts():
        while going.is_set():
            os.kill(w.pid, signal.SIGSTOP)
            time.sleep(stop)
            os.kill(w.pid, signal.SIGCONT)
            time.sleep(run)

    thread = threading.Thread(target=halts)
    thread.start()
    try:
        yield
    finally:
        going.clear()
        thread.join()


# Name: (the tool's action, and what the person does; places as in Person.free())
LATE = {
    BOARD: {
        'a via': (DRAW + 'via', ('click', 0), ('go', 4)),
        'two vias': (DRAW + 'via', ('click', 0), ('click', 4), ('go', 5)),
        'a line, ended with Escape': (DRAW + 'line', ('click', 0), ('click', 4), ('key', 'Escape'), ('go', 5)),
        'a straight track': (ROUTE + 'SingleTrack', ('click', 0), ('double', 1), ('go', 4)),
        'a track with a corner': (ROUTE + 'SingleTrack', ('click', 0), ('go', 1), ('double', 5), ('go', 6)),
    },
    SHEET: {
        'a cross': (SDRAW + 'placeNoConnect', ('click', 0), ('go', 4)),
        'two crosses': (SDRAW + 'placeNoConnect', ('click', 0), ('click', 4), ('go', 5)),
        'a wire': (WIRE + 'drawWires', ('click', 0), ('double', 1), ('go', 4)),
        'a wire, then Escape': (WIRE + 'drawWires', ('click', 0), ('double', 1), ('key', 'Escape'), ('go', 4)),
        'a wire, ended with End': (WIRE + 'drawWires', ('click', 0), ('click', 1), ('key', 'End'), ('go', 4)),
    }}


def late(project, title, only=(), **inputs):
    """Clicks count where they were made, whether KiCad follows the person, or does not answer for a moment and they go on, with an agent's
    edit in that moment or without, or goes on while the button is down again, or with an edit between its down and up.
    Not so what is dragged or moved, or begun by a key"""
    with editor(project, title, **inputs) as w:
        p = person(w, title)
        hand = Hand(p)

        def does(pause, held=lambda: None):
            hand.pause = pause
            for what, detail in steps:
                if what == 'key':
                    hand.key(detail)
                else:
                    hand.go(*places[detail])
                    if what != 'go':
                        hand.click(held, times=2 if what == 'double' else 1)

        def while_it_stands():
            with stands(w):
                does(0.03)

        def until_the_last_press():
            presses = [1 for what, _ in steps for _ in range({'click': 1, 'double': 2}.get(what, 0))]

            def held():
                presses.pop()
                if not presses:
                    os.kill(w.pid, signal.SIGCONT)
                    time.sleep(0.3)

            with stands(w):
                does(0.03, held)

        def with_an_edit():
            answer = []
            agent = threading.Thread(target=lambda: (time.sleep(0.1), answer.append(said(p.edit))))
            agent.start()
            while_it_stands()
            agent.join()
            ok('  the edit goes in, or is told what is begun', answer[0] == 'yes' or 'begun' in answer[0], answer)

        def and_rests():
            """The pointer comes in over other places while KiCad stands, clicks, and stays"""
            hand.pause = 0.35
            for what, detail in steps:
                if what == 'key':
                    hand.key(detail)
                elif what != 'go':
                    x, y = places[detail]
                    hand.go(x + 30, y + 20)
                    with stands(w):
                        hand.go(x, y, wait=0.05)
                        hand.click(times=2 if what == 'double' else 1)
                    time.sleep(0.4)

        ways = {'': lambda: does(0.35), ', KiCad stands': while_it_stands, ', KiCad stands and the pointer rests': and_rests, ', KiCad stands until the last press': until_the_last_press,
                ', KiCad stands and an edit comes': with_an_edit,
                ', an edit comes while the button is down': lambda: does(0.35, lambda: said(p.edit))}
        for name, (action, *steps) in LATE[title].items():
            if only and not any(o in name for o in only):
                continue
            made = {}
            for way, do in ways.items():
                p.rest()
                p.select()
                p.look()
                # On the grid: between two of its points a pixel more or less makes a difference
                places = [p.on_screen(at.x, at.y) for at in map(p.place_at, range(9))]
                p.point(*places[6])
                base = contents(p.d)
                p.take(action)
                do()
                time.sleep(1)
                p.rest()
                # Which end of a wire is its first is by chance
                made[way] = sorted(re.sub(r'\(xy [^)]*\)( \(xy [^)]*\))+', lambda m: ' '.join(sorted(re.findall(r'\(xy [^)]*\)', m[0]))), i)
                                   for i in new_in(base, contents(p.d), p.text_id.value))
                taken_back(p, f'{name}{way}', base)
                if way:
                    same('  it is what it is when KiCad follows', *('\n'.join(made[m]).encode() for m in ('', way)))
                else:
                    ok('  something is made', made[way])


def taken_back(p, name, base):
    for _ in range(12):
        if contents(p.d) == base:
            break
        p.key('ctrl+z')
    same(f'{name}: the person takes it all back', base, contents(p.d))


def quick(project, title, only=(), slow=False, often=None, **inputs):
    """What the person's quick hands do while KiCad is at work on what they did just before: no stop, and no agent. `slow`: other scenes, see slow()"""
    with editor(project, title, **inputs) as w:
        p = person(w, title)
        hand = Hand(p, 0)

        def went():
            """How far the part has gone, in mm; None if it is gone"""
            try:
                now = p.d.get_items_by_id(p.found[0].id)[0]
            except ApiError:
                return None
            return complex(now.position.x - p.found[0].position.x, now.position.y - p.found[0].position.y) / MM

        def over(select=True, beside=(12, 14 if title == BOARD else 5)):
            """`beside` the middle of the part, by more than the grid"""
            if select:
                p.select(p.found[0])
            p.point(p.found[1][0] + beside[0], p.found[1][1] + beside[1])
            time.sleep(0.4)

        def at_rest():
            """Until nothing has changed for 1.2 s: a busy KiCad takes longer to get to all of it. What is judged is how it ends"""
            end, was, since = time.time() + 15, None, time.time()
            while time.time() < min(end, since + 1.2):
                now = went(), p.busy_with(), p.dialogs(), len(p.d.get_selection())
                if now != was:
                    was, since = now, time.time()
                time.sleep(0.1)

        def scene(name, before, do, judge, times=2):
            if only and not any(o in name for o in only):
                return
            for n in range(often or times):
                p.rest()
                p.select()
                p.look()
                base = contents(p.d)
                before()
                do()
                at_rest()
                good, info = judge()
                for window_title in p.dialogs():
                    p.w.key('Escape', window_title)
                    time.sleep(0.5)
                p.rest()
                ok(f'{name}, {n + 1}', good, info)
                taken_back(p, '  then', base)

        def by_hand():
            """Small steps, then larger ones, for a second"""
            hand.down()
            hand.by(150, -100, steps=(0.01, 0.03, 0.06, *(i / 40 for i in range(4, 41))), wait=0.03)
            time.sleep(0.4)
            hand.up()

        boxes = []
        def around():
            p.point(p.found[1][0] - 60, p.found[1][1] - 60)

        def box(steps, wait):
            def do():
                hand.pause = 0.4
                hand.down()
                hand.by(120, 120, steps=steps, wait=wait)
                hand.up()
                hand.pause = 0
            return do

        def selected():
            boxes.append(sorted(str(i.id) for i in p.d.get_selection()))
            return boxes[-1] == boxes[0] and boxes[0], [len(b) for b in boxes]

        def moved_by(gap, *then):
            def do():
                hand.key('m')
                time.sleep(gap)
                for step in then:
                    step()
            return do

        def moves(while_slow=None):
            """It stays where it is until the person moves it: by nothing, or a step of the grid. On a board, where a part off the grid is put on it, as at leisure"""
            for name, steps, *then in ('a click', 0, hand.click), ('an arrow and Return', 1, lambda: hand.key('Right'), lambda: time.sleep(0.6), lambda: hand.key('Return')), \
                    ('two arrows and Return', 1 - 1j, lambda: hand.key('Right'), lambda: hand.key('Up'), lambda: time.sleep(0.6), lambda: hand.key('Return')):
                leisure = [] if title == BOARD else [1.27 * steps]

                def as_at_leisure():
                    leisure.append(went())
                    return leisure[-1] is not None and abs(leisure[-1] - leisure[0]) < 0.01 and abs(leisure[0]) < 6, leisure

                for gap in 1.5, 0, 0.1, 0.2, 0.4:
                    do = moved_by(gap, *then)
                    if while_slow and gap < 1:
                        scene(f'move, and {name} {gap} s later while KiCad is slow', over, while_slow(do), as_at_leisure, 1)
                    else:
                        scene(f'move, and {name} {gap} s later', over, do, as_at_leisure, 1)
            scene('move, the pointer goes on and a click', over, moved_by(1.5, lambda: hand.by(150, -100), lambda: time.sleep(0.4), hand.click),
                  lambda: ((d := went()) is not None and d.real > 10 and d.imag < -5, d), 1)

        small = (0.02, 0.05, 0.1, *(i / 20 for i in range(4, 21)))

        if slow:
            left, _, right, _ = CANVAS[title]

            def all_the_way():
                """The part lies as far from where it was as the pointer went, give or take what it was taken hold of by: a pin, at leisure"""
                way = complex(150, -100) * p.view().visible_area.size.x_nm / (right - left) / MM
                return (d := went()) is not None and abs(d - way) < 0.3 * abs(way), (d, way)

            def while_slow(do):
                def slowly():
                    with slowed(w):
                        do()
                        time.sleep(3)
                return slowly

            def while_it_stands(do):
                """And the person has gone on when it does"""
                def late():
                    with stands(w):
                        do()
                        hand.by(-60, 90)
                return late

            def click_and_stop():
                """KiCad knows of the press, and is at work until long after the release"""
                hand.send(X.ButtonPress, 1, wait=0.15)
                with stands(w):
                    hand.up()
                    time.sleep(0.8)

            chosen = []
            def taken():
                """The same as by a click at leisure, and no menu asks which of the things there is meant"""
                chosen.append(sorted(str(i.id) for i in p.d.get_selection()))
                return chosen[-1] == chosen[0] and chosen[0] and not p.busy_with(), (chosen, p.busy_with())

            on_it = lambda: over(False, (12, 14) if title == BOARD else (0, 0))
            scene('a click at leisure', on_it, hand.click, taken)
            scene('a click, and KiCad stands before its end', on_it, click_and_stop, taken)
            for name, way in ('at leisure', lambda do: do), ('while KiCad is slow', while_slow), ('while KiCad stands', while_it_stands):
                scene(f'a drag {name}', over, way(by_hand), all_the_way)
                scene(f'a box {name}', around, way(box(small, 0.03)), selected)
            moves(while_slow)
            return

        moves()

        def dragged_then(pause, *then):
            def do():
                hand.pause = pause
                hand.down()
                hand.by(150, -100, steps=(0.3, 0.6, 1))
                for step in then:
                    step()
                hand.pause = 0
            return do

        for pause in 0, 0.05, 0.15:
            scene(f'a drag, Escape {pause} s later, then the button up', over, dragged_then(pause, lambda: hand.key('Escape'), hand.up), lambda: (went() == 0, went()))

        scene('a drag that begins with small steps', over, by_hand, lambda: ((d := went()) is not None and d.real > 10 and d.imag < -5, d), 2)

        scene('a box drawn slowly', around, box([i / 20 for i in range(1, 21)], 0.05), selected, 1)
        scene('a box that begins with small steps', around, box(small, 0.03), selected)

        def ended_by(key, press, *way):
            """A key ends what is dragged while the button is down, and then the button comes up where it is"""
            def before():
                ended[:] = [contents(p.d)]
                press()

            def do():
                hand.pause = 0.4
                hand.down()
                hand.by(*way, steps=(0.3, 0.6, 1))
                hand.key(key)
                at_rest()
                ended.append(state())
                hand.up()
                hand.pause = 0
            return before, do

        def state():
            return {'selected': sorted(str(i.id) for i in p.d.get_selection()), 'drawn': contents(p.d), 'begun': p.busy_with()}

        def only_the_key(steps):
            """The release changes neither what is selected nor what is drawn, and makes no step to undo"""
            def judge():
                (base, was), now, back = ended, state(), [went()]
                while contents(p.d) != base and len(back) < 6:
                    p.key('ctrl+z')
                    back.append(went())
                return was == now and was['drawn'] != base and len(back) - 1 == steps, {
                    'others': [k for k in was if was[k] != now[k]], 'begun': was['begun'], 'something was done': was['drawn'] != base, 'step by step back': back}
            return judge

        def on_a_track():
            """The middle of the longest one that lies level"""
            t = max((t for t in p.d.get_tracks() if t.start.y == t.end.y), key=lambda t: abs(t.start.x - t.end.x))
            p.select(t)
            p.point(*p.on_screen((t.start.x + t.end.x) / 2, t.start.y))
            time.sleep(0.4)

        ended = []
        scene('a part is dragged, Return, then the button up', *ended_by('Return', over, 150, -100), only_the_key(1))
        # The move is a step of its own
        scene('a part is dragged, Delete, then the button up', *ended_by('Delete', over, 150, -100), only_the_key(2))
        scene('a box is drawn, Return, which is not for it, then the button up', *ended_by('Return', around, 120, 120), selected)
        if title == BOARD:
            scene('a track is dragged, Return, then the button up', *ended_by('Return', on_a_track, 0, 30), only_the_key(1))

        vias = []
        def in_hand():
            p.point(*p.on_screen((at := p.place_at(4)).x, at.y))
            vias[:] = [p.place_at(4), {i.id.value for i in items()}]
            p.take(DRAW + 'via' if title == BOARD else SDRAW + 'placeNoConnect')
            time.sleep(0.4)

        def items():
            return p.d.get_vias() if title == BOARD else p.d.get_items(types=[KiCadObjectType.KOT_SCH_NO_CONNECT])

        def placed():
            new = [i.position for i in items() if i.id.value not in vias[1]]
            off = [abs(complex(at.x - vias[0].x, at.y - vias[0].y)) / MM for at in new]
            return len(off) == 1 and off[0] <= 3, off

        def turned(gap):
            def do():
                hand.click(button=4)
                time.sleep(gap)
                hand.click()
            return do

        for gap in 0, 0.05, 0.2:
            scene(f'the wheel, and a click {gap} s later', in_hand, turned(gap), placed, 2)

        def on_it():
            p.key('Home')  # the wheel has turned
            p.look()
            over(False, (12, 14) if title == BOARD else (0, 0))

        def opened():
            hand.click(times=2)
            hand.key('Delete')

        def opened_late():
            with stands(w):
                opened()

        def still_there():
            end = time.time() + 10  # a busy KiCad takes its time to open it
            while not (shown := p.dialogs()) and time.time() < end:
                time.sleep(0.1)
            return bool(shown) and went() == 0, (shown, went())

        scene('a double click, then Delete, which is not for the part', on_it, opened, still_there, 2)
        scene('the same while KiCad stands', on_it, opened_late, lambda: (went() == 0, went()), 2)


def waits(project, title, only=()):
    """An edit lets the person's hand go first, half a second at most, so that a click does not meet a KiCad that is at work. Reads
    don't wait, unless they come behind such an edit"""
    with editor(project, title) as w:
        p = person(w, title)
        hand = Hand(p, 0)
        going = threading.Event()

        def timed(call):
            start = time.time()
            answer = said(call)
            return time.time() - start if answer == 'yes' else 99

        def moves():
            while going.is_set():
                hand.by(30, 0, wait=0.02)
                hand.by(-30, 0, wait=0.02)

        def while_moving(call):
            going.set()
            person = threading.Thread(target=moves)
            person.start()
            time.sleep(0.5)
            try:
                return timed(call)
            finally:
                going.clear()
                person.join()

        p.point(*p.free(4))
        ok('an edit goes in at once', (t := timed(p.edit)) < 0.7, t)
        ok('  also if the pointer moves without a tool', (t := while_moving(p.edit)) < 0.7, t)
        p.take(DRAW + 'line' if title == BOARD else WIRE + 'drawWires')
        time.sleep(1)
        ok('  and under a tool while the hand rests', (t := timed(p.edit)) < 0.7, t)
        ok('it waits while the hand moves with a tool on, for half a second', 0.5 < (t := while_moving(p.edit)) < 1.3, t)
        ok('  the next one does not', (t := while_moving(p.edit)) < 0.7, t)
        time.sleep(3.2)
        ok('a read does not wait', (t := while_moving(p.read)) < 0.7, t)
        p.rest()
        time.sleep(3.2)
        p.point(*p.free(0))
        hand.down()
        hand.by(60, 60)
        release = threading.Timer(0.3, lambda: hand.send(X.ButtonRelease, 1))
        release.start()
        ok('it waits for the button to come up', 0.3 < (t := timed(p.edit)) < 0.9, t)
        release.join()


def symbol_editor(project):
    """A pin of a symbol in its editor, moved by key: a click leaves it where it is, and arrow keys with Return at once count in full"""
    with window(project, SCH) as w:
        k = w.client(60000)
        library, _ = own_library(os.path.dirname(w.project))
        k.wait_for_libraries()
        k.open_editor(SYMBOL)
        k.open_library_item(library, 'LED', DocumentType.DOCTYPE_SYMBOL)
        time.sleep(1.5)
        d, title, hand = k.get_symbol(), 'Symbol Editor', Hand(types.SimpleNamespace(w=w), 0)
        w.focus(title)
        pins = lambda: {i.id.value: complex(i.position.x, i.position.y) / MM for i in d.get_items(types=[KiCadObjectType.KOT_SCH_PIN])}
        (pin, at), *_ = (base := pins()).items()
        left, top, right, bottom = 293, 113, 1244, 652  # its canvas, in a new window
        area = d.get_view().visible_area
        x, y = (round(a + (c * MM - b) * (right - left) / area.size.x_nm) for a, b, c in ((left, area.position.x_nm, at.real), (top, area.position.y_nm, at.imag)))
        for name, wanted, *keys in ('a click', 0), ('an arrow and Return', 1.27, 'Right', 'Return'), ('two arrows and Return', 1.27 - 1.27j, 'Right', 'Up', 'Return'):
            for beside in ((0, 0), (5, 3), (-7, 4)) * (1 if len(keys) < 3 else 4):  # a step was lost in one of four, on a quick host in none
                hand.go(left + 30, bottom - 30)
                hand.click()
                hand.key('Escape')
                time.sleep(0.4)
                hand.go(x + beside[0], y + beside[1])
                time.sleep(0.4)
                hand.key('m')
                time.sleep(0.8)
                for key in keys:
                    hand.key(key)
                if not keys:
                    hand.click()
                time.sleep(0.8)
                went = pins()[pin] - at
                ok(f'move, and {name}, the pointer {beside} beside the pin', abs(went - wanted) < 0.01, went)
                for _ in range(3):
                    if pins() != base:
                        w.key('ctrl+z', title)
                        time.sleep(0.5)


def late_without_warp(project, title):
    late(project, title, warp_mouse_on_move=False)


def quick_without_warp(project, title):
    quick(project, title, warp_mouse_on_move=False)


def slow(project, title, only=(), often=None):
    """What the person drags and boxes counts in full, from where the button went down to where it came up, however late KiCad gets to it"""
    quick(project, title, only, slow=True, often=often)


def slow_without_warp(project, title):
    quick(project, title, slow=True, warp_mouse_on_move=False)


def notice(project, title, only=()):
    """An agent that waits for the person is told of in the status bar, without a window and without the focus, and only as long as it waits"""
    with editor(project, title) as w:
        p = person(w, title)

        def bar():
            time.sleep(0.4)
            w.shot(out := f'{w.dir}/bar.png')
            return Image.open(out).crop((0, 1057, 640, 1080))

        def tries(seconds):
            """As `kc` does. The answer to the last"""
            end = time.time() + seconds
            while (answer := said(p.edit)) != 'yes' and time.time() < end:
                time.sleep(0.2)
            return answer

        tool, begin = (DRAW + 'line', clicks(0)) if title == BOARD else (WIRE + 'drawWires', clicks(0))
        p.take(tool)
        begin(p)
        empty, windows = bar(), w.windows()
        said(p.edit)
        ok('one refusal is not told of', bar() == empty)
        ok('refused as long as it is begun', tries(2.5) != 'yes')
        told = bar()
        if os.environ.get('SHOTS'):
            w.shot(f'{os.environ["SHOTS"]}/notice-{title[:3]}.png')
        ok('  the status bar says so', told != empty)
        ok('  no window came up', w.windows() == windows)
        ok('  the tool goes on as it was', p.tool() == tool and p.busy_with())
        time.sleep(3.2)
        ok('the agent has given up: it is gone', bar() == empty)
        tries(2.5)
        p.key('Escape')
        ok('the person is done: the edit goes in', tries(6) == 'yes')
        ok('  and it is gone at once', bar() == empty)


def freed(project, title, only=()):
    """What the pointer is on is made by the client, taken back by it and freed by its next edit, under a tool that has marked it"""
    overwrite_freed()
    with editor(project, title) as w:
        p = person(w, title)
        for name in ('delete tool', 'zone', 'track', 'dimension') if title == BOARD else ('delete tool', 'wire', 'label'):
            action = next(a for n, a, *_ in TOOLS[title] if n == name)
            p.rest()
            p.take(action)
            text = p.d.get_items_by_id(p.text_id)[0]
            text.proto.id.CopyFrom(new_id())
            text.position = p.place_at(4)
            step = new_id()
            made = p.d.apply_edits([p.d.create_command([text])], 'client', id=step)
            for _ in range(3):  # over it, and into its snapping points
                p.point(*p.free(4))
                p.point(p.free(4)[0] + 4, p.free(4)[1])
            p.d.undo_commit(Commit(step))
            answer = said(p.edit)  # the list for redo goes, and the text with it
            for i in 4, 0, 4, 8:
                p.point(*p.free(i))
            ok(f'{name}: freed under the pointer, KiCad lives and the tool is on', made.changed and answer == 'yes' and p.tool() == action, f'{answer} {p.tool()}')
        p.rest()


def in_a_box(project, title, only=()):
    """What a tool makes can begin while a selection box is open: by key, by a click if the box's release was missed.
    Given up it is freed, and must not stay selected"""
    overwrite_freed()
    with editor(project, title) as w:
        p = person(w, title)
        hand = Hand(p, 0.1)
        Image.new('RGB', (32, 32), 'red').save(picture := f'{w.dir}/i.png')
        picks = lambda: (w.wait(p.dialogs, 'Choose Image'), time.sleep(1), hand.type(picture), time.sleep(1), hand.key('Return'))
        names = lambda: (w.wait(p.dialogs, 'Label'), time.sleep(0.5), hand.type('l1'), hand.key('Return'))

        def box():
            hand.go(*p.free(0))
            hand.down()
            hand.go(*p.free(1))

        def middle():
            """A part of the canvas in the box"""
            time.sleep(0.5)
            w.shot(out := f'{w.dir}/box.png')
            (a, b), (c, d) = p.free(0), p.free(1)
            x, y = (a + c) // 2, (b + d) // 2
            return Image.open(out).crop((x - 8, y - 3, x + 8, y + 3)).tobytes()

        def given_up(name):
            w.wait(p.busy_with, name, 10)
            hand.key('Escape')
            time.sleep(0.4)
            hand.up()
            p.point(*p.free(4))
            ok(f'{name}, given up: KiCad lives and has nothing selected', said(p.read) == 'yes' and not p.d.get_selection())
            p.rest()
            same('  nothing of it is left', base, contents(p.d))

        for name, action, then in [('picture', PICTURE[title], picks)] + ([] if title == BOARD else [
                ('wire', WIRE + 'drawWires', None), ('line', WIRE + 'drawLines', None), ('label', SDRAW + 'placeLabel', names)]):
            if only and name not in only:
                continue
            p.rest()
            p.select()
            base = contents(p.d)
            p.point(*p.free(6))
            p.take(action)
            box()
            hand.key('Return')
            if then:
                then()
            given_up(f'{name}, begun in a box by Return')

        if only and 'focus' not in only:
            return
        p.rest()
        p.select()
        base = contents(p.d)
        for name, action in (('line', DRAW + 'line'),) if title == BOARD else (('wire', WIRE + 'drawWires'), ('bus', WIRE + 'drawBuses')):
            p.point(*p.free(6))
            empty = middle()
            p.take(action)
            box()
            w.focus('KiCad 11')  # the project manager
            time.sleep(0.5)
            hand.up()
            w.focus(title)
            time.sleep(0.5)
            hand.go(*p.free(4))
            hand.click()
            ok('a click after another window took the focus from a box ends it', middle() == empty)
            hand.go(*p.free(5))
            given_up(f'{name}, begun by a click after another window took the focus from a box')


def overwrite_freed():
    if 'ASAN_OPTIONS' not in os.environ:  # a dangling pointer is to end KiCad, not to pass
        os.environ |= {'GLIBC_TUNABLES': 'glibc.malloc.check=3:glibc.malloc.perturb=165', 'LD_PRELOAD': 'libc_malloc_debug.so.0'}


def chance(project, title, only=(), seeds=range(4), steps=120):
    """A person who takes up tools, points, clicks, undoes, and a client who changes, deletes and drops what is under their pointer, in
    random order, with freed memory overwritten: KiCad lives, and the document is whole"""
    overwrite_freed()
    for seed in seeds:
        dice, story = random.Random(seed), []
        with editor(project, title) as w:
            p = person(w, title)
            d, board = p.d, title == BOARD
            names = [n for n, action, *_ in TOOLS[title] if action and 'dialog' not in n and n not in ('footprint', 'barcode', 'symbol', 'power symbol', 'symbol chooser')
                     and (not only or n in only)]
            tools = {n: action for n, action, *_ in TOOLS[title]}
            shift = MM if board else 1270000

            def items():
                found = [*d.get_footprints(), *d.get_tracks()] if board else [*d.get_symbols(), *d.get_labels(), *d.get_lines()]
                return sorted(found, key=lambda i: i.id.value)

            def place(item):
                at = item.position if hasattr(item, 'position') else (item.start + item.end) * 0.5
                return p.on_screen(at.x, at.y)

            here = [None]

            def hover():
                here[0] = dice.choice(items())
                p.point(*place(here[0]))

            def target():
                """Mostly what is under the pointer"""
                if here[0] is not None and dice.random() < 0.7:
                    return d.get_items_by_id(here[0].id)[0]
                return dice.choice(items())

            def moved(item):
                if hasattr(item, 'position'):
                    item.position = Vector2.from_xy(item.position.x + shift, item.position.y)
                else:
                    item.start, item.end = (Vector2.from_xy(q.x + shift, q.y) for q in (item.start, item.end))
                return item

            def dropped():
                """In a commit that is dropped, which frees what it made"""
                c = d.begin_commit()
                try:
                    d.remove_items([target()])
                    d.update_items(moved(target()))
                finally:
                    d.drop_commit(c)

            person_does = [('takes', lambda: p.key(KEYS[title][tools[n := dice.choice(names)]].lower()) or n), ('points', hover), ('points', hover), ('points', hover),
                           ('clicks', lambda: w.click(*place(target()))), ('clicks beside', lambda: w.click(*p.free(dice.randrange(9)))),
                           ('escapes', lambda: w.key('Escape', title)), ('undoes', lambda: w.key('ctrl+z', title)), ('redoes', lambda: w.key('ctrl+y', title))]
            client_does = [('changes', lambda: d.apply_edits([d.update_command([moved(target())])], 'client')),
                           ('deletes', lambda: d.apply_edits([d.remove_command([target().id])], 'client')),
                           ('deletes', lambda: d.apply_edits([d.remove_command([target().id])], 'client')),
                           ('drops', dropped), ('reads', d.get_as_string)]
            refused = 0
            try:
                for _ in range(steps):
                    for title_ in p.dialogs():
                        w.key('Escape', title_)
                        time.sleep(0.3)
                    who, (what, do) = dice.choice((('person', dice.choice(person_does)), ('client', dice.choice(client_does))))
                    story.append(f'{who} {what}')
                    try:
                        told = do()
                        story[-1] += f' {told}' if isinstance(told, str) and len(told) < 30 else ''
                    except (ApiError, StopIteration, IndexError) as e:
                        refused += 1
                        story[-1] += f' ({str(e)[:60]})'
                    time.sleep(dice.choice((0, 0.05, 0.2)))
                p.rest()
                ok(f'{seed}: {steps} steps, the document is whole', len(d.get_as_string()) > 1000 and said(p.read) == 'yes')
                note(f'{refused} refused')
            except Exception as e:
                ok(f'{seed}: KiCad answers', False, f'{type(e).__name__}: {str(e)[:100]}')
                note('; '.join(story[-25:]))


def new_in(base, after, but):
    """The items that are in `after` only, without their ids, and not that with the id `but`"""
    items = lambda text: re.split(r'\n(?=\t\()', text.decode())
    had = set(items(base))
    return sorted(re.sub('"[0-9a-f-]{36}"', '', i) for i in items(after) if i not in had and but not in i)


if __name__ == '__main__':
    project = f'{REPO}/kicad/demos/pic_programmer/pic_programmer.kicad_pro'
    what = {'table': table, 'tools': tools, 'drawn': drawn, 'chance': chance, 'notice': notice, 'freed': freed, 'late': late, 'quick': quick, 'slow': slow, 'waits': waits, 'box': in_a_box}[arguments.check]
    for title in {'board': [BOARD], 'schematic': [SHEET]}.get(arguments.editor, [BOARD, SHEET]):
        what(project, title, only=arguments.only or (), **({'often': arguments.times} if arguments.times else {}))
