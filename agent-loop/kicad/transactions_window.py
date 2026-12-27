"""ApplyEdits beside a person, in a KiCad with windows. Run by transactions.py."""
import os
import random
import re
import threading
import time

from transactions import AGAIN, CHANGED, DEMOS, FAILED, OK, as_read, bad, commands, items_of, new_id, raw, recorded, status, told  # first: it finds kipy

from support import ApiError, note, ok, part, refused, same

from changes import MM, BoardChanges, SheetChanges, contents, new_sheet, shifted
from race import Race, intact
from windows import BOARD_SETUP, PAGE, PCB, SCH, ZOOM, window
from kipy.board_types import Field, Group, Track, Zone
from kipy.common_types import SheetPath
from kipy.geometry import Vector2
from kipy.schematic_types import SchematicText, SheetSymbol

BOARD, SHEET = 'PCB Editor', 'Schematic Editor'


def staged(document, change):
    """The edits that `change` makes, which are taken back. It gets the list of them so far"""
    commit = document.begin_commit()
    try:
        with recorded(document) as edits:
            change(edits)
    finally:
        document.drop_commit(commit)
    return edits


def window_undo(project):
    """Each transaction is one undo step: undone, done again and undone it is exactly what it was"""
    with window(project, PCB, SCH) as w:
        b, s = w.kicad.get_board(), w.kicad.get_schematic()
        s.save()  # merges wires that lie in one line
        for title, d, changes in (BOARD, b, BoardChanges(b)), (SHEET, s, SheetChanges(s)):
            def case(change):
                name = change.__name__.replace('_', ' ')
                base = contents(d)
                edits = staged(d, lambda _: change(changes))
                same(f'{name}: dropped', base, contents(d))
                answer = d.apply_edits(edits, name)
                after = contents(d)
                if 'another sheet' in name:  # a commit leaves such a member out and says so; nothing is left out of a transaction
                    ok(f'{name}: refused', answer.status == FAILED and after == base, f'{status(answer.status)} {answer.message}')
                    return
                ok(f'{name}: made', answer.status == OK and after != base, f'{status(answer.status)} {answer.message}')
                for what, redo, wanted in ('undone', False, base), ('done again', True, after), ('undone', False, base):
                    w.undo(title, redo=redo)
                    same(f'  {what}', wanted, contents(d))

            for change in changes.ALL:
                part(case, change)


def window_unchanged(project):
    """Items sent back as they are cost the person neither an undo step nor their redo list; a sheet on a file in use that has
    sheets of its own goes with one undo, also what it had added to those"""
    with window(project, PCB, SCH) as w:
        b, s = w.kicad.get_board(), w.kicad.get_schematic()
        s.save()
        root = s.for_sheet(next(iter(s.iter_sheets())))
        for title, d, get, all_of in (BOARD, b, lambda: b.get_footprints()[0], b.get_footprints), (SHEET, root, lambda: root.get_symbols()[0], root.get_symbols):
            base = raw(d)
            ok(f'{title}: an edit', d.apply_edits([d.update_command([shifted(get())])], 'x').changed)
            after = raw(d)
            w.undo(title)
            same('  undone', base, raw(d))
            answer = d.apply_edits([d.update_command(all_of())], 'x', [d.as_read(all_of())])
            ok('all sent back as they are: nothing changed', answer.status == OK and not answer.changed, status(answer.status))
            w.undo(title, redo=True)
            same('  the person can still redo', after, raw(d))
            w.undo(title)
        used = s.for_sheet(list(s.iter_sheets())[1])
        inner = new_sheet('inner', 'inner.kicad_sch', 300, 400)
        used.create_items(inner)
        base = raw(s)
        sheet = new_sheet('again', 'pic_sockets.kicad_sch', 300, 400)
        sheet.proto.id.CopyFrom(new_id())
        ok('a sheet on a file in use', root.apply_edits([root.create_command([sheet])], 'x').status == OK)
        after = raw(s)
        for redo, wanted in (False, base), (True, after), (False, base):
            w.undo(SHEET, redo=redo)
            same(f'  {"done again" if redo else "undone"}', wanted, raw(s))


def window_busy(project):
    """While the person moves something it is refused as busy; then, if it is about that, as changed"""
    with window(project, PCB) as w:
        r = Race(w)
        b, item, other = r.b, r.footprints[0], r.footprints[1]
        item, other = b.get_items_by_id([item.id, other.id])
        edit, one = b.update_command([shifted(other)]), b.as_read([item, other])
        base = r.now()
        r.select(item)
        w.key('m', BOARD)
        time.sleep(0.5)
        refused('the person is moving something: busy', lambda: b.apply_edits([edit], 'x', [one]))
        for key in 'Right', 'Right', 'Return':
            w.key(key, BOARD)
            time.sleep(0.3)

        def answered():
            try:
                return b.apply_edits([edit], 'x', [one])
            except ApiError:
                r.press('Return')

        end, answer = time.time() + 10, None
        while not answer and time.time() < end:
            answer = answered()
        ok('they have moved it: refused, as what it relies on has changed', answer.status == CHANGED, f'{status(answer.status)} {answer.message}')
        note(told(answer))
        r.undo()
        same('  undone', base, r.now())
        answer = b.apply_edits([edit], 'x', [one])
        ok('  as it was read again: made', answer.status == OK, f'{status(answer.status)} {told(answer)}')
        r.undo()
        same('  undone', base, r.now())


def window_selection(project):
    """What the person has selected stays selected, by its id: after edits that fail, after such that are made, and undone"""
    with window(project, PCB) as w:
        r = Race(w)
        b, f = r.b, max(r.footprints, key=lambda f: len(f.definition.pads))
        group = r.group('G', r.footprints[1], r.tracks[0])
        base = r.now()
        field = r.fresh(f).reference_field.text
        cases = {'a pad': [f.definition.pads[0]], 'a field': [field], 'a shape': [f.definition.shapes[0]], 'the footprint': [f],
                 'a track': [r.tracks[1]], 'a group': [group], 'several': [r.tracks[1], f.definition.pads[-1], group]}

        def selected():
            # The id of a field is its number, that of its text the item's
            return sorted((i.text if isinstance(i, Field) else i).id.value for i in r.eyes.get_selection())

        def case(name, items):
            def change(_):
                b.update_items([shifted(r.fresh(f)), shifted(r.fresh(r.footprints[1]))])
                for track in r.tracks[:2]:
                    r.widen(track)
                b.update_items(r.fresh(group))
            edits = staged(b, change)
            r.eyes.clear_selection()
            r.eyes.add_to_selection(items)
            wanted = selected()
            ok(f'{name} selected', len(wanted) == len(items), wanted)
            for n in range(len(edits) + 1):
                answer = b.apply_edits([*edits[:n], bad(b), *edits[n:]], 'x')
                if answer.status != FAILED or selected() != wanted:
                    ok(f'  still after edits that failed in place {n}', False, (status(answer.status), selected()))
            same('  failed: nothing changed', base, r.now())
            answer = b.apply_edits(edits, 'x')
            ok('  still after its item was replaced', answer.status == OK and selected() == wanted, selected())
            r.undo()
            same('  undone', base, r.now())
            note(f'after the undo {"the same" if selected() == wanted else len(selected())} selected')

        for name, items in cases.items():
            part(case, name, items)

        r.select(f.definition.pads[0])
        answer = b.apply_edits([b.remove_command([f.id])], 'x')
        ok('deleted: nothing is selected', answer.status == OK and not selected(), selected())


def window_revision(project):
    """`unchanged_since` beside a person: looking and selecting is no change, what they move, undo or set is one"""
    with window(project, PCB) as w:
        r = Race(w)
        b = r.b
        time.sleep(3)  # what comes after the opening
        since = b.revision()
        r.select(r.footprints[0])
        w.kicad.run_action('common.Control.zoomFitScreen')
        r.eyes.clear_selection()
        time.sleep(1)
        ok('selecting and zooming changes nothing', since and b.revision() == since)

        def move():
            r.select(r.footprints[0])
            r.press('m', 'Right', 'Right', 'Return')

        def cancelled():
            r.select(r.footprints[0])
            r.press('m', 'Right', 'Escape')

        def setup():
            w.dialog('Board Setup', BOARD_SETUP, BOARD)
            time.sleep(1)
            w.click(918, 601, 'Board Setup')  # OK; the search field has the focus and takes Return
            w.wait(lambda: not any('Board Setup' in t for t in w.titles()), 'Board Setup to close', 15)

        for name, change in ('moved', move), ('undone', r.undo), ('done again', lambda: r.undo(redo=True)), ('Board Setup closed by OK', setup):
            since = b.revision()
            change()
            time.sleep(0.5)
            answer = b.apply_edits([b.update_command([shifted(r.fresh(r.footprints[1]))])], 'x', unchanged_since=since)
            ok(f'{name}: refused', status(answer.status) == 'AES_DOCUMENT_CHANGED', status(answer.status))
        since = b.revision()
        cancelled()
        note(f'a move that was cancelled {"counts" if b.revision() != since else "does not count"}')


def window_meanwhile(project):
    """GetChangesSince: what the person and others did, step by step, also while KiCad refuses edits"""
    kinds = {getattr(commands, f'DCHK_{n}'): n for n in ('MADE', 'UNDONE', 'REDONE', 'EXTENDED', 'WITHOUT_UNDO')}
    fates = {getattr(commands, f'IFA_{n}'): n for n in ('ADDED', 'CHANGED', 'REMOVED')}
    with window(project, PCB, SCH) as w:
        time.sleep(3)  # what comes after the opening
        w.kicad.get_schematic().save()
        for title, d in (BOARD, w.kicad.get_board()), (SHEET, w.kicad.get_schematic()):
            board = title == BOARD
            scope = d if board else d.for_sheet(next(iter(d.iter_sheets())))
            get = scope.get_footprints if board else scope.get_symbols
            items = sorted((i for i in get() if not i.reference_field.text.value.startswith('#')), key=lambda i: i.id.value)
            mark = d.get_changes_since()
            ok(f'{title}: the first time only the mark', mark.now and mark.complete and not mark.changes, mark)
            mark = mark.now

            def news(what, *wanted):
                """`wanted`: (kind, by the API, the step by the API, {(id, fate)}) of each change; None: any items"""
                nonlocal mark
                time.sleep(0.5)
                answer = d.get_changes_since(mark)
                mark = answer.now
                got = [(kinds[c.kind], c.by_api, c.step_by_api, {(i.id.value, fates[i.fate]) for i in c.items}) for c in answer.changes]
                ok(what, answer.complete and len(got) == len(wanted) and all(g[:3] == x[:3] and (x[3] is None or x[3] <= g[3]) for g, x in zip(got, wanted)),
                   f'{answer.complete} {got}')
                for c in answer.changes:
                    note(f'{kinds[c.kind]} {c.message!r} {c.client_name} +{c.added_count} ~{c.changed_count} -{c.removed_count}: '
                         f'{"; ".join(i.description for i in c.items[:4])}')
                return answer.changes

            def select(item):
                scope.clear_selection()
                scope.add_to_selection(scope.get_items_by_id([item.id]))

            def press(*keys):
                for key in keys:
                    w.key(key, title)
                    time.sleep(0.4)
                w.kicad.ping()

            one, other = items[0].id.value, items[1].id.value
            select(items[0])
            news('  selecting is no change')
            press('m', 'Right', 'Right')
            answer = d.get_changes_since(mark)
            ok('  answers while the person moves something, which is not done yet', answer.complete and not answer.changes, answer.changes)
            press('Return')
            made, = news('  they moved it', ('MADE', False, False, {(one, 'CHANGED')})) or [None]
            w.undo(title)
            undone_, = news('  undid that', ('UNDONE', False, False, {(one, 'CHANGED')})) or [None]
            ok('    the same step', made and undone_ and made.step.value and made.step == undone_.step)
            w.undo(title, redo=True)
            w.undo(title)
            news('  did and undid it again', ('REDONE', False, False, {(one, 'CHANGED')}), ('UNDONE', False, False, {(one, 'CHANGED')}))
            select(items[0])
            press('Delete')
            w.undo(title)
            news('  deleted it, and undid it', ('MADE', False, False, {(one, 'REMOVED')}), ('UNDONE', False, False, {(one, 'ADDED')}))

            step = new_id()
            scope.apply_edits([scope.update_command([shifted(items[1], 2540000)])], 'ours', id=step)
            c, = news('  an edit of ours', ('MADE', True, True, {(other, 'CHANGED')})) or [None]
            ok('    by its id and with our name', c and c.step == step and c.message == 'ours' and c.client_name, c)
            w.undo(title)
            c, = news('  the person undid it', ('UNDONE', False, True, {(other, 'CHANGED')})) or [None]
            ok('    the same step', c and c.step == step and not c.client_name, c)
            scope.apply_edits([bad(scope)], 'x')
            news('  one that failed is none')
            commit = d.begin_commit()
            scope.update_items([shifted(items[1], 2540000)])
            news('  nor is an open commit')
            d.drop_commit(commit)
            news('  nor one that is dropped')
            if board:
                scope.apply_edits([scope.update_command([shifted(items[1], 2540000)])], 'ours', refill_zones=True)
                c = news('  zones filled after an edit belong to it', ('MADE', True, True, None), ('EXTENDED', True, True, None))
                ok('    with our name', len(c) == 2 and c[0].step == c[1].step and c[0].client_name == c[1].client_name != '', c[1:])
                w.undo(title)
                news('  one step for the person', ('UNDONE', False, True, {(other, 'CHANGED')}))
                d.refill_zones()
                c, = news('  a fill of ours', ('MADE', True, True, None)) or [None]
                ok('    with our name', c and c.client_name)
                w.dialog('Board Setup', BOARD_SETUP, BOARD)
                answer = d.get_changes_since(mark)
                ok('  answers under a dialog', answer.complete and not answer.changes, answer.changes)
                time.sleep(1)
                w.click(918, 601, 'Board Setup')
                w.wait(lambda: not any('Board Setup' in t for t in w.titles()), 'Board Setup to close', 15)
                news('  which was closed by OK', ('WITHOUT_UNDO', False, False, None))
            if board:
                new = Zone()
                new.proto.CopyFrom(next(z for z in d.get_zones() if z.net and not z.is_rule_area()).proto)
                new.proto.ClearField('filled_polygons')
                new.priority = 40
            else:
                new = new_sheet('New', 'new.kicad_sch', 200)
            new.proto.id.CopyFrom(new_id())
            scope.apply_edits([scope.create_command([new])], 'new', refill_zones=board)
            news('  something new, which is changed in the same step', ('MADE', True, True, {(new.id.value, 'ADDED')}), *[('EXTENDED', True, True, None)] * board)
            w.undo(title)
            w.undo(title, redo=True)
            w.undo(title)
            gone, there = {(new.id.value, 'REMOVED')}, {(new.id.value, 'ADDED')}
            news('    undone it is gone', ('UNDONE', False, True, gone), ('REDONE', False, True, there), ('UNDONE', False, True, gone))
            w.dialog('Page Settings', PAGE, title)
            w.key('Return', 'Page Settings')
            w.wait(lambda: not any('Page Settings' in t for t in w.titles()), 'Page Settings to close', 15)
            news('  the page settings closed by OK are a step, and no other change', ('MADE', False, False, None))
            d.save()
            news('  saving is no change')
            d.revert()
            d = w.kicad.get_board() if board else w.kicad.get_schematic()
            answer = d.get_changes_since(mark)
            ok('  read from its files again: not complete', not answer.complete and answer.now != mark, answer)
            answer = d.get_changes_since('something')
            ok('  a mark that it never gave: neither', not answer.complete, answer)

    with window(project, PCB, pcbnew={'editing': {'auto_fill_zones': True}}) as w:
        time.sleep(3)
        b = w.kicad.get_board()
        b.clear_selection()
        b.add_to_selection(b.get_footprints())
        mark = b.get_changes_since().now
        w.key('r', BOARD)
        time.sleep(2)
        w.kicad.ping()
        got = [kinds[c.kind] for c in b.get_changes_since(mark).changes]
        ok('zones that KiCad fills by itself belong to the step', got == ['MADE', 'EXTENDED'], got)


def window_points(project):
    """The point editor's handles on a line of a footprint that is replaced"""
    with window(project, PCB) as w:
        r = Race(w)
        footprint, base = r.footprints[0], r.now()
        line = next(s for s in footprint.definition.shapes if hasattr(s, 'end') and s.start.y == s.end.y)
        r.select(line)
        w.kicad.run_action('common.Control.zoomFitSelection')
        time.sleep(0.5)
        answer = r.b.apply_edits([r.b.update_command([r.fresh(footprint)])], 'x')
        ok('its footprint replaced: the line stays selected', answer.status == OK and [i.id.value for i in r.eyes.get_selection()] == [line.id.value])
        x, y = r.right_end()
        before = str(r.fresh(line).proto)
        w.drag(x, y, x, y + 300)
        time.sleep(1)
        ok('  its corner can be dragged', str(r.fresh(line).proto) != before)
        r.undo(1 + answer.changed)
        same('  undone', base, r.now())


def window_schematic_selection(project):
    """The same in the schematic"""
    with window(project, SCH) as w:
        s = w.kicad.get_schematic()
        s.save()
        root = s.for_sheet(next(iter(s.iter_sheets())))
        parts = sorted((p for p in root.get_symbols() if not p.reference.startswith('#')), key=lambda p: p.id.value)
        base = contents(s)
        # The part's value is changed below, so its reference is the field to look at
        cases = {'a symbol': parts[0], 'a field': parts[0].reference_field, 'a wire': root.get_lines()[0]}

        def click(field):
            """The API can't select a field, as it knows no ids of them: a text in its place fills the view, and goes"""
            mark = SchematicText()
            mark.value, mark.position = field.text.value, field.text.position
            mark = root.create_items(mark)[0]
            root.add_to_selection([mark])
            w.key(ZOOM, SHEET)
            time.sleep(0.5)
            root.remove_items([mark])
            _, x, y, width, height = next(at for at in w.windows() if SHEET in at[0])
            w.click(x + width // 2, y + height // 2)
            time.sleep(1)

        def selected():
            return [i.id.value if hasattr(i, 'id') else i.name for i in root.get_selection()]

        def renamed(item):
            item.value += 'x'
            return item

        edits = [root.update_command([renamed(p) for p in root.get_items_by_id([p.id for p in parts[:2]])]),
                 root.move_command(parts[0], Vector2.from_xy(2540000, 0), allow_net_changes=True)]
        for name, item in cases.items():
            root.clear_selection()
            click(item) if name == 'a field' else root.add_to_selection([item])
            wanted = selected()
            ok(f'{name} selected', wanted == [item.name if name == 'a field' else item.id.value], wanted)
            base = contents(s)
            for n in range(len(edits) + 1):
                root.apply_edits([*edits[:n], bad(root), *edits[n:]], 'x')
                now = selected()
                ok(f'  still after edits that failed in place {n}', now == wanted, now)
            same('  nothing changed', base, contents(s))
            if name != 'a wire':
                answer = root.apply_edits(edits, 'x')
                now = selected()
                ok('  still after they were made', answer.status == OK and now == wanted, (status(answer.status), now))
                w.undo(SHEET)
                same('  undone', base, contents(s))


def window_chance(project, seeds=range(20)):
    """Random edits of nested groups and what is in them, whole or with one that fails: made they can be undone and done again,
    failed they leave nothing; the groups are right after each step"""
    with window(project, PCB) as w:
        r = Race(w)
        b = r.b
        parts = [*r.footprints[:2], *r.tracks[:4]]
        middle = r.group('g1', r.group('g0', parts[0], parts[2]), parts[3])
        r.group('g2', parts[1], parts[4])
        r.group('g3', middle, parts[5])
        base = r.now()

        def there():
            found = sorted(b.get_groups(), key=lambda g: g.name)
            for item in parts:
                try:
                    found += b.get_items_by_id(item.id)
                except ApiError:
                    pass
            return found

        def change(dice):
            items = there()
            if not items:
                return 'nothing left'
            item, some = dice.choice(items), dice.sample(items, min(len(items), dice.randint(1, 3)))
            groups = [i for i in items if isinstance(i, Group)]
            what = dice.choice(('delete', 'delete a group', 'regroup', 'regroup', 'group', 'edit', 'edit'))
            if what == 'delete':
                b.remove_items([item])
            elif what == 'delete a group' and groups:
                b.remove_items([dice.choice(groups)])
            elif what == 'regroup' and groups:
                item = dice.choice(groups)
                item.item_ids = [i.id for i in some]
                b.update_items(item)
            elif what == 'group':
                r.group(f'n{dice.randint(0, 99)}', *some)
            elif isinstance(item, Group):
                item.proto.name += 'x'
                b.update_items(item)
            elif isinstance(item, Track):
                item.width += MM // 10
                b.update_items(item)
            else:
                b.update_items(shifted(item))
            return what

        def case(seed):
            dice, story = random.Random(seed), []

            def some(edits):
                for _ in range(dice.randint(2, 5)):
                    before = len(edits)
                    try:
                        story.append(change(dice))
                    except ApiError as e:
                        story.append(f'refused: {str(e)[:40]}')
                        del edits[before:]

            edits = staged(b, some)
            read = as_read(items_of(b, 'board'))
            r.select(*dice.sample(there(), 2))
            if dice.random() < 0.4:
                n = dice.randint(0, len(edits))
                answer = b.apply_edits([*edits[:n], bad(b), *edits[n:]], 'client', read)
                ok(f'{seed}: one fails', answer.status == FAILED, status(answer.status))
                same('  nothing changed', base, r.now())
                wrong = intact(r.eyes)
            else:
                answer = b.apply_edits(edits, 'client', read)
                ok(f'{seed}: made', answer.status == OK, f'{status(answer.status)} {told(answer)}')
                after, wrong, steps = r.now(), intact(r.eyes), int(answer.changed)
                r.undo(steps)
                same('  undone', base, r.now())
                wrong += intact(r.eyes)
                r.undo(steps, redo=True)
                same('  done again', after, r.now())
                wrong += intact(r.eyes)
                r.undo(steps)
                same('  and undone', base, r.now())
            ok('  the groups are right after each step', not wrong, f'{wrong[:3]} {story}')

        for seed in seeds:
            part(case, seed)


def window_autosave(project):
    """With KiCad's autosave on: edits are saved without a question, and what was read counts as unchanged after that, and after
    the file was opened again"""
    os.environ['KICAD_BED_AUTOSAVE'] = '1'
    with window(project, PCB, SCH) as w:
        for kind, d in ('board', w.kicad.get_board()), ('schematic', w.kicad.get_schematic()):
            part_ = (d.get_footprints() if kind == 'board' else d.get_symbols())[0]
            step = new_id()
            edit = d.update_command([shifted(part_, 2540000)])
            answer = d.apply_edits([edit], 'x', id=step)
            read = as_read(items_of(d, kind))
            ok(f'{kind}: made', answer.status == OK and answer.changed, status(answer.status))
            w.wait(lambda: not d.is_document_modified(), f'{kind}: the autosave', 60)
            answer = d.apply_edits([], 'x', read)
            ok('  saved by itself: nothing read counts as changed', answer.status == OK, told(answer))
            ok('  and the id is still known', d.apply_edits([edit], 'x', id=step).status == AGAIN)
            d.revert()
            d = w.kicad.get_board() if kind == 'board' else w.kicad.get_schematic()
            answer = d.apply_edits([], 'x', read)
            ok('  opened again: neither', answer.status == OK, told(answer))
            note(f'the id after that: {status(d.apply_edits([edit], "x", id=step).status)}')


def window_made_again(project):
    """Deleted and made again with the same id: one undo step. A sheet that is shown and goes with edits that fail is shown again"""
    with window(project, PCB, SCH) as w:
        b, s = w.kicad.get_board(), w.kicad.get_schematic()
        s.save()
        paths = list(s.iter_sheets())
        root, below = s.for_sheet(paths[0]), s.for_sheet(paths[1])
        sheet = next(i for i in root.get_items() if isinstance(i, SheetSymbol))
        for title, d, items in (BOARD, b, [b.get_tracks()[0], b.get_footprints()[0]]), (SHEET, root, [root.get_lines()[0], root.get_symbols()[0], sheet]):
            whole = b if d is b else s
            for item in items:
                base = contents(whole)
                answer = d.apply_edits([d.remove_command([item.id]), d.create_command([item])], 'x')
                after = contents(whole)
                ok(f'{type(item).__name__}, deleted and made again', answer.status == OK and len(d.get_items_by_id([item.id])) == 1, answer.message)
                if answer.changed:
                    for what, redo, wanted in ('undone', False, base), ('done again', True, after), ('undone', False, base):
                        w.undo(title, redo=redo)
                        same(f'  {what}', wanted, contents(whole))

        below.focus_on_items(below.get_symbols()[:1])
        time.sleep(1)
        shown, base = [t for t in w.titles() if SHEET in t], contents(s)
        for name, edits in {'deleted': [root.remove_command([sheet.id])],
                            'deleted and made again': [root.remove_command([sheet.id]), root.create_command([sheet])]}.items():
            answer = root.apply_edits([*edits, bad(root)], 'x')
            time.sleep(1)
            now = [t for t in w.titles() if SHEET in t]
            ok(f'the shown sheet {name}, then a bad edit: it is shown', answer.status == FAILED and now == shown, f'{shown} {now} {answer.message}')
            same('  nothing changed', base, contents(s))
        ok('  its symbols can be edited there', below.apply_edits([below.update_command([shifted(below.get_symbols()[0], 2540000)])], 'x').status == OK)
        w.undo(SHEET)
        same('  undone', base, contents(s))
        answer = root.apply_edits([root.remove_command([sheet.id])], 'x')
        time.sleep(1)
        ok('deleted for good: the window shows another', answer.status == OK and [t for t in w.titles() if SHEET in t] != shown, w.titles())
        w.undo(SHEET)
        same('  undone', base, contents(s))


def window_fill(project):
    """The person cancels the fill after an edit: the answer says so, and the next edit fills these zones, too. They are then as
    after a full fill. KiCad knows that zones wait also when that fill is undone, and no longer when it is redone. (On the demo that has zones enough, whatever project is named: takes minutes)"""
    def fills(b):
        """{id of a zone: its fill}"""
        out = {}
        for zone in re.findall(r'\n\t\(zone\n.*?\n\t\)', b.get_as_string(), re.S):
            out[re.search(r'\(uuid "([^"]+)', zone)[1]] = sorted(re.findall(r'\(filled_polygon.*?\n\t\t\)', zone, re.S))
        return out

    def other(a, b_):
        return sum(a[i] != b_.get(i) for i in a)

    with window(f'{DEMOS}/vme-wren/vme-wren.kicad_pro', PCB) as w:
        w.kicad = w.client(600000)
        b = w.kicad.get_board()
        time.sleep(4)
        b.refill_zones()
        start = fills(b)
        # A part with vias, whose nets the ratsnest changes when it moves
        edit = [b.update_command([shifted(next(f for f in b.get_footprints() if f.reference_field.text.value == 'IC14'), 3 * MM)])]
        answers, before, ident = [], set(w.titles()), new_id()

        def asked(what, stale):
            """What an update that changes nothing is told, and the first edit if it is sent again"""
            answer = b.apply_edits([b.update_command([b.get_tracks()[1]])], 'x', refill_zones=True)
            again = b.apply_edits(edit, 'x', refill_zones=True, id=ident)
            commit = b.begin_commit()
            ok(f'  {what}: told that zones are {"" if stale else "not "}stale', (answer.changed, answer.zones_stale, status(again.status), again.zones_stale, b.push_commit(
                commit, 'x', refill_zones=True)) == (False, stale, 'AES_ALREADY_APPLIED', stale, stale), f'{answer.changed} {answer.zones_stale} {status(again.status)} {again.zones_stale}')

        thread = threading.Thread(target=lambda: answers.append(w.client(600000).get_board().apply_edits(edit, 'x', refill_zones=True, id=ident)))
        thread.start()
        seen = []
        while thread.is_alive():
            seen += set(w.titles()) - before - set(seen)
            w.key('Escape', BOARD)  # which waits until the status bar says that it cancels
            time.sleep(0.1)
        thread.join()
        ok('cancelled: the edit is made, and the answer says that zones are stale', answers and answers[0].status == OK and answers[0].zones_stale,
           f'{answers and status(answers[0].status)}, {other(start, fills(b))} zones are filled anew')
        ok('  no window came up for it', not seen, seen)
        asked('an edit that changes nothing', True)
        track = b.get_tracks()[0]
        track.width += 1000
        for undone in True, False:
            answer = b.apply_edits([b.update_command([track])], 'x', refill_zones=True)
            asked('the next edit', False)
            if undone:
                w.undo('PCB Editor')
                asked('that undone', True)
                w.undo('PCB Editor', redo=True)
                asked('redone', False)
                w.undo('PCB Editor')
        now = fills(b)
        b.refill_zones()
        ok('  the next edit fills them', answer.status == OK and not answer.zones_stale and other(start, now), f'{answer.zones_stale} {other(start, now)}')
        ok('  a full fill changes nothing more', not other(now, fills(b)), other(now, fills(b)))


def window_regrouped(project):
    """Parts, wires and labels go to another sheet and to a new one with their ids, in one transaction: one undo step for all sheets,
    whichever of them the person sees"""
    with window(project, SCH) as w:
        s = w.kicad.get_schematic()
        s.save()
        root, below = (s.for_sheet(i) for i in s.iter_sheets())
        box = next(iter(root.get_sheet_symbols()))
        items = [*root.get_symbols(), *root.get_lines(), *root.get_labels(), *root.get_junctions(), *root.get_no_connects(), *root.get_text()]
        there = [*below.get_symbols()][:5]
        sheet = SheetSymbol()
        sheet.proto.CopyFrom(box.proto)
        sheet.proto.id.CopyFrom(new_id())
        del sheet.proto.pins[:]
        sheet.proto.page_number = '9'
        sheet.filename_field.text.value, sheet.name_field.text.value = 'new.kicad_sch', 'New'
        path = SheetPath(root._doc.sheet_path)
        path.proto.path.add().CopyFrom(sheet.proto.id)
        new = root.for_sheet(path)
        for shown in root, below:
            shown.focus_on_items(shown.get_symbols()[:1])
            base = raw(s)
            answer = root.apply_edits([root.remove_command([i.id for i in items]), below.remove_command([i.id for i in there]), root.create_command([sheet]),
                                       new.create_command(items), root.create_command(there)], 'Regroup',
                                      as_read=[root.as_read(items), below.as_read(there)])
            ok('made', answer.status == OK and answer.changed, f'{status(answer.status)} {answer.message}')
            after = raw(s)
            ok('  with their ids', len(new.get_items_by_id([i.id for i in items])) == len(items) and len(root.get_items_by_id([i.id for i in there])) == len(there))
            for what, redo, wanted in ('undone', False, base), ('done again', True, after), ('undone', False, base):
                w.undo(SHEET, redo=redo)
                same(f'  {what}', wanted, raw(s))


CHECKS = {f.__name__: f for f in (window_undo, window_unchanged, window_busy, window_selection, window_points, window_revision, window_meanwhile, window_schematic_selection,
                                  window_chance, window_autosave, window_made_again, window_fill, window_regrouped)}
