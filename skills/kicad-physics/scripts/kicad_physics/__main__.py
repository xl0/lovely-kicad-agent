"""kp: do the tracks have the impedance they should, and where not. Reads the open board through the kicad skill's `kc`; changes
nothing. Millimetres, coordinates as KiCad shows them."""
import argparse
import glob
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import calc, drop, impedance, picture, power, powerfile, report, supplies

HERE = os.path.dirname(os.path.abspath(__file__))
KC = os.environ.get('KICAD_KC') or os.path.join(HERE, '..', '..', '..', 'kicad', 'scripts', 'kc')

p = argparse.ArgumentParser(prog='kp', description=__doc__)
p.add_argument('-p', '--project', help="as kc's: any file of the project or its directory")
commands = p.add_subparsers(dest='command', required=True, metavar='COMMAND')
c = commands.add_parser('impedance', help='impedance of tracks and pairs, the planes under them, return vias, crosstalk',
                        description='impedance of tracks and pairs against their targets, the planes under them, return vias at '
                                    'layer changes, widths and gaps as the rules ask, crosstalk from neighbours; worst first')
c.add_argument('nets', nargs='*', help="only these nets ('*USB*'), measured even without a target")
c.add_argument('--target', action='append', default=[], metavar='CLASS=OHMS',
               help="what the person said: '100ohm=100d' (class or net pattern; d: differential, s: single-ended)")
c.add_argument('--tol', type=float, default=10.0, help='percent; default 10, as fabs promise (assumed unless said)')
c.add_argument('--rise', type=float, help='rise time in ns, if the person knows it: far-end crosstalk in percent')
c.add_argument('--fab-stackup', action='store_true', help="the person said the board's stackup is the fab's")
c.add_argument('--all', action='store_true', help='every problem, and the impedance of every checked net')
c.add_argument('-o', '--out', metavar='FOLDER', help='for impedance.png and impedance.md; default in $TMPDIR/kicad-physics')
c.add_argument('--board', metavar='FILE', help='this .kicad_pcb instead of the open board')        # or a dump.py file, for tests
c.add_argument('--jobs', type=int, help=argparse.SUPPRESS)
c.add_argument('--long', action='store_true', help='go on even if it takes more than two minutes')
c = commands.add_parser('drop', help='DC voltage drop and current density on one net, from a source to loads the person names',
                        description='DC voltage drop on one net from the source to each load, current density per layer, current '
                                    'per via. Source, loads and their currents come from the person.')
c.add_argument('net', help="'+3V3'")
c.add_argument('--source', nargs='+', action='extend', required=True, metavar='PAD', help='the pads the current comes from: L701.2, or a part: U5; several: J1.5,J1.6')
c.add_argument('--load', nargs='+', action='extend', required=True, metavar='PAD=AMPS', help="J701=2.5 'U3.VDD,U3.AVDD=0.2': pads of one load "
               "with a comma; a part name takes all its pads on the net")
c.add_argument('--sense', nargs='+', action='extend', default=[], metavar='PAD', help="where the regulator senses (its feedback's top)")
c.add_argument('--temp', type=float, help='°C of the copper; default 25 (assumed)')
c.add_argument('--plating', type=float, help='mm of copper in the vias; default 0.025 (assumed)')
c.add_argument('--cell', type=float, metavar='MM', help='the finest cells, if it refuses for a feature finer than it can afford '
               '(then less exact; the error says how much)')
c.add_argument('--drill', type=float, metavar='MM', help="the vias' drill where KiCad gives none a fab drills; default 0.1 (assumed)")
c.add_argument('--long', action='store_true', help='go on with finer cells even if it takes more than two minutes')
c.add_argument('--title', help='of the pictures; default: net, current, source and loads')
c.add_argument('--dt', type=float, metavar='K', help='where are its tracks, necks and vias too narrow for this temperature rise?')
c.add_argument('-o', '--out', metavar='FOLDER', help='for drop.png, density.png, drop.md and drop.json (all numbers); default in $TMPDIR/kicad-physics')
c.add_argument('--board', metavar='FILE', help='this .kicad_pcb instead of the open board')
c = commands.add_parser('power', help='every supply path and its way back against PROJECT.power.toml: does it hold?',
                        description='the whole board against PROJECT.power.toml, beside the project: sources, loads and amps as the person said, '
                                    'cases, limits. Drop there and back, heat, vias, protection diodes; worst first. Ends with 1 if something fails')
c.add_argument('only', nargs='*', metavar='PATH', help='only these paths of the file (or protection diodes), with what the others put through the same nets')
c.add_argument('--draft', action='store_true', help='print a first file from the netlist: likely supplies, sources, loads, every ampere "?"; from the schematic as long as the board lacks parts')
c.add_argument('--file', metavar='FILE', help='instead of PROJECT.power.toml beside the project')
c.add_argument('--temp', type=float, help='°C of the copper; default 25 (assumed)')
c.add_argument('--plating', type=float, help='mm of copper in the vias; default 0.025 (assumed)')
c.add_argument('--all', action='store_true', help='every fault and question')
c.add_argument('-o', '--out', metavar='FOLDER', help='for power.md, power.json and the pictures; default in $TMPDIR/kicad-physics')
c.add_argument('--long', action='store_true', help='finer cells, though a net takes more than a minute')
c.add_argument('--jobs', type=int, help='nets at a time; default as many as CPUs and memory allow')
c.add_argument('--board', metavar='FILE', help="this .kicad_pcb instead of the open board, such as the copy in the folder of a `kc route` plan")
calc.arguments(commands)
for c in commands.choices.values():  # before the command or after it
    c.add_argument('-p', '--project', default=argparse.SUPPRESS, help="as kc's: any file of the project or its directory")


def checked(a):
    """One line for each argument that makes no sense, before anything is read"""
    bad = []
    if a.out and (os.path.isfile(a.out) or a.out.endswith(('.png', '.pdf'))):
        bad.append(f'-o {a.out}: a folder, made if need be; the picture and the words go in there')
    if a.command == 'impedance':
        for t in a.target:
            if not re.fullmatch(r'[^=]+=\d+(\.\d+)?[ds]?', t):
                bad.append(f"--target {t}: CLASS_OR_NET=OHMS with d or s, as 100ohm=100d")
            elif not 10 <= float(t.rsplit('=', 1)[1].rstrip('ds')) <= 500:
                bad.append(f"--target {t}: between 10 and 500 Ω")
        if not 0 < a.tol < 100:
            bad.append(f'--tol {a.tol:g}: a percentage above 0 and below 100')
        if a.rise is not None and not a.rise > 0:
            bad.append(f'--rise {a.rise:g}: nanoseconds, above 0')
    elif a.command == 'drop':
        # pads may be listed with commas, as those of a load are
        a.source, a.sense = ([x.strip() for v in given for x in v.split(',') if x.strip()] for given in (a.source, a.sense))
        if not a.source:
            bad.append('--source: no pad named')
        for spec in a.load:
            pads, _, amps = spec.rpartition('=')
            if not pads or not re.fullmatch(r'\d+(\.\d*)?|\.\d+', amps) or float(amps) <= 0:
                bad.append(f"--load {spec}: PAD=AMPS with amperes above 0, as J701=2.5")
        if a.dt is not None and not 2 <= a.dt <= 100:
            bad.append(f'--dt {a.dt:g}: K between 2 and 100, where the fits to IPC-2152 hold')
        if a.cell is not None and not 0.001 <= a.cell <= 1:
            bad.append(f'--cell {a.cell:g}: mm between 0.001 and 1')
        if a.drill is not None and not 0.05 <= a.drill <= 1:
            bad.append(f'--drill {a.drill:g}: mm between 0.05 and 1')
    if a.command != 'impedance':
        if a.temp is not None and not -60 <= a.temp <= 200:
            bad.append(f'--temp {a.temp:g}: °C between -60 and 200')
        if a.plating is not None and not 0.001 <= a.plating <= 0.2:
            bad.append(f'--plating {a.plating:g}: mm between 0.001 and 0.2')
    if bad:
        sys.exit('\n'.join(f'kp {a.command}: {b}' for b in bad))


def taken(a, cwd):
    """Whether kc will take the only project open in KiCad, as it does when -p, $KICAD_PROJECT and a project in this folder or
    one above are all missing: then the answer names the project first, as it may not be the one meant"""
    if a.project or a.board or os.environ.get('KICAD_PROJECT'):
        return False
    d = os.path.abspath(cwd)
    while True:
        if glob.glob(os.path.join(glob.escape(d), '*.kicad_pro')):
            return False
        if os.path.dirname(d) == d:
            return True
        d = os.path.dirname(d)


def main():
    a = p.parse_args()
    work = os.path.join(tempfile.gettempdir(), 'kicad-physics')
    os.makedirs(work, exist_ok=True)
    if a.command == 'calc':
        return calc.command(a, lambda: read(a, work))
    checked(a)
    d = read(a, work)
    if a.command == 'drop':
        return drop_command(a, d, work)
    if a.command == 'power':
        return power_command(a, d, work)
    try:
        r = impedance.check(d, a.target, a.nets, a.tol, a.jobs, a.rise, a.long)
    except impedance.Problem as e:
        sys.exit(f'kp impedance: {e}')
    out = folder(a, work, d['board'].rsplit('.', 1)[0])
    png = os.path.join(out, 'impedance.png')
    text = report.text(r, d, a.tol, a.fab_stackup, a.all, png if r['targets'] else None)
    if r['targets']:
        head = [text.splitlines()[0]] + [l for l in text.splitlines() if l.startswith(('ASSUMED', 'Hint', 'Target', 'On target'))]
        picture.draw(r, d, a.tol, head, r['shown'], png)
    title, *lines = [l for l in text.splitlines() if l.strip() and not l.startswith('Picture: ')]
    with open(os.path.join(out, 'impedance.md'), 'w') as f:
        f.write(f'# {title}\n\n' + ('![Impedance along the tracks](impedance.png)\n\n' if r['targets'] else '') + re.sub(r'\n{3,}', '\n\n', '\n'.join(f'- {l.strip()}' if l.startswith(' ') else f'\n{l}\n' for l in lines)).strip() + '\n')
    print(text)


def folder(a, work, name):
    out = a.out or os.path.join(work, f'{a.command}-{name}')
    os.makedirs(out, exist_ok=True)
    return out


def read(a, work):
    """The board as dump.py has it: the open one, or a file (--board): what dump.py wrote, or a .kicad_pcb, whose copy goes into a KiCad of its own"""
    path = a.board
    own = path and path.endswith('.kicad_pcb')
    if own and not os.path.exists(path):
        sys.exit(f'kp {a.command}: no {path}')
    if not path or own:
        path = os.path.join(work, f'board-{os.getpid()}.json')
        kc = lambda project, *words: subprocess.run([KC, *(['-p', project] if project else []), *words], capture_output=True, text=True)
        read = ['py', os.path.join(HERE, 'dump.py'), path]
        drawn = None    # a draft is wanted before all is on the board, too: then its netlist is the schematic's
        if own:
            with tempfile.TemporaryDirectory(prefix='kp-') as copy:
                stem = os.path.abspath(a.board).removesuffix('.kicad_pcb')
                for end in ('.kicad_pcb', '.kicad_pro', '.kicad_dru'):
                    if os.path.exists(stem + end):
                        shutil.copy(stem + end, copy)
                there = os.path.join(copy, os.path.basename(a.board))
                if not os.path.exists(stem + '.kicad_pro'):    # KiCad's own defaults, then
                    open(there[:-len('.kicad_pcb')] + '.kicad_pro', 'w').write('{}')
                r = kc(there, 'start')
                try:
                    r = r if r.returncode else kc(there, *read)
                finally:
                    kc(there, 'stop', '--discard')
        else:
            if getattr(a, 'draft', False):
                r = kc(a.project, 'py', os.path.join(HERE, 'netlist.py'), path)
                if r.returncode:
                    sys.exit(f'kc could not read the schematic:\n{r.stderr.strip() or r.stdout.strip()}')
                if os.path.exists(path):
                    with open(path) as f:
                        drawn = json.load(f)
                    drawn = drawn if drawn['missing'] != [] else None
            if not drawn or drawn['missing']:
                r = kc(a.project, *read)
        if r.returncode:
            sys.exit(f'kc could not read the board:\n{r.stderr.strip() or r.stdout.strip()}')
    try:
        d = json.load(open(path))
    except (OSError, ValueError) as e:
        sys.exit(f'kp {a.command}: --board {path}: {e}')
    if path != a.board:
        os.remove(path)
    if own:
        d['project'] = stem + '.kicad_pro'
    elif not a.board and drawn:
        d = d | {k: drawn[k] for k in ('pads', 'parts', 'missing')} | {'nets': drawn['nets'] | d['nets']}    # zones and net classes: the board's, if there is one
    if taken(a, os.getcwd()):
        print(f"Project: {d['project']} (the only one open in KiCad: none in this folder or above it; -p names another)", file=sys.stderr if getattr(a, 'draft', False) else sys.stdout, flush=True)    # a draft goes into a file
    return d


def power_command(a, d, work):
    if a.draft:
        return print(supplies.Netlist(d).draft())
    path = a.file
    if not path and a.board and a.project:                 # the copy of a plan has no such file beside it: the project's
        there = glob.glob(os.path.join(glob.escape(a.project), '*.kicad_pro')) if os.path.isdir(a.project) else [os.path.splitext(a.project)[0]]
        if len(there) != 1:
            sys.exit(f'kp power: {len(there)} projects in {a.project}: name one, or --file')
        path = powerfile.path_of(os.path.abspath(there[0]))
    path = path or powerfile.path_of(d['project'])
    try:
        known = powerfile.read(path)
        out = folder(a, work, d['board'].rsplit('.', 1)[0])
        for old in glob.glob(os.path.join(glob.escape(out), '*.png')) if not a.out else ():
            os.remove(old)
        r = power.check(d, known, out, a.only, a.long, a.jobs, a.temp, a.plating)
    except powerfile.Problem as e:
        sys.exit(f'kp power: {e}')
    power.written(r, path, out)
    print(power.text(r, path, out, a.all))
    if r['faults'] or r['broken']:
        sys.exit(1)


def drop_command(a, d, work):
    spell = lambda n: {n, n.replace('{slash}', '/'), impedance.short(n)}
    net = next((n for n in d['nets'] if a.net in spell(n)), None)
    if net is None:
        sys.exit(f'no net {a.net} on the board')
    loads = []
    for spec in a.load:
        pads, _, amps = spec.rpartition('=')
        loads.append((pads, [x.strip() for x in pads.split(',')], float(amps)))
    given = {k for k in ('temp', 'plating') if getattr(a, k) is not None}
    try:
        warn = source_doubts(d, net, a.source)
        if warn:
            print(warn, flush=True)     # before the answer, and also when there is none
        r = drop.solve(d, net, a.source, loads, a.sense, a.temp, a.plating, a.cell, a.drill, a.long)
    except drop.Problem as e:
        sys.exit(f'kp drop: {e}')
    text, marks = drop.text(r, d, net, a.source, loads, a.sense, given)
    if a.dt:
        text += '\n' + calc.narrow_text(r, d, net, a.dt, sum(x for _, _, x in loads))
    out = folder(a, work, net.strip('/').replace('/', '_'))
    n = drop.numbers(r, d, net, a.source, loads, marks, given)
    worst = max(n['loads'], key=lambda x: x['drop_mV'])
    title = a.title or f"{impedance.short(net)}: {n['amps']:g} A from {', '.join(a.source)} to {', '.join(x['load'] for x in n['loads'])}"
    dens = sum(m['what'] == 'density' for m in n['marks'])
    rings = f"Rings: {('1', '1 and 2', '1 to 3')[dens - 1]}, the most current density" + (f'; {len(marks)}, the via with the most current' if n['vias'] else '') + '. Grey: no copper of the net.'
    unsure = [l.replace('the ± below says how far off it may be', 'the ± says how far off it may be') for l in text.splitlines() if l.startswith(('NOT RESOLVED', 'Coarser'))]
    size = picture.draw_drop(r, 'drop', [title, f"Voltage below the source, at most {worst['drop_mV']:.3g} ± {max(worst['error_mV'], 0.005):.2g} mV at {worst['load']}"],
                      unsure + ['Grey: no copper of the net.'], [], os.path.join(out, 'drop.png'))
    most = n['density'][0]
    picture.draw_drop(r, 'density', [title, f"Current density; most on {most['layer']}, 99 % of it below {most['p99']:.3g} A/mm². Loss {n['loss_mW']:.3g} mW"],
                      unsure + [rings], marks, os.path.join(out, 'density.png'))
    with open(os.path.join(out, 'drop.json'), 'w') as f:
        json.dump(n, f, indent=1, ensure_ascii=False)
    with open(os.path.join(out, 'drop.md'), 'w') as f:
        f.write(drop.page(n, title, rings, text, d['board'], size[0] < 1.3 * size[1]))
    print(text + f'\nPictures, the same as a page, and all numbers: {out}/drop.png, density.png, drop.md, drop.json')


def source_doubts(d, net, names):
    """A line if a source pad's pin takes current in (an input or power input): which pads look more like the source"""
    INPUTS = {1: 'an input', 8: 'a power input'}
    takers = [f"{p['ref']}.{p['num']} ({p['pin'][1] or '?'}, {INPUTS[p['pin'][0]]})" for p in drop.contacts_of(d, net, names)
              if p.get('pin') and p['pin'][0] in INPUTS]
    if not takers:
        return None
    outs = [f"{p['ref']}.{p['num']} ({p['pin'][1]})" for p in d['pads'] if p['net'] == net and p.get('pin') and p['pin'][0] == 9]
    coils = [f"{p['ref']}.{p['num']}" for p in d['pads'] if p['net'] == net and re.match(r'L\d', p['ref'])]
    return (f"QUESTION for the person: the source {', '.join(takers)} takes current in, by its symbol's pin; is it the source? "
            "The current comes from a regulator's output, or a buck's inductor" + (f"; power outputs on {net}: {', '.join(outs)}" if outs else '')
            + (f"; inductors on it: {', '.join(coils)}" if coils else '') + '. Going on as asked.')


def logged(main):
    """`main()`, as a line in the log of the kicad skill (`kc log`), if that skill is beside this one."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../../kicad/scripts/kicad_agent/calllog.py')
    if not os.path.exists(path):
        return main()
    spec = importlib.util.spec_from_file_location('calllog', path)
    log = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(log)
    return log.logged('kp', main)


if __name__ == '__main__':
    logged(main)
