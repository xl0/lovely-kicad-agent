#!/usr/bin/env python3
"""Files changed outside while KiCad has them open, edits saved by themselves, conflicts, crashes, full disks.

    skills/kicad/.venv/bin/python agent-loop/files_test.py PREFIX [--source TREE] [--only NAME,...] [--jobs N] [--seed N]
                                                           [--keep]

PREFIX is an installed KiCad (dist/lovely-kicad). The scenarios are the functions of files/scenarios.py. Each opens KiCad's windows
in a bed of its own (bed.py), on a scratch copy of one of KiCad's demos. The Python bindings are generated from the
api/proto of the KiCad source TREE, and files/preload.c is compiled, both into the scratch directory. A line per scenario;
what it checked follows if it failed. Those that need another branch are skipped on a build without it.
"""
import argparse
import ast
import atexit
import os
import re
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HERE = REPO / 'agent-loop/files'
MINUTES = 15                                                    # the longest a scenario may take

arguments = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
arguments.add_argument('prefix')
arguments.add_argument('--source', default=REPO / 'kicad', type=Path, help='the tree PREFIX was built from (default kicad)')
arguments.add_argument('--only', default='', help='names of scenarios')
arguments.add_argument('--jobs', default=3, type=int, help='scenarios at a time (default 3)')
arguments.add_argument('--seed', default=1, type=int, help='of the random scenarios (default 1)')
arguments.add_argument('--keep', action='store_true', help='leave the scratch directory, with logs and screenshots')
A = arguments.parse_args()
PREFIX = os.path.abspath(A.prefix)
SCRATCH = Path(tempfile.mkdtemp(prefix='files-', dir='/tmp'))   # short: socket paths have a limit
ENV = dict(os.environ, KICAD_AGENT_PREFIX=PREFIX, KICAD_BEDS=str(SCRATCH / 'b'), FILES_SCRATCH=str(SCRATCH), FILES_SEED=str(A.seed),
           PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=f'{SCRATCH}/py:{REPO}/agent-loop:{sysconfig.get_path("purelib")}')


def clean():
    subprocess.run(['python3', REPO / 'agent-loop/bed.py', 'down', '--all'], env=ENV, capture_output=True)
    print('left in', SCRATCH) if A.keep else shutil.rmtree(SCRATCH, ignore_errors=True)


def bindings():
    """kipy with the messages of the source tree"""
    shutil.copytree(REPO / 'kicad-python/kipy', SCRATCH / 'py/kipy', ignore=shutil.ignore_patterns('*_pb2.py*', '__pycache__'))
    out, src = SCRATCH / 'py/kipy/proto', A.source.resolve() / 'api/proto'
    subprocess.run(['protoc', f'-I{src}', f'--python_out={out}', *map(str, src.rglob('*.proto'))], check=True)
    # protoc's imports are absolute from the proto root
    own = '|'.join(sorted(p.name for p in src.iterdir() if p.is_dir()))
    for f in out.rglob('*_pb2.py'):
        f.write_text(re.sub(rf'^from ((?:{own})[\w.]*) import', r'from kipy.proto.\1 import', f.read_text(), flags=re.M))


def scenarios():
    """{name: decorators}, without importing what needs the bindings"""
    return {f.name: [ast.unparse(d) for d in f.decorator_list] for f in ast.parse((HERE / 'scenarios.py').read_text()).body
            if isinstance(f, ast.FunctionDef) and any('scenario' in ast.unparse(d) for d in f.decorator_list)}


running = set()


def stop(*_):
    """Without waiting for the scenarios"""
    for process in list(running):
        os.killpg(process.pid, signal.SIGKILL)
    clean()
    os._exit(1)


def run(name):
    """Seconds, and None or what failed"""
    start, log = time.time(), SCRATCH / f'{name}.log'
    with open(log, 'w') as f:
        # The system's python3 has Xlib and PIL, which the bed needs
        process = subprocess.Popen(['python3', HERE / 'scenarios.py', name], env=ENV, stdout=f, stderr=f, start_new_session=True)
        running.add(process)
        try:
            process.wait(MINUTES * 60)
            failed = process.returncode and f'exit code {process.returncode}'
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            subprocess.run(['python3', REPO / 'agent-loop/bed.py', 'down', name], env=ENV, capture_output=True)
            failed = f'not done after {MINUTES} minutes'
        running.discard(process)
    seconds = time.time() - start
    print(f'{"FAIL" if failed else "ok  "}  {name:15} {seconds:4.0f} s' + (f'  {failed}' if failed else ''), flush=True)
    if failed:
        print(re.sub('^', '        ', log.read_text().rstrip(), flags=re.M), flush=True)
    return name if failed else None


atexit.register(clean)
signal.signal(signal.SIGTERM, stop)
everything = scenarios()
names = [n for n in A.only.split(',') if n] or [n for n, d in everything.items() if not any('on_request' in x for x in d)]
if unknown := set(names) - set(everything):
    sys.exit(f'no scenario {", ".join(sorted(unknown))}; there are {" ".join(everything)}')
messages = '\n'.join(p.read_text() for p in (A.source / 'api/proto').rglob('*.proto'))
if 'message ConvertDocument' not in messages:
    sys.exit(f'{A.source} has no live files')
for name in list(names):
    if any("needs='live'" in d for d in everything[name]) and 'message UndoCommit' not in messages:
        print(f'skip  {name:15}  needs the branch live, which {A.source} is without')
        names.remove(name)
bindings()
subprocess.run(['cc', '-O1', '-shared', '-fPIC', '-o', SCRATCH / 'preload.so', HERE / 'preload.c', '-ldl'], check=True)
with ThreadPoolExecutor(A.jobs) as pool:
    failed = [n for n in pool.map(run, names) if n]
print(f'failed: {", ".join(failed)}' if failed else f'all {len(names)} passed')
sys.exit(bool(failed))
