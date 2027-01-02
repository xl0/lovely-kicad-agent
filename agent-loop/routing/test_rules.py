#!/usr/bin/env python3
"""`kc route` on a demo whose custom rules are others each time: whether it makes a plan, and KiCad's rule check finds no error that it did
not find before. Errors are fine by a rule that the answer names as one that only the rule check goes by. By default with all the .kicad_dru
of KiCad's demos and unit tests, and a few that board makers' sets have. Some ten seconds each; one with a creepage of 25 mm takes three
minutes, all of it in KiCad's check. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_rules.py [--source KICAD_SOURCE_TREE] [--demo stickhub|interf_u|royalblue54L_feather] [--own | FILE.kicad_dru ...]     --own: only ours (`OWN`), two minutes"""
import argparse
import collections
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# Demo: nets that are taken up before
NETS = {'stickhub': ['/LED*', '/X?', 'Net-(D*', 'Net-(U1-*', 'VIN'], 'interf_u': ['/D[0-7]', '/MD[0-3]', '/BIT*'],
        'royalblue54L_feather': ['/Connectors/*', '/nPM1300/*', '/nRF54L15/*', '/Debugger/SWD*', '/Debugger/UART*']}  # parts with 0.4 mm from pad to pad
# These ask for what the board's own limits forbid: a clearance of at most 5 mil, where the board's least is 0.15 mm
IMPOSSIBLE = ('multinetclasses_drc',)
# What the rule is about: the rule, and what the answer has to say
OWN = {
    'holes of pads': ("""(rule "pad to pad" (condition "A.Type == 'Pad' && B.Type == 'Pad'") (constraint hole_to_hole (min 0.45mm)))""", ''),
    'holes of one net': ("""(rule near (condition "A.NetName == B.NetName") (constraint hole_to_hole (min 0.6mm)))""", ''),
    'copper of one net': ("""(rule "" (constraint physical_clearance (min 0.15mm)) (condition "A.Type == 'Via' && B.Type == 'Pad'"))""", 'a rule without a name'),
    'holes to copper of one net': ("""(rule holes (constraint physical_hole_clearance (min 0.2mm)))""", 'physical_hole_clearance, within one net'),
    'no vias in a net': ("""(rule plain (condition "A.NetName == '/LED1' || A.NetName == '/D0'") (constraint disallow via))""", ''),
    'no tracks on a layer': ("""(rule front (layer B.Cu) (condition "A.NetName == '/LED1' || A.NetName == '/D0'") (constraint disallow track))""", ''),
    'something that is forbidden by its width': ("""(rule thick (condition "A.Width > 1mm") (constraint disallow track))""", 'thick'),
    'as board makers have them': ("""(rule "hole to hole, different nets" (layer outer) (condition "A.Net != B.Net") (constraint hole_to_hole (min 0.45mm)))
(rule "hole to hole, same net" (layer outer) (condition "A.Net == B.Net") (constraint hole_to_hole (min 0.2mm)))
(rule "pad to pad" (condition "A.Type == 'pad' && B.Type == A.Type && A.Net != B.Net") (constraint clearance (min 0.127mm)))
(rule "plated hole to track" (condition "A.isPlated() && B.Type == 'track' && A.Net != B.Net") (constraint hole_clearance (min 0.28mm)))
(rule "via to track" (condition "A.Type == 'via' && B.Type == 'track' && A.NetName != B.NetName") (constraint hole_clearance (min 0.2mm)))
(rule "drill" (constraint hole_size (min 0.15mm) (max 6.3mm)))""", ''),
    'creepage': ("""(rule creep (condition "A.NetName == '/LED1'") (constraint creepage (min 0.2mm)))""", 'creep'),
}


class Project:
    def __init__(self, demo, source, tmp):
        self.env = dict(os.environ, TMPDIR=tmp, KICAD_CONFIG_HOME=f'{tmp}/config', XDG_DATA_HOME=f'{tmp}/data', XDG_CACHE_HOME=f'{tmp}/cache', PYTHONDONTWRITEBYTECODE='1')
        os.makedirs(f'{tmp}/config', exist_ok=True)
        self.dir = f'{tmp}/{demo}'
        shutil.copytree(f'{source}/demos/{demo}', self.dir, ignore=shutil.ignore_patterns('*.kicad_sch', '*.step', '*.wrl', '*.kicad_dru', '*-backups'))
        self.pro, = glob.glob(f'{self.dir}/*.kicad_pro')
        self.nets = NETS[demo]
        self.kc('start', '--convert')
        code, out = self.kc('py', '-', *self.nets, text='''import sys, fnmatch
items = [x for x in (*pcb.api.get_tracks(), *pcb.api.get_vias()) if any(fnmatch.fnmatchcase(x.net.name, n) for n in sys.argv[1:])]
pcb.api.remove_items(items)
pcb.refill()
print(len(items))''')
        assert not code and int(out.split()[-1]), out
        code, out = self.kc('save')
        assert not code, out
        self.kc('stop')

    def kc(self, *arguments, text=None):
        done = subprocess.run([f'{ROOT}/skills/kicad/scripts/kc', '-p', self.pro, *arguments], input=text, capture_output=True, text=True, env=self.env, cwd=self.dir)
        return done.returncode, done.stdout + done.stderr

    def with_rules(self, text, seconds):
        """(exit code, answer, plan) of a route with these custom rules"""
        with open(self.pro.replace('.kicad_pro', '.kicad_dru'), 'w') as f:
            f.write(text)
        self.kc('start')
        try:
            code, out = self.kc('route', *self.nets, '--seconds', str(seconds))
        finally:
            self.kc('stop', '--discard')
        d = next(iter(re.findall(r'^(/\S+)/plan\.png$', out, re.M)), None)
        plan = json.load(open(f'{d}/plan.json')) if d else None
        if d:
            shutil.rmtree(d)
        return code, out, plan


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--source', default=f'{ROOT}/kicad')
    p.add_argument('--demo', default='stickhub', choices=NETS)
    p.add_argument('--seconds', type=int, default=4, help='for each search; royalblue54L_feather wants 30')
    p.add_argument('--own', action='store_true')
    p.add_argument('files', nargs='*')
    a = p.parse_args()
    sets = {}
    if not a.files:
        sets = {name: (f'(version 1)\n{text}\n', says) for name, (text, says) in OWN.items()}
        a.files = [] if a.own else [f for f in sorted(glob.glob(f'{a.source}/demos/**/*.kicad_dru', recursive=True) + glob.glob(f'{a.source}/qa/data/pcbnew/**/*.kicad_dru', recursive=True)) if os.path.getsize(f) > 30]
    seen = set()
    for path in a.files:
        with open(path, encoding='utf-8', errors='replace') as f:
            text = f.read()
        if text not in seen:
            seen.add(text)
            sets['/'.join(path.split('/')[-2:])] = text, ''
    tmp, failed = tempfile.mkdtemp(prefix='kr-'), 0  # short: sockets are in there
    try:
        project = Project(a.demo, a.source, tmp)
        for name, (text, says) in {'without rules': ('(version 1)\n', ''), **sets}.items():
            t = time.time()
            code, out, plan = project.with_rules(text, a.seconds)
            errors = [line for line in out.splitlines() if line.startswith('  error')]
            told = next((line for line in out.splitlines() if line.startswith('rules that the router does not go by')), '')
            meant = all(f'({line.split()[1][:-1]})' in told or (by := re.search(r"\(rule '([^']*)'", line)) and by[1] in told or line.startswith('  error hole_clearance') and 'physical_hole_clearance' in told for line in errors)
            good = not code and plan and (not plan['errors'] or errors and told and meant) and says in out and "''" not in told
            if any(x in name for x in IMPOSSIBLE):
                good = not code and plan and plan['errors']
            failed += not good
            what = f'{plan["told"][0].partition(": ")[2]}, {plan["errors"]} errors' if plan else out.strip()[-300:]
            print(f'{"ok  " if good else "FAIL"}  {name}, {time.time() - t:.0f} s: {what}', flush=True)
            for line in out.splitlines() if plan else ():
                if line.startswith(('rules', '  error')) or not good and line.startswith('open'):
                    print(f'      {line[:300]}')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f'{failed} failed')
    return bool(failed)


if __name__ == '__main__':
    raise SystemExit(main())
