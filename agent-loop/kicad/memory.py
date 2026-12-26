"""What the footprint libraries cost in memory, and that a library which changes on disk is still read again."""
import glob
import os
import re
import time

from support import Headless, note, ok, read, write  # first: it finds kipy

from headless import STOCK
from kipy.annotation import AnnotationMatchMode, ForwardAnnotationSettings
from kipy.proto.common.types import DocumentType, LibraryType

# KB of memory for each footprint in the tables: more than one copy of the stock ones takes, less than two
ONE_COPY = 130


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
        before = rss(w.pid)
        count = len(k.get_library_footprints())
        k.get_library_footprints()
        grown = (rss(w.pid) - before) / count
        ok('listing names keeps no second copy', grown < ONE_COPY / 4, f'{count} listed, {grown:.0f} KB more for each')
        changed_on_disk(k, board.document, k.get_schematic().document, f'{os.path.dirname(w.project)}/libs/pic_programmer_fp.pretty')
