#!/usr/bin/python3
"""A test bed: KiCad on a virtual display of its own, on a scratch copy of a project.

    bed.py up PROJECT.kicad_pro [--name N] [--size 1920x1080] [--bare] [--all-libraries]
                                   [--keep-format]
                                   copy it, start X, a window manager, KiCad and (not --bare) both editors
    bed.py run N CMD...            run a command inside the bed (its display, its KiCad)
    bed.py windows N               titles and places of its windows
    bed.py place N TITLE X Y W H   move, size and raise a window
    bed.py shot N OUT.png [TITLE]  screenshot of the display, or of one window (raised first)
    bed.py click N X Y [--window TITLE] [--button B] [--double]
    bed.py key N ctrl+z [--window TITLE]        focuses the window first, if given
    bed.py type N TEXT
    bed.py film N start OUT.mp4 | stop          records the display, 5 frames a second
    bed.py control N WHY CMD...    run a command that uses the pointer in several steps, without the person in between
    bed.py watch N [--view-only]   opens a viewer of the bed on the person's display: only when they asked
    bed.py list | down N | down --all           down stops everything started in the bed and removes it

`up` prints the bed's directory and the copied project. TITLE is any part of a window's title,
case ignored. Beds are independent: each has its display, settings, API socket and copy, so any
number run at once. Nothing here but `watch` touches the user's display, settings or KiCad.

A person can watch a bed and take part; closing the viewer leaves the bed alone. While the agent clicks or types, theirs is
ignored and the screen says so (bed_control.py). `shot` leaves out the agent's pointer unless --pointer; `film` has it.

KiCad comes from $KICAD_AGENT_PREFIX (default: dist/lovely-kicad of this repository), as in the skill.
Runs on the system's python3 for Xlib and PIL. Importable: Bed(name) has the same verbs.
"""
import argparse
import contextlib
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from bed_control import Connection, vnc  # before Xlib: it mends it
from PIL import Image
from Xlib import X, XK, Xatom, display, error
from Xlib.ext import xtest
from Xlib.protocol import event

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PREFIX = os.environ.get('KICAD_AGENT_PREFIX') or f'{REPO}/dist/lovely-kicad'
SKILL = f'{REPO}/skills/kicad/scripts/kc'
BEDS = os.environ.get('KICAD_BEDS') or f'{tempfile.gettempdir()}/kicad-beds-{os.getuid()}'

OPEN = '''
import sys, time
from kipy import KiCad
from kipy.errors import ApiError
from kipy.proto.common import ApiStatusCode
from kipy.proto.common.types.base_types_pb2 import FrameType
kicad, end = KiCad(socket_path=sys.argv[1], timeout_ms=120000), time.time() + 60
for frame in sys.argv[2:]:
    while True:
        try:
            kicad.open_editor(FrameType.Value(frame))
            break
        except ApiError as e:
            if e.code != ApiStatusCode.AS_BUSY or time.time() > end:
                raise
        time.sleep(0.2)
'''

OPENBOX = '''<?xml version="1.0"?>
<openbox_config xmlns="http://openbox.org/3.4/rc">
  <focus><focusNew>yes</focusNew></focus>
  <theme><name>Clearlooks</name><titleLayout>NLC</titleLayout></theme>
  <desktops><number>1</number></desktops>
</openbox_config>'''


COMMON = ('Device', 'power', 'Connector_Generic', 'Capacitor_SMD', 'Resistor_SMD')  # libraries every bed has


def settings(directory, version, project, every_library):
    """KiCad settings that ask nothing at the start: API on, no wizard, no update check. Of the stock libraries those the
    project uses and COMMON: KiCad loads all it is given at the start, which takes 36 s of processor time and 3.5 GB.
    Edits stay unsaved until somebody saves them, unless $KICAD_BED_AUTOSAVE is set: then as KiCad does by default."""
    used = set(COMMON)
    for path in glob.glob(f'{glob.escape(os.path.dirname(os.path.abspath(project)))}/**/*.kicad_[sp]c[hb]', recursive=True):
        with open(path) as f:
            used |= set(re.findall(r'\((?:lib_id|footprint|property "Footprint") "([^":]+):', f.read()))
    template = '/usr/share/kicad-nightly/template'
    for candidate in (f'{PREFIX}/share/kicad/template', '/usr/share/kicad-nightly/template'):
        if os.path.exists(f'{candidate}/sym-lib-table'):
            template = candidate
            break
    d = f'{directory}/{version}'
    os.makedirs(d)
    with open(f'{d}/kicad_common.json', 'w') as f:
        json.dump({'api': {'enable_server': True},
                   'do_not_show_again': {'data_collection_prompt': True, 'update_check_prompt': True,
                                         'env_var_overwrite_warning': True, 'zone_fill_warning': True},
                   'graphics': {'canvas_type': 1},
                   'session': {'remember_open_files': False}}
                  | ({} if os.environ.get('KICAD_BED_AUTOSAVE') else {'system': {'file_autosave': 0}}), f)
    with open(f'{d}/kicad.json', 'w') as f:
        json.dump({'system': {'check_for_kicad_updates': False}, 'pcm': {'check_for_updates': False}}, f)
    for kind in ('sym', 'fp', 'design-block'):
        table = f'{template}/{kind}-lib-table'
        lines = open(table).read().splitlines() if os.path.exists(table) else []
        rows = [l for l in lines if (m := re.match(r'\s*\(lib \(name "([^"]+)"', l)) and (every_library or m[1] in used)]
        with open(f'{d}/{kind}-lib-table', 'w') as f:
            f.write('\n'.join([f'({kind.replace("-", "_")}_lib_table', '\t(version 7)', *rows, ')', '']))


def copy_project(pro, into, keep_format=False):
    """The project's directory with its git repository, and the neighbours its library tables point at (${KIPRJMOD}/../x).
    Converted to the format of this KiCad, which would open an older one read-only, unless `keep_format`."""
    source = os.path.dirname(os.path.abspath(pro))
    target = f'{into}/{os.path.basename(source)}'
    skip = shutil.ignore_patterns('*.lck', '__pycache__', '*-backups', '.history')
    linked = os.path.isfile(f'{source}/.git')  # of a worktree: git in the copy would work on the real one's index
    shutil.copytree(source, target, ignore=skip)
    if linked:
        os.remove(f'{target}/.git')
    for table in ('sym-lib-table', 'fp-lib-table'):
        if os.path.exists(f'{source}/{table}'):
            for neighbour in re.findall(r'\$\{KIPRJMOD\}/\.\./([^/"]+)', open(f'{source}/{table}').read()):
                if os.path.exists(f'{source}/../{neighbour}'):
                    shutil.copytree(f'{source}/../{neighbour}', f'{into}/{neighbour}', ignore=skip, dirs_exist_ok=True)
    copied = f'{target}/{os.path.basename(pro)}'
    for kind in () if keep_format else ('sch', 'pcb'):
        if os.path.exists(path := copied.removesuffix('pro') + kind):
            cli(kind, 'upgrade', path)
    return copied


def cli(*arguments):
    """Runs kicad-cli with settings of its own: a version that never ran would make its directory in the user's."""
    with tempfile.TemporaryDirectory() as d:
        return subprocess.run([f'{PREFIX}/bin/kicad-cli', *arguments], check=True, capture_output=True, text=True,
                              env=dict(os.environ, KICAD_CONFIG_HOME=d, XDG_DATA_HOME=d)).stdout


class Bed:
    """One bed. Attributes: name, dir, display, project (the copied .kicad_pro)."""

    def __init__(self, name):
        self.name, self.dir = name, f'{BEDS}/{name}'
        if not os.path.exists(f'{self.dir}/bed.json'):
            sys.exit(f'no bed {name!r}; bed.py list')
        with open(f'{self.dir}/bed.json') as f:
            info = json.load(f)
        self.display, self.project = info['display'], info['project']
        self._x, self._held = None, False

    @classmethod
    def up(cls, project, name=None, size='1920x1080', bare=False, every_library=False, keep_format=False):
        if not os.path.exists(f'{PREFIX}/bin/kicad'):
            sys.exit(f'no KiCad at {PREFIX}: set KICAD_AGENT_PREFIX')
        if signal.getsignal(signal.SIGTERM) == signal.SIG_DFL and threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that `timeout SCRIPT` takes the script's beds down too
        os.makedirs(BEDS, mode=0o700, exist_ok=True)
        name = name or next(n for n in (f'bed{i}' for i in range(1000)) if not os.path.exists(f'{BEDS}/{n}'))
        d = f'{BEDS}/{name}'
        if len(f'{d}/tmp/kicad/api-1234567.sock') > 100:
            sys.exit(f'{d}: too long for a socket path; set KICAD_BEDS to a shorter directory')
        os.mkdir(d)
        for sub in ('tmp', 'data', 'cache', 'files'):
            os.mkdir(f'{d}/{sub}')
        version = '.'.join(cli('version').split('.')[:2])
        settings(f'{d}/cfg', version, project, every_library)
        with open(f'{d}/openbox.xml', 'w') as f:
            f.write(OPENBOX)
        copied = copy_project(project, f'{d}/files', keep_format)
        try:
            # X picks a free display number itself: no race between beds
            r, w = os.pipe()
            allowed = 'desktop,AcceptPointerEvents,AcceptKeyEvents,SendCutText,AcceptCutText'
            with open(f'{d}/x.log', 'w') as log:
                subprocess.Popen([vnc('Xtigervnc'), '-displayfd', str(w), '-geometry', size, '-depth', '24',
                                  '-SecurityTypes', 'None', '-rfbport', '-1', '-rfbunixpath', f'{d}/rfb.sock',
                                  '-rfbunixmode', '0600', '-AlwaysShared', '-desktop', f'bed {name}: {os.path.basename(copied)}',
                                  '-AcceptSetDesktopSize=0',  # the viewer's window is not the bed's size
                                  '-SendCutText=0', '-AcceptCutText=0',  # the person's clipboard is theirs
                                  '-AllowOverride', allowed, '-nolisten', 'tcp'],
                                 pass_fds=[w], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, env=dict(os.environ, KICAD_BED=d))
            os.close(w)
            with os.fdopen(r) as f:
                number = f.readline().strip()  # to the end of the line: it writes in pieces, and dies if it cannot
            if not number:
                with open(f'{d}/x.log') as f:
                    sys.exit('Xtigervnc did not start: ' + f.read())
            with open(f'{d}/bed.json', 'w') as f:
                json.dump({'display': f':{number}', 'project': copied}, f)
            bed = cls(name)
            bed.start('openbox', '--sm-disable', '--config-file', f'{d}/openbox.xml')
            bed.start(sys.executable, f'{REPO}/agent-loop/bed_control.py', bed.control_socket)
            bed.start(f'{PREFIX}/bin/kicad', copied)
            bed.wait(lambda: os.path.exists(bed.control_socket) and os.path.exists(f'{d}/tmp/kicad/api.sock') and bed.windows(),
                     'KiCad to come up')
            if not bare:
                bed.open_editors(copied)
        except BaseException:
            stop(d)
            raise
        return bed

    def open_editors(self, project):
        """With this KiCad's own bindings and nothing of the skill, which may ask for more than an older KiCad has."""
        frames = [f for f, suffix in (('FT_SCHEMATIC_EDITOR', 'sch'), ('FT_PCB_EDITOR', 'pcb'))
                  if os.path.exists(f'{os.path.splitext(project)[0]}.kicad_{suffix}')]
        subprocess.run([f'{REPO}/skills/kicad/.venv/bin/python', '-c', OPEN, f'ipc://{self.dir}/tmp/kicad/api.sock', *frames],
                       env=dict(self.env(), PYTHONPATH=f'{PREFIX}/python'), check=True)

    def env(self):
        """The environment of the bed's processes. KICAD_BED marks them for `down`."""
        env = dict(os.environ, KICAD_BED=self.dir, DISPLAY=self.display, TMPDIR=f'{self.dir}/tmp',
                   KICAD_CONFIG_HOME=f'{self.dir}/cfg', XDG_DATA_HOME=f'{self.dir}/data',
                   XDG_CACHE_HOME=f'{self.dir}/cache', KICAD_AGENT_PREFIX=PREFIX,
                   LIBGL_ALWAYS_SOFTWARE='1', MESA_SHADER_CACHE_DISABLE='true',  # its thread would take every CPU, whatever we are limited to
                   GDK_BACKEND='x11', NO_AT_BRIDGE='1', GTK_THEME='Adwaita',
                   DBUS_SESSION_BUS_ADDRESS='disabled:')
        for name in ('WAYLAND_DISPLAY', 'KICAD_API_SOCKET', 'KICAD_API_TOKEN'):  # nothing leads to the user's session
            env.pop(name, None)
        return env

    def start(self, *command):
        log = open(f'{self.dir}/{os.path.basename(command[0])}.log', 'a')
        return subprocess.Popen(command, env=self.env(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                start_new_session=True)

    def wait(self, condition, what, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            if condition():
                return
            time.sleep(0.1)
        self.shot(f'{BEDS}/{self.name}-failed.png')
        logs = ''.join(f'\n--- end of {os.path.basename(f)}\n' + open(f, errors='replace').read()[-2000:]
                       for f in sorted(glob.glob(f'{glob.escape(self.dir)}/*.log')))
        sys.exit(f'{self.name}: gave up waiting for {what}; screenshot: {BEDS}/{self.name}-failed.png{logs}')

    # Who acts

    @property
    def control_socket(self):
        return f'{self.dir}/control.sock'

    @contextlib.contextmanager
    def control(self, why=''):
        """The pointer and keys are the agent's in this block, the person's are ignored. For steps that belong together;
        `click`, `key` and `type` alone take control themselves. Ends with the process at the latest."""
        if self._held or os.environ.get('KICAD_BED_HELD') == self.dir:
            yield
            return
        with Connection(self.control_socket, f'hold {why}'):
            self._held = True
            try:
                yield
            finally:
                time.sleep(0.05)  # for the X server to have passed on the last events
                self._held = False

    def watch(self, view_only=False):
        """A viewer on the display this process was started on, the person's. It may be closed at any time."""
        subprocess.Popen([vnc('vncviewer'), *(['-ViewOnly'] if view_only else []), f'{self.dir}/rfb.sock'],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    # The X side

    @property
    def x(self):
        if self._x is None:
            self._x = display.Display(self.display)
        return self._x

    def _clients(self):
        root = self.x.screen().root
        ids = root.get_full_property(self.x.intern_atom('_NET_CLIENT_LIST'), Xatom.WINDOW)
        for i in ids.value if ids else []:
            window = self.x.create_resource_object('window', i)
            try:
                title = window.get_full_property(self.x.intern_atom('_NET_WM_NAME'), 0)
            except error.BadWindow:  # closed since it was listed
                continue
            yield window, title.value.decode(errors='replace') if title else ''

    def windows(self):
        """[(title, x, y, width, height)], the client areas in root pixels."""
        found = []
        for window, title in self._clients():
            try:
                g, at = window.get_geometry(), window.translate_coords(self.x.screen().root, 0, 0)
            except (error.BadWindow, error.BadDrawable):  # closed since it was listed
                continue
            found.append((title, -at.x, -at.y, g.width, g.height))
        return found

    def _find(self, title):
        for window, name in self._clients():
            if title.lower() in name.lower():
                return window
        sys.exit(f'no window {title!r}; there are: ' + '; '.join(w[0] for w in self.windows()))

    def _ask(self, window, message, *data):
        """An EWMH request to the window manager."""
        self.x.screen().root.send_event(
            event.ClientMessage(window=window, client_type=self.x.intern_atom(message), data=(32, (list(data) + [0] * 5)[:5])),
            event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        self.x.sync()
        time.sleep(0.2)

    def active(self):
        """The title of the window that has the front, '' if none"""
        active = self.x.screen().root.get_full_property(self.x.intern_atom('_NET_ACTIVE_WINDOW'), Xatom.WINDOW)
        return next((title for window, title in self._clients() if active and window.id == active.value[0]), '')

    def focus(self, title):
        self._ask(self._find(title), '_NET_ACTIVE_WINDOW', 2)

    def place(self, title, x, y, w, h):
        window = self._find(title)
        self._ask(window, '_NET_WM_STATE', 0, self.x.intern_atom('_NET_WM_STATE_MAXIMIZED_VERT'),
                  self.x.intern_atom('_NET_WM_STATE_MAXIMIZED_HORZ'))
        self._ask(window, '_NET_MOVERESIZE_WINDOW', 0xF00 | 1 | 2 << 12, x, y, w, h)
        self.focus(title)

    def shot(self, out, title=None, pointer=False):
        """`pointer`: with the agent's pointer and the bar that says it has control, if it has."""
        root = self.x.screen().root
        area = (0, 0, root.get_geometry().width, root.get_geometry().height)
        if title:
            self.focus(title)
            time.sleep(0.3)  # a raised window repaints
            window = self._find(title)
            g, at = window.get_geometry(), window.translate_coords(root, 0, 0)
            x, y = max(-at.x, 0), max(-at.y, 0)
            area = (x, y, min(g.width, area[2] - x), min(g.height, area[3] - y))
        with contextlib.nullcontext() if pointer else Connection(self.control_socket, 'hide') as hidden:
            if hidden and hidden.answer == 'drawn':
                time.sleep(0.3)  # what was under it repaints
            raw = root.get_image(*area, X.ZPixmap, 0xffffffff)
        Image.frombytes('RGB', area[2:], raw.data, 'raw', 'BGRX').save(out)

    def click(self, x, y, title=None, button=1, double=False):
        """At a point of the display, or of the window's client area."""
        with self.control():
            if title:
                self.focus(title)
                at = self._find(title).translate_coords(self.x.screen().root, 0, 0)
                x, y = x - at.x, y - at.y
            xtest.fake_input(self.x, X.MotionNotify, x=x, y=y)
            self.x.sync()
            time.sleep(0.1)
            with Connection(self.control_socket, 'mark'):
                for _ in range(2 if double else 1):
                    xtest.fake_input(self.x, X.ButtonPress, button)
                    xtest.fake_input(self.x, X.ButtonRelease, button)
                self.x.sync()

    def drag(self, x, y, to_x, to_y, title=None, button=1):
        """From one point of the display, or of the window's client area, to another with the button down: a box to select
        with, or something moved."""
        with self.control():
            if title:
                self.focus(title)
                at = self._find(title).translate_coords(self.x.screen().root, 0, 0)
                x, y, to_x, to_y = x - at.x, y - at.y, to_x - at.x, to_y - at.y
            xtest.fake_input(self.x, X.MotionNotify, x=x, y=y)
            self.x.sync()
            time.sleep(0.1)
            with Connection(self.control_socket, 'mark'):
                xtest.fake_input(self.x, X.ButtonPress, button)
                self.x.sync()
                time.sleep(0.5)  # it begins where the pointer is when KiCad handles the press, not where it was pressed
                for step in range(1, 11):  # KiCad starts a drag at the first motion that is far enough
                    self.x.sync()
                    time.sleep(0.1)
                    xtest.fake_input(self.x, X.MotionNotify, x=x + (to_x - x) * step // 10, y=y + (to_y - y) * step // 10)
                self.x.sync()
                time.sleep(1)  # ends where KiCad last drew it, and a box takes long to draw
                xtest.fake_input(self.x, X.ButtonRelease, button)
                self.x.sync()

    def key(self, combination, title=None):
        """'ctrl+z', 'Escape', 'shift+F1': X's key names, joined by +."""
        names = {'ctrl': 'Control_L', 'shift': 'Shift_L', 'alt': 'Alt_L', 'enter': 'Return', 'esc': 'Escape'}
        codes = []
        for part in combination.split('+'):
            symbol = XK.string_to_keysym(names.get(part.lower(), part))
            if not symbol:
                sys.exit(f'no key {part!r}')
            codes.append(self.x.keysym_to_keycode(symbol))
        with self.control():
            if title:
                self.focus(title)
            for code in codes:
                xtest.fake_input(self.x, X.KeyPress, code)
            for code in reversed(codes):
                xtest.fake_input(self.x, X.KeyRelease, code)
            self.x.sync()

    def type(self, text):
        shift = self.x.keysym_to_keycode(XK.XK_Shift_L)
        with self.control():
            for c in text:
                symbol = XK.string_to_keysym(c) or {' ': XK.XK_space, '\n': XK.XK_Return}.get(c) or ord(c)
                code = self.x.keysym_to_keycode(symbol)
                shifted = self.x.keycode_to_keysym(code, 0) != symbol
                if shifted:
                    xtest.fake_input(self.x, X.KeyPress, shift)
                xtest.fake_input(self.x, X.KeyPress, code)
                xtest.fake_input(self.x, X.KeyRelease, code)
                if shifted:
                    xtest.fake_input(self.x, X.KeyRelease, shift)
            self.x.sync()

    def film(self, out):
        g = self.x.screen().root.get_geometry()
        p = self.start('ffmpeg', '-y', '-f', 'x11grab', '-framerate', '5', '-video_size', f'{g.width}x{g.height}', '-i',
                       self.display, '-pix_fmt', 'yuv420p', os.path.abspath(out))
        with open(f'{self.dir}/film.pid', 'w') as f:
            f.write(str(p.pid))

    def film_stop(self):
        with open(f'{self.dir}/film.pid') as f:
            pid = int(f.read())
        os.remove(f'{self.dir}/film.pid')
        os.kill(pid, signal.SIGINT)  # ffmpeg finishes the file
        self.wait(lambda: not alive(pid), 'ffmpeg to finish')

    def down(self):
        if os.path.exists(f'{self.dir}/film.pid'):
            self.film_stop()
        stop(self.dir)


def alive(pid):
    try:
        with open(f'/proc/{pid}/stat') as f:
            return f.read().rsplit(')', 1)[1].split()[0] != 'Z'
    except (FileNotFoundError, ProcessLookupError):
        return False


def kill(pid, sig):
    try:
        os.kill(pid, sig)
    except ProcessLookupError:  # ended by itself since it was listed
        pass


def is_x(pid):
    try:
        return os.path.basename(os.readlink(f'/proc/{pid}/exe')) == 'Xtigervnc'
    except FileNotFoundError:
        return False


def inside(d):
    """The processes started in the bed at `d`, by the mark in their environment."""
    mark = f'KICAD_BED={d}'.encode()
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            with open(f'/proc/{pid}/environ', 'rb') as f:
                if mark in f.read().split(b'\0') and int(pid) != os.getpid() and alive(pid):
                    yield int(pid)
        except OSError:  # gone meanwhile, or another user's
            continue


def stop(d):
    """Ends everything started in the bed, KiCad before its X, and removes the bed."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        pids = [p for p in inside(d) if not is_x(p)]
        for pid in pids:
            kill(pid, sig)
        end = time.time() + 3
        while any(map(alive, pids)) and time.time() < end:
            time.sleep(0.05)
    pids = list(inside(d))
    for pid in pids:
        kill(pid, signal.SIGTERM)
    while any(map(alive, pids)):  # it removes its own files as it goes
        time.sleep(0.05)
    shutil.rmtree(d)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = p.add_subparsers(dest='verb', required=True)

    def verb(name, *arguments, bed=True):
        s = verbs.add_parser(name)
        if bed:
            s.add_argument('bed')
        for names, options in arguments:
            s.add_argument(*names.split(), **options)

    window = ('--window', {})
    verb('up', ('project', {}), ('--name', {}), ('--size', {'default': '1920x1080'}),
         ('--bare', {'action': 'store_true'}), ('--all-libraries', {'action': 'store_true'}),
         ('--keep-format', {'action': 'store_true'}), bed=False)
    verb('list', bed=False)
    verb('down', ('bed', {'nargs': '?'}), ('--all', {'action': 'store_true'}), bed=False)
    verb('run', ('command', {'nargs': argparse.REMAINDER}))
    verb('windows')
    verb('place', ('title', {}), *((n, {'type': int}) for n in 'xywh'))
    verb('shot', ('out', {}), ('title', {'nargs': '?'}), ('--pointer', {'action': 'store_true'}))
    verb('click', ('x', {'type': int}), ('y', {'type': int}), window, ('--button', {'type': int, 'default': 1}),
         ('--double', {'action': 'store_true'}))
    verb('drag', *((n, {'type': int}) for n in ('x', 'y', 'to_x', 'to_y')), window, ('--button', {'type': int, 'default': 1}))
    verb('key', ('combination', {}), window)
    verb('type', ('text', {}))
    verb('film', ('action', {'choices': ['start', 'stop']}), ('out', {'nargs': '?'}))
    verb('control', ('why', {}), ('command', {'nargs': argparse.REMAINDER}))
    verb('watch', ('--view-only', {'action': 'store_true'}))
    a = p.parse_args()

    if a.verb == 'up':
        bed = Bed.up(a.project, a.name, a.size, a.bare, a.all_libraries, a.keep_format)
        print(f'{bed.name}  display {bed.display}  {bed.project}')
        return
    if a.verb == 'list':
        for name in sorted(os.listdir(BEDS)) if os.path.exists(BEDS) else []:
            if os.path.isdir(f'{BEDS}/{name}'):
                print(name, f'{sum(1 for _ in inside(f"{BEDS}/{name}"))} processes', f'{BEDS}/{name}')
        return
    if a.verb == 'down':
        names = [n for n in os.listdir(BEDS) if os.path.isdir(f'{BEDS}/{n}')] if a.all else [a.bed]
        for name in names:
            if not name or not os.path.isdir(f'{BEDS}/{name}'):
                sys.exit(f'no bed {name!r}')
            stop(f'{BEDS}/{name}')
        return
    bed = Bed(a.bed)
    if a.verb == 'run':
        sys.exit(subprocess.run(a.command, env=bed.env()).returncode)
    if a.verb == 'windows':
        for title, x, y, w, h in bed.windows():
            print(f'{title!r} at {x},{y} size {w}x{h}')
    elif a.verb == 'place':
        bed.place(a.title, a.x, a.y, a.w, a.h)
    elif a.verb == 'shot':
        bed.shot(a.out, a.title, a.pointer)
    elif a.verb == 'click':
        bed.click(a.x, a.y, a.window, a.button, a.double)
    elif a.verb == 'drag':
        bed.drag(a.x, a.y, a.to_x, a.to_y, a.window, a.button)
    elif a.verb == 'key':
        bed.key(a.combination, a.window)
    elif a.verb == 'type':
        bed.type(a.text)
    elif a.verb == 'film':
        bed.film(a.out) if a.action == 'start' else bed.film_stop()
    elif a.verb == 'watch':
        bed.watch(a.view_only)
    elif a.verb == 'control':
        with bed.control(a.why):
            code = subprocess.run(a.command, env=dict(os.environ, KICAD_BED_HELD=bed.dir)).returncode
        sys.exit(code)


if __name__ == '__main__':
    main()
