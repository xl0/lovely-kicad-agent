"""Drives a KiCad whose files change under it, in a bed of bed.py. For scenarios.py, started by files_test.py."""
import copy
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import bed as bedlib
from google.protobuf.empty_pb2 import Empty
from kipy import KiCad
from kipy.board_types import BoardText
from kipy.errors import ApiError, ConnectionError as KipyConnectionError
from kipy.geometry import Vector2
from kipy.proto.board.board_types_pb2 import BoardLayer
from kipy.proto.common.commands import editor_commands_pb2 as ec, library_commands_pb2
from kipy.proto.common.types.base_types_pb2 import DocumentType
from kipy.proto.common.types.library_types_pb2 import LibraryLoadStatus, LibraryTableScope, LibraryType
from kipy.schematic_types import SchematicText

SCRATCH = os.environ['FILES_SCRATCH']
DEMOS = Path(__file__).resolve().parents[2] / 'kicad/demos'
SMALL = 'pic_programmer/pic_programmer'                                             # One sheet below the root: pic_sockets
SHEETS = 'kit-dev-coldfire-xilinx_5213/kit-dev-coldfire-xilinx_5213'                # Two: xilinx and in_out_conn
PCB, SCH = DocumentType.DOCTYPE_PCB, DocumentType.DOCTYPE_SCHEMATIC
TITLE = {PCB: 'PCB Editor', SCH: 'Schematic Editor'}
EXTENSION = {PCB: 'kicad_pcb', SCH: 'kicad_sch'}
STATES = {0: 'unknown', 1: 'clean', 2: 'modified', 3: 'conflict', 4: 'file_changed'}
MESSAGE = re.compile(r'another program|^Loaded |^Saved\.|^Read-only: |Your edits |Your unsaved|onverted|could not be |cannot be |not saved|'
                     r'write-protected|local history|the text you are typing|is closed|imulator')


# ---- files


def digest(path):
    with open(path, 'rb') as f:
        return hashlib.sha1(f.read()).hexdigest()[:12]


def read(path, errors=None):
    with open(path, errors=errors) as f:
        return f.read()


def write(path, text):
    """In one step, as git and careful programs do."""
    with open(f'{path}.tmp~', 'w') as f:
        f.write(text)
    os.rename(f'{path}.tmp~', path)


def tree(d, local=False):
    """{file: (hash, mtime_ns, inode)} of the project's files that count. local: the settings that are the person's own, too."""
    found = {}
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if x not in ('.git', '.history') and not x.endswith('-backups')]
        for f in files:
            if re.search(r'\.kicad_(pcb|sch|pro|dru|sym|mod)$|-lib-table$', f) or local and f.endswith('.kicad_prl'):
                p = f'{root}/{f}'
                st = os.stat(p)
                found[os.path.relpath(p, d)] = (digest(p), st.st_mtime_ns, st.st_ino)
    return found


def changed(before, after):
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def version(path):
    return re.search(r'\(version \d+\)', read(path)[:300])[0]


def balanced(path):
    s = re.sub(r'"(?:[^"\\]|\\.)*"', '', read(path))
    return s.count('(') == s.count(')') > 0 and s.rstrip().endswith(')')


def add_text(path, text, x=20, y=20):
    """An outside edit: puts a text into a board or sheet file."""
    content = read(path).rstrip()
    assert content.endswith(')')
    u = uuid.uuid4()
    if path.endswith('.kicad_pcb'):
        item = (f'\t(gr_text "{text}"\n\t\t(at {x} {y} 0)\n\t\t(layer "F.SilkS")\n\t\t(uuid "{u}")\n\t\t(effects\n\t\t\t(font\n'
                '\t\t\t\t(size 1 1)\n\t\t\t\t(thickness 0.15)\n\t\t\t)\n\t\t)\n\t)\n')
    else:
        item = (f'\t(text "{text}"\n\t\t(exclude_from_sim no)\n\t\t(at {x} {y} 0)\n\t\t(effects\n\t\t\t(font\n'
                f'\t\t\t\t(size 1.27 1.27)\n\t\t\t)\n\t\t)\n\t\t(uuid "{u}")\n\t)\n')
    write(path, content[:-1] + item + ')\n')


def set_clearance(pro, value, **others):
    """An outside edit of the project file. `others`: members of its top level."""
    data = json.loads(read(pro))
    data['net_settings']['classes'][0]['clearance'] = value
    write(pro, json.dumps(data | others, indent=2) + '\n')


def clearance(pro):
    return json.loads(read(pro))['net_settings']['classes'][0]['clearance']


def project(name, demo=SMALL, as_shipped=False):
    """The .kicad_pro of a scratch copy of a demo, in the current file format unless `as_shipped`."""
    source = DEMOS / f'{demo}.kicad_pro'
    target = f'{SCRATCH}/{name}/files/{source.parent.name}'
    shutil.copytree(source.parent, target, ignore=shutil.ignore_patterns('*.lck', '*-backups', '.history', '*.kicad_prl'))
    for f in [] if as_shipped else os.listdir(target):  # `sch upgrade` converts only the sheet it is given
        if f.endswith(('.kicad_sch', '.kicad_pcb')):
            bedlib.cli(f[-3:], 'upgrade', f'{target}/{f}')
            # KiCad looks for STEP models in the place of these on opening, which leaves a board modified that nobody edited
            write(f'{target}/{f}', read(f'{target}/{f}').replace('.wrl"', '.step"'))
    return f'{target}/{source.name}'


def git(d, *arguments):
    # No signing or hooks the user may have for their own repositories
    return subprocess.run(['git', '-C', d, '-c', 'user.name=test', '-c', 'user.email=test@localhost', '-c', 'commit.gpgsign=false', *arguments],
                          check=True, capture_output=True, text=True).stdout


def repository(name, demo=SMALL, as_shipped=False):
    """The same as a git repository, on branch A. B has other contents, C (of SHEETS) also other sheets."""
    pro = project(name, demo, as_shipped)
    d, base = os.path.dirname(pro), pro.removesuffix('.kicad_pro')
    git(d, 'init', '-q', '-b', 'A')
    write(f'{d}/.gitignore', '.history/\n.gitignore\n*.lck\n*.kicad_prl\nfp-info-cache\n*-backups/\n*-kept-*\n*-bak\n_autosave-*\n*.recovered.*\n*~\n')

    def record(message):
        git(d, 'add', '-A')
        git(d, 'commit', '-q', '-m', message)
    record('A')
    if as_shipped:
        return pro
    git(d, 'checkout', '-q', '-b', 'B')
    add_text(f'{base}.kicad_pcb', 'ON-B')
    add_text(f'{base}.kicad_sch', 'ON-B')
    add_text(f'{d}/{"xilinx" if demo == SHEETS else "pic_sockets"}.kicad_sch', 'SHEET-ON-B')
    set_clearance(pro, 0.137)
    record('B')
    if demo == SHEETS:  # xilinx renamed to controller, in_out_conn removed, extra added
        git(d, 'checkout', '-q', '-b', 'C', 'A')
        git(d, 'mv', 'xilinx.kicad_sch', 'controller.kicad_sch')
        git(d, 'mv', 'in_out_conn.kicad_sch', 'extra.kicad_sch')
        root = read(f'{base}.kicad_sch').replace('"xilinx.kicad_sch"', '"controller.kicad_sch"')
        block = next(b for b in re.findall(r'\n\t\(sheet\n.*?\n\t\)', root, re.S) if '"in_out_conn.kicad_sch"' in b)
        extra = re.sub(r'\n\t\t\(pin .*?\n\t\t\)', '', block, flags=re.S).replace('"in_out_conn.kicad_sch"', '"extra.kicad_sch"')
        extra = re.sub(r'\(uuid "[^"]*"\)', f'(uuid "{uuid.uuid4()}")', extra).replace('"inout_user"', '"extra"')
        write(f'{base}.kicad_sch', root.replace(block, extra))
        content = read(f'{d}/extra.kicad_sch')
        head = re.match(r'\(kicad_sch\n(?:\t\((?:version|generator|generator_version|paper) .*\n|\t\(uuid .*\n)*', content)[0]
        write(f'{d}/extra.kicad_sch', re.sub(r'\(uuid "[^"]*"\)', f'(uuid "{uuid.uuid4()}")', head) + '\t(lib_symbols)\n\t(embedded_fonts no)\n)\n')
        add_text(f'{d}/extra.kicad_sch', 'ON-EXTRA')
        record('C')
    git(d, 'checkout', '-q', 'A')
    return pro


# ---- KiCad


os.environ['KICAD_BED_AUTOSAVE'] = '1'  # as KiCad does by default, unless a scenario's settings say otherwise
bed_settings = bedlib.settings
RUNS = []  # of the scenario


class Bed(bedlib.Bed):
    """Its KiCad runs with preload.c and with the environment `more`."""
    more = {}

    def start(self, *command):
        if not command[0].startswith(bedlib.PREFIX):
            return super().start(*command)
        with open(f'{self.dir}/kicad.log', 'a') as log:
            return subprocess.Popen(command, env=self.env() | {'PYTHONPATH': '', 'LD_PRELOAD': f'{SCRATCH}/preload.so'} | self.more,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)


class Run:
    """A KiCad in a bed, on the project file `pro` itself. `dir` is its directory, `base` its path without extension.
    settings: {'section.key': value} for kicad_common.json. choice: how the question about an older format is answered.
    dialogs(run): answers dialogs of the scenario's own at the start, true if it did something."""

    def __init__(self, name, pro, settings=None, editors=(PCB, SCH), choice=None, dialogs=None, env=None):
        self.name, self.choice, self.dialogs = name, choice, dialogs
        self.failures, self.asked, self.asking, self.recovery_offered = [], 0, False, False
        self.base, self.dir = pro.removesuffix('.kicad_pro'), os.path.dirname(pro)
        self.stem = os.path.basename(self.base)
        RUNS.append(self)

        def with_mine(directory, number, *others):
            bed_settings(directory, number, *others)
            path = f'{directory}/{number}/kicad_common.json'
            config = json.loads(read(path)) | {'meta': {'version': 7}}  # of an older one the local history is migrated to zip files
            for key, value in (settings or {}).items():
                section, _, key = key.partition('.')
                config.setdefault(section, {})[key] = value
            write(path, json.dumps(config))
        bedlib.settings, bedlib.copy_project = with_mine, lambda pro, *_: pro
        self.bed = type('Bed', (Bed,), {'more': env or {}}).up(pro, name, bare=True)
        self.connect(editors)

    def connect(self, editors):
        self.api = KiCad(socket_path=f'ipc://{self.bed.dir}/tmp/kicad/api.sock', client_name='files-test', timeout_ms=120000)
        self.docs, error = {}, None
        for kind in editors:
            self.wait(self.bed.windows, 20)
            for attempt in range(300):
                self.answer()  # first: a question would swallow the key
                if attempt % 100 == 0 and not self.shown(TITLE[kind]):  # upstream has no OpenEditor request yet
                    self.wait(lambda: self.answer() or self.shown(' \N{EM DASH} KiCad') or self.shown(TITLE[kind]), 20)
                if attempt % 100 == 0 and not self.shown(TITLE[kind]):
                    self.bed.key('ctrl+p' if kind == PCB else 'ctrl+e', ' \N{EM DASH} KiCad')
                try:
                    self.docs[kind] = self.api.get_board() if kind == PCB else self.api.get_schematic()
                    break
                except (ApiError, KipyConnectionError) as e:
                    error = e
                    time.sleep(0.2)
            else:
                self.shot('connect')
                raise error
            self.wait(lambda: self.answer() or self.shown(TITLE[kind]), 30)
            self.bed.place(TITLE[kind], 0, 0, 1900, 1040)
        time.sleep(1)
        self.answer()
        time.sleep(3)  # it goes on loading for a while: libraries, the 3D view, the first look at the files

    def second(self):
        """Another client of the same KiCad, for another thread."""
        other = copy.copy(self)
        other.api = KiCad(socket_path=f'ipc://{self.bed.dir}/tmp/kicad/api.sock', client_name='second', timeout_ms=120000)
        other.docs = {k: other.api.get_board() if k == PCB else other.api.get_schematic() for k in self.docs}
        return other

    def answer(self):
        """The dialogs that may come up with a project."""
        titles = [w[0] for w in self.bed.windows()]
        question = 'Older File Format' in titles
        self.asked, self.asking = self.asked + (question and not self.asking), question
        if self.dialogs and self.dialogs(self):
            return
        if 'Recover Unsaved Changes' in titles:
            self.recovery_offered = True
            self.press('Discard', 'Recover Unsaved Changes')
            time.sleep(1)
        elif 'Information' in titles:  # OpenGL now and then fails to start in a bed
            self.note('an Information dialog at the start')
            for _ in range(10):
                if not self.shown('Information'):
                    return
                try:
                    self.bed.key('Return', 'Information')
                except SystemExit:  # it has closed in the meantime
                    return
                time.sleep(0.5)
            raise RuntimeError('the Information dialog stays')
        elif self.choice and question:
            time.sleep(0.5)
            try:
                if self.choice in ('Escape', 'Return'):
                    self.bed.key(self.choice, 'Older File Format')
                else:
                    self.press(self.choice, 'Older File Format')
            except SystemExit:  # it stays up while the files are converted, and has just closed
                return
            time.sleep(1)

    def pids(self):
        found = []
        for p in bedlib.inside(self.bed.dir):
            try:
                if os.path.basename(os.readlink(f'/proc/{p}/exe')) in ('kicad', 'pcbnew', 'eeschema'):
                    found.append(p)
            except OSError:
                pass
        return found

    def kill(self):
        killed = self.pids()
        for p in killed:
            os.kill(p, signal.SIGKILL)

        def gone(p):  # a zombie whose other threads are still exiting holds its locks
            try:
                return read(f'/proc/{p}/stat').rsplit(')', 1)[1].split()[0] == 'Z' and len(os.listdir(f'/proc/{p}/task')) == 1
            except OSError:
                return True
        self.wait(lambda: all(gone(p) for p in killed), 20)
        time.sleep(0.3)

    def restart(self, editors=(PCB, SCH), program=None):
        """KiCad again after kill(), or another `program` on a file: (name, path)"""
        sock = f'{self.bed.dir}/tmp/kicad/api.sock'
        if os.path.exists(sock):
            os.remove(sock)
        name, path = program or ('kicad', self.bed.project)
        self.bed.start(f'{bedlib.PREFIX}/bin/{name}', path)
        self.wait(lambda: os.path.exists(sock) and self.bed.windows(), 60)
        self.connect(editors)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for m in self.live():
            self.note(m)
        self.bed.down()

    # What it shows

    def titles(self):
        return [w[0] for w in self.bed.windows()]

    def shown(self, title):
        return any(title in t for t in self.titles())

    def live(self):
        """The messages of the info bars so far, by preload.c. A release build has no traces."""
        found = []
        for at, m in re.findall(r'\[label\] ([\d.]+) (.*)', read(f'{self.bed.dir}/kicad.log', 'replace')):
            m = m.replace('__', '_')  # a doubled mnemonic
            if MESSAGE.search(m) and not (found and found[-1][1] == m and float(at) - found[-1][0] < 1):
                found.append((float(at), m))
        return [m for _, m in found]

    def says(self, part, since=0):
        return any(part in m for m in self.live()[since:])

    def wait(self, condition, seconds=10, step=0.05):
        """Seconds until the condition held, None if it did not."""
        start = time.time()
        while time.time() - start < seconds:
            if condition():
                return round(time.time() - start, 2)
            time.sleep(step)
        return None

    def shot(self, name, title=None):
        self.bed.shot(f'{SCRATCH}/{self.name}-{name}.png', title)

    # The pointer

    def find(self, label, title=''):
        """The middle of the button or menu entry `label` in a window called `title`, None if there is none on the screen."""
        answer = f'{self.bed.dir}/answer'
        write(f'{self.bed.dir}/ask', label)
        if self.wait(lambda: os.path.exists(answer), 10) is None:
            raise RuntimeError('no answer from preload.c')
        lines = read(answer).splitlines()
        os.remove(answer)
        for line in lines:
            place, _, window = line.partition('\t')
            if title in window:
                x, y, w, h = map(int, place.split())
                return x + w // 2, y + h // 2

    def press(self, label, title=''):
        """Clicks it. False if it doesn't come up."""
        if title:
            self.bed.focus(title)
            time.sleep(0.5)
        place = []
        if self.wait(lambda: place.append(self.find(label, title)) or place[-1], 5) is None:
            self.note(f'no {label!r} in {title!r}')
            return False
        self.bed.click(*place[-1])
        return True

    def menu(self, kind, menu, entry):
        return self.press(menu, TITLE[kind]) and self.press(entry)

    # The API

    def path(self, kind):
        return f'{self.base}.{EXTENSION[kind]}'

    def file(self, kind):
        return read(self.path(kind))

    def state(self, kind):
        """(state, read-only)"""
        command = ec.GetDocumentModifiedState()
        command.document.CopyFrom(self.docs[kind].document)
        r = self.api._client.send(command, ec.GetDocumentModifiedStateResponse)
        return STATES[r.state], r.read_only

    def clean(self, seconds=20):
        """Seconds until everything is saved or loaded"""
        return self.wait(lambda: all(self.state(k)[0] == 'clean' for k in self.docs), seconds)

    def texts(self, kind, sheet=None):
        doc = self.docs[kind].for_sheet(sheet) if sheet else self.docs[kind]
        for _ in range(200):
            try:
                return {t.value if hasattr(t, 'value') else t.text.value for t in doc.get_text()}
            except ApiError as e:  # refused while it loads
                if 'busy' not in str(e):
                    raise
                time.sleep(0.1)
        raise RuntimeError('busy all the time')

    def sheets(self):
        return list(self.docs[SCH].iter_sheets())

    def sheet(self, name):
        return next(s for s in self.sheets() if s.filename.endswith(f'{name}.kicad_sch'))

    def all_texts(self):
        """Of the whole schematic"""
        return set().union(*(self.texts(SCH, s) for s in self.sheets()))

    def edit(self, kind, text, sheet=None, x=20, y=30):
        """A text put into the document"""
        t = BoardText() if kind == PCB else SchematicText()
        t.value, t.position = text, Vector2.from_xy_mm(x, y)
        if kind == PCB:
            t.layer = BoardLayer.BL_F_SilkS
        return (self.docs[kind].for_sheet(sheet) if sheet else self.docs[kind]).create_items(t)

    def saved(self, kind, text, seconds=15):
        """Seconds until the text is in the file"""
        return self.wait(lambda: text in self.file(kind), seconds)

    def loaded(self, kind, text, seconds=15):
        """Seconds until it is in the editor"""
        return self.wait(lambda: text in self.texts(kind), seconds)

    def save(self, kind):
        """None, or the refusal."""
        try:
            self.docs[kind].save()
        except ApiError as e:
            return str(e)

    def send(self, command, answer=None):
        """None or the answer, or the refusal as a string."""
        try:
            r = self.api._client.send(command, answer or Empty)
            return r if answer else None
        except ApiError as e:
            return str(e)

    def library_loaded(self, nickname):
        """Whether a symbol library of the project is in memory; does not make KiCad load it."""
        r = self.send(library_commands_pb2.GetLibraryStatuses(types=[LibraryType.LT_SYMBOL], scope=LibraryTableScope.LTS_PROJECT),
                      library_commands_pb2.LibraryStatusResponse)
        return any(e.entry.nickname == nickname and e.status == LibraryLoadStatus.LLS_LOADED for e in r.libraries)

    def revert(self, kind):
        """None, or the refusal. Not kipy's, which sets a field that only a KiCad with `live` has."""
        command = ec.RevertDocument()
        command.document.CopyFrom(self.docs[kind].document)
        return self.send(command)

    def convert(self, kind):
        command = ec.ConvertDocument()
        command.document.CopyFrom(self.docs[kind].document)
        return self.send(command)

    def history(self, text):
        """Subjects of the local history's states that contain a text."""
        d = f'{self.dir}/.history'
        if not os.path.isdir(d):
            return []
        run = lambda *a: subprocess.run(['git', '-C', d, *a], capture_output=True, text=True)
        return [run('log', '-1', '--format=%s', r).stdout.strip() for r in run('rev-list', '--all').stdout.split()
                if run('grep', '-qF', text, r).returncode == 0]

    def kept(self):
        """{name: contents} of the copies made where the history can't"""
        return {f: read(f'{self.dir}/{f}') for f in os.listdir(self.dir) if '-kept-' in f}

    # Verdicts

    def check(self, what, ok, detail=''):
        print(f'{"ok  " if ok else "FAIL"} {self.name}: {what}' + (f'  [{detail}]' if detail != '' else ''), flush=True)
        if not ok:
            self.failures.append(what)
            try:
                self.shot(len(self.failures))
            except (Exception, SystemExit) as e:
                print('  no screenshot:', e)
        return ok

    def note(self, *what):
        print(f'     {self.name}:', *what, flush=True)


SCENARIOS = {}


def scenario(f=None, *, needs=None, on_request=False):
    """needs: a branch without which files_test.py skips it. on_request: only when named."""
    if f is None:
        return scenario
    SCENARIOS[f.__name__] = f
    return f


def main():
    SCENARIOS[sys.argv[1]]()
    failed = [f'{r.name}: {what}' for r in RUNS for what in r.failures]
    print('failed: ' + '; '.join(failed) if failed else 'passed')
    sys.exit(bool(failed))
