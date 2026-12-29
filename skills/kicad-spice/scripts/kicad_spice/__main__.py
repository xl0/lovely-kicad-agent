"""ks: runs circuits and says how sure the answer is. See SKILL.md"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile

from .netlist import Wrong, value

p = argparse.ArgumentParser(prog='ks', description='circuit simulation (ngspice) for an agent')
sub = p.add_subparsers(dest='command', required=True, metavar='COMMAND')


def command(name, words, *arguments):
    c = sub.add_parser(name, help=words, description=words)
    for names, how in arguments:
        c.add_argument(*names, **how)


several = {'nargs': '*', 'default': []}
HOW = [(['--seconds'], {'type': float, 'default': 60, 'help': 'for each run (60)'}), (['--compat'], {'default': 'psa', 'help': 'language of the models: psa (PSpice, the default), ltpsa (LTspice), none'}),
       (['--allow'], {'default': '', 'help': 'complaints of ngspice that are fine here, a regular expression'})]
command('run', 'a netlist: catches what ngspice misreads, runs it twice, checks *must and *vary lines', (['file'], {'help': 'the netlist, - for stdin, or a .kicad_sch whose symbols have simulation models'}),
        (['vectors'], {**several, 'help': 'v(out) i(V1) v(a,b)*i(V1) avg(v(a)*i(V1)) rms() integral(); default: all'}), (['--png'], {'help': 'the curves as a picture'}), (['--csv'], {}),
        (['--from'], {'dest': 'begin', 'help': 'the table and its means only from this time on'}), (['--to'], {'dest': 'end'}),
        (['--once'], {'action': 'store_true', 'help': 'one run only: no word on how sure the numbers are'}), (['--nominal'], {'action': 'store_true', 'help': 'leaves the *vary lines out'}),
        (['--jobs'], {'type': int, 'help': 'runs at once for the tolerances'}), *HOW)
command('model', "a maker's model: cut out of its file, translated for ngspice, measured, to hold against the data sheet", (['file'], {}), (['name'], {'nargs': '?', 'help': 'without: what is in the file'}),
        (['--as'], {'dest': 'kind', 'help': "what a sub-circuit is, with its pins in the order of its line: nmos:d,g,s  pmos:d,g,s  diode:a,k  npn:c,b,e  opamp:in+,in-,v+,v-,out"}),
        (['--at'], {'help': "the working point: amperes for a MOSFET or diode; volts of an op-amp's supply"}), (['--out'], {'help': 'writes the model there, for .include'}), *HOW)
command('cut', 'a piece of the open design as a netlist: R, C, L and their nets; what else is there is named', (['refs'], {'nargs': '+', 'help': 'parts (R5 C7 U3), or nets (+3V3)'}),
        (['-p'], {'dest': 'project', 'help': 'the project, as for kc'}), (['--out'], {}))
command('where', 'which ngspice is used')


def exported(sheet):
    """The netlist that KiCad makes of a schematic (of the file, as it was saved), with the analyses of KiCad's simulator window (.wbk) if it has none itself"""
    prefix = os.environ.get('KICAD_AGENT_PREFIX') or os.path.join(os.path.dirname(os.path.realpath(__file__)), '../../../../dist/lovely-kicad')
    cli = f'{prefix}/bin/kicad-cli' if os.path.exists(f'{prefix}/bin/kicad-cli') else 'kicad-cli'
    with tempfile.TemporaryDirectory() as d:
        done = subprocess.run([cli, 'sch', 'export', 'netlist', '--format', 'spice', '-o', f'{d}/n.cir', sheet], capture_output=True, text=True)
        if not os.path.exists(f'{d}/n.cir'):
            raise Wrong(f'KiCad exported nothing: {(done.stderr or done.stdout).strip()[-300:]}')
        with open(f'{d}/n.cir', errors='replace') as f:
            text = f.read()
    book = os.path.splitext(sheet)[0] + '.wbk'
    if not re.search(r'(?im)^\.(tran|ac|dc|op)\b', text) and os.path.exists(book):
        with open(book) as f:
            for tab in json.load(f).get('tabs', []):
                if found := [c for c in tab.get('commands', []) if re.match(r'(?i)\.(tran|ac|dc|op)\b', c)]:
                    title, _, rest = text.partition('\n')
                    return '\n'.join([title, *found[:1], rest])
    return text


def main(a):
    how = dict(seconds=getattr(a, 'seconds', 60), compat='' if getattr(a, 'compat', '') == 'none' else getattr(a, 'compat', ''), allow=getattr(a, 'allow', ''))
    if a.command == 'run':
        from .study import told
        if a.file == '-':
            text = sys.stdin.read()
        elif a.file.endswith('.kicad_sch'):
            text = exported(a.file)
        else:
            with open(a.file, errors='replace') as f:
                text = f.read()
            os.chdir(os.path.dirname(os.path.abspath(a.file)) if not a.png and not a.csv else '.')
        lines, bad = told(text, a.vectors, a.png, a.csv, a.once, not a.nominal, a.jobs, *(value(x) if x else None for x in (a.begin, a.end)), **how)
        print('\n'.join(lines))
        return 3 if bad else 0
    if a.command == 'model':
        from .models import told
        print('\n'.join(told(a.file, a.name, a.kind, a.at, a.out, **how)))
    elif a.command == 'cut':
        from .cut import told
        print('\n'.join(told(a.refs, a.project, a.out)))
    else:
        from .engine import code_models, library, run
        lib = library()
        r = run('* t\nV1 a 0 1\nR1 a 0 1\n.op', keep=['a'])
        print(f'{lib}, {next((l.strip("* ") for l in r.said if "ngspice-" in l), "version not said")}; code models: {len(code_models(lib)) or "NONE: no POLY sources, no digital parts"}')


def logged(work):
    """`work()`, as a line in the log of the kicad skill (`kc log`), if that skill is beside this one."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../../kicad/scripts/kicad_agent/calllog.py')
    if not os.path.exists(path):
        return work()
    spec = importlib.util.spec_from_file_location('calllog', path)
    log = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(log)
    return log.logged('ks', work)


if __name__ == '__main__':
    args = p.parse_args()
    try:
        sys.exit(logged(lambda: main(args)))
    except Wrong as e:
        sys.exit(f'ks: {e}')
