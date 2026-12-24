#!/usr/bin/env python3
"""An agent beside a person in an open KiCad: undo, jobs on the open document, net renames, what the person sees.

    skills/kicad/.venv/bin/python agent-loop/live_test.py PREFIX [--source TREE] [--only NAME,...] [--keep]

PREFIX is an installed KiCad (dist/agent). Tests named w_* open windows in a bed (bed.py), the others run
`kicad-cli api-server`, all on scratch copies of KiCad's demos. The Python bindings are generated from the api/proto of
the KiCad source TREE, into the scratch directory.
"""
import argparse, atexit, os, re, shutil, subprocess, sys, tempfile, threading, time, traceback
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEMOS = REPO / 'kicad/demos'
SMALL = 'pic_programmer/pic_programmer.kicad_pro'
LARGE = 'kit-dev-coldfire-xilinx_5213/kit-dev-coldfire-xilinx_5213.kicad_pro'       # Two sheets below the root

arguments = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
arguments.add_argument('prefix')
arguments.add_argument('--source', default=REPO / 'kicad', type=Path, help='the tree PREFIX was built from (default kicad)')
arguments.add_argument('--only', default='', help='names of tests, or parts of them')
arguments.add_argument('--keep', action='store_true', help='leave the scratch directory')
A = arguments.parse_args()
PREFIX = os.path.abspath(A.prefix)
SCRATCH = Path(tempfile.mkdtemp(prefix='live-', dir='/tmp'))      # short: socket paths have a limit
atexit.register(lambda: print('left in', SCRATCH) if A.keep else shutil.rmtree(SCRATCH, ignore_errors=True))


def bindings():
    """kipy with the messages of the source tree"""
    shutil.copytree(REPO / 'kicad-python/kipy', SCRATCH / 'py/kipy',
                    ignore=shutil.ignore_patterns('*_pb2.py*', '__pycache__'))
    out, src = SCRATCH / 'py/kipy/proto', A.source.resolve() / 'api/proto'
    subprocess.run(['protoc', f'-I{src}', f'--python_out={out}', *map(str, src.rglob('*.proto'))], check=True)
    # protoc's imports are absolute from the proto root
    own = '|'.join(sorted(p.name for p in src.iterdir() if p.is_dir()))
    for f in out.rglob('*_pb2.py'):
        f.write_text(re.sub(rf'^from ((?:{own})[\w.]*) import', r'from kipy.proto.\1 import', f.read_text(), flags=re.M))
    sys.path.insert(0, str(SCRATCH / 'py'))


bindings()
import kipy                                                                                             # noqa: E402
from google.protobuf.empty_pb2 import Empty                                                             # noqa: E402
from kipy.board_jobs import PlotSettings                                                                # noqa: E402
from kipy.board_types import BoardSegment                                                               # noqa: E402
from kipy.errors import ApiError                                                                        # noqa: E402
from kipy.geometry import Vector2                                                                       # noqa: E402
from kipy.proto.board.board_tasks_pb2 import StartDrcTask                                               # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer                                                 # noqa: E402
from kipy.proto.common import tasks_pb2 as tasks                                                        # noqa: E402
from kipy.proto.common.commands import editor_commands_pb2 as ec, project_commands_pb2 as pc            # noqa: E402
from kipy.proto.common.types import base_types_pb2 as bt                                                # noqa: E402
from kipy.proto.common.types.enums_pb2 import KiCadObjectType                                           # noqa: E402
from kipy.proto.schematic.schematic_tasks_pb2 import StartErcTask                                       # noqa: E402
from kipy.schematic_jobs import BOMFieldSettings                                                        # noqa: E402


def check(condition, what):
    if not condition:
        raise AssertionError(what)
    print(f'    ok: {what}')


def refused(call, *words):
    """The error of a call that must fail and mention the words"""
    try:
        call()
    except ApiError as e:
        check(all(w in str(e) for w in words), f'refused: {e}')
        return
    raise AssertionError(f'not refused ({words})')


class Api:
    def __init__(self, socket, client='live-test'):
        self.socket = socket
        self.k = kipy.KiCad(socket_path=f'ipc://{socket}', timeout_ms=60000, client_name=client)

    def send(self, message, response=Empty):
        return self.k._client.send(message, response)

    @property
    def board(self): return self.k.get_board()

    @property
    def sch(self): return self.k.get_schematic()

    def undo(self, doc, cls=ec.UndoCommit, reply=ec.UndoCommitResponse, **commit):
        m = cls(**({'message': commit['message']} if 'message' in commit else {}))
        m.header.document.CopyFrom(doc._doc)
        if 'id' in commit:
            m.id.CopyFrom(commit['id'])
        return self.send(m, reply)

    def redo(self, doc, **commit):
        return self.undo(doc, ec.RedoCommit, ec.RedoCommitResponse, **commit)

    def unsaved(self, doc):
        m = ec.GetUnsavedChanges()
        m.document.CopyFrom(doc._doc)
        return self.send(m, ec.UnsavedChangesResponse)

    def end_commit(self, doc, commit, message, refill=False):
        m = ec.EndCommit(action=ec.CMA_COMMIT, message=message, refill_zones=refill)
        m.id.CopyFrom(commit.id)
        m.header.document.CopyFrom(doc._doc)
        return self.send(m, ec.EndCommitResponse)


class Server(Api):
    """kicad-cli api-server on a copy of a project"""
    def __init__(self, project, document=None):
        self.dir = Path(tempfile.mkdtemp(dir=SCRATCH))
        source = DEMOS / project
        self.project = self.dir / source.parent.name / source.name
        shutil.copytree(source.parent, self.project.parent, ignore=shutil.ignore_patterns('.git', '*.lck', '*-backups'))
        self.socket, self.log = self.dir / 's', self.dir / 'log'
        env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
        env.update(KICAD_CONFIG_HOME=f'{self.dir}/cfg', XDG_DATA_HOME=f'{self.dir}/data', TMPDIR=str(self.dir),
                   LD_LIBRARY_PATH=f'{PREFIX}/lib')
        self.process = subprocess.Popen([f'{PREFIX}/bin/kicad-cli', 'api-server', '--socket', self.socket, self.project],
                                        env=env, stdout=open(self.log, 'w'), stderr=subprocess.STDOUT)
        wait(lambda: self.socket.exists() or self.process.poll() is not None, 'the server')
        if self.process.poll() is not None:
            raise AssertionError(f'the server ended: {self.log.read_text()}')
        super().__init__(self.socket)
        wait(self.ready, 'the server to be ready')

    def ready(self):
        try:
            self.k.ping()
            return True
        except ApiError:
            return False

    def open(self, kind):
        self.k.open_document(str(self.project.with_suffix('.kicad_pcb' if kind == bt.DOCTYPE_PCB else '.kicad_sch')), kind)

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(20)


class Bed(Api):
    """KiCad with both editors on a hidden display, on a copy of a project"""
    def __init__(self, project):
        self.name = f'lt{os.getpid()}'
        self.beds = SCRATCH / 'b'
        self.env = dict(os.environ, KICAD_BEDS=str(self.beds), KICAD_AGENT_PREFIX=PREFIX)
        with open(SCRATCH / 'up.log', 'w') as log:
            subprocess.run(['python3', REPO / 'agent-loop/bed.py', 'up', DEMOS / project, '--name', self.name],
                           env=self.env, check=True, stdout=log, stderr=log)
        super().__init__(self.beds / self.name / 'tmp/kicad/api.sock')

    def bed(self, *arguments):
        return subprocess.run(['python3', REPO / 'agent-loop/bed.py', arguments[0], self.name, *map(str, arguments[1:])],
                              env=self.env, check=True, capture_output=True, text=True).stdout

    def key(self, keys, window=None):
        self.bed('key', keys, *(['--window', window] if window else []))
        time.sleep(0.7)

    def close(self):
        self.bed('down')


def wait(condition, what, seconds=60):
    end = time.time() + seconds
    while not condition():
        if time.time() > end:
            raise AssertionError(f'timed out: {what}')
        time.sleep(0.05)


def footprint(board, reference):
    return next(f for f in board.get_footprints() if f.reference_field.text.value == reference)


def x_of(board, reference):
    return footprint(board, reference).position.x


def move(board, reference, dx):
    f = footprint(board, reference)
    f.position = Vector2.from_xy(f.position.x + dx, f.position.y)
    board.update_items(f)


def set_value(sch, reference, value):
    s = next(s for s in sch.get_symbols() if s.reference_field.text.value == reference)
    s.value_field.text.value = value
    sch.update_items(s)


def copper_nets(board):
    return {i.id.value: (i.net.name if i.net else '')
            for items in (board.get_tracks(), board.get_vias(), board.get_zones()) for i in items}


# ---- without a window


def rename_nets(text, swap):
    """The netlist with two nets renamed, and with `swap` R13.2 and R12.2 changing places on them"""
    parts = re.split(r'(?=\(net\s+\(code)', text)
    for i, p in enumerate(parts):
        for net, old, new in (('/CLOCK-RB6', 'R13', 'R12'), ('/DATA-RB7', 'R12', 'R13')):
            if swap and f'(name "{net}")' in p[:80]:
                parts[i], count = re.subn(rf'\(ref "{old}"\)(\s+)\(pin "2"', rf'(ref "{new}")\1(pin "2"', p)
                assert count == 1
    return ''.join(parts).replace('"/CLOCK-RB6"', '"/CLOCK-RB6_BUS"').replace('"/DATA-RB7"', '"/DATA-RB7_BUS"')


def export_netlist(directory):
    subprocess.run([f'{PREFIX}/bin/kicad-cli', 'sch', 'export', 'netlist', '-o', directory / 'old.net',
                    next(Path(directory).rglob(Path(SMALL).stem + '.kicad_sch'))], check=True, capture_output=True,
                   env=dict(os.environ, LD_LIBRARY_PATH=f'{PREFIX}/lib', KICAD_CONFIG_HOME=f'{directory}/c2',
                            XDG_DATA_HOME=f'{directory}/d2'))


def import_renamed(api, board, directory, swap):
    before = copper_nets(board)
    export_netlist(directory)
    # With another value, a footprint is changed before the new nets of its pads are added
    text, count = re.subn(r'(\(comp\s+\(ref "[^"]*"\)\s+\(value) "[^"]*"', r'\1 "changed"',
                          rename_nets((directory / 'old.net').read_text(), swap))
    assert count > 10
    (directory / 'new.net').write_text(text)
    result = board.import_netlist(str(directory / 'new.net'))
    after = copper_nets(board)
    changed = [k for k in before if before[k] != after.get(k)]
    print('    ', Counter((before[k], after.get(k)) for k in changed))
    check(changed and all(after[k] == before[k] + '_BUS' for k in changed), 'copper is on the renamed nets')
    check(not any(n in ('/CLOCK-RB6', '/DATA-RB7') for n in after.values()), 'none is left on the old nets')
    check(sum(n == '' for n in after.values()) == sum(n == '' for n in before.values()), 'none lost its net')
    return before, after, result._proto, len(changed)


def check_copper_counts(proto, changed):
    check(proto.copper_net_changed_count == changed and proto.copper_net_lost_count == 0,
          f'the result tells of {proto.copper_net_changed_count} changed and {proto.copper_net_lost_count} lost')


def rename_nets_headless():
    counts = []
    for swap in (False, True):
        s = Server(SMALL)
        try:
            s.open(bt.DOCTYPE_PCB)
            print('   with' if swap else '   without', 'pads changing sides')
            counts.append(import_renamed(s, s.board, s.dir, swap)[2:])
        finally:
            s.close()
    for count in counts:
        check_copper_counts(*count)


def jobs_see_edits(api, board, sch, directory, file):
    def plots(name):
        settings = PlotSettings()
        settings.layers = [BoardLayer.BL_F_Cu]
        os.makedirs(directory / name)
        board.export_position(str(directory / f'{name}.pos'))
        board.export_gerbers(str(directory / name), settings)
        sch.export_netlist(str(directory / f'{name}.net'))
        placed = next(l for f in directory.glob(f'{name}-*.pos') for l in f.read_text().splitlines() if l.startswith('R8 '))
        gerber = next((directory / name).iterdir()).read_text()
        return placed.split()[3:5], re.findall(r'^X.*', gerber, re.M)

    a = plots('a')                                      # Jobs before the edits: they must not leave a copy behind
    move(board, 'R8', 1_234_000)
    set_value(sch, 'R8', '4711R')
    b = plots('b')
    check(a[0] != b[0], f'placement of an unsaved move: {a[0]} -> {b[0]}')
    check(a[1] and a[1] != b[1], 'copper gerber has it')
    check('4711R' in (directory / 'b.net').read_text(), 'netlist has an unsaved value')
    fields = BOMFieldSettings()
    fields.preset_name = 'Grouped By Value'
    sch.export_bom(str(directory / 'b.csv'), fields)
    check('4711R' in (directory / 'b.csv').read_text(), 'BOM has it')
    api.k.update_board_from_schematic()
    check(footprint(board, 'R8').value_field.text.value == '4711R', 'the board is updated from it')
    check('4711R' not in file.read_text(), 'which is not in the file')


def jobs_use_open_document():
    s = Server(SMALL)
    try:
        s.open(bt.DOCTYPE_PCB)
        s.open(bt.DOCTYPE_SCHEMATIC)
        jobs_see_edits(s, s.board, s.sch, s.dir, s.project.with_suffix('.kicad_sch'))
    finally:
        s.close()


def w_jobs_use_open_document():
    b = Bed(SMALL)
    try:
        files = b.beds / b.name / 'files'
        (SCRATCH / 'jobs').mkdir()
        jobs_see_edits(b, b.board, b.sch, SCRATCH / 'jobs', next(files.rglob(Path(SMALL).stem + '.kicad_sch')))
    finally:
        b.close()


def quit_server():
    s = Server(SMALL)
    try:
        s.open(bt.DOCTYPE_PCB)
        move(s.board, 'R8', 1_000_000)
        refused(lambda: s.send(pc.QuitServer()), 'unsaved')
        check(s.process.poll() is None, 'still running')
        s.send(pc.QuitServer(force=True))
        check(s.process.wait(10) == 0, 'ended by request, with exit code 0')
    finally:
        s.close()


def commit_ends_with_client():
    s = Server(SMALL)
    try:
        s.open(bt.DOCTYPE_PCB)
        x, widths = x_of(s.board, 'R8'), sorted(t.width for t in s.board.get_tracks())
        other = Api(s.socket, 'other')
        other.board.begin_commit()
        move(other.board, 'R8', 1_000_000)
        track = other.board.get_tracks()[0]
        track.width += 100_000
        other.board.update_items(track)
        check(sorted(t.width for t in s.board.get_tracks()) != widths, 'the open commit of another client shows')
        same = Api(s.socket, 'other')
        refused(lambda: same.board.begin_commit(), 'already has a commit')
        other.k.close()
        time.sleep(0.3)
        check(x_of(s.board, 'R8') == x and sorted(t.width for t in s.board.get_tracks()) == widths,
              'dropped when that client disconnected')
        commit = same.board.begin_commit()
        s.k.close()
        time.sleep(0.3)
        move(same.board, 'R8', 1_000_000)
        same.board.push_commit(commit, 'x')
        check(x_of(same.board, 'R8') == x + 1_000_000, 'a commit stays when another client disconnects')
    finally:
        s.close()


def quit_during_drc():
    """Nobody is left waiting for a server that ended while it worked for them"""
    s = Server(LARGE)
    try:
        s.open(bt.DOCTYPE_PCB)
        other = Api(s.socket, 'other')
        other.k.ping()
        token = s.send(StartDrcTask(board=s.board._doc), tasks.StartTaskResponse).token
        quitting = threading.Thread(target=lambda: other.send(pc.QuitServer(force=True)))
        quitting.start()
        begin, answer = time.time(), 'none'
        while time.time() - begin < 30:
            asked = time.time()
            try:
                if s.send(tasks.GetTaskStatus(token=token), tasks.TaskStatusResponse).state != tasks.TS_RUNNING:
                    answer = 'the result'
                    break
            except ApiError as e:
                answer = str(e)
                break
            time.sleep(0.1)
        check(time.time() - asked < 20 and ('not ready' in answer or answer == 'the result'), f'the client of the DRC got {answer!r}')
        quitting.join()
        check(s.process.wait(20) == 0, 'the server ended with exit code 0')
    finally:
        s.close()


def check_saved_then_dropped(api, doc, edit, file, save, end):
    """A client's open commit is saved by someone else and dropped then: the file has what the document has not"""
    doc.save()
    client = Api(api.socket, 'other')
    own = client.board if doc._doc.type == bt.DOCTYPE_PCB else client.sch
    edit(doc, 712344)           # Something to save: an open commit alone does not count
    commit = own.begin_commit()
    edit(own, 812345)
    save()
    check('0.812345' in file.read_text(), 'the open commit was saved')
    if end == 'drop':
        own.drop_commit(commit)
    else:
        client.k.close()
        time.sleep(0.5)
    check(doc.is_document_modified(), f'after the {end} the document counts as modified')
    save()
    text = file.read_text()
    check('0.812345' not in text and '0.712344' in text, 'and the next save takes the edit out of the file')


def widen(board, width):
    """One of two tracks: the open commit of a client does not show for footprints"""
    track = board.get_tracks()[width % 2]
    track.width = width
    board.update_items(track)


def saved_then_dropped():
    s = Server(SMALL)
    try:
        s.open(bt.DOCTYPE_PCB)
        s.open(bt.DOCTYPE_SCHEMATIC)
        for doc, edit, suffix in ((s.board, widen, '.kicad_pcb'),
                                  (s.sch, lambda d, n: set_value(d, ('R13', 'R8')[n % 2], f'0.{n}'), '.kicad_sch')):
            for end in ('drop', 'disconnection'):
                check_saved_then_dropped(s, doc, edit, s.project.with_suffix(suffix), doc.save, end)
    finally:
        s.close()


def whole_hierarchy():
    s = Server(LARGE)
    try:
        s.open(bt.DOCTYPE_SCHEMATIC)
        m = ec.SaveDocumentToString(include_subsheets=True)
        m.document.CopyFrom(s.sch._doc)
        m.document.ClearField('sheet_path')
        r = s.send(m, ec.SavedDocumentResponse)
        names = sorted(Path(f.path).name for f in r.subsheets)
        check(names == ['in_out_conn.kicad_sch', 'xilinx.kicad_sch'], f'sheets below the root: {names}')
        check(all(f.contents.startswith('(kicad_sch') and Path(f.path).exists() for f in r.subsheets), 'whole files')
        docs = s.send(ec.GetOpenDocuments(type=bt.DOCTYPE_PROJECT), ec.GetOpenDocumentsResponse).documents
        check([d.project.name for d in docs] == [Path(LARGE).stem], 'the project that is loaded')
    finally:
        s.close()


def refill_in_commit_headless():
    s = Server(SMALL)
    try:
        s.open(bt.DOCTYPE_PCB)
        refill(s, s.board)
        before, commit = fills(s.board), s.board.begin_commit()
        move(s.board, 'R8', 1_000_000)
        s.board.push_commit(commit, 'move')
        check(fills(s.board) == before, 'and are not without asking for it')
        refused(lambda: s.undo(s.board, message='x'), 'headless')
    finally:
        s.close()


def fills(board):
    return {z.id.value: {l: [str(p.proto) for p in polys] for l, polys in z.filled_polygons.items()}
            for z in board.get_zones()}


def refill(api, board):
    board.refill_zones()
    before = fills(board)
    commit = board.begin_commit()
    move(board, 'R8', 1_000_000)
    api.end_commit(board, commit, 'move and refill', refill=True)
    after = fills(board)
    check(after != before, 'zones are refilled when EndCommit returns')
    return commit, before


# ---- with windows


def w_keys_after_jobs():
    b = Bed(SMALL)
    try:
        board, sch = b.board, b.sch
        x = x_of(board, 'R8')
        settings = PlotSettings()
        settings.layers = [BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu, BoardLayer.BL_Edge_Cuts]

        def plot():
            check(board.export_pdf(str(SCRATCH / 'p.pdf'), settings, single_document=False).output_paths, 'plotted')

        for name, job in {'plot': plot, 'gerbers': lambda: board.export_gerbers(str(SCRATCH / 'g')),
                          'DRC': lambda: board.run_drc(), 'refill': lambda: board.refill_zones()}.items():
            if name == 'refill':
                continue        # An undo step of its own
            b.bed('click', 700, 400, '--window', 'PCB Editor')
            b.key('Escape')
            move(board, 'R8', 1_000_000)
            job()
            time.sleep(1)
            b.key('ctrl+z')
            check(x_of(board, 'R8') == x, f'ctrl+z in the board editor after {name}')
            b.key('ctrl+y')
            check(x_of(board, 'R8') == x + 1_000_000, 'ctrl+y too')
            b.key('ctrl+z')

        def value():
            return next(s for s in sch.get_symbols() if s.reference_field.text.value == 'R8').value_field.text.value
        old = value()
        for name, job in {'plot': lambda: sch.export_pdf(str(SCRATCH / 's.pdf')), 'ERC': lambda: sch.run_erc()}.items():
            b.bed('click', 700, 400, '--window', 'Schematic Editor')
            b.key('Escape')
            set_value(sch, 'R8', 'test')
            job()
            time.sleep(1)
            b.key('ctrl+z')
            check(value() == old, f'ctrl+z in the schematic editor after {name}')
        # A job in the editor behind must not take the keyboard from the one in front
        move(board, 'R8', 1_000_000)
        for _ in range(6):                  # The window manager may be faster or slower than KiCad
            set_value(sch, 'R8', 'test')
            b.bed('click', 700, 400, '--window', 'Schematic Editor')
            b.key('Escape')
            board.run_drc()
            time.sleep(1)
            b.key('ctrl+z')
            check(value() == old and x_of(board, 'R8') == x + 1_000_000,
                  'after a DRC behind it, the front editor has the keys')
    finally:
        b.close()


def w_undo_commits():
    b = Bed(SMALL)
    try:
        for doc, change, state in (
                (b.board, lambda: move(b.board, 'R8', 1_000_000), lambda: x_of(b.board, 'R8')),
                (b.sch, lambda: set_value(b.sch, 'R8', str(time.time())),
                 lambda: next(s for s in b.sch.get_symbols() if s.reference_field.text.value == 'R8').value_field.text.value)):
            window = 'PCB Editor' if doc._doc.type == bt.DOCTYPE_PCB else 'Schematic Editor'
            print('   ', window)
            doc.save()
            u = b.unsaved(doc)
            check(not u.changes and not u.other_api_changes and not u.other_user_changes, 'saved: no unsaved changes')
            start = state()

            def edit(name):
                c = doc.begin_commit()
                change()
                doc.push_commit(c, name)
                return c.id, state()
            first, after_first = edit('first')
            second, after_second = edit('second')
            u = b.unsaved(doc)
            check([c.message for c in u.changes] == ['second', 'first'] and u.api_change_count == 2
                  and u.user_change_count == 0 and u.changes[0].id == second, 'two unsaved changes of ours, with ids')
            check(not u.other_api_changes and not u.other_user_changes, 'and no others')
            refused(lambda: b.undo(doc, id=first), 'second')
            check(state() == after_second, 'nothing changed')
            check(b.undo(doc, id=second).message == 'second' and state() == after_first, 'undone by id')
            check(b.redo(doc, message='second').id == second and state() == after_second, 'redone by name')
            b.undo(doc, message='second')
            b.undo(doc, message='first')
            check(state() == start and not b.unsaved(doc).changes, 'both undone, nothing unsaved')
            b.redo(doc, id=first)
            doc.save()
            check(not b.unsaved(doc).changes, 'saved')
            b.undo(doc, id=first)
            u = b.unsaved(doc)
            check([(c.message, c.undone, c.by_api) for c in u.changes] == [('first', True, True)], 'undoing a saved change is one')
            b.redo(doc, id=first)

            # The person's turn
            edit('third')
            b.bed('click', 700, 400, '--window', window)
            b.key('Escape')
            b.key('ctrl+z')
            check(state() == after_first, 'the person undid ours')
            refused(lambda: b.undo(doc, message='third'), 'first')
            b.key('ctrl+y')
            u = b.unsaved(doc)
            check([(c.message, c.by_api) for c in u.changes] == [('third', True)], 'redone by the person, still ours')
            other = Api(b.beds / b.name / 'tmp/kicad/api.sock', 'other')
            commit = other.board.begin_commit() if doc._doc.type == bt.DOCTYPE_PCB else other.sch.begin_commit()
            refused(lambda: b.undo(doc, message='third'), 'commit is open')
            (other.board if doc._doc.type == bt.DOCTYPE_PCB else other.sch).drop_commit(commit)
    finally:
        b.close()


def w_user_changes_counted():
    b = Bed(SMALL)
    try:
        board = b.board
        board.save()
        x = x_of(board, 'R8')
        board.add_to_selection([footprint(board, 'R8')])
        b.bed('click', 700, 400, '--window', 'PCB Editor')
        b.key('Escape')
        board.clear_selection()
        board.add_to_selection([footprint(board, 'R8')])
        b.key('r')
        u = b.unsaved(board)
        check([(c.by_api, c.id.value) for c in u.changes] == [(False, '')] and u.user_change_count == 1,
              f'a turn by hand counts as the user\'s: {[c.message for c in u.changes]}')
        refused(lambda: b.undo(board, message=u.changes[0].message), 'by the user')
        move(board, 'R8', 1_000_000)
        u = b.unsaved(board)
        check((u.api_change_count, u.user_change_count) == (1, 1), 'one of each')
        check(not u.other_api_changes and not u.other_user_changes, 'and no others')
        check(x_of(board, 'R8') == x + 1_000_000, 'moved')
    finally:
        b.close()


def w_saved_then_dropped():
    b = Bed(SMALL)
    try:
        def save():
            b.bed('click', 700, 400, '--window', 'PCB Editor')
            b.key('Escape')
            b.key('ctrl+s')
            time.sleep(1)
        board = b.board
        file = next((b.beds / b.name / 'files').rglob('*.kicad_pcb'))
        for end in ('drop', 'disconnection'):
            check_saved_then_dropped(b, board, widen, file, save, end)
    finally:
        b.close()


def w_unsaved_changes_of_the_person():
    """What the person did is never missing, also where no undo command tells of it"""
    b = Bed(SMALL)
    try:
        board = b.board

        def saved():
            board.save()
            u = b.unsaved(board)
            check(not u.changes and not u.other_user_changes and not u.other_api_changes, 'saved')

        def turn():
            b.bed('click', 700, 400, '--window', 'PCB Editor')
            b.key('Escape')
            board.clear_selection()
            board.add_to_selection([footprint(board, 'R8')])
            b.key('r')
            check([c.by_api for c in b.unsaved(board).changes][:1] == [False], 'turned by hand')

        line = BoardSegment()
        line.layer = BoardLayer.BL_Cmts_User
        line.end = Vector2.from_xy(10_000_000, 0)
        board.create_items(line)
        saved()
        turn()
        board.set_enabled_layers(2, [l for l in board.get_enabled_layers()
                                     if l not in (BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu, BoardLayer.BL_Cmts_User)])
        u = b.unsaved(board)
        check(not u.changes and u.other_user_changes and u.other_api_changes, 'what a request removed from the undo list too')

        # A dialog that the API opens is the person's to fill in
        def page_settings(key):
            request = threading.Thread(target=lambda: b.k.run_action('common.Control.pageSettings'))
            request.start()             # Answered when the dialog is closed
            wait(lambda: 'Page Settings' in b.bed('windows'), 'the dialog')
            b.key(key, 'Page Settings')
            request.join()
            return b.unsaved(board)
        saved()
        u = page_settings('Escape')
        check(not u.changes and not u.other_user_changes and not u.other_api_changes, 'cancelled: nothing')
        u = page_settings('Return')
        check(u.changes and not u.changes[0].by_api and u.user_change_count == 1, 'accepted: the person\'s change')
        refused(lambda: b.undo(board, message=u.changes[0].message), 'by the user')
        check(b.unsaved(board).user_change_count == 1, 'which is still there')
    finally:
        b.close()


def w_undo_in_symbol_editor():
    b = Bed(SMALL)
    try:
        b.k.open_editor(bt.FT_SYMBOL_EDITOR)
        # Library loading may take a while
        def load():
            try:
                b.k.open_library_item('pic_programmer', 'LT1373', bt.DOCTYPE_SYMBOL)
                return True
            except ApiError:
                return False
        wait(load, 'the symbol')
        symbol = b.k.get_symbol()

        def state():
            return sorted(str(i.proto) for i in symbol.get_items(KiCadObjectType.KOT_SCH_PIN))
        states, ids = [state()], []
        for name in ('first', 'second'):
            commit = symbol.begin_commit()
            pin = symbol.get_items(KiCadObjectType.KOT_SCH_PIN)[0]
            pin.position = Vector2.from_xy(pin.position.x + 2_540_000, pin.position.y)
            symbol.update_items(pin)
            symbol.push_commit(commit, name)
            states.append(state())
            ids.append(commit.id)
        check(states[0] != states[1] != states[2], 'two changes')
        check(b.undo(symbol, id=ids[1]).id == ids[1] and state() == states[1], 'the last one is undone, and only that')
        refused(lambda: b.undo(symbol, id=ids[1]), 'first')
        check(state() == states[1], 'trying again undoes no other')
        check(b.redo(symbol, id=ids[1]).id == ids[1] and state() == states[2], 'redone by its id')
        b.undo(symbol, message='second')
        b.undo(symbol, message='first')
        check(state() == states[0], 'both undone')
    finally:
        b.close()


def w_refill_in_commit():
    b = Bed(SMALL)
    try:
        board = b.board
        commit, before = refill(b, board)
        x = x_of(board, 'R8')
        check(b.unsaved(board).changes[0].message == 'move and refill', 'one undo step')
        b.undo(board, id=commit.id)
        check(x_of(board, 'R8') == x - 1_000_000 and fills(board) == before, 'which takes back the move and the fill')
    finally:
        b.close()


def w_rename_nets():
    b = Bed(SMALL)
    try:
        directory = b.beds / b.name / 'files'
        board = b.board

        def pad_nets():
            return {p.id.value: p.net.name for p in board.get_pads()}
        pads_before = pad_nets()
        before, after, *counts = import_renamed(b, board, directory, True)
        pads_after = pad_nets()
        check_copper_counts(*counts)
        b.bed('click', 700, 400, '--window', 'PCB Editor')
        b.key('Escape')
        for _ in range(2):
            b.key('ctrl+z')
            check(copper_nets(board) == before, 'one ctrl+z puts all copper back on the old nets')
            check(pad_nets() == pads_before, 'and the pads')
            b.key('ctrl+y')
            check(copper_nets(board) == after, 'ctrl+y redoes it')
            check(pad_nets() == pads_after, 'for the pads too')
    finally:
        b.close()


def w_undo_removed_footprint():
    """An update removes a part and renames the net of its pad and of copper inside it: undo brings both back on it"""
    project = SCRATCH / 'removed' / Path(SMALL).parent
    shutil.copytree(DEMOS / Path(SMALL).parent, project)
    file = project / (Path(SMALL).stem + '.kicad_pcb')
    parts = re.split(r'(?=\n\t\(footprint )', file.read_text())
    part = next(i for i, p in enumerate(parts) if '"Reference" "R13"' in p)
    line = '(fp_line (start 0 80) (end 2 80) (stroke (width 0.25) (type solid)) (layer "F.Cu") (net "/CLOCK-RB6"))'
    parts[part] = parts[part].replace('\n\t\t(pad "1"', f'\n\t\t{line}\n\t\t(pad "1"', 1)
    file.write_text(''.join(parts))
    b = Bed(project / Path(SMALL).name)
    try:
        board = b.board

        def nets():
            definition = footprint(board, 'R13').definition
            return (sorted(p.net.name for p in definition.pads),
                    [s.proto.net.name for s in definition.shapes if s.layer == BoardLayer.BL_F_Cu], copper_nets(board))
        before = nets()
        check('/CLOCK-RB6' in before[0] and before[1] == ['/CLOCK-RB6'], 'a pad and a line of R13 are on the net')
        directory = b.beds / b.name / 'files'
        export_netlist(directory)
        text = rename_nets((directory / 'old.net').read_text(), False)
        text, count = re.subn(r'\(comp\s+\(ref "R13"\)', '(comp (ref "X13")', text)
        assert count == 1
        text = re.sub(r'\(node\s+\(ref "R13"\)', '(node (ref "X13")', text)
        # A part of another name and symbol, so that R13 is one too many
        text = text.replace('442a4d8d', '442a4dff')
        (directory / 'new.net').write_text(text)
        board.import_netlist(str(directory / 'new.net'))
        check(not any(f.reference_field.text.value == 'R13' for f in board.get_footprints()), 'R13 is removed')
        b.undo(board, message=b.unsaved(board).changes[0].message)
        check(nets() == before, 'undone, everything is on its old net')
    finally:
        b.close()


def w_view():
    b = Bed(LARGE)
    try:
        def view(doc):
            m = ec.GetEditorView()
            m.document.CopyFrom(doc._doc)
            return b.send(m, ec.EditorViewResponse)

        def middle(v):
            a = v.visible_area
            return a.position.x_nm + a.size.x_nm / 2, a.position.y_nm + a.size.y_nm / 2, a.size.x_nm

        board, sch = b.board, b.sch
        for reference in ('R301', 'UARTCAN201', 'C201'):
            f = footprint(board, reference)
            board.focus_on_items([f])
            v = view(board)
            # By their ids, for board coordinates
            pads = [p.position for p in board.get_items_by_id([p.id for p in f.definition.pads])]
            cx, cy, width = middle(v)
            off = [((min(c) + max(c)) / 2 - m) / width
                   for c, m in ((([p.x for p in pads]), cx), (([p.y for p in pads]), cy))]
            what = f'{reference}: pads are {off[0]:.1%}, {off[1]:.1%} of the view\'s width from its middle'
            if reference == 'UARTCAN201':   # Its body is not around the middle of its pads
                print('    ' + what)
            else:
                check(max(map(abs, off)) < 0.02, what)
        print('    ' + v.text.replace('\n', '\n    '))
        check(v.active_layer and v.active_tool.startswith('common.Interactive') or 'elect' in v.active_tool,
              f'layer {v.active_layer}, tool {v.active_tool}, zoom {v.zoom:.2f}')

        symbol = next(s for s in sch.get_symbols() if s.reference_field.text.value == 'R301')
        sch.focus_on_items([symbol])
        v = view(sch)
        print('    ' + v.text.replace('\n', '\n    '))
        cx, cy, width = middle(v)
        check(v.sheet.path_human_readable not in ('', '/'), f'the sheet that is open: {v.sheet.path_human_readable}')
        check(abs(symbol.position.x - cx) < width * 0.02, 'the symbol is in the middle')

        def highlight(*nets, doc=None):
            m = ec.SetHighlightedNets(net_names=nets)
            if doc:
                m.document.CopyFrom(doc._doc)
            r = b.send(m, ec.SetHighlightedNetsResponse)
            return {d.type: list(d.net_names) for d in r.documents}
        r = highlight('GND')
        check(r == {bt.DOCTYPE_PCB: ['GND'], bt.DOCTYPE_SCHEMATIC: ['GND']}, 'highlighted in both editors')
        b.bed('shot', SCRATCH / 'highlight.png', 'PCB Editor')
        r = highlight('+3.3V', 'GND', doc=board)
        check(r == {bt.DOCTYPE_PCB: ['+3.3V', 'GND']}, f'two nets, only on the board: {r}')
        refused(lambda: highlight('no such net'), 'none of the nets')
        check(set(highlight()) == {bt.DOCTYPE_PCB, bt.DOCTYPE_SCHEMATIC}, 'highlighting ended in both')
    finally:
        b.close()


def timed(api, start):
    """Seconds that a task takes, and the longest that KiCad took to answer meanwhile"""
    begin, waits, state = time.time(), [], None
    token = api.send(start, tasks.StartTaskResponse).token
    while state in (None, tasks.TS_RUNNING):
        asked = time.time()
        state = api.send(tasks.GetTaskStatus(token=token), tasks.TaskStatusResponse).state
        waits.append(time.time() - asked)
        time.sleep(0.02)
    check(state == tasks.TS_COMPLETED, 'completed')
    return time.time() - begin, max(waits)


def w_checks_are_quick():
    """DRC and ERC with a window take about as long as without one, and requests are answered meanwhile"""
    def measure(api):
        drc, erc = StartDrcTask(board=api.board._doc), StartErcTask()
        getattr(erc, next(f.name for f in erc.DESCRIPTOR.fields
                          if f.message_type and f.message_type.name == 'DocumentSpecifier')).CopyFrom(api.sch._doc)
        return {name: min(timed(api, start) for _ in range(2)) for name, start in {'DRC': drc, 'ERC': erc}.items()}

    server = Server(LARGE)
    try:
        server.open(bt.DOCTYPE_PCB)
        server.open(bt.DOCTYPE_SCHEMATIC)
        without = measure(server)
    finally:
        server.close()

    b = Bed(LARGE)
    try:
        maps = subprocess.run('grep -l swrast_dri\\\\\\|libgallium /proc/[0-9]*/maps', shell=True, capture_output=True, text=True)
        print('     OpenGL in use:', any(b.name in Path(m).with_name('environ').read_text(errors='replace')
                                        for m in maps.stdout.split()))
        for name, (seconds, wait) in measure(b).items():
            # The dialog costs about a second on a busy machine, however long the check takes
            check(seconds < 2 * without[name][0] + 3 and wait < 1.5,
                  f'{name} {seconds:.2f} s with a window, {without[name][0]:.2f} s without; longest wait {wait:.2f} s')
        b.bed('shot', SCRATCH / 'drc.png', 'PCB Editor')
    finally:
        b.close()


# Run by the system's Python, which has Xlib: asks the window manager to put all KiCad windows into a state
WINDOW_STATE = '''
import sys, time
import Xlib.ext
Xlib.ext.__extensions__[:] = [e for e in Xlib.ext.__extensions__ if e[0] != 'XFIXES']      # As in bed.py
from Xlib import X, display
from Xlib.protocol import event
d = display.Display(sys.argv[1]); root = d.screen().root; state = sys.argv[2]
atom = d.intern_atom

def ask(window, message, *data):
    data = (list(data) + [0] * 5)[:5]
    root.send_event(event.ClientMessage(window=window, client_type=atom(message), data=(32, data)),
                    event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
    d.sync(); time.sleep(0.3)

def title(window):
    name = window.get_full_property(atom('_NET_WM_NAME'), 0)
    return name.value.decode() if name else window.get_wm_name() or ''

windows = {}
for i in root.get_full_property(atom('_NET_CLIENT_LIST'), 0).value:
    w = d.create_resource_object('window', i)
    windows[title(w)] = w
kicad = [w for name, w in windows.items() if 'KiCad' in name or 'Editor' in name]
ask(root, '_NET_NUMBER_OF_DESKTOPS', 2)
ask(root, '_NET_CURRENT_DESKTOP', 0)
if state == 'minimised':
    for w in kicad: ask(w, 'WM_CHANGE_STATE', 3)
else:
    for name, w in windows.items():
        if w in kicad: ask(w, '_NET_ACTIVE_WINDOW', 2)
if state == 'behind another': ask(windows['cover'], '_NET_ACTIVE_WINDOW', 2)
if state == 'on another desktop': ask(root, '_NET_CURRENT_DESKTOP', 1)
active = d.create_resource_object('window', root.get_full_property(atom('_NET_ACTIVE_WINDOW'), 0).value[0])
print('active:', active.id and title(active), '; shown:',
      sum(w.get_attributes().map_state == X.IsViewable for w in kicad), 'of', len(kicad))
'''


def w_answers_in_any_window_state():
    """Requests are answered as fast while the person does not have KiCad in front"""
    b = Bed(SMALL)
    try:
        screen = b.bed('run', 'printenv', 'DISPLAY').split()[-1]
        cover = subprocess.Popen(['xterm', '-T', 'cover', '-geometry', '400x100+0+0', '-e', 'sleep', '600'],
                                 env=dict(os.environ, DISPLAY=screen))
        time.sleep(1)
        slowest = {}
        try:
            for state in ('focused', 'behind another', 'minimised', 'on another desktop', 'focused again'):
                shown = subprocess.run(['python3', '-c', WINDOW_STATE, screen, state], check=True, stdout=subprocess.PIPE,
                                       text=True).stdout
                time.sleep(3)
                times = {'board': [], 'schematic': []}
                for _ in range(50):
                    for name, document in (('board', b.board), ('schematic', b.sch)):
                        time.sleep(0.05)            # KiCad has nothing to do when a request comes
                        begin = time.time()
                        document.is_document_modified()
                        times[name].append(time.time() - begin)
                times['edit and redraw'] = []
                for i in range(30):
                    begin = time.time()
                    move(b.board, 'R8', 1_000_000 if i % 2 else -1_000_000)
                    b.board.is_document_modified()
                    times['edit and redraw'].append(time.time() - begin)
                    time.sleep(0.05)
                median = {name: sorted(t)[len(t) // 2] for name, t in times.items()}
                print(f'     {state:20}', *(f'{name}: median {median[name] * 1000:.1f}, longest {max(t) * 1000:.0f} ms;'
                                            for name, t in times.items()), shown.strip())
                slowest[state] = max(median.values())
        finally:
            cover.kill()
        check(max(slowest.values()) < 3 * slowest['focused'] + 0.02, 'no state is slower')
    finally:
        b.close()


TESTS = [rename_nets_headless, jobs_use_open_document, quit_server, quit_during_drc, commit_ends_with_client,
         saved_then_dropped, whole_hierarchy, refill_in_commit_headless, w_jobs_use_open_document, w_keys_after_jobs,
         w_undo_commits, w_user_changes_counted, w_saved_then_dropped, w_unsaved_changes_of_the_person,
         w_undo_in_symbol_editor, w_refill_in_commit, w_rename_nets, w_undo_removed_footprint, w_view, w_checks_are_quick,
         w_answers_in_any_window_state]

failed = []
for test in TESTS:
    if A.only and not any(name in test.__name__ for name in A.only.split(',')):
        continue
    print(test.__name__, flush=True)
    try:
        test()
    except Exception:
        traceback.print_exc(file=sys.stdout)
        failed.append(test.__name__)

print('failed: ' + ', '.join(failed) if failed else 'all passed')
sys.exit(bool(failed))
