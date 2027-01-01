#!/usr/bin/python3
"""What a KiCad takes in memory: when it has a project open, and what each kind of an agent's work adds to that.

    agent-loop/memory_test.py PROJECT.kicad_pro [--window] [--libraries] [--work move,laid,...] [--times 50] [--batches 4] [--out DIR]

KiCad ($KICAD_AGENT_PREFIX) opens a copy, without a window or in a bed (--window: both editors, each edit saved as by default); --libraries: with all stock
libraries in its tables, as KiCad has it for a person who changed nothing. Then each kind of work (WORK below) in turn, in --batches of --times; after each a
line: MB resident, in use on the heap, free by malloc's account (whether or not the system has the pages back: the resident size tells), the time it took, and
KB in use for each time. A kind that levels off shows it by its last batches. HEAP_TRIM=1: has the free memory given back before each line. --pings: another
client asks all the time, and the line says how long the answers took. What malloc_trim cost is told where it ran.
--out: what holds the heap, a file for each line, for files/heapnames.py. The stacks are samples (files/heapprof.c): some percent off for what is over 20 MB.
"""
import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('project')
p.add_argument('--window', action='store_true')
p.add_argument('--libraries', action='store_true')
p.add_argument('--work', default='')
p.add_argument('--times', type=int, default=50)
p.add_argument('--batches', type=int, default=4)
p.add_argument('--out')
p.add_argument('--pings', action='store_true')
a = p.parse_args()
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [f'{HERE}/kicad', HERE]
scratch = tempfile.mkdtemp(prefix='memory-')
out = os.path.abspath(a.out or f'{scratch}/out')
os.makedirs(out, exist_ok=True)
if a.window:
    os.environ['KICAD_BED_AUTOSAVE'] = '1'
from support import Headless, bed  # noqa: E402  first: it finds kipy
from kipy import KiCad  # noqa: E402
from kipy.board_types import Track  # noqa: E402
from kipy.errors import ApiError, ConnectionError  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.proto.board.board_types_pb2 import BoardLayer  # noqa: E402
from kipy.proto.common.types import DocumentType, KIID  # noqa: E402
from kipy.proto.common.types.base_types_pb2 import FrameType  # noqa: E402
import uuid  # noqa: E402

subprocess.run(['cc', '-shared', '-fPIC', '-O2', '-o', f'{scratch}/heap.so', f'{HERE}/files/heapprof.c', '-lpthread', '-lm', '-ldl'], check=True)
os.environ['HEAP_OUT'] = scratch
if a.window:  # KiCad alone gets it, not what else the bed starts
    plain_start = bed.Bed.start

    def start(self, *command):
        if command[0].endswith('/kicad'):
            command = 'env', f'LD_PRELOAD={scratch}/heap.so', *command
        return plain_start(self, *command)

    bed.Bed.start = start
else:
    os.environ['LD_PRELOAD'] = f'{scratch}/heap.so'


class Scene:
    """The open project: .pid, .board, .schematic, .env for kc"""

    def __init__(self):
        self.since, self.gaps, self.over = time.time(), [], False
        if a.window:
            self.bed = bed.Bed.up(a.project, f'mem{os.getpid()}', bare=True, every_library=a.libraries)
            self.project, self.env, socket = self.bed.project, self.bed.env(), f'{self.bed.dir}/tmp/kicad/api.sock'
            self.pid = next(int(d) for d in os.listdir('/proc') if d.isdigit() and self.runs(d))
            self.kicad = KiCad(socket_path=f'ipc://{socket}', timeout_ms=300000)
            self.tell('project manager')
            for frame in FrameType.FT_SCHEMATIC_EDITOR, FrameType.FT_PCB_EDITOR:
                self.patiently(lambda: self.kicad.open_editor(frame))
                self.settled()
                self.tell(FrameType.Name(frame)[3:].lower())
        else:
            if a.libraries:
                plain = bed.settings
                bed.settings = lambda directory, version, project, _: plain(directory, version, project, True)
            self.head = Headless(a.project, None)
            self.project, self.pid, self.kicad = self.head.project, self.head.process.pid, self.head.kicad
            self.kicad.close()
            self.kicad = KiCad(socket_path=f'ipc://{self.head.scratch}/api.sock', timeout_ms=300000)
            self.head.kicad = self.kicad
            self.env = dict(self.head.env, KICAD_API_SOCKET=f'ipc://{self.head.scratch}/api.sock')
            self.tell('server')
            self.kicad.open_document(self.head.schematic, DocumentType.DOCTYPE_SCHEMATIC)
            self.tell('schematic')
            self.kicad.open_document(self.head.board, DocumentType.DOCTYPE_PCB)
            self.tell('board')
        self.env.pop('LD_PRELOAD', None)
        self.socket = self.kicad._client._socket_path
        if a.pings:
            threading.Thread(target=self.pinged, daemon=True).start()
        self.board, self.schematic = self.kicad.get_board(), self.kicad.get_schematic()
        # A part with two pads: what an edit of it changes is little
        parts = sorted(self.board.get_footprints(), key=lambda f: (len(f.definition.pads) != 2, f.reference_field.text.value))
        self.part, self.symbol, self.n = parts[0].id, None, 0
        box = [f.position for f in parts]
        self.corner = max(p.x for p in box) + 40_000_000, min(p.y for p in box)

    def runs(self, pid):
        try:
            with open(f'/proc/{pid}/cmdline') as f:
                return f'{bed.PREFIX}/bin/kicad\0{self.bed.project}' in f.read()
        except OSError:
            return False

    def patiently(self, call):
        end = time.time() + 300
        while True:
            try:
                return call()
            except (ApiError, ConnectionError):
                if time.time() > end:
                    raise
                time.sleep(0.5)

    def settled(self):
        """Until its size has stood still for 6 s: libraries load in the background"""
        last, since, end = self.resident(), time.time(), time.time() + 400
        while time.time() - since < 6 and time.time() < end:
            time.sleep(0.5)
            if abs(self.resident() - last) > 3:
                last, since = self.resident(), time.time()

    def resident(self):
        with open(f'/proc/{self.pid}/status') as f:
            return int(re.search(r'VmRSS:\s+(\d+)', f.read())[1]) / 1024

    def tell(self, what, times=0, before=None):
        """A line, and the account under its name in `out`. Returns the bytes in use"""
        quiet, self.gaps = sorted(self.gaps), []
        os.kill(self.pid, signal.SIGRTMIN + 7)
        end = time.time() + 120
        while not (found := [f for f in os.listdir(scratch) if re.fullmatch(rf'{self.pid}-\d+', f)]):
            if time.time() > end:
                raise TimeoutError('no account of the heap')
            time.sleep(0.05)
        shutil.move(f'{scratch}/{found[0]}', f'{out}/{what.replace(" ", "-")}')
        with open(f'{out}/{what.replace(" ", "-")}') as f:
            use, held, mapped, arenas, trims, longest, all_, main, any_ = (int(x) for x in f.readline().split()[1:])
        each = f'{(use + mapped - before) / 1024 / times:9.0f} KB each' if times else ''
        self.since, took = time.time(), time.time() - self.since
        print(f'{what:24} {self.resident():6.0f} MB resident  {(use + mapped) >> 20:5} in use  {held >> 20:5} held free  {arenas:3} arenas  {took:4.0f} s {each}', flush=True)
        if trims:
            print(f'    given back {trims} times so far, {longest / 1000:.1f} ms at most, {all_ / 1000 / trims:.1f} on average; meanwhile the main thread waited for memory {main / 1000:.1f} ms at most, any {any_ / 1000:.1f}', flush=True)
        if quiet:
            print(f'    {len(quiet)} pings beside it: half within {quiet[len(quiet) // 2] * 1000:.1f} ms, 99 % within {quiet[len(quiet) * 99 // 100] * 1000:.0f}, the longest {" ".join(f"{g * 1000:.0f}" for g in quiet[-5:])}', flush=True)
        self.gaps = []  # the account itself holds KiCad up
        return use + mapped

    def pinged(self):
        """Another client that asks all the time: how long each answer takes, which comes from the main thread"""
        other = KiCad(socket_path=self.socket, client_name='pings', timeout_ms=300000)
        while not self.over:
            t = time.time()
            try:
                other.ping()
            except (ApiError, ConnectionError):
                continue
            self.gaps.append(time.time() - t)
            time.sleep(0.002)

    def kc(self, *arguments, text=None):
        r = subprocess.run([bed.SKILL, '-p', self.project, *arguments], env=self.env, input=text, capture_output=True, text=True)
        if r.returncode not in (0, 1) or 'Traceback' in r.stderr:
            raise RuntimeError(f'kc {arguments}: {(r.stdout + r.stderr)[-1500:]}')
        return r.stdout

    # The kinds of work: each function does one time

    def moved(self, fill):
        f = self.board.get_items_by_id(self.part)[0]
        f.position = Vector2.from_xy(f.position.x + (100000 if self.n % 2 else -100000), f.position.y)
        self.sent([self.board.update_command([f])], fill)

    def sent(self, edits, fill):
        answer = self.board.apply_edits(edits, 'Memory test', refill_zones=fill)
        if not answer.changed:
            raise RuntimeError(f'nothing changed: {answer}')

    def laid(self, fill=False):
        """20 tracks beside the board, or the last 20 taken up"""
        if self.n % 2:
            self.sent([self.board.remove_command([t.id for t in self.tracks])], fill)
            return
        self.tracks = []
        for k in range(20):
            t = Track()
            t.proto.id.CopyFrom(KIID(value=str(uuid.uuid4())))
            t.start, t.end = (Vector2.from_xy(self.corner[0] + d, self.corner[1] + k * 1_000_000) for d in (0, 5_000_000))
            t.width, t.layer = 200000, BoardLayer.BL_F_Cu
            self.tracks.append(t)
        self.sent([self.board.create_command(self.tracks)], fill)

    def symbol_moved(self):
        root = self.schematic.for_sheet(next(iter(self.schematic.iter_sheets())))
        if not self.symbol:
            self.symbol = next(s for sheet in self.schematic.iter_sheets() for s in self.schematic.for_sheet(sheet).get_symbols()).id
            self.on = next(self.schematic.for_sheet(sheet) for sheet in self.schematic.iter_sheets()
                           if any(s.id == self.symbol for s in self.schematic.for_sheet(sheet).get_symbols()))
        s = next(s for s in (self.on or root).get_symbols() if s.id == self.symbol)
        s.position = Vector2.from_xy(s.position.x, s.position.y + (2540000 if self.n % 2 else -2540000))
        self.schematic.apply_edits([self.on.update_command([s])], 'Memory test')


WORK = {
    'read': lambda s: (s.board.get_footprints(), s.board.get_tracks(), s.board.get_zones()),
    'move': lambda s: s.moved(False),
    'move-fill': lambda s: s.moved(True),
    'tracks': lambda s: s.laid(),
    'tracks-fill': lambda s: s.laid(True),
    'fill': lambda s: s.board.refill_zones(poll_interval_seconds=0.05, max_poll_seconds=300),
    'save': lambda s: (s.moved(False), s.board.save()),
    'text': lambda s: s.board.get_as_string(),
    'drc': lambda s: s.board.run_drc(report_only=True),
    'erc': lambda s: s.schematic.run_erc(report_only=True),
    'symbol': lambda s: s.symbol_moved(),
    'sync': lambda s: s.kc('sync', '--dry'),
    'look': lambda s: s.kc('look', *[f.reference_field.text.value for f in s.board.get_items_by_id(s.part)]),
    'look-all': lambda s: s.kc('look', '--all'),
    'rest': lambda s: time.sleep(0.5),
    'trim': lambda s: (os.kill(s.pid, signal.SIGRTMIN + 8), time.sleep(0.5)),  # with the heap as it is, KiCad at rest
    'undo': lambda s: (s.bed.key('ctrl+z', 'PCB Editor'), time.sleep(0.3), s.kicad.ping()),  # with --window
}

scene = None
try:
    scene = Scene()
    for kind in filter(None, a.work.split(',')):
        kind, _, times = kind.partition(':')
        times = int(times or a.times)
        WORK[kind](scene)  # what the first one keeps for good is no growth
        scene.n += 1
        used = scene.tell(f'{kind} 1')
        for batch in range(1, a.batches + 1):
            begun = time.time()
            for _ in range(times):
                scene.patiently(lambda: WORK[kind](scene)) if a.window else WORK[kind](scene)
                scene.n += 1
            used = scene.tell(f'{kind} {1 + batch * times}', times, used)
finally:
    if scene:
        scene.over = True
        time.sleep(0.5)  # the last ping
    if scene and a.window:
        scene.bed.down()
    elif scene:
        os.environ.pop('LD_PRELOAD', None)
        scene.head.__exit__(None, None, None)
    shutil.rmtree(scratch, ignore_errors=True)
