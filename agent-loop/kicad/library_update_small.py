"""Updates from the libraries where it hurts, on small projects made for it (small.py): nets that change without a pin that moves, what a library
symbol has beside what ERC looks at, units, broken libraries, undo in mixed blocks, pads that come off tracks or touch others."""
import contextlib
import os
import re
import tempfile
import time

from support import Headless, note, ok, read, same  # first: it finds kipy

import small
from library_update import footprints, later, names, nets, symbols
from small import ROOT, label, pad, pin, placed, prop, sheet, symbol, track, uid, wire
from transactions import FAILED, OK, bad, raw, status
from kipy.board_types import Group
from kipy.proto.common.commands import library_commands_pb2 as library
from kipy.proto.common.types.base_types_pb2 import LockedState
from kipy.proto.schematic.schematic_editing_pb2 import MS_NETS_WOULD_CHANGE, MS_OK

TOP, A, B = f'/{ROOT}', f'/{ROOT}/{uid("A")}', f'/{ROOT}/{uid("B")}'  # the sheet itself, and the two uses of sub.kicad_sch


@contextlib.contextmanager
def opened(document, **made):
    with tempfile.TemporaryDirectory(prefix='kicad-small-') as d, Headless(small.project(f'{d}/small', **made), document, malloc=True) as h:
        d = h.kicad.get_schematic() if document == 'schematic' else h.kicad.get_board()
        d.save()
        yield h, d


def rewrite(path, text):
    with open(path, 'w') as f:
        f.write(text)
    later[0] += 10
    os.utime(path, (time.time() + later[0],) * 2)


def new_symbols(h, *library_symbols):
    rewrite(f'{h.dir}/my.kicad_sym', small.symbols_file(library_symbols))


def placed_symbols(s):
    return [p for path in s.iter_sheets() for p in s.for_sheet(path).get_symbols()]


def of(s, ref):
    return next(p for p in placed_symbols(s) if p.reference == ref)


def two(name='my:R2', y=0, **more):
    """Two pins, left and right"""
    return symbol(name, {1: [pin(1, 'A', -5.08, 0), pin(2, 'B', 5.08, y, 180)]}, **more)


def dual(y=0, hidden=None, units=2, **more):
    """Two units with pins 1, 2 and 3, 4; `hidden` is the name of a power pin 9 that one can't see. `y` moves pin 3"""
    pins = {u: [pin(2 * u - 1, f'A{u}', -5.08, y if u == 2 else 0), pin(2 * u, f'B{u}', 5.08, 0, 180)] for u in range(1, units + 1)}
    if hidden:
        pins[1].append(pin(9, hidden, 0, -10, 90, 'power_in', 'hide'))
    return symbol('my:DUAL', pins, **more)


def power(kind='(power global)'):
    return symbol('my:VX', {1: [pin(1, 'VX', 0, 0, 90, 'power_in')]}, ref='#PWR', extra=kind)


def refused_and_told(h, s, what, expect, before, **options):
    """Nothing is done unasked, a dry run says the same, and asked for it the nets are others indeed"""
    start = raw(s)
    dry = symbols(s, dry=True, **options)
    same(f'{what}: a dry run changes nothing', start, raw(s))
    told = {(c.description, c.old_net, c.new_net) for c in dry.net_changes}
    ok('  it tells the nets', dry.status == MS_OK and expect <= told, told)
    answer = symbols(s, **options)
    ok('  not done unasked', answer.status == MS_NETS_WOULD_CHANGE and answer.message, answer.message)
    same('  nothing changed', start, raw(s))
    answer = symbols(s, anyway=True, **options)
    s.save()
    ok('  done if asked for, and the nets are others', answer.status == MS_OK and nets(h) != before)


def net_changes(_):
    """Whatever changes nets is told and not done unasked, though no pin moves: on every use of a sheet and in every design variant"""
    dual_pins = (1, 2, 3, 4)
    sub = [placed('power below', 'my:VX', 150, 100, [(A, '#PWR1', 1), (B, '#PWR2', 1)], pins=(1,)), wire(150, 100, 160, 100), label('BELOW', 160, 100),
           placed('load below', 'my:R2', 165.08, 100, [(A, 'R1', 1), (B, 'R2', 1)]),
           # one symbol, unit 1 on the first use of the sheet, unit 2 on the second
           placed('U5', 'my:DUAL', 100, 100, [(A, 'U5', 1), (B, 'U5', 2)], pins=dual_pins), wire(90, 100, 94.92, 100), label('IN', 90, 100)]
    top = [sheet('A', 'sub.kicad_sch', 30, 30, 2), sheet('B', 'sub.kicad_sch', 60, 30, 3),
           placed('power', 'my:VX', 150, 100, [(TOP, '#PWR3', 1)], pins=(1,)), wire(150, 100, 160, 100), label('TOP', 160, 100), placed('load', 'my:R2', 165.08, 100, [(TOP, 'R3', 1)]),
           placed('J1', 'my:J', 100, 150, [(TOP, 'J1', 1)]), wire(90, 150, 94.92, 150), label('LEFT', 90, 150), wire(105.08, 150, 110, 150), label('RIGHT', 110, 150)]
    now = [power(), two('my:J', ref='J'), two(), dual()]
    made = dict(library=now, items=top, sub=sub)
    for what, expect, new in (
            ('a power symbol only for its own sheet', {('R2 pin 1', 'VX', '/B/VX'), ('R3 pin 1', 'VX', '/VX')}, [power('(power local)'), *now[1:]]),
            ('one that is no power symbol any more', {('R2 pin 1', 'VX', '/B/BELOW'), ('R3 pin 1', 'VX', '/TOP')}, [power(''), *now[1:]]),
            ('pins joined inside', {('J1 pin 2', '/RIGHT', '/LEFT')}, [now[0], two('my:J', ref='J', extra='(jumper_pin_groups ("1" "2"))'), *now[2:]]),
            ('a pin of the unit on the second use of the sheet', {('U5 pin 3', '/B/IN', 'unconnected-(U5B-A2-Pad3)')}, [*now[:3], dual(y=2.54)]),
            ('a hidden power pin on a net that is there', {('U5 pin 9', '', 'VX')}, [*now[:3], dual(hidden='VX')])):
        with opened('schematic', **made) as (h, s):
            before = nets(h)
            new_symbols(h, *new)
            refused_and_told(h, s, what, expect, before)
    items = [*top, placed('U7', 'my:DUAL', 200, 60, [(TOP, 'U7', 1)], pins=(*dual_pins, 9))]
    with opened('schematic', library=[*now[:3], dual(hidden='VX')], items=items, sub=sub) as (h, s):
        before = nets(h)
        new_symbols(h, *now[:3], dual(hidden='VY'))
        refused_and_told(h, s, 'a hidden power pin with another name', {('U7 pin 9', 'VX', 'VY')}, before)

    maps = lambda one, other: (f'(associated_footprints (footprint "my:F1" (map "M")) (footprint "my:F2" (map "N"))) (pin_maps '
                               f'(pin_map "M" (entry "1" "{one[0]}") (entry "2" "{one[1]}")) (pin_map "N" (entry "1" "{other[0]}") (entry "2" "{other[1]}"))) ')
    wired = [wire(90, 100, 94.92, 100), label('IN', 90, 100), wire(105.08, 100, 110, 100), label('OUT', 110, 100)]
    for what, new, lite in ('a pin map, which says what pad a pin goes to', maps('21', '12'), ''), ('one for the footprint of a design variant', maps('12', '21'), " in variant 'Lite'"):
        old = two('my:MAPPED', footprint='my:F1', tail=maps('12', '12') if lite else '')
        part = placed('U1', 'my:MAPPED', 100, 100, [(TOP, 'U1', 1)], footprint='my:F1', variants='(variant (name "Lite") (field (name "Footprint") (value "my:F2")))')
        with opened('schematic', library=[old], items=[part, *wired]) as (h, s):
            before = nets(h)
            new_symbols(h, two('my:MAPPED', footprint='my:F1', tail=new))
            start = raw(s)
            answer = symbols(s)
            ok(f'{what}: stays, and is told', [r.status for r in answer.symbols] == [library.LUS_UNCHANGED] and answer.symbols[0].kept, answer)
            same('  nothing changed', start, raw(s))
            dry = symbols(s, [of(s, 'U1')], dry=True, reset_pin_maps=True)
            told = {(c.description, c.old_net, c.new_net) for c in dry.net_changes}
            ok('  asked for the library\'s: the nets are told', told == {(f'U1 pin 1{lite}', '/IN', '/OUT'), (f'U1 pin 2{lite}', '/OUT', '/IN')}, told)
            ok('  and it is not done unasked', symbols(s, [of(s, 'U1')], reset_pin_maps=True).status == MS_NETS_WOULD_CHANGE and raw(s) == start)
            ok('  done if asked for', symbols(s, [of(s, 'U1')], reset_pin_maps=True, anyway=True).status == MS_OK)
            s.save()
            ok('  the netlist is another' if not lite else '  the netlist of the variant shown is not', (nets(h) != before) != bool(lite))
            ok('  and nothing is left', not symbols(s).symbols, symbols(s))


def all_of_it(_):
    """All that a file holds of a library symbol arrives, and the symbol is as in the library then; units go together; what can't be read is named"""
    old = two('my:X')
    text = lambda a, b: old.replace(a, b, 1)
    assert old != text('"B"', '"NEW"') and old != text('(in_bom yes)', '(in_bom no)')
    news = {'name of a pin': text('"B"', '"NEW"'), 'alternate function of a pin': two('my:X').replace('(number "2" (effects (font (size 1.27 1.27))))', '(number "2" (effects (font (size 1.27 1.27)))) (alternate "SDA" input line)'),
            'pin names hidden': two('my:X', extra='(pin_names (offset 0) (hide yes))'), 'pin numbers hidden': two('my:X', extra='(pin_numbers (hide yes))'),
            'keywords': two('my:X', props=prop('ki_keywords', 'new')), 'footprint filters': two('my:X', props=prop('ki_fp_filters', 'SOT*')), 'length of a pin': text('(length 2.54)', '(length 1.27)'),
            'not in BOM': text('(in_bom yes)', '(in_bom no)'), 'a private field': two('my:X', props=prop('Note', 'new', private=True))}
    items = [placed(f'U{i}', 'my:X', 100, 100 + 30 * i, [(TOP, f'U{i}', 1)]) for i in (1, 2)]
    with opened('schematic', library=[old], items=items) as (h, s):
        for what, new in news.items():
            new_symbols(h, new)
            before = raw(s)
            answer = symbols(s)
            ok(f'{what}: arrives', names(answer.symbols) == ['U1', 'U2'] and raw(s) != before, answer.symbols)
            ok('  and is there', not symbols(s).symbols and names(symbols(s, [of(s, 'U1')]).symbols, 'unchanged') == ['U1'])
            new_symbols(h, old)
            symbols(s)
        new_symbols(h, news['name of a pin'])
        start = raw(s)
        ok('one part alone gets a pin\'s new name', names(symbols(s, [of(s, 'U1')]).symbols) == ['U1'])
        s.save()
        pin_names = lambda ref: sorted(p.name for p in of(s, ref).definition.pins)
        ok('  it alone', (pin_names('U1'), pin_names('U2')) == (['A', 'NEW'], ['A', 'B']), (pin_names('U1'), pin_names('U2')))
        ok('  in the file too', read(h.schematic).count(b'"NEW"') == 1 and read(h.schematic).count(b'(lib_name "X_1")') == 1, re.findall(rb'\(lib_name [^)]*\)', read(h.schematic)))
        ok('  then the other', names(symbols(s).symbols) == ['U2'], symbols(s))
        ok('  nor is a trace of it left', not symbols(s).symbols and start != raw(s))

    items = [placed('U7A', 'my:DUAL', 200, 100, [(TOP, 'U7', 1)], pins=(1, 2, 3, 4)), placed('U7B', 'my:DUAL', 200, 150, [(TOP, 'U7', 2)], pins=(1, 2, 3, 4)),
             placed('U8A', 'my:DUAL', 230, 100, [(TOP, 'U8', 1)], pins=(1, 2, 3, 4)), placed('U8B', 'my:DUAL', 230, 150, [(TOP, 'U8', 2)], pins=(1, 2, 3, 4), extra='(locked yes)')]
    with opened('schematic', library=[dual()], items=items) as (h, s):
        new_symbols(h, dual(datasheet='new'))
        answer = symbols(s)
        ok('one unit is locked: none of that part is touched', (names(answer.symbols), names(answer.symbols, 'locked')) == (['U7'] * 2, ['U8'] * 2), answer)
        new_symbols(h, dual(units=1))
        start = raw(s)
        answer = symbols(s)
        ok('the library has fewer units: no unit goes', names(answer.symbols, 'does_not_fit') == ['U7', 'U7', 'U8', 'U8'] and raw(s) == start, answer)

    mine = placed('U1', 'my:X', 100, 100, [(TOP, 'U1', 1)], props=prop('Note', 'my own words', private=True))
    with opened('schematic', library=[two('my:X', props=prop('Note', 'old', private=True))], items=[mine]) as (h, s):
        new_symbols(h, two('my:X', props=prop('Note', 'new', private=True), datasheet='new.pdf'))
        answer = symbols(s)
        ok('a private field that was changed here stays, and is told', b'"my own words"' in raw(s) and [f.new_text for f in answer.symbols[0].kept_fields] == ['new'], answer)
        file = f'{h.dir}/my.kicad_sym'
        whole = read(file).decode()
        for what, spoil in ('cut in half', lambda: rewrite(file, whole[:len(whole) // 2])), ('gone', lambda: os.remove(file)):
            spoil()
            start = raw(s)
            told = [[(r.status, r.message) for r in symbols(s).symbols] for _ in range(2)]
            ok(f'the library is {what}: said with its name, each time', told[0] == told[1] and [t for t, _ in told[0]] == [library.LUS_NOT_FOUND] and 'my.kicad_sym' in told[0][0][1], told)
            same('  nothing changed', start, raw(s))
            rewrite(file, whole)
            ok('  mended, it is read again', not symbols(s).symbols, symbols(s))


def alternates(_):
    """The sheet's copy of a symbol that a design variant has instead goes with an update, and comes back if that is not done"""
    old = [two('my:X'), two('my:ALT')]
    part = placed('U1', 'my:X', 100, 100, [(TOP, 'U1', 1)], variants='(variant (name "Lite") (symbol_override "my:ALT"))')
    with opened('schematic', library=old, items=[part, wire(105.08, 100, 110, 100), label('OUT', 110, 100)]) as (h, s):
        ok('nothing to do', not symbols(s).symbols, symbols(s))
        start = raw(s)
        new_symbols(h, two('my:X', y=2.54), two('my:ALT').replace('"B"', '"NEW"'))
        symbols(s, dry=True)
        same('a dry run changes nothing', start, raw(s))
        ok('refused', symbols(s).status == MS_NETS_WOULD_CHANGE)
        same('  nothing changed', start, raw(s))
        answer = s.apply_edits([symbols(s, anyway=True, send=False), bad(s)], 'x')
        ok('done, but an edit behind it fails', answer.status == FAILED, status(answer.status))
        same('  nothing changed', start, raw(s))
        commit = s.begin_commit()
        symbols(s, anyway=True)
        ok('done, in a commit', b'"NEW"' in raw(s))
        s.drop_commit(commit)
        same('  that is dropped: nothing changed', start, raw(s))
        new_symbols(h, two('my:X'), two('my:ALT').replace('"B"', '"NEW"'))
        answer = symbols(s)
        ok('only the variant\'s symbol differs: updated, and told', names(answer.symbols) == ['U1'] and 'my:ALT' in str(answer.symbols[0].differences) and b'"NEW"' in raw(s), answer)
        ok('  then there is nothing to do', not symbols(s).symbols, symbols(s))


def board_copper(_):
    """Tracks that lose a pad, pads that touch what they should not, the nets of new pads; the type and the lock are the board's"""
    netlist = ('IN', 'GND')

    def case(what, old, new, tracks=(), type='smd', others=()):
        """`old` [(number, x, y, index of its net)], `new` [(number, x, y)]"""
        note(what)
        ours = small.footprint('my:F', [pad(n, x, y, net=(i, netlist[i - 1]) if i else None, owner='U1') for n, x, y, i in old], type, placed='U1')
        return opened('board', footprints={'F': small.footprint('F', [pad(n, x, y) for n, x, y, _ in old]), 'G': small.footprint('G', [pad(1, 0, 0)])}, nets=netlist, board=[ours, *tracks, *others]), \
            small.footprint('F', [pad(n, x, y) for n, x, y in new])

    def update(b, h, new):
        rewrite(f'{h.dir}/my.pretty/F.kicad_mod', new)
        start = raw(b)
        dry = footprints(b, dry=True)
        same('  a dry run changes nothing', start, raw(b))
        answer = footprints(b)
        ok('  done as it said', answer == dry, (dry, answer))
        return answer.footprints[0]

    row = [(i, 2 * i, 0, 2 if i == 3 else 1) for i in range(1, 7)]
    opening, new = case('pad 3 is on the middle of a track and moves off it', row, [(n, x, 3 if n == 3 else 0) for n, x, _, _ in row], [track(106, 95, 106, 102, 2), track(102, 100, 95, 100, 1)])
    with opening as (h, b):
        r = update(b, h, new)
        ok('  told, with the net', [(e.pad_number, e.net) for e in r.loose_ends] == [('3', 'GND')], r)
    opening, new = case('a pad moves along its track', row, [(n, x, 1 if n == 3 else 0) for n, x, _, _ in row], [track(106, 95, 106, 102, 2)])
    with opening as (h, b):
        r = update(b, h, new)
        ok('  it stays joined', not r.loose_ends and r.pads, r)
    pair = [(1, -1, 0, 1), (2, 1, 0, 2)]
    foreign = [small.footprint('my:G', [pad(1, 0, 0, net=(2, 'GND'), owner=ref)], placed=ref, at=at) for ref, at in (('U2', (99, 106)), ('U3', (95, 103)))]
    opening, new = case('new pads: of number 1 on a foreign track and a foreign pad, of 2 on nothing, of 3 as well', pair,
                        [(1, -1, 0), (2, 1, 0), (1, -1, 3), (1, -1, 6), (2, 1, 3), (3, 3, 3)], [track(99, 103, 95, 103, 2), track(99, 100, 95, 100, 1)], others=foreign)
    with opening as (h, b):
        r = update(b, h, new)
        ok('  the two that touch are told', [(e.pad_number, e.net, e.item_net) for e in r.shorts] == [('1', 'IN', 'GND')] * 2, r.shorts)
        got = [(p.number, p.net.name) for f in b.get_footprints() if f.reference_field.text.value == 'U1' for p in f.definition.pads]
        ok('  those of 1 and 2 have the net of their number, 3 has none', sorted(got) == [('1', 'IN')] * 3 + [('2', 'GND')] * 2 + [('3', '')], got)
        b.save()
        ok('  DRC finds as many shorts', h.report('drc', h.board).get('shorting_items') == 2, h.report('drc', h.board))
        again = footprints(b, [f for f in b.get_footprints() if f.reference_field.text.value == 'U1']).footprints[0]
        ok('  they are no news to the next update', again.status == library.LUS_UNCHANGED and not again.shorts, again)
    opening, new = case('pad 2 gets the number 1', pair, [(1, -1, 0), (1, 1, 0)], type='through_hole')
    with opening as (h, b):
        r = update(b, h, new)
        got = [p.net.name for f in b.get_footprints() for p in f.definition.pads]
        ok('  it gets the net of that number, and that is told', got == ['IN', 'IN'] and [(p.old_net, p.new_net) for p in r.pads] == [('GND', 'IN')], (got, r))
        ok('  the type is still the board\'s, and that is told', any('type' in k for k in r.kept) and r.still_differs, r)
        ok('  asked for, the library\'s', footprints(b, reset_fabrication_attributes=True).footprints[0].status == library.LUS_UPDATED and b'(attr through_hole)' not in raw(b))
        group = Group()
        group.proto.name, group.item_ids = 'G', [f.id for f in b.get_footprints()]
        b.create_items([group])

        def lock(state):
            g = b.get_groups()[0]
            g.proto.locked = state
            b.update_items([g])
        lock(LockedState.LS_LOCKED)
        rewrite(f'{h.dir}/my.pretty/F.kicad_mod', small.footprint('F', [pad(1, -1, 0, size=1.2), pad(1, 1, 0)]))
        ok('in a locked group it is left alone', names(footprints(b).footprints, 'locked') == ['U1'])
        ok('  but goes by its name', names(footprints(b, list(b.get_footprints())).footprints) == ['U1'])
        lock(LockedState.LS_UNLOCKED)
        ok('  and has got no lock of its own', not any(f.locked for f in b.get_footprints()))


def mixed_window(_):
    """Undo gives back the files as they were, whatever else the block did; also after KiCad's own dialog, which leaves pin maps alone"""
    from windows import SCH, window
    maps = '(associated_footprints (footprint "my:F1" (map "M"))) (pin_maps (pin_map "M" (entry "1" "2") (entry "2" "1"))) '
    old = [two('my:X', footprint='my:F1'), two('my:ALT')]
    part = lambda i, **more: placed(f'U{i}', 'my:X', 100, 60 + 30 * i, [(TOP, f'U{i}', 1)], footprint='my:F1', **more)
    items = [part(1), part(2), part(3, variants='(variant (name "Lite") (symbol_override "my:ALT"))')]
    with tempfile.TemporaryDirectory(prefix='kicad-small-') as d, window(small.project(f'{d}/small', library=old, items=items), SCH, keys='eeschema.InteractiveEdit.updateSymbols\tCtrl+Alt+U\n') as w:
        s = w.kicad.get_schematic()
        s.save()
        file = f'{os.path.dirname(w.project)}/my.kicad_sym'
        scope = s.for_sheet(next(iter(s.iter_sheets())))
        start = raw(s)
        rewrite(file, small.symbols_file([two('my:X', footprint='my:F1', tail=maps).replace('"B"', '"NEW"'), two('my:ALT').replace('"B"', '"OTHER"')]))

        remove = lambda ref='U2': scope.remove_command([of(s, ref).id])
        everything = lambda: symbols(s, anyway=True, send=False)
        for what, edits in ('all', [everything]), ('remove one, then all', [remove, everything]), ('all, then remove one', [everything, remove]), \
                ('all, then remove the one with a variant', [everything, lambda: remove('U3')]):
            answer = s.apply_edits([e() for e in edits], 'x')
            after = raw(s)
            ok(f'{what}: done', answer.status == OK and b'"NEW"' in raw(s) and b'"B"' not in raw(s), f'{status(answer.status)} {answer.message}')
            for step, redo, wanted in ('undone', False, start), ('done again', True, after), ('undone', False, start):
                w.undo('Schematic Editor', redo=redo)
                same(f'  {step}', wanted, raw(s))
        w.key('ctrl+alt+u', title='Schematic Editor')
        w.wait(lambda: any('Update Symbols' in t for t in w.titles()), 'the dialog', 20)
        time.sleep(1.5)
        width, height = next((g[3], g[4]) for g in w.windows() if 'Update Symbols' in g[0])
        w.click(width - 60, height - 25, title='Update Symbols')
        w.wait(lambda: b'"NEW"' in raw(s), 'the update by the dialog', 20)
        w.key('Escape', title='Update Symbols')
        w.wait(lambda: not any('Update Symbols' in t for t in w.titles()), 'the end of the dialog', 20)
        ok('KiCad\'s own dialog updates too, but not the pin maps, for which it wasn\'t asked', b'"OTHER"' in raw(s) and b'pin_map' not in raw(s))
        w.undo('Schematic Editor')
        same('  undone', start, raw(s))
