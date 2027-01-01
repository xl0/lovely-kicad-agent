"""Finding a KiCad that has the project, and changing its documents safely.

Every connection to KiCad is made here. The rules this file enforces:
- an open project is edited through the KiCad that has it, never through its files (`connect`, `start`);
- edits are collected first and sent as one request, one undo step, all or none (`Edit`);
- what the person changed since we read it is not overwritten (`Edit`), and each command first tells what they changed (`meanwhile`);
- only `save` writes a project's files, the person's only when they said so (`may_save`);
- every change of ours is an undo step that `undo` takes back, unless something else changed since (`Steps`).
"""
import contextlib
import fcntl
import functools
import getpass
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import socket as socket_module
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from google.protobuf.empty_pb2 import Empty
from kipy import KiCad
from kipy.board_types import BoardLayer
from kipy.common_types import Commit
from kipy.errors import ApiError, ConnectionError
from kipy.proto.common import ApiStatusCode
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.common.types.base_types_pb2 import KIID, DocumentType, FrameType
from kipy.proto.common.types.library_types_pb2 import LibraryTableScope, LibraryType

from . import calllog
from .children import State, clients, how, needed, tidied, unbroken

PREFIX = os.environ['KICAD_AGENT_PREFIX']  # set by scripts/kc; the bindings in use are those of this install
if not hasattr(editor_commands_pb2, 'GetChangesSince'):
    sys.exit(f'kc: the KiCad at {PREFIX} is older than this skill: it needs one built from the branch that README.md names')
STOCK = os.environ.get('KICAD_LIBRARY_DATA') or '/usr/share/kicad-nightly'  # KiCad's own libraries, as in build/build.sh
SOCKETS = f'{tempfile.gettempdir()}/kicad'
CLIENT = 'kicad-agent'  # how the names of our clients begin in KiCad; then comes that of the agent, see `me`
PCB, SCH = DocumentType.DOCTYPE_PCB, DocumentType.DOCTYPE_SCHEMATIC
EDITOR = {PCB: FrameType.FT_PCB_EDITOR, SCH: FrameType.FT_SCHEMATIC_EDITOR}
SUFFIX = {PCB: '.kicad_pcb', SCH: '.kicad_sch'}
DEFAULT = '< Default >'  # KiCad's name for the default design variant. Always give jobs a name: without one some take this, some what is shown


class Problem(Exception):
    """Something to tell the caller, not a bug: printed without a traceback."""


class Busy(Exception):
    """KiCad doesn't take a request now: an edit while the person has something begun or a dialog open, anything while it loads,
    fills zones or runs a check. Not a Problem: who asks for a part or net and is told of a Problem takes it for not there."""


PATIENCE = 10  # seconds; `kc --wait`
AGENT = None  # `kc --as NAME`, else $KC_AGENT


# Several agents work in one KiCad. Each has a name: that it was given, else one of its session. By it KiCad's list of changes says whose a
# step is, each hears of what the person and the others did since it looked itself, and `undo` keeps to its own steps.

def me():
    """The name of the agent that runs this command. Agents of one session that were given none have the same, `nameless`: '' if
    there is no session either."""
    session = os.environ.get('CLAUDE_CODE_SESSION_ID', '')
    return AGENT or (f'session {session[:4]}' if session else '')


def nameless(name):
    return not name or name.startswith('session ')


def named(name):
    """An agent, in words"""
    if name == me():
        return ('another command of this session' if name else 'another `kc` command without a name') if nameless(name) else 'you'
    return f'an agent without a name{name and f" ({name})"}' if nameless(name) else f'agent {name}'


@contextlib.contextmanager
def held(path):
    """What a JSON file of ours holds, for this command alone until the block ends, which writes it: commands of several agents run at once"""
    os.makedirs(SOCKETS, exist_ok=True)
    with open(f'{SOCKETS}/kc.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        content = {}
        if os.path.exists(path):
            with open(path) as f:
                content = json.load(f)
        yield content
        note(path, content)


def workers_file(project):
    return f'{SOCKETS}/agents-{hashlib.sha1(os.path.realpath(project).encode()).hexdigest()[:10]}.json'


def alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def at_work(project, command, done=False):
    """Notes that this command works in a project, and when it is done: {agent: {'running': {process: command}, 'last': [command, when],
    'mixed': when two of a nameless one last ran at once}}"""
    with held(workers_file(project)) as agents:
        agent = agents.setdefault(me(), {'running': {}, 'last': None, 'mixed': 0})
        agent['running'] = {pid: c for pid, c in agent['running'].items() if pid != str(os.getpid()) and alive(pid)}
        if done:
            agent['last'] = [command, time.time()]
        else:
            agent['running'][os.getpid()] = command


def edits_now(project):
    """An edit is made: if another command of the same name runs, and it is no given name, several agents may share it"""
    with held(workers_file(project)) as agents:
        agent = agents.get(me())
        if agent and nameless(me()) and any(pid != str(os.getpid()) and alive(pid) for pid in agent['running']):
            agent['mixed'] = time.time()


def mixed(project):
    """Whether what was done under this agent's name in the last hour may have been another's"""
    path = workers_file(project)
    if not nameless(me()) or not os.path.exists(path):
        return False
    with open(path) as f:
        return time.time() - json.load(f).get(me(), {}).get('mixed', 0) < 3600


DOING = {'route': 'planning routes', 'widen': 'planning wider tracks', 'exits': 'leading tracks out of their pads', 'teardrops': 'planning teardrops', 'place': 'planning places', 'py': 'a script', 'drc': 'checking the board', 'erc': 'checking the schematic',
         'sync': 'updating the board', 'export': 'writing files', 'look': 'a picture'}


def announce(session, command, applies=False):
    """Says in the person's KiCad what this command does, from 10 s on: "agent carrier: planning routes". Returns the function that ends it;
    if we are gone without a word, KiCad drops the line by itself."""
    stop = threading.Event()
    if session.headless:
        return stop.set
    words = f'{f"agent {AGENT}" if AGENT else "an agent"}: ' + ('laying it out' if applies else DOING.get(command, f'kc {command}'))

    def say():
        if stop.wait(10):
            return
        client = KiCad(socket_path=f'ipc://{session.socket}', client_name=f'{CLIENT} {me()} {os.getpid()}', timeout_ms=3000)  # a line for each command
        while not stop.is_set():
            with contextlib.suppress(ApiError, ConnectionError):
                client.set_activity(words)
            stop.wait(5)
        with contextlib.suppress(ApiError, ConnectionError):
            client.set_activity('')

    thread = threading.Thread(target=say, daemon=True)
    thread.start()

    def end():
        stop.set()
        thread.join(3)
    return end


def workers(project):
    """'working here: ...', the agents in a project now and in the last quarter of an hour; '' if there is only this one"""
    path = workers_file(project)
    if not os.path.exists(path):
        return ''
    with open(path) as f:
        agents = json.load(f)
    told = {}
    for name, agent in agents.items():
        now = [c for pid, c in agent['running'].items() if pid != str(os.getpid()) and alive(pid)]
        if now:
            told[name] = ', '.join(f'`kc {c}`' for c in now) + ' now'
        elif agent['last'] and time.time() - agent['last'][1] < 900:
            minutes = int((time.time() - agent['last'][1]) / 60)
            told[name] = f"`kc {agent['last'][0]}` " + (f'{minutes} min ago' if minutes else 'just now')
    if not told.keys() - {me()} and not (me() in told and mixed(project)):
        return ''
    return 'working here: ' + '; '.join(f'{"this session" if name == me() and nameless(name) else named(name)}: {what}' for name, what in told.items())


# A script that runs too long ends itself, but between two of its steps: an edit that KiCad has made is noted for `undo` first

class TooLong(BaseException):
    """As a KeyboardInterrupt it is not for `except Exception`"""


class Clock:
    waited = 0  # seconds, for the person


@contextlib.contextmanager
def limited(minutes, tell, give_up):
    """In here TooLong comes after so many minutes, not counting those that KiCad was waited for as the person was busy there; 0: never.
    `tell(minutes, frame)` is called every 5 minutes, so that somebody who looks at the output sees where a loop hangs. `give_up(frame)`:
    the script has caught it, `except:` in a loop say, three times, and is to end this process."""
    begun, told, raised = time.time(), 0, 0

    def look(_, frame):
        nonlocal told, raised
        passed = (time.time() - begun - Clock.waited) / 60
        if minutes and passed >= minutes and not State.whole:
            if raised == 3:
                give_up(frame)
            raised += 1
            signal.setitimer(signal.ITIMER_REAL, 1)
            raise TooLong
        if passed >= told + 5:
            told = passed // 5 * 5
            tell(told, frame)
        signal.setitimer(signal.ITIMER_REAL, max(0.1, min(60 * (told + 5 - passed), *[60 * (minutes - passed)] * bool(minutes))))

    before = signal.signal(signal.SIGALRM, look)
    signal.setitimer(signal.ITIMER_REAL, min(300, 60 * minutes or 300))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def client_at(path, patience=None, process=None, log=None, timeout=120):
    """The client for a socket. Its every request waits up to `patience` seconds for a busy KiCad, then raises Busy; none waits for a KiCad that is gone.
    process, log: of a KiCad that we started for ourselves"""
    patience = PATIENCE if patience is None else patience
    client = KiCad(socket_path=f'ipc://{path}', client_name=f'{CLIENT} {me()}'.strip(), timeout_ms=timeout * 1000)  # DRC, a netlist import, opening an
    send = client._client.send                                                          # editor hold up the answer
    wait = [patience]
    clients.add(client._client)
    client._client.hang_up = lambda: client._client._connected and client._client._conn.close()  # from another thread: a wait in here ends with an error

    def gone(command):
        """What to say if that KiCad is no more, else None"""
        if process:
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(1)  # its socket closes a moment before
            if process.poll() is None:
                return None
            with open(log) as f:
                last = f.read().strip()[-500:]
            return f'the KiCad that `kc` started for a copy has ended ({how(process)}){f", asked for {type(command).__name__}" if command else ""}: nothing came of this. ' + (f'The last of its log: {last}' if last else 'Its log is empty')
        if not listens(path):
            log_there = f'{path.removesuffix(".sock")}.log'
            return (f'that KiCad is gone, it was closed or crashed: no answer to {type(command).__name__}. What was not saved is lost, unless it asks for it at its next start. `kc status` tells what is there' +
                    (f'; its log: {log_there}' if os.path.exists(log_there) else ''))

    def missed():
        raise ConnectionError(gone(None))
    if process:
        needed[process] = missed

    def patient(command, response_type):
        with calllog.timed('kicad'):
            return answered(command, response_type)

    def answered(command, response_type):
        end = time.time() + wait[0]
        while True:
            try:
                if client._client._connected and not client._client._conn.pipes:  # closed by KiCad: nng would wait for one to come back
                    client._client.close()
                return send(command, response_type)
            except ConnectionError as e:
                if why := None if State.ending else gone(command):
                    raise ConnectionError(why) from None
                raise
            except ApiError as e:
                if e.code == ApiStatusCode.AS_UNHANDLED:
                    raise ApiError(f'KiCad has nobody to answer {type(command).__name__}: that editor is closed, or it is another KiCad '
                                   'than this skill is for (references/setup.md)', code=e.code) from None
                if e.code != ApiStatusCode.AS_BUSY:
                    raise
                if time.time() >= end:
                    wait[0], doing = 0, ''
                    try:
                        if 'cannot respond' in str(e):  # it knows no more itself
                            doing = in_the_middle_of(client)
                    finally:
                        wait[0] = patience
                    why = str(e).removeprefix('KiCad returned error: ')
                    raise Busy(f'{"" if why.startswith("KiCad is busy") else "KiCad is busy: "}{why}{doing}. ' + (f'Waited {patience} s, nothing was changed: ask the person, try later, or '
                               'wait longer with `kc --wait SECONDS ...`' if patience else 'Nothing was changed')) from None
            time.sleep(0.2)
            Clock.waited += 0.2
    client._client.send = patient
    return client


def in_the_middle_of(client):
    """', "Route Single Track" is the tool in the board editor' and the like, if KiCad doesn't say itself what it waits for; else ''."""
    told = []
    for name, get in (('board', client.get_board), ('schematic', client.get_schematic)):
        try:
            tool = re.search(r'Active tool: (.*)', get().get_view().text)
        except (ApiError, Busy):
            continue
        if tool and tool[1] != 'Select item(s)':
            told.append(f'{tool[1]!r} is the tool in the {name} editor')
    return f' ({", ".join(told)})' if told else ''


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


def listens(path):
    """Whether a KiCad takes requests at a socket. The file alone does not say so: it is there a moment before, and after a crash.
    Not for what every command does: after a connection that says nothing KiCad takes the next one only 0.1 s later."""
    with socket_module.socket(socket_module.AF_UNIX) as s:
        return not s.connect_ex(path)


LOOK = 3  # seconds for a KiCad to say what it has open, unless it is the one that is asked for


def started_with(pid):
    """The project in the command line of a KiCad, else None. What it has open may be another by now"""
    try:
        with open(f'/proc/{pid}/cmdline') as f:
            return next((os.path.realpath(word)[:-len('.kicad_pro')] for word in f.read().split('\0') if word.endswith('.kicad_pro')), None)
    except OSError:
        return None


def running(patience=None, project=None, only=None):
    """[(socket, client, {project: {SCH and PCB, if open}})] of every KiCad that answers. `client.waits` says why one can't tell what it has open,
    as one that is at a dialog while it starts; else it is ''. Such a one is waited for only if it may be the one that has `project`, and not with a patience of 0. only: the sockets to look at"""
    found = []
    paths = glob.glob(f'{SOCKETS}/*.sock') if only is None else only
    if only is None and os.environ.get('KICAD_API_SOCKET'):
        paths = [os.environ['KICAD_API_SOCKET'].removeprefix('ipc://')]
    for path in sorted(paths):
        wanted = only is None and patience != 0 and (not project or path == socket_of(project) or bool(locks(project)))
        for seconds in (LOOK, 120)[:1 + wanted]:
            client = client_at(path, patience if wanted else 0, timeout=seconds)
            client.waits, projects = '', {}
            client.pid, answers = greeted(path, seconds)
            if not client.pid:  # left by a KiCad that is gone
                break
            try:
                if not answers:
                    raise ConnectionError(f'no answer within {seconds} s')
                for kind in (DocumentType.DOCTYPE_PROJECT, SCH, PCB):
                    try:
                        documents = client.get_open_documents(kind)
                    except ApiError as e:
                        if e.code == ApiStatusCode.AS_NOT_READY:
                            raise
                        continue  # no such editor open
                    for d in documents:
                        projects.setdefault(os.path.realpath(f'{d.project.path}/{d.project.name}'), set()).update({kind} & {SCH, PCB})
                break
            except (ApiError, Busy) as e:
                client.waits = str(e).removeprefix('KiCad returned error: ')
                break
            except ConnectionError as e:
                client.waits = str(e)
                if wanted and seconds == LOOK:
                    print(f'(waiting for KiCad, process {client.pid}: {e}. It may be the one that is asked for)', file=sys.stderr, flush=True)
        if not client.pid:
            continue
        client._client._timeout_ms = 120000
        if client._client._connected:
            client._client._conn.recv_timeout = client._client._conn.send_timeout = 120000
        found.append((path, client, projects))
    return found


def greeted(path, seconds):
    """(process, whether it answers) of the program at a socket, by the first words of nng's protocol, for which nng itself would wait forever: one that is stopped
    says none. (None, False) if there is nobody"""
    with socket_module.socket(socket_module.AF_UNIX) as s:
        s.settimeout(seconds)
        try:
            s.connect(path)
        except TimeoutError:
            return 'unknown', False
        except OSError:
            return None, False
        pid = struct.unpack('3i', s.getsockopt(socket_module.SOL_SOCKET, socket_module.SO_PEERCRED, 12))[0]
        try:
            s.sendall(b'\0SP\0\0\x30\0\0')  # version 0, one that asks
            return pid, s.recv(8)[:4] == b'\0SP\0'
        except OSError:
            return pid, False


def standing(here):
    """What those of `running` wait for that can't say what they have open, in words; '' if all can"""
    return ''.join(f'. KiCad, process {client.pid}{f", started with {started}" if (started := started_with(client.pid)) else ""}, does not say what it has open: {client.waits}'
                   for _, client, projects in here if client.waits and not projects)


def peer_pid(path):
    """The process that listens at a socket."""
    with socket_module.socket(socket_module.AF_UNIX) as s:
        s.connect(path)
        return struct.unpack('3i', s.getsockopt(socket_module.SOL_SOCKET, socket_module.SO_PEERCRED, 12))[0]


def is_there(client):
    """Whether the KiCad that a client is connected to still is"""
    return bool(client._client._conn.pipes)


def install_of(client):
    """The install directory of a KiCad that `running` found, if it has bindings; else None."""
    try:
        program = os.readlink(f'/proc/{client.pid}/exe').removesuffix(' (deleted)')  # built anew since it was started
    except OSError:  # out of sight of an agent in a container
        return None
    prefix = os.path.dirname(os.path.dirname(program))
    return prefix if os.path.isdir(f'{prefix}/python/kipy') else None


# The rules about files, all of them here.
# 1. The open document is the one source of truth. An open project is edited through KiCad's API and never through its
#    files, by nobody: nothing in this package writes them, and `refusal` keeps a second KiCad off them.
# 2. What reads files (git, kicad-cli) sees the document only after a save. The person's KiCad saves by itself a moment after each
#    edit, one without a window only by `Document.save`.
# 3. A document in an older format than this KiCad writes is read-only: saving would convert it, and the KiCad it is from could
#    not open it any more. Only the person decides that (`start` with convert).
# 4. A person who has turned that saving off wants to decide on it, and so does one who is asked about a conflict (`may_save`).

def may_save(document, asked):
    if not document.session.headless and not asked:
        raise Problem(f"nothing more saved: the {document.name} is open in the person's KiCad, which saves by itself a moment after an edit. If "
                      f'it does not, they have turned that off, and saving is for them to say. Unsaved there: {document.unsaved()}. '
                      'Once they agreed: `kc save --asked`')


def socket_of(project):
    """Where the KiCad without a window that `start` gives a project answers"""
    return f'{SOCKETS}/agent-{hashlib.sha1(project.encode()).hexdigest()[:10]}.sock'


def locks(project):
    d, name = os.path.split(project)
    return sorted(glob.glob(f'{glob.escape(d)}/~{glob.escape(name)}.*.lck'))


def connect(project=None):
    """The Session of the KiCad that has the project open. Never starts one."""
    project = find_project(project)
    here = running(project=project)
    if project is None:
        projects = {p for _, _, ps in here for p in ps}
        if not projects and standing(here):
            raise Busy('no project here; name one with -p' + standing(here))
        if len(projects) != 1:
            raise Problem('no project here; name one with -p. Open in KiCad: ' + (', '.join(sorted(projects)) or 'none') + standing(here))
        project = projects.pop()
    for path, client, projects in here:
        if os.path.realpath(project) in projects:
            return Session(project, path, client)
    if locks(project):
        for path, client, _ in here:
            other = started_with(client.pid)
            if client.waits and (path == socket_of(project) or not other or other == os.path.realpath(project) or not locks(other)):
                raise Busy(f'the KiCad that has {project} (process {client.pid}) waits: {client.waits}')
        raise Problem(refusal(project) + standing(here))
    raise Problem(f'{project}: not open in any KiCad. `kc start` opens it without a window')


def kicads_of_this_user():
    """The process ids of KiCad programs that this user runs on this machine (not those in other containers)."""
    found = []
    for d in glob.glob('/proc/[0-9]*'):
        try:
            program = os.path.basename(os.readlink(f'{d}/exe')).removesuffix(' (deleted)')
            if os.stat(d).st_uid == os.getuid() and (program in ('kicad', 'pcbnew', 'eeschema') or program == 'kicad-cli' and b'api-server' in open(f'{d}/cmdline', 'rb').read()):
                found.append(int(d.rpartition('/')[2]))
        except OSError:  # gone, or not ours to look at
            continue
    return found


def maybe_other_tmpdir():
    """What to add to 'locked' if a KiCad of this user runs: that this may only be one in another $TMPDIR (where the API socket is)."""
    pids = kicads_of_this_user()
    return (f' A KiCad of this user is running here (process {pids[0]}): it may be that one, with another TMPDIR than this ({tempfile.gettempdir()}), '
            f'where its API socket would be, or its API is off.') if pids else ''


def refusal(project):
    return (f'{project} is locked ({", ".join(map(os.path.basename, locks(project)))}): a KiCad this cannot reach has it, '
            'and two on the same files overwrite each other.' + maybe_other_tmpdir() + ' Ask the person to turn on Preferences > Plugins > KiCad API '
            '(and where their KiCad runs, which TMPDIR it has: references/setup.md). If no KiCad runs (it crashed), `kc start` removes the lock files itself when that is certain, else they can delete them.')


LOCAL_FILESYSTEMS = {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'tmpfs', 'overlay', 'zfs', 'f2fs', 'vfat', 'exfat', 'ntfs3', 'jfs', 'reiserfs'}


def filesystem(path):
    """The type of the file system that has `path` ('nfs4', 'ext4', ...)."""
    best = ('', '?')
    with open('/proc/self/mountinfo') as f:
        for line in f:
            fields = line.split()
            at, kind = fields[4].replace('\\040', ' '), fields[fields.index('-') + 1]
            if (path == at or path.startswith(at.rstrip('/') + '/')) and len(at) >= len(best[0]):
                best = at, kind
    return best[1]


def hidden():
    """Why processes may run that are not seen from here, or None."""
    try:
        init = open('/proc/1/comm').read().strip()
    except OSError:
        return 'the processes are not visible (/proc/1)'
    if init not in ('systemd', 'init') or os.path.exists('/.dockerenv') or os.path.exists('/run/.containerenv'):
        return f'this seems to run in a container or sandbox (process 1 is {init!r}), where not all processes are visible'


def system_lock_held(file):
    """Whether another process has the system lock on a file that KiCad takes (LOCKFILE); asked as KiCad does it."""
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    fcntl.flock(file, fcntl.LOCK_UN)
    return False


def unclear(project, files):
    """Why it is not certain that no KiCad owns the lock files of `project`, or None if it is. Certain is: the lock is of this user on this host,
    on a local disk, and its KiCad holds no system lock on it any more. Those that write a token hold one as long as they live. Of an older
    one: all processes can be seen, and none of this user's KiCads can be the owner: each either started after the lock was written, or
    answers on a socket here and has not this project open."""
    me = f'{getpass.getuser()}@{socket_module.gethostname()}'
    older = []
    for f in files:
        try:
            with open(f) as lock:
                owner = json.load(lock)
                held = system_lock_held(lock)
            who = f'{owner["username"]}@{owner["hostname"]}'
        except (OSError, ValueError, KeyError):
            return f'{os.path.basename(f)} cannot be read as a lock'
        if who != me:
            return f'{os.path.basename(f)} is of {who}, this is {me}'
        if held:
            return f'a running KiCad holds {os.path.basename(f)}'
        if 'token' not in owner:
            older.append(f)
    if (kind := filesystem(os.path.realpath(os.path.dirname(project)))) not in LOCAL_FILESYSTEMS:
        return f'the project is on a {kind} file system, perhaps a network drive: another computer may have it'
    if not older:
        return None
    if why := hidden():
        return why
    written = max(os.stat(f).st_mtime for f in older)
    ticks, boot = os.sysconf('SC_CLK_TCK'), next(float(l.split()[1]) for l in open('/proc/stat') if l.startswith('btime'))
    owners = {}  # process: where it answers
    for path in glob.glob(f'{SOCKETS}/*.sock'):
        if listens(path):
            owners[peer_pid(path)] = path
    open_here = {path: projects for path, _, projects in running(0)}
    for pid in kicads_of_this_user():
        try:
            with open(f'/proc/{pid}/stat') as f:
                started = boot + int(f.read().rpartition(')')[2].split()[19]) / ticks
            name = os.path.basename(os.readlink(f'/proc/{pid}/exe')).removesuffix(' (deleted)')
        except OSError:
            continue  # gone since
        if started > written + 60:  # the clock may have been set meanwhile
            continue
        if pid not in owners:
            return f'process {pid} ({name}) started before the lock was written or within a minute, and does not answer at a socket in {SOCKETS}'
        if os.path.realpath(project) in open_here.get(owners[pid], {}):
            return f'process {pid} ({name}) has the project open'
    return None


def clear_locks(project):
    """Removes the lock files of `project` that a KiCad left when it ended badly, if it is certain that none is running that owns them (see
    `unclear`). Returns the line that tells so; else raises the refusal, with what is not certain."""
    files = locks(project)
    if not files:
        return None
    if why := unclear(project, files):
        raise Problem(f'{refusal(project)} Not cleared by itself: {why}.')
    for f in files:
        os.remove(f)
    return f'removed {", ".join(map(os.path.basename, files))}: left by a KiCad that is gone'


def version():
    """'11.0', as in the path of the settings"""
    with tempfile.TemporaryDirectory() as d:  # a KiCad that never ran would make its directory in the person's settings
        told = subprocess.run([f'{PREFIX}/bin/kicad-cli', 'version'], capture_output=True, text=True, check=True,
                              env=dict(os.environ, KICAD_CONFIG_HOME=d, XDG_DATA_HOME=d)).stdout
    return '.'.join(told.split('.')[:2])


def configuration():
    """The environment for a KiCad without a window. One that finds no library tables in the person's settings gets settings of its
    own with the stock libraries; the person's stay as they are, for KiCad to ask them about."""
    here = version()
    home = os.environ.get('KICAD_CONFIG_HOME') or os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'), 'kicad')
    if os.path.exists(f'{home}/{here}/sym-lib-table'):
        return dict(os.environ)
    own = f'{SOCKETS}/agent-settings'
    os.makedirs(f'{own}/{here}', exist_ok=True)
    for table in ('sym-lib-table', 'fp-lib-table'):
        if not os.path.exists(f'{STOCK}/template/{table}'):
            raise Problem(f'no library tables in {home}/{here}, and no stock ones in {STOCK}/template: '
                          'set KICAD_LIBRARY_DATA to where KiCad\'s libraries are')
        shutil.copyfile(f'{STOCK}/template/{table}', f'{own}/{here}/{table}')
    print(f'(no library tables in {home}/{here}: this KiCad gets the stock ones, in {own})', file=sys.stderr)
    return dict(os.environ, KICAD_CONFIG_HOME=own)


def create(path):
    """A new project DIRECTORY/NAME, with an empty schematic and an empty board, in a KiCad without a window of its own"""
    project = os.path.abspath(path.removesuffix('.kicad_pro'))
    if os.path.isdir(project) or path.endswith(os.sep):
        raise Problem(f'{path} is a directory: give the name of the project too, as {os.path.join(path, os.path.basename(project))}')
    if there := [project + suffix for suffix in ('.kicad_pro', *SUFFIX.values()) if os.path.exists(project + suffix)]:
        raise Problem(f'nothing made: {" and ".join(there)} {"is" if len(there) == 1 else "are"} there already')
    if near := glob.glob(f'{glob.escape(os.path.dirname(project))}/*.kicad_pro'):
        raise Problem(f'nothing made: {near[0]} has that directory, and a project needs one of its own')
    session = start(project, new=True)
    for document in session.client.get_schematic(), session.client.get_board():  # no files yet, so none of ours
        document.save()
    return session


def start(project=None, window=False, new=False):
    """The Session of the KiCad that has the project, with both editors open; else a new one:
    without a window, or with one on $DISPLAY. A new one keeps running until `stop` (or the person closes it). `new`: see `create`."""
    if not new:
        project = find_project(project)
        if project is None:
            return connect().open()
        try:
            return connect(project).open()
        except Problem:
            pass
    binary = f'{PREFIX}/bin/{"kicad" if window else "kicad-cli"}'
    if not os.path.exists(binary):
        raise Problem(f'no KiCad at {PREFIX}: set KICAD_AGENT_PREFIX to its install directory')
    socket = socket_of(project)
    with starting(socket) as waited:
        if waited and not new:
            with contextlib.suppress(Problem):
                return connect(project).open()
        session = started(project, socket, binary, window)
        session.to_front = window
        if not window:
            documents_of(session, new)
    return session.open() if window else session


@contextlib.contextmanager
def starting(socket):
    """One command at a time starts a KiCad for a project. Gives whether another one did before"""
    os.makedirs(SOCKETS, exist_ok=True)
    with open(f'{socket}.start', 'w') as lock:
        waited = 0
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if waited % 50 == 0:
                    print(f'(another command is starting a KiCad for this project: waiting for it, {waited // 10} s)', file=sys.stderr, flush=True)
                waited += 1
                time.sleep(0.1)
        yield bool(waited)


def started(project, socket, binary, window):
    """The Session of a new KiCad, or of the one without a window that a command left that was ended before it had opened the project"""
    there = [] if window else running(only=[socket])
    if there and there[0][1].waits:
        raise Problem(f'a KiCad without a window was started for {project} (process {there[0][1].pid}) and does not answer: {there[0][1].waits}. End that process, then start again')
    if there:
        return Session(project, socket, there[0][1])
    if not window and os.path.exists(socket):  # left by one that was killed; an older KiCad would find it in the way and listen elsewhere
        os.remove(socket)
    if told := clear_locks(project):
        print(told)
    before = {p for p in glob.glob(f'{SOCKETS}/*.sock') if listens(p)}
    command = [binary, project + '.kicad_pro'] if window else [binary, 'api-server', '--socket', socket]
    log_path = f'{socket[:-5]}.log'
    env = None if window else configuration()
    with open(log_path, 'w') as log:
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    begun = told = time.time()
    why = 'nobody answers at its socket'
    while time.time() < begun + 60:
        for path, client, _ in running(only=[p for p in glob.glob(f'{SOCKETS}/*.sock') if p not in before] if window else [socket]):
            if client.pid != process.pid:  # another agent is starting one too
                continue
            if not client.waits:
                return Session(project, path, client)
            why = client.waits
            if 'the dialog' in why:
                raise Busy(f'KiCad is started (process {process.pid}) and waits: {why}. Tell the person; once they have answered, `kc start` again goes on')
        if process.poll() is not None:
            raise Problem(f'KiCad did not start: {log_path}')
        if time.time() > told + 5:
            told = time.time()
            print(f'(waiting for KiCad, process {process.pid}, {told - begun:.0f} s: {why})', file=sys.stderr, flush=True)
        time.sleep(0.1)
    if not window:
        process.terminate()
    raise Problem(f'KiCad started but does not answer within a minute: {why}' + (f' (a first-run screen waits for the person, or Preferences > Plugins > KiCad API is off). It goes on running, process {process.pid}' if window else f'. Ended again; its log: {log_path}'))


def documents_of(session, new):
    """Opens the project's documents in a KiCad without a window, or makes them"""
    project = session.project
    for kind in (SCH, PCB) if new else (PCB, SCH):
        if new:
            session.client.create_document(project + SUFFIX[kind], kind)
        elif os.path.exists(project + SUFFIX[kind]):
            session.client.open_document(project + SUFFIX[kind], kind)


def ended(pid):
    """Whether a process is gone or a zombie: that is dead and has given everything back, and only its number stays until the program that
    started it asks how it ended, which some never do."""
    try:
        with open(f'/proc/{pid}/stat') as f:
            fields = f.read().rpartition(')')[2].split()
    except OSError:
        return True
    return fields[0] == 'Z' and int(fields[17]) <= 1  # its other threads may still be ending, with its locks


STOPPED = set()  # the sockets of the KiCads that this process has told to end


def stop(project=None, discard=False, asked=False):
    """Ends a KiCad without a window that `start` started; the person's, with a window, only if `asked` (they agreed): its editors are closed
    as a click would, then the project and its main window, which leaves what it leaves when the person closes it: no lock, and a history that holds nothing unsaved.
    An older KiCad can't be told that and is ended by the process number, which leaves its lock files (`clear_locks` takes them away)."""
    session = connect(project)
    if not session.headless and not asked:
        raise Problem("this is the person's KiCad, with a window: it is ended only if they agreed, `kc stop --asked`")
    unsaved = [d.name for d in (session.documents() if session.headless else session.opened()) if d.modified()]
    if unsaved and not discard:
        raise Problem(f'unsaved edits in {" and ".join(unsaved)}: `kc save`{" (`--asked`)" if not session.headless else ""}, or `kc stop{" --asked" if asked else ""} --discard`')
    session.remember()
    STOPPED.add(session.socket)
    if session.headless:
        session.client.quit_server(force=discard)
        while os.path.exists(session.socket):
            time.sleep(0.05)
        return
    pid = peer_pid(session.socket)
    for kind in (SCH, PCB):
        try:
            session.client.get_open_documents(kind)
        except ApiError:  # not open
            continue
        try:
            session.client.close_editor(EDITOR[kind], force=discard)
        except ApiError as e:
            raise Busy(f'KiCad (process {pid}) is not ended: {str(e).removeprefix("KiCad returned error: ")}') from None
    end = time.time() + 3
    while not ended(pid) and time.time() < end:
        time.sleep(0.1)
    asked_to = False
    if not ended(pid):
        try:
            session.client.quit_server(force=discard)  # closes the project and the window as a click would
            asked_to = True
        except ConnectionError:  # it ended meanwhile
            pass
        except ApiError as e:
            if e.code not in (ApiStatusCode.AS_UNIMPLEMENTED, ApiStatusCode.AS_UNHANDLED):  # an older KiCad, or an editor that runs alone
                raise
            os.kill(pid, signal.SIGTERM)
        end = time.time() + 15
        while not ended(pid) and time.time() < end:
            time.sleep(0.1)
        if not ended(pid):
            why = ''.join(client.waits for _, client, _ in running(0, only=[session.socket]))
            raise Problem(f'KiCad (process {pid}) is still there 15 s after {"it was told to close" if asked_to else "TERM"}{why and ": " + why}: the person closes it')
    try:
        print(clear_locks(session.project) or 'KiCad ended')
    except Problem as e:
        print(f'KiCad ended, but its lock stays. {e}')


def reload(project=None):
    """Has the project's KiCad hold what is on disk now: documents, project file, rules, library tables, the project's own libraries. One with
    a window reads nearly all of that by itself, keeping view and selection: this waits for it, and has it read the libraries. One without
    reads nothing by itself, and all of it only when it starts: it is ended and started again. Refuses if anything is unsaved. In words."""
    session = connect(project)
    if session.headless:
        path = workers_file(session.project)
        if os.path.exists(path):
            with open(path) as f:
                others = {named(name): c for name, agent in json.load(f).items() for pid, c in agent['running'].items() if pid != str(os.getpid()) and alive(pid)}
            if others:
                raise Problem('nothing reloaded: this KiCad would be ended and started again, and there works ' + ', '.join(f'{who} (`kc {c}`)' for who, c in others.items()))
        kinds = [d.name for d in session.opened()]
        stop(session.project)
        started = start(session.project)
        return [f'this KiCad without a window was ended and started again: {" and ".join(d.name for d in started.opened()) or " and ".join(kinds)}, project file, rules and libraries are as on disk']
    told = []
    for document, mark in [(d, d.api.get_changes_since('').now) for d in session.opened()]:
        state = lambda: document._ask(editor_commands_pb2.GetDocumentModifiedState(), editor_commands_pb2.GetDocumentModifiedStateResponse).state
        end, clean = time.time() + 20, 0
        while clean < 8 and time.time() < end:  # KiCad looks at the files every second or so, and at none that is still being written
            clean = clean + 1 if (now := state()) == editor_commands_pb2.DMS_UNMODIFIED else 0
            if now in (editor_commands_pb2.DMS_MODIFIED, editor_commands_pb2.DMS_CONFLICT) and time.time() > end - 15:  # not saved by itself
                raise Problem(f'nothing reloaded: unsaved edits in the {document.name}: {document.unsaved()}. ' + ('And its file has changed on disk: KiCad asks the person which to keep'
                              if now == editor_commands_pb2.DMS_CONFLICT else 'Saving is for the person to say: `kc save --asked` once they agreed'))
            time.sleep(0.4)
        if not clean:
            tool = in_the_middle_of(session.client)
            begun = getattr(document.api.get_view(), 'busy_with', '')
            raise Problem(f'the {document.name} has changed on disk, and KiCad has not read it anew: {begun or "a dialog or the simulator is open there, or the person has turned that off and chooses in the editor"}{tool}. Ask them')
        told.append(f'the {document.name}: ' + ('as on disk' if document.api.get_changes_since(mark).complete else 'read anew from its files') +
                    (', with the project file and the library tables' if not told else ''))
    for kind, word in (LibraryType.LT_SYMBOL, 'symbol'), (LibraryType.LT_FOOTPRINT, 'footprint'):
        own = [row.nickname for row in session.client.get_library_table(kind, LibraryTableScope.LTS_PROJECT, substituted=True).rows
               if not row.disabled and os.path.realpath(row.uri).startswith(os.path.realpath(os.path.dirname(session.project)) + os.sep)]
        if own:
            session.client.reload_library(kind, LibraryTableScope.LTS_PROJECT, own)
            session.client.wait_for_libraries(kind, scope=LibraryTableScope.LTS_PROJECT)
            told.append(f"the project's own {word} libraries read anew: {', '.join(own)}")
    return told or ['no editor of the project is open: what they open is as on disk']


class Session:
    """One project in one KiCad. `sch` and `pcb` are its documents; `headless`: no window, nothing to select or zoom."""

    def __init__(self, project, socket, client):
        self.project, self.socket, self.client = project, socket, client
        self.headless = os.path.basename(socket).startswith('agent-')
        self.tells = not self.headless  # what happened meanwhile; without a window there is nobody else
        self._documents = {}
        self._rules_told = False
        self.steps_apart = False  # each edit of this process is a group of its own for `kc undo`
        self.made = []  # the messages of what this process did
        self.blocks = False  # each is a block, which `kc undo --block` takes back alone: those of a script
        self.to_front = False  # editors that are opened: only the person's own wish puts them in front of their other windows
        self._alone = False

    @contextlib.contextmanager
    def alone(self):
        """No other `kc` changes a board in this KiCad without a window before the block ends"""
        if self._alone:
            yield
            return
        with open(f'{self.socket}.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._alone = True
            try:
                yield
            finally:
                self._alone = False

    def remember(self):
        """`remember` of each document that was looked at. A KiCad that is busy says nothing of it, and nothing is noted. One that
        is ending or gone is not asked: each question would wait a minute for its answer."""
        if not self.tells or self.socket in STOPPED or not is_there(self.client):
            return
        for document in self._documents.values():
            with contextlib.suppress(ApiError, ConnectionError, Busy):
                remember(document)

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
        """Those of them that are open. Without a window KiCad says so of a schematic that the project does not have, too"""
        found = []
        for kind in (SCH, PCB):
            if not os.path.exists(self.project + SUFFIX[kind]):
                continue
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
                end = time.time() + 30
                while True:  # right after the person closed one, KiCad is not ready for that for a moment
                    try:
                        self.client.open_editor(EDITOR[kind], **({'to_front': True} if self.to_front else {}))
                        break
                    except ApiError as e:
                        if 'not ready' not in str(e):
                            raise
                        if 'the dialog' in str(e):
                            raise Busy(str(e).removeprefix('KiCad returned error: ')) from None
                        if time.time() > end:
                            raise Problem(f'{e}. A KiCad that was just started shows a first-run (welcome) screen or a dialog, and waits for the person '
                                          'to finish it: ask them, then try again') from None
                        time.sleep(0.3)
            self._documents[kind] = (Schematic(self, self.client.get_schematic()) if kind == SCH else
                                     Board(self, self.client.get_board()))
            if self.tells:
                begun = '' if self.headless else getattr(self._documents[kind].api.get_view(), 'busy_with', '')
                if begun:
                    print(f'({begun}. Reading goes on: what they are moving is told as it is at this moment. Edits wait)', file=sys.stderr)
                meanwhile(self._documents[kind])
                if not self._rules_told:  # the project's, not a document's: once
                    self._rules_told = True
                    rules_meanwhile(self.project)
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

    def symbol(self, lib_id, **kw):
        """An own symbol: a box with pins, saved in a library of the project (`references/schematic.md`)."""
        from .symbol import make_symbol
        print('\n'.join(make_symbol(self, lib_id, **kw)))

    def footprint(self, name, items=(), **kw):
        """An own footprint, 'LIBRARY:NAME', saved in a library of the project (made if need be): from `like` (another footprint, with
        `drill=`, `size=` for its pads with a hole, or all) or from nothing, with `items` (`kicad_agent.boardsetup.pad(...)`, shapes of
        kicad-python). Returns it (`references/board.md`)."""
        from .boardsetup import make_footprint
        footprint, told = make_footprint(self, name, items, **kw)
        print('\n'.join(told))
        return footprint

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
        self._known = {}  # reference: where `part` finds it without reading all, a hint only: what is there is read each time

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

    def _ask(self, command, answer):
        command.document.CopyFrom(self.api._doc)
        return self.session.client._client.send(command, answer)

    def read_only(self):
        """Whether a file of it is in an older format"""
        return self._ask(editor_commands_pb2.GetDocumentModifiedState(), editor_commands_pb2.GetDocumentModifiedStateResponse).read_only

    def writable(self):
        if self.read_only():
            raise Problem(f"the {self.name} is read-only: its file is in an older format, which saving from this KiCad would convert for "
                          'good: the KiCad it is from could not open it any more. Ask the person. If they say yes: `kc start --convert`')

    def convert(self):
        self._ask(editor_commands_pb2.ConvertDocument(), Empty)

    def left_markers(self, left=None):
        """Whether a rule check of ours was to show its markers in the person's editor (`--show`), which the API can neither read nor delete:
        they are drawn into every picture of the editor, and only they can clear them. `left` notes that it did (or, False, that a check
        found nothing and so cleared them). Noted in a file, for this KiCad run."""
        if self.session.headless:
            return False
        self.session.client.ping()  # brings the token, which is another when KiCad was started anew: and its markers are gone
        path = self.run_file('markers')
        if left is not None:
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)
            if left:
                open(path, 'w').close()
        return os.path.exists(path)

    def run_file(self, what):
        """The path for a note about the document that holds for this KiCad run only"""
        key = f'{os.path.realpath(self.session.project)} {self.session.client._client._kicad_token} {self.name}'
        return f'{SOCKETS}/{what}-{hashlib.sha1(key.encode()).hexdigest()[:10]}'

    def markers_told(self):
        """The line that `erc --show` and `drc --show` end with if their markers are in the person's editor, else None."""
        if self.left_markers():
            menu = 'Design Rules Checker' if self.name == 'board' else 'Electrical Rules Checker'
            return (f"(the markers stay in the person's {self.name} editor, as after their own check, till they or a `--show` that finds nothing clear them: Inspect > {menu} > Delete Markers. "
                    '`kc look` leaves them out)')

    def save(self, asked=False):
        """Writes the document to disk; False if there was nothing to write."""
        if not self.modified():
            return False
        self.writable()
        may_save(self, asked)
        self.api.save()
        if self.session.tells:
            saved_rules(self.session.project)
        return True


class Steps:
    """The undo steps that agents made in a project, each with its own, for `undo`: in a file, since each `kc` is a process of its own. What
    one process did belongs together (a net renamed in the schematic, and the board brought along). Of a script each edit block is a group,
    and `undo` takes back all those of its process, or only the last."""

    def __init__(self, session):
        self.session = session
        session.client.ping()  # brings the token, which is another when KiCad was started anew and has forgotten its undo steps
        key = f'{session.project} {session.client._client._kicad_token}'
        self.path = f'{SOCKETS}/undo-{hashlib.sha1(key.encode()).hexdigest()[:10]}.json'
        # agent: (done, undone), groups, the last one last: [process, [[kind of document, commit id, message], ...]]. Those of steps_apart
        # have `process/number`, so that each stands for itself. A schematic's step has the ids of its items too
        self.every = {}
        if os.path.exists(self.path):
            with open(self.path) as f:
                self.every = json.load(f)
        self.done, self.undone = self.every.get(me(), ([], []))

    def _write(self):
        with held(self.path) as every:
            every[me()] = self.done[-1000:], self.undone

    def add(self, document, commit, message, join=False):
        """`join`: to the last group, whichever command made it."""
        if not join:
            document.session.made.append(message)
            calllog.add('blocks', 1, document.name)
        if document.session.headless:  # has no undo
            return
        edits_now(self.session.project)
        with held(self.path) as every:
            done, _ = every.setdefault(me(), ([], []))
            session = document.session
            if not done or (done[-1][0] != os.getpid() or session.steps_apart or session.blocks) and not join:
                done.append([f'{os.getpid()}/{len(done)}' if session.steps_apart else os.getpid(), []])
            done[-1][1].append([document.kind, commit, message])
            every[me()] = done[-1000:], []

    @contextlib.contextmanager
    def under_way(self, document, commit, message, join=False):
        """In here KiCad makes a step, and `add` notes it. If a signal ends us and KiCad does not answer in time, it is noted all the same: KiCad goes on with it"""
        def note():
            self.add(document, commit, message, join)
            os.write(2, f'kc: KiCad was at {message!r} and may still do it{"" if self.session.headless else ": `kc undo` takes it back"}\n'.encode())
        with unbroken(), tidied(note):
            yield

    def owner(self, commit):
        """The agent that made a step, or None"""
        return next((name for name, lists in self.every.items() for groups in lists for _, group in groups if commit in [c for _, c, *_ in group]), None)

    def ours(self, process=None):
        """The ids of this agent's steps, or of those that a process of it made"""
        return {commit for p, group in self.done + self.undone if process is None or str(p).split('/')[0] == str(process) for _, commit, *_ in group}

    def items(self, commit, ids):
        """Notes the items of a step just added"""
        with held(self.path) as every:
            for step in (s for _, group in every.get(me(), ([], []))[0] for s in group if s[1] == commit):
                step[3:] = [sorted(ids)]

    def mine(self):
        """The ids of all items of the schematic that this agent's steps made or changed, but for those undone"""
        if self.session.headless:
            raise Problem('a KiCad without a window keeps no list of what you did')
        return {i for _, group in self.done for step in group for i in (step[3] if len(step) > 3 else ())}

    def take_back(self, document):
        """Undoes the step that was added last, and forgets it"""
        document.api.undo_commit(Commit(KIID(value=self.done[-1][1][-1][1])))
        self.done[-1][1].pop()
        if not self.done[-1][1]:
            self.done.pop()
        self._write()

    def undo(self, redo=False, block=False):
        """Takes back what the last command did, or with `block` its last edit block only; with `redo` makes again what was taken back last. All
        of it or, if something else has changed in one of the documents since, nothing. Returns what was done, in words."""
        word, source, target = ('redo', self.undone, self.done) if redo else ('undo', self.done, self.undone)
        if self.session.headless:
            raise Problem('a KiCad without a window has no undo: make the reverse edit: parts that you moved go back with `e.move`, those that `kc place` moved with `kc place --back N`; only what you added goes with `e.remove([...], stubs=True)`. `kc stop --discard` drops everything since the last save')
        documents, ours = {d.kind: d for d in self.session.opened()}, {commit for _, group in source for _, commit, *_ in group}
        while source:
            count = 1 if block else next((n for n, (process, _) in enumerate(reversed(source)) if process != source[-1][0]), len(source))
            taken = source[:-count - 1:-1]
            group = [step for _, steps in taken for step in (steps if redo else reversed(steps))]
            if any(kind not in documents for kind, *_ in group):
                raise Problem('the editor of that change was closed since, and its undo steps are gone with it: make the reverse edit')
            calls = []
            for kind, commit, message, *_ in group:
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
                    if following and (owner := self.owner(following[1])) is not None:
                        above = re.search(r"which is '(.*)', made", str(e))
                        raise Problem(f'nothing {word}ne: {message!r} in the {documents[kind].name}: the next to {word} there is {above[1] if above else "a step"!r} by '
                                      f'{named(owner)}, and KiCad goes from the last one back. Ask them, or make the reverse edit') from None
                    raise Problem(f'nothing {word}ne: {message!r} in the {documents[kind].name}: {e}. If the person has undone it '
                                  "already, there is nothing left to do; if the change after it is theirs, ask them, or make the reverse edit") from None
                calls.append((back, Commit(KIID(value=commit)), f'{word}ne: {message} ({documents[kind].name})'))
            del source[-count:]
            target += taken
            if not redo:
                calllog.add('undone', count)
            self._write()
            if calls:
                return [told for *_, told in calls] + [f'({count} edit blocks of one command; with --block only the last of them)'] * (count > 1) + ['(commands of this session ran at once, and this may have been another agent\'s: `kc --as NAME` tells them apart)'
                                                       ] * mixed(self.session.project)
        others = sorted(name for name, lists in self.every.items() if name != me() and lists[1 if redo else 0])
        earlier = [name for name in others if name and nameless(name)]
        raise Problem(f'nothing to {word} that was done with `kc`' + (f' by you; there are steps by {", ".join(map(named, others))}' if others else '') +
                      (f'. If that was you, in an earlier session: `kc --as {earlier[0]!r} {word}`' if earlier else ''))


class Edit:
    """A block of edits: one undo step, or nothing. They are collected and sent as one request when the block ends (ApplyEdits):
    nothing can come in between. With them goes how the items were when they were read: if one is another now, nothing is done.
    Subclassed by the schematic's and the board's."""

    def __init__(self, document, message):
        document.writable()
        self.document, self.message = document, message
        self.created, self.updated, self.removed = [], {}, {}  # [(scope, item)], (id, id() of the scope): (scope, item), id: (scope, item)
        self.edits = []  # [(request, what to call with its response or None)]: those before these, in order
        self.touched = {}  # id() of an item: (scope, item) that the edits change
        self.new = {}  # the same: those they make
        self.relied = {}  # the same: those they only rely on
        self.by_kicad = set()  # the ids of what KiCad made or changed for them, such as wires it drew
        self.changes = []  # what happened, in words, after the block
        self._open = False

    def __enter__(self):
        self._open = True
        return self

    def _check(self):
        if not self._open:
            raise Problem('an edit is a block: `with sch.edit(\'...\') as e:` (or pcb.edit), its calls inside. Nothing was done')

    def _usable(self, item, scope=None):
        """An object that a block has used shows what that block made of it, not what is there now: with it a second block would silently
        put back what the person did in between. So would the second of two objects of one item in a block, with what the first did."""
        if getattr(item, '_used', False):
            raise Problem(f'{describe(item)} was used in an earlier block of this script and is out of date: nothing done. Read it again '
                          '(`sch.part()`, `pcb.part()`), or name it by its reference')
        for s, i in [*self.updated.values(), *self.touched.values()] if scope else ():
            if i is not item and i.id.value == item.id.value and s is scope:
                raise Problem(f'two objects of {describe(item)} in one block, the second doesn\'t know what the first one did: nothing done. '
                              'Use one of them')

    def create(self, item, scope=None, say=True):
        """Adds an item, or each of a list. Says so in the report unless `say` is False: the calls that make items for a purpose say that themselves."""
        self._check()
        if isinstance(item, (list, tuple)):
            return [self.create(i, scope, say) for i in item]
        if not hasattr(item, 'proto'):
            raise Problem(f'`create` takes items of kipy (Track, BoardText, SchematicLine ...), not {type(item).__name__}')
        if say:
            self.changes.append(f'+ {describe(item)}')
        self.created.append((scope or self.document.api, item))
        return item

    def update(self, item, scope=None):
        """An item read from KiCad and changed. Again for the same item is fine: it is sent once, as it is at the end."""
        self._check()
        if not any(item is i for _, i in self.created):
            scope = scope or self.document.api
            self._usable(item, scope)
            self.updated[item.id.value, id(scope)] = scope, item  # in each use of a sheet an item has the same id
        return item

    def delete(self, item, scope=None):
        self._check()
        if any(item is i for _, i in self.created):
            self.created = [(s, i) for s, i in self.created if i is not item]
            return
        self._usable(item)
        self.updated = {k: v for k, v in self.updated.items() if k[0] != item.id.value}
        self.removed[item.id.value] = (scope or self.document.api, item)

    def relies_on(self, *what):
        """Parts, pins, pads or items read before in the same script, which the edit doesn't change but was thought out for: if the person
        has changed or deleted one since, nothing is done. Not needed for what the edit changes and for points it names."""
        self._check()
        for w in what:
            part = getattr(w, 'part', w)  # that of a pin or pad
            item = getattr(part, 'item', part)
            self._usable(item)
            self.relied[id(item)] = self._scope_of(part), item

    def _scope_of(self, part):
        return self.document.api

    def then(self, request, items=(), scope=None, told=None):
        """Sends `request` (what kicad-python's `..._command` methods return) after all collected so far, as that is now, and before what
        follows. It changes `items`. `told` gets its response; if KiCad refused the edit it may raise a Problem that says more."""
        self._check()
        self._collect()
        self.edits.append((request, told))
        for i in items:
            self._usable(i)
            self.touched[id(i)] = scope or self.document.api, i

    def _collect(self):
        for request, todo in ((lambda scope, items: scope.remove_command([i.id for i in items]), self.removed.values()),
                              (lambda scope, items: scope.update_command(items), self.updated.values()),
                              (lambda scope, items: scope.create_command(items), self.created)):
            for scope in {id(s): s for s, _ in todo}.values():
                self.edits.append((request(scope, [i for s, i in todo if s is scope]), None))
            (self.new if todo is self.created else self.touched).update({id(i): (s, i) for s, i in todo})
        self.created, self.updated, self.removed = [], {}, {}

    def finish(self):
        """Last additions before sending."""

    def report(self):
        """Fills `changes` after sending."""

    def __exit__(self, kind, value, traceback):
        try:
            with unbroken():
                return self._end(kind)
        finally:
            self._open = False
            for _, item in [*self.touched.values(), *self.new.values(), *self.created, *self.updated.values(), *self.removed.values()]:
                item._used = True

    def _end(self, kind):
        if kind:
            return False
        self.finish()
        self._collect()
        self._open = False
        if not self.edits:
            if self.changes:  # why nothing was done, such as no room
                print(f'{self.document.name}: {self.message} (nothing changed)' + ''.join(f'\n  {c}' for c in self.changes))
            return False
        self.document._known = {}
        answer, step = self._send()
        responses = list(answer.responses)
        if answer.status not in (editor_commands_pb2.AES_OK, editor_commands_pb2.AES_ALREADY_APPLIED):
            told = self.edits[answer.failed_edit][1] if answer.status == editor_commands_pb2.AES_EDIT_FAILED else None
            if told and len(responses) > answer.failed_edit:
                told(responses[-1])
            raise Problem(self._changed(answer) or f'nothing done: {answer.message}')
        if answer.changed:
            self.document.session.steps.add(self.document, step.value, self.message)
        for (_, told), response in zip(self.edits, responses):
            if told:
                told(response)
        if answer.changed and self.document.kind == SCH and not self.document.session.headless:
            self.document.session.steps.items(step.value, self.by_kicad | {i.id.value for _, i in [*self.touched.values(), *self.new.values()]})
        self.report()
        if answer.zones_stale:
            self.changes.append('the zones are not filled again: the person has cancelled that. `pcb.refill()` does it')
        print(f'{self.document.name}: {self.message}' + ('' if answer.changed else ' (nothing was different, so no undo step)') +
              ''.join(f'\n  {c}' for c in self.changes))
        return False

    def _send(self):
        """(ApplyEditsResponse, the undo step's id)"""
        scopes = {}
        for key, (scope, item) in {**self.relied, **self.touched}.items():
            if key in self.new:
                continue
            if item._as_read is None:
                raise Problem(f'{describe(item)} is a part of another item, or was made by hand: nothing done. Name the item it was read with')
            scopes.setdefault(id(scope), (scope, []))[1].append(item)
        self.sent = list(scopes.values())
        step = KIID(value=str(uuid.uuid4()))
        send = functools.partial(self.document.api.apply_edits, [request for request, _ in self.edits], self.message, id=step,
                                 as_read=[scope.as_read(items) for scope, items in self.sent], refill_zones=self.document.kind == PCB)
        with self.document.session.steps.under_way(self.document, step.value, self.message):
            try:
                return send(), step
            except ConnectionError:
                pass
        try:  # KiCad knows the id: what it has done it doesn't do again, but tells
            return send(), step
        except (ConnectionError, Busy) as e:
            raise Problem(f'{e}. Whether the edit was made is not known: look (`kc status`) before anything else') from None

    def _changed(self, answer):
        """Which items are others now, and what about them, in words."""
        told = []
        for c in answer.changed_items:
            scope, items = self.sent[c.as_read]  # by the sheet, too: a symbol on a sheet used twice has one id and two references
            item = next(i for i in items if i.id.value == c.item.value)
            name = describe(scope._item_from_message(item._as_read))  # by the name it had then
            told.append(f'{name} was deleted in the editor since it was read' if c.deleted else f'{name} was changed in the editor since it was read (' +
                        '; '.join(f'{f.field}: {f.as_read or "nothing"} -> {f.now or "nothing"}' for f in c.fields) + ')')
        return told and '. '.join(told) + ': nothing done, read again'


def describe(item):
    """An item in a few words, for reports: `R3`, `wire 1,2 - 3,4`, `zone GND F.Cu`, `shape Edge.Cuts 1,2 - 3,4`."""
    reference = getattr(item, 'reference_field', None)
    text = getattr(reference, 'text', None)
    if getattr(text, 'value', None):
        return text.value
    kind = type(item).__name__.replace('Schematic', '').replace('Line', 'wire').replace('Board', '').lower()
    if kind == 'sheetsymbol':
        return f'sheet {item.name_field.text.value} ({item.filename_field.text.value}) {item.position.x / 1e6:g},{item.position.y / 1e6:g}'
    layers = [item.layer] if getattr(item, 'layer', 0) else list(getattr(item, 'layers', []))
    words = [kind, *(repr(item.value) for _ in [0] if kind == 'text' and hasattr(item, 'attributes')), *(net.name for net in [getattr(item, 'net', None)] if net),
             *(BoardLayer.Name(l)[3:].replace('_', '.') for l in layers if isinstance(l, int))]
    if hasattr(item, 'top_left'):
        ends = [item.top_left, item.bottom_right]
    else:
        ends = [p for p in (getattr(item, 'start', None), getattr(item, 'end', None)) if p] or [getattr(item, 'position', None)]
    return ' '.join([*words, ' - '.join(f'{p.x / 1e6:g},{p.y / 1e6:g}' for p in ends if p)]).strip()


def seen(project):
    """(path, what is noted there) of what the commands of this agent saw of a project: {document's name: KiCad's mark at the last look,
    `name files`: [mark, digest of its files, whether a command ended so] (`remember`), 'rules': digests of the rules files}"""
    path = f'{SOCKETS}/seen-{hashlib.sha1(f"{os.path.realpath(project)} {me()}".strip().encode()).hexdigest()[:10]}.json'
    if not os.path.exists(path):
        return path, {}
    with open(path) as f:
        return path, json.load(f)


def note(path, noted):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f'{path}.{os.getpid()}', 'w') as f:
        json.dump(noted, f)
    os.replace(f.name, path)


def files_digest(project, kind):
    """The files of the board, or of the schematic with all its sheets, as one hash; None if one of them is not there"""
    digest, paths, done = hashlib.sha1(), [project + SUFFIX[kind]], set()
    while paths:
        path = os.path.normpath(paths.pop())
        if path in done:
            continue
        done.add(path)
        try:
            with open(path, 'rb') as f:
                data = f.read()
        except FileNotFoundError:
            return None
        digest.update(f'{os.path.relpath(path, os.path.dirname(project))} {len(data)} '.encode() + data)
        if kind == SCH:
            paths += [os.path.join(os.path.dirname(path), name) for name in re.findall(r'\(property "Sheetfile" "([^"]*)"', data.decode(errors='replace'))]
    return digest.hexdigest()


def others(document, changes):
    """`happened` of these changes, ours told from the others'"""
    return happened(changes, document.session.steps, mixed(document.session.project))


def meanwhile(document):
    """Prints what others did to the document since the last command that looked at it. To standard error, so that it is seen even if
    the command's own output goes through a filter."""
    project = os.path.realpath(document.session.project)
    path, noted = seen(project)
    known = noted.get(document.name, '')
    mark, digest, ended = noted.get(f'{document.name} files', (None, None, False))
    if ended:  # until this command ends well
        noted[f'{document.name} files'] = [mark, digest, False]
        note(path, noted)
    answer = document.api.get_changes_since(known)
    if answer.now == known:
        return
    note(path, {**noted, document.name: answer.now})
    if not answer.complete:
        if ended and not document.modified() and digest == files_digest(project, document.kind):
            print(f'(the {document.name} was opened anew: it is as you last saw it)', file=sys.stderr)
            return
        print(f'meanwhile the {document.name} was opened again or read from its files anew, or more has happened than KiCad keeps: what you know '
              'of it may be out of date. READ AGAIN what you rely on, also what you have placed and changed yourself', file=sys.stderr)
        return
    lines = others(document, answer.changes)
    if lines:
        print(f'meanwhile, in the {document.name}:' + ''.join(f'\n  {line}' for line in lines[-20:]) +
              (f'\n  and {len(lines) - 20} changes before these' if len(lines) > 20 else ''), file=sys.stderr)


def remember(document):
    """Notes what a command leaves the document as, for `meanwhile` of a KiCad that has opened it anew: a digest of its files, if
    nothing is unsaved and nothing came from others since the command looked. The digest belongs to KiCad's mark: while that
    stands, the document in KiCad is what it was, and files that another program has written since are not what was seen."""
    project = os.path.realpath(document.session.project)
    path, noted = seen(project)
    mark, digest, _ = noted.pop(f'{document.name} files', (None, None, False))
    if not document.modified():
        answer = document.api.get_changes_since(noted.get(document.name, ''))
        if answer.complete and not others(document, answer.changes):
            noted[f'{document.name} files'] = [answer.now, digest if mark == answer.now else files_digest(project, document.kind), True]
    note(path, noted)


RULE_FILES = {'.kicad_dru': 'custom rules', '.kicad_pro': 'net classes and rule settings'}


def rules_digest(path):
    """What of a project's rules file is the person's to change, as a hash: all of a `.kicad_dru`; of the `.kicad_pro` the net classes and
    the settings of the checks, not what KiCad writes there by itself (window state, recent paths), which it does whenever it saves."""
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except FileNotFoundError:
        return 'none'
    if path.endswith('.kicad_pro'):
        try:
            j = json.loads(data)
            data = json.dumps([j.get('net_settings'), (j.get('board') or {}).get('design_settings'), j.get('erc')], sort_keys=True).encode()
        except ValueError:  # being written, or damaged: its bytes then
            pass
    return hashlib.sha1(data).hexdigest()


def rules_meanwhile(project):
    """Tells if the project's `.kicad_dru` or the rules in its `.kicad_pro` are other than when the last command looked: they change what a
    rule check and `kc route` say. What a save of ours wrote is not told (`saved_rules`). The first time there is nothing to compare with."""
    project = os.path.realpath(project)
    path, noted = seen(project)
    now = {suffix: rules_digest(project + suffix) for suffix in RULE_FILES}
    before = noted.get('rules')
    if before == now:
        return
    note(path, {**noted, 'rules': now})
    changed = [f'{os.path.basename(project)}{suffix} ({RULE_FILES[suffix]})' for suffix in RULE_FILES if before and before.get(suffix) != now[suffix]]
    if changed:
        print(f'meanwhile, a rules file changed on disk: {", ".join(changed)}. What `kc drc` and `kc route` say may be another now'
              + ' (a save in KiCad writes there the net classes and settings it holds, also those a script of yours has set)' * any('.kicad_pro' in c for c in changed),
              file=sys.stderr)


def saved_rules(project):
    """After a save by us: KiCad writes the net classes and settings it holds into the `.kicad_pro` then, ours too, and `rules_meanwhile`
    is not to tell them as news."""
    project = os.path.realpath(project)
    path, noted = seen(project)
    if 'rules' in noted:
        note(path, {**noted, 'rules': {**noted['rules'], '.kicad_pro': rules_digest(project + '.kicad_pro')}})


def happened(changes, ours, mixed=False):
    """In words, what others did: [DocumentChange] as KiCad tells them. `ours`: the Steps. What came to nothing, as made and undone again,
    is left out. `mixed`: under our name another agent may work, so only what this very command did is ours."""
    steps, told = {}, []
    known, own = ours.ours(os.getpid() if mixed else None), f'{CLIENT} {me()}'.strip()
    for n, c in enumerate(changes):
        steps.setdefault(c.step.value or n, []).append(c)
    for step, events in steps.items():
        mine = [n for n, c in enumerate(events) if c.client_name == own and (not mixed or step in known)]
        news = events[mine[-1] + 1:] if mine else events
        if not news:
            continue
        # Whether the step was in the document when we last knew, and whether it is now
        was = events[mine[-1]].kind != editor_commands_pb2.DCHK_UNDONE if mine else news[0].kind in (
            editor_commands_pb2.DCHK_UNDONE, editor_commands_pb2.DCHK_EXTENDED)
        last = news[-1]
        there = last.kind != editor_commands_pb2.DCHK_UNDONE
        more = [c for c in news if c.kind in (editor_commands_pb2.DCHK_MADE, editor_commands_pb2.DCHK_EXTENDED)]
        agent = re.fullmatch(f'{CLIENT} ?(.*)', last.client_name)
        who = 'the person' if not last.by_api else named(agent[1]) if agent else f'another program ({last.client_name or "it gave no name"})'
        name = repr(last.message or 'an edit without a name')
        owner = ours.owner(step)
        whose = (f'your {name}' if mine or step in known else f'{name}, which {"a program" if owner is None else named(owner)} had made,' if last.step_by_api else name)
        if last.kind == editor_commands_pb2.DCHK_WITHOUT_UNDO:
            if not last.message:  # else zones were filled for an edit that is told of
                told.append(f'{who} changed something that is no undo step, such as the settings')
        elif was and not there:
            told.append(f'{who} undid {whose}: {items_in(news[-1:])}')
        elif there and not was:
            told.append(f'{who} did {name}: {items_in(more)}' if more else f'{who} did {whose} again, which was undone: {items_in(news[-1:])}')
        elif was and more:
            told.append(f'{who} added to {whose}: {items_in(more)}')
    return told


def items_in(changes):
    """'changed Footprint C5, Track GND on F.Cu, length 3 mm; removed Footprint R3'"""
    words = {editor_commands_pb2.IFA_ADDED: 'added', editor_commands_pb2.IFA_CHANGED: 'changed', editor_commands_pb2.IFA_REMOVED: 'removed'}
    groups = {}
    for i in {i.id.value or i.description: i for c in changes for i in c.items}.values():
        groups.setdefault(i.fate, {}).setdefault(i.type, []).append(i.description)
    told = []
    for fate, types in groups.items():
        some = []
        for kind, names in types.items():
            shown = 0
            while shown < len(names) and (not shown or sum(map(len, names[:shown + 1])) < 200):
                shown += 1
            some.append(', '.join(names[:shown]) + (f' and {len(names) - shown} more of type {kind}' if shown < len(names) else ''))
        told.append(f'{words[fate]} {", ".join(some)}')
    rest = sum(c.added_count + c.changed_count + c.removed_count - len(c.items) for c in changes)
    return '; '.join(told + [f'{rest} more items'] * bool(rest)) or 'no items told'


def state(project=None):
    """The lines of `kc status`: whose changes are unsaved and what the person sees. It does not wait for a busy KiCad: it tells what it
    can, and that the rest is not known now."""
    lines = []
    here = running(0)
    for path, client, projects in here:
        for p, kinds in projects.items():
            session = Session(p, path, client)
            session.tells &= bool(project) and p == os.path.realpath(project)  # of another project it is for the agent that works there
            lines.append(f'{p}  ({"a KiCad without a window" if session.headless else "open in KiCad"})')
            if working := workers(p):
                lines.append(f'  {working}')
            for k in (SCH, PCB):
                if k in kinds:
                    name = 'board' if k == PCB else 'schematic'
                    try:
                        d = session._document(k)
                        unsaved, showing, read_only = d.unsaved(), d.showing(), d.read_only()
                    except ApiError as e:  # an older KiCad beside the others
                        lines.append(f'  {name}: {e}')
                        continue
                    except Busy:
                        lines.append(f'  {name}: KiCad is busy there: whether something is unsaved is not known now' + in_the_middle_of(client))
                        with contextlib.suppress(ApiError, Busy):  # looking is allowed
                            lines.append('    the person sees: ' + '; '.join((client.get_board if k == PCB else client.get_schematic)().get_view().text.splitlines()))
                        continue
                    lines.append(f'  {name}{showing}: {"unsaved: " + unsaved if unsaved else "saved"}' + ('; read-only: older format' if read_only else ''))
                    if not session.headless:
                        lines.append('    the person sees: ' + '; '.join(d.api.get_view().text.splitlines()))
                elif os.path.exists(p + SUFFIX[k]):
                    lines.append(f'  {"board" if k == PCB else "schematic"}: its editor is closed')
            session.remember()
        if client.waits:
            lines.append(f'{started_with(client.pid) or "a KiCad"}  (process {client.pid}) does not say what it has open: {client.waits}')
        elif not projects:
            lines.append('a KiCad with no project open')
    silent = {started_with(client.pid) for _, client, _ in here if client.waits}  # it may well be open there
    if project and os.path.realpath(project) not in {p for _, _, ps in here for p in ps} | silent:
        lines.append(f'{project}  (not open{"; locked: " + ", ".join(map(os.path.basename, locks(project))) + "." + maybe_other_tmpdir() if locks(project) else ""})')
    return lines or ['no KiCad with its API on']

