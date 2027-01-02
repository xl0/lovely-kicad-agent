"""What the footprint libraries cost in memory, and that a library which changes on disk is still read again."""
import glob
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid

from support import Headless, bed, differences, note, ok, read, same, write  # first: it finds kipy

from headless import STOCK
from kipy.common_types import Commit
from kipy.errors import ApiError
from kipy.annotation import AnnotationMatchMode, ForwardAnnotationSettings
from kipy.proto.common.types import DocumentType, LibraryLoadStatus, LibraryTableScope, LibraryType
from kipy.proto.common.types.library_types_pb2 import LibraryTableEntry

# KB of memory for each footprint in the tables: more than one copy of the stock ones takes, less than two
ONE_COPY = 130
# KB that a KiCad at rest may have more than before: it gives back once it has grown by 128 MB since the last time, and that may have been in the middle of a
# fill, with what one takes. 450 MB more, and for good, was what the demo video kept without
GIVEN_BACK = 256 * 1024


def rss(pid):
    """KB"""
    return int(re.search(r'VmRSS:\s+(\d+)', read(f'/proc/{pid}/status').decode())[1])


def sync(k, board, schematic):
    s = ForwardAnnotationSettings()
    s.match_mode = AnnotationMatchMode.AMM_UUID
    s.delete_extra_footprints = s.update_footprints = s.update_fields = True
    return k.update_board_from_schematic(s, board, schematic)


def changed_on_disk(k, board, schematic, library):
    """Another program adds a footprint to a library of the project and changes one the board uses: names, the item and the update have it"""
    nickname = 'footprints'
    b = k.get_board()
    used = next(str(f.definition.id).split(':')[1] for f in b.get_footprints() if str(f.definition.id).startswith(nickname + ':'))
    listed = lambda: {str(n).split(':')[1] for n in k.get_library_footprints() if str(n).startswith(nickname + ':')}
    path = f'{library}/{used}.kicad_mod'
    plain, files = read(path), {os.path.basename(f)[:-10] for f in glob.glob(f'{library}/*.kicad_mod')}
    ok('names of a library: its files', listed() == files, listed() ^ files)

    write(f'{library}/FROM_OUTSIDE.kicad_mod', plain)
    ok('a footprint added on disk: listed', listed() == files | {'FROM_OUTSIDE'}, listed() ^ files)
    os.remove(f'{library}/FROM_OUTSIDE.kicad_mod')
    ok('  removed on disk: gone from the list', listed() == files, listed() ^ files)

    def change(text, seconds):
        """KiCad's time stamps of libraries count seconds"""
        write(path, re.sub(rb'\(descr "[^"]*"\)', f'(descr "{text}")'.encode(), plain, count=1))
        os.utime(path, (time.time() + seconds,) * 2)

    change('CHANGED OUTSIDE', 10)
    ok('one changed on disk: the library gives the new one', 'CHANGED OUTSIDE' in str(k.get_library_footprint(f'{nickname}:{used}', board).proto))
    change('CHANGED AGAIN', 20)
    of = lambda: [f for f in b.get_footprints() if str(f.definition.id) == f'{nickname}:{used}']
    were = len(of())
    b.remove_items(of())
    sync(k, board, schematic)
    ok('  and the next update of the board places it', len(of()) == were and all('CHANGED AGAIN' in str(f.proto) for f in of()), f'{len(of())} placed of {were}')


def libraries(project):
    """All stock footprint libraries without a window: updates of the board load only those they name, listing the names keeps no
    second copy of the footprints, and a library that changes on disk is read again"""
    def every_library(h):
        for d in glob.glob(f'{h.scratch}/cfg/*/'):
            write(f'{d}fp-lib-table', read(f'{os.path.dirname(STOCK)}/template/fp-lib-table'))

    with Headless(project, None, prepare=every_library) as h:
        k, pid = h.kicad, h.process.pid
        schematic, board = k.open_document(h.schematic, DocumentType.DOCTYPE_SCHEMATIC), k.open_document(h.board, DocumentType.DOCTYPE_PCB)
        count = len(glob.glob(f'{STOCK}/*.pretty/*.kicad_mod'))
        start, times = rss(pid), []
        for _ in range(3):
            t = time.time()
            sync(k, board, schematic)
            times.append(time.time() - t)
        used = rss(pid) - start
        note(f'{count} stock footprints; {start // 1024} MB with the documents open; updates took {" ".join(f"{t:.1f}" for t in times)} s')
        ok('three updates of the board load only what they need', used < count * ONE_COPY / 4, f'{used // 1024} MB')

        for turn in ('all footprints', '  listed again', '  after another update of the board'):
            k.load_all_libraries(LibraryType.LT_FOOTPRINT)
            k.wait_for_libraries(LibraryType.LT_FOOTPRINT, timeout_s=200)
            found = len(k.get_library_footprints())
            each = (rss(pid) - start) / count
            ok(f'{turn}: one copy in memory', found >= count and each < ONE_COPY, f'{found} listed, {each:.0f} KB for each')
            note(f'{found} listed, {each:.0f} KB for each')
            sync(k, board, schematic)
        changed_on_disk(k, board, schematic, f'{h.dir}/libs/pic_programmer_fp.pretty')


def given_back(project):
    """What rule checks and fills have freed goes back to the system soon after, instead of staying with KiCad for good"""
    with Headless(project, 'board') as h:
        b, pid = h.kicad.get_board(), h.process.pid
        b.run_drc(report_only=True)  # what KiCad keeps for good, such as the libraries the board names
        time.sleep(15)
        first, most = rss(pid), 0
        for _ in range(8):
            b.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=100)
            b.run_drc(report_only=True)
            most = max(most, rss(pid))
        end = time.time() + 30
        while rss(pid) - first > GIVEN_BACK and time.time() < end:
            time.sleep(1)
        note(f'{first // 1024} MB after the first check, {most // 1024} at most in 8 more with a fill each, {rss(pid) // 1024} then')
        ok('memory goes back once KiCad is at rest', rss(pid) - first <= GIVEN_BACK, f'{(rss(pid) - first) // 1024} MB more than after the first')


def undo_fills(project):
    """An undo step holds of the fills only what the edit changed. Client's edits with a fill, the person's own moves and their own fill in turn: undo, redo and undo
    again bring back exactly what was, step by step, in the file saved, with the fills"""
    from changes import contents
    from race import Race
    from windows import PCB, window
    with window(project, PCB) as w:
        r = Race(w)
        b = w.client(100000).get_board()
        b.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=100)
        poured = {z.net.name for z in b.get_zones() if not z.is_rule_area()}
        parts = sorted((f for f in r.footprints if any(p.net.name in poured for p in f.definition.pads)), key=lambda f: (len(f.definition.pads) != 2, f.id.value))[:3]
        path = w.project.removesuffix('pro') + 'pcb'

        def saved():
            """The file, its items in a fixed order (undo puts some back at another place), and what the open board says of its fills"""
            b.save()
            items = sorted(re.split(rb'\n(?=\t\()', re.sub(rb'\n\)\s*$', b'\n', read(path))))
            return b'\n'.join(items), contents(b)

        def fills(state):
            return re.findall(rb'\(filled_polygon.*?\n\t\t\)', state[0], re.S)

        def client(k):
            f = b.get_items_by_id(parts[k % 3].id)[0]
            f.position = type(f.position).from_xy(f.position.x + 300000, f.position.y + 100000)
            ok('  the client moves a part, zones filled', b.apply_edits([b.update_command([f])], 'x', refill_zones=True).changed)

        def person(k):
            r.select(parts[k % 3])
            r.press('m')
            time.sleep(1)  # a large board takes a while to begin it, and to end it
            r.press('Right', 'Right', 'Down', 'Return')
            for _ in range(20):
                time.sleep(2)
                try:
                    return r.select()
                except ApiError as e:
                    if 'begun' not in str(e):  # it is late with the last key
                        raise
            raise TimeoutError('the move does not end')

        def person_fills(k):
            r.press('b')
            time.sleep(2)
            w.client(100000).ping()

        states = [saved()]
        for k, step in enumerate((client, person, client, person_fills, person, person, person_fills, client, client)):
            step(k)
            states.append(saved())
        ok(f'nine steps, {len({s[0] for s in states})} different files, {len({tuple(fills(s)) for s in states})} different fills', len({tuple(fills(s)) for s in states}) >= 5)
        ok('  all with fills', all(fills(s) for s in states))
        for turn in 'undone', 'done again', 'undone', 'done again':
            for k, wanted in enumerate(reversed(states[:-1]) if turn == 'undone' else states[1:], 1):
                w.undo('PCB Editor', redo=turn != 'undone')
                now = saved()
                if now != wanted:
                    same(f'  {turn}, step {k}: the file', wanted[0], now[0])
                    same(f'  {turn}, step {k}: the open board', wanted[1], now[1])
                    return
            ok(f'  all {turn}: the file and the open board step by step as they were', True)
        b.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=100)
        w.undo('PCB Editor')
        same('  filled once more and that undone: as before', states[-1][0], saved()[0])


def without_rings(project, scratch):
    """A copy of the project whose vias and plated holes have no rings on layers where nothing is joined to them"""
    copy = f'{scratch}/{os.path.basename(os.path.dirname(project))}'
    shutil.copytree(os.path.dirname(project), copy, ignore=shutil.ignore_patterns('*.lck', '.history', '*-backups'))
    path = f'{copy}/{os.path.basename(project)}'.removesuffix('pro') + 'pcb'
    text = re.sub(rb'\n\t*\((remove_unused_layers|keep_end_layers) \w+\)', b'', read(path))
    text = re.sub(rb'(\n\t\(via\b.*?)(\n\t\t\(layers [^\n]*\))', rb'\1\2\n\t\t(remove_unused_layers yes)\n\t\t(keep_end_layers no)', text, flags=re.S)
    text = re.sub(rb'(\n\t\t\(pad "[^"]*" thru_hole\b.*?)(\n\t\t\t\(layers [^\n]*\))', rb'\1\2\n\t\t\t(remove_unused_layers yes)\n\t\t\t(keep_end_layers no)', text, flags=re.S)
    write(path, text)
    return f'{copy}/{os.path.basename(project)}'


def undo_rings(project):
    """Which layers a via or a plated hole has a ring on, if those that nothing is joined to are removed, hangs on the fills. Undo and redo of fills, by the person and by the client,
    bring back the rings with them: the file is what it was, and what a fresh fill of a copy makes"""
    from kipy.proto.common.types.base_types_pb2 import KIID
    from windows import PCB, window
    with tempfile.TemporaryDirectory() as scratch, window(without_rings(project, scratch), PCB) as w:
        b = w.client(100000).get_board()
        path = w.project.removesuffix('pro') + 'pcb'
        fill = lambda: b.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=100)
        fill()
        zones = [z for z in b.get_zones() if not z.is_rule_area()]
        nets = {z.net.name for z in zones}
        part = max((f for f in b.get_footprints() if any(p.net.name in nets for p in f.definition.pads)), key=lambda f: (len(f.definition.pads) < 30, len(f.definition.pads), f.id.value))

        def rings(text):
            """Of each via and pad by its id: the layers where a zone gives it a ring"""
            return {m[2]: m[1] for m in re.finditer(rb'\(zone_layer_connections([^)]*)\)(?:(?!zone_layer_connections).)*?\(uuid "([^"]+)"', text, re.S)}

        def saved():
            b.save()
            return b'\n'.join(sorted(re.split(rb'\n(?=\t\()', re.sub(rb'\n\)\s*$', b'\n', read(path)))))

        def clearance(k):
            some = [b.get_items_by_id(z.id)[0] for z in zones]
            for z in some:
                z.clearance = 300000 if k else 900000
            return [b.update_command(some)]

        def moved(k):
            f = b.get_items_by_id(part.id)[0]
            f.position = type(f.position).from_xy(f.position.x + 2540000, f.position.y + 1270000)
            return [b.update_command([f])]

        def no_zone(k):
            return [b.remove_command([max(zones, key=lambda z: z.bounding_box().size.x * z.bounding_box().size.y).id])]

        states, steps = [saved()], []
        for k, edit in enumerate((clearance, moved, clearance, no_zone)):
            steps.append(KIID(value=str(uuid.uuid4())))
            b.apply_edits(edit(k), 'x', refill_zones=True, id=steps[-1])
            states.append(saved())
        all_rings = [rings(s) for s in states]
        ok(f'{len(all_rings[0])} vias and pads, rings changed by four steps', len(all_rings[0]) > 20 and all(x != y for x, y in zip(all_rings, all_rings[1:])),
           [sum(x.get(i) != y.get(i) for i in x) for x, y in zip(all_rings, all_rings[1:])])
        by_client = {'undone': lambda k: b.undo_commit(Commit(steps[-k])), 'done again': lambda k: b.redo_commit(Commit(steps[k - 1]))}
        for who, back, again in ('by the person', *[lambda k, r=r: w.undo('PCB Editor', redo=r) for r in (False, True)]), ('by the client', by_client['undone'], by_client['done again']):
            for turn, go, wanted in ('undone', back, states[-2::-1]), ('done again', again, states[1:]):
                for k, state in enumerate(wanted, 1):
                    go(k)
                    now = saved()
                    a, c = rings(state), rings(now)
                    ok(f'{turn} {who}, step {k}: the rings are as they were', a == c, f'{sum(a.get(i) != c.get(i) for i in a)} are not')
                    same('  and all of the file', state, now)
        for _ in steps:
            w.undo('PCB Editor')
        now = rings(saved())
        copy = f'{os.path.dirname(path)}/fresh.kicad_pcb'
        shutil.copy(path, copy)
        shutil.copy(w.project, copy.removesuffix('pcb') + 'pro')
        subprocess.run([f'{bed.PREFIX}/bin/kicad-cli', 'pcb', 'drc', '--refill-zones', '--save-board', '-o', f'{scratch}/drc.rpt', copy], capture_output=True)
        fresh = rings(read(copy))
        ok('all undone: the rings are those of a fresh fill of a copy', now == fresh, f'{sum(now.get(i) != fresh.get(i) for i in fresh)} are not')


def undo_teardrops(project):
    """Edits make the teardrops round them anew. None stays behind beside its successor, also at vias without rings on layers where nothing is joined to them,
    and undo and redo, by the person and by the client, with fills at once and with zones that are only marked, bring back those that were: in the file, too"""
    import collections
    from kipy.proto.board import board_types_pb2 as bt
    from kipy.proto.common.commands.editor_commands_pb2 import ApplyEdits, ApplyEditsResponse
    from kipy.proto.common.types.base_types_pb2 import KIID
    from kipy.geometry import Vector2
    from kipy.util import pack_any
    from windows import PCB, window
    with window(project, PCB) as w:
        b = w.client(100000).get_board()
        path = w.project.removesuffix('pro') + 'pcb'
        fill = lambda: b.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=100)
        vias = b.get_vias()
        for v in vias:
            v.padstack.unconnected_layer_removal = bt.ULR_REMOVE
        b.update_items(vias)
        fill()

        def teardrops():
            """By layer, net and outline: two alike are one too many"""
            return collections.Counter((z.net.name, str(z.proto.layers), str(z.proto.outline), z.priority) for z in b.get_zones() if z.proto.type == bt.ZT_TEARDROP)

        def saved():
            b.save()
            return b'\n'.join(sorted(re.split(rb'\n(?=\t\()', re.sub(rb'\n\)\s*$', b'\n', read(path)))))

        # Moved parts, and vias of another size: their teardrops on all layers go
        parts = sorted((f for f in b.get_footprints() if len(f.definition.pads) == 2), key=lambda f: f.id.value)[:3]
        some = sorted((v for v in vias if v.net.name and v.net.name != 'GND'), key=lambda v: v.id.value)
        for mark in False, True:
            states, steps = [(saved(), teardrops())], []
            for k in range(6):
                if k % 2:
                    items = b.get_items_by_id([v.id for v in some[k::6]])
                    for v in items:
                        v.diameter += 20000
                else:
                    items = b.get_items_by_id(parts[k // 2].id)
                    items[0].position = Vector2.from_xy(items[0].position.x + 200000, items[0].position.y + 100000)
                steps.append(KIID(value=str(uuid.uuid4())))
                command = ApplyEdits(id=steps[-1], message='x', edits=[pack_any(b.update_command(items))], mark_zones=mark, refill_zones=not mark)
                command.header.document.CopyFrom(b.document)
                b._kicad.send(command, ApplyEditsResponse)
                states.append((saved(), teardrops()))
            changed = [sum(((x[1] - y[1]) + (y[1] - x[1])).values()) for x, y in zip(states, states[1:])]
            ok(f'zones {"only marked" if mark else "filled"}: six edits, {changed} teardrops come or gone', all(changed[1::2]), changed)
            alike = lambda t: sum(n - 1 for n in collections.Counter(key[:3] for key in t.elements()).values())
            fill()
            pairs = alike(states[-1][1]), alike(teardrops())  # a few are as they should be, of two tracks to one place: a fill of all makes all teardrops anew
            ok('  none stays behind beside its successor', pairs[0] <= pairs[1], pairs)
            w.undo('PCB Editor')
            by_client = {'undone': lambda k: b.undo_commit(Commit(steps[-k])), 'done again': lambda k: b.redo_commit(Commit(steps[k - 1]))}
            for who, back, again in ('by the person', *[lambda k, r=r: w.undo('PCB Editor', redo=r) for r in (False, True)]), ('by the client', by_client['undone'], by_client['done again']):
                for turn, go, wanted in ('undone', back, states[-2::-1]), ('done again', again, states[1:]):
                    wrong = []
                    for k, (text, there) in enumerate(wanted, 1):
                        go(k)
                        now, file = teardrops(), saved()
                        if mark:  # rings that zones give follow their fills, which are out of date here
                            text, file = (re.sub(rb'\(zone_layer_connections[^)]*\)', b'', x) for x in (text, file))
                        wrong += [f'step {k}: {sum((there - now).values())} gone, {sum((now - there).values())} that were not there; {differences(text, file)}'] * (now != there or file != text)
                    ok(f'  {turn} {who}: teardrops and file as they were', not wrong, wrong)


def footprints_on_demand(project):
    """The board editor loads no footprint library before one is asked for, and nothing takes one that is not loaded for one that is not there: rule checks of board
    and schematic, a dry run of the board's update and of the parts' own say the same before all are loaded as after. Among the parts are some of a library that
    nobody has, of one that is switched off, and one that its library lacks"""
    from library_update import footprints as library_update
    from support import bed
    from windows import PCB, SCH, window
    with tempfile.TemporaryDirectory() as scratch:
        copy = f'{scratch}/{os.path.basename(os.path.dirname(project))}'
        shutil.copytree(os.path.dirname(project), copy)
        for kind, before in ('pcb', r'(\n\t\(footprint )"'), ('sch', r'(\n\t\t\(property "Footprint" )"(?=\w)'):
            for path in glob.glob(f'{copy}/*.kicad_{kind}'):
                bad = iter(('nobodys:X', 'off:X', 'Resistor_SMD:NO_SUCH'))
                write(path, re.sub(before + r'([^"]+)"', lambda m: f'{m[1]}"{next(bad, m[2])}"', read(path).decode()).encode())
        os.mkdir(f'{copy}/off.pretty')
        table = f'{copy}/fp-lib-table'
        write(table, re.sub(rb'\)\s*$', b'(lib (name "off")(type "KiCad")(uri "${KIPRJMOD}/off.pretty")(options "")(descr "")(disabled))\n)\n', read(table)))
        plain = bed.settings
        bed.settings = lambda directory, version, project, _: plain(directory, version, project, True)
        try:
            w = window(f'{copy}/{os.path.basename(project)}', PCB, SCH)
        finally:
            bed.settings = plain
        with w:
            k = w.client(100000)
            b, s = k.get_board(), k.get_schematic()
            k.wait_for_libraries(timeout_s=100)
            time.sleep(3)

            def loaded():
                return sum(l.status == LibraryLoadStatus.LLS_LOADED for l in k.get_library_statuses(LibraryType.LT_FOOTPRINT))

            def update():
                f = ForwardAnnotationSettings()
                f.match_mode = AnnotationMatchMode.AMM_UUID
                f.update_footprints = f.delete_extra_footprints = f.update_fields = f.dry_run = True
                return k.update_board_from_schematic(f, b.document, s.document)

            def told():
                plain = lambda things: sorted(re.sub(r'[0-9a-f]{8}-[0-9a-f-]{27}', '', str(getattr(x, 'proto', x))) for x in things)
                return {'the rule check of the board': plain(b.run_drc(test_schematic_parity=True, report_only=True)), 'of the schematic': plain(s.run_erc(report_only=True)),
                        "the board's update": plain([update()]), "the footprints' own": plain([library_update(b, b.get_footprints(), dry=True)])}

            ok('both editors open: no footprint library loaded', loaded() == 0, loaded())
            start, first = rss(w.pid), told()
            some = loaded()
            ok('  then only what the board and the schematic name', 0 < some < 30, some)
            k.add_library_table_entry(LibraryTableEntry(nickname='more', type=LibraryType.LT_FOOTPRINT, uri='${KIPRJMOD}/off.pretty', scope=LibraryTableScope.LTS_PROJECT,
                                                        plugin_type='KiCad'), LibraryTableScope.LTS_PROJECT)
            again = told()
            ok("the project's library table read anew: the same", again == first, [(what, x) for what in first for x in again[what] if x not in first[what]][:2])
            writable = {row.nickname: row.writable for row in k.get_library_table(LibraryType.LT_FOOTPRINT, LibraryTableScope.LTS_BOTH).rows}
            folders = {row.nickname: os.access(row.uri, os.W_OK) for row in k.get_library_table(LibraryType.LT_FOOTPRINT, LibraryTableScope.LTS_BOTH, substituted=True).rows}
            ok('writable or not is told of libraries that are not loaded too', {n: w for n, w in writable.items() if n != 'off'} == {n: w for n, w in folders.items() if n != 'off'} and writable['footprints'],
               [n for n in writable if writable[n] != folders[n]][:5])
            count = len(k.get_library_footprints())
            ok('names of all, with a window: loaded for that', count > 10000 and loaded() > 100, f'{count} footprints, {loaded()} libraries')
            note(f'{start // 1024} MB open, {rss(w.pid) // 1024} with all footprint libraries; {some} libraries after the checks')
            for what, answer in told().items():
                ok(f'{what}: the same as with all loaded, {len(answer)} things', answer == first[what], [x for x in answer if x not in first[what]][:1] or first[what][:1])
            lacking = ' '.join(first['the rule check of the board'] + first['of the schematic'])
            ok('the three bad ones are told, and no library that is there', all(x in lacking for x in ('nobodys', 'off', 'NO_SUCH')) and 'was not found at' not in lacking)


def undo_fills_dropped(project):
    """A new edit drops the redo list, and the board is closed with both lists filled: what the other steps share with those stays whole"""
    from changes import contents
    from kipy.proto.common.types.base_types_pb2 import FrameType
    from windows import PCB, window
    with window(project, PCB) as w:
        k = w.client(100000)
        b = k.get_board()
        b.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=100)
        poured = {z.net.name for z in b.get_zones() if not z.is_rule_area()}
        part = min((f for f in b.get_footprints() if any(p.net.name in poured for p in f.definition.pads)), key=lambda f: (len(f.definition.pads) != 2, f.id.value))

        def edit():
            f = b.get_items_by_id(part.id)[0]
            f.position = type(f.position).from_xy(f.position.x + 300000, f.position.y + 100000)
            b.apply_edits([b.update_command([f])], 'x', refill_zones=True)

        states = [contents(b)]
        for _ in range(7):
            edit()
            states.append(contents(b))
        for _ in range(5):
            w.undo('PCB Editor')
        same('seven edits, five undone', states[2], contents(b))
        for _ in range(2):
            w.undo('PCB Editor', redo=True)
        same('  two done again', states[4], contents(b))
        edit()
        after = contents(b)
        w.undo('PCB Editor', redo=True)
        same('  another edit: no redo any more', after, contents(b))
        w.undo('PCB Editor')
        same('  and that undone', states[4], contents(b))
        b.save()
        k.close_editor(FrameType.FT_PCB_EDITOR)
        k.open_editor(FrameType.FT_PCB_EDITOR)
        w.wait(lambda: any('PCB Editor' in t for t in w.titles()), 'the editor again', 60)
        same('closed with both lists filled and opened again: as it was', states[4], contents(w.client(100000).get_board()))


def undo_limit(project):
    """`max_undo_items` 3: of seven steps the oldest four go, one by one, with the parts they deleted and their images of zones, whose fills others share. The last
    three are undone and done again as they were. Under heap checks. The setting is there when the editor opens again; the schematic's steps are counted, too"""
    import race  # noqa: F401  for the heap checks
    from changes import contents
    from kipy.geometry import Vector2
    from windows import PCB, SCH, window
    LIMIT = {'system': {'max_undo_items': 3}}
    with window(project, PCB, SCH, pcbnew=LIMIT, eeschema=LIMIT) as w:
        k = w.client(100000)
        b, s = k.get_board(), k.get_schematic()
        b.refill_zones(poll_interval_seconds=0.1, max_poll_seconds=100)
        poured = {z.net.name for z in b.get_zones() if not z.is_rule_area()}
        parts = sorted((f for f in b.get_footprints() if any(p.net.name in poured for p in f.definition.pads)), key=lambda f: (len(f.definition.pads) != 2, f.id.value))

        def steps(document):
            return len(document.get_unsaved_changes().changes)

        def moved(k):
            f = b.get_items_by_id(parts[0].id)[0]
            f.position = Vector2.from_xy(f.position.x + 300000, f.position.y + 100000)
            return [b.update_command([f])] + [b.remove_command([parts[k].id])] * (k > 0)

        def text(k):
            t = sorted(s.get_text(), key=lambda t: t.id.value)[0]
            t.position = Vector2.from_xy(t.position.x + 1270000, t.position.y)
            return [s.update_command([t])]

        for document, title, edit, more in (b, 'PCB Editor', moved, {'refill_zones': True}), (s, 'Schematic Editor', text, {}):
            states = [contents(document)]
            for n in range(7):
                document.apply_edits(edit(n), 'x', **more)
                states.append(contents(document))
            ok(f'{title}: seven edits, three steps are kept', steps(document) == 3, steps(document))
            for turn, wanted in ('undone', states[4]), ('done again', states[7]), ('undone', states[4]):
                for _ in range(5):
                    w.undo(title, redo=turn == 'done again')
                same(f'  {turn} as far as it goes: three steps', wanted, contents(document))
            document.apply_edits(edit(7), 'x', **more)
            document.apply_edits(edit(8), 'x', **more)
            w.undo(title)
            w.undo(title)
            same('  two more edits, undone', states[4], contents(document))
            document.save()
        k.close_editor(PCB)
        k.open_editor(PCB)
        w.wait(lambda: any('PCB Editor' in t for t in w.titles()), 'the editor again', 60)
        b = w.client(100000).get_board()
        made = [b.apply_edits(moved(n), 'x', refill_zones=True).changed for n in range(4, 9)]  # the parts before are gone
        ok('closed and opened again: of five edits as many', all(made) and steps(b) == 3, f'{made}, {steps(b)}')


def libraries_window(project):
    """With a window, which has loaded the libraries itself: listing the names keeps no second copy, a change on disk is seen"""
    from windows import PCB, SCH, window
    with window(project, PCB, SCH) as w:
        k = w.client(100000)
        board = k.get_board()
        before = 0
        while rss(w.pid) - before > 1024:  # libraries and editors still load
            before = rss(w.pid)
            k.wait_for_libraries(timeout_s=100)
            time.sleep(2)
        k.get_library_footprints()  # the first time it loads them
        before = rss(w.pid)
        count = len(k.get_library_footprints())
        grown = (rss(w.pid) - before) / count
        ok('listing names keeps no second copy', grown < ONE_COPY / 4, f'{count} listed, {grown:.0f} KB more for each')
        changed_on_disk(k, board.document, k.get_schematic().document, f'{os.path.dirname(w.project)}/libs/pic_programmer_fp.pretty')
