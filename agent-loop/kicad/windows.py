"""The checks with windows: KiCad in a bed of its own (agent-loop/bed.py), driven through the API and, for dialogs, keys."""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import types

from support import REPO, ApiError, Scratch, bed, note, ok, own_library, part, read, refused, same  # first: it finds kipy

from changes import BoardChanges, GeneratorChanges, SheetChanges, contents, dropped, new_sheet, shifted
from kipy import KiCad
from kipy.board_types import BoardText, Group, Track
from kipy.geometry import Vector2
from kipy.proto.board import board_types_pb2 as bt
from kipy.schematic_types import SchematicText
from kipy.proto.common.types import DocumentType, FrameType, KiCadObjectType, LibraryTableScope, LibraryType

MM = 1000000
PCB, SCH = FrameType.FT_PCB_EDITOR, FrameType.FT_SCHEMATIC_EDITOR
SYMBOL, FOOTPRINT = FrameType.FT_SYMBOL_EDITOR, FrameType.FT_FOOTPRINT_EDITOR
PAGE = 'ctrl+alt+p'  # opens Page Settings, a modal dialog
BOARD_SETUP, REVERT, ZOOM = 'ctrl+alt+b', 'ctrl+alt+r', 'ctrl+alt+z'  # for what the window in front shows, unlike run_action()
TO_SHEET, TO_BOARD = 'ctrl+alt+s', 'ctrl+alt+b'  # from one editor to the other


class Window(bed.Bed):
    """`with window(project) as w:` w.kicad is the client, w.pid KiCad's process. On exit checks that KiCad lived."""

    def client(self, timeout_ms=20000):
        return KiCad(socket_path=f'ipc://{self.dir}/tmp/kicad/api.sock', timeout_ms=timeout_ms)

    def __enter__(self):
        self.kicad = self.client()
        self.pid = next(p for p in bed.inside(self.dir) if os.path.basename(os.readlink(f'/proc/{p}/exe')) == 'kicad')
        return self

    def __exit__(self, *_):
        ok('KiCad lived to the end', bed.alive(self.pid))
        self.down()

    def undo(self, title, redo=False):
        self.key('ctrl+y' if redo else 'ctrl+z', title)
        time.sleep(0.4)
        self.kicad.ping()

    def open(self, kind):
        """An editor, opened from the project manager as a person does: upstream has no request for it"""
        title = {PCB: 'PCB Editor', SCH: 'Schematic Editor'}[kind]
        self.key({PCB: 'ctrl+p', SCH: 'ctrl+e'}[kind])
        self.wait(lambda: any(title in t for t in self.titles()), title, 30)

    def titles(self):
        return [t for t, *_ in self.windows()]

    def dialog(self, title, keys, window):
        self.key(keys, window)
        self.wait(lambda: any(title in t for t in self.titles()), title, 15)
        time.sleep(0.5)

    def no_dialog(self, title):
        self.key('Escape', title)
        self.wait(lambda: not any(title in t for t in self.titles()), f'{title} to close', 15)


def window(project, *open_first, keys='', **settings):
    """`pcbnew`, `eeschema`: settings of that editor, as in its .json. `keys`: more lines of user.hotkeys"""
    plain = bed.settings

    def with_keys(directory, version, *more):
        plain(directory, version, *more)
        with open(f'{directory}/{version}/user.hotkeys', 'w') as f:
            f.write('common.Control.pageSettings\tCtrl+Alt+P\npcbnew.EditorControl.boardSetup\tCtrl+Alt+B\n'
                    'common.Control.revert\tCtrl+Alt+R\ncommon.Control.zoomFitSelection\tCtrl+Alt+Z\n'
                    'pcbnew.EditorControl.showEeschema\tCtrl+Alt+S\neeschema.EditorControl.showPcbNew\tCtrl+Alt+B\n' + keys)
        for name, values in settings.items():
            with open(f'{directory}/{version}/{name}.json', 'w') as f:
                json.dump(values, f)

    bed.settings = with_keys
    bed.BEDS = os.environ.get('KICAD_BEDS') or f'{tempfile.gettempdir()}/kicad-check-beds'
    w = Window.up(project, name=f'c{os.getpid()}', bare=True)

    def answers():
        try:
            return w.client(5000).ping() is None
        except (ApiError, ConnectionError):
            return False

    try:
        manager = w.titles()[0]
        for kind in open_first:
            w.wait(answers, 'an answer')  # comes when the editor before is done loading: it takes the focus back until then
            w.focus(manager)
            time.sleep(0.3)
            w.open(kind)
        w.wait(answers, 'an answer')
    except BaseException:
        w.down()
        raise
    finally:
        bed.settings = plain
    return w


def undone(w, title, document, changes):
    """Each change one commit, one undo step: undone, done again and undone it must be exactly what it was"""
    for change in changes.ALL:
        name = change.__name__.replace('_', ' ')
        base = contents(document)
        c = document.begin_commit()
        try:
            change(changes)
        except Exception as e:
            ok(name, False, f'{type(e).__name__}: {e}')
        document.push_commit(c, name)
        after = contents(document)
        if after == base:
            ok(f'{name}: it does something', False)
            continue
        w.undo(title)
        same(f'{name}, undone', base, contents(document))
        w.undo(title, redo=True)
        same('  done again', after, contents(document))
        w.undo(title)
        same('  and undone', base, contents(document))


def copies(project):
    """A copy saved through the API leaves the person's project alone, see headless.copy_apart"""
    from headless import copy_apart
    with window(project, PCB, SCH) as w, tempfile.TemporaryDirectory() as scratch:
        k = w.client(100000)
        for document, kind in (k.get_board(), 'pcb'), (k.get_schematic(), 'sch'):
            copy_apart(document, w.project.removesuffix('pro') + kind, scratch)
        board, local = k.get_board(), w.project.removesuffix('pro') + 'prl'
        active = lambda: json.loads(read(local))['board']['active_layer']
        was = active()
        other = next(l for l in (bt.BL_F_SilkS, bt.BL_B_SilkS) if l != board.get_active_layer())
        board.set_active_layer(other)
        board.save_as(f'{scratch}/layer.kicad_pcb')
        ok('another layer is active: a copy does not write that to the project', active() == was, f'{was}, {active()}')
        board.save()
        ok('  a save of the board does', active() != was, f'{was}, {active()}')


def undo_board(project):
    """Several edits in one commit are one undo step, which puts everything back, groups too: board"""
    with window(project, PCB) as w:
        b = w.kicad.get_board()
        changes = BoardChanges(b)
        undone(w, 'PCB Editor', b, changes)

        def forgotten():
            changes.delete_group()
            b.set_enabled_layers(b.get_copper_layer_count() + 2, b.get_enabled_layers())
            count = b.get_copper_layer_count()
            track = Track()
            track.start, track.end, track.width = Vector2.from_xy(0, 0), Vector2.from_xy(MM, 0), 200000
            track.layer = getattr(bt, f'BL_In{count - 2}_Cu')
            b.create_items(track)
            b.set_enabled_layers(count - 2, b.get_enabled_layers())  # deletes an item: the undo list is cleared
            for _ in range(4):
                changes.member()
                b.save()
            ok('a group deleted, the undo list cleared, its member edited, saved', True)

        part(forgotten)

        def redo_survives():
            """A person deletes a shape in a footprint and undoes it; an agent's commit on the footprint is dropped"""
            footprint = changes.footprint(5)
            shape = footprint.definition.shapes[0]
            before = contents(b)
            b.clear_selection()
            b.add_to_selection(shape)
            w.key('Delete', 'PCB Editor')
            time.sleep(0.5)
            w.kicad.ping()
            after = contents(b)
            ok('a shape in a footprint deleted by hand', before != after)
            w.undo('PCB Editor')
            same('  undone', before, contents(b))
            for change in changes.shape_deleted_twice, changes.edit_field_5, changes.update_then_shape_deleted:
                c = b.begin_commit()
                change()
                b.drop_commit(c)
                what = change.__name__.replace('_', ' ')
                same(f"  an agent's commit dropped: {what}", before, contents(b))
                w.undo('PCB Editor', redo=True)
                same('    and the deletion done again', after, contents(b))
                w.undo('PCB Editor')
                same('    and undone', before, contents(b))

        part(redo_survives)


def undo_generator(project):
    """An area of stitching vias, changed several times in one commit"""
    def prepare(h):
        shutil.copy(f'{REPO}/kicad/qa/data/pcbnew/issue25303.kicad_pcb', h.board)

    with Scratch(project, prepare) as h, window(h.project, PCB) as w:
        b = w.kicad.get_board()
        undone(w, 'PCB Editor', b, GeneratorChanges(b, bt.ViaStitchArea))


def undo_tuned(project):
    """A tuned line taken out of its tuning pattern, which goes with its last track: undo brings back both, in the file too"""
    def prepare(h):
        shutil.copy(f'{REPO}/kicad/qa/data/pcbnew/tuning_generators_load_save.kicad_pcb', h.board)

    with Scratch(project, prepare) as h, window(h.project, PCB) as w:
        b = w.kicad.get_board()
        b.save()
        ids = list(GeneratorChanges(b, bt.TuningPattern).read().members)
        name = os.path.basename(h.board)
        file = next(f'{d}/{name}' for d, _, names in os.walk(w.dir) if name in names and '.history' not in d)

        def members():
            return sorted(m.split() for m in re.findall(rb'\(members ([^)]*)\)', read(file)))

        def delete_line(_):
            b.remove_items_by_id(ids)

        def delete_line_one_by_one(_):
            for i in ids:
                b.remove_items_by_id(i)

        def delete_half_of_it(_):
            b.remove_items_by_id(ids[::2])

        def group_line(_):
            group = Group()
            group.proto.name = 'line'
            group.item_ids = ids
            b.create_items(group)

        def by_hand():
            b.clear_selection()
            b.add_to_selection(b.get_items_by_id(ids))
            w.key('Delete', 'PCB Editor')
            time.sleep(0.5)
            w.kicad.ping()
            ok('deleted by hand', contents(b) != before)
            w.undo('PCB Editor')
            same('  undone', before, contents(b))

        before, listed = contents(b), members()
        ok(f'a pattern of {len(ids)} tracks', len(ids) > 10 and [len(m) for m in listed] == [len(ids)])
        for change in delete_line, delete_line_one_by_one, delete_half_of_it, group_line, None:
            if change:
                undone(w, 'PCB Editor', b, types.SimpleNamespace(ALL=[change]))
            else:
                by_hand()
            b.save()
            ok('  saved: the file has the pattern with its members', members() == listed, [len(m) for m in members()])
            b.revert()
            b = w.kicad.get_board()
            same('  read again: the same board', before, contents(b))


def fills(project):
    """A commit that filled the zones was pushed: dropping a later one that did nothing leaves the board alone"""
    with window(project, PCB) as w:
        b = w.kicad.get_board()
        c = b.begin_commit()
        b.update_items(b.get_tracks()[0])
        b.refill_zones()
        b.push_commit(c, 'x')
        time.sleep(2)  # the fill comes after the answer
        w.kicad.ping()
        b.save()
        before = contents(b)
        ok('saved: not modified', not b.is_document_modified())
        b.drop_commit(b.begin_commit())
        time.sleep(2)
        w.kicad.ping()
        ok('an empty commit dropped: not modified', not b.is_document_modified())
        same('  same board', before, contents(b))


def undo_footprint(project):
    """In the footprint editor: a grouped shape deleted, undone and done again"""
    with window(project) as w:
        k = w.kicad
        k.open_editor(FOOTPRINT)
        k.wait_for_libraries()
        k.open_library_item(*str(k.get_library_footprints()[0]).split(':', 1), DocumentType.DOCTYPE_FOOTPRINT)
        f = k.get_footprint()
        shapes = [x for x in f.get_items(types=[KiCadObjectType.KOT_PCB_SHAPE])][:3]
        group = Group()
        group.proto.name, group.item_ids = 'G', [x.id for x in shapes]
        f.create_items(group)

        def members():
            return sorted(i.value for g in f.get_items(types=[KiCadObjectType.KOT_PCB_GROUP]) for i in g.item_ids)

        everything, rest = sorted(x.id.value for x in shapes), sorted(x.id.value for x in shapes[1:])
        ok('grouped', members() == everything)
        f.remove_items([shapes[0]])
        ok('one deleted: its group forgets it', members() == rest, members())
        w.undo('Footprint Editor')
        ok('  undone: it has it', members() == everything, members())
        w.undo('Footprint Editor', redo=True)
        ok('  done again: it forgets it', members() == rest, members())
        w.undo('Footprint Editor')
        ok('  and undone', members() == everything, members())

        def properties_after_text():
            """Setting the footprint's properties exchanges all its children: the step before must still find its text"""
            title, text = 'Footprint Editor', BoardText()
            text.value, text.layer = 'ADDED', bt.BL_F_SilkS
            there = lambda: sum('ADDED' in str(i.proto) for i in f.get_items(types=[KiCadObjectType.KOT_PCB_TEXT]))
            f.create_items(text)
            w.place(title, 0, 0, 1900, 1000)
            time.sleep(1)
            w.click(700, 850, title)  # nothing there: the properties are the footprint's
            time.sleep(0.5)
            w.dialog('Footprint Properties', 'e', title)
            w.key('ctrl+Return', 'Footprint Properties')
            w.wait(lambda: 'Footprint Properties' not in w.titles(), 'the dialog to close', 15)
            counts = [there()]
            for redo in False, False, True, True, False, False:
                w.undo(title, redo=redo)
                counts.append(there())
            ok('text, properties: undone twice, done again twice, undone twice', counts == [1, 1, 0, 1, 1, 1, 0], counts)

        part(properties_after_text)
        k.close_editor(FOOTPRINT, force=True)


def undo_schematic(project):
    """Several edits in one commit are one undo step, which puts everything back, groups too: schematic"""
    with window(project, SCH) as w:
        s = w.kicad.get_schematic()
        s.save()  # merges wires that lie in one line
        changes = SheetChanges(s)
        undone(w, 'Schematic Editor', s, changes)

        def after_undo():
            """What undo put back must be a member for the next edit too, not only in the file"""
            title = 'Schematic Editor'
            wires = [i.value for i in changes.wire_ids]
            members = lambda name: [i.value for i in changes.group(name).item_ids]
            for how in 'undone', 'undone, done again and undone':
                changes.grouped_wire()
                w.undo(title)
                w.undo(title)
                if 'again' in how:
                    for redo in True, True, False, False:
                        w.undo(title, redo=redo)
                changes.regroup('two', changes.ids[2:4] + changes.wire_ids[:1])
                ok(f'grouped wires edited, {how}, one moved to another group: only that lists it',
                   members('wires') == wires[1:] and wires[0] in members('two'), (members('wires'), members('two')))
                w.undo(title)
                s.remove_items(changes.wires()[:1])
                ok('  deleted: no group lists it', wires[0] not in members('wires') + members('two'))
                w.undo(title)

        part(after_undo)


def drops_window(project):
    """Commits that are dropped leave no trace in the editors either"""
    with window(project, PCB, SCH) as w:
        b = w.kicad.get_board()
        dropped(b, BoardChanges(b))
        s = w.kicad.get_schematic()
        s.save()
        dropped(s, SheetChanges(s))


def dialogs(project):
    """Under a dialog the document can be read, not written; and requests that free items wait for open commits"""
    with window(project, PCB, SCH) as w:
        k = w.kicad
        b, s = k.get_board(), k.get_schematic()
        p = b.get_project()
        footprint, symbol = b.get_footprints()[0], s.get_symbols()[0]
        writes = {
            'update_items': lambda: b.update_items(shifted(footprint)),
            'set_title_block_info': lambda: b.set_title_block_info(b.get_title_block_info()),
            'set_enabled_layers': lambda: b.set_enabled_layers(b.get_copper_layer_count() + 2, b.get_enabled_layers()),
            'update_stackup': lambda: b.update_stackup(b.get_stackup()),
            'set_design_rules': lambda: b.set_design_rules(b.get_design_rules().rules),
            'set_custom_design_rules': lambda: b.set_custom_design_rules(b.get_custom_design_rules().rules),
            'refill_zones': lambda: b.refill_zones(),
            'begin_commit': lambda: b.begin_commit(),
            'save': lambda: b.save(),
            'set_net_classes': lambda: p.set_net_classes(p.get_net_classes()),
            'set_text_variables': lambda: p.set_text_variables(p.get_text_variables()),
            'reload_library': lambda: k.reload_library(LibraryType.LT_SYMBOL, LibraryTableScope.LTS_GLOBAL),
        }
        for name, layer in ('Bottom', bt.BL_B_Cu), ('Top', bt.BL_F_Cu):
            k.run_action(f'pcbnew.Control.layer{name}')
            ok(f'action layer{name}', b.get_active_layer() == layer, b.get_active_layer())
        w.dialog('Page Settings', PAGE, 'PCB Editor')
        ok('board, under its Page Settings: read', len(b.get_items_by_id(footprint.id)) == 1 and b.get_as_string() != '')
        for name, write in writes.items():
            refused(f'  {name}', write)
        w.no_dialog('Page Settings')
        same('  nothing changed', b.get_as_string().encode(), k.get_board().get_as_string().encode())
        writes['update_items']()
        writes['set_title_block_info']()
        ok('  closed: written', b.is_document_modified())

        w.dialog('Page Settings', PAGE, 'Schematic Editor')
        ok('schematic, under its Page Settings: read', len(s.get_items_by_id(symbol.id)) == 1)
        refused('  update_items', lambda: s.update_items(shifted(symbol, 2540000)))
        refused('  set_title_block', lambda: s.set_title_block(s.get_title_block()))
        refused('  set_page_settings', lambda: s.set_page_settings(s.get_page_settings()))
        w.no_dialog('Page Settings')
        s.update_items(shifted(symbol, 2540000))
        ok('  closed: written', s.is_document_modified())

        c = b.begin_commit()
        b.update_items(shifted(b.get_footprints()[1]))
        for name in 'set_enabled_layers', 'update_stackup':
            refused(f'a commit open: {name}', writes[name])
        b.push_commit(c)


def libraries(project):
    """Symbols written to and deleted from a library that the symbol editor or the chooser shows"""
    with window(project, SCH) as w:
        k = w.kicad
        own = own_library(os.path.dirname(w.project))
        if not own:
            return
        library = own[0]
        name = str(k.get_library_symbols([library])[0])
        symbol = k.get_library_symbol(name)
        k.open_editor(SYMBOL)
        k.open_library_item(library, name.split(':')[1], DocumentType.DOCTYPE_SYMBOL)
        for _ in range(3):
            k.save_library_symbol(symbol)
        symbol.proto.id.entry_name = 'COPY'
        k.save_library_symbol(symbol)
        k.open_library_item(library, 'COPY', DocumentType.DOCTYPE_SYMBOL)
        k.delete_library_symbol(f'{library}:COPY')
        ok('written and deleted with the symbol editor open', not any('COPY' in str(n) for n in k.get_library_symbols([library])))
        k.close_editor(SYMBOL, force=True)

        w.dialog('Choose Symbol', 'a', 'Schematic Editor')
        refused('the chooser open: saved', lambda: k.save_library_symbol(symbol))
        refused('  deleted', lambda: k.delete_library_symbol(name))
        w.no_dialog('Choose Symbol')
        k.save_library_symbol(symbol)
        ok('  closed: written', any('COPY' in str(n) for n in k.get_library_symbols([library])))


def library_footprints(project):
    """Footprints written to and deleted from a library that the footprint editor shows: one it holds unsaved changes to is left
    alone. No editor but that one is open; library requests of both kinds are answered as the first"""
    with window(project) as w:
        k = w.kicad
        for kind in (LibraryType.LT_SYMBOL, LibraryType.LT_FOOTPRINT):
            what = 'symbols' if kind == LibraryType.LT_SYMBOL else 'footprints'
            try:
                k.reload_library(kind, LibraryTableScope.LTS_PROJECT)
                ok(f'reload_library {what}, the first library request', True)
            except ApiError as e:
                ok(f'reload_library {what}, the first library request', False, e)
        library = f'{os.path.dirname(w.project)}/libs/pic_programmer_fp.pretty'
        name = str(k.get_library_footprints(['footprints'])[0])
        path = f'{library}/{name.split(":")[1]}.kicad_mod'
        footprint = k.get_library_footprint(name)
        text = BoardText()
        text.value, text.layer = 'SAVED', bt.BL_F_Fab
        footprint.add_item(text)

        k.open_editor(FOOTPRINT)
        k.open_library_item(*name.split(':', 1), DocumentType.DOCTYPE_FOOTPRINT)
        k.save_library_footprint(footprint)
        ok('saved while the footprint editor shows it, unchanged', b'"SAVED"' in read(path))
        shown = lambda word: any(word in str(i.proto) for i in k.get_footprint().get_items(types=[KiCadObjectType.KOT_PCB_TEXT]))
        w.wait(lambda: shown('SAVED'), 'the editor to show the saved footprint', 10)
        ok('  the editor shows what was saved', shown('SAVED'))

        edit = BoardText()
        edit.value, edit.layer = 'EDITED', bt.BL_F_Fab
        k.get_footprint().create_items(edit)
        before = read(path)
        refused('the editor holds unsaved changes to it: saved', lambda: k.save_library_footprint(footprint))
        refused('  deleted', lambda: k.delete_library_footprint(name))
        ok('  its file is as it was, and the editor keeps the changes', read(path) == before and shown('EDITED'))
        k.close_editor(FOOTPRINT, force=True)
        k.delete_library_footprint(name)
        ok('the editor closed: deleted', not os.path.exists(path) and name not in map(str, k.get_library_footprints(['footprints'])))


def new_sheet_window(project):
    """A new sheet on a new file beside a person: what is put into it is saved in its file, and two undo steps take it back"""
    with window(project, SCH) as w:
        title = 'Schematic Editor'
        s = w.kicad.get_schematic()
        s.create_items(new_sheet('PART', 'part.kicad_sch', 300, 400))
        inside = s.for_sheet(next(i for i in s.iter_sheets() if i.name == 'PART'))
        text = SchematicText()
        text.value = 'INSIDE'
        inside.create_items(text)
        s.save()
        folder = os.path.dirname(w.project)
        path = f'{folder}/part.kicad_sch'
        ok('a new sheet on a new file, in a window: saved with what was put into it',
           os.path.exists(path) and b'INSIDE' in read(path), sorted(os.listdir(folder)))
        ok('  the root sheet names it', b'"part.kicad_sch"' in read(w.project.removesuffix('.kicad_pro') + '.kicad_sch'))
        w.undo(title)
        w.undo(title)
        ok('  two undo steps of the person take the text and the sheet back', all(i.name != 'PART' for i in s.iter_sheets()),
           [i.name for i in s.iter_sheets()])
        w.undo(title, redo=True)
        w.undo(title, redo=True)
        inside = s.for_sheet(next(i for i in s.iter_sheets() if i.name == 'PART'))
        ok('  and redo brings both again', any('INSIDE' in str(i.proto) for i in inside.get_items(types=[KiCadObjectType.KOT_SCH_TEXT])))


def during_drc(project):
    """Requests are answered while a DRC runs, and the board can be edited after it"""
    with window(project, PCB) as w:
        b = w.kicad.get_board()
        took, done = [], threading.Event()

        def ping():
            with w.client() as c:
                while not done.is_set():
                    t = time.time()
                    try:
                        c.ping()
                        took.append(time.time() - t)
                    except Exception:
                        took.append(99)
                    time.sleep(0.02)

        thread = threading.Thread(target=ping)
        thread.start()
        t = time.time()
        found = b.run_drc()
        t = time.time() - t
        done.set()
        thread.join()
        note(f'DRC {t:.1f} s, {len(found)} markers; {len(took)} pings meanwhile, the slowest {max(took):.2f} s')
        ok('DRC in less than 30 s', t < 30)
        ok('several pings a second answered meanwhile', len(took) > 2 * t)  # 5 or more on an idle machine
        b.update_items(shifted(b.get_footprints()[0]))


def opengl(project):
    """Both editors draw with OpenGL, also when the window manager is late to map them"""
    with window(project) as w:
        main = w.titles()[0]
        manager = next(p for p in bed.inside(w.dir) if os.path.basename(os.readlink(f'/proc/{p}/exe')) == 'openbox')
        for kind in PCB, SCH:
            w.focus(main)
            time.sleep(0.5)
            os.kill(manager, signal.SIGSTOP)
            threading.Timer(3, os.kill, (manager, signal.SIGCONT)).start()
            w.open(kind)
            time.sleep(1)
            if any('Information' in t for t in w.titles()):
                return ok('no message that OpenGL cannot be used', False)
        commands = ['set pagination off', 'set debuginfod enabled off', 'handle SIGUSR1 SIGPIPE nostop noprint']
        for canvas in 'OPENGL', 'CAIRO':
            commands += [f'break KIGFX::{canvas}_GAL::BeginDrawing', f'commands\nsilent\nprintf "{canvas} %p\\n", $rdi\ncontinue\nend']
        with open(f'{w.dir}/gdb', 'w') as f:
            f.write('\n'.join([*commands, f'shell touch {w.dir}/ready', 'continue']))
        gdb = subprocess.Popen(['gdb', '-q', '-batch', '-p', str(w.pid), '-x', f'{w.dir}/gdb'], stdin=subprocess.DEVNULL,
                               stdout=open(f'{w.dir}/gdb.log', 'w'), stderr=subprocess.STDOUT)
        try:
            w.wait(lambda: os.path.exists(f'{w.dir}/ready'), 'gdb', 30)
            for title in 'PCB Editor', 'Schematic Editor':
                w.focus(title)
                w.key('ctrl+0', title)
                time.sleep(1.5)
        finally:
            os.kill(w.pid, signal.SIGINT)  # gdb takes it, and detaches
            gdb.wait(30)
        drew = set(re.findall(r'^(OPENGL|CAIRO) (0x\w+)$', read(f'{w.dir}/gdb.log').decode(), re.M))
        ok('two canvases drew, both with OpenGL', len(drew) == 2 and {c for c, _ in drew} == {'OPENGL'}, drew)
        w.kicad.ping()


def editors(project):
    """Editors opened and closed in any order; a forced close asks nothing and discards the edits, also under a commit"""
    with window(project, PCB, SCH) as w:
        k = w.kicad
        letters = {'p': PCB, 's': SCH, 'y': SYMBOL, 'f': FOOTPRINT}
        for step in '-p p -s -p s p y f -y -f -p p'.split():
            (k.close_editor if step[0] == '-' else k.open_editor)(letters[step[-1]])
        ok('opened and closed in several orders', True)
        k.open_editor(SCH)
        for kind, frame, get, items in (('board', PCB, k.get_board, 'get_footprints'),
                                        ('schematic', SCH, k.get_schematic, 'get_symbols')):
            def forced(commit):
                d = get()
                before = contents(d)
                if commit:
                    d.begin_commit()
                d.update_items(shifted(getattr(d, items)()[0], 2540000))
                t = time.time()
                k.close_editor(frame, force=True)
                ok(f'{kind} edited{", the commit open" if commit else ""}: closed by force, nobody asked', time.time() - t < 10)
                k.open_editor(frame)
                same('  opened again: the edit is gone', before, contents(get()))
                ok('  and not modified', not get().is_document_modified())

            part(forced, False)
            part(forced, True)


def library_editors(project):
    """The footprint and the symbol editor closed by force with edits in them, also under a commit: nothing is asked"""
    with window(project, PCB, SCH) as w:
        k = w.kicad
        text, sheet_text = BoardText(), SchematicText()
        text.value, text.layer, sheet_text.value = 'EDITED', bt.BL_F_SilkS, 'EDITED'
        own = own_library(os.path.dirname(w.project))
        k.wait_for_libraries()
        found = [(FOOTPRINT, DocumentType.DOCTYPE_FOOTPRINT, k.get_footprint, text, KiCadObjectType.KOT_PCB_TEXT,
                  str(k.get_library_footprints()[0]))]
        if own:
            found.append((SYMBOL, DocumentType.DOCTYPE_SYMBOL, k.get_symbol, sheet_text, KiCadObjectType.KOT_SCH_TEXT,
                          str(k.get_library_symbols([own[0]])[0])))
        for frame, kind, get, item, item_type, name in found:
            def edited(commit):
                def opened():
                    k.open_editor(frame)
                    k.open_library_item(*name.split(':', 1), kind)
                    return get(), any('EDITED' in str(i.proto) for i in get().get_items(types=[item_type]))

                d, there = opened()
                if commit:
                    d.begin_commit()
                d.create_items(item)
                ok(f'{name} edited{", the commit open" if commit else ""}', not there and (commit or d.is_document_modified()))
                t = time.time()
                k.close_editor(frame, force=True)
                ok('  closed by force, nobody asked', time.time() - t < 10)
                ok('  opened again: the edit is gone', not opened()[1])
                k.close_editor(frame, force=True)

            part(edited, False)
            part(edited, True)
