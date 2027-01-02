"""kb: parts that can be bought and assembled by JLCPCB, for an agent."""
import argparse
import functools
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time

from . import data, live, package, search
from .check import check
from .cost import cost

HERE = os.path.dirname(os.path.abspath(__file__))
KC = os.environ.get('KICAD_KC') or os.path.join(HERE, '..', '..', '..', 'kicad', 'scripts', 'kc')

p = argparse.ArgumentParser(prog='kb', description=__doc__)
commands = p.add_subparsers(dest='command', required=True, metavar='COMMAND')
c = commands.add_parser('find', help='parts for a value, package and ratings, or a part number', description='Parts that fit, the best first: '
                        'basic or preferred, then price. "10uF 25V X5R 0805", "10k 1%% 0402", "600R@100MHz bead 0603", "LDO 3.3V SOT-23-5", '
                        '"TPS62902".')
c.add_argument('query', nargs='+')
c.add_argument('--basic', action='store_true', help='only basic and preferred parts')
c.add_argument('--n', type=int, default=5, help='how many to list')
c.add_argument('--qty', type=int, default=1, help='how many are needed: for the price and the stock')
c.add_argument('--live', action='store_true', help="today's stock of those listed, from jlcpcb.com")
c = commands.add_parser('show', help='all the data have on order numbers')
c.add_argument('numbers', nargs='+', help='C15849')
c.add_argument('--footprint', help='say whether the package goes on this footprint')
c.add_argument('--live', action='store_true', help="today's stock, from jlcpcb.com")
c = commands.add_parser('check', help="a design's whole parts list, faults first")
c.add_argument('project', nargs='?', help="as kc's -p: any file of the project or its directory")
c.add_argument('-p', dest='p', help=argparse.SUPPRESS)
c.add_argument('--boards', type=int, default=1)
c.add_argument('--volts', action='extend', nargs='+', default=[], metavar='NET=V', help="nets' volts where their names don't say them: several, or repeated")
c.add_argument('--live', action='store_true', help=f"ask jlcpcb.com about the {live.MOST} numbers most in doubt: not in the snapshot, short, then the lowest in stock")
c.add_argument('--live-all', action='store_true', help=f'about all of them, one every {live.PAUSE} s: before an order')
c.add_argument('--design', help=argparse.SUPPRESS)    # a JSON as read.py writes it, instead of KiCad
c = commands.add_parser('cost', help="what a design's parts cost at several numbers of boards, the dearest first")
c.add_argument('project', nargs='?', help="as kc's -p: any file of the project or its directory; before --boards")
c.add_argument('-p', dest='p', help=argparse.SUPPRESS)
c.add_argument('--boards', type=int, nargs='+', default=[5, 50, 500], metavar='N')
c.add_argument('--design', help=argparse.SUPPRESS)
commands.add_parser('fetch', help=f"download the parts database ({data.SIZE}), or a newer one: ask the person first")


def find(a):
    try:
        q = search.parse(' '.join(a.query))
    except ValueError as e:
        sys.exit(f'kb: {e}')
    parts = data.Parts()
    if len(a.query) == 1 and (m := data.re.fullmatch(r'[Cc](\d{2,11})', a.query[0])):
        if a.basic or a.n != 5:
            sys.exit('kb: --basic and --n do not apply to an order number')
        return show(parts, [int(m[1])], None, a.live, a.qty)
    good, without = search.search(parts, q, a.qty, a.basic)
    if not q.cls:
        if q.words or q.package:
            print(f'Matched by words, not by numbers: check ratings in the data sheet. {q.said()}')
    else:
        print(q.said())
    basic = sum(p['basic'] > 0 for p in good)
    if not good:
        if without:
            print('Nothing fits all of it. Leaving out one condition would give:')
            print('\n'.join(f'  without {k}: {n} part{"s" * (n != 1)}' for k, n in without.items()))
        elif len(q.words) == 1 and data.re.search(r'[A-Za-z].*\d|\d.*[A-Za-z]', q.words[0]):
            print(f'{q.words[0]}: not in the snapshot; that does not mean it is not sold (the snapshot has only part of what was in stock).')
        else:
            print('Nothing fits in the snapshot; that does not mean none is sold.' +
                  (' Words are found only where its data have them: try fewer.' if not q.cls or q.words else ''))
        return
    print(f'{len(good)} fit, {basic} of them basic or preferred.' + (' Ceramic only: add tantalum, electrolytic or polymer for others.'
                                                                  if q.cls == 'C' and not q.form and not q.words else ''))
    numbered = search.numbered(parts, q, good)
    shown = (numbered or good)[:a.n]
    if numbered and len({search.maker(x) for x in good if x['key'] == numbered[0]['key']}) > 1:
        print(f'Several makers list this very number. The first below is the first listed, mostly the maker whose number it is (the data do not '
              'say); the others are copies, or the number is generic.')
    verdicts = {}
    for part in shown:
        other = numbered and part['key'] == shown[0]['key'] and search.maker(part) != search.maker(shown[0])
        print(('other maker: ' if other else '') + search.line(part, a.qty, parts.attributes(part['lcsc'])))
        if q.package:
            verdict, why = package.fits(part['pkg'], q.package)
            if verdict != 'yes':
                verdicts.setdefault(why, []).append(f'C{part["lcsc"]}')
    for why, numbers in verdicts.items():
        print(f'  probable only ({" ".join(numbers)}): {why}')
    notes = ['lifecycle (no data)']
    if q.cls == 'C' and any(p['diel'] != 'C0G' for p in shown):
        notes.insert(0, "capacitance under DC bias (much less near the rated volts, small packages worst: the maker's sheet)")
    print('Not checked: ' + ', '.join(notes) + '.')
    if a.live:
        print('\n'.join(live.lines([p['lcsc'] for p in shown])))


def show(parts, numbers, footprint, alive, qty=1):
    unknown = []
    for n in numbers:
        part = parts.get(n)
        if not part:
            unknown.append(n)
            print(f'C{n}: not in the snapshot; that does not mean it is not sold' + ('' if alive else ' (--live asks the part page)'))
            continue
        named = parts.attributes(n)
        print(search.line(part, qty, named))
        if qty > 1:
            print(f'  {qty} needed: {"enough" if part["stock"] >= qty else "NOT enough"} in stock then; the price is of one at that number')
        print(f'  {part["sub"]}; package {part["pkg"]}')
        print(f'  {part["descr"]}')
        print(f'  price: {part["price"] or "none"}')
        if named:
            print('  ' + ', '.join(f'{k} {v}' for k, v in named.items()))
        if part['datasheet']:
            print(f'  data sheet: {part["datasheet"]}')
        if footprint:
            verdict, why = package.fits(part['pkg'], footprint)
            print(f'  on {footprint}: {verdict}' + (f' ({why})' if why else ''))
    if alive:
        print('\n'.join(live.lines(numbers, unknown)))


def told(said):
    """{net: V} of the --volts arguments: 'VMIC=3.3', 'IN=12V', '/A/VCC=3V3'."""
    out = {}
    for text in said:
        net, _, value = text.rpartition('=')
        got = data.re.fullmatch(r'([+-]?\d+)(?:\.(\d+))?[Vv]?|([+-]?\d+)[Vv](\d+)', value)
        if not net or not got:
            sys.exit(f'kb: --volts takes NET=V (VMIC=3.3), not {text} (a project goes before it, or with -p)')
        out[net] = float(f'{got[1] or got[3]}.{got[2] or got[4] or 0}')
    return out


def read(project):
    """The design as open in KiCad, through kc."""
    if not os.path.exists(KC):
        sys.exit(f'kb: no kc at {os.path.normpath(KC)}: the kicad skill belongs beside this one (or set KICAD_KC)')
    with tempfile.TemporaryDirectory() as t:
        out = os.path.join(t, 'design.json')
        r = subprocess.run([KC] + (['-p', project] if project else []) + ['py', os.path.join(HERE, 'read.py'), out], capture_output=True, text=True)
        if r.returncode or not os.path.exists(out):
            sys.exit(f'kb: kc could not read the design:\n{r.stderr.strip() or r.stdout.strip()}')
        with open(out) as f:
            return json.load(f)


def main(a):
    if a.command == 'fetch':
        return data.fetch()
    if a.command == 'find':
        find(a)
    elif a.command == 'show':
        bad = [n for n in a.numbers if not data.re.fullmatch(r'[Cc]?\d{2,11}', n)]
        if bad:
            sys.exit(f'kb: no order number: {" ".join(bad)} (C15849). For a part number: kb find')
        show(data.Parts(), [int(n.lstrip('Cc')) for n in a.numbers], a.footprint, a.live)
    else:
        parts = data.Parts()
        if a.design:
            with open(a.design) as f:
                design = json.load(f)
        else:
            design = read(a.project or a.p)
        if not design['parts']:
            sys.exit(f'kb: {design["project"]} has no parts')
        if a.command == 'cost':
            if min(a.boards) < 1:
                sys.exit('kb: --boards takes numbers from 1')
            out = cost(parts, design, a.boards)
        else:
            try:
                out, _ = check(parts, design, a.boards, told(a.volts), functools.partial(live.ask, most=None) if a.live_all else live.ask if a.live else None, None if a.live_all else live.MOST)
            except ValueError as e:
                sys.exit(f'kb: {e}')
        print(f'Design: {design["project"]} (as open in KiCad)')
        print('\n'.join(out))
    days = int((time.time() - os.path.getmtime(data.SOURCE)) // 86400)
    if days > 30:
        print(f'The database was fetched {days} days ago: `kb fetch` gets a newer one ({data.SIZE}; ask first).')


def logged(main):
    """`main()`, as a line in the log of the kicad skill (`kc log`), if that skill is beside this one."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../../kicad/scripts/kicad_agent/calllog.py')
    if not os.path.exists(path):
        return main()
    spec = importlib.util.spec_from_file_location('calllog', path)
    log = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(log)
    return log.logged('kb', main)


a = p.parse_args()
logged(lambda: main(a))
