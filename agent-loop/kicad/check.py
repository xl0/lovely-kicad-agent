#!/usr/bin/python3
"""Is this KiCad safe to work with? Our fixes and additions, checked on scratch copies of KiCad's demos, side by side.

    check.py [--build DIR] [--project DIR]... [--only WORD...] [--jobs 3] [--list]

DIR of --build: an install as build/build.sh makes them (default dist/lovely-kicad; dist/upstream shows what upstream has wrong).
--project: a directory with a .kicad_pro, or that file, instead of the demos; every check runs on each. --only: the checks with
WORD in their name. Ends with 1 if something failed. Nothing opens a window on your display.
"""
import argparse
import glob
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
DEMOS = f'{REPO}/kicad/demos'
PIC = 'pic_programmer/pic_programmer'
TWICE = 'complex_hierarchy/complex_hierarchy'  # one sheet used twice
# name: (module, function, more arguments, demos)
CHECKS = {
    'unchanged': ('headless', 'unchanged', (False,), [PIC]),
    'unchanged-turned': ('headless', 'unchanged', (True,), [PIC]),
    'every-item': ('headless', 'every_item', (False,), [PIC]),
    'every-item-everything': ('headless', 'every_item', (True,), [PIC]),
    'sheets': ('headless', 'sheets', (), [PIC, TWICE]),
    'edits': ('headless', 'edits', (), [PIC]),
    'drops': ('headless', 'drops', (), [PIC]),
    'generators': ('headless', 'generators', (), [PIC]),
    'refusals': ('headless', 'refusals', (), [PIC]),
    'copies': ('headless', 'copies', (), [PIC]),
    'zones': ('headless', 'zones', (), [PIC]),
    'stackup': ('headless', 'stackup', (), [PIC]),
    'requests': ('headless', 'requests', (), [PIC]),
    'symbols': ('headless', 'symbols', (), [PIC, TWICE]),
    'library-warnings': ('headless', 'library_warnings', (), [PIC]),
    'damaged': ('headless', 'damaged', (), [PIC]),
    'upgrade': ('headless', 'upgrade', (), [PIC, TWICE]),
    'upgrade-at-once': ('headless', 'upgrade_at_once', (), [TWICE, 'cm5_minima/CM5_MINIMA_3']),
    'upgrade-many': ('headless', 'upgrade_many', (), [PIC]),
    'upgrade-old': ('headless', 'upgrade_old', (), [PIC]),
    'libraries': ('headless', 'libraries', (), [PIC]),
    'zone-priority': ('zone_priority', 'zones', (), [PIC]),
    'library-footprints': ('headless', 'library_footprints', (), [PIC]),
    'first-library-requests': ('headless', 'first_library_requests', (), [PIC]),
    'library-memory': ('memory', 'libraries', (), [PIC]),
    'memory-given-back': ('memory', 'given_back', (), ['video/video']),
    'window-undo-fills': ('memory', 'undo_fills', (), ['cm5_minima/CM5_MINIMA_3']),
    'window-undo-fills-dropped': ('memory', 'undo_fills_dropped', (), ['cm5_minima/CM5_MINIMA_3']),
    'window-undo-rings': ('memory', 'undo_rings', (), ['stickhub/StickHub', 'cm5_minima/CM5_MINIMA_3']),
    'window-undo-teardrops': ('memory', 'undo_teardrops', (), ['royalblue54L_feather/RoyalBlue54L-Feather']),
    'window-undo-limit': ('memory', 'undo_limit', (), [PIC]),
    'window-footprints-on-demand': ('memory', 'footprints_on_demand', (), [PIC]),
    'library-update-symbols': ('library_update', 'updated_symbols', (), [TWICE]),
    'library-update-pins': ('library_update', 'moved_pin', (), [TWICE]),
    'library-update-variants': ('library_update', 'variants', (), [TWICE]),
    'library-update-footprints': ('library_update', 'updated_footprints', (), [TWICE]),
    'library-update-pads': ('library_update', 'moved_pad', (), [TWICE]),
    'library-update-nets': ('library_update_small', 'net_changes', (), [PIC]),
    'library-update-all-of-it': ('library_update_small', 'all_of_it', (), [PIC]),
    'library-update-alternates': ('library_update_small', 'alternates', (), [PIC]),
    'library-update-copper': ('library_update_small', 'board_copper', (), [PIC]),
    'new-project': ('headless', 'new_project', (), [PIC]),
    'window-undo-board': ('windows', 'undo_board', (), [PIC]),
    'window-undo-schematic': ('windows', 'undo_schematic', (), [PIC]),
    'window-copies': ('windows', 'copies', (), [PIC]),
    'window-drops': ('windows', 'drops_window', (), [PIC]),
    'window-dialogs': ('windows', 'dialogs', (), [PIC]),
    'window-libraries': ('windows', 'libraries', (), [PIC]),
    'window-library-footprints': ('windows', 'library_footprints', (), [PIC]),
    'window-library-update': ('library_update', 'update_window', (), [TWICE]),
    'window-library-update-mixed': ('library_update_small', 'mixed_window', (), [PIC]),
    'window-library-memory': ('memory', 'libraries_window', (), [PIC]),
    'window-new-sheet': ('windows', 'new_sheet_window', (), [PIC]),
    'window-fills': ('windows', 'fills', (), [PIC]),
    'window-undo-generator': ('windows', 'undo_generator', (), [PIC]),
    'window-undo-tuned': ('windows', 'undo_tuned', (), [PIC]),
    'window-undo-footprint': ('windows', 'undo_footprint', (), [PIC]),
    'window-drc': ('windows', 'during_drc', (), [PIC]),
    'window-opengl': ('windows', 'opengl', (), [PIC]),
    'window-editors': ('windows', 'editors', (), [PIC]),
    'window-library-editors': ('windows', 'library_editors', (), [PIC]),
    'window-focus-notes': ('focus', 'table', ('notes',), [PIC]),
    'window-focus-editor': ('focus', 'table', ('schematic',), [PIC]),
    'window-focus-minimised': ('focus', 'table', ('minimised',), [PIC]),
    'window-focus-untouched': ('focus', 'untouched', (), [PIC]),
    'window-activity': ('focus', 'activity', (), [PIC]),
    'window-focus-fills': ('focus', 'fills', (), ['cm5_minima/CM5_MINIMA_3']),
    'window-selected': ('drawing', 'selected', (), [PIC]),
    'window-removed-text': ('drawing', 'text_of_a_removed', (), [PIC]),
    'window-undone-fill': ('drawing', 'undone_fill', (), ['stickhub/StickHub']),
    'window-hit': ('drawing', 'hit', (), [PIC]),
    'window-moving': ('race', 'while_moving', (), [PIC]),
    'window-points': ('race', 'points_follow', (), [PIC]),
    'window-nested-groups': ('race', 'nested', (), [PIC]),
    'window-chance': ('race', 'chance', (range(10),), [PIC]),
    'window-busy-board-1': ('busy', 'tools', ('PCB Editor', 0), [PIC]),
    'window-busy-board-2': ('busy', 'tools', ('PCB Editor', 1), [PIC]),
    'window-busy-schematic-1': ('busy', 'tools', ('Schematic Editor', 0), [PIC]),
    'window-busy-schematic-2': ('busy', 'tools', ('Schematic Editor', 1), [PIC]),
    'window-busy-drawn-board': ('busy', 'drawn', ('PCB Editor',), [PIC]),
    'window-busy-drawn-schematic': ('busy', 'drawn', ('Schematic Editor',), [PIC]),
    'window-busy-late-board': ('busy', 'late', ('PCB Editor',), [PIC]),
    'window-busy-late-schematic': ('busy', 'late', ('Schematic Editor',), [PIC]),
    'window-busy-late-no-warp': ('busy', 'late_without_warp', ('PCB Editor',), [PIC]),
    'window-busy-quick-board': ('busy', 'quick', ('PCB Editor',), [PIC]),
    'window-busy-quick-schematic': ('busy', 'quick', ('Schematic Editor',), [PIC]),
    'window-busy-quick-no-warp': ('busy', 'quick_without_warp', ('PCB Editor',), [PIC]),
    'window-busy-slow-board': ('busy', 'slow', ('PCB Editor',), [PIC]),
    'window-busy-slow-schematic': ('busy', 'slow', ('Schematic Editor',), [PIC]),
    'window-busy-slow-no-warp': ('busy', 'slow_without_warp', ('PCB Editor',), [PIC]),
    'window-busy-symbol-editor': ('busy', 'symbol_editor', (), [PIC]),
    'window-busy-waits': ('busy', 'waits', ('PCB Editor',), [PIC]),
    'window-busy-box-board': ('busy', 'in_a_box', ('PCB Editor',), [PIC]),
    'window-busy-box-schematic': ('busy', 'in_a_box', ('Schematic Editor',), [PIC]),
    'window-busy-notice': ('busy', 'notice', ('PCB Editor',), [PIC]),
    'window-busy-freed-board': ('busy', 'freed', ('PCB Editor',), [PIC]),
    'window-busy-freed-schematic': ('busy', 'freed', ('Schematic Editor',), [PIC]),
    'window-busy-chance-board': ('busy', 'chance', ('PCB Editor',), [PIC]),
    'window-busy-chance-schematic': ('busy', 'chance', ('Schematic Editor',), [PIC]),
}


def project(path):
    if os.path.isdir(path):
        found = sorted(glob.glob(f'{glob.escape(path)}/*.kicad_pro'))
        if len(found) != 1:
            sys.exit(f'{path}: {len(found)} .kicad_pro files, name one')
        path = found[0]
    return os.path.abspath(path)


def run(job, build):
    name, path = job
    start = time.time()
    try:
        r = subprocess.run([sys.executable, __file__, '--one', name, path], capture_output=True, text=True, timeout=400,
                           env=dict(os.environ, KICAD_AGENT_PREFIX=build))
        failed, text = r.returncode != 0, r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        failed, text = True, (e.stdout or b'').decode() + 'FAIL  took more than 400 s\n'
    title = f'{name}, {os.path.basename(path).removesuffix(".kicad_pro")}'
    print(f'== {title}  {time.time() - start:.0f} s{"  FAILED" if failed else ""}\n{text}', end='', flush=True)
    return failed


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--build', default=f'{REPO}/dist/lovely-kicad')
    p.add_argument('--project', action='append')
    p.add_argument('--only', action='extend', nargs='+')
    p.add_argument('--jobs', type=int, default=3)
    p.add_argument('--list', action='store_true')
    p.add_argument('--one', nargs=2, help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.one:
        module, function, more, _ = CHECKS[a.one[0]]
        import support
        support.part(getattr(__import__(module), function), a.one[1], *more)
        sys.exit(bool(support.failed))
    names = [n for n in CHECKS if not a.only or any(w in n for w in a.only)]
    if a.list:
        for n in names:
            print(f'{n:18} {getattr(__import__(CHECKS[n][0]), CHECKS[n][1]).__doc__.splitlines()[0]}')
        return
    build = os.path.abspath(a.build)
    if not os.path.exists(f'{build}/bin/kicad-cli'):
        sys.exit(f'no KiCad at {build}')
    start = time.time()
    jobs = [(n, path) for n in names for path in map(project, a.project or [f'{DEMOS}/{d}.kicad_pro' for d in CHECKS[n][3]])]
    with ThreadPoolExecutor(a.jobs) as pool:
        failed = [job for job, bad in zip(jobs, pool.map(lambda j: run(j, build), jobs)) if bad]
    print(f'{len(jobs) - len(failed)} of {len(jobs)} checks passed in {time.time() - start:.0f} s')
    sys.exit(bool(failed))


if __name__ == '__main__':
    main()
