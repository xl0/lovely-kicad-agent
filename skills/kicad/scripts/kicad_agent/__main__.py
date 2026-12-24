"""kc: a person's open KiCad, from the command line. Millimetres; parts by reference, pins as U1.3, nets by name."""
import argparse
import fnmatch
import glob
import os
import sys
import traceback

from kipy.errors import ApiError, ConnectionError
from kipy.proto.common.types.library_types_pb2 import LibraryType

from . import facts, session as sessions
from .export import KINDS, export
from .look import look
from .overlaps import overlaps
from .pointing import highlight, show
from .schematic import natural
from .session import Problem

p = argparse.ArgumentParser(prog='kc', description=__doc__)
p.add_argument('-p', '--project', help='any file of the project or its directory; default: the one in or above the working '
                                      'directory, else the only one open')
commands = p.add_subparsers(dest='command', required=True, metavar='COMMAND')


def command(name, help, *arguments):
    c = commands.add_parser(name, help=help, description=help)
    c.add_argument('-p', '--project', default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    for names, options in arguments:
        c.add_argument(*names.split(), **options)


FLAG = {'action': 'store_true'}
command('status', 'which projects are open where, and what is unsaved')
command('start', 'connect to the KiCad that has the project, opening its editors; if none has, start one without a window',
        ('--window', {**FLAG, 'help': "start it with a window, on the person's display"}),
        ('--convert', {**FLAG, 'help': "the person said yes: save a project of an older format in this KiCad's, for good"}))
command('stop', 'end a KiCad without a window', ('--discard', {**FLAG, 'help': 'even with unsaved edits'}))
command('selection', 'what the person has selected')
command('show', 'select, zoom to and highlight things in the person\'s editors',
        ('targets', {'nargs': '+', 'help': 'U1, U1.3, /SCL'}), ('--no-zoom', FLAG))
command('highlight', 'highlight nets in the person\'s editors, without moving their view', ('nets', {'nargs': '*'}),
        ('--off', FLAG))
command('look', "a PNG: with no argument the person's view, else what is around the targets",
        ('targets', {'nargs': '*', 'help': 'U1, U1.3, /SCL'}), ('--sch', {**FLAG, 'help': 'of the schematic (default: the board)'}),
        ('--all', {**FLAG, 'help': 'the whole board or sheet'}), ('--area', {'help': 'x1,y1,x2,y2 in mm'}),
        ('--sheet', {'help': 'page number, name or path'}), ('--side', {'choices': ['front', 'back'], 'default': 'front'}),
        ('--layers', {'help': 'F.Cu,In1.Cu,... bottom first, instead of a side\'s'}), ('-o --out', {}),
        ('--width', {'type': int, 'default': 1600, 'help': 'pixels'}))
command('parts', 'every part: reference, value, footprint, place', ('patterns', {'nargs': '*', 'default': ['*'], 'help': "'C*' U2"}))
command('nets', 'every net and its pins', ('patterns', {'nargs': '*', 'default': ['*'], 'help': "SDA '*USB*'"}))
command('describe', 'a part, pin, net or library symbol (Device:LED) in full', ('targets', {'nargs': '+'}))
command('lib', 'library symbols (or footprints) by name', ('pattern', {'help': "part of the name, or a glob: LM358, 'Device:C*'"}), ('--footprints', FLAG))
command('erc', 'electrical rule check of the open schematic', ('--all', {**FLAG, 'help': 'warnings in full too'}))
command('drc', 'design rule check of the open board', ('--all', {**FLAG, 'help': 'warnings in full too'}),
        ('--parity', {**FLAG, 'help': 'compare with the schematic too'}))
command('overlaps', 'texts on a sheet that sit on each other or on a line', ('--sheet', {'help': 'page number, name or path; default: every one'}))
command('refill', 'fill the zones anew after edits, if KiCad does not do it by itself')
command('sync', 'update the board from the schematic, both as they are open', ('--dry', {**FLAG, 'help': 'only say what would change'}),
        ('--by-reference', {**FLAG, 'help': 'match parts by reference, not by symbol id: after symbols were redrawn'}))
command('rename', 'give a net another name: its labels on every sheet, and on the board', ('old', {}), ('new', {}))
command('undo', 'the last edit: not possible yet, tells what is')
command('save', 'bring the files on disk up to the open documents, for git, kicad-cli and other readers of files', ('--asked', {**FLAG, 'help': 'the person said to save'}))
command('export', 'files from the open documents: ' + ', '.join(KINDS), ('kinds', {'nargs': '+', 'choices': KINDS}),
        ('-o --out', {'required': True}), ('--fields', {'default': 'Reference,Value,Footprint,${QUANTITY}', 'help': 'of the BOM'}))
command('py', 'run Python with sch, pcb, session, show, look and describe at hand; from standard input by default',
        ('file', {'nargs': '?', 'default': '-'}), ('arguments', {'nargs': argparse.REMAINDER}))


def matches(name, patterns):
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def run(a):
    if a.command == 'status':
        print('\n'.join(sessions.state(sessions.find_project(a.project))))
        return 0
    if a.command == 'stop':
        sessions.stop(a.project, a.discard)
        return 0
    s = sessions.start(a.project, a.window) if a.command == 'start' else sessions.connect(a.project)
    if a.command == 'start':
        print(f'{s.project}: {"a KiCad without a window" if s.headless else "in the open KiCad"}')
        for d in s.documents():
            if d.read_only() and a.convert:
                d.convert()
                print(f"{d.name}: converted to this KiCad's format")
            elif d.read_only():
                print(f"{d.name}: read-only, in an older format than this KiCad's. Editing it needs converting, which only the person decides: ask them")
    elif a.command == 'selection':
        print('\n'.join(facts.selection(s)))
    elif a.command == 'show':
        print('\n'.join(show(s, a.targets, not a.no_zoom)))
    elif a.command == 'highlight':
        if not a.nets and not a.off:
            raise Problem('name nets, or --off')
        highlight(s, [s.pcb.net(n) if facts.has_board(s) else s.sch.net(n) for n in a.nets])
    elif a.command == 'look':
        area = tuple(map(float, a.area.split(','))) if a.area else None
        if not (a.targets or area or a.all or a.sheet):
            print("(this KiCad does not tell what the person sees: all of it instead)", file=sys.stderr)
        path, area, scale, what = look(s.sch if a.sch or a.sheet else s.pcb, a.targets, area, a.sheet,
                                       a.layers.split(',') if a.layers else None, a.side, a.out, a.width)
        print(f'{path}\n{what}; x {area[0]:.2f}..{area[2]:.2f}, y {area[1]:.2f}..{area[3]:.2f} mm, {scale:.2f} pixels per mm')
    elif a.command == 'parts':
        board = {p.ref: p for p in s.pcb.parts()} if facts.has_board(s) else {}
        rows, shown = {}, False
        for q in s.sch.parts():
            rows.setdefault(q.ref, [q.value, q.footprint, f'sheet {q.sheet.page_number}' + (' DNP' if q.item.attributes.do_not_populate else '')])
        for ref in sorted({*rows, *board}, key=natural):
            if matches(ref, a.patterns):
                shown = True
                value, footprint, where = rows.get(ref) or [board[ref].value, board[ref].lib, 'not in the schematic']
                b = board.get(ref)
                place = f'{b.at[0]:g},{b.at[1]:g} {b.angle:g}° {b.side}' if b else 'not on the board'
                print(f'{ref}  {value}  {footprint or "-"}  {where}  {place}')
        if not shown:
            print('none')
    elif a.command == 'nets':
        shown = False
        for net, pins in sorted(s.sch.net_pins().items(), key=lambda i: natural(i[0] or '')):
            if net and not net.startswith('unconnected-') and (matches(net, a.patterns) or matches(net.split('/')[-1], a.patterns)):
                shown = True
                print(f'{net}: {facts.names(sorted(map(str, pins), key=natural), 30)}')
        if not shown:
            print('none')
    elif a.command == 'describe':
        for t in a.targets:
            print('\n'.join(facts.describe(s, t)))
    elif a.command == 'lib':
        libraries = s.libraries('footprint' if a.footprints else 'symbol')
        nickname, colon, name = a.pattern.lower().rpartition(':')
        some = [l for l in libraries if fnmatch.fnmatch(l.lower(), nickname)] if colon else []
        if colon and not some:
            raise Problem(f'no library {nickname!r}; there are: ' + facts.names(libraries, 300))
        kind = LibraryType.LT_FOOTPRINT if a.footprints else LibraryType.LT_SYMBOL
        if not some:  # those named are loaded as they are asked for
            if s.headless:  # with a window KiCad loads them itself
                s.client.load_all_libraries(kind)
            s.client.wait_for_libraries(kind, timeout_s=300)
        found = [f'{i.library}:{i.name}' for i in s.client.get_library_items(kind, some)
                 if fnmatch.fnmatch(i.name.lower() if colon else f'{i.library}:{i.name}'.lower(), name if colon and glob.has_magic(name) else f'*{name}*')]
        print('\n'.join(found[:60]) + (f'\n... {len(found)} in all' if len(found) > 60 else '') if found else 'none')
    elif a.command in ('erc', 'drc'):
        document = s.sch if a.command == 'erc' else s.pcb
        markers = document.erc() if a.command == 'erc' else document.drc(a.parity)
        lines, errors = facts.violations(document, markers, a.all)
        if a.command == 'drc':
            bare = document.unfilled()
            print((f'zones WITHOUT COPPER: {", ".join(bare)}. ' if bare else '') + (
                'Zones were refilled first' if s.headless and not document.read_only() else
                'Zones are judged as they were last filled: after edits `kc refill` first'))
        print('\n'.join([f'{a.command.upper()}: {errors} errors, {sum(not m.excluded for m in markers) - errors} warnings'] + lines))
        return 1 if errors else 0
    elif a.command == 'overlaps':
        for sheet in [a.sheet] if a.sheet else [n for n, *_ in s.sch.sheets()]:
            print(f'sheet {sheet}:' + (''.join(f'\n  {x:.1f},{y:.1f} {what}' for x, y, what in overlaps(s.sch, sheet)) or ' nothing'))
    elif a.command == 'refill':
        s.pcb.refill()
    elif a.command == 'sync':
        changes, new = s.pcb.sync(a.dry, a.by_reference)
        print('\n'.join(changes) or 'the board has it all already')
        if new:
            print(f'new on the board, to be placed: {" ".join(new)}')
    elif a.command == 'rename':
        # a pad that no pin has is told each time and is no change
        ahead = facts.has_board(s) and [l for l in s.pcb.sync(dry_run=True)[0] if not l.startswith('No net found for component')]
        old = s.sch.net(a.old)
        with s.sch.edit(f'Rename net {old} to {a.new}') as e:
            e.rename_net(old, a.new)
        if ahead:
            print('The board is as it was: other changes of the schematic wait for it too. `kc sync --dry` tells them, `kc sync` brings all')
        elif facts.has_board(s):
            print('\n'.join('board: ' + l for l in s.pcb.sync()[0]))
            for o, new in e.renamed.items():
                if o in s.pcb.lost:
                    with s.pcb.edit(f'Copper of {o} to {new}') as copper:
                        copper.assign(s.pcb.lost[o], new)
    elif a.command == 'undo':
        raise Problem('KiCad cannot be asked to undo yet. Make the reverse edit (`kc rename` back, `e.move` back, `e.remove(..., stubs=True)`). ' + (
            '`kc stop --discard` drops everything since the last save' if s.headless else
            'Or ask the person for ctrl+z in that editor: each edit is one step, under the name you gave it'))
    elif a.command == 'save':
        for name, written in s.flush(a.asked):
            print(f'{name}: {"saved" if written else "nothing to save"}')
    elif a.command == 'export':
        if not s.headless and any(d.modified() for d in s.documents()):
            print('(with unsaved edits: these files are ahead of the ones on disk)', file=sys.stderr)
        print('\n'.join(export(s, a.kinds, a.out, a.fields.split(','))))
    elif a.command == 'py':
        if a.file != '-' and not os.path.exists(a.file):
            raise Problem(f'no file {a.file}')
        source = sys.stdin.read() if a.file == '-' else open(a.file).read()
        names = {'session': s, 'Problem': Problem, '__name__': '__main__',
                 'show': lambda *t, **o: show(s, t, **o), 'look': look,
                 'describe': lambda t: print('\n'.join(facts.describe(s, t))), **{('sch' if d.name == 'schematic' else 'pcb'): d for d in s.documents()}}
        sys.argv = [a.file, *a.arguments]
        script = 'stdin' if a.file == '-' else a.file
        try:
            exec(compile(source, script, 'exec'), names)
        except SystemExit:
            raise
        except Exception as error:
            frames = traceback.extract_tb(error.__traceback__)
            lines = [f.lineno for f in frames if f.filename == script]
            if isinstance(error, (Problem, ApiError, ConnectionError)):
                raise Problem(f'{script}, line {lines[-1]}: {error}') from None
            # Of a mistake in the script its own lines; all of it if it went wrong further in
            inner = frames[-1].filename != script and not isinstance(error, TypeError)
            told = traceback.TracebackException.from_exception(error)
            told.stack = traceback.StackSummary.from_list(f for f in frames[1:] if inner or f.filename == script)
            print(''.join(told.format()), end='', file=sys.stderr)
            return 1
    return 0


try:
    sys.exit(run(p.parse_args()))
except Problem as problem:
    sys.exit(f'kc: {problem}')
except (ApiError, ConnectionError) as error:
    sys.exit(f'kc: {error}')
