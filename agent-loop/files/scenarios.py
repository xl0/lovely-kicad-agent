"""The scenarios of files_test.py, which starts each in a process of its own.

MINE is text put in through the API, OUT or THEIRS what another program writes to the file. Whatever happens, both have to be in
the file, in the local history or in a copy afterwards.
"""
import glob
import json
import os
import random
import re
import resource
import shutil
import threading
import time
import uuid

from driver import *
from kipy.proto.common.commands import project_commands_pb2
from kipy.proto.common.types import FrameType

SEED = int(os.environ['FILES_SEED'])
NO_AUTOSAVE = {'system.file_autosave': 0}


# ---- outside changes without edits


@scenario
def reload():
    """Board, schematic and a sheet changed outside are taken in, and nothing is written."""
    with Run('reload', project('reload')) as r:
        for kind, path in ((PCB, r.path(PCB)), (SCH, r.path(SCH)), (SCH, f'{r.dir}/pic_sockets.kicad_sch')):
            name = os.path.basename(path)
            before, n = tree(r.dir), len(r.live())
            add_text(path, f'OUT-{name}')
            t = r.wait(lambda: r.says('Loaded ' + name, n), 15)
            r.check(f'{name}: outside change taken in', t is not None, t)
            r.check(f'{name}: in the document', f'OUT-{name}' in (r.texts(PCB) if kind == PCB else r.all_texts()))
            time.sleep(4)
            r.check(f'{name}: only the outside change', changed(before, tree(r.dir)) == [name], changed(before, tree(r.dir)))
            r.check(f'{name}: clean after', r.state(kind)[0] == 'clean', r.state(kind))
            r.check(f'{name}: state before is in the history', any('Before loading' in h for h in r.history('kicad_')))
        r.check('windows', len(r.titles()) == 3, r.titles())


@scenario
def other_files():
    """Project file, rules and library tables."""
    pro = project('other_files')
    dru, sym = pro.replace('.kicad_pro', '.kicad_dru'), f'{os.path.dirname(pro)}/sym-lib-table'
    write(dru, '(version 1)\n')
    with Run('other_files', pro) as r:
        n = len(r.live())
        set_clearance(pro, 0.123)
        t = r.wait(lambda: r.says(f'Loaded {r.stem}.kicad_pro', n), 15)
        r.check('project file taken in', t is not None, t)
        time.sleep(3)
        r.check('project file keeps the outside value', clearance(pro) == 0.123)
        for kind in (PCB, SCH):
            r.edit(kind, 'MINE')
        time.sleep(0.5)
        r.clean()
        r.check('and after both editors saved', clearance(pro) == 0.123 and all('MINE' in r.file(k) for k in (PCB, SCH)))
        n = len(r.live())
        write(dru, read(dru) + '\n(rule "scratch" (constraint clearance (min 0.11mm)))\n')
        t = r.wait(lambda: r.says(f'Loaded {r.stem}.kicad_dru', n), 15)
        r.check('rules taken in', t is not None, t)
        n = len(r.live())
        write(sym, read(sym).rstrip()[:-1] + '\t(lib (name "scratch") (type "KiCad") (uri "${KIPRJMOD}/pic_programmer.kicad_sym") (options "") (descr ""))\n)\n')
        t = r.wait(lambda: r.says('Loaded sym-lib-table', n), 15)
        r.check('library table taken in', t is not None, t)
        t = r.wait(lambda: r.library_loaded('scratch'), 30)
        r.check('its library is loaded without being asked for', t is not None, t)
        time.sleep(3)
        r.check('library table stays', 'scratch' in read(sym))


@scenario
def checkout():
    """git back and forth, also faster than it can follow."""
    with Run('checkout', repository('checkout')) as r:
        contents = lambda: (sorted(r.texts(PCB)), sorted(r.all_texts()), len(r.docs[PCB].get_tracks()))
        seen = {}
        for i, branch in enumerate('BABA'):
            n = len(r.live())
            git(r.dir, 'checkout', '-q', branch)
            r.wait(lambda: r.says('Loaded ', n), 20)
            time.sleep(4)
            r.check(f'{i}{branch}: tree as checked out', git(r.dir, 'status', '--short') == '', git(r.dir, 'status', '--short'))
            r.check(f'{i}{branch}: both clean', r.state(PCB)[0] == r.state(SCH)[0] == 'clean', (r.state(PCB), r.state(SCH)))
            r.check(f'{i}{branch}: same document as last time', seen.setdefault(branch, contents()) == contents())
        r.check('A and B differ', all(a != b for a, b in zip(seen['A'][:2], seen['B'][:2])))
        for branch in 'BABABABA':
            git(r.dir, 'checkout', '-q', branch)
            time.sleep(random.uniform(0, 0.8))
        time.sleep(8)
        r.check('fast: tree as checked out', git(r.dir, 'status', '--short') == '')
        r.check('fast: the document is A', contents() == seen['A'])
        r.check('alive', len(r.pids()) == 1)


@scenario
def idle():
    """Nobody edits: nothing is written. Projects of any age, with both editors open, looked at and closed."""
    for i, (demo, as_shipped) in enumerate(((SMALL, False), (SHEETS, False), (SMALL, True), ('complex_hierarchy/complex_hierarchy', True),
                                            ('ecc83/ecc83-pp', True))):
        with Run(f'idle{i}', project(f'idle{i}', demo, as_shipped), choice='Return') as r:
            r.name = f'idle {r.stem}{" as shipped" * as_shipped}'
            start = tree(r.dir)
            time.sleep(4)
            r.check('states', r.state(PCB) == r.state(SCH) == ('clean', as_shipped), (r.state(PCB), r.state(SCH)))
            for title in TITLE.values():
                r.bed.key('Home', title)
                for _ in range(3):
                    r.bed.click(900, 500, title, button=4)
                r.bed.click(700, 500, title)
                r.bed.key('Escape', title)
            time.sleep(4)
            r.check('nothing written while open', changed(start, tree(r.dir)) == [], changed(start, tree(r.dir)))
            for title in TITLE.values():
                r.bed.key('ctrl+w', title)
                time.sleep(1.5)
            r.check('editors closed without a question', len(r.titles()) == 1, r.titles())
            r.check('nothing written on closing', changed(start, tree(r.dir)) == [], changed(start, tree(r.dir)))


@scenario
def broken():
    """Files that are cut, empty, full of markers, half written or gone are left alone, and the document stays."""
    with Run('broken', project('broken')) as r:
        for kind, path in ((PCB, r.path(PCB)), (SCH, f'{r.dir}/pic_sockets.kicad_sch'), (None, f'{r.base}.kicad_pro')):
            name, good = os.path.basename(path), read(path)
            shown = lambda: (r.texts(PCB), r.all_texts())
            texts = shown()
            half = len(good) // 2
            for how, content in {'cut in the middle': good[:half], 'last byte missing': good.rstrip()[:-1], 'empty': '',
                                 'binary': '\x01\x02(((' * 1000, 'merge markers': good[:half] + '\n<<<<<<< HEAD\n' + good[half:]}.items():
                n = len(r.live())
                write(path, content)
                time.sleep(5)
                r.check(f'{name} {how}: not taken in', not r.says('Loaded ', n), r.live()[n:])
                r.check(f'{name} {how}: said', bool(r.live()) and 'cannot be loaded as it is' in r.live()[-1], r.live()[-1:])
                r.check(f'{name} {how}: document as it was', texts == shown())
                r.check(f'{name} {how}: file left alone', read(path) == content)
            n = len(r.live())
            with open(path, 'w') as f:  # a slow writer, in place
                for i in range(0, len(good), len(good) // 12 + 1):
                    f.write(good[i:i + len(good) // 12 + 1])
                    f.flush()
                    time.sleep(0.45)
            r.check(f'{name} slow writer: not taken in half', not r.says('Loaded ', n))
            time.sleep(4)
            r.check(f'{name} whole again: clean, document as it was', (kind is None or r.state(kind)[0] == 'clean') and texts == shown(), r.live()[n:])
            n = len(r.live())
            os.rename(path, path + '.away')
            time.sleep(4)
            r.check(f'{name} removed: said, kept open', r.says('removed or renamed', n), r.live()[n:])
            if kind:
                r.edit(kind, 'WHILE-GONE')
                time.sleep(4)
                r.check(f'{name} removed: not written again', not os.path.exists(path))
                r.bed.key('ctrl+z', TITLE[kind])
                time.sleep(1)
            os.rename(path + '.away', path)
            time.sleep(4)
            r.check(f'{name} back: as it was', read(path) == good)
        r.check('alive', len(r.pids()) == 1)


@scenario
def sheets():
    """A checkout that renames one sheet, removes one and adds one, there and back; then with edits pending."""
    with Run('sheets', repository('sheets', SHEETS)) as r:
        for i, branch in enumerate('CACA'):
            n = len(r.live())
            git(r.dir, 'checkout', '-q', branch)
            t = r.wait(lambda: r.state(SCH)[0] == 'clean' and ('ON-EXTRA' in r.all_texts()) == (branch == 'C'), 25)
            time.sleep(4)
            r.check(f'{i}{branch}: taken in', t is not None, (t, r.live()[n:]))
            r.check(f'{i}{branch}: tree as checked out', git(r.dir, 'status', '--short') == '', git(r.dir, 'status', '--short'))
            r.check(f'{i}{branch}: clean', r.state(SCH)[0] == r.state(PCB)[0] == 'clean', (r.state(PCB), r.state(SCH)))
        r.check('no dialog', len(r.titles()) == 3, r.titles())
        # git refuses if the file on disk differs, so the edit is fresh and only in the editor
        for label, mine in (('Load the File', False), ('Keep Mine', True)):
            n = len(r.live())
            r.edit(SCH, f'MINE-{mine}')
            git(r.dir, 'checkout', '-q', 'C')
            r.wait(lambda: r.state(SCH)[0] in ('conflict', 'clean'), 10)
            time.sleep(4)
            r.check(f'{label}: conflict, nothing written', r.state(SCH)[0] == 'conflict' and git(r.dir, 'status', '--short') == '', (r.state(SCH), r.live()[n:]))
            r.press(label, TITLE[SCH])
            r.wait(lambda: r.state(SCH)[0] == 'clean', 15)
            time.sleep(1)
            r.check(f'{label}: result', (f'MINE-{mine}' in r.all_texts()) == mine and ('ON-EXTRA' in r.all_texts()) != mine, r.live()[n:])
            r.check(f'{label}: my edit is in the file or the history', f'MINE-{mine}' in r.file(SCH) or r.history(f'MINE-{mine}') != [])
            r.check(f"{label}: git's root sheet is in the file or the history", 'extra.kicad_sch' in r.file(SCH) or r.history('"extra.kicad_sch"') != [])
            git(r.dir, 'checkout', '-q', '-f', 'A')
            time.sleep(6)
            r.check(f'{label}: back at A', r.state(SCH)[0] == 'clean' and git(r.dir, 'status', '--short', '--untracked-files=no') == '',
                    (r.state(SCH), git(r.dir, 'status', '--short')))
        # Only removed, nothing else changed
        n, sheet = len(r.live()), f'{r.dir}/in_out_conn.kicad_sch'
        os.rename(sheet, f'{r.dir}/in_out_conn.away')
        time.sleep(5)
        r.check('removed alone: said, kept open', r.says('removed or renamed', n), r.live()[n:])
        r.press('Load the File', TITLE[SCH])
        r.check('and loaded without it on request', r.wait(lambda: r.says('Loaded ', n), 15) is not None, r.live()[n:])
        r.edit(SCH, 'AFTER-REMOVAL')
        t = r.saved(SCH, 'AFTER-REMOVAL')
        r.check('the others are saved, no empty sheet is made', t is not None and not os.path.exists(sheet), t)
        n = len(r.live())
        os.rename(f'{r.dir}/in_out_conn.away', sheet)
        t = r.wait(lambda: r.says('Loaded ', n), 15)
        r.check('back: loaded', t is not None, r.live()[n:])


@scenario
def topsheets():
    """Several top-level sheets, none of them the file called as the project."""
    pro = project('topsheets', SHEETS)
    data = json.loads(read(pro))
    data['schematic']['top_level_sheets'] = [{'filename': f'{n}.kicad_sch', 'name': n, 'uuid': str(uuid.uuid4())} for n in ('in_out_conn', 'xilinx')]
    write(pro, json.dumps(data, indent=2) + '\n')
    with Run('topsheets', pro, dialogs=close_errors) as r:
        paths = {n: f'{r.dir}/{n}.kicad_sch' for n in ('in_out_conn', 'xilinx')}
        root = r.file(SCH)
        r.check('opened with both', len(r.sheets()) == 2, [str(s)[:150] for s in r.sheets()])
        for n, path in paths.items():
            r.edit(SCH, f'MINE-{n}', r.sheet(n))
            t = r.wait(lambda: f'MINE-{n}' in read(path), 15)
            r.check(f'{n}: edit saved in its file', t is not None, t)
        for n, path in paths.items():
            write(path, read(path).replace(f'MINE-{n}', f'OUT-{n}'))
            t = r.wait(lambda: f'OUT-{n}' in r.all_texts(), 15)
            r.check(f'{n}: outside change loaded', t is not None, t)
        r.edit(SCH, 'MINE', r.sheet('xilinx'))
        write(paths['xilinx'], read(paths['xilinx']).replace('OUT-xilinx', 'THEIRS-xilinx'))
        r.check('conflict', r.wait(lambda: r.state(SCH)[0] == 'conflict', 10) is not None, (r.state(SCH), r.live()[-3:]))
        r.press('Load the File', TITLE[SCH])
        r.wait(lambda: r.state(SCH)[0] == 'clean', 15)
        r.check('loaded, mine kept', 'THEIRS-xilinx' in r.all_texts() and r.history('MINE') != [], r.live()[-2:])
        r.check('the file called as the project is as it was', r.file(SCH) == root)
        r.kill()
        r.restart()
        r.check('after a crash: both, and nothing to recover', {'OUT-in_out_conn', 'THEIRS-xilinx'} <= r.all_texts() and not r.recovery_offered)


@scenario
def symlinks():
    """Documents that are links, in a project directory reached by a link too."""
    pro = project('symlinks')
    d, top = os.path.dirname(pro), f'{SCRATCH}/symlinks'
    linked = ('pic_programmer.kicad_pcb', 'pic_programmer.kicad_pro', 'pic_sockets.kicad_sch')
    os.makedirs(f'{top}/shared')
    for f in linked:
        os.rename(f'{d}/{f}', f'{top}/shared/{f}')
        os.symlink(f'../../shared/{f}', f'{d}/{f}')
    os.symlink('files', f'{top}/link')
    with Run('symlinks', pro.replace(f'{top}/files', f'{top}/link')) as r:
        real, other = f'{top}/shared/{linked[0]}', f'{top}/shared/other.kicad_pcb'
        links = lambda: all(os.path.islink(f'{d}/{f}') for f in linked)
        r.edit(PCB, 'MINE1')
        t = r.wait(lambda: 'MINE1' in read(real), 15)
        r.check('saved through the link, which stays one', t is not None and links(), t)
        time.sleep(2)
        n = len(r.live())
        time.sleep(3)
        r.check('own save is no outside change', r.live()[n:] == [], r.live()[n:])
        add_text(real, 'OUT1')
        r.check('change of the target is loaded', r.loaded(PCB, 'OUT1') is not None)
        time.sleep(1)
        # The link is pointed elsewhere
        shutil.copy(real, other)
        add_text(other, 'OTHER1')
        os.symlink('../../shared/other.kicad_pcb', f'{d}/new')
        os.replace(f'{d}/new', f'{d}/{linked[0]}')
        r.check('link to another file is loaded', r.loaded(PCB, 'OTHER1') is not None)
        time.sleep(1)
        before = read(real)
        r.edit(PCB, 'MINE2')
        t = r.wait(lambda: 'MINE2' in read(other), 15)
        r.check('and saved there, not to the old one', t is not None and read(real) == before and links(), t)
        add_text(f'{top}/shared/{linked[2]}', 'SHEET1')
        r.check('sheet: loaded', r.wait(lambda: 'SHEET1' in r.all_texts(), 15) is not None)
        time.sleep(1)
        r.edit(PCB, 'MINE3')
        add_text(other, 'OUT3')
        r.check('conflict', r.wait(lambda: r.state(PCB)[0] == 'conflict', 10) is not None, r.state(PCB))
        r.press('Keep Mine', TITLE[PCB])
        time.sleep(4)
        r.check('mine through the link, theirs in the history', 'MINE3' in r.file(PCB) and links() and r.history('OUT3') != [])


# ---- conflicts


@scenario
def conflict():
    """Unsaved edits and an outside change: nothing is written or loaded until the user chooses, and the other side is kept."""
    with Run('conflict', project('conflict')) as r:
        for i, (kind, label) in enumerate(((PCB, 'Keep Mine'), (PCB, 'Load the File'), (SCH, 'Keep Mine'), (SCH, 'Load the File'))):
            tag, mine, theirs = f'{label}, {EXTENSION[kind]}', f'MINE{i}', f'THEIRS{i}'
            r.edit(kind, mine)
            add_text(r.path(kind), theirs)
            time.sleep(4)
            r.check(f'{tag}: conflict', r.state(kind)[0] == 'conflict', r.state(kind))
            untouched = lambda: theirs in r.file(kind) and mine not in r.file(kind)
            r.check(f'{tag}: nothing written, nothing loaded', untouched() and mine in r.texts(kind) and theirs not in r.texts(kind))
            refusal = r.save(kind)
            r.check(f'{tag}: API save refused', bool(refusal), refusal)
            r.bed.key('ctrl+s', TITLE[kind])
            time.sleep(1.5)
            r.check(f"{tag}: the user's save doesn't overwrite, no dialog", untouched() and len(r.titles()) == 3, r.titles())
            if i == 0:
                r.edit(kind, 'MORE')
                r.check(f'{tag}: editing goes on', 'MORE' in r.texts(kind))
            r.press(label, TITLE[kind])
            time.sleep(4)
            winner, loser = (mine, theirs) if label == 'Keep Mine' else (theirs, mine)
            r.check(f'{tag}: the choice is in the file', winner in r.file(kind) and loser not in r.file(kind))
            r.check(f'{tag}: and in the editor', winner in r.texts(kind) and loser not in r.texts(kind))
            r.check(f'{tag}: the other is in the history', r.history(loser) != [], r.history(loser))
            r.check(f'{tag}: clean', r.state(kind)[0] == 'clean', r.state(kind))


@scenario
def keepproject():
    """Keep Mine keeps the project file too, changed or removed by the other program."""
    pro = project('keepproject')
    write(pro, json.dumps(json.loads(read(pro)) | {'text_variables': {'MYVAR': 'mine'}}, indent=2) + '\n')
    with Run('keepproject', pro, NO_AUTOSAVE, editors=(PCB,)) as r:
        r.edit(PCB, 'MINE1')
        add_text(r.path(PCB), 'THEIRS1')
        set_clearance(pro, 0.123, text_variables={})
        time.sleep(4)
        r.check('conflict', r.state(PCB)[0] == 'conflict', r.state(PCB))
        r.press('Keep Mine', TITLE[PCB])
        time.sleep(5)
        r.check('board is mine', 'MINE1' in r.file(PCB) and 'THEIRS1' not in r.file(PCB))
        r.check('project is mine', 'MYVAR' in read(pro) and clearance(pro) != 0.123)
        r.check('theirs is in the history', r.history('0.123') != [] and r.history('THEIRS1') != [])
        r.check('clean', r.state(PCB)[0] == 'clean', r.state(PCB))
        for with_board in (True, False):
            tag, n = 'project file and board removed' if with_board else 'project file removed', len(r.live())
            if with_board:
                r.edit(PCB, 'MINE2')
                add_text(r.path(PCB), 'THEIRS2')
            os.remove(pro)
            time.sleep(6)
            r.press('Keep Mine', TITLE[PCB])
            time.sleep(5)
            r.check(f'{tag}: written again, mine', os.path.exists(pro) and 'MYVAR' in read(pro), r.live()[n:])
            told = [m for m in r.live()[n:] if m.startswith('Saved.')]
            kept = [f for f, c in r.kept().items() if 'THEIRS2' in c]
            claims = [m for m in told if 'by the other program is in' in m]
            r.check(f'{tag}: claims a version only if there is one',
                    bool(claims and (any(f in claims[0] for f in kept) or r.history('THEIRS2'))) if with_board else not claims, told)
            r.check(f'{tag}: nothing owed', r.state(PCB)[0] == 'clean', r.state(PCB))
        r.save(PCB)
        r.bed.key('ctrl+w', TITLE[PCB])
        time.sleep(2)
        r.check('after closing it is still mine', os.path.exists(pro) and 'MYVAR' in read(pro))


@scenario
def roproject():
    """Settings that couldn't be saved because the project file is read-only are kept when the file is loaded."""
    pro = project('roproject')
    os.chmod(pro, 0o444)
    with Run('roproject', pro, NO_AUTOSAVE, editors=(PCB,)) as r:
        from kipy.project_types import TextVariables
        document = r.docs[PCB].get_project()
        if not document._doc.project.path.endswith('/'):
            document._doc.project.path += '/'  # what GetOpenDocuments says is not what SetTextVariables takes
        variables = TextVariables(None)
        variables['MYVAR'] = 'only-in-memory'
        try:
            document.set_text_variables(variables)
        except ApiError as e:
            r.check('refused, but in memory', 'failed to save' in str(e) and 'MYVAR' in document.get_text_variables(), e)
        r.edit(PCB, 'MINE1')
        add_text(r.path(PCB), 'THEIRS1')
        set_clearance(pro, 0.123, text_variables={})
        os.chmod(pro, 0o444)
        time.sleep(4)
        r.check('conflict', r.state(PCB)[0] == 'conflict', r.state(PCB))
        r.press('Load the File', TITLE[PCB])
        time.sleep(5)
        r.check('loaded', 'THEIRS1' in r.texts(PCB))
        r.check('my board is in the history', r.history('MINE1') != [])
        r.check('my settings are in the history', r.history('only-in-memory') != [])


# ---- edits saved by themselves


@scenario
def autosave():
    """Saved after a pause, and undo goes on; not in the middle of a commit."""
    with Run('autosave', project('autosave')) as r:
        for kind in (PCB, SCH):
            path, title, tag = r.path(kind), TITLE[kind], EXTENSION[kind]
            before = tree(r.dir)
            r.edit(kind, 'AUTO')
            t = r.saved(kind, 'AUTO')
            r.check(f'{tag}: saved by itself', t is not None, t)
            time.sleep(1)
            r.check(f'{tag}: only the edited file', changed(before, tree(r.dir)) == [os.path.basename(path)], changed(before, tree(r.dir)))
            r.check(f'{tag}: clean', r.state(kind)[0] == 'clean')
            r.bed.key('ctrl+z', title)
            t = r.wait(lambda: 'AUTO' not in read(path), 15)
            r.check(f'{tag}: undo works after it and is saved', t is not None, t)
            r.bed.key('ctrl+y', title)
            t = r.saved(kind, 'AUTO')
            r.check(f'{tag}: redo too', t is not None, t)
            r.edit(kind, 'FLUSH')
            refused = r.save(kind)
            r.check(f'{tag}: SaveDocument flushes at once', refused is None and 'FLUSH' in read(path), refused)

            commit = r.docs[kind].begin_commit()
            r.edit(kind, 'INCOMMIT')
            time.sleep(5)
            r.check(f'{tag}: not saved while a commit is open', 'INCOMMIT' not in read(path))
            refused = r.save(kind)
            r.check(f'{tag}: SaveDocument refused then', bool(refused), refused)
            add_text(path, 'DURING')
            time.sleep(3)
            r.check(f'{tag}: outside change waits for the commit', 'DURING' not in r.texts(kind))
            r.docs[kind].drop_commit(commit)
            t = r.loaded(kind, 'DURING')
            r.check(f'{tag}: and is loaded when it is dropped', t is not None and 'INCOMMIT' not in r.texts(kind), t)
            r.clean()

            r.edit(kind, 'MODAL')
            r.bed.key('ctrl+comma', title)
            r.check(f'{tag}: preferences open', r.wait(lambda: len(r.titles()) == 4, 6) is not None)
            time.sleep(4)
            r.bed.key('Escape')
            t = r.saved(kind, 'MODAL')
            r.check(f'{tag}: saved after the dialog', t is not None, t)


@scenario
def close():
    """Fresh edits are saved on closing an editor; with autosave and reload off nothing is."""
    with Run('close', project('close'), {'system.file_autosave_delay': 30.0}) as r:
        for kind in (PCB, SCH):
            r.edit(kind, 'LAST')
            r.bed.key('ctrl+w', TITLE[kind])
            t = r.saved(kind, 'LAST', 8)
            time.sleep(1)
            r.check(f'{EXTENSION[kind]}: saved on closing, and closed', t is not None and not r.shown(TITLE[kind]), (t, r.titles()))
        for kind, frame, get in ((PCB, FrameType.FT_PCB_EDITOR, r.api.get_board), (SCH, FrameType.FT_SCHEMATIC_EDITOR, r.api.get_schematic)):
            r.api.open_editor(frame)
            r.docs[kind] = get()
            r.edit(kind, 'DISCARDED')
            r.api.close_editor(frame, force=True)
            r.check(f'{EXTENSION[kind]}: closed by force', r.wait(lambda: not r.shown(TITLE[kind]), 5) is not None, r.titles())
            r.check(f'{EXTENSION[kind]}: that client has said what is to become of the edits', 'DISCARDED' not in r.file(kind))
    with Run('off', project('off'), NO_AUTOSAVE | {'system.file_auto_reload': False}) as r:
        start = tree(r.dir)
        r.edit(PCB, 'UNSAVED')
        time.sleep(15)
        r.check('not saved', changed(start, tree(r.dir)) == [] and r.state(PCB)[0] == 'modified', r.state(PCB))
        n = len(r.live())
        add_text(r.path(SCH), 'OUTSIDE')
        time.sleep(4)
        r.check('asks before loading', 'OUTSIDE' not in r.texts(SCH) and r.live()[n:] != [] and r.state(SCH)[0] == 'file_changed', (r.state(SCH), r.live()[n:]))
        r.bed.key('ctrl+w', TITLE[PCB])
        time.sleep(2)
        r.check('closing asks', len(r.titles()) == 4 and 'UNSAVED' not in r.file(PCB), r.titles())


@scenario
def protected():
    """The user makes a file read-only by its mode while it is open. A rename would replace it all the same."""
    with Run('protected', project('protected')) as r:
        for kind in (PCB, SCH):
            path = r.path(kind)
            os.chmod(path, 0o444)
            before = digest(path)
            r.edit(kind, 'GUARDED')
            time.sleep(5)
            r.check('left alone by the autosave', digest(path) == before)
            refused = r.save(kind)
            r.check('and by an API save', refused is not None and digest(path) == before, refused)
            r.check('said', r.says('write-protected'))
            os.chmod(path, 0o644)
            t = r.saved(kind, 'GUARDED', 20)
            r.check('saved once it is writable', t is not None, t)


@scenario
def full():
    """The disk gets full: a write stops part-way, by a limit on the file size."""
    with Run('full', project('full')) as r:
        limit = lambda n: resource.prlimit(r.pids()[0], resource.RLIMIT_FSIZE, (n, resource.RLIM_INFINITY))
        for size in (200000, 500):  # with the smaller one KiCad's log and settings can't be written either
            for kind in (PCB, SCH):
                tag, before, text = f'{size} {EXTENSION[kind]}', r.file(kind), f'FULL-{size}'
                n = len(r.live())
                limit(size)
                r.edit(kind, text)
                time.sleep(6)
                r.check(f'{tag}: the file is as it was', r.file(kind) == before)
                error = r.save(kind)
                r.check(f'{tag}: saving fails with a reason', bool(error), error)
                if size > 1000:
                    r.check(f'{tag}: said', r.says('not saved', n) or r.says('could not', n), r.live()[n:])
                r.check(f'{tag}: still an unsaved edit', r.state(kind)[0] == 'modified', r.state(kind))
                limit(-1)
                t = r.saved(kind, text, 25)
                r.check(f'{tag}: room again: saved by itself', t is not None and r.clean(5) is not None, (t, r.state(kind)))
        for kind in (PCB, SCH):
            tag = f'conflict {EXTENSION[kind]}'
            r.edit(kind, 'MINE')
            limit(500)
            add_text(r.path(kind), 'OUT1')
            r.wait(lambda: r.state(kind)[0] == 'conflict', 10)
            time.sleep(1)
            r.press('Load the File', TITLE[kind])
            time.sleep(5)
            r.check(f'{tag}: nothing loaded while mine can be kept nowhere', 'MINE' in r.texts(kind), r.state(kind))
            r.press('Keep Mine', TITLE[kind])
            time.sleep(5)
            r.check(f'{tag}: nor overwritten', 'OUT1' in r.file(kind) and balanced(r.path(kind)), r.state(kind))
            limit(-1)
            time.sleep(1)
            if r.state(kind)[0] == 'conflict':
                r.press('Keep Mine', TITLE[kind])
            t = r.saved(kind, 'MINE', 20)
            r.check(f'{tag}: room again, mine is saved and theirs in the history', t is not None and r.history('OUT1') != [], (t, r.state(kind)))
        r.check('alive', len(r.pids()) == 1)


@scenario
def saveas():
    """Save As in a board editor of its own, during a conflict: the new file is mine, the old one stays theirs."""
    with Run('saveas', project('saveas'), editors=()) as r:
        path, other = r.path(PCB), f'{r.dir}/copy/other.kicad_pcb'
        r.kill()
        for lock in glob.glob(f'{r.dir}/~*.lck'):
            os.remove(lock)
        r.restart((PCB,), ('pcbnew', path))
        os.mkdir(os.path.dirname(other))
        r.edit(PCB, 'MINE1')
        add_text(path, 'OUT1')
        r.check('conflict', r.wait(lambda: r.state(PCB)[0] == 'conflict', 10) is not None, r.state(PCB))
        theirs = read(path)
        r.bed.key('ctrl+shift+s', TITLE[PCB])
        time.sleep(2)
        r.bed.key('ctrl+a')
        r.bed.type(other)
        r.bed.key('Return')
        t = r.wait(lambda: os.path.exists(other) and 'MINE1' in read(other), 15)
        time.sleep(3)
        r.check('new file is mine', t is not None and 'OUT1' not in read(other), r.titles())
        r.check('old file is theirs, untouched', read(path) == theirs)
        r.docs = {PCB: r.api.get_board()}
        r.check('no conflict any more', r.state(PCB)[0] == 'clean', r.state(PCB))
        r.edit(PCB, 'MINE2')
        t = r.wait(lambda: 'MINE2' in read(other), 15)
        r.check('edits go to the new file', t is not None and read(path) == theirs, t)
        add_text(path, 'OUT2')
        time.sleep(3)
        r.check('the old file is not looked at any more', r.state(PCB)[0] == 'clean' and 'OUT2' not in r.texts(PCB), r.state(PCB))
        add_text(other, 'OUT3')
        r.check('the new one is', r.loaded(PCB, 'OUT3') is not None)


@scenario
def lockedsaveas():
    """Save As in an editor of its own while the project is open in another KiCad: that one is about the old place, the new has a
    project, unless it is not wanted."""
    pro = project('lockedsaveas')
    with Run('lockedsaveas', pro, editors=()) as other, Run('lockedsaveas-b', project('lockedsaveas-b'), editors=()) as r:
        other.check('has the lock', os.path.exists(f'{other.dir}/~{other.stem}.kicad_pro.lck'))
        before = read(pro)
        r.base, r.dir = other.base, other.dir
        for kind, program in ((PCB, 'pcbnew'), (SCH, 'eeschema')):
            for wanted in (True, False) if kind == SCH else (True,):  # the board editor asks only if it has no project
                r.kill()
                r.restart((kind,), (program, r.path(kind)))
                new = f'{r.dir}/{program}-{wanted}/new'
                os.mkdir(os.path.dirname(new))
                tag, path = f'{program}, project {"" if wanted else "not "}wanted', f'{new}.{EXTENSION[kind]}'
                r.bed.key('ctrl+shift+s', TITLE[kind])
                time.sleep(2)
                if not wanted:
                    r.check(f'{tag}: unticked', r.press('Create a new project for this schematic'))
                    r.bed.key('alt+n')  # the name
                r.bed.key('ctrl+a')
                r.bed.type(path)
                r.bed.key('Return')
                r.check(f'{tag}: written', r.wait(lambda: os.path.exists(path), 15) is not None, r.titles())
                time.sleep(3)
                r.docs = {kind: r.api.get_board() if kind == PCB else r.api.get_schematic()}
                r.edit(kind, 'MINE')
                r.check(f'{tag}: edits go there', r.wait(lambda: 'MINE' in read(path), 15) is not None and 'MINE' not in r.file(kind), r.state(kind))
                r.check(f'{tag}: nothing left to save', r.clean() is not None, r.state(kind))
                r.check(f'{tag}: project file', os.path.exists(f'{new}.kicad_pro') == wanted, os.listdir(os.path.dirname(new)))
                if wanted:
                    r.check(f'{tag}: locked', os.path.exists(f'{os.path.dirname(new)}/~new.kicad_pro.lck'), os.listdir(os.path.dirname(new)))
                r.bed.key('ctrl+q', TITLE[kind])
                r.check(f'{tag}: closed', r.wait(lambda: not r.titles(), 15) is not None, r.titles())
                r.check(f'{tag}: project file after closing', os.path.exists(f'{new}.kicad_pro') == wanted)
                r.check(f'{tag}: the old project is untouched', read(pro) == before and os.path.exists(f'{r.dir}/~{r.stem}.kicad_pro.lck'))
        # A document that has no project gets none, and there is nothing to complain about
        for kind, program in ((PCB, 'pcbnew'), (SCH, 'eeschema')):
            r.kill()
            r.base = f'{other.dir}/{program}-alone/{other.stem}'
            os.mkdir(os.path.dirname(r.base))
            for sheet in glob.glob(f'{other.dir}/*.{EXTENSION[kind]}'):
                shutil.copy(sheet, os.path.dirname(r.base))
            r.restart((kind,), (program, r.path(kind)))
            r.edit(kind, 'MINE')
            r.check(f'{program}, alone: saved', r.saved(kind, 'MINE') is not None and r.clean() is not None, (r.state(kind), r.live()))
            r.bed.key('ctrl+q', TITLE[kind])
            r.check(f'{program}, alone: closed without a question', r.wait(lambda: not r.titles(), 15) is not None, r.titles())
            r.check(f'{program}, alone: no project file', not os.path.exists(f'{r.base}.kicad_pro'))


@scenario
def takensaveas():
    """Save As in an editor of its own onto a project that is open in another KiCad, or whose file can't be written: nothing is written,
    neither there nor in the project it came from."""
    with Run('takensaveas', project('takensaveas'), editors=()) as other, Run('takensaveas-b', project('takensaveas-b'), editors=()) as r:
        other.check('has the lock', os.path.exists(f'{other.dir}/~{other.stem}.kicad_pro.lck'))
        blocked = f'{r.dir}/blocked/new'
        os.makedirs(f'{blocked}.kicad_pro')
        for kind, program in ((SCH, 'eeschema'), (PCB, 'pcbnew')):
            for tag, target in (('open elsewhere', other.path(kind)), ('not writable', f'{blocked}.{EXTENSION[kind]}')):
                if kind == PCB and target == other.path(kind):
                    os.remove(f'{other.base}.kicad_pro')    # the board editor makes a project only where there is none
                tag = f'{program}, {tag}'
                r.kill()
                r.restart((kind,), (program, r.path(kind)))
                r.edit(kind, 'EARLIER')
                r.saved(kind, 'EARLIER')
                r.clean()
                before, titles = (tree(other.dir), tree(r.dir)), r.titles()
                r.bed.key('ctrl+shift+s', TITLE[kind])
                time.sleep(2)
                r.bed.key('ctrl+a')
                r.bed.type(target)
                r.bed.key('Return')
                time.sleep(2)
                if os.path.exists(target):
                    r.press('Replace')
                    if kind == SCH and r.wait(lambda: r.shown('Save Warning'), 10) is not None:     # the sheet below it
                        time.sleep(0.5)
                        r.press('Overwrite Files', 'Save Warning')
                r.check(f'{tag}: told', r.wait(lambda: r.shown('Error'), 15) is not None, r.titles())
                r.shot(f'told-{tag}')
                for _ in range(3):
                    if r.titles() != titles:
                        r.bed.key('Return')
                        time.sleep(1.5)
                r.check(f'{tag}: nothing was written', (tree(other.dir), tree(r.dir)) == before,
                        (changed(before[0], tree(other.dir)), changed(before[1], tree(r.dir))))
                r.docs = {kind: r.api.get_board() if kind == PCB else r.api.get_schematic()}
                r.edit(kind, 'MINE')
                r.check(f'{tag}: edits go where they went', r.saved(kind, 'MINE') is not None and tree(other.dir) == before[0], r.state(kind))
                r.bed.key('ctrl+q', TITLE[kind])
                r.check(f'{tag}: closed', r.wait(lambda: not r.titles(), 15) is not None, r.titles())
                r.check(f'{tag}: the project file still names its own schematic', 'takensaveas/' not in r.file(kind) and
                        all(s.get('filename', '').endswith(f'{r.stem}.kicad_sch') and '/' not in s['filename']
                            for s in json.loads(read(f'{r.base}.kicad_pro')).get('schematic', {}).get('top_level_sheets', [])))


@scenario
def failed_request():
    """A request that fails must not hold up the autosave."""
    with Run('failed_request', project('failed_request')) as r:
        for kind in (PCB, SCH):
            for command, answer in ((ec.CreateItems, ec.CreateItemsResponse), (ec.UpdateItems, ec.UpdateItemsResponse)):
                request = command()
                request.header.document.CopyFrom(r.docs[kind].document)
                request.items.add().type_url = 'type.googleapis.com/kiapi.nonsense'
                r.send(request, answer)
            request = ec.DeleteItems()
            request.header.document.CopyFrom(r.docs[kind].document)
            request.item_ids.add().value = str(uuid.uuid4())
            r.send(request, ec.DeleteItemsResponse)
            r.edit(kind, 'AFTER-FAILURE')
            t = r.saved(kind, 'AFTER-FAILURE')
            r.check(f'{EXTENSION[kind]}: autosave goes on, and an API save', t is not None and r.save(kind) is None, t)


# ---- what holds a load up


@scenario
def otherbusy():
    """The project file changes while the schematic editor draws a wire, and while a client has a commit open there."""
    with Run('otherbusy', project('otherbusy')) as r:
        pro, title = f'{r.base}.kicad_pro', TITLE[SCH]
        n, wires = len(r.live()), r.file(SCH).count('(wire')
        r.bed.key('Escape', title)
        r.bed.click(1500, 900, title)
        r.bed.key('w', title)
        r.bed.click(1500, 900, title)
        time.sleep(0.5)
        set_clearance(pro, 0.111)
        time.sleep(4)
        r.check('nothing taken in while a wire is drawn', not r.says('Loaded ', n), r.live()[n:])
        r.bed.click(1600, 900, title, double=True)
        time.sleep(1)
        r.bed.key('Escape', title)
        t = r.wait(lambda: r.says('Loaded ', n), 15)
        r.check('then taken in, and the wire is there', t is not None and r.wait(lambda: r.file(SCH).count('(wire') > wires, 10) is not None, (t, r.live()[n:]))
        commit, n = r.docs[SCH].begin_commit(), len(r.live())
        r.edit(SCH, 'STAGED')
        set_clearance(pro, 0.112)
        time.sleep(4)
        r.check("nothing taken in during a client's commit", not r.says('Loaded ', n), r.live()[n:])
        r.docs[SCH].push_commit(commit, 'test')
        r.wait(lambda: 'STAGED' in r.file(SCH), 20)
        r.clean()
        r.check('then both', 'STAGED' in r.file(SCH) and clearance(pro) == 0.112 and r.says('Loaded ', n), r.live()[n:])


@scenario
def typing():
    """A value typed into the properties panel and not entered yet holds a load up; one that is only open doesn't."""
    row = {PCB: (220, 345), SCH: (220, 204)}  # Text, in the panel of the window at its place
    with Run('typing', project('typing'), NO_AUTOSAVE) as r:
        for kind in (PCB, SCH):
            tag, title = EXTENSION[kind], TITLE[kind]
            made = r.edit(kind, 'SELECTME', x=60, y=40)
            r.save(kind)
            r.docs[kind].add_to_selection(made)
            time.sleep(1.5)
            r.bed.click(*row[kind], title)
            time.sleep(0.5)
            r.bed.key('ctrl+a', title)
            r.bed.type('TYPED')
            time.sleep(0.5)
            n = len(r.live())
            add_text(r.path(kind), 'OUT1')
            time.sleep(5)
            r.check(f'{tag}: waits and says so', 'OUT1' not in r.texts(kind) and r.says('the text you are typing', n), (r.state(kind), r.live()[n:]))
            r.bed.key('Return', title)
            time.sleep(4)
            r.check(f'{tag}: entered, a conflict', r.state(kind)[0] == 'conflict' and 'TYPED' in r.texts(kind), r.state(kind))
            r.press('Keep Mine', title)
            time.sleep(3)
            r.check(f'{tag}: what was typed is saved', 'TYPED' in r.file(kind))
        for kind in (PCB, SCH):
            r.bed.click(*row[kind], TITLE[kind])
            time.sleep(0.5)
            add_text(r.path(kind), 'OUT2')
            t = r.loaded(kind, 'OUT2', 10)
            r.check(f'{EXTENSION[kind]}: an open value nobody typed into does not matter', t is not None, t)


def fields_table(kind):
    """The table of all fields: what is typed there and not applied holds a load up."""
    name, title = ('symtable', 'Symbol Fields Table') if kind == SCH else ('fptable', 'Footprint Fields Table')
    value = (1025, 199) if kind == SCH else (695, 217)  # of the third row, in the window at its place
    with Run(name, project(name), editors=(kind,)) as r:
        path = r.path(kind)

        def show():
            for _ in range(3):  # an action is dropped while the editor is still busy with a load
                if not r.shown(title):
                    r.menu(SCH, 'Tools', 'Bulk Edit Symbol Fields...') if kind == SCH else r.api.run_action('pcbnew.EditorControl.editFootprintFields')
                    r.wait(lambda: r.shown(title), 8)
            time.sleep(1.5)
            r.bed.place(title, 351, 175, 1198, 690)
            time.sleep(1)
        show()
        n = len(r.live())
        add_text(path, 'OUT0')
        t = r.loaded(kind, 'OUT0')
        r.check('unedited table: loaded', t is not None, (t, r.live()[n:]))
        r.check('no question', set(r.titles()) <= {t for t in r.titles() if any(x in t for x in (title, TITLE[kind], 'KiCad'))}, r.titles())
        time.sleep(1)
        before = tree(r.dir)
        for typed in (False, True):
            show()
            if typed:
                r.bed.click(*value, title)
                r.bed.key('F2', title)
                time.sleep(0.5)
                r.bed.key('ctrl+a', title)
                r.bed.type('GIVEN-UP')
                r.bed.key('Return', title)
                time.sleep(0.5)
            r.press('Cancel', title)
            time.sleep(1)
            if typed and r.shown(title):
                r.press('Discard Changes')
            r.wait(lambda: not r.shown(title), 5)
            time.sleep(4)
            r.check(f'cancelled{" and discarded" * typed}: no edit', not r.shown(title) and r.state(kind)[0] == 'clean' and changed(before, tree(r.dir)) == [],
                    (r.titles(), r.state(kind), changed(before, tree(r.dir))))
        show()
        r.bed.click(*value, title)
        r.bed.key('F2', title)
        time.sleep(0.5)
        r.bed.key('ctrl+a', title)
        r.bed.type('TYPED')
        n = len(r.live())
        add_text(path, 'OUT1')
        time.sleep(5)
        r.check('open cell: table stays, nothing loaded', r.shown(title) and 'OUT1' not in r.texts(kind), r.live()[n:])
        r.bed.key('Return', title)
        time.sleep(4)
        r.check('edited: table stays, nothing loaded', r.shown(title) and 'OUT1' not in r.texts(kind), r.titles())
        r.check('said', r.says('changed by another program', n), r.live()[n:])
        r.press('OK', title)
        time.sleep(4)
        if r.state(kind)[0] == 'conflict':  # of the symbol's sheet, if that isn't the one changed outside, it is saved at once
            r.press('Keep Mine', TITLE[kind])
            time.sleep(4)
        r.check('applied: clean in the end', r.state(kind)[0] == 'clean', r.state(kind))
        files = [path] if kind == PCB else glob.glob(f'{r.dir}/*.kicad_sch')
        r.check('what was typed is in the file', any('TYPED' in read(f) for f in files))
        r.check('theirs is in the file or the history', 'OUT1' in read(path) or r.history('OUT1') != [])


@scenario
def symtable():
    fields_table(SCH)


@scenario
def fptable():
    fields_table(PCB)


@scenario
def simulator():
    """An open simulator holds a load up: its results are of the schematic it was started with."""
    with Run('simulator', project('simulator'), editors=(SCH,)) as r:
        r.menu(SCH, 'Inspect', 'Simulator')
        r.check('open', r.wait(lambda: r.shown('imulator'), 15) is not None, r.titles())
        time.sleep(3)
        windows, n = sorted(r.titles()), len(r.live())
        add_text(r.path(SCH), 'OUT1')
        time.sleep(6)
        r.check('stays, no question', sorted(r.titles()) == windows, r.titles())
        r.check('waits and says so', 'OUT1' not in r.texts(SCH) and r.says('imulator', n), r.live()[n:])
        r.check('state', r.state(SCH)[0] == 'file_changed', r.state(SCH))
        r.bed.key('ctrl+w', 'imulator')
        t = r.loaded(SCH, 'OUT1', 20)
        r.check('loaded once it is closed', t is not None, (r.titles(), r.live()[n:]))
    # A project whose compatibility mode the simulator replaces
    with Run('simdefault', project('simdefault', 'complex_hierarchy/complex_hierarchy'), NO_AUTOSAVE, editors=(SCH,)) as r:
        before = tree(r.dir)
        r.menu(SCH, 'Inspect', 'Simulator')
        r.check('open', r.wait(lambda: r.shown('imulator'), 15) is not None, r.titles())
        time.sleep(3)
        r.bed.key('ctrl+w', 'imulator')
        r.check('closed without a question', r.wait(lambda: not r.shown('imulator'), 10) is not None, r.titles())
        r.check('no edit', r.state(SCH)[0] == 'clean', r.state(SCH))
        r.bed.key('ctrl+w', TITLE[SCH])
        r.check('nor on closing the editor', r.wait(lambda: len(r.titles()) == 1, 10) is not None and changed(before, tree(r.dir)) == [],
                (r.titles(), changed(before, tree(r.dir))))


@scenario
def dialogs():
    """Windows on the selection that stay open beside the editor hold a load up until they are closed."""
    with Run('dialogs', project('dialogs'), editors=(PCB,)) as r:
        for i, action in enumerate(('pcbnew.Array.createArray', 'pcbnew.PositionRelative.positionRelative')):
            made = r.edit(PCB, f'SELECT{i}', x=60, y=40)
            r.saved(PCB, f'SELECT{i}')
            r.clean()
            r.docs[PCB].add_to_selection(made)
            time.sleep(1)
            before = set(r.titles())
            r.api.run_action(action)
            r.wait(lambda: set(r.titles()) - before, 8)
            new = set(r.titles()) - before
            r.check(f'{action}: open', len(new) == 1, new)
            n = len(r.live())
            add_text(r.path(PCB), f'OUT{i}')
            time.sleep(5)
            r.check(f'{action}: waits and says so', f'OUT{i}' not in r.texts(PCB) and r.says('is closed', n), (r.state(PCB), r.live()[n:]))
            r.bed.key('Escape', new.pop())
            t = r.loaded(PCB, f'OUT{i}')
            r.check(f'{action}: closed, loaded', t is not None, (r.titles(), r.live()[n:]))


@scenario
def groups():
    """The properties of a group stay open beside the editor and hold on to it: closed by a load, which waits for what is typed there."""
    pro = project('groups')
    for e, item in (('kicad_pcb', 'gr_text'), ('kicad_sch', 'text')):
        path = pro.replace('.kicad_pro', f'.{e}')
        for i in range(2):
            add_text(path, f'MEMBER{i}', x=60, y=40 + 10 * i)
        members = [re.search(rf'\({item} "MEMBER{i}".*?\(uuid "([^"]*)"', read(path), re.S)[1] for i in range(2)]
        write(path, read(path).rstrip()[:-1] + f'\t(group "BEFORE"\n\t\t(uuid "{uuid.uuid4()}")\n\t\t(members "{members[0]}" "{members[1]}")\n\t)\n)\n')
    with Run('groups', pro, NO_AUTOSAVE) as r:
        for kind in (PCB, SCH):
            tag, dialog = EXTENSION[kind], 'Group Properties'

            def show():
                if kind == SCH:  # without `live` its canvas has lost the keyboard after a load, see focus
                    r.bed.click(1100, 700, TITLE[kind])
                    time.sleep(1)
                r.docs[kind].clear_selection()
                r.docs[kind].add_to_selection(r.docs[kind].get_groups())
                time.sleep(1)
                r.bed.key('e', TITLE[kind])
                r.check(f'{tag}: open', r.wait(lambda: r.shown(dialog), 8) is not None, r.titles())
                time.sleep(1)
            show()
            add_text(r.path(kind), 'OUT0')
            t = r.loaded(kind, 'OUT0')
            r.check(f'{tag}: nothing typed: loaded, and the dialog is gone', t is not None and not r.shown(dialog), (t, r.titles()))
            time.sleep(1)
            show()
            n, place = len(r.live()), r.find('Group name:', dialog)
            r.bed.click(place[0] + 150, place[1])
            r.bed.key('ctrl+a', dialog)
            r.bed.type('TYPED')
            add_text(r.path(kind), 'OUT1')
            time.sleep(5)
            r.check(f'{tag}: typed: waits and says so', r.shown(dialog) and 'OUT1' not in r.texts(kind) and r.says('is closed', n), r.live()[n:])
            r.press('OK', dialog)
            r.wait(lambda: r.state(kind)[0] == 'conflict', 10)
            r.check(f'{tag}: applied, a conflict', r.state(kind)[0] == 'conflict' and not r.shown(dialog), (r.state(kind), r.titles()))
            r.press('Keep Mine', TITLE[kind])
            time.sleep(4)
            r.check(f'{tag}: what was typed is in the file, theirs in the history', '"TYPED"' in r.file(kind) and r.history('OUT1') != [], r.state(kind))
            show()  # and given up
            place = r.find('Group name:', dialog)
            r.bed.click(place[0] + 150, place[1])
            r.bed.type('GIVEN-UP')
            add_text(r.path(kind), 'OUT2')
            time.sleep(4)
            r.press('Cancel', dialog)
            t = r.loaded(kind, 'OUT2')
            r.check(f'{tag}: cancelled: loaded', t is not None and 'GIVEN-UP' not in r.file(kind), (t, r.state(kind)))
        # Another sheet of the same schematic
        show()
        place = r.find('Group name:', dialog)
        r.bed.click(place[0] + 150, place[1])
        r.bed.key('ctrl+a', dialog)
        r.bed.type('ELSEWHERE')
        r.bed.key('Next', TITLE[SCH])
        time.sleep(2)
        r.check('another sheet: the dialog stays', r.shown(dialog), r.titles())
        r.press('OK', dialog)
        time.sleep(1)
        r.save(SCH)
        r.check('another sheet: applied', '"ELSEWHERE"' in r.file(SCH) and not r.shown(dialog))
        r.bed.key('ctrl+z', TITLE[SCH])
        time.sleep(1)
        r.save(SCH)
        r.check('another sheet: undone', '"ELSEWHERE"' not in r.file(SCH) and '"TYPED"' in r.file(SCH), r.state(SCH))
        r.check('alive', len(r.pids()) == 1)


@scenario
def assignments():
    """Assign Footprints has its list from before a load: only what the person assigned there is applied, also to a symbol that another
    program has given another reference since."""
    pro = project('assignments')
    path = pro.replace('.kicad_pro', '.kicad_sch')

    def symbols():
        """{id: (reference, footprint)} of the root sheet"""
        found = {}
        for block in re.findall(r'\n\t\(symbol\n.*?\n\t\)', read(path), re.S):
            fields = dict(re.findall(r'\n\t\t\(property "(\w+)" "([^"]*)"', block))
            if not fields['Reference'].startswith('#'):
                found[re.search(r'\n\t\t\(uuid "([^"]*)"', block)[1]] = fields['Reference'], fields['Footprint']
        return found
    with Run('assignments', pro, editors=(SCH,)) as r:
        before = symbols()
        r.menu(SCH, 'Tools', 'Assign Footprints...')
        r.check('open', r.wait(lambda: r.shown('Assign Footprints'), 30) is not None, r.titles())
        time.sleep(8)
        r.bed.place('Assign Footprints', 0, 0, 1600, 900)
        time.sleep(1)
        r.bed.click(800, 300, 'Assign Footprints')
        r.bed.key('Home', 'Assign Footprints')
        time.sleep(0.5)
        r.bed.key('Delete', 'Assign Footprints')
        time.sleep(1)
        r.shot('cleared', 'Assign Footprints')
        # The first in the list has no footprint any more.  Outside, that one gets another reference and one more another footprint
        first = min((v for v in before.values() if v[1]), key=lambda v: (re.match(r'\D+', v[0])[0], int(re.search(r'\d+', v[0])[0])))
        mine = next(k for k, v in before.items() if v == first)
        theirs = next(k for k, v in before.items() if v[1] and v != first)
        text = read(path).replace(f'"{first[0]}"', '"X77"')
        block = next(b for b in re.findall(r'\n\t\(symbol\n.*?\n\t\)', text, re.S) if f'"{theirs}"' in b)
        write(path, text.replace(block, block.replace(f'"Footprint" "{before[theirs][1]}"', '"Footprint" "Other:ONE"')))
        n = len(r.live())
        r.check('loaded meanwhile', r.wait(lambda: r.says('Loaded ', n), 20) is not None, r.live()[n:])
        r.press('Apply, Save Schematic && Continue', 'Assign Footprints') or r.press('Apply, Save Schematic & Continue', 'Assign Footprints')
        r.check('applied', r.wait(lambda: symbols()[mine][1] == '', 15) is not None, (first, symbols()[mine]))
        r.clean()
        now = symbols()
        r.check('to the symbol it was meant for', now[mine] == ('X77', ''), now[mine])
        r.check('the footprint another program has set stays', now[theirs][1] == 'Other:ONE', now[theirs])
        r.check('nothing else is changed', {k: v for k, v in now.items() if k not in (mine, theirs)}
                == {k: v for k, v in before.items() if k not in (mine, theirs)})
        r.check('alive', len(r.pids()) == 1)


@scenario
def boardsettings():
    """What only the board editor holds of the project file, a named view and the drawing sheet, outlives a load and is saved."""
    def save_view(r, title):
        r.bed.focus(title)
        time.sleep(0.5)
        place = r.find('Viewports (Shift+Tab):', title)
        r.bed.click(place[0], place[1] + 27)
        time.sleep(0.7)
        r.bed.key('Down')  # to Save viewport...; the entries are no labels, so press() doesn't find them
        r.bed.key('Return')
        r.check('asks for a name', r.wait(lambda: r.shown('Save Viewport'), 5) is not None, r.titles())
        time.sleep(0.5)
        r.bed.key('ctrl+a', 'Save Viewport')
        r.bed.type('MYVIEW')
        r.bed.key('Return', 'Save Viewport')
        time.sleep(0.5)

    for name, more in (('boardsettings', {}), ('boardsettings-unsaved', NO_AUTOSAVE)):
        with Run(name, project(name), more, editors=(PCB,)) as r:
            title, pro = TITLE[PCB], f'{r.base}.kicad_pro'
            write(f'{r.dir}/mine.kicad_wks', '(kicad_wks (version 20231118) (generator "pl_editor") (setup (textsize 1.5 1.5) (linewidth 0.15) '
                                             '(textlinewidth 0.15) (left_margin 10) (right_margin 10) (top_margin 10) (bottom_margin 10)))\n')

            def views():
                data = json.loads(read(pro))
                return [v['name'] for v in data['board'].get('viewports', [])], data['pcbnew']['page_layout_descr_file']
            save_view(r, title)
            r.menu(PCB, 'File', 'Page Settings...')
            r.wait(lambda: r.find('File:', 'Page Settings'), 5)
            time.sleep(0.5)
            place = r.find('File:', 'Page Settings')
            r.bed.click(place[0] + 150, place[1])
            r.bed.key('ctrl+a')
            r.bed.type('mine.kicad_wks')
            time.sleep(0.3)
            r.press('OK', 'Page Settings')
            r.check('page settings taken', r.wait(lambda: not r.shown('Page Settings'), 5) is not None, r.titles())
            mine = (['MYVIEW'], 'mine.kicad_wks')
            if not more:
                r.check('saved with the board', r.clean() is not None and views() == mine, (r.state(PCB), views()))
                add_text(r.path(PCB), 'OUT1')
                r.check('loaded', r.loaded(PCB, 'OUT1') is not None, r.live())
            else:
                add_text(r.path(PCB), 'OUT1')
                r.check('a conflict', r.wait(lambda: r.state(PCB)[0] == 'conflict', 10) is not None, r.state(PCB))
                r.press('Load the File', title)
                r.check('loaded', r.loaded(PCB, 'OUT1') is not None, r.live())
                r.check('mine are not in the project file, and it says so', views() != mine and r.state(PCB)[0] == 'modified', (r.state(PCB), views()))
            time.sleep(2)
            r.edit(PCB, 'MINE')
            r.save(PCB)
            r.bed.key('ctrl+w', title)
            r.check('closed without a question', r.wait(lambda: len(r.titles()) == 1, 10) is not None, r.titles())
            time.sleep(1)
            r.check('the project file has them after it', views() == mine, views())
    with Run('boardsettings-both', project('boardsettings-both'), NO_AUTOSAVE) as r:  # whichever editor sees the change first
        pro = f'{r.base}.kicad_pro'
        time.sleep(2)
        save_view(r, TITLE[PCB])
        data = json.loads(read(pro))
        data['text_variables'] = {'THEIRS': 'x'}
        write(pro, json.dumps(data, indent=2) + '\n')
        r.check('a view alone: asks before the project file is loaded', r.wait(lambda: r.says('until you choose'), 10) is not None, (r.state(PCB), r.state(SCH), r.live()))
        time.sleep(1)
        r.press('Keep Mine', next(t for t in TITLE.values() if r.find('Keep Mine', t)))
        r.check('kept, theirs in the history', r.wait(lambda: 'MYVIEW' in read(pro), 10) is not None and r.history('THEIRS') != [], r.live())


@scenario(needs='live')
def focus():
    """Ctrl+Z reaches the document after a load, in both editors: `live` gives the canvas its focus back."""
    with Run('focus', project('focus')) as r:
        for kind in (PCB, SCH):
            title = TITLE[kind]
            r.bed.click(1100, 700, title)
            r.bed.key('Escape', title)
            for i in range(2):
                r.clean(15)
                add_text(r.path(kind), f'OUT{i}')
                r.check(f'{title} {i}: loaded', r.loaded(kind, f'OUT{i}') is not None)
                time.sleep(1)
                r.edit(kind, 'UNDOME')
                time.sleep(1.5)
                r.bed.key('ctrl+z', title)
                r.check(f'{title} {i}: ctrl+z', r.wait(lambda: 'UNDOME' not in r.texts(kind), 4, 0.2) is not None)


@scenario(needs='live')
def front():
    """What another program writes brings no window to the front: the person may be typing in another."""
    with Run('front', project('front')) as r:
        for kind, other in ((PCB, SCH), (SCH, PCB)):
            r.bed.click(1100, 700, TITLE[other])
            r.bed.key('Escape', TITLE[other])
            before = r.bed.active().strip('*')
            r.clean(15)
            add_text(r.path(kind), 'OUT')
            r.check(f'{TITLE[kind]}: loaded', r.loaded(kind, 'OUT') is not None)
            time.sleep(1)
            r.check(f'{TITLE[other]} stays in front', TITLE[other] in before and r.bed.active().strip('*') == before, f'{before!r}, then {r.bed.active()!r}')
            # They go back to it without a click, by the window list: all keys arrive
            r.edit(kind, 'FIRST')
            r.edit(kind, 'SECOND')
            r.bed.focus(TITLE[kind])
            time.sleep(1)
            for gone in 'SECOND', 'FIRST':
                r.bed.key('ctrl+z', TITLE[kind])
                r.check(f'{TITLE[kind]}, gone back to: ctrl+z takes back {gone}', r.wait(lambda: gone not in r.texts(kind), 4, 0.2) is not None)


# ---- older projects, read-only until converted


OLDER = ('xilinx', 'in_out_conn')
OLDER_SHEETS = {f'{n}.kicad_sch' for n in (*OLDER, os.path.basename(SHEETS))}


@scenario
def readonly():
    """An older project opened read-only: nothing is written, whatever is tried; then converted by button and by API."""
    pro = project('readonly', SHEETS, as_shipped=True)
    versions = {version(pro.replace('.kicad_pro', f'.{e}')) for e in EXTENSION.values()}
    with Run('readonly', pro, choice='Return') as r:
        locked = ('clean', True)
        r.check('asked once for both editors', r.asked == 1, r.asked)
        start = tree(r.dir)
        r.check('state tells', r.state(PCB) == r.state(SCH) == locked, (r.state(PCB), r.state(SCH)))
        r.check('titles tell', sum('[Read Only]' in t for t in r.titles()) == 2, r.titles())
        for kind, title in TITLE.items():
            before = r.texts(kind)
            for what, call in (('edit', lambda: r.edit(kind, 'REFUSED')), ('save', r.docs[kind].save)):
                try:
                    call()
                    r.check(f'{title}: API {what} refused', False)
                except ApiError as e:
                    r.check(f'{title}: API {what} refused', True, e)
            # A selected footprint would take the schematic editor to the sheet of its symbol
            some = (r.docs[PCB].get_tracks() if kind == PCB else r.docs[SCH].get_symbols())[:1]
            r.bed.click(1000, 940, title)
            for keys in ('select', 'Delete', 'select', 'm', 'Escape', 'select', 'r', 'ctrl+v', 'Escape', 'w', 'Escape', 'x', 'Escape', 'ctrl+z', 'ctrl+s'):
                r.docs[kind].add_to_selection(some) if keys == 'select' else r.bed.key(keys, title)
                time.sleep(0.3)
            r.bed.click(1000, 940, title)
            time.sleep(1)
            r.check(f'{title}: keys changed nothing', r.texts(kind) == before and r.state(kind) == locked, r.state(kind))
            r.check(f'{title}: no dialog', len(r.titles()) == 3, r.titles())
            for _ in range(2):
                r.bed.key('Escape')
        time.sleep(12)
        r.check('nothing written', changed(start, tree(r.dir)) == [], changed(start, tree(r.dir)))
        for kind in (PCB, SCH):
            add_text(r.path(kind), 'OUTSIDE')
            t = r.loaded(kind, 'OUTSIDE')
            r.check('outside change taken in, still read-only, no question', t is not None and r.state(kind) == locked and len(r.titles()) == 3, (t, r.titles()))

        r.kill()
        r.asked, r.choice = 0, 'Escape'
        r.restart()
        r.check('asked again next time; closing the question is read-only', r.asked == 1 and r.state(PCB) == r.state(SCH) == locked, r.asked)
        r.choice, old = None, tree(r.dir)
        r.press('Convert', TITLE[PCB])
        time.sleep(4)
        r.check('button converts the board only', changed(old, tree(r.dir)) == [f'{r.stem}.kicad_pcb'] and r.state(PCB) == ('clean', False)
                and r.state(SCH) == locked, (r.state(PCB), changed(old, tree(r.dir))))
        old = tree(r.dir)
        refused = r.convert(SCH)
        r.check('ConvertDocument converts all sheets', refused is None and set(changed(old, tree(r.dir))) == OLDER_SHEETS and r.state(SCH) == ('clean', False),
                (refused, changed(old, tree(r.dir)), r.state(SCH)))
        converted(r, versions)


def converted(r, versions):
    """What holds once an older project is converted. versions: the older ones."""
    for v in versions:
        r.check(f'the originals are in the history: {v}', r.history(v) != [])
    r.check('titles no longer say read-only', not r.shown('[Read Only]'), r.titles())
    for kind in (PCB, SCH):
        first = r.file(kind)
        for text in ('THEN', 'ONCE MORE'):
            r.edit(kind, text)
            t = r.saved(kind, text)
            r.check(f'autosave on from there: {text}', t is not None, t)
        for _ in range(2):
            r.bed.key('ctrl+z', TITLE[kind])
            time.sleep(1)
        r.wait(lambda: 'THEN' not in r.file(kind), 15)
        r.check(f'{EXTENSION[kind]}: both undone: the converted file, to the byte', r.file(kind) == first)


@scenario
def convert():
    """An older project converted on opening; git brings the older files back; the originals are kept without a history too."""
    pro = repository('convert', SHEETS, as_shipped=True)
    versions, project_file = {version(pro.replace('.kicad_pro', f'.{e}')) for e in EXTENSION.values()}, read(pro)
    with Run('convert', pro, choice='Convert and Open') as r:
        r.check('asked once for both editors', r.asked == 1, r.asked)
        r.check('both converted', r.state(PCB) == r.state(SCH) == ('clean', False), (r.state(PCB), r.state(SCH)))
        r.check('all sheets', not any(version(f'{r.dir}/{s}') in versions for s in OLDER_SHEETS))
        r.check('the project file is as it was', read(pro) == project_file)
        converted(r, versions)
        git(r.dir, 'checkout', '-q', '-f', 'HEAD')
        r.wait(lambda: r.state(PCB)[1] and r.state(SCH)[1], 20)
        time.sleep(2)
        r.check('older files from git: read-only, no question', r.state(PCB) == r.state(SCH) == ('clean', True) and len(r.titles()) == 3, r.titles())
        r.check('and left as checked out', git(r.dir, 'status', '--short') == '', git(r.dir, 'status', '--short'))
    pro = project('kept', SHEETS, as_shipped=True)
    originals = {f: read(f'{os.path.dirname(pro)}/{f}') for f in OLDER_SHEETS | {os.path.basename(SHEETS) + '.kicad_pcb'}}
    with Run('kept', pro, {'auto_backup.enabled': False}, choice='Convert and Open') as r:
        r.check('history off: converted', r.state(PCB) == r.state(SCH) == ('clean', False))
        kept = {re.sub('-kept-[-_0-9]*', '', f): c for f, c in r.kept().items()}
        r.check('history off: the originals are in copies', originals.items() <= kept.items(), sorted(kept))


@scenario
def stuck():
    """A sheet that cannot be written: none is converted. Killed at any moment, each file is whole and the original at hand."""
    pro = repository('stuck', SHEETS, as_shipped=True)
    old = version(pro.replace('.kicad_pro', '.kicad_sch'))
    with Run('stuck', pro, choice='Return', editors=(SCH,)) as r:
        os.chmod(f'{r.dir}/xilinx.kicad_sch', 0o444)
        start = tree(r.dir)
        refused = r.convert(SCH)
        r.check('refused with the reason', refused and 'xilinx.kicad_sch' in refused, refused)
        r.check('none written, still read-only', changed(start, tree(r.dir)) == [] and r.state(SCH) == ('clean', True))
        os.chmod(f'{r.dir}/xilinx.kicad_sch', 0o644)
        for i in range(4):
            command = threading.Thread(target=lambda: r.convert(SCH))
            command.start()
            r.wait(lambda: changed(start, tree(r.dir)), 10, 0.0005)
            r.kill()
            command.join()
            r.check(f'kill {i}: files whole', all(balanced(f'{r.dir}/{s}') for s in OLDER_SHEETS), changed(start, tree(r.dir)))
            r.check(f'kill {i}: originals in the history', r.history(old) != [])
            r.asked, r.choice = 0, 'Return'
            r.restart((SCH,))
            r.check(f'kill {i}: read-only again if any sheet is older', r.state(SCH)[1] == any(version(f'{r.dir}/{s}') == old for s in OLDER_SHEETS))
            r.choice = None
            git(r.dir, 'checkout', '-q', '-f', 'HEAD')
            r.wait(lambda: r.state(SCH)[1], 20)
            time.sleep(1)
            start = tree(r.dir)


@scenario
def viewing():
    """What still works in a read-only project: checks, exports, copies."""
    with Run('viewing', project('viewing', SHEETS, as_shipped=True), choice='Open Read-Only') as r:
        start, out = tree(r.dir), f'{SCRATCH}/viewing/out'
        os.makedirs(out)
        board, sch = r.docs[PCB], r.docs[SCH]
        for what, call in {'DRC': lambda: board.run_drc(), 'ERC': lambda: sch.run_erc(), 'gerbers': lambda: board.export_gerbers(out),
                           'schematic PDF': lambda: sch.export_pdf(f'{out}/s.pdf'), 'netlist': lambda: sch.export_netlist(f'{out}/n.net'),
                           'selection': lambda: board.add_to_selection(board.get_footprints()[0]),
                           'board copy': lambda: board.save_as(f'{out}/copy.kicad_pcb')}.items():
            try:
                call()
                r.check(what, True)
            except ApiError as e:
                r.check(what, False, e)
        r.check('the copy is in the current format', version(f'{out}/copy.kicad_pcb') != version(r.path(PCB)))
        r.check('nothing written', r.state(PCB)[1] and r.state(SCH)[1] and changed(start, tree(r.dir)) == [], changed(start, tree(r.dir)))


# ---- damage at the start


def close_errors(r):
    """KiCad tells about sheets it can't load in a dialog."""
    for title in r.titles():
        if 'rror' in title:
            r.bed.key('Escape', title)
            time.sleep(0.5)
            return True


@scenario
def damaged():
    """Sheets missing and unreadable when the project is opened are neither saved over nor made anew."""
    pro = project('damaged', SHEETS)
    first, second = (f'{os.path.dirname(pro)}/{n}.kicad_sch' for n in OLDER)
    good, gone = read(first), read(second)
    bad = good[:len(good) // 2] + '\n<<<<<<< HEAD\n' + good[len(good) // 2:]
    write(first, bad)
    os.remove(second)
    with Run('damaged', pro, editors=(SCH,), dialogs=close_errors) as r:
        r.check('said', r.says('could not be loaded as it is on disk'), r.live())
        r.edit(SCH, 'ROOT-EDIT')
        t = r.saved(SCH, 'ROOT-EDIT')
        r.check('the root sheet is saved', t is not None, t)
        for i, sheet in enumerate(r.sheets()):
            r.edit(SCH, f'ON-SHEET{i}', sheet)
        time.sleep(6)
        untouched = lambda: read(first) == bad and not os.path.exists(second)
        r.check('the damaged file is as it was, the missing one still missing', untouched())
        r.save(SCH)
        r.bed.key('ctrl+s', TITLE[SCH])
        time.sleep(3)
        for _ in range(3):
            r.bed.key('Escape')
        r.check('also after ctrl+s', untouched())
        n = len(r.live())
        write(first, good)
        write(second, gone)
        time.sleep(5)
        if r.state(SCH)[0] == 'conflict':
            r.press('Load the File', TITLE[SCH])
        t = r.wait(lambda: r.state(SCH)[0] == 'clean', 15)
        r.check('put right: loaded', t is not None and read(first) == good, (r.state(SCH), r.live()[n:]))
        r.edit(SCH, 'WELL-AGAIN')
        t = r.saved(SCH, 'WELL-AGAIN')
        r.check('and saved as ever', t is not None, t)


@scenario
def conflictpro():
    """The project file has git's conflict markers when the project is opened: nothing is saved on KiCad's defaults."""
    pro = project('conflictpro')
    good = read(pro)
    lines = good.split('\n')
    n = len(lines) // 2
    bad = '\n'.join(lines[:n] + ['<<<<<<< HEAD', lines[n], '=======', lines[n], '>>>>>>> other'] + lines[n + 1:])
    write(pro, bad)
    with Run('conflictpro', pro, dialogs=close_errors) as r:
        first = {k: r.file(k) for k in (PCB, SCH)}
        r.check('opened: left alone, and said why', read(pro) == bad and r.says('conflict markers'), r.live())
        for kind in (PCB, SCH):
            r.edit(kind, 'ON-DEFAULTS')
        time.sleep(13)
        r.check('autosave writes no document', all(r.file(k) == first[k] for k in (PCB, SCH)))
        for title in TITLE.values():
            r.bed.key('ctrl+s', title)
            time.sleep(4)
            r.bed.key('Escape')
        r.check('ctrl+s: project file left alone', read(pro) == bad)
        for kind in (PCB, SCH):
            r.save(kind)
            r.edit(kind, 'AGAIN')
        time.sleep(3)
        r.check('API save: project file left alone', read(pro) == bad)
        n = len(r.live())
        write(pro, good)
        t = r.clean(25)
        r.check('put right: loaded, and the pending edits saved', t is not None and all('AGAIN' in r.file(k) for k in (PCB, SCH)), r.live()[n:])
        r.check('project file as it was put right', read(pro) == good)
        r.edit(PCB, 'WELL-AGAIN')
        t = r.saved(PCB, 'WELL-AGAIN')
        r.check('and saved as ever', t is not None, t)


@scenario
def badread():
    """Reading a file stops half-way, with an error or without."""
    pro, flag = project('badread'), f'{SCRATCH}/badread/flag'
    good = read(pro)
    write(flag, 'eio .kicad_pro')
    with Run('badread', pro, dialogs=close_errors, env={'BADREAD': flag}) as r:
        r.check('opening: said', r.says('could not be'), r.live())
        r.edit(PCB, 'ON-DEFAULTS')
        time.sleep(5)
        r.check('opening: nothing saved by itself', 'ON-DEFAULTS' not in r.file(PCB))
        r.save(PCB)
        r.bed.key('ctrl+s', TITLE[PCB])
        time.sleep(3)
        r.answer()
        r.check('opening: project file intact', read(pro) == good)
        n = len(r.live())
        os.remove(flag)
        time.sleep(5)
        if r.state(PCB)[0] == 'conflict':
            r.press('Load the File', TITLE[PCB])
        r.check('readable: loaded, and the project file intact', r.clean(15) is not None and read(pro) == good, (r.state(PCB), r.live()[n:]))
        for how in ('eio', 'silent'):
            for path in (r.path(PCB), r.path(SCH), pro):
                kind = SCH if path == r.path(SCH) else PCB
                tag, text = f'{how} {os.path.basename(path)}', f'UNREAD-{how}-{path[-3:]}'
                before, n, texts = read(path), len(r.live()), (r.texts(PCB), r.texts(SCH))
                write(flag, f'{how} {os.path.basename(path)}')
                os.utime(path)
                time.sleep(5)
                r.check(f'{tag}: not taken in, and said', not r.says('Loaded ', n) and texts == (r.texts(PCB), r.texts(SCH))
                        and r.says('cannot be loaded as it is', n), r.live()[n:])
                r.edit(kind, text)
                time.sleep(5)
                r.save(kind)
                r.check(f'{tag}: not overwritten', read(path) == before)
                os.remove(flag)
                t = r.saved(kind, text, 20)
                r.check(f'{tag}: the edit is saved once it is readable', t is not None, (t, r.state(kind), r.live()[n:]))
        r.check('alive', len(r.pids()) == 1)


@scenario
def rewritten():
    """Another program begins to write a file again while it is loaded, at any moment of that: the document stays, or is the new one."""
    pro, flag = project('rewritten'), f'{SCRATCH}/rewritten/flag'
    with Run('rewritten', pro, env={'BADREAD': flag}) as r:
        for kind in (PCB, SCH):
            name, mark = os.path.basename(r.path(kind)), f'BEFORE-{EXTENSION[kind]}'
            r.edit(kind, mark)
            r.saved(kind, mark)
            r.clean()
            gone, late = [], []
            for n in range(1, 13):
                write(flag, f'after {n} {name}')
                add_text(r.path(kind), f'OUT{n}')
                time.sleep(3.5)
                if mark not in r.texts(kind):
                    gone.append(n)
                os.remove(flag)
                if r.loaded(kind, f'OUT{n}', 20) is None:
                    late.append(n)
                    break
            r.check(f'{EXTENSION[kind]}: the document is always there', not gone, gone)
            r.check(f'{EXTENSION[kind]}: and the new one is loaded once it can be read', not late, (late, r.live()[-3:]))
            # The person asks for it at such a moment
            for n in range(1, 6):
                r.wait(lambda: r.state(kind)[0] == 'clean', 10)
                write(flag, f'after {n} {name}')
                file_revert(r, kind)
                time.sleep(3)
                for _ in range(2):
                    if len(r.titles()) > 3:
                        r.bed.key('Return')
                        time.sleep(1)
                os.remove(flag)
                r.check(f'{EXTENSION[kind]}: reverted by hand, {n} reads: still there', mark in r.texts(kind), r.titles())
        r.check('alive', len(r.pids()) == 1)


# ---- where the other version is kept


@scenario
def nohistory():
    """Local history off: what a file held before the first save of the session is in a -bak file."""
    with Run('nohistory', project('nohistory'), {'auto_backup.enabled': False}) as r:
        first = {k: r.file(k) for k in (PCB, SCH)}
        for text in ('FIRST', 'SECOND'):
            for kind in (PCB, SCH):
                r.edit(kind, text)
                t = r.saved(kind, text)
                r.check(f'saved {text}', t is not None, t)
        for kind in (PCB, SCH):
            bak = r.path(kind) + '-bak'
            r.check('the file as opened is kept', os.path.exists(bak) and read(bak) == first[kind])
        r.check('said once', sum('local history is off' in m for m in r.live()) == 1, r.live())
        add_text(r.path(PCB), 'THEIRS')
        r.edit(PCB, 'MINE')
        time.sleep(4)
        r.check('conflict', r.state(PCB)[0] == 'conflict', r.state(PCB))
        r.press('Load the File', TITLE[PCB])
        time.sleep(3)
        r.check('my side is in a copy', any('MINE' in c for c in r.kept().values()), sorted(r.kept()))


@scenario
def badhistory():
    """The local history is on but can't be written: nothing may count on it."""
    pro = project('badhistory')
    write(f'{os.path.dirname(pro)}/.history', 'in the way\n')
    with Run('badhistory', pro) as r:
        first = {k: r.file(k) for k in (PCB, SCH)}
        for kind in (PCB, SCH):
            r.edit(kind, 'MINE')
            t = r.saved(kind, 'MINE')
            r.check('saved, as opened in a -bak', t is not None and read(r.path(kind) + '-bak') == first[kind], t)
        time.sleep(2)
        r.check('said', r.says('local history cannot be written'), r.live())
        for kind in (PCB, SCH):
            before = r.file(kind)
            add_text(r.path(kind), 'THEIRS')
            t = r.loaded(kind, 'THEIRS')
            r.check('outside change loaded, the state before in a copy', t is not None and before in r.kept().values(), (t, sorted(r.kept())))
        add_text(r.path(PCB), 'THEIRS-2')
        r.edit(PCB, 'UNSAVED')
        time.sleep(4)
        r.check('conflict', r.state(PCB)[0] == 'conflict', r.state(PCB))
        r.press('Load the File', TITLE[PCB])
        time.sleep(4)
        r.check('my side is in a copy', any('UNSAVED' in c for c in r.kept().values()), sorted(r.kept()))
        # No copy can be made either
        n = len(r.kept())
        os.chmod(r.dir, 0o555)
        try:
            with open(r.path(PCB), 'r+') as f:
                text = f.read()
                f.seek(0)
                f.write(text.replace('THEIRS-2', 'THEIRS-3'))
            time.sleep(6)
            r.check('nothing kept, nothing loaded', 'THEIRS-3' not in r.texts(PCB), r.live()[-2:])
        finally:
            os.chmod(r.dir, 0o755)
        t = r.loaded(PCB, 'THEIRS-3', 25)
        r.check('loaded once a copy can be made', t is not None and len(r.kept()) > n, (t, sorted(r.kept())))


def cancel_recovery(r):
    """Leaves KiCad's question about a recovery file undecided"""
    if 'Auto-Save Recovery' in r.titles() and 'Information' not in r.titles():
        r.recoveries = getattr(r, 'recoveries', 0) + 1
        r.bed.key('Escape', 'Auto-Save Recovery')
        r.wait(lambda: 'Auto-Save Recovery' not in r.titles(), 20)  # a second Escape would cancel the loading behind it
        return True


@scenario
def removed_sheet():
    """The file of a sheet that was removed stays in the history. That is no unsaved work, what is not saved is."""
    told = []

    def listen(r):
        """What KiCad answers while it asks at the start"""
        if 'Recover Unsaved Changes' in r.titles():
            told.append(str(r.send(ec.GetDocumentModifiedState(), ec.GetDocumentModifiedStateResponse)))

    # The history's timer, 5 s, comes before the save, as it does while the person's hand or a dialog holds that up
    with Run('removed_sheet', project('removed_sheet', SHEETS), {'system.file_autosave_delay': 9.0}, dialogs=listen) as r:
        inner = f'{r.dir}/in_out_conn.kicad_sch'
        r.edit(SCH, 'ON-SHEET', sheet=r.sheet('in_out_conn'))
        r.check('the sheet is saved, and in the history', r.wait(lambda: 'ON-SHEET' in read(inner), 30) is not None and r.history('ON-SHEET') != [])
        r.docs[SCH].remove_items([s for s in r.docs[SCH].get_sheet_symbols() if 'in_out_conn' in str(s.proto)])
        r.check('the sheet is removed', r.wait(lambda: 'in_out_conn' not in r.file(SCH), 30) is not None)
        os.remove(inner)
        for kind in (SCH, PCB):
            r.edit(kind, 'LAST')
            r.check(f'{EXTENSION[kind]}: in the history before it is saved', r.wait(lambda: r.history('LAST') != [], 20) is not None and 'LAST' not in r.file(kind))
            r.check(f'{EXTENSION[kind]}: saved', r.saved(kind, 'LAST', 30) is not None)
        time.sleep(3)
        r.kill()
        r.restart()
        r.check('all was saved: no question', not r.recovery_offered and not os.path.exists(inner), told)
        r.edit(PCB, 'UNSAVED')
        r.check('in the history only', r.wait(lambda: r.history('UNSAVED') != [], 20) is not None and 'UNSAVED' not in r.file(PCB))
        r.kill()
        told.clear()
        r.restart()
        r.check('unsaved work is offered', r.recovery_offered)
        name = os.path.basename(r.path(PCB))
        r.check('and a client is told what waits, and for what', any('Recover Unsaved Changes' in t and f'{name}: ' in t and 'which is older' in t and 'in_out_conn' not in t
                                                                     for t in told), told)


@scenario
def leftover():
    """Recovery files of a session that ended hard, not decided on: no later save may cost them."""
    settings = {'auto_backup.format': 1, 'system.local_history_debounce': 5}
    with Run('leftover', project('leftover'), NO_AUTOSAVE | settings, dialogs=cancel_recovery) as r:
        left = {k: f'{r.dir}/_autosave-{r.stem}.{e}' for k, e in EXTENSION.items()}
        for kind in (PCB, SCH):
            r.bed.focus(next(t for t in r.titles() if t not in TITLE.values() and 'Editor' not in t))  # neither editor is the active window
            r.edit(kind, 'LOST-ONE')
            t =r.wait(lambda: os.path.exists(left[kind]) and 'LOST-ONE' in read(left[kind]), 40)
            r.check('KiCad wrote a recovery file, and not the document', t is not None and 'LOST-ONE' not in r.file(kind), t)
        r.kill()
        path = glob.glob(f'{r.bed.dir}/cfg/**/kicad_common.json', recursive=True)[0]
        config = json.loads(read(path))
        config['system']['file_autosave'] = 1
        write(path, json.dumps(config))
        r.recoveries = 0
        r.restart()
        r.check('both editors asked', r.recoveries >= 2, r.recoveries)
        r.docs = {PCB: r.api.get_board(), SCH: r.api.get_schematic()}  # it answered before the board was loaded
        r.check('undecided: still there', all(os.path.exists(p) for p in left.values()))
        lost = lambda kind: [f for f in os.listdir(r.dir) if ('_autosave-' in f or '.recovered.' in f) and f.endswith(EXTENSION[kind])
                             and 'LOST-ONE' in read(f'{r.dir}/{f}')]
        for kind in (PCB, SCH):
            good = r.file(kind)
            write(r.path(kind), good[:len(good) // 2])
            error = r.revert(kind) or ''
            r.check('reverting to a damaged file: refused, with the reason', 'could not revert' in error and 'no saved file' not in error, error)
            r.check('no dialog, document stays', len(r.titles()) == 3 and r.texts(kind), r.titles())
            write(r.path(kind), good)
            time.sleep(4)
            r.check('reverting decides nothing', r.revert(kind) is None and lost(kind) != [], lost(kind))
            r.edit(kind, 'NEW-ONE')
            t = r.saved(kind, 'NEW-ONE', 20)
            time.sleep(3)
            r.check('saved by itself, and what was lost is still in a file', t is not None and lost(kind) != [], (t, lost(kind)))
        r.kill()
        r.recoveries = 0
        r.restart()
        r.check('asked again', r.recoveries >= 2, r.recoveries)


@scenario
def older_copy():
    """KiCad ends hard after another program has written the file: the unsaved edits, older than the file, are offered all the same."""
    for how, settings in (('files', {'auto_backup.format': 1}), ('history', {})):
        with Run(f'older_copy-{how}', project(f'older_copy-{how}'), NO_AUTOSAVE | settings | {'system.local_history_debounce': 5},
                 dialogs=cancel_recovery) as r:
            lost = lambda kind: [f for f in os.listdir(r.dir) if f.endswith(EXTENSION[kind]) and 'LOST-ONE' in read(f'{r.dir}/{f}')] or r.history('LOST-ONE')
            for kind in (PCB, SCH):
                r.edit(kind, 'LOST-ONE')
                t = r.wait(lambda: lost(kind) != [], 40)
                r.check(f'{EXTENSION[kind]}: kept apart from the document', t is not None and 'LOST-ONE' not in r.file(kind), (t, lost(kind)))
            time.sleep(6)
            for kind in (PCB, SCH):
                add_text(r.path(kind), 'OUT1')
            r.wait(lambda: r.state(PCB)[0] == r.state(SCH)[0] == 'conflict', 10)
            r.check('conflicts', r.state(PCB)[0] == r.state(SCH)[0] == 'conflict', (r.state(PCB), r.state(SCH)))
            r.kill()
            for kind in (PCB, SCH):
                add_text(r.path(kind), 'OUT2')  # as a git pull would
            r.recoveries, r.recovery_offered = 0, False
            r.restart()
            r.check('offered', r.recoveries >= 2 if how == 'files' else r.recovery_offered, (r.recoveries, r.recovery_offered))
            r.docs = {PCB: r.api.get_board(), SCH: r.api.get_schematic()}  # it answered before the board was loaded
            for kind in (PCB, SCH):
                r.edit(kind, 'NEW-ONE')
                r.check(f'{EXTENSION[kind]}: a save', r.save(kind) is None and {'OUT1', 'OUT2', 'NEW-ONE'} <= r.texts(kind), r.state(kind))
            time.sleep(8)
            for kind in (PCB, SCH):
                r.check(f'{EXTENSION[kind]}: costs nothing', lost(kind) != [], lost(kind))


@scenario
def outdated():
    """Recovery files that hold nothing to recover: from years ago, or the same as the file when that was opened."""
    settings = {'auto_backup.format': 1}
    pro = project('outdated')
    d, stem = os.path.dirname(pro), os.path.basename(pro).removesuffix('.kicad_pro')
    old, same = f'{d}/_autosave-{stem}.kicad_pcb', f'{d}/_autosave-{stem}.kicad_sch'
    write(old, read(f'{d}/{stem}.kicad_pcb').replace(version(f'{d}/{stem}.kicad_pcb'), '(version 20170922)'))
    shutil.copy(f'{d}/{stem}.kicad_sch', same)
    with Run('outdated', pro, settings, dialogs=cancel_recovery) as r:
        for again in ('', 'again: '):
            r.check(f'{again}nobody is asked', not getattr(r, 'recoveries', 0), getattr(r, 'recoveries', 0))
            r.check(f'{again}the old one is still there', os.path.exists(old))
            for kind in (PCB, SCH):
                r.edit(kind, f'MINE{again}')
                r.check(f'{again}{EXTENSION[kind]}: saved', r.saved(kind, f'MINE{again}') is not None, r.state(kind))
            r.clean()
            time.sleep(2)
            r.check(f'{again}the other, which differs now, is not', not os.path.exists(same))
            if not again:
                r.kill()
                r.restart()


def file_revert(r, kind):
    r.menu(kind, 'File', 'Revert')
    question = lambda: next((t for t in r.titles() if t in ('Confirmation', 'Warning')), None)
    r.wait(question, 5)
    time.sleep(0.5)
    r.bed.key('Return', question())
    return r.wait(lambda: 'GIVEN-UP' not in r.texts(kind), 15)


@scenario
def revert():
    """File > Revert costs the recovery copies of the reverted files only, and of those only this session's."""
    settings = NO_AUTOSAVE | {'auto_backup.format': 1, 'system.local_history_debounce': 5}
    with Run('revert', project('revert'), settings) as r:
        for kind, e in EXTENSION.items():
            shutil.copy(r.path(kind), f'{r.dir}/other.{e}')
            write(f'{r.dir}/_autosave-other.{e}', r.file(kind) + '\n')
            write(f'{r.dir}/{r.stem}.recovered.2026-01-01_000000.{e}', 'kept')
        r.edit(PCB, 'GIVEN-UP')
        r.edit(SCH, 'GIVEN-UP')
        r.edit(SCH, 'GIVEN-UP', r.sheet('pic_sockets'))
        there = lambda f: os.path.exists(f'{r.dir}/{f}')
        copies = {PCB: [f'_autosave-{r.stem}.kicad_pcb'], SCH: [f'_autosave-{r.stem}.kicad_sch', '_autosave-pic_sockets.kicad_sch']}
        r.check('copies are made', r.wait(lambda: all(there(f) for fs in copies.values() for f in fs), 40) is not None, os.listdir(r.dir))
        for kind, e in EXTENSION.items():
            r.check(f'{e}: reverted', file_revert(r, kind) is not None, r.titles())
            time.sleep(1)
            r.check(f'{e}: its own copies are gone', not any(there(f) for f in copies[kind]), os.listdir(r.dir))
            r.check(f"{e}: another file's copy and a kept one stay", there(f'_autosave-other.{e}') and there(f'{r.stem}.recovered.2026-01-01_000000.{e}'))
            r.check('and those of the other editor', kind == SCH or all(there(f) for f in copies[SCH]))
        r.check('alive', len(r.pids()) == 1)

    # Left by an earlier session, and the question about it cancelled
    pro = project('undecided')
    d, stem = os.path.split(pro.removesuffix('.kicad_pro'))
    for e in EXTENSION.values():
        write(f'{d}/_autosave-{stem}.{e}', read(f'{d}/{stem}.{e}'))
        add_text(f'{d}/_autosave-{stem}.{e}', 'LOST-ONE')
    with Run('undecided', pro, settings, dialogs=cancel_recovery) as r:
        r.docs = {PCB: r.api.get_board(), SCH: r.api.get_schematic()}  # it answered before the board was loaded
        lost = lambda kind: [f for f in os.listdir(d) if f.endswith(EXTENSION[kind]) and 'LOST-ONE' in read(f'{d}/{f}')]
        r.check('there, undecided', lost(PCB) and lost(SCH), (lost(PCB), lost(SCH)))
        r.edit(PCB, 'GIVEN-UP')
        r.check('reverted', file_revert(r, PCB) is not None)
        time.sleep(1)
        r.check('what the earlier session left is still there', lost(PCB) != [], lost(PCB))
        r.edit(SCH, 'GIVEN-UP')
        r.bed.key('ctrl+w', TITLE[SCH])
        r.wait(lambda: len(r.titles()) > 3, 5)
        r.press('Discard Changes')
        r.check('closed', r.wait(lambda: not r.shown(TITLE[SCH]), 10) is not None, r.titles())
        time.sleep(1)
        r.check('closing without saving: it is still there', lost(SCH) != [] and 'GIVEN-UP' not in r.file(SCH), lost(SCH))


# ---- an editor opened by a client, with nobody there to answer


MANAGER = ' \N{EM DASH} KiCad'
FRAME = {PCB: FrameType.FT_PCB_EDITOR, SCH: FrameType.FT_SCHEMATIC_EDITOR}
KEY = {PCB: 'ctrl+p', SCH: 'ctrl+e'}


def dialogs(r):
    return [t for t in r.titles() if MANAGER not in t and not any(e in t for e in TITLE.values())]


def open_editor(r, kind, seconds=3):
    """None, or why not, and the dialogs that came up until some time after the answer. They are closed."""
    api = KiCad(socket_path=f'ipc://{r.bed.dir}/tmp/kicad/api.sock', client_name='opener', timeout_ms=30000)
    start, error, seen = time.time(), None, []
    try:
        api.open_editor(FRAME[kind])
    except (ApiError, KipyConnectionError) as e:
        error = str(e)
    r.note(f'{EXTENSION[kind]}: answered after {time.time() - start:.1f} s:', error)
    r.wait(lambda: seen.extend(t for t in dialogs(r) if t not in seen), seconds)
    # A load's progress window, gone before the answer, can still be listed a moment after it on a busy machine: X is another way
    seen = [t for t in seen if t in dialogs(r) or not t.startswith(('Load ', 'Create '))]
    for _ in range(5):
        if dialogs(r):
            r.bed.key('Escape', dialogs(r)[-1])
            time.sleep(1)
    return error, seen


def opened(r, what, kind):
    error, seen = open_editor(r, kind)
    end = time.time() + 20
    while error and 'KiCad is busy' in error and time.time() < end:  # as any client has to do: a window closes, the person opens it
        time.sleep(0.3)
        error, more = open_editor(r, kind)
        seen += more
    r.check(f'{EXTENSION[kind]}, {what}: open', error is None and r.shown(TITLE[kind]), error)
    r.check(f'{EXTENSION[kind]}, {what}: no dialog', seen == [], seen)
    r.docs[kind] = r.api.get_board() if kind == PCB else r.api.get_schematic()


def refused(r, what, kind, *reasons, window=False):
    """window: there is one already, which stays."""
    before = tree(r.dir, True)
    error, seen = open_editor(r, kind)
    r.check(f'{EXTENSION[kind]}, {what}: refused, with the reason', error is not None and all(x in error for x in reasons), error)
    r.check(f'{EXTENSION[kind]}, {what}: no dialog, no window', seen == [] and r.shown(TITLE[kind]) == window, seen or r.titles())
    r.check(f'{EXTENSION[kind]}, {what}: files as before', changed(before, tree(r.dir, True)) == [], changed(before, tree(r.dir, True)))


def close_editor(r, kind):
    r.docs.pop(kind, None)
    r.api.close_editor(FRAME[kind], force=True)


@scenario
def openeditor():
    """OpenEditor asks nothing: it opens the editor, or says why not. What there is to decide waits for the person."""
    pro = project('openeditor')
    own = pro.replace('.kicad_pro', '.kicad_prl')
    write(own, json.dumps({'board': {'active_layer': 2, 'auto_track_width': True, 'visible_layers': 'ffffffff_ffffffff_ffffffff_fffffff7'},
                           'meta': {'filename': os.path.basename(own), 'version': 7}}))
    chosen = lambda: json.loads(read(own))['board']
    with Run('openeditor', pro, NO_AUTOSAVE | {'auto_backup.format': 1}, editors=()) as r:
        opened(r, 'for the first time', PCB)
        close_editor(r, PCB)
        mine = chosen()
        r.check('the person has chosen what to show', mine['active_layer'] == 2 and mine['auto_track_width'] and '7' in mine['visible_layers'], mine)
        for kind in (PCB, SCH):
            tag, path, good = EXTENSION[kind], r.path(kind), read(r.path(kind))
            opened(r, 'nothing wrong', kind)
            r.check(f'{tag}: editable', r.state(kind) == ('clean', False), r.state(kind))
            texts = r.texts(kind)
            r.edit(kind, 'MINE')
            opened(r, 'open already', kind)
            r.check(f'{tag}: that kept the edit', 'MINE' in r.texts(kind) and r.state(kind)[0] == 'modified', r.state(kind))
            close_editor(r, kind)

            left = f'{r.dir}/_autosave-{os.path.basename(path)}'
            shutil.copy(path, left)
            add_text(left, 'LOST')
            before = digest(left)
            refused(r, 'something to recover', kind, os.path.basename(left))
            r.check(f'{tag}: still there', os.path.exists(left) and digest(left) == before)
            r.bed.key(KEY[kind], MANAGER)
            r.check(f'{tag}: the person is asked', r.wait(lambda: 'Auto-Save Recovery' in r.titles(), 20) is not None, r.titles())
            start = time.time()
            error = r.send(project_commands_pb2.OpenEditor(frame=FRAME[kind]))
            r.check(f'{tag}: meanwhile a client is told at once', 'waits for the person' in (error or '') and time.time() - start < 2, (error, time.time() - start))
            r.press('Restore Auto-saved', 'Auto-Save Recovery')
            r.wait(lambda: r.shown(TITLE[kind]) and not dialogs(r), 20)
            opened(r, 'recovered', kind)
            r.check(f'{tag}: with what was lost', 'LOST' in r.texts(kind) and not os.path.exists(left))
            close_editor(r, kind)

            lock = f'{r.dir}/~{os.path.basename(path)}.lck'
            write(lock, '{"hostname":"elsewhere","username":"somebody","token":"1234"}')
            refused(r, 'locked by somebody', kind, 'somebody', 'elsewhere')
            r.check(f'{tag}: theirs is still theirs', os.path.exists(lock) and 'somebody' in read(lock))
            r.bed.key(KEY[kind], MANAGER)
            r.check(f'{tag}: the person is asked', r.wait(lambda: 'File Open Warning' in r.titles(), 20) is not None, r.titles())
            r.press('Cancel', 'File Open Warning')
            r.wait(lambda: not dialogs(r), 10)
            time.sleep(1)
            r.check(f'{tag}: cancelled, KiCad goes on', 'no handler' in r.send(ec.GetOpenDocuments(type=kind)), r.titles())
            os.remove(lock)

            write(path, good[:len(good) // 2])
            refused(r, 'cut off', kind, os.path.basename(path))
            write(path, 'something else\n')
            refused(r, 'of no known format', kind, 'format' if kind == PCB else 'Expecting')
            os.rename(path, f'{path}.away')
            refused(r, 'gone', kind, os.path.basename(path))
            old = f'{r.base}.{"brd" if kind == PCB else "sch"}'
            write(old, 'PCBNEW-BOARD Version 1 date Tue 01 Jan 2013\n$EndBOARD\n' if kind == PCB else 'EESchema Schematic File Version 4\n$EndSCHEMATC\n')
            refused(r, 'of KiCad 5', kind, os.path.basename(old))
            os.remove(old)
            write(path, good)
            opened(r, 'right again, at once', kind)
            r.check(f'{tag}: with all in it', texts != set() and r.texts(kind) >= texts, texts - r.texts(kind))
            close_editor(r, kind)
            r.check(f'{tag}: that is still chosen', chosen() == mine, {k: v for k, v in chosen().items() if v != mine.get(k)})

            done = threading.Event()

            def impatient():
                while not done.is_set() and not r.shown(TITLE[kind]):  # there the key means something else
                    try:
                        r.bed.key(KEY[kind], MANAGER)
                    except SystemExit:
                        pass
                    time.sleep(0.05)
            person = threading.Thread(target=impatient)
            person.start()
            try:
                time.sleep(0.3)
                r.send(project_commands_pb2.OpenEditor(frame=FRAME[kind]), project_commands_pb2.OpenEditorResponse)
            finally:
                done.set()
                person.join()
            time.sleep(2)
            if 'Print' in r.titles():  # the last key came to the editor
                r.bed.key('Escape', 'Print')
                r.wait(lambda: 'Print' not in r.titles(), 10)
            opened(r, 'while the person opens it too', kind)
            shown = r.titles(), r.texts(kind), r.pids()
            r.check(f'{tag}: one window, all there', len(shown[0]) == 2 and shown[1] >= texts and len(shown[2]) == 1, shown)
            close_editor(r, kind)

        path, good = r.path(PCB), read(r.path(PCB))
        add_text(path, 'NOWHERE')
        write(path, re.sub(r'(\(gr_text "NOWHERE".*?\(layer ")[^"]*', r'\1Nonsense', read(path), flags=re.S))
        refused(r, 'an item on a layer it has not', PCB, 'Nonsense')
        write(path, good)

        for table, library in (('sym', 'pic_programmer.kicad_sym'), ('fp', 'libs')):
            os.rename(f'{r.dir}/{library}', f'{r.dir}/{library}.away')
            write(f'{r.dir}/{table}-lib-table', read(f'{r.dir}/{table}-lib-table').replace('LED_THT.pretty', 'GONE.pretty'))
        for kind in (PCB, SCH):
            opened(r, 'libraries missing', kind)


@scenario
def openeditor_untitled():
    """An editor that KiCad opened itself: without the project's document, as that could not be loaded, or with it, but hidden."""
    pro = project('openeditor_untitled')
    with Run('openeditor_untitled', pro, NO_AUTOSAVE, editors=()) as r:
        good, damaged = {k: r.file(k) for k in (PCB, SCH)}, {k: r.file(k)[:len(r.file(k)) // 2] for k in (PCB, SCH)}

        def from_the_other(kind, wanted):
            """The person updates one from the other, which loads `kind`, and closes what comes up. The titles of that."""
            seen, end = [], time.time() + 60
            if kind == SCH:
                r.bed.key('F8', TITLE[PCB])
            else:
                r.menu(SCH, 'Tools', 'Update Schematic from PCB...')
            while time.time() < end and not (any(wanted in t for t in seen) and not dialogs(r)):
                seen.extend(t for t in dialogs(r) if t not in seen)
                if (there := dialogs(r)) and not there[-1].startswith('Load'):
                    try:
                        r.bed.key('Escape', there[-1])
                    except SystemExit:  # it has closed
                        pass
                time.sleep(0.5)
            time.sleep(2)
            return seen

        opened(r, 'to update it', PCB)
        write(r.path(SCH), damaged[SCH])
        seen = from_the_other(SCH, 'Update PCB from Schematic')
        r.check('kicad_sch, damaged: an empty editor is left', r.shown(TITLE[SCH]), (seen, r.titles()))
        r.edit(PCB, 'MINE')
        r.check('the board can be saved', r.save(PCB) is None and 'MINE' in r.file(PCB))
        r.check('that does not name the empty one in the project', 'untitled' not in read(pro))
        before = tree(r.dir)
        refused(r, 'still damaged', SCH, os.path.basename(r.path(SCH)), window=True)
        r.docs[SCH] = r.api.get_schematic()
        r.edit(SCH, 'MINE')
        r.check('an untitled schematic is not saved', 'untitled' in (r.save(SCH) or ''))
        write(r.path(SCH), good[SCH])
        refused(r, 'edits in the empty editor', SCH, 'not saved', window=True)
        r.check('and they are there', 'MINE' in r.texts(SCH))
        after = tree(r.dir)
        r.check('no other file', after.keys() == before.keys() and r.file(SCH) == good[SCH] and after[f'{r.stem}.kicad_pro'] == before[f'{r.stem}.kicad_pro'], changed(before, after))
        close_editor(r, SCH)

        write(r.path(SCH), damaged[SCH])
        from_the_other(SCH, 'Update PCB from Schematic')
        write(r.path(SCH), good[SCH])
        r.check('kicad_sch: an empty editor again', r.shown(TITLE[SCH]), r.titles())
        opened(r, 'right again', SCH)
        r.check('the project\'s sheets are in it', {s.filename for s in r.sheets()} >= {f'{r.stem}.kicad_sch', 'pic_sockets.kicad_sch'}, [s.filename for s in r.sheets()])
        r.edit(SCH, 'MINE')
        r.check('a save goes to its file', r.save(SCH) is None and 'MINE' in r.file(SCH) and tree(r.dir).keys() == before.keys(), changed(before, tree(r.dir)))
        r.bed.key('ctrl+w', TITLE[SCH])
        r.check('it takes the person\'s keys', r.wait(lambda: not r.shown(TITLE[SCH]), 10) is not None, r.titles())
        close_editor(r, PCB)

        opened(r, 'to be updated', SCH)
        write(r.path(PCB), damaged[PCB])
        seen = from_the_other(PCB, 'Update Schematic from PCB')
        r.check('kicad_pcb, damaged: nothing to be seen', not r.shown(TITLE[PCB]), (seen, r.titles()))
        write(r.path(PCB), good[PCB])
        opened(r, 'right again', PCB)
        r.check('the project\'s board is in it', len(r.docs[PCB].get_footprints()) > 0 and r.state(PCB) == ('clean', False), r.state(PCB))
        close_editor(r, PCB)
        seen = from_the_other(PCB, 'Update Schematic from PCB')
        r.check('kicad_pcb, loaded for the update: nothing to be seen', not r.shown(TITLE[PCB]), (seen, r.titles()))
        opened(r, 'loaded, but hidden', PCB)
        r.check('all there', len(r.docs[PCB].get_footprints()) > 0 and r.state(PCB) == ('clean', False), r.state(PCB))


@scenario
def openeditor_closing():
    """The person closes the editor while a client asks for it: never locked by themselves."""
    with Run('openeditor_closing', project('openeditor_closing'), editors=()) as r:
        for kind in (PCB, SCH):
            tag, answers, done = EXTENSION[kind], [], threading.Event()

            def client():
                while not done.is_set():
                    answer = r.send(project_commands_pb2.OpenEditor(frame=FRAME[kind]), project_commands_pb2.OpenEditorResponse)
                    answers.append(answer if isinstance(answer, str) else 'open')

            opened(r, 'to be closed', kind)
            asking = threading.Thread(target=client)
            asking.start()
            try:
                closed = 0
                for _ in range(8):
                    r.wait(lambda: r.shown(TITLE[kind]) and not dialogs(r), 20)
                    before = next((w for w, t in r.bed._clients() if TITLE[kind] in t), None)
                    try:
                        r.bed.key('ctrl+w', TITLE[kind])
                    except SystemExit:
                        continue
                    closed += r.wait(lambda: before and before.id not in [w.id for w, _ in r.bed._clients()], 10) is not None
            finally:
                done.set()
                asking.join()
            time.sleep(2)  # the last one closes
            r.check(f'{tag}: closed again and again', closed >= 3, closed)
            r.check(f'{tag}: opened again, or busy', all(a == 'open' or 'busy' in a for a in answers), {a: answers.count(a) for a in answers})
            opened(r, 'afterwards', kind)
            close_editor(r, kind)


@scenario
def openeditor_repaired():
    """Two sheets with the same page number: that is put right on opening, and said."""
    pro = project('openeditor_repaired')
    path = pro.replace('.kicad_pro', '.kicad_sch')
    write(path, read(path).replace('(page "2")', '(page "1")'))
    with Run('openeditor_repaired', pro, NO_AUTOSAVE, editors=()) as r:
        opened(r, 'page numbers repaired', SCH)
        r.check('that is said', 'automatically fixed' in read(f'{r.bed.dir}/kicad.log', 'replace'))
        time.sleep(3)
        r.check('and stays', r.find('An error was found when loading the schematic that has been automatically fixed.  Please save the schematic to '
                                    'repair the broken file or it may not be usable with other versions of KiCad.') is not None)


@scenario
def openeditor_progress():
    """A board that takes a while: the person sees that it is being loaded, and a key doesn't end that."""
    with Run('openeditor_progress', project('openeditor_progress', 'video/video', as_shipped=True), editors=()) as r:
        answers = []
        client = threading.Thread(target=lambda: answers.append(open_editor(r, PCB)))
        client.start()
        r.check('there is a progress window', r.wait(lambda: 'Load PCB' in r.titles(), 20, 0.02) is not None, r.titles())
        time.sleep(0.4)
        r.check('it stays while the board loads', 'Load PCB' in r.titles() and not answers, (r.titles(), answers))
        try:
            r.bed.key('Escape', 'Load PCB')
        except SystemExit:
            r.note('no window for the key')
        client.join()
        r.check('open, without a dialog afterwards', answers == [(None, [])] and r.shown(TITLE[PCB]) and 'Load PCB' not in r.titles(), (answers, r.titles()))
        r.check('all there', len(r.api.get_board().get_footprints()) > 100)


@scenario
def openeditor_sheets():
    """A project of several top-level sheets: one in a directory of its own, one with something to recover, one gone."""
    pro = project('openeditor_sheets')
    d, stem = os.path.dirname(pro), os.path.basename(pro).removesuffix('.kicad_pro')
    os.mkdir(f'{d}/sub')
    shutil.copy(f'{d}/pic_sockets.kicad_sch', f'{d}/other.kicad_sch')
    os.rename(f'{d}/{stem}.kicad_sch', f'{d}/sub/main.kicad_sch')
    os.rename(f'{d}/pic_sockets.kicad_sch', f'{d}/sub/pic_sockets.kicad_sch')
    data = json.loads(read(pro))
    data['schematic']['top_level_sheets'] = [{'uuid': str(uuid.uuid4()), 'name': os.path.basename(n), 'filename': f'{n}.kicad_sch'}
                                             for n in ('sub/main', 'other', 'nowhere')]
    write(pro, json.dumps(data, indent=2))
    left = f'{d}/_autosave-other.kicad_sch'
    shutil.copy(f'{d}/other.kicad_sch', left)
    add_text(left, 'LOST')
    with Run('openeditor_sheets', pro, NO_AUTOSAVE | {'auto_backup.format': 1}, editors=()) as r:
        refused(r, 'something to recover', SCH, os.path.basename(left))
        os.remove(left)
        opened(r, 'a sheet missing', SCH)
        r.check('that is said', r.says('nowhere.kicad_sch'), r.live())
        r.check('the others are there', {s.filename for s in r.sheets()} >= {'sub/main.kicad_sch', 'other.kicad_sch'}, [s.filename for s in r.sheets()])


@scenario
def openeditor_old():
    """An older format: read-only for a client, and the person is asked when they open the editor themselves."""
    with Run('openeditor_old', project('openeditor_old', as_shipped=True), editors=()) as r:
        start = tree(r.dir)
        for kind in (PCB, SCH):
            opened(r, 'older format', kind)
            r.check(f'{EXTENSION[kind]}: read-only', r.state(kind)[1], r.state(kind))
            close_editor(r, kind)
            r.bed.key(KEY[kind], MANAGER)
            r.check(f'{EXTENSION[kind]}: the person is asked', r.wait(lambda: 'Older File Format' in r.titles(), 30) is not None, r.titles())
            r.bed.key('Escape', 'Older File Format')
            r.wait(lambda: not dialogs(r), 10)
            close_editor(r, kind)
        r.check('files as before', changed(start, tree(r.dir)) == [], changed(start, tree(r.dir)))


@scenario
def openeditor_graphics():
    """OpenGL doesn't work: said without a dialog."""
    with Run('openeditor_graphics', project('openeditor_graphics'), editors=(), env={'MESA_GL_VERSION_OVERRIDE': '1.4'}) as r:
        for kind in (PCB, SCH):
            opened(r, 'no OpenGL', kind)


# ---- others at work


@scenario
def foreignlock():
    """The editor's lock files were replaced by somebody else's: said, not fought for."""
    with Run('foreignlock', project('foreignlock')) as r:
        pid = r.pids()[0]

        def busy(seconds=4):
            ticks = lambda: sum(int(x) for x in read(f'/proc/{pid}/stat').rsplit(')', 1)[1].split()[11:13])
            before = ticks()
            time.sleep(seconds)
            return (ticks() - before) / os.sysconf('SC_CLK_TCK') / seconds
        for kind in (PCB, SCH):
            path = r.path(kind)
            lock = f'{r.dir}/~{os.path.basename(path)}.lck'
            r.check('has a lock', os.path.exists(lock))
            with open(lock, 'r+') as f:  # the same file, as a synced folder may do it
                f.truncate(0)
                f.write('{"hostname":"elsewhere","username":"somebody","token":"1234"}')
            n = len(r.live())
            add_text(path, 'OUT1')
            time.sleep(8)
            r.check('loaded all the same', 'OUT1' in r.texts(kind), r.live()[n:])
            used = busy()
            r.check('does not keep trying', used < 0.3, used)
            r.check('said who', r.says('somebody', n), r.live()[n:])
            r.edit(kind, 'MINE1')
            t = r.saved(kind, 'MINE1')
            r.check('saved', t is not None and 'OUT1' in read(path), (t, r.state(kind)))
            r.check('theirs is still theirs', 'somebody' in read(lock))
            os.remove(lock)
            add_text(path, 'OUT2')
            t = r.loaded(kind, 'OUT2')
            r.check('has its own lock again', t is not None and os.path.exists(lock) and 'somebody' not in read(lock))


def open_anyway(r):
    """The project is open in another KiCad."""
    return r.find('Open Anyway') is not None and r.press('Open Anyway')


@scenario
def two():
    """Two KiCads on one project."""
    pro = project('two')
    with Run('two', pro) as a, Run('two-b', pro, dialogs=open_anyway) as b:
        for kind in (PCB, SCH):
            tag = EXTENSION[kind]
            for one, other, text in ((a, b, 'FROM-A'), (b, a, 'FROM-B')):
                one.edit(kind, text)
                t = one.saved(kind, text, 20), other.loaded(kind, text, 20)
                a.check(f'{tag} {text}: saved, and loaded by the other', None not in t, t)
            a.edit(kind, 'BOTH-A')
            b.edit(kind, 'BOTH-B')
            time.sleep(8)
            states = a.state(kind)[0], b.state(kind)[0]
            held = [x for x in ('BOTH-A', 'BOTH-B') if x in a.file(kind)]
            a.check(f'{tag} both at once: one in the file, the other one asks', len(held) == 1 and 'conflict' in states, (states, held))
            (a if states[0] == 'conflict' else b).press('Keep Mine', TITLE[kind])
            time.sleep(6)
            a.check(f'{tag} kept: in the file, the other in the history', len({'BOTH-A', 'BOTH-B'} & a.texts(kind) & b.texts(kind)) == 1
                    and a.history('BOTH-A') != [] and a.history('BOTH-B') != [], (a.state(kind), b.state(kind)))
            before = a.file(kind)
            time.sleep(6)
            a.check(f'{tag} no ping-pong', a.file(kind) == before and balanced(a.path(kind)) and a.state(kind)[0] == b.state(kind)[0] == 'clean',
                    (a.state(kind), b.state(kind)))
        a.check('both alive', len(a.pids()) == len(b.pids()) == 1)


@scenario
def race():
    """git checkout, real and slowed down, against an autosave with a short delay."""
    rng = random.Random(SEED)
    with Run('race', repository('race'), {'system.file_autosave_delay': 0.2}) as r:
        lock = f'{r.dir}/.git/index.lock'
        for kind in (PCB, SCH):
            before = tree(r.dir)
            open(lock, 'x').close()
            r.edit(kind, 'UNDER-LOCK')
            time.sleep(6)
            r.check('nothing saved while git holds its lock', changed(before, tree(r.dir)) == [], changed(before, tree(r.dir)))
            os.remove(lock)
            t = r.saved(kind, 'UNDER-LOCK', 10)
            r.check('and saved after it', t is not None, t)
        r.clean()
        # Slow: the lock, then the files of B one by one
        open(lock, 'x').close()
        r.edit(PCB, 'SLOW-MINE')
        theirs = {f: git(r.dir, 'show', f'B:{f}') for f in git(r.dir, 'ls-tree', '--name-only', 'B').split() if '.kicad_' in f}
        for f, content in sorted(theirs.items()):
            if read(f'{r.dir}/{f}') != content:
                write(f'{r.dir}/{f}', content)
                time.sleep(1)
        os.remove(lock)
        time.sleep(6)
        r.check('slow checkout: every file is as checked out', all(read(f'{r.dir}/{f}') == c for f, c in theirs.items()))
        r.check('slow checkout: my edit is a conflict, or in the history', r.state(PCB)[0] == 'conflict' or r.history('SLOW-MINE') != [], r.state(PCB))
        if r.state(PCB)[0] == 'conflict':
            r.press('Load the File', TITLE[PCB])
        r.check('slow checkout: settled', r.clean() is not None, (r.state(PCB), r.state(SCH)))
        git(r.dir, 'checkout', '-q', '-f', 'A')
        time.sleep(6)
        # Real, with edits all the time. git refuses to switch over a file that was saved, so -f, which overwrites.
        mine, stop, other = [], threading.Event(), r.second()

        def draw():
            i = 0
            while not stop.is_set():
                text = f'RACE{i}-'
                try:
                    other.edit(PCB, text, x=20 + i % 60)
                    mine.append(text)
                except (ApiError, KipyConnectionError):
                    pass
                i += 1
                time.sleep(0.15)
        thread = threading.Thread(target=draw)
        thread.start()
        try:
            for i in range(20):
                git(r.dir, 'checkout', '-q', '-f', 'BA'[i % 2])
                time.sleep(rng.uniform(0.2, 2.2))
                if not balanced(r.path(PCB)):
                    r.check(f'{i}: board whole', False)
                if r.state(PCB)[0] == 'conflict':
                    r.press(rng.choice(('Load the File', 'Keep Mine')), TITLE[PCB])
                    time.sleep(1)
        finally:
            stop.set()
            thread.join()
        time.sleep(3)
        if r.state(PCB)[0] == 'conflict':
            r.press('Keep Mine', TITLE[PCB])
        r.check('race: settled', r.clean() is not None, (r.state(PCB), r.state(SCH)))
        content, shown = r.file(PCB), r.texts(PCB)
        lost = [t for t in mine if t not in content and not r.history(t)]
        r.check(f'race: {len(mine)} edits, all in the file or the history', mine and not lost, lost)
        r.check('race: file and editor agree', {t for t in mine if t in content} == {t for t in mine if t in shown})


# ---- crashes, and anything in any order


@scenario
def kill():
    """kill -9 around autosaves. What was in the file before must be there, whole, and nothing may be asked wrongly."""
    rng = random.Random(SEED)
    with Run('kill', project('kill'), {'system.file_autosave_delay': 0.3}) as r:
        saved, during = {PCB: set(), SCH: set()}, 0
        for i in range(8):
            added = {PCB: [], SCH: []}
            for j in range(rng.randint(1, 4)):
                for kind in (PCB, SCH):
                    added[kind].append(f'K{i}-{j}')
                    r.edit(kind, f'K{i}-{j}', x=20 + i, y=20 + 2 * j)
                time.sleep(rng.uniform(0, 0.3))
            if rng.random() < 0.6:  # right when a temporary file or a changed one shows
                stamps = lambda: [os.stat(p).st_mtime_ns for p in (r.path(PCB), r.path(SCH), r.dir)]
                stamp = stamps()
                during += r.wait(lambda: stamps() != stamp, 3, 0) is not None
                time.sleep(rng.choice((0, 0, 0.002, 0.01, 0.03)))
            else:
                time.sleep(rng.uniform(0, 1.5))
            r.kill()
            for kind in (PCB, SCH):
                r.check(f'{i} {EXTENSION[kind]}: whole', balanced(r.path(kind)))
                missing = {t for t in saved[kind] if t not in r.file(kind)}
                r.check(f'{i} {EXTENSION[kind]}: nothing saved is gone', not missing, missing)
                saved[kind] |= {t for t in added[kind] if t in r.file(kind)}
            # What a recovery file has and the file hasn't: only then may KiCad ask
            left = {f: sorted(set(re.findall(r'K\d+-\d+', read(f'{r.dir}/{f}'))) - set(re.findall(r'K\d+-\d+', read(f"{r.dir}/{f.removeprefix('_autosave-')}"))))
                    for f in os.listdir(r.dir) if f.startswith('_autosave-')}
            r.recovery_offered = False
            r.restart()
            r.check(f'{i}: no question', len(r.titles()) == 3 and not r.recovery_offered, (r.titles(), r.recovery_offered, left))
            for kind in (PCB, SCH):
                r.check(f'{i} {EXTENSION[kind]}: the editor has what the file has', saved[kind] <= r.texts(kind))
        r.note(f'{during} kills at the moment of a write; edits saved: {[len(v) for v in saved.values()]}')
        r.check('some were saved', all(saved.values()))


@scenario
def fuzz():
    """Outside changes, edits, saves, undos, choices and crashes in any order. Each text is unique; at the end every one must be in
    the file or in the local history, unless it was unsaved when KiCad was killed or undone before it was ever saved."""
    rng = random.Random(SEED)
    kinds, texts, excused, journal = (PCB, SCH), {PCB: [], SCH: []}, set(), []
    with Run('fuzz', project('fuzz')) as r:
        try:
            for i in range(45):
                kind = rng.choice(kinds)
                what = rng.choices(('edit', 'outside', 'save', 'key', 'undo', 'Keep Mine', 'Load the File', 'wait', 'kill'),
                                   (30, 22, 8, 6, 5, 9, 9, 16, 3))[0]
                journal.append((what, EXTENSION[kind]))
                if what in ('edit', 'outside'):
                    t = f'{what}-{i}-'
                    r.edit(kind, t, x=20 + i % 30, y=20 + i % 7 * 3) if what == 'edit' else add_text(r.path(kind), t, x=60 + i % 30)
                    texts[kind].append(t)
                elif what == 'save':
                    r.save(kind)
                elif what == 'key':
                    r.bed.key('ctrl+s', TITLE[kind])
                elif what == 'undo':
                    before = r.texts(kind)
                    r.bed.key('ctrl+z', TITLE[kind])
                    time.sleep(0.3)
                    excused |= before - r.texts(kind)  # the user's wish
                elif what in ('Keep Mine', 'Load the File') and r.state(kind)[0] == 'conflict':
                    r.press(what, TITLE[kind])
                    time.sleep(1.5)
                elif what == 'kill':
                    unsaved = {t for k in kinds if r.state(k)[0] in ('modified', 'conflict') for t in r.texts(k) if t not in r.file(k)}
                    excused |= unsaved
                    r.kill()
                    r.recovery_offered = False
                    r.check(f'step {i}: whole after the kill', all(balanced(r.path(k)) for k in kinds))
                    r.restart()
                    r.check(f'step {i}: recovery offered only for unsaved edits', not r.recovery_offered or unsaved, unsaved)
                    r.check(f'step {i}: no question left after the kill', len(r.titles()) == 3, r.titles())
                time.sleep(rng.choice((0, 0, 0.1, 0.4, 1, 2.5)))
                if not all(balanced(r.path(k)) for k in kinds):
                    r.check(f'step {i} {what}: files whole', False)
            time.sleep(3)
            for kind in kinds:
                if r.state(kind)[0] == 'conflict':
                    r.press('Keep Mine', TITLE[kind])
            r.check('ends clean', r.clean() is not None, [r.state(k) for k in kinds])
            for kind in kinds:
                content, shown = r.file(kind), r.texts(kind)
                for t in texts[kind]:
                    if (t in content) != (t in shown):
                        r.check(f'{t}: file and editor agree', False, (t in content, t in shown))
                    if t not in content and t not in excused and not r.history(t):
                        r.check(f'{t}: in the file or the history', False)
            r.check(f'{sum(map(len, texts.values()))} texts accounted for, {len(excused)} excused', not r.failures)
            r.check('alive', len(r.pids()) == 1)
        finally:
            r.note(journal)


# ---- times


def measure(name, demo, soon, late, kinds=(PCB, SCH)):
    """How long an edit is only in the editor: at most `soon` seconds with a pause after it, `late` while they go on. The time the
    editor doesn't answer is only told: repaints are in it, which take long in a bed."""
    with Run(name, project(name, demo), editors=kinds) as r:
        time.sleep(5)
        for kind in kinds:
            writes, blocked, stop = [], [], threading.Event()

            def watch():
                """(time, contents) of each version of the file"""
                last = None
                while not stop.is_set():
                    s = os.stat(r.path(kind))
                    if last != (last := (s.st_ino, s.st_mtime_ns)):
                        writes.append((time.time(), r.file(kind)))
                    time.sleep(0.002)

            def ping():
                api = KiCad(socket_path=f'ipc://{r.bed.dir}/tmp/kicad/api.sock', client_name='ping', timeout_ms=60000)
                while not stop.is_set():
                    t = time.time()
                    api.ping()
                    blocked.append(time.time() - t)
                    time.sleep(0.005)
            threads = [threading.Thread(target=f) for f in (watch, ping)]
            for thread in threads:
                thread.start()
            try:
                for how, interval, count, limit in (('with a pause', soon + 4, 4, soon), ('without a pause', 0.4, 60, late)):
                    blocked.clear()
                    made, first = {}, len(writes)
                    for i in range(count):
                        t = f'{how}{i}-'
                        r.edit(kind, t, x=20 + i % 40)
                        made[t] = time.time()
                        while time.time() < made[t] + interval:  # the pointer moves as well, as with a person drawing
                            if interval < 1:
                                bedlib.xtest.fake_input(r.bed.x, bedlib.X.MotionNotify, x=600 + int(time.time() * 100) % 300, y=500)
                                r.bed.x.sync()
                            time.sleep(0.03)
                    r.wait(lambda: r.state(kind)[0] == 'clean', 60)
                    time.sleep(0.5)
                    seen = {t: next((w - at for w, content in writes[first:] if t in content), None) for t, at in made.items()}
                    longest = None if None in seen.values() else max(seen.values())
                    r.check(f'{EXTENSION[kind]} {how}: in the file after {limit} s at the latest', longest is not None and longest <= limit,
                            f'{longest and round(longest, 1)} s, {len(writes) - first} saves of {len(r.file(kind)) / 1e6:.1f} MB, '
                            f'longest without an answer {[round(b * 1000) for b in sorted(blocked)[-4:]]} ms')
            finally:
                stop.set()
                for thread in threads:
                    thread.join()


@scenario
def times():
    measure('times', SHEETS, soon=3, late=13)


@scenario(on_request=True)
def times_large():
    """A board of 86 MB"""
    measure('times_large', 'jetson-agx-thor-baseboard/jetson-agx-thor-baseboard', soon=20, late=120, kinds=(PCB,))


if __name__ == '__main__':
    main()
