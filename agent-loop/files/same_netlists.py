#!/usr/bin/env python3
"""Do two builds of KiCad make the same nets of a schematic? For merges: what connects is not to change unnoticed.

    agent-loop/files/same_netlists.py OLD NEW DIRECTORY... [--jobs 4]

OLD and NEW are installed KiCads. Of each project with a schematic below the DIRECTORYs both export the netlist from a copy;
what they tell of the file, the time and themselves is left out. Shows how a different one differs. Exit code 1 if one is, or if
only one of the builds can export it.
"""
import argparse
import difflib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

arguments = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
arguments.add_argument('old')
arguments.add_argument('new')
arguments.add_argument('directories', nargs='+', type=Path)
arguments.add_argument('--jobs', default=4, type=int)
A = arguments.parse_args()


def netlist(prefix, sheet):
    """Its lines, or None if it can't be exported"""
    with tempfile.TemporaryDirectory(prefix='netlist-', dir='/tmp') as d:
        shutil.copytree(sheet.parent, f'{d}/project', symlinks=True)
        subprocess.run([f'{prefix}/bin/kicad-cli', 'sch', 'export', 'netlist', '-o', f'{d}/out.net', f'{d}/project/{sheet.name}'],
                       capture_output=True, timeout=600, env=dict(os.environ, KICAD_CONFIG_HOME=f'{d}/config', XDG_DATA_HOME=f'{d}/data'))
        if not os.path.exists(f'{d}/out.net'):
            return None
        return [line for line in Path(f'{d}/out.net').read_text().replace(d, '').splitlines()
                if not re.match(r'\s*\((source|date|tool) ', line)]


sheets = sorted({p.with_suffix('.kicad_sch') for d in A.directories for p in d.rglob('*.kicad_pro') if p.with_suffix('.kicad_sch').exists()})
bad = 0
with ThreadPoolExecutor(A.jobs) as pool:
    for sheet, old, new in zip(sheets, pool.map(lambda s: netlist(A.old, s), sheets), pool.map(lambda s: netlist(A.new, s), sheets)):
        bad += old != new
        print(f'{"not exported" if old is None and new is None else "same" if old == new else "DIFFERENT":12} {len(old or [])} lines  {sheet}', flush=True)
        if old != new:
            print('\n'.join(list(difflib.unified_diff(old or [], new or [], 'old', 'new', lineterm='', n=1))[:40]))
print(f'{len(sheets)} schematics, {bad} differ')
sys.exit(bad > 0)
