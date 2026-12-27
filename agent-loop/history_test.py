#!/usr/bin/env python3
"""KiCad's local history of a large board (12 MB) that is edited all the time, each edit saved and so put into the history.

    skills/kicad/.venv/bin/python agent-loop/history_test.py BUILD [--minutes 10] [--every 5] [--kills 6] [--no-close] [--heap]

Tells KiCad's CPU time and memory and the size of the history, minute by minute. Then KiCad is killed in the middle of packing, several times.
At the end the project is closed with a history over its limit, by the cross.
No state may ever be missing: each one that was there stays, in one line, and `git fsck` finds nothing. Fails, too, if KiCad packs for more
than a quarter of the time.
"""
import argparse
import glob
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('build')
p.add_argument('--minutes', type=float, default=10)
p.add_argument('--every', type=float, default=5)
p.add_argument('--kills', type=int, default=6)
p.add_argument('--no-close', action='store_true')
p.add_argument('--heap', action='store_true', help="glibc's account of the heap, too: in use, and free but held")
a = p.parse_args()
os.environ.update(KICAD_AGENT_PREFIX=os.path.abspath(a.build), KICAD_BED_AUTOSAVE='1')
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [f'{HERE}/kicad', HERE]
from support import bed, ok  # noqa: E402  first: it finds kipy
from kipy import KiCad  # noqa: E402
from kipy.errors import ApiError, ConnectionError  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402

scratch = tempfile.mkdtemp(prefix='history-')
if a.heap:
    subprocess.run(['cc', '-shared', '-fPIC', '-O1', '-o', f'{scratch}/heap.so', f'{HERE}/files/heap.c', '-lpthread'], check=True)
    os.environ['LD_PRELOAD'] = f'{scratch}/heap.so'
source = shutil.copytree(f'{os.path.dirname(HERE)}/kicad/demos/video', f'{scratch}/video')
board = f'{source}/video.kicad_pcb'
with open(board) as f:
    text = f.read()
dice, lines = random.Random(1), []
size = 12_000_000 - len(text)
while size > 0:  # tracks beside the board, on a grid, none on another
    n = len(lines)
    x, y = 400 + n % 300, 20 + n // 300
    lines.append(f'\t(segment\n\t\t(start {x} {y})\n\t\t(end {x + 0.5} {y})\n\t\t(width 0.2)\n\t\t(layer "F.Cu")\n\t\t(net "")\n\t\t(uuid "{uuid.UUID(int=dice.getrandbits(128), version=4)}")\n\t)\n')
    size -= len(lines[-1])
with open(board, 'w') as f:
    f.write(text.rstrip()[:-1] + ''.join(lines) + ')\n')


class Scene:
    def __init__(self, project, limit=None):
        plain = bed.settings

        def limited(directory, version, *more):
            plain(directory, version, *more)
            with open(path := f'{directory}/{version}/kicad_common.json') as f:
                common = json.load(f)
            common.setdefault('auto_backup', {})['limit_total_size'] = limit
            with open(path, 'w') as f:
                json.dump(common, f)

        if limit:
            bed.settings = limited
        try:
            self.up(project)
        finally:
            bed.settings = plain

    def up(self, project):
        self.bed = bed.Bed.up(project, f'hist{os.getpid()}-{int(time.time())}', bare=True)
        self.git = f'{os.path.dirname(self.bed.project)}/.history/.git'
        self.connect()

    def again(self):
        """After a kill, in the same place"""
        for f in glob.glob(f'{os.path.dirname(self.bed.project)}/*.lck') + [f'{self.bed.dir}/tmp/kicad/api.sock']:
            if os.path.lexists(f):
                os.remove(f)
        self.bed.start(f'{bed.PREFIX}/bin/kicad', self.bed.project)
        self.bed.wait(lambda: os.path.exists(f'{self.bed.dir}/tmp/kicad/api.sock') and self.bed.windows(), 'KiCad to come up again')
        self.connect()

    def connect(self):
        self.pid = next(int(d) for d in os.listdir('/proc') if d.isdigit() and self.runs(d))
        end = time.time() + 120
        while True:
            try:
                self.kicad = KiCad(socket_path=f'ipc://{self.bed.dir}/tmp/kicad/api.sock', timeout_ms=60000)
                from kipy.proto.common.types import FrameType
                self.kicad.open_editor(FrameType.FT_PCB_EDITOR)
                self.board = self.kicad.get_board()
                self.board.convert() if hasattr(self.board, 'convert') and self.board.is_read_only() else None
                break
            except (ApiError, ConnectionError):
                if time.time() > end:
                    raise
                time.sleep(1)
        self.part = self.board.get_footprints()[0].id

    def runs(self, pid):
        try:
            with open(f'/proc/{pid}/cmdline') as f:
                return f'{bed.PREFIX}/bin/kicad\0{self.bed.project}' in f.read()
        except OSError:
            return False

    def edit(self, n):
        f = self.board.get_items_by_id(self.part)[0]
        f.position = Vector2.from_xy(f.position.x + (100000 if n % 2 else -90000), f.position.y)
        self.board.update_items([f])

    def used(self):
        """(CPU seconds, MB of memory)"""
        with open(f'/proc/{self.pid}/stat') as f:
            t = f.read().rsplit(')', 1)[1].split()
        with open(f'/proc/{self.pid}/status') as f:
            return (int(t[11]) + int(t[12])) / os.sysconf('SC_CLK_TCK'), int(re.search(r'VmRSS:\s+(\d+)', f.read())[1]) / 1024

    def packing(self):
        return bool(glob.glob(f'{self.git}/kicad-compact-*/*'))

    def commits(self):
        """The contents of the states, the newest first: KiCad may give one another title, which makes it another commit"""
        return subprocess.run(['git', f'--git-dir={self.git}', 'log', '--format=%T', 'HEAD'], capture_output=True, text=True, check=True).stdout.split()

    def size(self):
        return sum(os.path.getsize(f) for f in glob.glob(f'{self.git}/objects/**/*', recursive=True) if os.path.isfile(f)) / 1e6

    def whole(self, before):
        """That all states of before are there, in their order, and can be read"""
        for _ in range(3):  # a commit that is being written looks like a missing one
            time.sleep(3)
            now = self.commits()
            r = subprocess.run(['git', f'--git-dir={self.git}', 'fsck', '--full', '--no-dangling'], capture_output=True, text=True)
            if not r.returncode:
                break
        return now[len(now) - len(before):] == before and not r.returncode and 'missing' not in r.stdout + r.stderr, f'{len(before)} before, {len(now)} now; fsck {r.returncode} {(r.stdout + r.stderr)[-300:]}'


s = Scene(f'{source}/video.kicad_pro')
try:
    begun, (cpu, _), n, packed, minute = time.time(), s.used(), 0, 0, 0
    first = cpu
    while time.time() - begun < a.minutes * 60:
        turn = time.time()
        s.edit(n)
        n += 1
        while time.time() - turn < a.every:
            packed += 0.2 * s.packing()
            time.sleep(0.2)
        if time.time() - begun >= 60 * (minute + 1):
            minute += 1
            now, memory = s.used()
            print(f'  minute {minute}: {now - cpu:.0f} s CPU, {memory:.0f} MB; {len(s.commits())} states, history {s.size():.0f} MB, {len(glob.glob(s.git + "/objects/pack/*.pack"))} packs, packing {packed:.0f} s so far', flush=True)
            cpu = now
            if a.heap:
                with open(f'{s.bed.dir}/kicad.log', errors='replace') as f:
                    print('    ' + next((line.strip() for line in reversed(f.readlines()) if line.startswith('HEAP')), 'no account yet'), flush=True)
    ok(f'{n} edits in {a.minutes:g} min: {s.used()[0] - first:.0f} s CPU in all, packing for {packed:.0f} s', packed < 15 * a.minutes)
    known = s.commits()
    ok('all states are there', len(known) >= n * 0.8, f'{len(known)} of {n}')
    ok('  and whole', *s.whole(known))
    for k in range(a.kills):
        end = time.time() + 400
        while not s.packing() and time.time() < end:  # looks every few ms, as it is soon over
            s.edit(n)
            n += 1
            turn = time.time()
            while not s.packing() and time.time() - turn < 1.5:
                time.sleep(0.005)
        time.sleep(dice.choice((0, 0, 0.1, 0.3, 0.6, 1, 3)))
        before, was = s.commits(), s.packing()
        os.kill(s.pid, signal.SIGKILL)
        time.sleep(1)
        ok(f'killed {"in the middle of packing" if was else "just after packing"}: nothing is missing', *s.whole(before))
        s.again()
        s.edit(n)
        n += 1
        time.sleep(6)
        ok('  nor when it goes on', *s.whole(before))
    if not a.no_close:
        s.bed.down()
        s = Scene(f'{source}/video.kicad_pro', limit=12_000_000)
        while s.size() < 16 or len(s.commits()) < 8:
            s.edit(n)
            n += 1
            time.sleep(4)
        time.sleep(5)
        before, size, begun = s.commits(), s.size(), time.time()
        for title in 'PCB Editor', 'KiCad 11':
            s.bed._ask(s.bed._find(title), '_NET_CLOSE_WINDOW')
            time.sleep(1.5)
        while s.runs(s.pid) and time.time() - begun < 300:
            time.sleep(0.2)
        ok(f'closed with a history of {size:.0f} MB, over its limit of 12: ended after {time.time() - begun:.0f} s, {s.size():.0f} MB', not s.runs(s.pid))
        ok('  all states are there', *s.whole(before))
        # With many states above a small limit all is packed anew, which takes long, and then trimmed, unless they press Cancel
        s.bed.down()
        s = Scene(f'{source}/video.kicad_pro', limit=2_000_000)
        s.edit(0)
        time.sleep(6)
        os.kill(s.pid, signal.SIGKILL)
        time.sleep(1)
        with open(s.bed.project.replace('.kicad_pro', '.kicad_pcb'), 'rb') as f:
            content = f.read()
        fed = subprocess.Popen(['git', f'--git-dir={s.git}', 'fast-import', '--quiet', '--force'], stdin=subprocess.PIPE)
        branch = subprocess.run(['git', f'--git-dir={s.git}', 'symbolic-ref', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
        tip = subprocess.run(['git', f'--git-dir={s.git}', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
        for k in range(120):
            content = content[:-3] + b'\n' + content[-3:]
            fed.stdin.write(f'commit {branch}\ncommitter KiCad <noreply@kicad.org> {int(time.time())} +0000\ndata 8\nAutosave\n'.encode() + (f'from {tip}\n'.encode() if not k else b'') +
                            f'M 100644 inline video.kicad_pcb\ndata {len(content)}\n'.encode() + content + b'\n')
        fed.stdin.close()
        ok('120 states more put in', not fed.wait() and len(s.commits()) > 120, len(s.commits()))
        # As if each had been saved, or KiCad asks whether the unsaved work is wanted
        with open(s.bed.project.replace('.kicad_pro', '.kicad_pcb'), 'wb') as f:
            f.write(content)
        for tag in subprocess.run(['git', f'--git-dir={s.git}', 'tag', '-l', 'Last_Save_*'], capture_output=True, text=True, check=True).stdout.split():
            subprocess.run(['git', f'--git-dir={s.git}', 'tag', '-f', tag, 'HEAD'], check=True, capture_output=True)
        s.again()
        s.edit(1)
        time.sleep(8)
        before, begun = s.commits(), time.time()
        for title in 'PCB Editor', 'KiCad 11':
            s.bed._ask(s.bed._find(title), '_NET_CLOSE_WINDOW')
            time.sleep(1.5)
        s.bed.wait(lambda: any('Local History' in w[0] for w in s.bed.windows()), 'the window of the packing', 60)
        time.sleep(2)
        s.bed.shot(f'{tempfile.gettempdir()}/history-window.png')
        asked = time.time()
        while s.runs(s.pid) and time.time() - asked < 300:
            if any('Local History' in w[0] for w in s.bed.windows()):
                s.bed.key('Escape', 'Local History')
            time.sleep(1)
        ok(f'Cancel pressed {asked - begun:.0f} s after the closing: ended {time.time() - asked:.0f} s later', not s.runs(s.pid))
        ok('  all states are there, none trimmed', *s.whole(before))
finally:
    s.bed.down()
    shutil.rmtree(scratch, ignore_errors=True)
import support  # noqa: E402
sys.exit(bool(support.failed))
