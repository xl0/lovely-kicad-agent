#!/usr/bin/python3
"""Does what an agent does take the keyboard, the front or the pointer from the person?

    focus.py [--build DIR] [--only WORD...] [--desk notes|canvas|schematic|follow|board|minimised]...

Every kind of request, one by one, in a KiCad with windows in a bed, beside a window of another program; a table of which one
disturbs what. DIR: an install (default dist/lovely-kicad). The checks `window-focus-*` of check.py run the same.

Watched: which window is active, their order, minimised or asking for attention (_NET_WM_STATE, urgency), who has the X input
focus, where the pointer is and whether it is grabbed; windows that come up for a moment; and every request of a program to be activated, whatever the window
manager makes of it: where that is "asks for attention" instead of a raise (GNOME, Wayland), the request is the fault.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--build')
    p.add_argument('--only', nargs='+')
    p.add_argument('--desk', action='append')
    arguments = p.parse_args()
    if arguments.build:
        os.environ['KICAD_AGENT_PREFIX'] = os.path.abspath(arguments.build)

from support import REPO, ApiError, bed, ok, part  # first: it finds kipy

from changes import shifted
from windows import FOOTPRINT, MM, PCB, SCH, SYMBOL, TO_BOARD, TO_SHEET, window
from Xlib import X, XK, Xutil, display, error
from Xlib.ext import xtest
from Xlib.protocol import event
from kipy.proto.board import board_types_pb2 as bt
from kipy.proto.common.types import DocumentType

BOARD, SHEET, NOTES = 'PCB Editor', 'Schematic Editor', 'Notes'
SETTLE = 1.0  # KiCad does things later too, when it is idle


def desk(project, *editors, follow=False, **settings):
    """window(), with the pointer as KiCad has it by default: it jumps when something is moved or zoomed. `follow`: the setting that
    the editor whose canvas the pointer is on is raised"""
    plain = bed.settings

    def as_shipped(directory, version, *more):
        plain(directory, version, *more)
        with open(path := f'{directory}/{version}/kicad_common.json') as f:
            common = json.load(f)
        common['input'] = {'focus_follow_sch_pcb': follow}
        with open(path, 'w') as f:
            json.dump(common, f)

    bed.settings = as_shipped
    try:
        w = window(project, *editors, **settings)
    finally:
        bed.settings = plain
    return w


class Watch:
    """The person's desk: what is where, and who asked for the front since the last look. With a window of another program."""

    def __init__(self, w):
        self.w, self.x = w, display.Display(w.display)
        self.root, self.asked = self.x.screen().root, []
        self.notes = self.root.create_window(1000, 330, 900, 700, 0, X.CopyFromParent, X.InputOutput, background_pixel=0xffffcc,
                                             event_mask=X.KeyPressMask)
        self.notes.set_wm_name(NOTES)
        self.notes.change_property(self.atom('_NET_WM_NAME'), self.atom('UTF8_STRING'), 8, NOTES.encode())
        self.notes.set_wm_normal_hints(flags=Xutil.USPosition | Xutil.USSize, x=1000, y=330, width=900, height=700)
        self.notes.set_wm_hints(flags=Xutil.InputHint, input=1)
        self.notes.map()
        self.x.sync()
        self.events = display.Display(w.display)
        self.events.screen().root.change_attributes(event_mask=X.SubstructureNotifyMask)
        self.events.sync()
        w.wait(lambda: NOTES in w.titles(), 'the other window')
        self.seen, self.lock = {}, threading.Lock()
        threading.Thread(target=self.passing, daemon=True).start()

    def passing(self):
        """Notes the windows that are there, however shortly: {title: in front of the active one}"""
        eyes = display.Display(self.w.display)
        root, name = eyes.screen().root, eyes.intern_atom('_NET_WM_NAME')
        known = {}
        while True:
            try:
                order = [int(i) for i in root.get_full_property(eyes.intern_atom('_NET_CLIENT_LIST_STACKING'), 0).value]
                for i in order:
                    if i not in known:
                        title = eyes.create_resource_object('window', i).get_full_property(name, 0)
                        known[i] = title.value.decode(errors='replace') if title else f'{i:#x}'
                        with self.lock:
                            self.seen[known[i]] = True
            except error.BadWindow:
                pass
            except Exception:  # the bed goes down
                return
            time.sleep(0.02)

    def atom(self, name):
        return self.x.intern_atom(name)

    def property(self, window, name):
        try:
            found = window.get_full_property(self.atom(name), 0)
        except error.BadWindow:
            return []
        return list(found.value) if found and found.format else []

    def name(self, i):
        """Of a window by its id, without what changes in a title"""
        if not i:
            return None
        window = self.x.create_resource_object('window', i)
        for _ in range(4):  # the input focus may be on a child
            try:
                title = window.get_full_property(self.atom('_NET_WM_NAME'), 0)
                if title:
                    title = title.value.decode(errors='replace')
                    return next((n for n in (BOARD, SHEET, 'Symbol Editor', 'Footprint Editor', NOTES) if n in title), title)
                window = window.query_tree().parent
            except (error.BadWindow, AttributeError):
                return '(gone)'
            if not window:
                break
        return f'{i:#x}'

    def requests(self):
        """What programs asked the window manager since the last call"""
        self.events.sync()
        while self.events.pending_events():
            e = self.events.next_event()
            if e.type & 0x7f != X.ClientMessage:
                continue
            kind = self.x.get_atom_name(e.client_type)
            data = e.data[1]
            if kind == '_NET_ACTIVE_WINDOW' and data[0] != 2:  # 2: a pager, that is, the test itself
                self.asked.append(f'{self.name(e.window.id)} asks to be activated')
            elif kind == '_NET_WM_STATE' and data[3] != 2:
                changes = [self.x.get_atom_name(a) for a in data[1:3] if a]
                if set(changes) & {'_NET_WM_STATE_ABOVE', '_NET_WM_STATE_DEMANDS_ATTENTION'}:
                    self.asked.append(f'{self.name(e.window.id)} asks for {changes}')
        asked, self.asked = self.asked, []
        return asked

    def look(self):
        pointer = self.root.query_pointer()
        order = self.property(self.root, '_NET_CLIENT_LIST_STACKING')
        states = {}
        for i in order:
            window = self.x.create_resource_object('window', i)
            state = [self.x.get_atom_name(a).removeprefix('_NET_WM_STATE_') for a in self.property(window, '_NET_WM_STATE')]
            try:
                hints = window.get_wm_hints()
            except error.BadWindow:
                continue
            urgent = ['URGENT'] if hints and hints.flags & 256 else []
            states[self.name(i)] = [s for s in state + urgent if s in ('HIDDEN', 'DEMANDS_ATTENTION', 'URGENT', 'ABOVE')]
        focus = self.x.get_input_focus().focus
        return {'active': self.name((self.property(self.root, '_NET_ACTIVE_WINDOW') or [0])[0]), 'order': [self.name(i) for i in order],
                'state': states, 'keyboard': self.name(focus.id) if hasattr(focus, 'id') else str(focus),
                'pointer': (pointer.root_x, pointer.root_y)}

    def grabbed(self):
        """Asked last, as asking is felt by the program under the pointer"""
        got = self.root.grab_pointer(False, 0, X.GrabModeAsync, X.GrabModeAsync, 0, 0, X.CurrentTime)
        self.x.ungrab_pointer(X.CurrentTime)
        self.x.sync()
        return got == X.AlreadyGrabbed

    def ask(self, window, message, *data):
        self.w._ask(self.w._find(window), message, *data)

    def arrange(self, desk):
        """notes: the other program's window in front of both editors, with the pointer in it. canvas: the pointer on the canvas of
        the editor behind it. board, schematic: the person works in that editor; follow: with that setting. minimised: both editors are"""
        editors = [title for title in (SHEET, BOARD) if any(title in t for t in self.w.titles())]
        for title in editors:
            self.ask(title, '_NET_ACTIVE_WINDOW', 2)
        if desk == 'minimised':
            for title in editors:
                self.iconify(title)
        front = {'board': BOARD, 'schematic': SHEET, 'follow': SHEET}.get(desk)
        front = front if front in editors else NOTES
        x, y = (1450, 700) if desk in ('notes', 'minimised') else (600, 500)
        xtest.fake_input(self.x, X.MotionNotify, x=x, y=y)
        self.x.sync()
        self.ask(front, '_NET_ACTIVE_WINDOW', 2)
        time.sleep(0.4)
        if desk == 'follow':  # the editor that the pointer left asks for the front once more, some time later
            time.sleep(2)
            self.ask(front, '_NET_ACTIVE_WINDOW', 2)
        self.requests()
        with self.lock:
            self.seen.clear()

    def iconify(self, title):
        window = self.w._find(title)
        self.root.send_event(event.ClientMessage(window=window, client_type=self.atom('WM_CHANGE_STATE'), data=(32, [Xutil.IconicState, 0, 0, 0, 0])),
                             event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        self.x.sync()
        time.sleep(0.3)

    def disturbed(self, before, new=(), closed=()):
        """What is not as it was. `new`: windows the call was to open, `closed`: and to close"""
        found = self.requests()
        now = self.look()
        order = [n for n in now['order'] if n in before['order']]
        for what, was, is_ in [(k, before[k], now[k]) for k in ('active', 'keyboard', 'pointer') if before[k] not in closed] + [('order', [n for n in before['order'] if n in now['order']], order)]:
            if was != is_:
                found.append(f'{what}: {was} -> {is_}')
        found += [f'{n} is gone' for n in before['order'] if n not in now['order'] and n not in closed]
        for name, state in now['state'].items():
            if name in before['state'] and state != before['state'][name]:
                found.append(f'{name}: {before["state"][name]} -> {state}')
            elif name not in before['state']:
                if name not in new:
                    found.append(f'a new window: {name}')
                elif now['order'].index(name) > now['order'].index(before['active']):
                    found.append(f'{name} opened in front')
        with self.lock:
            passing = [t for t in self.seen if not any(n in t for n in new) and not any(f'a new window: {t}' == f for f in found)]
        passing = [t for t in passing if not t.startswith('Load ')]  # a document is read, which may take long
        if passing:
            found.append(f'for a moment: {passing}')
        if self.grabbed():
            found.append('the pointer is grabbed')
        return found


class Agent:
    """What an agent can do, each a method; the docstring says it. In the order of `ALL`"""

    def __init__(self, w):
        self.w, self.k = w, w.kicad
        self.b, self.s = w.kicad.get_board(), w.kicad.get_schematic()
        self.directory = os.path.dirname(w.project)

    def kc(self, *arguments, code=None):
        r = subprocess.run([f'{REPO}/skills/kicad/scripts/kc', '-p', self.w.project, *arguments], input=code, env=self.w.env(),
                           capture_output=True, text=True, timeout=300)
        if r.returncode not in (0, 1) or 'Traceback' in r.stderr or r.stderr.startswith('kc: ') or '\nkc: ' in r.stderr:
            told = [line for line in r.stderr.splitlines() if line.startswith('kc: ')]
            raise RuntimeError(f'kc {" ".join(arguments)}: exit code {r.returncode}, {told or (r.stderr or r.stdout)[-600:]}')
        return r.stdout

    def sheet(self, i):
        return self.s.for_sheet(list(self.s.iter_sheets())[i])

    def raw(self, i):
        """An edit, begun and pushed as a commit"""
        c = i.begin_commit()
        i.update_items(shifted((i.get_footprints() if i is self.b else i.get_symbols())[0], 2540000))
        i.push_commit(c, 'x')
        return c


    def outside(self, name, document=None):
        """Another program writes a file of the project. `document`: until its editor has read it"""
        path = f'{self.directory}/{name}' if not name.startswith('.') else self.w.project.removesuffix('.kicad_pro') + name
        mark = document and document.get_changes_since('').now
        with open(path) as f:
            text = f.read()
        with open(path, 'w') as f:
            f.write(re.sub(r'("clearance": 0\.\d+)', r'\g<1>1', text, count=1) if name == '.kicad_pro' else text + '\n')
        end = time.time() + 15
        while document and document.get_changes_since(mark).complete:
            if time.time() > end:
                raise RuntimeError(f'{name} is not read anew')
            time.sleep(0.2)
        time.sleep(0 if document else 4)


def requests_of(a):
    """[(name, call, windows it is to open; of CloseEditor, to close)]"""
    k, b, s, kc = a.k, a.b, a.s, a.kc
    py = lambda code: lambda: kc('py', code=code)
    call = lambda *words: lambda: kc(*words)
    out = tempfile.mkdtemp(prefix='focus-', dir=a.w.dir)
    footprint, symbol = b.get_footprints()[0], a.sheet(0).get_symbols()[0]
    below = a.sheet(1).get_symbols()[0]
    net = next(n.name for n in b.get_nets() if n.name == 'GND')
    commits = {}

    def commit(d, name):
        def run():
            commits[name] = a.raw(d)
        return run

    return [
        ('kc status', call('status')),
        ('kc start', call('start')),
        ('kc selection', call('selection')),
        ('kc show U1 GND', call('show', 'U1', 'GND')),
        ('kc show, part on another sheet', call('show', 'U5')),
        ('kc show, back', call('show', 'U1')),
        ('kc highlight', call('highlight', 'GND')),
        ('kc highlight --off', call('highlight', '--off')),
        ('kc look', call('look')),
        ('kc look U1', call('look', 'U1', '-o', f'{out}/a.png')),
        ('kc look --sch --all', call('look', '--sch', '--all', '-o', f'{out}/b.png')),
        ('kc look --side back', call('look', '--side', 'back', '-o', f'{out}/c.png')),
        ('kc py: schematic, place, wire, power', py("with sch.edit('x', sheet=1) as e:\n    c = e.place('Device:C', at=(50.8, 50.8), value='100n')\n    e.power('GND', c.pin(2))\n    e.wire(c.pin(1), (60.96, 40.64))")),
        ('kc undo', call('undo')),
        ('kc redo', call('redo')),
        ('kc py: schematic, move with its wires', py("with sch.edit('x') as e: e.move('U1', by=(0, 2.54), nets=True)")),
        ('kc py: schematic, on another sheet', py("with sch.edit('x') as e: e.move('U5', by=(2.54, 0))")),
        ('kc py: board, move', py("with pcb.edit('x') as e: e.move('U1', by=(1, 1))")),
        ('kc sync', call('sync')),
        ('kc sync --dry', call('sync', '--dry')),
        ('kc update --dry', call('update', '--dry')),
        ('kc update', call('update', 'R1', 'U1', '--texts', '--anyway')),
        ('kc refill', call('refill')),
        ('kc drc --parity', call('drc', '--parity')),
        ('kc erc', call('erc')),
        ('kc drc --show', call('drc', '--show')),
        ('kc erc --show', call('erc', '--show')),
        ('kc overlaps', call('overlaps')),
        ('kc save', call('save', '--asked')),
        ('kc rename', call('rename', 'CLOCK-RB6', 'CLOCK6')),
        ('kc export', call('export', 'gerbers', 'pos', 'bom', 'pdf', '-o', out)),
        ('kc py: look, show', py("show('U2'); look(pcb, ['U2'])")),
        ('FocusOnItems, board', lambda: b.focus_on_items([footprint], 5 * MM)),
        ('FocusOnItems, sheet', lambda: a.sheet(0).focus_on_items([symbol], 5 * MM)),
        ('FocusOnItems, another sheet', lambda: a.sheet(1).focus_on_items([below], 5 * MM)),
        ('selection, board', lambda: (b.clear_selection(), b.add_to_selection(footprint), b.remove_from_selection(footprint), b.add_to_selection(footprint))),
        ('selection, sheet', lambda: (s.clear_selection(), a.sheet(0).focus_on_items([symbol], 5 * MM), a.sheet(0).add_to_selection(symbol))),
        ('SetHighlightedNets, board', lambda: b.highlight_nets([net])),
        ('SetHighlightedNets, schematic', lambda: s.highlight_nets([net])),
        ('SetHighlightedNets, both, none', lambda: k.highlight_nets([])),
        ('OpenEditor, board, open', lambda: k.open_editor(PCB)),
        ('OpenEditor, schematic, open', lambda: k.open_editor(SCH)),
        ('SetVisibleLayers', lambda: b.set_visible_layers(b.get_visible_layers()[:-1])),
        ('SetActiveLayer', lambda: b.set_active_layer(bt.BL_B_Cu)),
        ('SetBoardEditorAppearanceSettings', lambda: b.set_editor_appearance_settings(b.get_editor_appearance_settings())),
        ('SetBoardEnabledLayers', lambda: b.set_enabled_layers(4, b.get_enabled_layers())),
        ('UpdateBoardStackup', lambda: b.update_stackup(b.get_stackup())),
        ('SetTitleBlockInfo, board', lambda: b.set_title_block_info(b.get_title_block_info())),
        ('SetTitleBlockInfo, sheet', lambda: s.set_title_block(s.get_title_block())),
        ('SetPageSettings, sheet', lambda: s.set_page_settings(s.get_page_settings())),
        ('a commit, board', commit(b, 'b')),
        ('UndoCommit, board', lambda: commits.update(b=b.undo_commit(commits['b']))),
        ('RedoCommit, board', lambda: b.redo_commit(commits['b'])),
        ('a commit, sheet', commit(a.sheet(0), 's')),
        ('UndoCommit, sheet', lambda: commits.update(s=s.undo_commit(commits['s']))),
        ('RedoCommit, sheet', lambda: s.redo_commit(commits['s'])),
        ('RefillZones', lambda: b.refill_zones()),
        ('ApplyEdits', lambda: b.apply_edits([b.update_command([shifted(b.get_footprints()[0])])], 'x')),
        ('ApplyEdits, zones filled', lambda: b.apply_edits([b.update_command([shifted(b.get_footprints()[0])])], 'x', refill_zones=True)),
        ('RunAction deleteTool', lambda: k.run_action('common.Interactive.deleteTool')),
        ('ApplyEdits, a tool on', lambda: b.apply_edits([b.update_command([shifted(b.get_footprints()[0])])], 'x')),  # put down and taken up
        ('RunAction cancel', lambda: k.run_action('common.Interactive.cancel')),
        ('CaptureView, both', lambda: (b.capture_view(), s.capture_view())),
        ('UpdateBoardFromSchematic', lambda: k.update_board_from_schematic()),
        ('SetClientActivity', lambda: k.set_activity('agent trying: a line in the status bar', 3)),
        ('SaveDocument, both', lambda: (b.save(), s.save())),
        ('a change on disk, board', lambda: a.outside('.kicad_pcb', b)),
        ('a change on disk, schematic', lambda: a.outside('.kicad_sch', s)),
        ('a change on disk, project file', lambda: a.outside('.kicad_pro')),
        ('a change on disk, library table', lambda: a.outside('sym-lib-table')),
        ('a change on disk, board, with unsaved edits', lambda: (a.raw(b), a.outside('.kicad_pcb'))),  # KiCad asks which to keep
        ('RevertDocument, board', lambda: b.revert()),
        ('RevertDocument, schematic', lambda: s.revert()),
        ('RunAction zoomFitScreen', lambda: k.run_action('common.Control.zoomFitScreen')),
        ('RunAction zoomIn', lambda: k.run_action('common.Control.zoomIn')),
        ('RunAction zoomCenter', lambda: k.run_action('common.Control.zoomCenter')),
        ('RunAction showEeschema', lambda: k.run_action('pcbnew.EditorControl.showEeschema')),
        ('RunAction zoneFillAll', lambda: k.run_action('pcbnew.ZoneFiller.zoneFillAll')),
        ('RunAction selectionClear', lambda: k.run_action('common.Interactive.selectionClear')),
        ('RunAction showPcbNew', lambda: k.run_action('eeschema.EditorControl.showPcbNew')),
        ('RunAction editPCB of the manager', lambda: k.run_action('kicad.Control.editPCB')),
        ('InteractiveMoveItems, then Esc', lambda: b.interactive_move(footprint.id)),
        ('OpenEditor, symbols', lambda: k.open_editor(SYMBOL), ['Symbol Editor']),
        ('OpenEditor, symbols, open', lambda: k.open_editor(SYMBOL)),
        ('OpenLibraryItem, symbol', lambda: k.open_library_item('Device', 'R', DocumentType.DOCTYPE_SYMBOL)),
        ('CloseEditor, symbols', lambda: k.close_editor(SYMBOL, force=True), ['Symbol Editor']),
        ('OpenEditor, footprints', lambda: k.open_editor(FOOTPRINT), ['Footprint Editor']),
        ('OpenLibraryItem, footprint', lambda: k.open_library_item('Resistor_SMD', 'R_0603_1608Metric', DocumentType.DOCTYPE_FOOTPRINT)),
        ('CloseEditor, footprints', lambda: k.close_editor(FOOTPRINT, force=True), ['Footprint Editor']),
        ('CloseEditor, board', lambda: k.close_editor(PCB, force=True), [BOARD]),
        ('OpenEditor, board, closed', lambda: opened(k, PCB), [BOARD]),
        ('CloseEditor, schematic', lambda: k.close_editor(SCH, force=True), [SHEET]),
        ('OpenEditor, schematic, closed', lambda: opened(k, SCH), [SHEET]),
    ]


def opened(kicad, frame, **more):
    """A closed window is gone a moment later"""
    end = time.time() + 20
    while True:
        try:
            return kicad.open_editor(frame, **more)
        except ApiError as e:
            if time.time() > end or 'closing' not in str(e) and 'busy' not in str(e):
                raise
            time.sleep(0.2)


def table(project, where='notes', only=None, tell=lambda name, found: ok(name, not found, '; '.join(found))):
    """Whatever an agent asks for, KiCad's windows stay where they are; the keyboard and the pointer stay the person's"""
    with desk(project, SCH, PCB, follow=where == 'follow') as w:
        for title in (SHEET, BOARD):
            w.place(title, 0, 0, 1900, 1000)
        watch = Watch(w)
        a = Agent(w)
        for name, call, *new in requests_of(a):
            if only and not any(o in name for o in only):
                continue
            watch.arrange(where)
            before = watch.look()
            try:
                call()
            except Exception as e:
                tell(name, [f'{type(e).__name__}: {str(e)[:300]}'])
                continue
            time.sleep(SETTLE)
            closes = name.startswith('CloseEditor')
            tell(name, watch.disturbed(before, *([[], *new] if closes else new)))
            if 'Esc' in name:  # the move begins with the person's next event in the board editor, which this is, and jumps to the pointer
                while w.key('Escape', BOARD) or time.sleep(0.5) or 'InteractiveMove' in a.b.get_view().active_tool:
                    pass


def untouched(project):
    """The person goes to an editor that an agent has opened, and has not clicked in it yet: their keys work"""
    with desk(project) as w:
        w.kicad = w.client(120000)
        for frame in SCH, PCB:
            w.kicad.open_editor(frame)
        w.wait(lambda: all(any(title in t for t in w.titles()) for title in (SHEET, BOARD)), 'both editors')
        for title, d in (SHEET, w.kicad.get_schematic()), (BOARD, w.kicad.get_board()):
            i = d.for_sheet(next(d.iter_sheets())) if title == SHEET else d
            for n in range(3):
                i.apply_edits([i.update_command([shifted((i.get_symbols() if title == SHEET else i.get_footprints())[0], 2540000)])], f'x{n}')
            steps = lambda: [c.message for c in d.get_unsaved_changes().changes if c.message.startswith('x')]
            w.focus(title)
            time.sleep(1)
            for left in 2, 1, 0:
                w.key('ctrl+z', title)
                time.sleep(1)
                ok(f'{title}: ctrl+z, {left} left', len(steps()) == left, steps())
            # Whoever types into a field of that window goes on doing so, whatever an agent asks for: Delete is the field's
            item = (i.get_symbols() if title == SHEET else i.get_footprints())[0]
            there = lambda: len([x for x in (i.get_symbols() if title == SHEET else i.get_footprints()) if x.id.value == item.id.value])
            w.key('ctrl+f', title)
            time.sleep(1.5)
            field = next((t for t in w.titles() if t.startswith('Find')), title)  # the board's is a window of its own
            d.clear_selection()
            i.add_to_selection([item])
            for name, call in (('OpenEditor', lambda: w.kicad.open_editor(SCH if title == SHEET else PCB)),
                               ('an edit', lambda: i.apply_edits([i.update_command([shifted(i.get_items_by_id(item.id)[0], 2540000)])], 'y'))):
                w.focus(field)
                time.sleep(0.5)
                keys = w.x.get_input_focus().focus.id
                call()
                time.sleep(1)
                now = w.x.get_input_focus().focus.id
                w.key('Delete', field)
                time.sleep(1)
                ok(f'{title}: Delete in the search field after {name} deletes no part', there() == 1 and now == keys, f'{there()} there, the keyboard went {keys:#x} -> {now:#x}, windows {w.titles()}')


def activity(project):
    """What an agent's command does is said in the status bar from 10 s on, and gone when it ends, or 15 s after it is killed; it is no step
    and no change, and takes nothing from whoever works there"""
    with desk(project, SCH, PCB) as w:
        for title in (SHEET, BOARD):
            w.place(title, 0, 0, 1900, 1000)
        watch, b = Watch(w), w.kicad.get_board()
        w.ask = lambda title: w._ask(w._find(title), '_NET_ACTIVE_WINDOW', 2)

        def bar(title):
            """The right end of the status bar, its pixels as good as its text; further left are the pointer's coordinates"""
            w.ask(title)
            time.sleep(1)
            window = w._find(title)
            size, at = window.get_geometry(), window.translate_coords(w.x.screen().root, 0, 0)
            return w.x.screen().root.get_image(-at.x + size.width - 630, -at.y + size.height - 24, 600, 20, X.ZPixmap, 0xffffffff).data

        idle = {title: bar(title) for title in (SHEET, BOARD)}
        steps = len(b.get_unsaved_changes().changes)
        command = lambda name: subprocess.Popen([f'{REPO}/skills/kicad/scripts/kc', '-p', w.project, '--as', name, 'py'], stdin=subprocess.PIPE, env=w.env(),
                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)

        def begin(name, seconds):
            r = command(name)
            r.stdin.write(f'import time\ntime.sleep({seconds})')
            r.stdin.close()
            return r

        r = begin('carrier', 22)
        time.sleep(4)
        ok('not said in the first seconds', all(bar(t) == idle[t] for t in idle))
        watch.arrange('schematic')
        before = watch.look()
        time.sleep(9)
        found = watch.disturbed(before)
        ok('  it comes without disturbing anybody', not found, '; '.join(found))
        said = {t: bar(t) for t in idle}
        ok('then in both editors', all(said[t] != idle[t] for t in idle))
        w.shot(f'{tempfile.gettempdir()}/activity.png', BOARD)
        r.wait()
        time.sleep(1.5)
        ok('gone when it ends', all(bar(t) == idle[t] for t in idle))
        two = [begin(name, 100) for name in ('carrier', 'array', 'third')]
        time.sleep(14)
        w.shot(f'{tempfile.gettempdir()}/activity-3.png', BOARD)
        for r in two:
            r.kill()
        time.sleep(3)
        ok('killed: still there', bar(BOARD) != idle[BOARD])
        time.sleep(15)
        ok('  and gone 15 s later', all(bar(t) == idle[t] for t in idle))
        ok('no step, no change', len(b.get_unsaved_changes().changes) == steps and not b.is_document_modified())


def fills(project):
    """The fill after an agent's edit takes nothing from the person, on a board with planes; one of their own ends with the keys at
    the canvas, as they want it, also after an agent's. What they do themselves still brings the other editor to the front"""
    with desk(project) as w:
        w.kicad = w.client(120000)
        for frame in SCH, PCB:  # not by keys: a schematic that has something to repair comes with a question
            w.kicad.open_editor(frame)
        w.wait(lambda: all(any(title in t for t in w.titles()) for title in (SHEET, BOARD)), 'both editors')
        for title in (SHEET, BOARD):
            w.place(title, 0, 0, 1900, 1000)
        watch, b = Watch(w), w.kicad.get_board()
        part_ = next(f for f in b.get_footprints() if f.reference_field.text.value.startswith('C') and len(f.definition.pads) == 2)

        def edit(refill=True):
            return b.apply_edits([b.update_command([shifted(b.get_items_by_id(part_.id)[0], 100000)])], 'x', refill_zones=refill)

        def undisturbed(what, call):
            for where in 'notes', 'schematic', 'board', 'minimised':
                watch.arrange(where)
                before = watch.look()
                t = time.time()
                call()
                t = time.time() - t
                time.sleep(SETTLE)
                found = watch.disturbed(before)
                ok(f'{what}, {where}: {t:.1f} s, nothing disturbed', not found, '; '.join(found))

        def typing():
            """What the person types into another program while the agent edits and fills, and after it, arrives there: in KiCad `a` places
            a footprint, `r` turns and Delete deletes what is selected"""
            b.clear_selection()
            b.add_to_selection(b.get_items_by_id(part_.id)[0])
            watch.arrange('notes')
            keys, typed, done = {w.x.keysym_to_keycode(XK.string_to_keysym(k)) for k in ('a', 'r', 'Delete')}, [], threading.Event()
            place = lambda: [(f.position.x, f.position.y, f.orientation.degrees, f.layer) for f in b.get_items_by_id(part_.id)]

            def types():
                x = display.Display(w.display)
                while not done.is_set():
                    for code in keys:
                        typed.append(code)
                        for kind in X.KeyPress, X.KeyRelease:
                            xtest.fake_input(x, kind, code)
                        x.sync()
                        time.sleep(0.05)

            hands = threading.Thread(target=types)
            hands.start()
            for _ in range(3):
                edit()
            time.sleep(2)
            done.set()
            hands.join()
            time.sleep(0.5)
            watch.x.sync()
            arrived = []
            while watch.x.pending_events():
                e = watch.x.next_event()
                if e.type & 0x7f == X.KeyPress:
                    arrived.append(e.detail)
            tool = b.get_view().active_tool
            ok(f'{len(typed)} keys typed in the other program meanwhile: all arrive there', arrived == typed, f'{len(arrived)}, the active window is {watch.look()["active"]}')
            ok('  no tool of KiCad has started', not tool or 'elect' in tool, tool)
            ok('  the part is where the agent put it', len(place()) == 1 and place()[0][2:] == (part_.orientation.degrees, part_.layer), place())

        part(typing)
        w.key('Escape', BOARD)
        undisturbed('an edit', edit)
        undisturbed('a full fill', b.refill_zones)

        def has_keys():
            """Whether the canvas of the board has the keys: there Page Down and Page Up choose the outer layers"""
            layers = []
            for key in 'Next', 'Prior':
                w.key(key)
                time.sleep(0.5)
                layers.append(b.get_active_layer())
            return layers == [bt.BL_B_Cu, bt.BL_F_Cu]

        def own_fill():
            watch.arrange('board')
            before = watch.look()
            w.key('b')
            w.wait(lambda: watch.seen, "the person's fill", 20)
            w.kicad.ping()
            time.sleep(SETTLE)
            ok("the person's own fill: with its progress window", any('Fill' in t for t in watch.seen), list(watch.seen))
            now = watch.look()
            ok('  the board editor is in front again', now['active'] == BOARD and now['order'] == before['order'], now)
            ok('  and its canvas has the keys', has_keys())

        def own_switch():
            for where, title, keys in ('board', SHEET, TO_SHEET), ('schematic', BOARD, TO_BOARD):
                watch.arrange(where)
                w.key(keys)
                time.sleep(SETTLE)
                ok(f'the person switches to the {title}: it comes to the front', watch.look()['active'] == title, watch.look()['active'])

        def asked_for():
            for where, title, frame in ('notes', BOARD, PCB), ('minimised', SHEET, SCH):
                watch.arrange(where)
                w.kicad.open_editor(frame, to_front=True)
                time.sleep(SETTLE)
                now = watch.look()
                ok(f'{where}: the {title}, opened with to_front, comes to the front', now['active'] == title and not now['state'][title], now)
            w.kicad.close_editor(SCH, force=True)
            w.wait(lambda: not any(SHEET in t for t in w.titles()), 'the closed editor to be gone')
            watch.arrange('notes')
            opened(w.kicad, SCH, to_front=True)
            w.wait(lambda: watch.look()['active'] == SHEET, 'the editor in front', 20)
            time.sleep(SETTLE)
            now = watch.look()
            ok('  also one that was closed', now['active'] == SHEET == now['order'][-1], now)

        part(asked_for)
        part(own_fill)
        part(own_switch)
        edit()
        part(own_fill)
        part(own_switch)


if __name__ == '__main__':
    pro = f'{REPO}/kicad/demos/pic_programmer/pic_programmer.kicad_pro'
    for d in arguments.desk or ['notes']:
        print(f'== {d}', flush=True)
        table(pro, d, arguments.only, lambda name, found: print(f'{name:42} {"; ".join(found) or "-"}', flush=True))
