#!/usr/bin/python3
"""The skill on scratch copies of KiCad's demo projects, step by step: in a KiCad with windows (a bed), where each step is then
undone, and in one without.

    test_skill.py [--gui | --headless] [--out DIR] [--film]

The demos are those of the source tree, kicad/demos: pic_programmer, and complex_hierarchy for a sheet used twice. DIR gets a
screenshot of each step. Both at once by default, three KiCads. Ends with 1 if something failed.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import bed as beds

DEMOS = f'{os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}/kicad/demos'
PROJECT = f'{DEMOS}/pic_programmer/pic_programmer.kicad_pro'
TWICE = f'{DEMOS}/complex_hierarchy/complex_hierarchy.kicad_pro'

STATE = r'''
import hashlib, re
for d in session.documents():
    text = re.sub(r'\n\t\(property .*', '', d.api.get_as_string())  # the project's text variables: a plot renews them
    print(d.name, hashlib.sha1(text.encode()).hexdigest())
'''
MOVE = "with pcb.edit('Move R8') as e: e.move('R8', by=(-0.05, 0))"
CAPACITOR = '''
with sch.edit('Decouple U1') as e:
    c = e.place('Device:C', at='U1.8', by=(15.24, 2.54), pin=1, value='100n', footprint='Capacitor_SMD:C_0603_1608Metric')
    e.wire(c.pin(1), (109.22, 20.32))
    e.power('GND', c.pin(2))
'''
PLACE = '''
with pcb.edit('Place C8') as e: e.move('C8', to=(173, 112), angle=0)
'''
ROUTE = '''
with pcb.edit('Ground C8') as e:
    e.track('C8.2', (173.8, 113.6), (174.9, 113.6), width=0.3)
    e.via((174.9, 113.6), net='GND')
'''
# Two parts that touch, a wire to a third, a power symbol; then all of it out again
DRAG = "with sch.edit('Move C9') as e: e.move('C9', by=(-2.54, 0))"
SHORT = "with sch.edit('Move R2') as e: e.move('R2', by=(16.51, 0))"  # its pin 1 would come to lie on the wire of R1
ADD_LED = '''
with sch.edit('LED', sheet=1) as e:
    r = e.place('Device:R', at=(254, 177.8), value='1K')
    d = e.place('Device:LED', at=r.pin(2), pin=2, by=(0, 5.08), angle=90)
    f = e.place('Device:R', at=r.pin(1), pin=2, value='0')
    e.wire(r.pin(2), d.pin(2))
    e.wire(f.pin(2), r.pin(1))
    e.power('GND', d.pin(1))
print('parts', r.ref, d.ref, f.ref)
'''
TAKE_LED = '''
with sch.edit('No LED') as e:
    for ref in REFS: e.remove(ref, stubs=True)
'''
UNLED = '''
with pcb.edit('No D9') as e: e.remove('D9', stubs=True)
'''
TEXTS = '''
from kicad_agent.schematic import mm
with sch.edit('Text') as e: e.text('U1', 'value', to=(101.6, 50.3), angle=0)
assert mm(sch.part('U1').item.value_field.text.position) == (101.6, 50.3)
with pcb.edit('Text') as e: e.text('U1', field='value', to=(183, 113))
'''
LOOSE = '''
from kicad_agent.schematic import vec
from kipy.board_types import Track
like = next(t for t in pcb.api.get_tracks() if t.net.name == '/DATA-RB7')
with pcb.edit('A track that touches nothing') as e:
    t = Track()
    t.start, t.end, t.width, t.layer, t.net = vec((200, 133)), vec((205, 133)), like.width, like.layer, like.net
    e.create(t)
'''
UNLOOSE = '''
from kicad_agent.schematic import mm
with pcb.edit('And away') as e: e.remove(next(t for t in pcb.api.get_tracks() if mm(t.start) == (200, 133)))
'''
RENAME = '''
with sch.edit('Rename') as e: e.rename_net('DATA-RB7', 'SERIAL')
'''
# A part with unlike pins in every orientation, a label on each pin: the netlist tells whether our pins are where KiCad's are
ORIENTATIONS = '''
expected = {}
with sch.edit('Orientations', sheet=2) as e:  # below the page, where nothing is
    for i, (angle, mirror) in enumerate((a, m) for a in (0, 90, 180, 270) for m in (None, 'x', 'y')):
        q = e.place('Device:Q_NMOS', at=(40.64 + 25.4 * (i % 6), 226.06 + 25.4 * (i // 6)), angle=angle, mirror=mirror)
        for p in q.pins:
            e.label(f'N{i}_{p.number}', p)
            expected[str(p)] = f'N{i}_{p.number}'
nets = {str(p): n for n, pins in sch.net_pins().items() for p in pins}
wrong = {p: (n, nets.get(p)) for p, n in expected.items() if (nets.get(p) or '').split('/')[-1] != n}
assert len(expected) == 36 and not wrong, wrong
'''
# Where a footprint's pads and text are, on a part turned to an odd angle and then on the back: as KiCad says of each alone
FRAMES = '''
import math
from kicad_agent.schematic import mm
def check(ref):
    part = pcb.part(ref)
    alone = {i.id.value: i for i in pcb.api.get_items_by_id([p.item.id for p in part.pads])}
    for p in part.pads:
        q = mm(alone[p.id].position)
        assert abs(q[0] - p.at[0]) < 1e-3 and abs(q[1] - p.at[1]) < 1e-3, (str(p), p.at, q)
with pcb.edit('Odd angle') as e: e.move('C8', angle=33)
check('C8')
with pcb.edit('Text') as e: e.text('C8', to=(172, 114), angle=0)
assert math.dist(pcb.part('C8').text_at, (172, 114)) < 1e-3, pcb.part('C8').text_at
with pcb.edit('Move and flip') as e:
    e.move('C8', by=(0, 1), angle=30)
    e.flip('C8')
assert pcb.part('C8').side == 'back' and pcb.part('C8').at == (173, 113) and sum(p.ref == 'C8' for p in pcb.parts()) == 1
check('C8')
try:
    with pcb.edit('x') as e: e.flip('C8'), e.move('C8', by=(1, 1))
    raise AssertionError('moved after a flip')
except Problem: pass
with pcb.edit('Text on the back') as e: e.text('C8', to=(172, 114))
assert math.dist(pcb.part('C8').text_at, (172, 114)) < 1e-3, pcb.part('C8').text_at
'''
SELECT = '''
n = pcb.routing(pcb.net('CLOCK-RB6'))
pcb.api.clear_selection()
pcb.api.add_to_selection([i for i in n['items'] if type(i).__name__ == 'Track'][:2])
'''
FAILS_INSIDE = '''
try:
    with pcb.edit('Broken') as e:
        e.move('R8', by=(1, 1))
        1 / 0
except ZeroDivisionError: pass
'''


class Run:
    def __init__(self, env, project, out):
        self.env, self.project, self.out, self.failed = env, project, out, 0
        self.files = [project.replace('.kicad_pro', '.kicad_' + kind) for kind in ('sch', 'pcb')]

    def kc(self, *arguments, code=0, stdin=None):
        r = subprocess.run([beds.SKILL, *arguments, '-p', self.project] if arguments[0] != 'py' else
                           [beds.SKILL, '-p', self.project, *arguments], env=self.env, input=stdin, capture_output=True, text=True)
        text = (r.stdout + r.stderr).strip()
        if code is not None and r.returncode != code:
            self.check(f'kc {" ".join(arguments)} exits with {code}', False, text)
        return text

    def check(self, what, ok, detail=''):
        print(f'{time.time() - began:5.1f} s  {os.path.basename(self.out):8} ', 'ok  ' if ok else 'FAIL', what, flush=True)
        if not ok:
            self.failed += 1
            print('        ' + str(detail).replace('\n', '\n        '))

    def says(self, what, text, *parts):
        self.check(what, all(p in text for p in parts), f'wanted {parts} in:\n{text}')


def steps(run, step):
    """What both kinds of KiCad do. `step(name, editor, function)` is one undo step in that editor."""
    kc, says = run.kc, run.says
    says('describe a net', kc('describe', 'CLOCK-RB6'), 'net /CLOCK-RB6 (class', 'U1.6', 'routed: all joined', 'mm of track')
    says('describe a part', kc('describe', 'U1'), '24Cxx', '8=VCC /pic_sockets/VCC_PIC', 'board:')
    r = kc('describe', 'U5')  # its symbol has two body styles
    run.check('describe a part of two body styles', '14=VDD /pic_sockets/VCC_PIC' in r and 'is due' not in r, r)
    says('describe a library symbol', kc('describe', 'Device:LED'), '1=K (passive) at -3.81,0', 'LED_SMD')
    says('unknown name', kc('describe', 'U99', code=1), 'no part U99')
    says('unknown symbol', kc('describe', 'Device:Lde', code=1), "no symbol 'Device:Lde'")
    says('library by glob', kc('lib', 'Device:LED_R*'), 'Device:LED_RGB\n')
    r = kc('parts', 'U*', 'Q1')
    run.check('several patterns', len(r.splitlines()) == 7 and 'Q1  BC237' in r, r)
    r = kc('py', code=1, stdin="with pcb.edit('x') as e:\n    e.move('R99', by=(1, 1))")
    run.check('a foreseeable error is one line', r.startswith('kc: stdin, line 2: no R99') and '\n' not in r, r)
    says('an edit without `with`', kc('py', code=1, stdin="sch.edit('x').move('R8', by=(1.27, 0))"), 'an edit is a block')
    says('off the grid', kc('py', code=1, stdin="with sch.edit('x', sheet=1) as e: e.wire((10.3, 20.4), (12.7, 20.32))"), '10.16,20.32')
    says('a failing block changes nothing', kc('py', stdin=STATE + FAILS_INSIDE + STATE), 'board')
    before = kc('py', stdin=STATE)
    r = kc('py', stdin=ADD_LED)
    says('parts that touch need no wire', r, 'no wire needed', 'touch at')
    refs = repr(re.search('parts (.*)', r)[1].split())
    says('remove them and what they had', kc('py', stdin=TAKE_LED.replace('REFS', refs)), 'removed with', 'GND', 'wire')
    run.check('and the schematic is as it was', before == (r := kc('py', stdin=STATE)), f'{before}\nbut\n{r}')
    says('move texts', kc('py', stdin=TEXTS), 'U1 value at 101.6,50.3', 'value U1 at 183,113')
    r = kc('py', code=1, stdin=SHORT)
    says('a move that would connect others is refused', r, 'nothing done', 'R1 pin 2: Net-(D2-A) -> /VPP_ON')
    step('drag', 'Schematic', lambda: run.check('move a part with its wires', (r := kc('py', stdin=DRAG)) == 'schematic: Move C9\n  C9 to 142.24,25.4', r))
    step('move', 'PCB', lambda: says('move a part', kc('py', stdin=MOVE), 'R8 to 139.015,91.059'))
    step('capacitor', 'Schematic', lambda: says('add a capacitor', kc('py', stdin=CAPACITOR), 'C8.1: /pic_sockets/VCC_PIC', 'C8.2: GND'))
    says('electrical rules', kc('erc'), 'ERC: 0 errors')
    kc('look', '--sch', 'C8', '-o', f'{run.out}/look-c8-schematic.png')
    says('sync tells first', kc('sync', '--dry'), 'Add C8')
    step('sync', 'PCB', lambda: says('sync', kc('sync'), 'to be placed: C8'))
    step('place', 'PCB', lambda: says('place it', kc('py', stdin=PLACE), 'C8 to 173,112'))
    says('design rules see the open pads', kc('drc', code=None), 'unconnected_items', 'C8.2 [GND]')
    step('route', 'PCB', lambda: says('track and via', kc('py', stdin=ROUTE), '+ via GND'))
    says('and the ground is joined, its zone filled anew', kc('describe', 'GND'), 'routed: all joined')
    r = kc('drc', code=None)
    run.check('design rules: only its other pad is open now', r.count('\nerror') == 1 and 'C8.1 [' in r, r)
    step('unled', 'PCB', lambda: says('remove a part with its track', kc('py', stdin=UNLED), '- D9', 'removed with D9: 1 track of Net-(D9-A)'))
    step('through', 'PCB', lambda: says('a pad that joined two layers', kc('py', stdin=UNLED.replace('D9', 'R18')),
                                        'R18.1 joined tracks of Net-(Q2-C)', 'open now at 152.4,68.58'))
    step('bridge', 'PCB', lambda: kc('py', stdin="with pcb.edit('Via') as e: e.via((152.4, 68.58), net='Net-(Q2-C)')"))
    says('a via there closes it', kc('describe', 'Net-(Q2-C)'), 'routed: all joined')
    kc('look', 'C8', 'U1', '-o', f'{run.out}/look-c8-board.png')
    run.check('pins in every orientation', not (r := kc('py', stdin=ORIENTATIONS, code=None)).count('Error'), r)
    run.check('pads and texts of turned and flipped parts', not (r := kc('py', stdin=FRAMES, code=None)).count('Error'), r)
    kc('export', 'pdf', 'gerbers', 'bom', 'pos', '-o', f'{run.out}/fab')
    says('files', ' '.join(os.listdir(f'{run.out}/fab')), *(f'pic_programmer{e}' for e in ('.pdf', '-gerbers.zip', '-bom.csv', '-pos.csv')))


def gui(out, film):
    bed = beds.Bed.up(PROJECT, f'test-{os.getpid()}')
    run = Run(bed.env(), bed.project, out)
    run.check('a bed is up', True)
    if film:
        bed.film(f'{out}/film.mp4')
    done = []  # (name, editor, state before)
    try:
        run.kc('sync')  # the demo's board is a little behind
        run.kc('show', 'C6')
        bed.key('Escape', 'PCB')
        bed.click(955, 606, 'PCB')  # `show` brought C6 here, on a display of this size
        time.sleep(0.5)
        run.says('what the person clicked', run.kc('selection'), 'part C6 100nF', 'GND: 2', 'Visible area')
        bed.shot(f'{out}/00-selected.png')
        run.kc('py', stdin=SELECT)
        run.says('selected tracks are a net', run.kc('selection'), 'net /CLOCK-RB6', 'fully routed')
        r = run.kc('show', 'CLOCK-RB6')
        run.says('show', r, 'schematic: shown on sheet', 'board: shown, highlighted: /CLOCK-RB6')
        time.sleep(0.5)
        bed.shot(f'{out}/01-net.png')
        run.says('which is what the person sees', run.kc('selection'), 'Highlighted: net /CLOCK-RB6')
        run.kc('highlight', '--off')
        r = run.kc('look')
        run.check('their view of both editors', len(pictures(r)) == 2 and r.count("the person's view") == 2, r)
        r = '\n'.join(run.kc('look', *what) for what in (['R1', '--sch'], ['U1', '--sch'], ['U1'], ['U1', '--side', 'back']))
        run.check('pictures from KiCad, and plots of what it does not show', len(pictures(r)) == 4 and 'visible' in r and 'B.Cu' in r, r)

        before, files = run.kc('py', stdin=STATE), [text(f) for f in run.files]
        run.kc('py', stdin=MOVE)
        run.says('whose changes are unsaved', run.kc('status'), "board: unsaved: 2 through the API ('Move R8', 'Update Netlist')", 'the person sees: Active layer')
        run.says("the person's file is not saved unasked", run.kc('save', code=1), 'saving is for them', 'Move R8')
        run.check('nor by anything else', files == [text(f) for f in run.files])
        run.kc('py', stdin="show('R8')")
        bed.key('r', 'PCB')
        time.sleep(1)
        run.says('the person turned it', run.kc('status'), '2 through the API', "1 by the person ('Rotate')")
        run.says('which is not ours to undo', run.kc('undo', code=1), 'nothing undone', 'made by the user')
        bed.key('ctrl+z', 'PCB')
        time.sleep(1)
        run.says('they took it back, now ours goes', run.kc('undo'), 'undone: Move R8 (board)')
        run.check('and all is as before', before == (r := run.kc('py', stdin=STATE)), f'{before}\nbut\n{r}')
        run.says('redo', run.kc('redo'), 'redone: Move R8 (board)')
        bed.key('ctrl+z', 'PCB')
        time.sleep(1)
        run.says('undone by the person already, so the one before', run.kc('undo'), 'undone: Update Netlist (board)')
        run.says('which was the first', run.kc('undo', code=1), 'nothing to undo')
        run.kc('redo')
        run.says('rename', run.kc('rename', 'CLOCK-RB6', 'SCLK'), '9 labels and sheet pins', '34 tracks, vias and zones')
        r = run.kc('undo')
        run.check('undone in both editors at once', '(schematic)' in r and '(board)' in r and before == run.kc('py', stdin=STATE), r)
        r = run.kc('py', stdin=SHORT.replace('by=', 'nets=True, by='))
        run.says('a move may connect others if that is meant', r, 'R2 to 87.63,50.8', 'R1.2: Net-(D2-A) -> /VPP_ON')
        run.kc('undo')
        run.says('and wires may stay behind', run.kc('py', stdin=SHORT.replace('by=', 'wires=False, by=')), 'R2.1: /VPP_ON -> Net-(D2-A)')
        run.kc('undo')

        def step(name, editor, function):
            before = run.kc('py', stdin=STATE)
            function()
            done.append((name, before))
            time.sleep(0.4)
            bed.shot(f'{out}/{len(done) + 1:02}-{name}.png', editor)

        steps(run, step)
        run.kc('undo')  # FRAMES
        run.kc('undo')  # ORIENTATIONS
        for name, before in reversed(done):
            run.kc('undo')
            after = run.kc('py', stdin=STATE)
            run.check(f'undone: {name}', after == before, f'{before}\nbut\n{after}')
        bed.shot(f'{out}/99-undone.png')
        run.check('no file was written', files == [text(f) for f in run.files])
        run.says('design rules', run.kc('drc'), 'DRC: 0 errors')
        run.says('saved once they said so', run.kc('save', '--asked'), 'board: saved')
        run.check('so it is another now', files != [text(f) for f in run.files])
    finally:
        bed.down()
    return run


def scratch(project, out, libraries):
    """A copy of a project for a KiCad without a window, with settings of its own: those of a KiCad that never ran, or with
    `libraries`, the stock ones that the project uses. Returns (its Run, the directory to remove)."""
    directory = tempfile.mkdtemp(prefix='kc-')
    for d in ('tmp', 'data', 'files', 'cfg'):
        os.mkdir(f'{directory}/{d}')
    if libraries:
        beds.settings(f'{directory}/cfg', '.'.join(beds.cli('version').split('.')[:2]), project, False)
    env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
    env.update(TMPDIR=f'{directory}/tmp', KICAD_CONFIG_HOME=f'{directory}/cfg', XDG_DATA_HOME=f'{directory}/data')
    return Run(env, beds.copy_project(project, f'{directory}/files'), out), directory


def text(path):
    with open(path) as f:
        return f.read()


def pictures(told):
    """The files that `kc look` told, if there is something in them."""
    return [f for f in re.findall(r'^/.*\.png$', told, re.M) if os.path.getsize(f)]


def sheet_twice(out):
    """A demo whose amplifier sheet is used twice, in a KiCad that never ran."""
    run, directory = scratch(TWICE, out, False)
    try:
        run.says('a KiCad without library tables gets the stock ones', run.kc('start'), 'gets the stock ones')
        run.check("and the person's settings are left alone", not os.listdir(f'{directory}/cfg'), os.listdir(f'{directory}/cfg'))
        run.says('they are there', run.kc('describe', 'Device:LED'), 'symbol Device:LED')
        run.says('each use of a sheet has its own nets', run.kc('nets', '*PIEZO_IN'),
                 '/ampli_ht_vertical/PIEZO_IN: P201.1 R201.2', '/ampli_ht_horizontal/PIEZO_IN: P301.1 R301.2')
        run.says('and renames both', run.kc('py', stdin=RENAME.replace('DATA-RB7', 'ampli_ht_vertical/PIEZO_IN').replace('SERIAL', 'DRIVE')),
                 'other use of the sheet: /ampli_ht_horizontal/DRIVE')
        run.says('as the netlist says', run.kc('nets', '*DRIVE'), '/ampli_ht_vertical/DRIVE: P201.1 R201.2', '/ampli_ht_horizontal/DRIVE: P301.1 R301.2')
        run.says('a net named by a power symbol keeps its name', run.kc('rename', 'GND', 'EARTH', code=1), 'no label spells')
    finally:
        run.kc('stop', '--discard', code=None)
        shutil.rmtree(directory)
    return run


def headless(out):
    run, directory = scratch(PROJECT, out, True)
    files = run.files
    try:
        run.says('starts without a window', run.kc('start'), 'without a window')
        run.says('no selection there', run.kc('selection', code=1), 'no window')
        before = [text(f) for f in files]
        around = 'look', '--area', '125,80,155,100'
        plain = run.kc(*around)
        run.kc('py', stdin=MOVE.replace('-0.05', '5'))
        seen = pictures(plain + '\n' + run.kc(*around))
        run.check('a picture shows the unsaved edit', len({open(f, 'rb').read() for f in seen}) == 2, seen)
        run.kc('sync')  # the demo's board is a little behind
        run.kc('export', 'netlist', 'pos', '-o', f'{out}/fab')
        run.check('nothing but save writes the files', before == [text(f) for f in files])
        run.says('save does', run.kc('save'), 'board: saved')
        run.check('so it is another now', before[1] != text(files[1]))
        run.says('no undo here, and what instead', run.kc('undo', code=1), 'reverse edit')
        run.kc('py', stdin=MOVE.replace('-0.05', '-5'))
        run.kc('py', stdin=LOOSE + RENAME)
        r = run.kc('sync')
        run.says('copper follows its net, also what touches nothing', r, '38 tracks, vias and zones went to another net', 'Reconnected 35 tracks')
        run.check('none lost its net', 'NO NET' not in r and run.kc('py', stdin='print(len(pcb.no_net()))') == '0', r)
        r = run.kc('rename', 'SERIAL', 'DATA-RB7')
        run.says('rename brings all copper along', r, '9 labels and sheet pins', 'board: 38 tracks, vias and zones')
        run.says('and it is routed', run.kc('describe', 'DATA-RB7'), 'U1.5', 'routed: all joined')
        run.kc('py', stdin=UNLOOSE)
        steps(run, lambda name, editor, function: function())
        run.kc('py', stdin=MOVE)
        run.says('stop keeps unsaved work', run.kc('stop', code=1), 'unsaved')
        run.says('save', run.kc('save'), 'board: saved')
        run.kc('stop')
        run.says('stopped', run.kc('status'), 'not open')
        run.kc('start')
        run.says('and it was saved', run.kc('describe', 'C8'), '100n', 'Capacitor_SMD', '1 /pic_sockets/VCC_PIC')
        run.kc('stop')
        for path, version in zip(files, (20260306, 20260206)):  # as KiCad 10 writes them
            old = re.sub(r'\(version \d+\)', f'(version {version})', text(path), count=1)
            with open(path, 'w') as f:
                f.write(old)
        before = [text(f) for f in files]
        run.says('a project in an older format is read-only', run.kc('start'), 'schematic: read-only', 'board: read-only')
        run.says('no edit', run.kc('py', stdin=MOVE, code=1), 'Ask the person')
        run.kc('export', 'bom', '-o', f'{out}/fab')
        run.kc('drc', code=None)
        run.kc('stop')
        run.check('its files are as they were', before == [text(f) for f in files])
        run.says('converted when asked to', run.kc('start', '--convert'), 'schematic: converted', 'board: converted')
        run.says('then edits work', run.kc('py', stdin=MOVE), 'R8 to')
    finally:
        run.kc('stop', '--discard', code=None)
        shutil.rmtree(directory)
    return run


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('--gui', action='store_true')
p.add_argument('--headless', action='store_true')
p.add_argument('--film', action='store_true')
p.add_argument('--out', default=f'{tempfile.gettempdir()}/kicad-skill-test')
a = p.parse_args()
began, runs = time.time(), []


def one(kind):
    out = f'{a.out}/{kind}'
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    try:
        runs.append((gui(out, a.film) if kind == 'gui' else headless(out) if kind == 'headless' else sheet_twice(out)).failed)
    except BaseException:
        runs.append(1)
        raise


kinds = [k for k in ('gui', 'headless') if getattr(a, k) or not (a.gui or a.headless)]
threads = [threading.Thread(target=one, args=[k]) for k in kinds + ['twice'] * ('headless' in kinds)]
for t in threads:
    t.start()
for t in threads:
    t.join()
print(f'{time.time() - began:.0f} s, {sum(runs)} failed; pictures in {a.out}')
sys.exit(bool(sum(runs)))
