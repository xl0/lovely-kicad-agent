#!/usr/bin/env python3
"""Do two builds of KiCad write the same files? For changes to how KiCad saves that must not change what it saves.

    agent-loop/files/same_bytes.py OLD NEW DIRECTORY... [--jobs 6]

OLD and NEW are installed KiCads. Every board, sheet, footprint and symbol library below the DIRECTORYs is copied to a scratch
directory and saved by OLD once, which gives items without a UUID one. Then OLD and NEW each load and save that, and their files
are compared. Files that OLD can't load, or saves differently each time, are only counted. Drawing sheets are left out:
kicad-cli can't save them. Exit code 1 if a file differs.
"""
import argparse
import collections
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

COMMANDS = {'.kicad_pcb': 'pcb', '.kicad_sch': 'sch', '.kicad_mod': 'fp', '.kicad_sym': 'sym'}

arguments = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
arguments.add_argument('old')
arguments.add_argument('new')
arguments.add_argument('directories', nargs='+', type=Path)
arguments.add_argument('--jobs', default=6, type=int)
A = arguments.parse_args()


def saved(prefix, content, original, scratch):
    """What the build makes of the content, None if it can't load it. Beside it is what the original had beside it."""
    d = Path(tempfile.mkdtemp(dir=scratch))
    beside = d / ('lib.pretty' if original.suffix == '.kicad_mod' else 'project')
    beside.mkdir()
    if original.suffix != '.kicad_mod':
        for other in original.parent.iterdir():
            # No links: a build may write any of them
            if other.is_file() and other.suffix != '.kicad_pcb' and (other.suffix.startswith('.kicad_') or other.name.endswith('-lib-table')):
                shutil.copy(other, beside)
    target = beside / original.name
    target.write_bytes(content)
    try:
        r = subprocess.run([f'{prefix}/bin/kicad-cli', COMMANDS[original.suffix], 'upgrade', '--force',
                            str(beside if original.suffix == '.kicad_mod' else target)], capture_output=True, timeout=600,
                           env=dict(os.environ, KICAD_CONFIG_HOME=str(d / 'config'), XDG_DATA_HOME=str(d / 'data')))
        return target.read_bytes() if r.returncode == 0 else None
    except subprocess.TimeoutExpired:
        return None
    finally:
        shutil.rmtree(d)


def compare(original, scratch):
    first = saved(A.old, original.read_bytes(), original, scratch)
    if first is None:
        return 'not loaded', original
    old, new = saved(A.old, first, original, scratch), saved(A.new, first, original, scratch)
    if old is not None and old == new:
        return 'same', original
    if old is None or old != saved(A.old, first, original, scratch):
        return 'never the same', original
    return 'DIFFERENT', original


files = sorted({p for d in A.directories for p in d.rglob('*') if p.suffix in COMMANDS and p.is_file()})
counts = collections.Counter()
with tempfile.TemporaryDirectory(prefix='same-', dir='/tmp') as scratch, ThreadPoolExecutor(A.jobs) as pool:
    for verdict, path in pool.map(lambda p: compare(p, scratch), files):
        counts[verdict, path.suffix] += 1
        if verdict != 'same':
            print(f'{verdict:15} {path}', flush=True)
for (verdict, suffix), n in sorted(counts.items()):
    print(f'{n:5} {suffix:11} {verdict}')
sys.exit(any(verdict == 'DIFFERENT' for verdict, _ in counts))
