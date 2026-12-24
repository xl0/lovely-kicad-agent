"""Finding a KiCad that has the project, and changing its documents safely.

Every connection to KiCad is made here. The rules this file enforces:
- an open project is edited through the KiCad that has it, never through its files (`connect`, `start`);
- edits are collected first and sent in one go, one undo step, dropped whole if any fails (`Edit`);
- what the person changed since we read it is not overwritten (`Edit`);
- only `save` writes a project's files, the person's only when they said so (`may_save`);
- every change of ours is an undo step that `undo` takes back, unless something else changed since (`Steps`).
"""
import copy
import glob
import hashlib
import json
import os
import re
import shutil
import socket as socket_module
import struct
import subprocess
import sys
import tempfile
import time

from kipy import KiCad
from kipy.common_types import Commit
from kipy.errors import ApiError, ConnectionError
from kipy.proto.common import ApiStatusCode
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.common.types.base_types_pb2 import KIID, DocumentType, FrameType
from kipy.proto.common.types.library_types_pb2 import LibraryTableScope, LibraryType

PREFIX = os.environ['KICAD_AGENT_PREFIX']  # set by scripts/kc; the bindings in use are those of this install
if not (hasattr(editor_commands_pb2, 'RenderArea') and 'on_opening' in editor_commands_pb2.UnsavedChange.DESCRIPTOR.fields_by_name):
    sys.exit(f'kc: the KiCad at {PREFIX} is older than this skill: it needs one built from the branch `next`')
STOCK = os.environ.get('KICAD_LIBRARY_DATA') or '/usr/share/kicad-nightly'  # KiCad's own libraries, as in build/build.sh
SOCKETS = f'{tempfile.gettempdir()}/kicad'
CLIENT = 'kicad-agent'  # one name for all our clients: KiCad lets a name hold one commit at a time, so they queue up
PCB, SCH = DocumentType.DOCTYPE_PCB, DocumentType.DOCTYPE_SCHEMATIC
EDITOR = {PCB: FrameType.FT_PCB_EDITOR, SCH: FrameType.FT_SCHEMATIC_EDITOR}
SUFFIX = {PCB: '.kicad_pcb', SCH: '.kicad_sch'}
DEFAULT = '< Default >'  # KiCad's name for the default design variant. Always give jobs a name: without one some take this, some what is shown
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
                if e.code == ApiStatusCode.AS_UNHANDLED:
                    raise ApiError(f'KiCad has nobody to answer {type(command).__name__}: that editor is closed, or it is another KiCad '
                                   'than this skill is for (references/setup.md)', code=e.code) from None
                if e.code != ApiStatusCode.AS_BUSY:
                    raise
                if time.time() > end:
                    raise Busy('KiCad is busy: a check is running, a dialog is open, or the person or another agent is in the middle of '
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
    """[(socket, client, {project: {SCH and PCB, if open}})] of every KiCad that answers."""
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
        for kind in (DocumentType.DOCTYPE_PROJECT, SCH, PCB):
            try:
                documents = client.get_open_documents(kind)
            except ApiError:  # no such editor open
                continue
            for d in documents:
                projects.setdefault(os.path.realpath(f'{d.project.path}/{d.project.name}'), set()).update({kind} & {SCH, PCB})
        found.append((path, client, projects))
    return found


def install_of(path):
    """The install directory of the KiCad that listens at a socket, if it has bindings; else None."""
    with socket_module.socket(socket_module.AF_UNIX) as s:
        s.connect(path)
        pid, _, _ = struct.unpack('3i', s.getsockopt(socket_module.SOL_SOCKET, socket_module.SO_PEERCRED, 12))
    try:
        program = os.readlink(f'/proc/{pid}/exe').removesuffix(' (deleted)')  # built anew since it was started
    except OSError:  # out of sight of an agent in a container
        return None
    prefix = os.path.dirname(os.path.dirname(program))
    return prefix if os.path.isdir(f'{prefix}/python/kipy') else None


# The rules about files, all of them here.
# 1. The open document is the one source of truth. An open project is edited through KiCad's API and never through its
#    files, by nobody: nothing in this package writes them, and `refusal` keeps a second KiCad off them.
# 2. What reads files (git, kicad-cli) sees the document only after `Document.save`, and nothing else saves.
# 3. A document in an older format than this KiCad writes is read-only: saving would convert it, and the KiCad it is from could
#    not open it any more. Only the person decides that (`start` with convert). `Document.read_only` is to be KiCad's own answer once it has one.
# 4. Until KiCad saves by itself, saving in the person's KiCad is theirs to decide (`may_save`). To go when it does.

def may_save(document, asked):
    if not document.session.headless and not asked:
        raise Problem(f"nothing more saved: the {document.name} is open in the person's KiCad, and saving is for them to say. Unsaved there: "
                      f'{document.unsaved()}. Once they agreed: `kc save --asked`')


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
            'and two on the same files overwrite each other. Ask the person to turn on Preferences > Plugins > KiCad API. '
            'If no KiCad runs (it crashed), they can delete the lock files.')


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
    except Busy:
        raise
    except Problem:
        pass
    if locks(project):
        raise Problem(refusal(project))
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
    session.client.quit_server(force=discard)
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

    @property
    def steps(self):
        return Steps(self)

    def documents(self):
        """The project's schematic and board, their editors opened if they are closed."""
        return [self._document(kind) for kind in (SCH, PCB) if os.path.exists(self.project + SUFFIX[kind])]

    def opened(self):
        """Those of them that are open."""
        found = []
        for kind in (SCH, PCB):
            try:
                self.client.get_open_documents(kind)
            except ApiError:
                continue
            found.append(self._document(kind))
        return found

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
        self._read = {}  # id: {use: the item as KiCad last gave it to us}. A part on a sheet used twice has one id, and two uses

    def seen(self, items):
        """Remembers items as read, so that an edit can tell whether the person changed them since."""
        for i in items:
            self._read.setdefault(i.id.value, {})[self._use(i.proto)] = copy.deepcopy(i.proto)
        return items

    @staticmethod
    def _use(proto):
        return proto.path.SerializeToString() if 'path' in proto.DESCRIPTOR.fields_by_name else b''

    def changed_since(self, proto):
        """Whether an item, as it is now, is another than when it was last read."""
        before = self._read.get(proto.id.value, {}).get(self._use(proto))
        return before is not None and before != proto

    def modified(self):
        return self.api.is_document_modified()

    def variant(self):
        """The design variant that is shown, or DEFAULT. What the API reads and writes as a part's own is the default one's, whatever is shown."""
        return self.api.get_current_variant() or DEFAULT

    def showing(self):
        """', showing design variant ...', or '' with the default one."""
        return '' if self.variant() == DEFAULT else f', showing design variant {self.variant()!r}'

    def unsaved(self):
        """What is unsaved and whose, in words; '' if nothing is. Without a window it is ours."""
        u = self.api.get_unsaved_changes()
        told = []
        for who, kind, more in (('through the API', (True, False), u.other_api_changes), ('by the person', (False, False), u.other_user_changes),
                                ('by KiCad itself on opening the file', (False, True), u.other_opening_changes)):
            changes = [c for c in u.changes if (c.by_api, c.on_opening) == kind]
            if changes:
                names = [('undone: ' if c.undone else '') + repr(c.message) for c in changes if c.message]
                told.append(f'{len(changes)} {who} (' + ', '.join(names[:5] + ['...'] * (len(names) > 5)) + ')')
            if more:
                told.append(f'{"more " if changes else ""}changes {who}')
        return ', '.join(told)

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

    def save(self, asked=False):
        """Writes the document to disk; False if there was nothing to write."""
        if not self.modified():
            return False
        self.writable()
        may_save(self, asked)
        self.api.save()
        return True


class Steps:
    """The undo steps we made in a project, for `undo`: in a file, since each `kc` is a process of its own. What one process
    did belongs together (a net renamed in the schematic, and the board brought along)."""

    def __init__(self, session):
        self.session = session
        session.client.ping()  # brings the token, which is another when KiCad was started anew and has forgotten its undo steps
        key = f'{session.project} {session.client._client._kicad_token}'
        self.path = f'{SOCKETS}/steps-{hashlib.sha1(key.encode()).hexdigest()[:10]}.json'
        self.done, self.undone = [], []  # groups, the last one last: [process, [[kind of document, commit id, message], ...]]
        if os.path.exists(self.path):
            with open(self.path) as f:
                self.done, self.undone = json.load(f)

    def _write(self):
        with open(f'{self.path}.{os.getpid()}', 'w') as f:
            json.dump([self.done[-100:], self.undone], f)
        os.replace(f.name, self.path)

    def add(self, document, commit, message):
        if document.session.headless:  # has no undo
            return
        if not self.done or self.done[-1][0] != os.getpid():
            self.done.append([os.getpid(), []])
        self.done[-1][1].append([document.kind, commit, message])
        self.undone = []
        self._write()

    def undo(self, redo=False):
        """Takes back the last group, or with `redo` makes the last one taken back again: all of it or, if something else has changed
        in one of the documents since, nothing. Returns what was done, in words."""
        word, source, target = ('redo', self.undone, self.done) if redo else ('undo', self.done, self.undone)
        if self.session.headless:
            raise Problem('a KiCad without a window has no undo: make the reverse edit, for placed parts `e.remove([...], stubs=True)`. `kc stop --discard` drops everything since the last save')
        documents, ours = {d.kind: d for d in self.session.opened()}, {commit for _, group in source for _, commit, _ in group}
        while source:
            process, group = source[-1]
            if any(kind not in documents for kind, *_ in group):
                raise Problem('the editor of that change was closed since, and its undo steps are gone with it: make the reverse edit')
            calls = []
            for kind, commit, message in group if redo else reversed(group):
                api = documents[kind].api
                there, back = (api.redo_commit, api.undo_commit) if redo else (api.undo_commit, api.redo_commit)
                try:
                    there(Commit(KIID(value=commit)))
                except (ApiError, Busy) as e:
                    following = re.search(r'through the API \((\S+)\)', str(e))
                    if following and following[1] in ours or not redo and 'nothing to undo' in str(e):
                        continue  # the person did this one already
                    for again, c, _ in reversed(calls):
                        again(c)
                    raise Problem(f'nothing {word}ne: {message!r} in the {documents[kind].name}: {e}. If the change after it is the '
                                  "person's, ask them; or make the reverse edit") from None
                calls.append((back, Commit(KIID(value=commit)), f'{word}ne: {message} ({documents[kind].name})'))
            target.append(source.pop())
            self._write()
            if calls:
                return [told for *_, told in calls]
        raise Problem(f'nothing to {word} that was done with `kc`')


class Edit:
    """A block of edits: one undo step, or nothing. Changes are collected and sent when the block ends, so KiCad is
    never left with a commit open, whatever happens in the block. Subclassed by the schematic's and the board's."""

    def __init__(self, document, message):
        document.writable()
        self.document, self.message = document, message
        self.created, self.updated, self.removed = [], {}, {}  # [(scope, item)], id: (scope, item), id: (scope, item)
        self.before = []  # [(created, updated, removed, request)]: earlier ones of these, and what to ask KiCad after them (`then`)
        self.asked = {}  # id: (scope, item) that those requests change
        self.made = {}  # id: the created item as KiCad has it, for those requests: a symbol's pins get other ids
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

    def then(self, request, items, scope):
        """A change to `items` that KiCad works out itself: `request()` is called when all collected so far is sent, as it is now, and
        before what follows."""
        self._check()
        self.before.append(([(s, copy.deepcopy(i)) for s, i in self.created], {k: (s, copy.deepcopy(i)) for k, (s, i) in self.updated.items()},
                            self.removed, request))
        self.asked.update({i.id.value: (scope, i) for i in items})
        self.created, self.updated, self.removed = [], {}, {}

    def empty(self):
        return not (self.created or self.updated or self.removed or self.before)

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
        api = self.document.api
        rounds = [*self.before, (self.created, self.updated, self.removed, self.within)]
        ours = {i.id.value for created, *_ in rounds for _, i in created}
        touched = {**self.asked, **{k: v for _, updated, removed, _ in rounds for k, v in {**updated, **removed}.items()}}
        touched = {k: v for k, v in touched.items() if k not in ours}
        now = {}
        commit = self._begin(api)  # may wait for another agent, who may change the same
        try:
            for scope in {id(s): s for s, _ in touched.values()}.values():
                mine = [i.id for s, i in touched.values() if s is scope]
                now.update({i.id.value: i.proto for i in scope.get_items_by_id(mine)})
            for key, (_, item) in touched.items():
                if key not in now or self.document.changed_since(now[key]):
                    raise Problem(f'{describe(item)} was changed in the editor since it was read: nothing done, read again')
            for created, updated, removed, request in rounds:
                for call, todo in ('remove_items', removed.values()), ('update_items', updated.values()), ('create_items', created):
                    for scope in {id(s): s for s, _ in todo}.values():
                        answer = getattr(scope, call)([i for s, i in todo if s is scope])
                        if todo is created:
                            self.made.update({i.id.value: i for i in answer})
                request()
            api.push_commit(commit, self.message, refill_zones=self.document.kind == PCB)
        except ConnectionError as e:  # that drops the commit, unless it was through already
            raise Problem(f'{e}. Whether the edit was made is not known: look (`kc status`) before anything else') from None
        except BaseException as e:
            for _ in range(60):  # left open it would block the person's saving
                try:
                    api.drop_commit(commit)
                    break
                except Busy:
                    pass
                except ApiError:  # KiCad ended it before, for the person's sake: `e` says why, and whether anything of it stayed
                    raise Problem(f'{e}. Read again before you repeat the edit') from None
            raise
        self.document.session.steps.add(self.document, commit.id.value, self.message)
        for key in touched:
            self.document._read.pop(key, None)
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
        raise Busy('another agent is in the middle of an edit of this document. Nothing was changed; try later')


def describe(item):
    reference = getattr(item, 'reference_field', None)
    text = getattr(reference, 'text', None)
    if getattr(text, 'value', None):
        return text.value
    kind = type(item).__name__.replace('Schematic', '').replace('Line', 'wire').lower()
    ends = [p for p in (getattr(item, 'start', None), getattr(item, 'end', None)) if p] or [getattr(item, 'position', None)]
    return ' '.join([kind, ' - '.join(f'{p.x / 1e6:g},{p.y / 1e6:g}' for p in ends if p)])


def state(project=None):
    """The lines of `kc status`: whose changes are unsaved and what the person sees."""
    lines = []
    here = running()
    for path, client, projects in here:
        for p, kinds in projects.items():
            session = Session(p, path, client)
            lines.append(f'{p}  ({"a KiCad without a window" if session.headless else "open in KiCad"})')
            for k in (SCH, PCB):
                if k in kinds:
                    d = session._document(k)
                    try:
                        unsaved = d.unsaved()
                    except ApiError as e:  # an older KiCad beside the others
                        lines.append(f'  {d.name}: {e}')
                        continue
                    lines.append(f'  {d.name}{d.showing()}: {"unsaved: " + unsaved if unsaved else "saved"}' + ('; read-only: older format' if d.read_only() else ''))
                    if not session.headless:
                        lines.append('    the person sees: ' + '; '.join(d.api.get_view().text.splitlines()))
                elif os.path.exists(p + SUFFIX[k]):
                    lines.append(f'  {"board" if k == PCB else "schematic"}: its editor is closed')
        if not projects:
            lines.append('a KiCad with no project open')
    if project and os.path.realpath(project) not in {p for _, _, ps in here for p in ps}:
        lines.append(f'{project}  (not open{"; locked: " + ", ".join(map(os.path.basename, locks(project))) if locks(project) else ""})')
    return lines or ['no KiCad with its API on']

