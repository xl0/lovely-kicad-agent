#!/usr/bin/env python3
"""Random work in KiCad's two editors while other programs change the files and KiCad is killed: is an edit ever lost?

    agent-loop/files/random_runs.py PREFIX [--seed 1] [--runs 8] [--seconds 90] [--setting NAME] [--kicads 3]
    agent-loop/files/random_runs.py PREFIX --seed 7 [--take 3,8,9] [--without page,view]        # one that failed, again
    agent-loop/files/random_runs.py --seed 7 --plan                                             # only shows the steps

PREFIX is an installed KiCad that has the branch `files` (dist/lovely-kicad): copy it if a build may replace it meanwhile. Run N has the
seed SEED+N, which decides the demo (always a scratch copy), the setting, whether a second KiCad has the project open too, and
every step with its choices and pauses, before KiCad starts. So the same seed does the same steps, and more --seconds only
appends some. What KiCad does between them is up to its timers: a race may need several tries.

SETTINGS below are the four ways to autosave and back up. PLAN has the steps. Everything typed, drawn or written by another
program carries a mark of its own: MINE-... in the editors, OUT-... from outside, with the number of the step. At the end the
questions are answered, everything is saved, the editors are closed, and each mark must be in a file, in the local history, or in
a recovery copy that KiCad kept (*.recovered.*, *-kept-*) or offers. Excused are only
  - edits that had no QUIET seconds without input after them when KiCad was killed: it makes its snapshots in a pause;
    and a drawing sheet or a viewport then, which KiCad writes on closing;
  - what the person gave up: undone, reverted, or answered so in the recovery dialog; a drawing sheet chosen anew;
  - what another program wrote and another one replaced;
  - saved edits, replaced while no KiCad ran, or without a local history: then KiCad keeps only what wasn't saved.
A failure prints the marks, the steps with what came of them, and the command that repeats it. Exit code 1.
"""
import argparse
import glob
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SETTINGS = {
    'default': {},                                                                  # saves after a delay, local history
    'no-autosave': {'system.file_autosave': 0},                                     # local history only
    'zip': {'system.file_autosave': 0, 'auto_backup.format': 1},                    # recovery files next to the project
    'zip-user': {'auto_backup.format': 1, 'auto_backup.location': 1},               # saves; recovery files in the user's directory
}
ALWAYS = {'graphics.canvas_type': 2, 'system.local_history_debounce': 3}            # OpenGL often fails to start in a bed
QUIET = 8                       # Seconds without input after which KiCad has made its snapshot: it looks every 3 s and wants 2 s of them
LONGEST = 75                                                                        # and after these it waits no longer
DEMOS = ('pic_programmer', 'complex_hierarchy')                                     # One sheet; one that is used twice
MARK = re.compile(r'(?:MINE|OUT)-[A-Z]+\d+[a-z]*-')
DOCUMENTS = ('board', 'root', 'sheet')
RECOVERY = 'Auto-Save Recovery'


# ---- the steps, known before KiCad starts

def choices(rng):
    """What another program does to the files at once: [(how, document, way of writing, time stamp)]"""
    found = []
    for document in rng.sample(DOCUMENTS + ('project',), rng.choice((1, 1, 2, 3))):
        found.append((rng.choices(('text', 'original', 'away'), (6, 2, 1))[0], document, rng.choices(('at once', 'slowly'), (3, 1))[0],
                      rng.choices(('now', 'older', 'newer'), (3, 1, 1))[0]))
    return found


# name: (weight, seconds it takes about, its choices). `editor` is that of the board or the schematic
PLAN = {
    'api': (6, 1, lambda rng: {'document': rng.choice(DOCUMENTS)}),
    'hand': (4, 5, lambda rng: {'editor': rng.choice(('board', 'root'))}),
    'outside': (6, 1, lambda rng: {'changes': choices(rng)}),
    'answer': (4, 2, lambda rng: {'editor': rng.choice(('board', 'root')), 'button': rng.choice(('Keep Mine', 'Load the File'))}),
    'save': (2, 1, lambda rng: {'editor': rng.choice(('board', 'root')), 'by': rng.choice(('key', 'api'))}),
    'undo': (1.5, 1, lambda rng: {'editor': rng.choice(('board', 'root'))}),
    'revert': (.5, 5, lambda rng: {'editor': rng.choice(('board', 'root'))}),
    'page': (.8, 7, lambda rng: {'editor': rng.choice(('board', 'root'))}),    # a drawing sheet: kept in the project file
    'view': (.6, 5, lambda rng: {}),                                           # a named viewport: likewise
    'kill': (2, 24, lambda rng: {'rest': rng.choice((0, 2, 9, 9)), 'meanwhile': choices(rng) if rng.random() < .6 else [],
                                        'recovery': rng.choice(('Escape', 'Escape', 'Keep Both', 'Restore Auto-saved', 'Keep Current'))}),
}


def plan(seed, seconds):
    """(demo, name of the setting, second KiCad?, [(name, choices, pause after it)], how the questions at the end are answered)"""
    rng = random.Random(seed)
    demo, setting, two = rng.choice(DEMOS), list(SETTINGS)[seed % 4], rng.random() < .25
    last = {e: rng.choice(('Keep Mine', 'Load the File')) for e in ('board', 'root')}
    # A second KiCad has the project read-only, and which of them has it changes with each kill
    names = [n for n in PLAN if not (two and n in ('page', 'view'))]
    steps, spent = [], 0
    while spent < seconds:
        name = rng.choices(names, [PLAN[n][0] for n in names])[0]
        pause = rng.choice((0, .1, .5, 1.5, 3, 6))
        steps.append((name, ({'who': rng.randrange(2)} if two else {}) | PLAN[name][2](rng), pause))
        spent += PLAN[name][1] + pause
    return demo, setting, two, steps, last


# ---- one run, in a process of its own

def work(a):
    import driver
    from driver import PCB, SCH, TITLE, add_text, project, read
    demo, setting, two, steps, last = plan(a.seed, a.seconds)
    setting = a.setting or setting
    kinds = {'board': PCB, 'root': SCH, 'sheet': SCH}
    pro = project('run', f'{demo}/{demo}')
    d, base = os.path.dirname(pro), pro.removesuffix('.kicad_pro')
    paths = {'board': f'{base}.kicad_pcb', 'root': f'{base}.kicad_sch', 'project': pro,
             'sheet': next(p for p in glob.glob(f'{glob.escape(d)}/*.kicad_sch') if p != f'{base}.kicad_sch')}
    original = {p: read(p) for p in paths.values()}

    mine, theirs, excused, journal, broken = {}, {}, {}, [], []     # mine: {mark: (time, KiCad, step name, editor)}
    inputs = {}                                                     # {KiCad: times at which it was used}
    begin, answers = time.time(), {'recovery': 'Escape'}

    def excuse(marks, why):
        for m in marks:
            excused.setdefault(m, why)

    def marks_in(path):
        with open(path, 'rb') as f:
            return set(MARK.findall(f.read().decode(errors='replace')))

    def project_files():
        """Not the recovery files, the logs or KiCad's own settings"""
        return [p for p in glob.glob(f'{glob.escape(d)}/**/*', recursive=True) if os.path.isfile(p) and '-backups/' not in p
                and not os.path.basename(p).startswith('_autosave-') and not p.endswith(('.kicad_prl', '.lck'))]

    def recovery_files():
        """[(copy, its document)] in both places"""
        found = [(p, p.replace('/_autosave-', '/')) for p in glob.glob(f'{glob.escape(d)}/**/_autosave-*', recursive=True)]
        for p in glob.glob(f'{glob.escape(driver.SCRATCH)}/b/*/cfg/*/autosave/*/**/*.kicad_*', recursive=True):
            found.append((p, f'{d}/{re.split("/autosave/[^/]*/", p, maxsplit=1)[1]}'))
        return found

    def held():
        """Marks that are safe: files, copies kept, recovery files, all of which KiCad offers"""
        return set().union(*(marks_in(p) for p in project_files()), *(marks_in(c) for c, _ in recovery_files()))

    def remembered():
        """Marks in any state of the local history"""
        git = ['git', '-C', f'{d}/.history']
        if not os.path.isdir(git[2]):
            return set()
        states = subprocess.run([*git, 'rev-list', '--all'], capture_output=True, text=True, check=True).stdout.split()
        found = subprocess.run([*git, 'grep', '-ohaE', MARK.pattern.replace('(?:', '(').replace(r'\d', '[0-9]'), *states], capture_output=True, text=True)
        return set(found.stdout.split())

    def zipped():
        found = set()
        for p in glob.glob(f'{glob.escape(d)}/*-backups/*.zip'):
            with zipfile.ZipFile(p) as z:
                found |= {m for n in z.namelist() for m in MARK.findall(z.read(n).decode(errors='replace'))}
        return found

    def dialogs(r):
        """At the start. What the answer gives up is excused, unless it was to leave everything."""
        titles = r.titles()
        if 'File Open Warning' in titles:                           # the other KiCad has it
            return r.press('Open Anyway', 'File Open Warning')
        if RECOVERY not in titles or 'Information' in titles:
            return False
        before = held()
        time.sleep(1)
        if answers['recovery'] == 'Escape':
            r.bed.key('Escape', RECOVERY)
        else:
            r.press(answers['recovery'], RECOVERY)
        r.wait(lambda: not r.shown(RECOVERY), 10)
        journal.append(f'             asked about recovery files: {answers["recovery"]}')
        if answers['recovery'] in ('Restore Auto-saved', 'Keep Current'):
            excuse(before - held(), f'given up with {answers["recovery"]}')
        return True

    def tidy(r):
        """Whatever else is open. Gives the titles."""
        closed = []
        for _ in range(5):
            others = [t for t in r.titles() if t and 'KiCad ' not in t and not t.endswith('Editor')]
            if not others:
                break
            closed.append(others[-1])
            r.bed.key('Escape', others[-1])
            time.sleep(.7)
        return closed

    def texts(r, kind):
        return {t for t in (r.texts(PCB) if kind == PCB else r.all_texts()) if MARK.fullmatch(t)}

    def change(number, changes, running=True):
        """Another program at work"""
        for i, (how, document, way, stamp) in enumerate(changes):
            path = paths[document]
            now = read(path) if os.path.exists(path) else original[path]
            mark = f'OUT-T{number}{"abcd"[i]}-'
            if how == 'away':
                if os.path.exists(path):
                    os.remove(path)
                    time.sleep(.3 if way == 'at once' else 3)
                    if os.path.exists(path):                        # KiCad wrote it again, with what it had
                        continue
                new = now
            elif how == 'original' or not now.rstrip().endswith((')', '}')):
                new = original[path]
            elif document == 'project':
                new = now.replace('"meta": {', f'"text_variables_of_others": "{mark}",\n  "meta": {{', 1) if '"text_variables": {' not in now \
                    else re.sub(r'"text_variables": \{', f'"text_variables": {{\n    "{mark}": "x"' + ('' if re.search(r'"text_variables": \{\s*\}', now) else ','), now, count=1)
            else:
                scratch = f'{driver.SCRATCH}/{os.path.basename(path)}'
                driver.write(scratch, now)
                add_text(scratch, mark, x=20 + number % 40, y=60 + i * 4)
                new = read(scratch)
                os.remove(scratch)
            gone = (marks_in(path) if os.path.exists(path) else set()) - set(MARK.findall(new))
            excuse((m for m in gone if m in theirs or not running or 'auto_backup.format' in SETTINGS[setting]), f'replaced by another program in step {number}')
            if way == 'at once' or how == 'away':
                driver.write(path, new)
            else:
                with open(path, 'w') as f:                          # in place, in three parts
                    for part in range(3):
                        f.write(new[len(new) * part // 3:len(new) * (part + 1) // 3])
                        f.flush()
                        time.sleep(.4)
            if stamp != 'now':
                at = time.time() + (-86400 if stamp == 'older' else 3600)
                os.utime(path, (at, at))
            if mark in new:
                theirs[mark] = path

    def act(number, name, r, c):
        """Does the step; gives what came of it"""
        kind = kinds[c.get('editor') or c.get('document') or 'board']
        title, mark = TITLE[kind], f'MINE-{name[0].upper()}{number}-'
        x, y = 20 + number * 7 % 160, 20 + number * 13 % 120

        def made():
            mine[mark] = (time.time(), r, name, kind)

        if name == 'api':
            sheet = next(s for s in r.sheets() if os.path.basename(paths['sheet']) in str(s)) if c['document'] == 'sheet' else None
            r.edit(kind, mark, sheet, x, y)
            made()
            r.bed.key('Escape', title)                              # KiCad starts the timer of its snapshots in the active window only
        elif name == 'hand':
            r.bed.key('Escape', title)
            r.bed.click(500 + number * 37 % 900, 300 + number * 23 % 500)
            r.bed.key('Escape', title)
            r.bed.key('ctrl+shift+t' if kind == PCB else 't', title)
            dialog = lambda: next((t for t in r.titles() if t.endswith('Text Properties')), None)
            if r.wait(dialog, 2) is None:                           # the board's waits for a place
                r.bed.click(500 + number * 37 % 900, 300 + number * 23 % 500)
                if r.wait(dialog, 4) is None:
                    return 'no dialog'
            time.sleep(.5)
            r.bed.type(mark)
            time.sleep(.3)
            r.press('OK', dialog())
            r.wait(lambda: not dialog(), 5)
            time.sleep(.3)
            r.bed.click(520 + number * 37 % 900, 320 + number * 23 % 500)
            time.sleep(.5)
            r.bed.key('Escape', title)
            r.bed.key('Escape', title)
            if mark not in texts(r, kind):
                return 'not placed'
            made()
        elif name == 'outside':
            change(number, c['changes'])
        elif name == 'answer':
            if r.state(kind)[0] != 'conflict':
                return 'not asked'
            r.press(c['button'], title)
            time.sleep(1.5)
        elif name == 'save':
            if c['by'] == 'api':
                return r.save(kind)
            r.bed.key('ctrl+s', title)
        elif name == 'undo':
            before = texts(r, kind)
            r.bed.key('ctrl+z', title)
            time.sleep(.7)
            gone = before - texts(r, kind)
            latest = max((m for m, (at, who, what, k) in mine.items() if who is r and k == kind and what in ('page', 'api', 'hand') and m not in excused),
                         key=lambda m: mine[m][0], default=None)
            if len(gone) == 1:                                      # more would not be the undo's doing
                excuse(gone, 'undone')
            elif not gone and latest and mine[latest][2] == 'page':
                excuse([latest], 'undone')
            return f'undone: {" ".join(gone) or None}'
        elif name == 'revert':
            files, before = project_files(), texts(r, kind)
            unsaved = before - set().union(*(marks_in(p) for p in files if p in original))
            r.menu(kind, 'File', 'Revert')
            question = lambda: next((t for t in r.titles() if t in ('Confirmation', 'Warning')), None)
            if r.wait(question, 3) is None:
                return 'not asked'
            excuse(unsaved, 'reverted')
            excuse((m for m, (at, who, what, k) in mine.items() if who is r and k == kind and what == 'page'), 'reverted')
            r.bed.key('Return', question())
            time.sleep(2)
            return f'given up: {" ".join(unsaved) or None}'
        elif name == 'page':
            sheet = f'{mark}.kicad_wks'
            driver.write(f'{d}/{sheet}', '(kicad_wks (version 20231118) (generator "pl_editor") (setup (textsize 1.5 1.5) (linewidth 0.15) '
                                         '(textlinewidth 0.15) (left_margin 10) (right_margin 10) (top_margin 10) (bottom_margin 10)))\n')
            r.menu(kind, 'File', 'Page Settings...')
            place = []
            if r.wait(lambda: place.append(r.find('File:', 'Page Settings')) or place[-1], 5) is None:
                return 'no dialog'
            time.sleep(.5)
            r.bed.click(place[-1][0] + 150, place[-1][1])
            r.bed.key('ctrl+a')
            r.bed.type(sheet)
            time.sleep(.3)
            r.press('OK', 'Page Settings')
            if r.wait(lambda: not r.shown('Page Settings'), 5) is None:
                return 'not accepted'
            excuse((m for m, (at, who, what, k) in mine.items() if what == 'page' and k == kind), 'chosen anew')
            made()
        elif name == 'view':
            r.bed.focus(title)
            time.sleep(.5)
            place = r.find('Viewports (Shift+Tab):', title)
            r.bed.click(place[0], place[1] + 27)
            time.sleep(.7)
            for key in ('End', 'Up', 'Return'):                     # the last but one, below those that there are
                r.bed.key(key)
                time.sleep(.2)
            if r.wait(lambda: r.shown('Save Viewport'), 5) is None:
                r.bed.key('Escape')
                return 'no dialog'
            time.sleep(.5)
            r.bed.key('ctrl+a', 'Save Viewport')
            r.bed.type(mark)
            r.bed.key('Return', 'Save Viewport')
            r.wait(lambda: not r.shown('Save Viewport'), 5)
            made()
        elif name == 'kill':
            return kill(number, r, c)

    def kill(number, r, c):
        time.sleep(c['rest'])
        now = time.time()
        r.kill()
        safe = held() | remembered()

        def snapped(at):
            used = [at, *(u for u in inputs[r] if u > at), now]
            return now - at > LONGEST or max(b - a for a, b in zip(used, used[1:])) >= QUIET
        excuse((m for m, (at, who, what, k) in mine.items() if who is r and m not in safe and (what in ('page', 'view') or not snapped(at))),
               'no pause since when killed, or a setting')
        change(number, c['meanwhile'], running=two)
        answers['recovery'] = c['recovery']
        r.restart()
        time.sleep(1)
        tidy(r)
        r.docs = {PCB: r.api.get_board(), SCH: r.api.get_schematic()}   # it may have answered before they were loaded

    def alive():
        for r in kicads:
            if not r.pids():
                broken.append('KiCad has died')
                return False
        return True

    print(f'{demo}, {setting}, {"two KiCads" if two else "one KiCad"}', flush=True)
    kicads = [driver.Run('a', pro, ALWAYS | SETTINGS[setting], dialogs=dialogs)]
    try:
        if two:
            kicads.append(driver.Run('b', pro, ALWAYS | SETTINGS[setting], dialogs=dialogs))
        for number, (name, c, pause) in enumerate(steps, 1):
            if (a.take and number not in a.take) or name in a.without:
                continue
            r, started = kicads[c.get('who', 0)], time.time()
            if name not in ('outside', 'kill'):
                inputs.setdefault(r, []).append(started)
            try:
                result = act(number, name, r, c)
            except (Exception, SystemExit) as e:                    # refused while busy, or a window that has gone
                result = f'{type(e).__name__}: {e}'
            if not alive():
                result = 'KiCad has died'
            else:
                closed = tidy(r)
                if name not in ('outside', 'kill'):
                    inputs[r].append(time.time())
                result = '; '.join(filter(None, [result, closed and f'closed {closed}']))
            journal.append(f'{started - begin:6.1f} s  {show(number, name, c, pause)}' + (f'  -> {result}' if result else ''))
            if broken:
                break
            time.sleep(pause)
        if not broken:
            try:
                finish(kicads, kinds, last, tidy, journal, begin)
            except (Exception, SystemExit) as e:
                broken.append(f'cannot be finished: {type(e).__name__}: {e}; windows: {[r.titles() for r in kicads]}')
            alive()
        history, safe, zips = remembered(), held(), zipped()
        for m in list(mine) + list(theirs):
            if m not in excused and m not in history and m not in safe:
                what = f'{mine[m][2]}, by KiCad {kicads.index(mine[m][1]) + 1}' if m in mine else os.path.basename(theirs[m])
                broken.append(f'{m} is lost ({what})' + (', but for a backup zip' if m in zips else ''))
        for document in DOCUMENTS:
            if not os.path.exists(paths[document]) or not driver.balanced(paths[document]):
                broken.append(f'{os.path.basename(paths[document])} is gone or damaged')
        if broken and a.shots:
            for r in kicads:
                if r.pids():
                    r.bed.shot(f'{a.shots}/{a.seed}-{r.name}.png')
    finally:
        for r in kicads:
            r.bed.down()
    print(f'{len(mine)} edits and {len(theirs)} outside changes, {len(excused)} of them excused')
    if broken or a.verbose:
        print('\n'.join(['', *broken, '', *journal, '', *(f'excused: {m} {why}' for m, why in excused.items())]))
    sys.exit(bool(broken))


def finish(kicads, kinds, last, tidy, journal, begin):
    """Every question answered, everything saved, each document after another edit: a save removes the recovery files. Then the
    editors are closed."""
    from driver import TITLE
    for r in kicads:
        tidy(r)
    time.sleep(3)
    for turn in range(3):
        for r in kicads:
            for editor, button in last.items():
                kind = kinds[editor]
                if r.state(kind)[0] == 'conflict':
                    r.press(button, TITLE[kind])
                    journal.append(f'{time.time() - begin:6.1f} s  at the end: {r.name} {editor} {button}')
                    time.sleep(3)
    for r in kicads:
        for editor in last:
            r.edit(kinds[editor], f'LAST-{r.name}', x=10, y=10)
            r.bed.key('Escape', TITLE[kinds[editor]])
            r.bed.key('ctrl+s', TITLE[kinds[editor]])
            time.sleep(3)
            if r.state(kinds[editor])[0] == 'conflict':
                r.press('Keep Mine', TITLE[kinds[editor]])
                time.sleep(3)
    for r in kicads:
        journal.append(f'{time.time() - begin:6.1f} s  at the end: {r.name} ' + ', '.join(f'{e} {r.state(kinds[e])[0]}' for e in last))
        for editor in last:                                         # which writes the settings that only the editor has
            title = TITLE[kinds[editor]]
            r.bed.key('ctrl+w', title)
            if r.wait(lambda: not r.shown(title), 6) is None:
                journal.append(f'             {editor}: does not close, {r.titles()}')
                if r.shown('Save Changes?'):
                    r.press('Save', 'Save Changes?')
                r.wait(lambda: not r.shown(title), 6)


# ---- all runs

def show(number, name, c, pause):
    return f'{number:3} {name:8}' + ', '.join(f'{k} {v}' for k, v in c.items()) + f'  (then {pause} s)'


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    numbers = lambda s: {int(n) for n in s.split(',')}
    p.add_argument('prefix', nargs='?')
    p.add_argument('--seed', type=int, default=1, help='of the first run (default 1)')
    p.add_argument('--runs', type=int, default=0, help='default 8, with --take 1')
    p.add_argument('--seconds', type=float, default=90, help='length of the steps of a run, about (default 90)')
    p.add_argument('--setting', choices=SETTINGS, help='for all runs (default: by the seed, one after the other)')
    p.add_argument('--take', type=numbers, help='only the steps with these numbers, to find out which ones a failure needs')
    p.add_argument('--without', type=lambda s: s.split(','), default=[], help='leaves out steps of these names, such as ones known to fail')
    p.add_argument('--kicads', type=int, default=3, help='at a time (default 3)')
    p.add_argument('--shots', help='directory for pictures of the runs that fail')
    p.add_argument('--plan', action='store_true', help='show the steps and end')
    p.add_argument('--verbose', action='store_true', help='the steps and what came of them of the runs that pass, too')
    p.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    a = p.parse_args()
    if set(a.without) - set(PLAN):
        p.error(f'--without: there are {" ".join(PLAN)}')
    if a.child:
        return work(a)
    seeds = range(a.seed, a.seed + (a.runs or (1 if a.take or a.plan else 8)))
    if a.plan:
        for seed in seeds:
            demo, setting, two, steps, last = plan(seed, a.seconds)
            print(f'seed {seed}: {demo}, {a.setting or setting}, {"two KiCads" if two else "one KiCad"}, at the end {last}')
            print('\n'.join(show(n, *s) for n, s in enumerate(steps, 1)))
        return
    if not a.prefix or not os.path.exists(f'{a.prefix}/python/kipy'):
        p.error('PREFIX must be an installed KiCad with its bindings (dist/NAME)')
    prefix = os.path.abspath(a.prefix)
    if a.shots:
        a.shots = os.path.abspath(a.shots)
        os.makedirs(a.shots, exist_ok=True)
    top = tempfile.mkdtemp(prefix='rr')                             # short: socket paths have a limit
    site = next((REPO / 'skills/kicad/.venv/lib').glob('python*/site-packages'))
    same = [f'--seconds={a.seconds:g}'] + [f'--setting={a.setting}'] * bool(a.setting) + [f'--take={",".join(map(str, sorted(a.take or [])))}'] * bool(a.take) \
        + [f'--without={",".join(a.without)}'] * bool(a.without)
    slots, queue = threading.Semaphore(max(a.kicads, 2)), threading.Lock()
    children, ending = set(), threading.Event()

    def end(*_):                                                    # each run takes its KiCads down, and no other starts
        ending.set()
        for child in list(children):
            child.send_signal(signal.SIGINT)
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT, end)
    signal.signal(signal.SIGTERM, end)

    def run(seed):
        need = 1 + plan(seed, a.seconds)[2]
        with queue:                                                 # one takes all it needs before the next one starts taking
            for _ in range(need):
                slots.acquire()
        if ending.is_set():
            slots.release(need)
            return None
        start, scratch = time.time(), f'{top}/{seed}'
        os.mkdir(scratch)
        env = dict(os.environ, KICAD_AGENT_PREFIX=prefix, KICAD_BEDS=f'{scratch}/b', FILES_SCRATCH=scratch, PYTHONDONTWRITEBYTECODE='1',
                   PYTHONPATH=f'{prefix}/python:{REPO}/agent-loop:{site}')
        shutil.copy(f'{top}/preload.so', scratch)
        try:
            # The system's python3 has Xlib and PIL, which the bed needs
            child = subprocess.Popen(['python3', __file__, prefix, '--child', f'--seed={seed}', *same, *([f'--shots={a.shots}'] if a.shots else []), *['--verbose'] * a.verbose],
                                     env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            children.add(child)
            try:
                out = child.communicate(timeout=a.seconds * 6 + 300)[0].strip()
            except subprocess.TimeoutExpired as e:
                child.kill()
                out = f'not done after {e.timeout:.0f} s\n' + child.communicate()[0].strip()
            children.remove(child)
            code = child.returncode
        finally:
            subprocess.run(['python3', REPO / 'agent-loop/bed.py', 'down', '--all'], env=env, capture_output=True)
            shutil.rmtree(scratch, ignore_errors=True)
            slots.release(need)
        if ending.is_set():
            return None
        lines = out.splitlines() or ['']
        print(f'{"FAIL" if code else "ok  "}  seed {seed}  {time.time() - start:4.0f} s  {lines[0]}' + ('' if code else f': {next((x for x in lines if "excused" in x), "")}'), flush=True)
        if code or a.verbose:
            print(re.sub('^', '        ', '\n'.join(lines[1:]), flags=re.M))
        if code:
            print('        again:', shlex.join([sys.argv[0], a.prefix, f'--seed={seed}', '--runs=1', *same]), flush=True)
        return seed if code else None

    try:
        subprocess.run(['cc', '-O1', '-shared', '-fPIC', '-o', f'{top}/preload.so', REPO / 'agent-loop/files/preload.c', '-ldl'], check=True)
        with ThreadPoolExecutor(max(a.kicads, 2)) as pool:
            failed = [s for s in pool.map(run, seeds) if s is not None]
    except KeyboardInterrupt:
        sys.exit('ended before all runs were done')
    finally:
        shutil.rmtree(top, ignore_errors=True)
    print(f'failed: seeds {" ".join(map(str, failed))}' if failed else f'all {len(seeds)} runs passed')
    sys.exit(bool(failed))


if __name__ == '__main__':
    main()
