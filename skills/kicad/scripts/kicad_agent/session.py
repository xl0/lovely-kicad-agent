"""Finding a KiCad that has the project, and changing its documents safely.

Every connection to KiCad is made here. The rules this file enforces:
- an open project is edited through the KiCad that has it, never through its files (`connect`, `start`);
- edits are collected first and sent in one go, one undo step, dropped whole if any fails (`Edit`);
- what the person changed since we read it is not overwritten (`Edit`);
- the person's documents are saved only when they said so (`may_save`).
"""
import contextlib
import glob
import hashlib
import os
import re
import shutil
import socket as socket_module
import subprocess
import sys
import tempfile
import time

from kipy import KiCad
from kipy.errors import ApiError, ConnectionError
from kipy.proto.common import ApiStatusCode
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.common.types.base_types_pb2 import DocumentType, FrameType
from kipy.proto.common.types.library_types_pb2 import LibraryTableScope, LibraryType

REPO = os.path.realpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), '../../../..'))
PREFIX = os.environ.get('KICAD_AGENT_PREFIX') or f'{REPO}/dist/agent'
STOCK = os.environ.get('KICAD_LIBRARY_DATA') or '/usr/share/kicad-nightly'  # KiCad's own libraries, as in build/build.sh
SOCKETS = f'{tempfile.gettempdir()}/kicad'
CLIENT = 'kicad-agent'  # one name for all our clients: KiCad lets a name hold one commit at a time, so they queue up,
                        # and one that died with a commit open can be cleaned up after
PCB, SCH = DocumentType.DOCTYPE_PCB, DocumentType.DOCTYPE_SCHEMATIC
EDITOR = {PCB: FrameType.FT_PCB_EDITOR, SCH: FrameType.FT_SCHEMATIC_EDITOR}
SUFFIX = {PCB: '.kicad_pcb', SCH: '.kicad_sch'}
VERSION = re.compile(r'\(version (\d+)\)')  # of a file's format, in its first lines


class Problem(Exception):
    """Something to tell the caller, not a bug: printed without a traceback."""


class Busy(Problem):
    """KiCad refuses requests while the person is in a dialog or in the middle of a move, and while a check runs."""


def client_at(path):
    """The client for a socket. Its every request waits up to 10 s for a busy KiCad, then raises Busy."""
    client = KiCad(socket_path=f'ipc://{path}', client_name=CLIENT, timeout_ms=120000)  # DRC, a netlist import, opening an
    send = client._client.send                                                          # editor hold up the answer

    def patient(command, response_type):
        end = time.time() + 10
        while True:
            try:
                return send(command, response_type)
            except ApiError as e:
                if e.code != ApiStatusCode.AS_BUSY:
                    raise
                if time.time() > end:
                    raise Busy('KiCad is busy: a check is running, a dialog is open or the person is in the middle of '
                               'something. Nothing was changed; try later') from None
            time.sleep(0.2)
    client._client.send = patient
    return client


def find_project(given=None):
    """The project's path without extension: as given (any of its files, or its directory), else from
    $KICAD_PROJECT, else the only project in the working directory or the nearest one above it."""
    given = given or os.environ.get('KICAD_PROJECT')
    if given and not os.path.isdir(given):
        base = os.path.abspath(given)
        base = base if os.path.exists(base + '.kicad_pro') else os.path.splitext(base)[0]
        if not os.path.exists(base + '.kicad_pro'):
            raise Problem(f'no project {base}.kicad_pro')
        return base
    d = os.path.abspath(given or '.')
    while True:
        found = sorted(glob.glob(f'{glob.escape(d)}/*.kicad_pro'))
        if len(found) == 1:
            return found[0][:-len('.kicad_pro')]
        if found:
            raise Problem('several projects here, name one with -p: ' + ', '.join(map(os.path.basename, found)))
        if given or os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


def running():
    """[(socket, client, {project: {document types open}})] of every KiCad that answers."""
    found = []
    paths = glob.glob(f'{SOCKETS}/*.sock')
    if os.environ.get('KICAD_API_SOCKET'):
        paths = [os.environ['KICAD_API_SOCKET'].removeprefix('ipc://')]
    for path in sorted(paths):
        with socket_module.socket(socket_module.AF_UNIX) as s:
            if s.connect_ex(path):  # left by a KiCad that is gone
                continue
        client = client_at(path)
        projects = {}
        for kind in (SCH, PCB):
            try:
                documents = client.get_open_documents(kind)
            except ApiError:  # no such editor open
                continue
            for d in documents:
                projects.setdefault(os.path.realpath(f'{d.project.path}/{d.project.name}'), set()).add(kind)
        found.append((path, client, projects))
    return found


# The rules about files, all of them here.
# 1. The open document is the one source of truth. An open project is edited through KiCad's API and never through its
#    files, by nobody: nothing in this package writes them, and `refusal` keeps a second KiCad off them.
# 2. What reads files (git, kicad-cli) sees the document only after `Session.flush`.
# 3. A document in an older format than this KiCad writes is read-only: saving would convert it, and the KiCad it is from could
#    not open it any more. Only the person decides that (`start` with convert). `Document.read_only` is to be KiCad's own answer once it has one.
# 4. Until KiCad saves by itself, saving in the person's KiCad is theirs to decide (`may_save`). To go when it does.

def may_save(document, asked):
    if not document.session.headless and not asked:
        raise Problem(f"the {document.name} is open in the person's KiCad with unsaved edits, maybe theirs too: "
                      'saving is for them to say. Once they have: `kc save --asked`')


def older_files(project, kind, version):
    """The files of a document (the board, or the schematic's sheets) in an older format than `version`."""
    todo, seen, found = [project + SUFFIX[kind]], set(), []
    while todo:
        path = os.path.normpath(todo.pop())
        if path in seen or not os.path.exists(path):
            continue
        seen.add(path)
        with open(path, encoding='utf-8') as f:
            text = f.read()
        if (found_here := VERSION.search(text[:500])) and int(found_here[1]) < version:
            found.append(path)
        if kind == SCH:
            todo += [os.path.join(os.path.dirname(path), s) for s in re.findall(r'\(property "Sheet ?file" "([^"]+)"', text)]
    return sorted(found)


def locks(project):
    d, name = os.path.split(project)
    return sorted(glob.glob(f'{glob.escape(d)}/~{glob.escape(name)}.*.lck'))


def connect(project=None):
    """The Session of the KiCad that has the project open. Never starts one."""
    project = find_project(project)
    here = running()
    if project is None:
        projects = {p for _, _, ps in here for p in ps}
        if len(projects) != 1:
            raise Problem('no project here; name one with -p. Open in KiCad: ' + (', '.join(sorted(projects)) or 'none'))
        project = projects.pop()
    for path, client, projects in here:
        if os.path.realpath(project) in projects:
            return Session(project, path, client)
    if locks(project):
        raise Problem(refusal(project))
    raise Problem(f'{project}: not open in any KiCad. `kc start` opens it without a window')


def refusal(project):
    return (f'{project} is locked ({", ".join(map(os.path.basename, locks(project)))}): a KiCad this cannot reach has it, '
            'and two on the same files overwrite each other. Ask the person to turn on Preferences > Plugins > KiCad API '
            'and open the schematic or board editor. If no KiCad runs (it crashed), they can delete the lock files.')


def configuration():
    """The environment for a KiCad without a window. One that finds no library tables in the person's settings gets settings of its
    own with the stock libraries; the person's stay as they are, for KiCad to ask them about."""
    with tempfile.TemporaryDirectory() as d:  # a KiCad that never ran would make its directory in the person's settings
        version = subprocess.run([f'{PREFIX}/bin/kicad-cli', 'version'], capture_output=True, text=True, check=True,
                                 env=dict(os.environ, KICAD_CONFIG_HOME=d, XDG_DATA_HOME=d)).stdout
    version = '.'.join(version.split('.')[:2])
    home = os.environ.get('KICAD_CONFIG_HOME') or os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'), 'kicad')
    if os.path.exists(f'{home}/{version}/sym-lib-table'):
        return dict(os.environ)
    own = f'{SOCKETS}/agent-settings'
    os.makedirs(f'{own}/{version}', exist_ok=True)
    for table in ('sym-lib-table', 'fp-lib-table'):
        if not os.path.exists(f'{STOCK}/template/{table}'):
            raise Problem(f'no library tables in {home}/{version}, and no stock ones in {STOCK}/template: '
                          'set KICAD_LIBRARY_DATA to where KiCad\'s libraries are')
        shutil.copyfile(f'{STOCK}/template/{table}', f'{own}/{version}/{table}')
    print(f'(no library tables in {home}/{version}: this KiCad gets the stock ones, in {own})', file=sys.stderr)
    return dict(os.environ, KICAD_CONFIG_HOME=own)


def start(project=None, window=False):
    """The Session of the KiCad that has the project, with both editors open; else a new one:
    without a window, or with one on $DISPLAY. A new one keeps running until `stop` (or the person closes it)."""
    project = find_project(project)
    if project is None:
        return connect().open()
    try:
        return connect(project).open()
    except Problem:
        pass
    if locks(project):
        # A project manager with no editor open does not say which project it has. Let it open an editor, and look.
        for path, client, projects in running():
            if not projects:
                with contextlib.suppress(ApiError):
                    client.open_editor(EDITOR[SCH])
        try:
            return connect(project).open()
        except Problem:
            raise Problem(refusal(project)) from None
    binary = f'{PREFIX}/bin/{"kicad" if window else "kicad-cli"}'
    if not os.path.exists(binary):
        raise Problem(f'no KiCad at {PREFIX}: set KICAD_AGENT_PREFIX to its install directory')
    os.makedirs(SOCKETS, exist_ok=True)
    before = {p for p, _, _ in running()}
    socket = f'{SOCKETS}/agent-{hashlib.sha1(project.encode()).hexdigest()[:10]}.sock'
    command = [binary, project + '.kicad_pro'] if window else [binary, 'api-server', '--socket', socket]
    log_path = f'{socket[:-5]}.log'
    env = None if window else configuration()
    with open(log_path, 'w') as log:
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    client = None
    for _ in range(600):
        for path, c, _ in running():
            if path not in before if window else path == socket:  # another agent may be starting one too
                socket, client = path, c
        if client:
            break
        if process.poll() is not None:
            raise Problem(f'KiCad did not start: {log_path}')
        time.sleep(0.1)
    if not client:
        raise Problem('KiCad started but its API does not answer (Preferences > Plugins > KiCad API is off?)')
    session = Session(project, socket, client)
    if window:
        return session.open()
    for kind in (PCB, SCH):
        if os.path.exists(project + SUFFIX[kind]):
            session.client.open_document(project + SUFFIX[kind], kind)
    return session


def stop(project=None, discard=False):
    """Ends a KiCad without a window that `start` started."""
    session = connect(project)
    if not session.headless:
        raise Problem("this is the person's KiCad: they close it")
    unsaved = [d.name for d in session.documents() if d.modified()]
    if unsaved and not discard:
        raise Problem(f'unsaved edits in {" and ".join(unsaved)}: `kc save`, or `kc stop --discard`')
    # The API has no request to end it (docs/api-wishlist.md)
    for pid in filter(str.isdigit, os.listdir('/proc')):
        with contextlib.suppress(OSError), open(f'/proc/{pid}/cmdline', 'rb') as f:
            if session.socket.encode() in f.read().split(b'\0'):
                os.kill(int(pid), 15)
    while os.path.exists(session.socket):
        time.sleep(0.05)


class Session:
    """One project in one KiCad. `sch` and `pcb` are its documents; `headless`: no window, nothing to select or zoom."""

    def __init__(self, project, socket, client):
        self.project, self.socket, self.client = project, socket, client
        self.headless = os.path.basename(socket).startswith('agent-')
        self._documents = {}

    def open(self):
        """Both editors, where the project has the file."""
        self.documents()
        return self

    def flush(self, asked=False):
        """Brings the files on disk up to the open documents. Returns [(document name, whether there was anything to write)]."""
        return [(d.name, d.save(asked)) for d in self.documents()]

    def documents(self):
        return [self._document(kind) for kind in (SCH, PCB) if os.path.exists(self.project + SUFFIX[kind])]

    def _document(self, kind):
        if kind not in self._documents:
            from .board import Board
            from .schematic import Schematic
            if not os.path.exists(self.project + SUFFIX[kind]):
                raise Problem(f'the project has no {SUFFIX[kind]} file')
            try:
                self.client.get_open_documents(kind)
            except ApiError:
                print(f'(opening the {"board" if kind == PCB else "schematic"} editor)', file=sys.stderr)
                self.client.open_editor(EDITOR[kind])
            self._documents[kind] = (Schematic(self, self.client.get_schematic()) if kind == SCH else
                                     Board(self, self.client.get_board()))
        return self._documents[kind]

    def libraries(self, kind='symbol'):
        """The nicknames of the 'symbol' or 'footprint' libraries."""
        kind = LibraryType.LT_SYMBOL if kind == 'symbol' else LibraryType.LT_FOOTPRINT
        if not self.client.get_library_table(kind, LibraryTableScope.LTS_GLOBAL).rows:
            raise Problem("no library tables configured in this KiCad, only the project's own libraries. " + (
                '`kc stop` and `kc start` set up the stock ones' if self.headless else
                "The person sets them up in KiCad's Preferences > Manage Symbol Libraries (and Footprint Libraries)"))
        return sorted(r.nickname for r in self.client.get_library_table(kind).rows if not r.disabled)

    def library_item(self, name, kind='symbol'):
        """kicad-python's object for `Device:R`."""
        try:
            return (self.client.get_library_symbol if kind == 'symbol' else self.client.get_library_footprint)(name)
        except (ApiError, ValueError):
            nickname, _, entry = name.partition(':')
            if nickname not in self.libraries(kind):
                raise Problem(f'no {kind} library {nickname!r}: write LIBRARY:NAME; `kc lib {entry or nickname}` finds it') from None
            raise Problem(f'no {kind} {name!r}: `kc lib {entry}` finds the like') from None

    @property
    def sch(self):
        return self._document(SCH)

    @property
    def pcb(self):
        return self._document(PCB)


class Document:
    """What the schematic and the board share. `api` is kicad-python's object, for what is not wrapped here."""

    def __init__(self, session, api):
        self.session, self.api = session, api
        self._writes = None
        self._read = {}  # id: the item as KiCad last gave it to us

    def seen(self, items):
        """Remembers items as read, so that an edit can tell whether the person changed them since."""
        for i in items:
            copy = type(i.proto)()
            copy.CopyFrom(i.proto)
            self._read[i.id.value] = copy
        return items

    def modified(self):
        # Nothing here edits a read-only document; some KiCads call one modified as soon as it is open
        return self.api.is_document_modified() and not (self.session.headless and self.read_only())

    @property
    def kind(self):
        return PCB if self.name == 'board' else SCH

    def read_only(self):
        return bool(self._older())

    def _older(self):
        if not self._writes:  # the format this KiCad writes
            self._writes = int(VERSION.search(self.api.get_as_string()[:500])[1])
        return older_files(self.session.project, self.kind, self._writes)

    def writable(self):
        if self.read_only():
            raise Problem(f"the {self.name} is read-only: its file is in an older format, which saving from this KiCad would convert for "
                          'good: the KiCad it is from could not open it any more. Ask the person. If they say yes: `kc start --convert`, which '
                          'saves it as it is open, unsaved edits included')

    def convert(self):
        self.api.save()
        if left := self._older():
            raise Problem('not converted: ' + ', '.join(map(os.path.basename, left)))

    def for_jobs(self):
        """`api`, ready for KiCad's jobs: plots, netlist, fabrication files. With a window they see the document as it is. Without
        one they read the file, and only once until the document is closed (docs/api-wishlist.md): so save and reopen it.
        To be `self.api` and nothing else once jobs take the open document: only `save` should write the file."""
        if self.session.headless and not self.read_only():
            if self.save():
                print(f'(the {self.name} was saved for this: without a window KiCad plots and exports from the file)', file=sys.stderr)
            self.session.client.close_document(self.api.document)
            self.session.client.open_document(self.session.project + SUFFIX[self.kind], self.kind)
            self.api = self.session.client.get_board() if self.kind == PCB else self.session.client.get_schematic()
        return self.api

    def save(self, asked=False):
        """Writes the document to disk; False if there was nothing to write."""
        if not self.modified():
            return False
        self.writable()
        may_save(self, asked)
        self.api.save()
        return True


class Edit:
    """A block of edits: one undo step, or nothing. Changes are collected and sent when the block ends, so KiCad is
    never left with a commit open, whatever happens in the block. Subclassed by the schematic's and the board's."""

    def __init__(self, document, message):
        document.writable()
        self.document, self.message = document, message
        self.created, self.updated, self.removed = [], {}, {}  # [(scope, item)], id: (scope, item), id: (scope, item)
        self.changes = []  # what happened, in words, after the block
        self._open = False

    def __enter__(self):
        self._open = True
        return self

    def _check(self):
        if not self._open:
            raise Problem('an edit is a block: `with sch.edit(\'...\') as e:` (or pcb.edit), its calls inside. Nothing was done')

    def create(self, item, scope=None):
        self._check()
        self.created.append((scope or self.document.api, item))
        return item

    def update(self, item, scope=None):
        """An item read from KiCad and changed. Again for the same item is fine: it is sent once, as it is at the end."""
        self._check()
        if not any(item is i for _, i in self.created):
            self.updated[item.id.value] = (scope or self.document.api, item)
        return item

    def delete(self, item, scope=None):
        self._check()
        if any(item is i for _, i in self.created):
            self.created = [(s, i) for s, i in self.created if i is not item]
            return
        self.updated.pop(item.id.value, None)
        self.removed[item.id.value] = (scope or self.document.api, item)

    def empty(self):
        return not (self.created or self.updated or self.removed)

    def finish(self):
        """Last additions before sending."""

    def report(self):
        """Fills `changes` after sending."""

    def __exit__(self, kind, value, traceback):
        if kind:
            self._open = False
            return False
        self.finish()
        self._open = False
        if self.empty():
            return False
        api, read = self.document.api, self.document._read
        touched = {**self.updated, **self.removed}
        now = {}
        for scope in {id(s): s for s, _ in touched.values()}.values():
            mine = [i.id for s, i in touched.values() if s is scope]
            now.update({i.id.value: i.proto for i in scope.get_items_by_id(mine)})
        for key, (_, item) in touched.items():
            if key not in now or key in read and now[key] != read[key]:
                raise Problem(f'{describe(item)} was changed in the editor since it was read: nothing done, read again')
        commit = self._begin(api)
        try:
            for call, todo in (('remove_items', self.removed.values()), ('update_items', self.updated.values()),
                               ('create_items', self.created)):
                for scope in {id(s): s for s, _ in todo}.values():
                    getattr(scope, call)([i for s, i in todo if s is scope])
            self.within()
            api.push_commit(commit, self.message)
        except BaseException:
            for _ in range(60):  # left open it would block the person's saving
                try:
                    api.drop_commit(commit)
                    break
                except Busy:
                    pass
            raise
        for key in touched:
            read.pop(key, None)
        self.report()
        print(f'{self.document.name}: {self.message}' + ''.join(f'\n  {c}' for c in self.changes))
        return False

    def within(self):
        """Requests that must run inside the commit, after the rest."""

    @staticmethod
    def _begin(api):
        for _ in range(100):
            try:
                return api.begin_commit()
            except ApiError as e:
                if 'already has a commit' not in str(e):
                    raise
            time.sleep(0.1)
        # Ours last a second at most. This one was left by a process that died in the middle; dropping needs no id.
        drop = editor_commands_pb2.EndCommit(action=editor_commands_pb2.CommitAction.CMA_DROP)
        drop.header.document.CopyFrom(api.document)
        api.client.send(drop, editor_commands_pb2.EndCommitResponse)
        return api.begin_commit()


def describe(item):
    reference = getattr(item, 'reference_field', None)
    text = getattr(reference, 'text', None)
    if getattr(text, 'value', None):
        return text.value
    kind = type(item).__name__.replace('Schematic', '').replace('Line', 'wire').lower()
    ends = [p for p in (getattr(item, 'start', None), getattr(item, 'end', None)) if p] or [getattr(item, 'position', None)]
    return ' '.join([kind, ' - '.join(f'{p.x / 1e6:g},{p.y / 1e6:g}' for p in ends if p)])


def state(project=None):
    """The lines of `kc status`."""
    lines = []
    here = running()
    for path, client, projects in here:
        kind = 'no window' if os.path.basename(path).startswith('agent-') else 'window'
        for p, kinds in projects.items():
            session = Session(p, path, client)
            parts = []
            for k in (SCH, PCB):
                if k in kinds:
                    d = session._document(k)
                    parts.append(d.name + (', unsaved edits' if d.modified() else '') + (', read-only: older format' if d.read_only() else ''))
            lines.append(f'{p}  ({kind}; {"; ".join(parts)})')
        if not projects:
            lines.append(f'a KiCad with no editor open ({kind})')
    if project and os.path.realpath(project) not in {p for _, _, ps in here for p in ps}:
        lines.append(f'{project}  (not open{"; locked: " + ", ".join(map(os.path.basename, locks(project))) if locks(project) else ""})')
    return lines or ['no KiCad with its API on']

