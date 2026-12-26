"""What the checks share: a KiCad without a window on a scratch copy, and how a check says what it found."""
import glob
import hashlib
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

LOOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(LOOP)
sys.path.insert(0, LOOP)
import bed  # noqa: E402

# The bindings are those of the KiCad under test; what they need is the skill's. The system's Python has Xlib and PIL for the beds
BINDINGS = os.environ.get('KICAD_PYTHON') or f'{bed.PREFIX}/python'
if not os.path.isdir(f'{BINDINGS}/kipy'):
    sys.exit(f'no bindings in {BINDINGS}: build that KiCad anew, or build/ctl/bindings.py makes them (build/README.md)')
sys.path.insert(0, BINDINGS)
sys.path += glob.glob(f'{REPO}/skills/kicad/.venv/lib/python{sys.version_info[0]}.{sys.version_info[1]}/site-packages')

import kipy  # noqa: E402
from kipy.errors import ApiError  # noqa: E402


def compare_source():
    """Says so if the build isn't the one of the tree it is named after: a check of an old build tells nothing of the new code.

    dist/NAME is built from kicad-NAME; other builds aren't compared. What was recorded in git since doesn't count."""
    source = os.path.realpath(f'{bed.PREFIX}/SOURCE')
    tree = f'{REPO}/kicad-{os.path.basename(os.path.dirname(source))}'
    if not os.path.isfile(source) or not os.path.exists(f'{tree}/.git'):
        return
    head, *status, digest = open(source).read().splitlines()  # see build/build.sh
    built = head.split()[0]
    new = [line[3:] for line in status if line.startswith('??')]  # the digest is without these

    def git(*arguments):
        return subprocess.run(['git', '-C', tree, *arguments], capture_output=True, text=True, errors='surrogateescape', check=True).stdout

    changes = subprocess.run(['git', '-C', tree, 'diff', built, '--', '.', *(f':(exclude){f}' for f in new)], capture_output=True, check=True).stdout
    since = os.stat(source).st_mtime
    later = [f for f in new if os.path.isfile(f'{tree}/{f}') and os.stat(f'{tree}/{f}').st_mtime > since]
    later += [f for f in git('ls-files', '--others', '--exclude-standard').splitlines() if not f.startswith(tuple(new) or '\0')]
    if hashlib.sha256(changes).hexdigest() != digest.split()[0] or later:
        print(f'WARNING: {os.path.dirname(source)} is not what is in {tree} now: build it first' + (f' ({", ".join(later[:5])})' if later else ''),
              file=sys.stderr, flush=True)


compare_source()

bed.COMMON += ('74xx',)  # gates with a De Morgan style
TIMEOUT = 20000  # of a request, ms, and 1 s more per 200 KB of board: what a KiCad that died costs
failed = []


def ok(what, good, info=''):
    print(('pass  ' if good else 'FAIL  ') + what + (f'  [{str(info)[:300]}]' if info != '' and not good else ''), flush=True)
    if not good:
        failed.append(what)


def note(text):
    print('      ' + text, flush=True)


def refused(what, call):
    """KiCad must answer, and with an error: a KiCad that died or hangs has not refused."""
    try:
        ok(what, False, f'not refused: {call()!r}')
    except ApiError as e:
        ok(what, True, e)


def where():
    """The exception and the line of a check that met it"""
    kind, e, trace = sys.exc_info()
    line = next(f for f in reversed(traceback.extract_tb(trace)) if os.path.dirname(f.filename) == os.path.dirname(__file__))
    return f'{kind.__name__}: {str(e)[:300]}  ({os.path.basename(line.filename)}:{line.lineno})'


def part(function, *arguments):
    """One part of a check: an exception fails it, and the next goes on."""
    try:
        function(*arguments)
    except Exception:
        ok(f'{function.__name__}: {where()}', False)


def read(path):
    with open(path, 'rb') as f:
        return f.read()


def write(path, data):
    with open(path, 'wb') as f:
        f.write(data)


def differences(a, b):
    """'' or how many lines differ, and the first of them: - only in `a`, what was before or is wanted, + only in `b`"""
    if a == b:
        return ''
    with tempfile.NamedTemporaryFile() as x, tempfile.NamedTemporaryFile() as y:  # difflib takes minutes on a large board
        for f, data in (x, a), (y, b):
            f.write(data)
            f.flush()
        out = subprocess.run(['diff', '-aU0', '--speed-large-files', x.name, y.name], capture_output=True).stdout.decode(errors='replace')
    lines = [l for l in out.split('\n') if l and not l.startswith(('---', '+++', '@@'))]
    return f'{len(lines)} lines (- only before or wanted, + only now): ' + ' '.join(l.replace('\t', '') for l in lines[:6])


def same(what, a, b):
    """`a`, `b`: a file's bytes, or {name: bytes}"""
    if isinstance(a, dict):
        d = '; '.join(f'{name} {differences(a[name], b.get(name, b""))}' for name in a if a[name] != b.get(name))
    else:
        d = differences(a, b)
    ok(what, not d, d)


def own_library(directory):
    """(nickname, path) of a symbol library in the project's directory; says so if there is none"""
    table = f'{directory}/sym-lib-table'
    rows = re.findall(r'\(name "?([^")]+)"?\)\s*\(type "?KiCad"?\)\s*\(uri "?\$\{KIPRJMOD\}/([^")]+)', read(table).decode()) \
        if os.path.exists(table) else []
    for name, path in rows:
        if os.path.exists(f'{directory}/{path}'):
            return name, f'{directory}/{path}'
    note('the project has no library of its own: left out')


def netlist(kicad, schematic):
    """The netlist of a file, without what changes with time and place"""
    out = f'{kicad.scratch}/check.net'
    kicad.cli('sch', 'export', 'netlist', '-o', out, schematic)
    return re.sub(rb'\(source "[^"]*"\)|\(date "[^"]*"\)', b'', read(out))


def convert(path):
    """A board or a schematic to the format of this KiCad, which opens an older one read-only"""
    bed.cli('pcb' if path.endswith('pcb') else 'sch', 'upgrade', path)


class Scratch:
    """A scratch copy of a project with settings of its own. `with Scratch(pro) as h:` h.dir, h.board, h.schematic"""

    def __init__(self, project, prepare=None, keep_format=True):
        self.scratch = tempfile.mkdtemp(prefix='kicad-check-')
        for d in ('tmp', 'data', 'cache', 'files'):
            os.mkdir(f'{self.scratch}/{d}')
        self.project = bed.copy_project(project, f'{self.scratch}/files', keep_format)
        self.dir = os.path.dirname(self.project)
        self.board, self.schematic = (self.project.removesuffix('pro') + kind for kind in ('pcb', 'sch'))
        bed.settings(f'{self.scratch}/cfg', '.'.join(bed.cli('version').split('.')[:2]), project, False)
        self.env = dict(os.environ, TMPDIR=f'{self.scratch}/tmp', KICAD_CONFIG_HOME=f'{self.scratch}/cfg',
                        XDG_DATA_HOME=f'{self.scratch}/data', XDG_CACHE_HOME=f'{self.scratch}/cache')
        for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'KICAD_API_SOCKET', 'KICAD_API_TOKEN'):
            self.env.pop(name, None)
        if prepare:
            prepare(self)

    def cli(self, *arguments, files=None):
        """`files`: how many it may have open"""
        limit = files and (lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (files, files)))
        return subprocess.run([f'{bed.PREFIX}/bin/kicad-cli', *arguments], env=self.env, capture_output=True, text=True, preexec_fn=limit)

    def report(self, kind, path):
        """{rule: how many} of DRC or ERC"""
        out = f'{self.scratch}/report.json'
        self.cli(*{'drc': ('pcb', 'drc'), 'erc': ('sch', 'erc')}[kind], '--format', 'json', '--severity-all', '-o', out, path)
        with open(out) as f:
            found = json.load(f)
        counts = {}
        for v in found.get('violations', []) + [v for s in found.get('sheets', []) for v in s['violations']]:
            counts[v['type']] = counts.get(v['type'], 0) + 1
        return counts

    def sheets(self):
        """{file name: bytes} of the project's schematics"""
        return {os.path.basename(f): read(f) for f in glob.glob(f'{glob.escape(self.dir)}/*.kicad_sch')}

    def subsheet(self):
        """The file of a sheet below the root, or None"""
        names = re.findall(r'"Sheetfile" "([^"/]+)"', read(self.schematic).decode())
        return next((f'{self.dir}/{n}' for n in names if os.path.exists(f'{self.dir}/{n}')), None)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        shutil.rmtree(self.scratch)


class Headless(Scratch):
    """And a `kicad-cli api-server` with `document` ('board', 'schematic' or None) open. h.kicad is the client.
    `malloc`: under glibc's heap checks, with freed memory overwritten. An older file that `prepare` puts there needs convert()."""

    def __init__(self, project, document, malloc=False, prepare=None):
        super().__init__(project, prepare, keep_format=False)
        socket = f'{self.scratch}/api.sock'
        env = dict(self.env)
        if malloc:
            env |= {'GLIBC_TUNABLES': 'glibc.malloc.check=3:glibc.malloc.perturb=165', 'LD_PRELOAD': 'libc_malloc_debug.so.0'}
        self.log = open(f'{self.scratch}/log', 'w+')
        command = [f'{bed.PREFIX}/bin/kicad-cli', 'api-server', '--socket', socket]
        self.process = subprocess.Popen(command + ([getattr(self, document)] if document else []), env=env,
                                        stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log)
        self.kicad = kipy.KiCad(socket_path=f'ipc://{socket}', timeout_ms=TIMEOUT + os.path.getsize(self.board) // 200)
        end = time.time() + 60
        while True:
            try:
                self.kicad.ping()
                return
            except Exception:
                if self.process.poll() is not None or time.time() > end:
                    self.process.kill()
                    raise RuntimeError('the server did not start: ' + read(self.log.name).decode()[-1000:])
                time.sleep(0.1)

    def __exit__(self, *_):
        # One that the last request killed may still be dying: an answer first, else its end
        try:
            self.kicad.ping()
            answered = True
        except Exception:
            answered = False
        try:
            code = self.process.poll() if answered else self.process.wait(10)
        except subprocess.TimeoutExpired:
            code = 'none, and no answer'
        self.process.terminate()
        self.process.wait(30)
        said = read(self.log.name).decode(errors='replace')
        self.log.close()
        ok('KiCad lived to the end, without a complaint about memory',
           answered and code is None and not re.search('corrupt|invalid pointer|assert', said), f'exit code {code}: {said[-300:]}')
        super().__exit__()
