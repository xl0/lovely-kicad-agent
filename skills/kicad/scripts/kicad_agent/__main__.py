"""kc: a person's open KiCad, from the command line. Millimetres; parts by reference, pins as U1.3, nets by name."""
import argparse
import fnmatch
import sys
import traceback

from kipy.errors import ApiError, ConnectionError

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
command('parts', 'every part: reference, value, footprint, place', ('pattern', {'nargs': '?', 'default': '*', 'help': 'C*'}))
command('nets', 'every net and its pins', ('pattern', {'nargs': '?', 'default': '*'}))
command('describe', 'a part, pin or net in full', ('targets', {'nargs': '+'}))
command('lib', 'library symbols (or footprints) by name', ('pattern', {'help': '*LM358*'}), ('--footprints', FLAG))
command('erc', 'electrical rule check of the open schematic', ('--all', {**FLAG, 'help': 'warnings in full too'}))
command('drc', 'design rule check of the open board', ('--all', {**FLAG, 'help': 'warnings in full too'}),
        ('--parity', {**FLAG, 'help': 'compare with the schematic too'}))
command('overlaps', 'texts on a sheet that sit on each other or on a line', ('--sheet', {'help': 'page number, name or path; default: every one'}))
command('refill', 'fill the zones anew after edits, if KiCad does not do it by itself')
command('sync', 'update the board from the schematic, both as they are open', ('--dry', {**FLAG, 'help': 'only say what would change'}),
        ('--by-reference', {**FLAG, 'help': 'match parts by reference, not by symbol id: after symbols were redrawn'}))
command('save', 'bring the files on disk up to the open documents, for git, kicad-cli and other readers of files', ('--asked', {**FLAG, 'help': 'the person said to save'}))
command('export', 'files from the open documents: ' + ', '.join(KINDS), ('kinds', {'nargs': '+', 'choices': KINDS}),
        ('-o --out', {'required': True}), ('--fields', {'default': 'Reference,Value,Footprint,${QUANTITY}', 'help': 'of the BOM'}))
command('py', 'run Python with sch, pcb, session, show, look and describe at hand; from standard input by default',
        ('file', {'nargs': '?', 'default': '-'}), ('arguments', {'nargs': argparse.REMAINDER}))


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
        rows = {}
        for q in s.sch.parts():
            rows.setdefault(q.ref, [q.value, q.footprint, f'sheet {q.sheet.page_number}' + (' DNP' if q.item.attributes.do_not_populate else '')])
        for ref in sorted({*rows, *board}, key=natural):
            if fnmatch.fnmatch(ref, a.pattern):
                value, footprint, where = rows.get(ref) or [board[ref].value, board[ref].lib, 'not in the schematic']
                b = board.get(ref)
                place = f'{b.at[0]:g},{b.at[1]:g} {b.angle:g}° {b.side}' if b else 'not on the board'
                print(f'{ref}  {value}  {footprint or "-"}  {where}  {place}')
    elif a.command == 'nets':
        for net, pins in sorted(s.sch.net_pins().items(), key=lambda i: natural(i[0] or '')):
            if net and not net.startswith('unconnected-') and (fnmatch.fnmatch(net, a.pattern) or fnmatch.fnmatch(net.split('/')[-1], a.pattern)):
                print(f'{net}: {facts.names(sorted(map(str, pins), key=natural), 30)}')
    elif a.command == 'describe':
        for t in a.targets:
            print('\n'.join(facts.describe(s, t)))
    elif a.command == 'lib':
        if s.headless:  # with a window KiCad loads them itself
            s.client.load_all_libraries()
        s.client.wait_for_libraries()
        ids = (s.client.get_library_footprints if a.footprints else s.client.get_library_symbols)()
        found = [f'{i.library}:{i.name}' for i in ids]
        found = [f for f in found if fnmatch.fnmatch(f.lower(), f'*{a.pattern.lower()}*')]
        print('\n'.join(found[:60]) + (f'\n... {len(found)} in all' if len(found) > 60 else '') if found else 'none')
    elif a.command in ('erc', 'drc'):
        document = s.sch if a.command == 'erc' else s.pcb
        markers = document.erc() if a.command == 'erc' else document.drc(a.parity)
        lines, errors = facts.violations(document, markers, a.all)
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
    elif a.command == 'save':
        for name, written in s.flush(a.asked):
            print(f'{name}: {"saved" if written else "nothing to save"}')
    elif a.command == 'export':
        if any(d.modified() for d in s.documents()):
            print('(with unsaved edits: these files are ahead of the ones on disk)', file=sys.stderr)
        print('\n'.join(export(s, a.kinds, a.out, a.fields.split(','))))
    elif a.command == 'py':
        source = sys.stdin.read() if a.file == '-' else open(a.file).read()
        names = {'session': s, 'Problem': Problem, '__name__': '__main__',
                 'show': lambda *t, **o: show(s, t, **o), 'look': look,
                 'describe': lambda t: print('\n'.join(facts.describe(s, t))), **{('sch' if d.name == 'schematic' else 'pcb'): d for d in s.documents()}}
        sys.argv = [a.file, *a.arguments]
        try:
            exec(compile(source, 'stdin' if a.file == '-' else a.file, 'exec'), names)
        except (Problem, SystemExit):
            raise
        except Exception:
            kind, value, trace = sys.exc_info()
            traceback.print_exception(kind, value, trace.tb_next)  # without this frame
            return 1
    return 0


try:
    sys.exit(run(p.parse_args()))
except Problem as problem:
    sys.exit(f'kc: {problem}')
except (ApiError, ConnectionError) as error:
    sys.exit(f'kc: {error}')
