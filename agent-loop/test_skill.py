#!/usr/bin/python3
"""The skill on scratch copies of KiCad's demo projects, step by step: in a KiCad with windows (a bed), where each step is then
undone, and in one without.

    test_skill.py [--gui | --headless] [--out DIR] [--film]

The demos are those of the source tree, kicad/demos: pic_programmer, and complex_hierarchy for a sheet used twice, cm5_minima for tracks and vias on six layers. DIR gets a
screenshot of each step. Both at once by default, four KiCads. Ends with 1 if something failed.
"""
import argparse
import concurrent.futures
import contextlib
import functools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zlib

import bed as beds

DEMOS = f'{os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}/kicad/demos'
PROJECT = f'{DEMOS}/pic_programmer/pic_programmer.kicad_pro'
VIA_BOARD = f'{DEMOS}/cm5_minima/CM5_MINIMA_3.kicad_pro'
TWICE = f'{DEMOS}/complex_hierarchy/complex_hierarchy.kicad_pro'

STATE = r'''
import hashlib, re
for d in session.documents():
    text = re.sub(r'\n\t\(property .*', '', d.api.get_as_string())  # the project's text variables: a plot renews them
    print(d.name, hashlib.sha1(text.encode()).hexdigest())
'''
CANCELLED = '''
pcb.api.refill_zones = lambda **_: None  # what a cancelled fill comes to: no step
print(*pcb.fill_first(), 'steps:', sum(len(steps) for _, steps in session.steps.done))
'''
MOVE = "with pcb.edit('Move R8') as e: e.move('R8', by=(-0.05, 0))"
TEXT = '''
sch.api.clear_selection(), sch.api.add_to_selection([sch.part('C9').item])
with sch.edit('Text of C9') as e: e.text('C9', 'value', by=(0, 1.27))
'''
SLOW = '''
import time
with sch.edit('Slow') as e:
    e.set('C9', value='1')
    time.sleep(10)
    e.set('R2', value='2')
'''
CAPACITOR = '''
with sch.edit('Decouple U1') as e:
    c = e.place('Device:C', at='U1.8', by=(15.24, 2.54), pin=1, value='100n', footprint='Capacitor_SMD:C_0603_1608Metric')
    e.wire('U1.8', c.pin(1))
    e.power('GND', c.pin(2))
with sch.edit('A part on a net of its own', sheet=2) as e:  # a new part with a new net: KiCad reports "Add net", "Connect ... pin"
    x1, y1, *_ = sch.free(20, 20, near='U1.8')
    r = e.place('Device:R', at=(round(x1 / 2.54) * 2.54 + 5.08, round(y1 / 2.54) * 2.54 + 5.08), value='10k', footprint='Resistor_SMD:R_0603_1608Metric')
    e.label('NEWNET', r.pin(1), stub=2.54)
    e.no_connect(r.pin(2))
'''
WIRES = '''
with sch.edit('Spare pins') as e:
    e.wire('U5.17', 'U5.18')
    e.wire('U5.16', 'U5.15')
    r = e.place('Device:R', at='U5.1', pin=2, angle=90, value='1K')
print('free', sch.free(30, 20, near='U5.16'))
'''
COVERS = '''
with sch.edit('Badly placed', sheet=2) as e:
    d = e.place('Device:LED', at=(60.96, 113.03), angle=90, value='red')
    r = e.place('Device:R', at=(152.4, 111.76), value='1K')
    e.power('GND', d.pin(1))
    e.wire(d.pin(2), (60.96, 107.95), r.pin(1))
    e.wire(r.pin(1), (152.4, 118.11))
with sch.edit('Out') as e: e.remove([d.ref, r.ref], stubs=True)
'''
BEYOND = '''
with sch.edit('A label off the page', sheet=2) as e:
    c = e.place('Device:C', at=(25.4, 12.7), value='100n')
    e.label('VCC_PIC', c.pin(1), stub=2.54)
    e.power('GND', c.pin(2))
with sch.edit('Its value on itself', sheet=2) as e: e.text(c.ref, 'value', to=c.at)
with sch.edit('Out') as e: e.remove(c.ref, stubs=True)
'''
SMALL_ONES = '''
import math
from kicad_agent.schematic import pads_of
print('pads', *(pads_of(x) for x in ('7', '[1,2]', '[A1-A3,B7]', r'[1\\,2,3]')))
u, c = pcb.part('U1'), pcb.part('C6')
here, was, turned = c.at, c.angle, u.angle
with pcb.edit('Seen from U1') as e: e.move('C6', to=(20, 3), angle=90, of='U1')
c, a = pcb.part('C6'), math.radians(turned)
print('of', math.dist(c.at, (u.at[0] + 20 * math.cos(a) + 3 * math.sin(a), u.at[1] - 20 * math.sin(a) + 3 * math.cos(a))) < 0.001 and (c.angle - turned - 90) % 360 == 0)
with pcb.edit('Back') as e: e.move('C6', to=here, angle=was)
had = {v.id.value for v in pcb.api.get_vias()}
with pcb.edit('A second ground') as e: e.zone('GND', 'F.Cu', 'outline')
pcb.refill()
with pcb.edit('Stitched') as e: e.stitch('GND', pitch=10)
new = [v for v in pcb.api.get_vias() if v.id.value not in had]
at = [(v.position.x / 1e6, v.position.y / 1e6) for v in new]
V = '/pic_sockets/VCC_PIC'
in_new = lambda e: [e.via((x, 130), net=V) for x in (155, 160)]
area = [(150, 125), (165, 125), (165, 135), (150, 135)]
try:
    with pcb.edit('A zone and its vias at once') as e: e.zone(V, ['F.Cu', 'B.Cu'], area, priority=5); in_new(e)
except Exception as x: print('refused:', x)
with pcb.edit('The zone') as e: e.zone(V, ['F.Cu', 'B.Cu'], area, priority=5)
with pcb.edit('then its vias') as e: in_new(e)
theirs = [v for v in pcb.api.get_vias() if v.net.name == V and 150 < v.position.x / 1e6 < 165 and v.position.y / 1e6 > 125]
z = next(i for i in pcb.api.get_zones() if not i.is_rule_area() and i.net.name == V)
joins = z.proto.copper_settings.connection
print('in two', len(theirs), joins.zone_connection, joins.thermal_spokes.gap.value_nm, joins.thermal_spokes.width.value_nm)
with pcb.edit('Away') as e:
    for i in (*theirs, z): e.delete(i)
print('far from pads and others', len(new) > 10 and all(math.dist(p, q.at) > 0.8 for p in at for x in pcb.parts() for q in x.pads) and all(math.dist(p, q) > 9 for p in at for q in at if p != q))
with pcb.edit('Off again') as e:
    for v in new: e.delete(v)
    e.delete(next(i for i in pcb.api.get_zones() if not i.is_rule_area() and list(i.layers) == [pcb.layer('F.Cu')]))
'''
AT_ONCE = '''
import time
with sch.edit('Two at once', sheet=1) as e:
    p = e.place('Device:R', at=({x}, 254)); time.sleep(1); q = e.place('Device:R', at=({x}, 266.7))
print('placed', p.ref, q.ref)
'''
TOO_FAR = '''
with sch.edit('Too far', sheet=2) as e:
    r = e.place('Device:R', at=(281.94, 195.58), value='1K')
    e.wire('U1.7', r.pin(1))
    e.wire('U5.17', 'U5.18')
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
OBJECTS = '''
from kicad_agent.schematic import mm, vec
other = next(p for p in sch.parts(sheet=2) if p.ref.startswith('C'))
gnd = [i for i in sch.api.for_sheet(sch.sheet(1)).get_symbols() if i.reference.startswith('#') and i.value == 'GND'][:2]
box = sch.api.for_sheet(sch.sheet(1)).get_sheet_symbols()[0]
was, size = mm(gnd[0].position), mm(box.size)
other.item.value, box.size = '47p', vec((size[0], size[1] + 2.54))
with sch.edit('Items as they were read') as e:
    e.update(other.item)  # each on its own sheet, whichever is shown
    e.update(box)
    e.move(gnd[0], by=(0, 2.54), nets=True)
with sch.edit('Out') as e: e.remove(gnd[1])
now = {i.id.value: i for i in sch.api.for_sheet(sch.sheet(1)).get_items()}
assert sch.part(other.ref).value == '47p' and mm(now[box.id.value].size) == (size[0], round(size[1] + 2.54, 4))
assert mm(now[gnd[0].id.value].position) == (was[0], round(was[1] + 2.54, 4)) and gnd[1].id.value not in now
with sch.edit('Not in the BOM', sheet=1) as e:
    p = e.place('Device:R', at=(200.66, 250.19), in_bom=False, dnp=True)
    e.power('+0V9', p.pin(1))
    e.power('AGND2', p.pin(2))
p = sch.part(p.ref)
print('BOM', p.item.proto.attributes.exclude_from_bill_of_materials, p.item.proto.attributes.do_not_populate, p.fields(), p.pin(1).net, p.pin(2).net)
'''
TURNS = '''
import random
from kicad_agent.schematic import SchematicEdit, mm
r, count = random.Random(1), {'turned': 0, 'refused': 0}
for how in (90, -90):  # its wire to Q2 straight, and the label's stub short
    with sch.edit('Upright', sheet=1) as e: e.turn('R18', how)
    a = sch.part('R18').pin(1).at
    print('straight', [l for l in sch.api.for_sheet(sch.sheet(1)).get_lines() if a in (mm(l.start), mm(l.end)) and l.start.y == l.end.y] != [])
at = sch.part('R18').at
with sch.edit('Upright', sheet=1) as e: e.turn('R18', 90, at_origin=True)
print('stayed', sch.part('R18').at == at)
with sch.edit('Mirror', sheet=1) as e: e.mirror('Q1', 'y')
for _ in range(20):  # with wires, labels and grounds on them: each stays the part it is, joined to what it was, or nothing is done
    p, how, was = r.choice([p for p in sch.parts() if len(p.pins) < 4]), r.choice([90, 180, 270, 'x', 'y']), sch.circuit()
    at = {q.number: q.at for q in p.pins}
    try:
        with sch.edit('Turn') as e: (e.turn if isinstance(how, int) else e.mirror)(p.ref, how)
    except Problem as problem:
        count['refused'] += 1
        assert 'nothing done' in str(problem) and {q.number: q.at for q in sch.part(p.ref).pins} == at, (p, how, problem)
    else:
        count['turned'] += 1
        to = {90: lambda x, y: (y, -x), 180: lambda x, y: (-x, -y), 270: lambda x, y: (-y, x), 'x': lambda x, y: (x, -y), 'y': lambda x, y: (-x, y)}[how]
        q, (x, y) = sch.part(p.ref), p.at  # it may have gone aside, for a straight wire
        assert q.item.id.value == p.item.id.value and all(abs(a - b) < 0.01 for n, v in at.items() for a, b in zip(
            [c + d for c, d in zip(q.at, to(v[0] - x, v[1] - y))], q.pin(n).at)), (p, how, at, q.pins)
    assert not sch.compare(was), (p, how, sch.compare(was))
print('of 20', 'enough' if count['turned'] > 14 else count)
was, u = sch.circuit(), next(p for p in sch.parts() if p.ref in ('U2', 'U20') and p.unit == 4)
with sch.edit('One unit without its ground', sheet=1) as e: e.remove(e.hanging(u.pin(7)))  # a pin that all units share
print('one unit', [l.split('|')[1].strip() for l in sch.compare(was)], sum(map(len, sch.circuit())) == len(set().union(*sch.circuit())))
with sch.edit('Two gates', sheet=1) as e:
    gates = [e.place(u.lib, at=(38.1 + 35.56 * k, 247.65), unit=k, ref='U78') for k in (1, 2)]
    for g in gates: e.power('GND', g.pin(7))
as_is = SchematicEdit._turned
SchematicEdit._turned = lambda e, item, *_: e.delete(item, e.scope)  # as if it forgot the ground, which the other gate still has
try:
    with sch.edit('Turn') as e: e.turn(next(p for p in sch.parts() if p.ref == 'U78' and p.unit == 1), 90)
except Problem as problem: print('forgotten', 'U78A.7 (unconnected-' in str(problem))
SchematicEdit._turned = as_is
with sch.edit('No gates', sheet=1) as e: e.remove([p for p in sch.parts() if p.ref == 'U78'], stubs=True)
was = sch.circuit()
try:
    with sch.edit('A short', same=True) as e: e.wire('C9.1', 'C9.2')
except Problem as problem: print(problem)
print('as before', not sch.compare(was))
with sch.edit('Stub') as e:
    stub = e.hanging('U5.5')
    print('stub', len(stub), [i.value for i in stub if hasattr(i, 'reference')])
with sch.edit('Way') as e:
    a, b = next((a, b) for a in sch.part('Q2').pins for b in sch.part('R18').pins if a.net == b.net)
    way = e.wires(a, b)
    print('way', len(way) > 0)
    e.remove(way)
print('parted', any('came apart' in l for l in sch.compare(was)))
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
# Two design variants, both without a word on the board: in `Lite` R1 is another one and C9 is not fitted
VARIANTS = '''
from kipy.schematic_types import SheetVariant
for name in 'Lite', 'Pro': sch.api.add_variant(name)
with sch.edit('A field', sheet=1) as e: e.set('R1', Netclass='Default')
with sch.edit('Variants', sheet=1) as e:
    e.set('R1', variant='Lite', value='22K', Netclass='Bogus')
    e.set('C9', variant='Lite', dnp=True)
    v, (s,) = SheetVariant(), e.scope.get_sheet_symbols()
    v.name, v.dnp, v.exclude_from_bom, v.exclude_from_sim = 'Lite', False, True, False
    s.variants = [v]
    e.update(s, e.scope)
'''
# A part of a sheet used twice: its value is that of both uses, what a design variant has is of one
USES = '''
sch.api.add_variant('Lite')
with sch.edit('Both') as e: e.set('R201', value='2K')
with sch.edit('One') as e: e.set('R201', variant='Lite', dnp=True)
print(*(f'{p.ref} {p.value} {p.variants()}' for p in sch.parts() if p.ref in ('R201', 'R301')))
'''
# A part placed on it shows on both uses, and is numbered in each
# A sheet file used three times, made in one block, with two sheets in it: page numbers, numbers for the parts of each use
USED_MORE = '''
from kipy.schematic_types import SheetSymbol
from kicad_agent.schematic import vec
def sheet(name, file, at):
    y = SheetSymbol()
    y.position, y.size = vec(at), vec((25.4, 12.7))
    y.name_field.text.value, y.filename_field.text.value = name, file
    return y
session.symbol('mine:FPGA', units=[dict(name='Bank 0', left=['A=H1:input', 'B:input'], right=['Q']), dict(left=['C:input']), dict(top=['VDD:power_in'])])
with sch.edit('Three', sheet=1) as e:
    for i in range(3): e.create(sheet(f'mic{i}', 'mic.kicad_sch', (20.32 + 38.1 * i, 20.32)))
print('pages', [n for n, name, *_ in sch.sheets() if name.startswith('mic')])
with sch.edit('In it', sheet='mic0') as e:
    for i in range(2): e.create(sheet(f'leaf{i}', 'leaf.kicad_sch', (20.32 + 38.1 * i, 120.65)))
print('paths', [path for *_, path, _ in sch.sheets() if 'leaf' in path])
with sch.edit('Parts', sheet='mic0') as e:
    u = e.place('mine:FPGA', at=(50.8, 50.8), ref='U41')
    for i in range(2): e.place('Device:C', at=(50.8 + 12.7 * i, 101.6), ref=f'C4{i + 1}')
    flag = e.power('PWR_FLAG', (152.4, 101.6))
with sch.edit('Second unit, on a sheet inside', sheet='/mic0/leaf0/') as e: e.place('mine:FPGA', at=(50.8, 50.8), unit=2, ref=u.ref)
print('flag', [(p.item.value_field.visible, p.item.reference_field.visible) for p in sch.parts('mic0', power=True) if 'PWR_FLAG' in p.lib])
'''
PAGE_TWICE = '''
y, = [y for y in sch.api.get_sheet_symbols() if y.name_field.text.value == 'mic2']
y.page_number = '2'
with sch.edit('A person did that') as e: e.update(y)
'''
THEIRS_NUMBER = "with sch.edit('Theirs', sheet='mic1') as e: e.set(next(p for p in sch.parts('mic1') if p.ref == 'C?'), new_ref='C77')"
# `part` reads one item, not all; and never shows an old state: after an edit of ours, one past the skill, a new reference, a deletion
ONE_PART = '''
from kicad_agent.session import Problem
reads = []
def counted(document, name):
    ask = getattr(type(document.api), name)
    def asked(self, *a, **k):
        reads.append(name)
        return ask(self, *a, **k)
    setattr(type(document.api), name, asked)
counted(sch, 'get_symbols'); counted(pcb, 'get_footprints')
pages = len(sch.sheets())
for p in pcb.parts()[:10]: assert pcb.part(p.ref).item.id == p.item.id and pcb.part(p.ref).at == p.at
for p in sch.parts()[:10]: assert sch.part(p.ref).ref == p.ref and sch.pin(f'{p.ref}.1').at == p.pin('1').at
print('reads of all', reads.count('get_footprints'), reads.count('get_symbols') / pages)
def ref_of(document, ref):
    try: return document.part(ref).ref
    except Problem as e: return str(e).split(' (')[0]
sch.part('R201').item.value = 'never sent'
print('A', sch.part('R201').value != 'never sent', sch.part('R301').sheet.name)
with sch.edit('Ours') as e: e.set('R201', value='11K')
print('B', sch.part('R201').value, sch.part('R301').value)
q = sch.part('R201'); q.item.value = '12K'; sch.api.for_sheet(q.sheet).update_items([q.item])
print('C', sch.part('R201').value)
with sch.edit('Other name') as e: e.set('R201', new_ref='R299')
print('D', ref_of(sch, 'R201'), sch.part('R299').value)
with sch.edit('Back') as e: e.set('R299', new_ref='R201')
f = pcb.part('R201'); at = f.at
with pcb.edit('Move') as e: e.move('R201', by=(1, 0))
print('E', round(pcb.part('R201').at[0] - at[0], 3))
f = pcb.part('R201'); f.item.reference_field.text.value = 'R298'; pcb.api.update_items([f.item])
print('F', ref_of(pcb, 'R201'), ref_of(pcb, 'R298'))
pcb.api.remove_items([pcb.part('R298').item])
print('G', ref_of(pcb, 'R298'))
'''
NO_NUMBER = '''
with sch.edit('Not numbered', sheet='mic0') as e:
    for i in range(2): e.place('Device:L', at=(50.8 + 12.7 * i, 152.4), ref='L?')
'''
NUMBERS = "print(' '.join(sorted(f'{p.ref}.{p.unit}:{p.sheet.path.path_human_readable}' for p in sch.parts() if p.sheet.name[:3] in ('mic', 'lea'))))"
NUMBERED = '''
with sch.edit('Place', sheet='ampli_ht_vertical') as e: e.place('Device:LED', (254, 50.8), ref='D209')
with sch.edit('Number') as e: e.set(next(p for p in sch.parts('ampli_ht_horizontal') if p.ref == 'D?'), new_ref='D309')
print(*(f'{p.ref}:{p.sheet.name}' for p in sch.parts() if p.lib == 'Device:LED'))
'''
# Another hand changes the part while our edit of it is under way
MEANWHILE = '''
with sch.edit('Mine') as e:
    e.set('REF', value='3K')
    scope = sch.api.for_sheet(sch.part('REF').sheet)
    i, = scope.get_items_by_id([sch.part('REF').item.id])
    i.value = 'THEIRS'
    scope.update_items([i])
'''
# Part objects outlive the block that used them, and another hand changes the part in between
KEPT = '''
r5, older = pcb.part('R5'), pcb.part('R5')
with pcb.edit('Mine') as e: e.move(r5, by=(1, 0))
other = pcb.api.get_items_by_id([r5.item.id])[0]
other.value_field.text.value = 'THEIRS'
pcb.api.update_items([other])
for name, part in ('used', r5), ('older', older):
    try:
        with pcb.edit('Again') as e: e.move(part, by=(1, 0))
    except Exception as x:
        print(name, type(x).__name__, x)
print('now', pcb.part('R5').value)
with pcb.edit('Again') as e: e.move(pcb.part('R5'), by=(-1, 0))
print('then', pcb.part('R5').value)
'''
# Both uses of one symbol are relied on, and another hand renames one of them
NAMED = '''
one, two = sch.part('R201'), sch.part('R301')
scope = sch.api.for_sheet(two.sheet)
i, = scope.get_items_by_id([two.item.id])
i.reference = 'R399'
scope.update_items([i])
for order in (one, two), (two, one):
    try:
        with sch.edit('Mine') as e:
            e.relies_on(*order)
            e.set('C101', value='1n')
    except Exception as x:
        print(x)
i.reference = 'R301'
scope.update_items([i])
'''
# U2 has four units
UNITS = '''
with sch.edit('Units', sheet=1) as e:
    e.set('U2', value='74AHC125')
    e.set('U2', variant='Lite', value='74LS125', in_bom=False)
units = [p for p in sch.parts() if p.ref == 'U2']
assert len(units) == 4 and all(p.value == '74AHC125' and p.variants() == ["'Lite': Value=74LS125, not in BOM"] for p in units), units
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
with pcb.edit('Flip and move') as e: e.flip('C8'), e.move('C8', by=(1, 1), angle=30)
assert (pcb.part('C8').side, pcb.part('C8').at, pcb.part('C8').angle) == ('front', (174, 114), 30), pcb.part('C8').angle
check('C8')
with pcb.edit('And back') as e: e.flip('C8'), e.move('C8', by=(-1, -1), angle=150)
assert (pcb.part('C8').side, pcb.part('C8').at, pcb.part('C8').angle) == ('back', (173, 113), 150), pcb.part('C8').angle
try:
    with pcb.edit('x') as e: e.flip('C8'), e.text('C8', by=(1, 1))
    raise AssertionError('a text moved after a flip')
except Problem: pass
with pcb.edit('Text on the back') as e: e.text('C8', to=(172, 114))
with pcb.edit('A track from a pad on one layer') as e: e.track('C8.1', (pcb.pad('C8.1').at[0] + 0.5, pcb.pad('C8.1').at[1]))
assert any(t.layer == pcb.layer('B.Cu') and math.dist(mm(t.start), pcb.pad('C8.1').at) < 1e-3 for t in pcb.api.get_tracks()), 'not on B.Cu'
assert math.dist(pcb.part('C8').text_at, (172, 114)) < 1e-3, pcb.part('C8').text_at
'''
UNREADABLE = '''
def busy(*_, **__): raise Busy('KiCad is busy loading the document')
pcb.parts = sch.parts = sch.nets = pcb.net = sch.net = busy
for ask in lambda: describe('C6'), lambda: describe('GND'), lambda: show('C6'):  # not "no part C6"
    try: ask()
    except Busy: continue
    raise AssertionError('told of something else than that it is busy')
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


SHAPES = '''
from kipy.board_types import BoardText
with pcb.edit('Zone, outline, texts') as e:
    e.zone('GND', 'B.Cu', [(300, 200), (310, 200), (310, 210), (300, 210)], clearance=0.3)
    e.outline((300, 190), (310, 195), layer='Dwgs.User')
    e.zone(None, ['F.Cu', 'B.Cu'], [(320, 200), (330, 200), (330, 210), (320, 210)], keepout='copper vias', name='hole')
    e.outline((300, 215), (310, 215), (305, 220), layer='Cmts.User')
    e.note('hello', (305, 188), layer='B.SilkS', size=1.5)
    raw = BoardText()
    raw.value, raw.position, raw.layer = 'raw', pcb.part('R8').item.position, pcb.layer('F.Fab')
    e.create(raw)
print('keepout', [(r.keepout_copper, r.keepout_vias, r.keepout_tracks) for z in pcb.api.get_zones() if z.is_rule_area() and z.name == 'hole' for r in [z.proto.rule_area_settings]])
print(*(z.net.name for z in pcb.api.get_zones() if z.layers == [pcb.layer('B.Cu')] and z.filled and z.clearance == 300000))
'''
PADS = '''
with pcb.edit('R8 by its pad') as e: e.move('R8', to=(150, 100), pad='2', angle=90)
print('pad', pcb.pad('R8.2').at, pcb.part('R8').angle)
with pcb.edit('turned about it') as e: e.move('R8', pad='2', angle=0)
print('pad', pcb.pad('R8.2').at)
with pcb.edit('by') as e: e.move('R8', pad='2', by=(1, 2))
print('pad', pcb.pad('R8.2').at)
'''
CORNER = '''
with pcb.edit('Turn R8') as e: e.move('R8', to=(150, 100), angle=45)
x1, y1, x2, y2 = pcb.part('R8').box()
assert (x2, y1) == (158.987327, 91.012673), (x1, y1, x2, y2)
with pcb.edit('Upright D2') as e: e.move('D2', angle=0)
d2 = pcb.part('D2')
with pcb.edit('D2 in the corner of the box around R8') as e:  # the middle of its box at 163.5,90.3
    e.move('D2', to=(163.5 + d2.at[0] - (d2.box()[0] + d2.box()[2]) / 2, 90.3 + d2.at[1] - (d2.box()[1] + d2.box()[3]) / 2), angle=0)
assert pcb.part('D2').box()[0] < x2 and pcb.part('D2').box()[3] > y1, pcb.part('D2').box()
'''
AWAY = '''
with pcb.edit('A zone that reaches no pad') as e:
    e.zone('/DATA-RB7', 'B.Cu', [(300, 200), (310, 200), (310, 210), (300, 210)])
    e.unroute('/DATA-RB7')
'''
# Net classes (the project's), the stackup and the sheets and symbols of the recipes in the references
# a class given by the name a net has now
BY_NAME = '''
from kipy.project_types import NetClassAssignments, NetClassPatternAssignment
rule = NetClassPatternAssignment()
rule.pattern, rule.netclass = 'PATTERN', 'CLASS'
sch.api.get_project().set_net_class_assignments(NetClassAssignments(pattern_assignments=[rule]))
'''
# many texts of parts at once, and texts of their own by their words and place, on both sides
MANY_TEXTS = '''
def hidden():
    return sum(not p.item.value_field.visible for p in pcb.parts() if p.ref.startswith('R'))
resistors = sum(p.ref.startswith('R') for p in pcb.parts())
was = hidden()
with pcb.edit('Values away') as e: e.text('R*', field='value', visible=False)
print('hidden', hidden() == resistors)
with pcb.edit('Again') as e: e.text('R*', field='value', visible=False)
with pcb.edit('A note') as e: e.note('rev A', (100, 60))
with pcb.edit('Changed') as e: e.text('rev*', words='rev B', size=1.5, by=(2, 0))
with pcb.edit('Turned') as e: e.text((102, 60), angle=90)
with pcb.edit('Gone') as e: e.text('rev B', remove=True)
print('left', [t.value for t in pcb.api.get_text() if t.value.startswith('rev')])
with pcb.edit('Thinner') as e: e.text('C*', field='texts', size=0.8, thickness=0.1)
with pcb.edit('Marks') as e:
    e.part('Resistor_SMD:R_0603_1608Metric', 'FID1', (100, 48))
    e.part('Capacitor_SMD:C_0603_1608Metric', 'U99', (122, 75), side='back')
print('marks', [(p.side, p.angle, len(p.pads), p.item.attributes.not_in_schematic) for p in map(pcb.part, ('FID1', 'U99'))])
pcb.api.remove_items([pcb.part(r).item for r in ('FID1', 'U99')])
with sch.edit('Values away') as e: e.text('R*', 'value', visible=False)
with sch.edit('Again') as e: e.text('R*', 'value', visible=False)
print('sheet', all(not p.item.value_field.visible for p in sch.parts() if p.ref.startswith('R')))
words = sch.api.get_text()[0].value
with sch.edit('A free text') as e: e.text(words, words='other words', size=2, by=(2.54, 0))
with sch.edit('Gone') as e: e.text('other words', remove=True)
print('sheet texts', 'other words' in [t.value for t in sch.api.get_text()])
with sch.edit('A note', sheet=1) as e: e.note('Checked in the lab', (60, 30), angle=90)
print('note', [(t.position.x, t.text.attributes.angle) for t in sch.api.get_text() if t.value == 'Checked in the lab'])
try:
    with sch.edit('Nonsense') as e: e.create(['a word'])
except Exception as x: print(x)
with sch.edit('No note') as e: e.text('Checked in the lab', remove=True)
'''
# the library's footprint of a part gets a 3D model whose file is not there
MODEL_GONE = '''
from kipy.board_types import Footprint3DModel
fp = session.client.get_library_footprint(pcb.part('REF').lib, pcb.api._doc)
model = Footprint3DModel()
model.filename = '${KIPRJMOD}/gone.step'
fp.add_item(model)
session.client.save_library_footprint(fp)
'''
# tracks and vias that lead nowhere: a tail from a pad, a ring and a lone via
LOOSE_COPPER = '''
from kipy.board_types import Track
from kicad_agent.schematic import vec
like = next(t for t in pcb.api.get_tracks() if t.net.name == '/DATA-RB7')
x, y = next(p for p in pcb.part('U1').pads if p.net == '/DATA-RB7').at
def copper():
    return len(pcb.api.get_tracks()), len(pcb.api.get_vias())
with pcb.edit('What is loose already') as e: e.remove_loose('/DATA-RB7')
was = copper()
with pcb.edit('Junk') as e:
    for a, b in ((x, y), (x - 3, y)), ((200, 130), (205, 130)), ((205, 130), (205, 135)), ((205, 135), (200, 130)):
        t = Track()
        t.start, t.end, t.width, t.layer, t.net = vec(a), vec(b), like.width, like.layer, like.net
        e.create(t)
    e.via((210, 130), net='/DATA-RB7')
with pcb.edit('Judge') as e: e.remove_loose('/DATA-*', dry=True)
print('still there', copper() != was)
with pcb.edit('Clean') as e: e.remove_loose('DATA-RB7')
print('as before', copper() == was)
'''
RULES = '''
from kipy.project_types import NetClassAssignments, NetClassPatternAssignment
project = pcb.api.get_project()
power = next(c for c in project.get_net_classes() if c.name == 'POWER')
was = power.track_width
power.track_width = 600000
project.set_net_classes([power])
rule = NetClassPatternAssignment()
rule.pattern, rule.netclass = '/DATA*', 'POWER'
project.set_net_class_assignments(NetClassAssignments(pattern_assignments=[rule]))
net = next(n for n in pcb.api.get_nets() if n.name == '/DATA-RB7')
used = pcb.api.get_netclass_for_nets(net)['/DATA-RB7']
print('class', used.name, used.track_width)
power.track_width = was
project.set_net_classes([power])
rule.netclass = ''
project.set_net_class_assignments(NetClassAssignments(pattern_assignments=[rule]))
stackup = pcb.api.get_stackup()
core = next(l for l in stackup.layers if l.type == 2)  # BSLT_DIELECTRIC
thickness = core.thickness
core.thickness = core.dielectric.layers[0].thickness = 1000000
print('core', pcb.api.update_stackup(stackup).layers[4].thickness)
core.thickness = core.dielectric.layers[0].thickness = thickness
pcb.api.update_stackup(stackup)
'''
OWN = '''
from kipy.proto.common.types.base_types_pb2 import ElectricalPinType as E
session.symbol('mine:TWO', left=['P1:input'], right=['P2:tristate'])      # the library is made too
changed = session.client.get_library_symbol('Device:R')
changed.proto.id.library_nickname, changed.proto.id.entry_name = 'mine', 'R_TRI'
changed.pins[0].electrical_type = E.EPT_TRISTATE
session.client.save_library_symbol(changed)
'''
BOX = '''
from kipy.proto.schematic.schematic_types_pb2 import SPO_DOWN, SPO_RIGHT
session.symbol('mine:BOX', left=['A:input', 'B=7:input'], right=['Y:output'], top=['VDD:power_in'], bottom=['GND:power_in'], reference='X')
s = session.client.get_library_symbol('mine:BOX', sch.api.document)
pins = {p.number: p for p in s.pins}
print('numbers', sorted(pins))
assert s.proto.show_pin_names and s.proto.show_pin_numbers and all(p.visible for p in pins.values())   # a hidden power pin joins a global net
assert all(p.name_text_size == p.number_text_size == 1270000 for p in pins.values())
assert all(p.position.x % 1270000 == 0 and p.position.y % 1270000 == 0 for p in pins.values())
assert pins['3'].orientation == SPO_DOWN and pins['3'].position.y < 0 and pins['1'].orientation == SPO_RIGHT and pins['1'].position.x < 0   # y down
assert s.reference_field.proto.allow_auto_place and s.reference_field.visible and s.value_field.visible and not s.footprint_field.visible
with sch.edit('A box', sheet=1) as e: x = e.place('mine:BOX', at=(266.7, 190.5))
x = sch.part(x.ref).item
print('fields', x.reference_field.text.position != x.position and x.value_field.text.position != x.position)
'''
# (placed only in a KiCad without a window: in a bed it would be one more undo step of a kind that the steps do not account for)
LAYERS = '''
from kipy.board_types import BoardLayer as L
b = pcb.api
b.set_enabled_layers(4, [l for l in b.get_enabled_layers() if not L.Name(l).endswith('_Cu')])
stackup = b.get_stackup()
thickness = iter([210000, 1020000, 210000])
for l in stackup.layers:
    if l.type == 2: l.thickness = l.dielectric.layers[0].thickness = next(thickness)
b.update_stackup(stackup)
print('layers', b.get_copper_layer_count(), [l.thickness for l in b.get_stackup().layers if l.type == 2])
'''
RD = '''
session.symbol('mine:RD', left=['A'], right=['B'], footprint='mine:R_DRILL_1.2')
with sch.edit('A part with an own footprint', sheet=1) as e: e.place('mine:RD', at=(266.7, 160.02), ref='K9')
'''
RD_PLACED = '''
ref = 'K9'
with pcb.edit('Put it somewhere') as e: e.move(ref, to=(120, 52), angle=33)
with pcb.edit('On the back') as e: e.flip(ref)
print('placed', ref)
'''
RD_WHERE = '''
ref = 'K9'
print(ref, pcb.part(ref).at, pcb.part(ref).angle, pcb.part(ref).side)
'''
RD_CHANGED = '''
from kipy.board_types import Pad
from kipy.geometry import Vector2
fp = session.client.get_library_footprint('mine:R_DRILL_1.2', pcb.api.document)
for p in (i for i in fp.items if isinstance(i, Pad)): p.padstack.drill.diameter = Vector2.from_xy(1000000, 1000000)
session.client.save_library_footprint(fp)
'''
OUTLINE = '''
try:
    with pcb.edit('A second outline') as e: e.outline((60, 30), (240, 150))
except Problem as x: print('refused:', x)
with pcb.edit('A new outline, the old one away') as e: e.outline((60, 30), (240, 30), (240, 120), (60, 120), replace=True)
print('outline', pcb.outline(), sum(s.layer == pcb.layer('Edge.Cuts') for s in pcb.api.get_shapes()))
try:
    with pcb.edit('Two at once') as e:
        e.outline((60, 30), (240, 120), replace=True)
        e.outline((70, 40), (230, 110))
except Problem as x: print('refused again:', x)
with pcb.edit('A zone that follows it') as e: e.zone('GND', 'B.Cu', 'outline')
z = [z for z in pcb.api.get_zones() if not z.is_rule_area() and z.layers == [pcb.layer('B.Cu')] and z.net.name == 'GND'][-1]
print('zone', sorted((round(n.point.x / 1e6, 2), round(n.point.y / 1e6, 2)) for n in z.outline.outline.nodes))
'''
BOTH_IN_ONE = '''
with pcb.edit('A new outline, and what follows it') as e:
    e.outline((70, 40), (230, 110), replace=True)
    e.outline((55, 30), (240, 30), (240, 120), (55, 120), replace=True)
    e.zone('GND', 'B.Cu', 'outline', name='follows')
z, = [z for z in pcb.api.get_zones() if z.name == 'follows']
print('zone', sorted((round(n.point.x / 1e6, 2), round(n.point.y / 1e6, 2)) for n in z.outline.outline.nodes), 'edge', pcb.outline(), len(pcb.edges()))
'''
OPEN_OUTLINE = '''
edge = [s for s in pcb.api.get_shapes() if s.layer == pcb.layer('Edge.Cuts')]
with pcb.edit('An outline that is not closed') as e: e.remove(edge[0])
'''
TOGETHER = '''
with pcb.edit('Together') as e: e.move(['D4', 'D5'], by=(0, 0.3))
'''
TURN = '''
box = pcb.outline()
mid = (box[0] + box[2]) / 2
before = {str(p): (p.at, p.net) for q in pcb.parts() for p in q.pads}
with pcb.edit('Turn the board over') as e: e.turn_over()
after = {str(p): (p.at, p.net) for q in pcb.parts() for p in q.pads}
wrong = [k for k in before if abs(after[k][0][0] - (2 * mid - before[k][0][0])) > 1e-3 or abs(after[k][0][1] - before[k][0][1]) > 1e-3 or after[k][1] != before[k][1]]
print('pads', len(before), 'wrong', len(wrong), set(q.side for q in pcb.parts()))
'''
SHEET = '''
from kipy.schematic_types import SheetSymbol
from kicad_agent.schematic import vec
sheet = SheetSymbol()
sheet.position, sheet.size = vec((20.32, 20.32)), vec((25.4, 12.7))
sheet.name_field.text.value, sheet.filename_field.text.value = 'New', 'new.kicad_sch'
with sch.edit('A sheet') as e: e.create(sheet)
page = [n for n, name, *_ in sch.sheets() if name == 'New'][0]
with sch.edit('On it', sheet=int(page)) as e: e.place('mine:TWO', at=(50.8, 50.8))
'''
FOOT = '''
from kipy.board_types import BoardLayer as L, Footprint, Pad
from kipy.common_types import LibraryTableEntry
from kipy.geometry import Vector2
from kipy.proto.board.board_types_pb2 import PadStackShape as Shape, PadType
from kipy.proto.common.types.library_types_pb2 import LibraryTableScope as S, LibraryType as T
row = LibraryTableEntry()
row.nickname, row.uri, row.type = 'mine', '${KIPRJMOD}/mine.pretty', T.LT_FOOTPRINT
session.client.add_library_table_entry(row, S.LTS_PROJECT)
session.client.create_library(T.LT_FOOTPRINT, S.LTS_PROJECT, 'mine')
hole = Pad()
hole.number, hole.pad_type, hole.position = '', PadType.PT_NPTH, Vector2.from_xy(0, 0)
hole.padstack.layers = [L.BL_F_Cu, L.BL_B_Cu]
for layer in hole.padstack.copper_layers: layer.shape, layer.size = Shape.PSS_CIRCLE, Vector2.from_xy(600000, 600000)
hole.padstack.drill.diameter = Vector2.from_xy(600000, 600000)
mic = Footprint()
mic.proto.id.library_nickname, mic.proto.id.entry_name = 'mine', 'HOLE'
mic.add_item(hole)
session.client.save_library_footprint(mic)
stock = session.client.get_library_footprint('Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal', pcb.api.document)
stock.proto.id.library_nickname, stock.proto.id.entry_name = 'mine', 'R_DRILL_1.2'
for p in (i for i in stock.items if isinstance(i, Pad)): p.padstack.drill.diameter = Vector2.from_xy(1200000, 1200000)
session.client.save_library_footprint(stock)
back = session.client.get_library_footprint('mine:R_DRILL_1.2', pcb.api.document)
print('drills', [p.padstack.drill.diameter.x for p in back.items if isinstance(p, Pad)])
'''
# board.md's calls for net classes, limits, the stackup and own footprints
SETUP = '''
was = pcb.net_classes()['POWER']['track']
print('class', pcb.net_class('POWER', track=0.6)['track'])
made = pcb.net_class('CLOCK', track=0.3, pair=(0.2, 0.15), nets=['/DATA-RB7'])
print('made', made['track'], made['pair'], made['nets'], made['clearance'])
net = next(n for n in pcb.api.get_nets() if n.name == '/DATA-RB7')
print('applies', pcb.api.get_netclass_for_nets(net)['/DATA-RB7'].track_width)
for pattern in '/DATA-RB[5-8]', '/DATA-RB?', '/[A-D]*-RB?', 'DATA-RB?', '/DATA-RB7{1}':
    print('pattern', pattern)
    kept = pcb.net_class('CLOCK', nets=pattern)['nets'][-1]
    print('kept', kept)
    pcb.net_class('', nets=kept)
pcb.net_class('', nets='/DATA-RB7')
print('taken', pcb.net_classes()['CLOCK']['nets'])
pcb.net_class('POWER', track=was)
low = pcb.limits()
print('limits', pcb.limits(track=0.15, drill=0.3, ring=0.12)['track'], pcb.limits()['drill'], pcb.limits()['ring'])
pcb.limits(**low)
'''
SETUP_OWN = '''
from kipy.board_types import Pad
from kicad_agent.boardsetup import pad
session.footprint('mine:HDR', like='Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal', drill=1.2, size=2.0)
session.footprint('mine:MIC', [pad('', 0, 0, 0.6, drill=0.6), pad(1, -1.5, -1.5, 0.8), pad(2, 1.5, -1.5, (0.8, 1.2))])
back = session.client.get_library_footprint('mine:HDR', pcb.api.document)
print('header', sorted({(p.padstack.drill.diameter.x, p.padstack.copper_layers[0].size.x) for p in back.items if isinstance(p, Pad)}))
mic = session.client.get_library_footprint('mine:MIC', pcb.api.document)
print('mic', sorted((p.number, int(p.pad_type)) for p in mic.items if isinstance(p, Pad)))
try:
    session.footprint('mine:MIC', [pad(1, 0, 0, 1)])
except Exception as x:
    print('refused')
'''
# A wire between two pins in line, and a branch that ends on the way, open: KiCad would go round its end
MEET = '''
with sch.edit('Parts', sheet=1) as e:
    ra = e.place('Device:R', at=(121.92, 165.1), value='1k')
    rb = e.place('Device:R', at=(121.92, 185.42), value='1k')
    rc = e.place('Device:R', at=(134.62, 175.26), value='1k', angle=90)
with sch.edit('A branch that ends on the line', sheet=1) as e: e.wire(f'{rc.ref}.1', (121.92, 175.26))
with sch.edit('The line', sheet=1) as e: e.wire(f'{ra.ref}.2', f'{rb.ref}.1')
print('nets', len({sch.part(r).pin(p).net for r, p in ((ra.ref, '2'), (rb.ref, '1'), (rc.ref, '1'))}))
'''
FREE = '''
with pcb.edit('Their references, round the parts') as e:
    for p in pcb.parts(): e.text(p.ref, free=True)
'''
SWAP = '''
a, b = pcb.part('D2').at, pcb.part('D3').at
with pcb.edit('Two parts change places') as e:
    e.move('D2', to=b)
    e.move('D3', to=a)
with pcb.edit('Hide all') as e:
    for p in pcb.parts(): e.text(p.ref, visible=False)
'''
CROWD = "with pcb.edit('Crowd R8') as e: e.move('R8', by=(0.8, 0))"  # onto a track: a clearance error, so a marker
# a footprint whose link to its symbol is gone: another id at the end of the path
LOSE_LINK = '''
with pcb.edit('Link') as e:
    part = next(p for p in pcb.parts() if p.ref == 'R5')
    part.item.proto.symbol_path.path[-1].value = '00000000-0000-0000-0000-000000000001'
    e.update(part.item)
'''
# what a sync takes from the board: an attribute the symbol hasn't, a group the schematic hasn't
OWN_OF_BOARD = '''
from kipy.board_types import Group
with pcb.edit('Of the board') as e:
    p = pcb.part('R5'); p.item.attributes.exclude_from_position_files = True; e.update(p.item)
group = Group(); group.proto.name = 'resistors'
for ref in ('R5', 'R6'):
    group.proto.items.add().value = pcb.part(ref).item.id.value
commit = pcb.api.begin_commit(); pcb.api.create_items(group); pcb.api.push_commit(commit, 'group')
'''
BOARD_HAS = "print(pcb.part('R5').item.attributes.exclude_from_position_files, [len(g.proto.items) for g in pcb.api.get_groups() if g.name == 'resistors'])"
MARK = "with pcb.edit('Mark') as e: p = pcb.part('R5'); p.item.attributes.not_in_schematic = {}; e.update(p.item)"
OUR_CLASS = """p = pcb.api.get_project()
c = next(c for c in p.get_net_classes() if c.name == 'Default')
c.clearance = 350000
p.set_net_classes([c])"""
BAD_FOOTPRINT = '''
with sch.edit('A footprint nobody has', sheet=1) as e:
    r = e.place('Device:R', at=(254, 177.8), value='1K', footprint='NoSuchLibrary:R_0603')
print('ref', r.ref)
'''
ORDER_NUMBER = "with sch.edit('An order number', sheet=1) as e: e.set('R1', LCSC='C25804')"


MOVES = "for ref in ('C6', 'R8', 'C9'):\n    with pcb.edit(f'Move {ref}') as e: e.move(ref, by=(0, 1))\n"
STUCK = """
import time
with pcb.edit('Move C6') as e: e.move('C6', by=(0, 1))
while True:
    try:
        with pcb.edit('Never') as e:
            e.move('R8', by=(0, 1))
            time.sleep(60)
    except:
        pass
"""


# A KiCad with a window, ended after the person said so. Other KiCads of this user may run on this machine (a test beside others): only those this test
# started count
STOP_ASKED = '''
import os
import kicad_agent.session as S
project = session.project
S.kicads_of_this_user = lambda: []
S.hidden = lambda: None  # tests run in containers, too
S.stop(project, discard=True, asked=True)
print('locks', S.locks(project))
'''


class Run:
    def __init__(self, env, project, out):
        self.env, self.project, self.out, self.failed = env, project, out, 0
        self.files = [project.replace('.kicad_pro', '.kicad_' + kind) for kind in ('sch', 'pcb')]

    def kc(self, *arguments, code=0, stdin=None):
        r = subprocess.run([beds.SKILL, *arguments, '-p', self.project] if 'py' not in arguments else
                           [beds.SKILL, '-p', self.project, *arguments], env=self.env, input=stdin, capture_output=True, text=True)
        text = (r.stdout + r.stderr).strip()
        if code is not None and r.returncode != code:
            self.check(f'kc {" ".join(arguments)} exits with {code}', False, text)
        if 'another program (' in text or 'that is no undo step' in text:
            self.check(f'kc {" ".join(arguments)} tells of others only what they did', False, text)
        return text

    def check(self, what, ok, detail=''):
        print(f'{time.time() - began:5.1f} s  {os.path.basename(self.out):8} ', 'ok  ' if ok else 'FAIL', what, flush=True)
        if not ok:
            self.failed += 1
            print('        ' + str(detail).replace('\n', '\n        '))

    def says(self, what, text, *parts):
        self.check(what, all(p in text for p in parts), f'wanted {parts} in:\n{text}')


def objects(run):
    """Items as they were read, and all arguments of `place`: on a sheet that is not the one shown, too"""
    run.says('items as they were read', run.kc('py', stdin=OBJECTS), 'BOM True True {} +0V9 AGND2', 'no power symbol +0V9 in the libraries: power:VCC with that value',
             'AGND2 (power:GND)')


ENDING = """
import sys
sys.path.insert(0, sys.argv[1])
import children
with children.end_with_us():
    lasting = [children.start(['sleep', '61.7']) for _ in range(3)]
    while True: children.start(['true']).wait()  # a signal is to fall into a start, too
"""


def ended(run):
    """`timeout` sends its signal twice, to us and to our group: neither may wait for a lock that the other has"""
    slow = []
    for n in range(20):
        t, after = time.time(), 0.3 + n / 100
        r = subprocess.run(['timeout', '-k', '6', str(after), sys.executable, '-c', ENDING, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + '/skills/kicad/scripts/kicad_agent'], capture_output=True, text=True)
        if time.time() - t > after + 3 or r.returncode != 124:
            slow.append((round(time.time() - t, 1), r.returncode, r.stderr[-200:]))
    left = subprocess.run(['pgrep', '-f', 'sleep 61.7'], capture_output=True, text=True).stdout.split()
    run.check('a signal ends us and what we started, whenever it comes', not slow and not left, f'{slow} {left}')


def turns(run):
    run.says('parts that turn keep what they are joined to, wires are found by their pins', run.kc('py', stdin=TURNS), 'straight True\nschematic', 'stayed True', 'Q1.2: a wire would lead round the part, so labels', 'of 20 enough', 'D.7 (unconnected-(U', 'D-GND-Pad7))\'] True', 'forgotten True',
             'nothing done, as pins would be joined otherwise than before: joined in', 'as before True', "stub 3 ['GND']", 'way True', 'parted True')
    with open(f'{run.out}/circuit.json', 'w') as f:
        f.write(run.kc('circuit'))
    run.says('the same circuit', run.kc('circuit', '--compare', f'{run.out}/circuit.json'), 'the same circuit: ')


def beyond_the_page(run):
    """What lies beside the drawing sheet, on the board and on a sheet, is in the pictures"""
    r = run.kc('py', stdin="print('was', *pcb.part('C6').at)\nwith pcb.edit('Beside the page') as e: e.move('C6', to=(-40, 60))\nwith sch.edit('Beside the page', sheet=1) as e: e.place('Device:R', at=(-50.8, 50.8), ref='R99', value='1K')")
    was = ', '.join(re.search(r'was (\S+) (\S+)', r).groups())
    for what, *arguments in (('a part', 'C6'), ('what is on the layers asked for', '--layers', 'F.Cu,Edge.Cuts', '--area=-45,55,-35,70'), ('all of the board', '--all'), ('all of the back', '--all', '--side', 'back'),
                             ('a part on a sheet', '--sch', 'R99'), ('all of a sheet', '--sch', '--all', '--sheet', '1')):
        r = run.kc('look', *arguments, '--width', '500', '-o', f'{run.out}/beyond.png')
        (x1, x2, y1, y2), scale = map(float, re.search(r'x (\S+)\.\.(\S+), y (\S+)\.\.(\S+) mm', r).groups()), float(re.search(r'([\d.]+) pixels per mm', r)[1])
        x, y = (-50.8, 50.8) if '--sch' in arguments else (-40, 62.5)  # the middle of the part
        run.check(f'beyond the page: {what}', x1 < x < x2 and y1 < y < y2 and colours(f'{run.out}/beyond.png', *(round(v * scale) for v in (x - 4 - x1, y - 4 - y1, x + 4 - x1, y + 4 - y1))) > 1, r)
    run.kc('py', stdin="with sch.edit('Out', sheet=1) as e: e.remove('R99')\nwith pcb.edit('Back') as e: e.move('C6', to=(" + was + "))")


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
    says('an area that reaches beyond the page is shown as asked', kc('look', '--layers', 'F.Cu', '--area', '185,25,335,175', '-o', f'{run.out}/wide.png'), 'x 185.00..335.00, y 25.00..175.00 mm')
    beyond_the_page(run)
    r = kc('look', '--3d', 'U1', '--side', 'bottom', '-o', f'{run.out}/3d.png')
    run.check('a 3D picture of the open board', 'board in 3D, from the bottom, around U1' in r
              and int.from_bytes(open(f'{run.out}/3d.png', 'rb').read(20)[16:], 'big') > 1500, r)
    says('a small 3D picture is not drawn', kc('look', '--3d', '--width', '199', code=1), '200 pixels wide or more')
    r = kc('parts', 'U*', 'Q1')
    run.check('several patterns', len(r.splitlines()) == 7 and 'Q1  BC237' in r, r)
    r = kc('py', code=1, stdin="with pcb.edit('x') as e:\n    e.move('R99', by=(1, 1))")
    run.check('a foreseeable error is one line', r.startswith('kc: stdin, line 2: no R99') and '\n' not in r, r)
    says('an edit without `with`', kc('py', code=1, stdin="sch.edit('x').move('R8', by=(1.27, 0))"), 'an edit is a block')
    says('off the grid', kc('py', code=1, stdin="with sch.edit('x', sheet=1) as e: e.wire((10.3, 20.4), (12.7, 20.32))"), '10.16,20.32')
    says('a failing block changes nothing', kc('py', stdin=STATE + FAILS_INSIDE + STATE), 'board')
    before = kc('py', stdin=STATE)
    r = kc('py', code=1, stdin=TOO_FAR)
    says('a wire that is no good is refused, with all of the block', r, 'nothing done', 'U1.7 to R22.1: a wire would be', 'e.label')
    r = kc('py', stdin=COVERS)
    says('what lies on something is told', r, "\n  ! D13: on wire 55.88,113.03 - 74.93,113.03, label 'VPP-MCLR'", '\n  ! R22: on wire 152.4,', '\n  ! wire 60.96,107.95 - 152.4,107.95: on U5')
    run.check('and what does not is not', r.count('!') == 3, r)
    r = kc('py', stdin=BEYOND)
    says('what is off the page is told, and a text on its own part', r, "\n  ! label 'VCC_PIC': on the edge of the sheet or beyond",
         '; its value on its own symbol or text')
    run.check('and nothing else', r.count('!') == 2, r)
    r = kc('py', stdin=ADD_LED)
    says('parts that touch need no wire', r, 'no wire needed: R23.2 and R22.1 are connected already')
    run.check('a ground at the pin of an LED covers nothing', '!' not in r, r)
    refs = repr(re.search('parts (.*)', r)[1].split())
    says('remove them and what they had', kc('py', stdin=TAKE_LED.replace('REFS', refs)), 'removed with', 'GND', 'wire')
    run.check('and the schematic is as it was', before == (r := kc('py', stdin=STATE)), f'{before}\nbut\n{r}')
    says('move texts', kc('py', stdin=TEXTS), 'U1 value at 101.6,50.3', 'value U1 at 183,113')
    r = kc('py', code=1, stdin=SHORT)
    says('a move that would connect others is refused', r, 'nothing done', 'R1 pin 2: Net-(D2-A) -> /VPP_ON')
    step('drag', 'Schematic', lambda: run.check('move a part with its wires', (r := kc('py', stdin=DRAG)) ==
                                                 'schematic: Move C9\n  C9 to 142.24,25.4\n    4 wires drawn along: 142.24,19.05 - 142.24,21.59, 142.24,19.05 - 154.94,19.05, '
                                                 '142.24,29.21 - 142.24,31.75, 142.24,31.75 - 154.94,31.75\n  ! C9: its footprint on wire 142.24,29.21 - 142.24,31.75', r))
    step('move', 'PCB', lambda: says('move a part', kc('py', stdin=MOVE), 'R8 to 139.015,91.059'))
    step('capacitor', 'Schematic', lambda: says('add a capacitor', kc('py', stdin=CAPACITOR), 'C8.1: /pic_sockets/VCC_PIC', 'C8.2: GND'))
    says('electrical rules', kc('erc'), 'ERC: 0 errors')
    kc('look', '--sch', 'C8', '-o', f'{run.out}/look-c8-schematic.png')
    says('a picture leaves no part out unsaid', kc('look', '--sch', 'C8', 'RV1', code=1), "RV1 is on sheet 'pic_programmer', not on 'pic_sockets'")
    says('sync tells first', kc('sync', '--dry'), 'Add C8')
    synced = []
    step('sync', 'PCB', lambda: synced.append(kc('sync')))
    says('sync', synced[0], 'to be placed: C8')
    run.check('sync counts what is routine for new parts', 'about the fields and pins of the new parts left out' in synced[0] and 'Updated C8 ' not in synced[0], synced[0])
    new_lines = [l for l in synced[0].splitlines() if re.match(r'(Connected|Changed|Updated|Reconnected) (REF\*\* \w+ \w+ to )?(C8|R22)\b|Added net', l)]
    run.check('and no line of KiCad about a new part or net is left, whatever its wording', not new_lines and re.search(r'\d new nets: .*NEWNET', synced[0]), synced[0])
    step('place', 'PCB', lambda: says('place it', kc('py', stdin=PLACE), 'C8 to 173,112'))
    step('update', 'PCB', lambda: says('a footprint as in the library', kc('update', 'Q1', '--footprints'), 'Updated Q1 from library', '3D models: '))
    step('update symbols', 'Schematic', lambda: says('a symbol, its texts too', kc('update', 'R1', '--symbols', '--texts'), 'Updated R1 from library', "Text of 'Datasheet' placed"))
    r = kc('drc', code=None)
    says('design rules see the open pads', r, 'unconnected_items', 'C8.2 [GND]')
    run.check('and both ends of the missing line', re.search(r'unconnected_items: .*C8\.2 \[GND\].* at [\d.]+,[\d.]+ to (about )?[\d.]+,[\d.]+', r), r)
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
    made = {}
    both = f"{SHAPES}\nprint('--')\n{SWAP}\nprint('--')\n{CORNER}\nprint('--')\n{PADS}"  # one script: one undo step
    step('items', 'PCB', lambda: made.update(zip(('shapes', 'texts', 'corner', 'pads'), kc('py', stdin=both).split('\n--\n'))))
    r = made['shapes']
    says('what an edit creates is told', r, '+ zone GND B.Cu: 4 corners 300,200', '+ keep-out copper vias F.Cu B.Cu: 4 corners 320,200', '+ rectangle on Dwgs.User: 300,190 - 310,195', '+ loop on Cmts.User',
         "+ text 'hello' on B.SilkS", "+ text 'raw' F.Fab")
    says('a keep-out has what it says', r, 'keepout [(True, True, False)]')
    run.check('the zone is filled in the same step', r.rstrip().endswith('GND'), r)
    r = made['corner']
    run.check('a part in the empty corner of an upright box overlaps nothing', not any('overlaps' in l and 'R8' in l for l in r.splitlines()), r)
    planned = []

    def route_away():
        kc('py', stdin=AWAY)
        planned.append(kc('route', '/DATA-RB7', '--seconds', '10'))
    step('away', 'PCB', route_away)
    says('a zone that does not reach the pads is not said to join them', planned[0], '/DATA-RB7 has a zone, which does not reach P2.28', ': 0 vias and')
    run.check('and not "to it"', 'tracks to it' not in planned[0], planned[0])
    run.check('parts that change places in one block overlap nothing at the end', 'overlaps' not in made['texts'].split('board: Hide all')[0], made['texts'])
    says('texts of all parts: a count, not a line each', made['texts'], ' texts of parts: 0 shown, ')
    says('by a pad', made['pads'], 'R8 to 150,110.16 90°, pad 2 at 150,100', 'pad (150.0, 100.0) 90.0', 'pad (150.0, 100.0)\n', 'pad (151.0, 102.0)')
    meet = []
    step('meet', 'Schematic', lambda: meet.append(kc('py', stdin=MEET)))
    says('a wire meets the open ends on its way', meet[0], 'it meets on the way: open end at 121.92,175.26', 'nets 1')
    freed, repeated = [], []
    step('free', 'PCB', lambda: freed.append(kc('py', stdin=FREE)))
    run.check('references to the first free place, or told that there is none', ' texts of parts: ' in freed[0] and 0 < freed[0].count('no room for its reference') < 14, freed[0])
    step('repeat', 'PCB', lambda: repeated.append(kc('py', stdin="with pcb.edit('Channel') as e: e.repeat(['R12', 'R13'], ['R17', 'R19'], at=(95, 75), angle=37)\n")))
    says('a group again, elsewhere and turned', repeated[0], 'R17 to 95,75 37°', 'tracks and vias of the group at 95,75, 37 degrees')
    step('wires', 'Schematic', lambda: says('KiCad draws wires, no-connects go', kc('py', stdin=WIRES), '- the no-connect at 114.3,105.41',
                                            '+ wire U5.17 to U5.18', '+ wire U5.16 to U5.15', 'U5.17: unconnected-(U5-RA0-Pad17) -> Net-(U5-RA0)',
                                            'U5.1: unconnected-(U5-RA2-Pad1) -> Net-(U5-RA2)', 'free (142.24, 91.44, 172.24, 111.44)'))
    run.check('pins in every orientation', not (r := kc('py', stdin=ORIENTATIONS, code=None)).count('Error'), r)
    run.check('pads and texts of turned and flipped parts', not (r := kc('py', stdin=FRAMES, code=None)).count('Error'), r)
    says('no BOM and placement file that contradict each other', kc('export', 'bom', 'pos', '-o', f'{run.out}/refused', code=1),
         'nothing written', 'missing on the board: D9 R18. `kc sync` is due')
    run.check('nothing is written', not os.path.exists(f'{run.out}/refused'))
    says('one of them warns', kc('export', 'pos', '-o', f'{run.out}/fab'), 'WARNING: schematic and board disagree', 'missing on the board: D9 R18')
    kc('export', 'pdf', 'gerbers', 'bom', '-o', f'{run.out}/fab')
    says('files', ' '.join(os.listdir(f'{run.out}/fab')), *(f'pic_programmer{e}' for e in ('.pdf', '-gerbers.zip', '-bom.csv', '-pos.csv')))
    with open(f'{run.out}/fab/pic_programmer.pdf', 'rb') as f:
        run.check('the pdf has a page for each sheet', len(re.findall(rb'/Type\s*/Page\b', f.read())) == 2)
    before = kc('py', stdin=STATE)
    says('what is no argument there is refused', kc('py', code=1, stdin="with sch.edit('x') as e: e.set('R1', angle=90)"), 'angle is no argument here')
    run.check('nor done', before == kc('py', stdin=STATE))
    says('net classes and the stackup are read and set', kc('py', stdin=RULES), 'class POWER 600000', 'core 1000000')
    kc('py', stdin=OWN)
    here = os.path.basename(run.out) == 'headless'
    r = kc('py', stdin=BOX if here else BOX.split("with sch.edit('A box'")[0])
    says('an own symbol that is a box: as the stock ones are', r, 'numbers [\'1\', \'2\', \'3\', \'4\', \'7\']', *['fields True'] * here)
    says('and its pins are told', r, '7=B (input) left', '3=VDD (power_input) top')
    says('an own symbol, from no file, with a pin of another type', kc('describe', 'mine:TWO') + kc('describe', 'mine:R_TRI'), 'pin 2=P2 (tristate)', 'pin 1 (tristate)')

def variants(run):
    """Design variants: what is exported is never left open, and what is read and written is the default one's."""
    kc, says, out = run.kc, run.says, f'{run.out}/variants'

    def export(*options, code=0):
        shutil.rmtree(out, ignore_errors=True)
        told = kc('export', 'bom', 'pos', '-o', out, *options, code=code)
        name = f'{out}/pic_programmer' + ('-Lite' if "design variant: 'Lite'" in told else '')
        return told, *(text(f'{name}-{kind}.csv') if os.path.exists(out) else '' for kind in ('bom', 'pos'))

    def fits(what, made, told, value, c9):
        run.check(what, told in made[0] and all(value in t and ('C9' in t) == c9 for t in made[1:]), '\n'.join(made))

    kc('sync', code=None)  # in a bed the steps are undone, in a KiCad without a window they stay: parts that have no footprint
    r = export()[0]
    run.check('no word about variants where there are none', 'design variant' not in r, r)
    says('nor one to ask for', export('--variant', 'Lite', code=1)[0], 'the project has none')
    kc('py', stdin=VARIANTS)
    kc('sync', code=None)
    fits('the variant shown', export(), 'design variant: the default one, as shown', '10K', True)
    kc('py', stdin="sch.api.set_current_variant('Lite')")
    says('status names the one shown', kc('status'), "schematic, showing design variant 'Lite': ", 'board: ')
    says('two of them: which?', export(code=1)[0], "the schematic shows 'Lite', the board shows the default one", "'Lite', 'Pro' and default")
    fits('one by name', r := export('--variant', 'Lite'), "design variant: 'Lite'", '22K', False)
    says('and what is not placed', r[0], 'not fitted, so not in the placement file: 1 (C9)')
    kc('export', 'gerbers', 'netlist', 'bom', '--variant', 'default', '-o', out)
    kc('export', 'gerbers', 'netlist', '--variant', 'Lite', '-o', out)
    r = sorted(os.listdir(out))
    run.check('two in one folder', r == sorted(['gerbers', 'gerbers-Lite', *(f'pic_programmer{e}' for e in (
        '-gerbers.zip', '-Lite-gerbers.zip', '-bom.csv', '-Lite-bom.csv', '-Lite-pos.csv', '.net'))]), r)
    fits('the default one while another is shown', export('--variant', 'default'), 'design variant: the default one', '10K', True)
    r = export('--variant', 'lite', code=1)
    run.check('one that is not there', "no design variant 'lite'" in r[0] and not os.path.exists(out), r)
    kc('py', stdin="pcb.api.set_current_variant('Lite')")
    fits('the one shown in both', export(), "design variant: 'Lite', as shown", '22K', False)
    says('and it is still shown', kc('status'), "schematic, showing design variant 'Lite': ", "board, showing design variant 'Lite': ")
    says('rules are checked in the one shown', kc('erc', code=None) + kc('drc', '--parity', code=None),
         "ERC, showing design variant 'Lite': ", 'Netclass Bogus is not defined: R1', "DRC, showing design variant 'Lite': ")
    says('a whole sheet of a variant', kc('describe', 'C6') + kc('parts', 'C6'),
         "all of sheet 'pic_sockets': design variant 'Lite': not in BOM", "(its sheet: design variant 'Lite': not in BOM)")
    says('a part and its variants', kc('describe', 'R1'), 'part R1 10K', "in design variant 'Lite': Netclass=Bogus, Value=22K")
    says('in the list too', kc('parts', 'C9'), "C9  220nF", "(design variant 'Lite': DNP)")
    says('an edit is of the default one and says so', kc('py', stdin="with sch.edit('R1', sheet=1) as e: e.set('R1', value='33K')"),
         "R1: value 33K; design variant 'Lite': Netclass=Bogus, Value=22K")
    says('as it is', kc('describe', 'R1'), 'part R1 33K', "in design variant 'Lite': Netclass=Bogus, Value=22K")
    kc('py', stdin="with sch.edit('DNP', sheet=1) as e: e.set('R2', dnp=True); e.set('C9', variant='Lite', dnp=False)")
    says('fitted in one of them only', export(code=1)[0], 'fitted by the schematic, DNP on the board: C9;', 'fitted by the board, DNP in the schematic: R2.')
    says('and in the default variant', export('--variant', 'default', code=1)[0], 'contradict each other. fitted by the board, DNP in the schematic: R2.')
    kc('sync', code=None)
    says('sync settles it', export('--variant', 'default')[0], 'not in the placement file: 1 (R2)')
    r = export('--variant', 'Lite')
    run.check('in the variant too', 'WARNING' not in r[0] and all('"C9"' in t.replace('C9,', '"C9",') for t in r[1:]), r)
    kc('py', stdin="with sch.edit('A sheet', sheet=1) as e:\n"
                   "    s, = e.scope.get_sheet_symbols(); s.dnp = True; e.update(s, e.scope)")
    says('a whole sheet not fitted', export('--variant', 'Pro', code=1)[0], 'fitted by the board, DNP in the schematic: C6 C7')
    kc('py', stdin="with sch.edit('A sheet', sheet=1) as e:\n"
                   "    s, = e.scope.get_sheet_symbols(); s.dnp = False; e.update(s, e.scope)")
    says('a field that the part has not', kc('py', code=1, stdin="with sch.edit('x', sheet=1) as e: e.set('R1', variant='Lite', MPN='1')"),
         'R1 has no field MPN')
    says('all units of a part', kc('py', stdin=UNITS), "U2 in design variant 'Lite': value 74LS125, in_bom False")
    r = kc('export', 'bom', '--variant', 'Pro', '-o', out) and text(f'{out}/pic_programmer-Pro-bom.csv')
    run.check('one value in the BOM', '"U2","74AHC125",' in r, r)
    r = kc('export', 'bom', '--variant', 'Lite', '-o', out) and text(f'{out}/pic_programmer-Lite-bom.csv')
    run.check('and not in that of the variant', 'U2' not in r, r)
    says('and the board gets it', kc('sync', code=None), 'from 74HC125 to 74AHC125', "'74LS125' on variant Lite")
    says('a reference too', kc('py', stdin="with sch.edit('U20', sheet=1) as e: e.set('U2', new_ref='U20')\n"
                                           "print([p.unit for p in sch.parts() if p.ref == 'U20'])"), '[1, 2, 3, 4]')
    kc('py', stdin="sch.api.add_variant('New')")
    says('one that the board has not yet', export('--variant', 'New', code=1)[0], "the board has no design variant 'New'", '`kc sync` is due')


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
        run.says('the person turned it', r := run.kc('status'), '2 through the API', "1 by the person ('Rotate')")
        run.says('which is told', r, "meanwhile, in the board:\n  the person did 'Rotate': changed Footprint R8")
        run.check('once, and nothing of ours', 'meanwhile' not in (r := run.kc('status')) and r.count('the person did') == 0, r)
        run.says('which is not ours to undo', run.kc('undo', code=1), 'nothing undone', 'made by the user')
        bed.key('ctrl+z', 'PCB')
        time.sleep(1)
        run.says('they took it back, now ours goes', run.kc('undo'), "the person undid 'Rotate'", 'undone: Move R8 (board)')
        run.check('and all is as before', before == (r := run.kc('py', stdin=STATE)), f'{before}\nbut\n{r}')
        run.says('redo', run.kc('redo'), 'redone: Move R8 (board)')
        bed.key('ctrl+z', 'PCB')
        time.sleep(1)
        run.says('undone by the person already, so the one before', run.kc('undo'), "the person undid your 'Move R8': changed Footprint R8", 'undone: Update Netlist (board)')
        run.says('which was the first', run.kc('undo', code=1), 'nothing to undo')
        run.kc('redo')
        run.kc('refill')
        bed.key('r', 'PCB')
        time.sleep(1)
        run.says('a fill is known by its own id, whoever came after it', run.kc('undo', code=1), "nothing undone: 'Fill Zone(s)'", 'made by the user')
        bed.key('ctrl+z', 'PCB')
        time.sleep(1)
        run.says('and goes alone', run.kc('undo'), 'undone: Fill Zone(s) (board)')
        run.says('a fill that the person cancels is not told as done', run.kc('py', stdin=CANCELLED), 'WARNING: zones may be out of date',
                 'the person cancelled the fill', 'steps: 1')
        run.says('a check fills zones that are out of date', run.kc('drc'), 'zones were out of date: filled anew', 'DRC: 0 errors')
        run.says('and undo takes that back with the last edit', run.kc('undo'), 'undone: Fill Zone(s) (board)', 'undone: Update Netlist (board)')
        run.says('redo brings both', run.kc('redo'), 'redone: Update Netlist (board)', 'redone: Fill Zone(s) (board)')
        before = run.kc('py', stdin=STATE)
        run.kc('py', stdin=MOVE)
        run.kc('undo')
        r = run.kc('drc') + run.kc('refill')
        run.check('what is up to date is left alone', 'filled anew' not in r and before == run.kc('py', stdin=STATE), r)
        run.says('and the redo list with it', run.kc('redo'), 'redone: Move R8 (board)')
        run.kc('undo')
        run.kc('py', stdin="with sch.edit('On R17', sheet=1) as e: e.text('R18', 'value', to=sch.part('R17').at)")
        run.says('what our own edits put on something', run.kc('overlaps', '--mine'), 'R18 Value')
        run.kc('undo')
        run.check('and no longer when undone', 'R18' not in (r := run.kc('overlaps', '--mine')), r)
        run.kc('py', stdin=TEXT)
        run.kc('undo')
        r = run.kc('selection')
        run.check('a part keeps its nets when its text is put back', 'part C9' in r and 'VPP: ' in r and 'not connected' not in r, r)
        run.kc('py', stdin=DRAG)
        bed.click(350, 990, 'Schematic')  # keys go to the drawing from now on
        told = []
        slow = threading.Thread(target=lambda: told.append(run.kc('py', code=1, stdin=SLOW)))
        slow.start()
        time.sleep(7)
        bed.key('ctrl+z', 'Schematic')  # nothing holds them up: they take back the move of C9
        slow.join()
        run.says('an edit of what the person changed meanwhile says so', told[0], 'C9 was changed in the editor since it was read (position: ', 'read again')
        run.says('the next command, too', run.kc('status'), "meanwhile, in the schematic:\n  the person undid your 'Move C9'")
        run.check('and nothing of it is there', before == (r := run.kc('py', stdin=STATE)), f'{before}\nbut\n{r}')
        run.says('rename', run.kc('rename', 'CLOCK-RB6', 'SCLK'), '9 labels and sheet pins', '34 tracks, vias and zones')
        r = run.kc('undo')
        run.check('undone in both editors at once', '(schematic)' in r and '(board)' in r and before == run.kc('py', stdin=STATE), r)
        r = run.kc('py', stdin=SHORT.replace('by=', 'nets=True, by='))
        run.says('a move may connect others if that is meant', r, 'R2 to 87.63,50.8', 'R1.2: Net-(D2-A) -> /VPP_ON')
        run.kc('undo')
        run.says('and wires may stay behind', run.kc('py', stdin=SHORT.replace('by=', 'wires=False, by=')), 'R2.1: /VPP_ON -> Net-(D2-A)')
        run.kc('undo')

        before = run.kc('py', stdin=STATE)
        for some in objects, turns:
            some(run)
            run.kc('undo')
            run.check('undone', before == (r := run.kc('py', stdin=STATE)), r)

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
        run.kc('drc')
        run.says('a check with nothing to fill changes nothing', run.kc('status'), 'board: saved')
        run.kc('py', stdin='pcb.api.revert()')
        run.says('read from its file anew: all is to be read again', run.kc('status'), 'meanwhile the board was opened again', 'READ AGAIN')
        run.check('which is told once', 'meanwhile' not in (r := run.kc('status')), r)
        run.kc('py', stdin=UNREADABLE)
        # the person is in the middle of a track
        run.kc('show', 'C6')
        bed.key('Escape', 'PCB')
        bed.key('x', 'PCB')
        bed.click(955, 606, 'PCB')
        time.sleep(0.5)
        began_at = time.time()
        r = run.kc('status')
        run.check('status answers at once while they draw a track', time.time() - began_at < 5, f'{time.time() - began_at:.1f} s')
        begun = "the PCB editor has a track begun ('Route Single Track'): finish it or press Esc there"
        run.says('and says what they have begun', r, 'board: ', begun)
        run.check('the schematic of it is told as usual', 'schematic: saved' in r, r)
        run.says('selection answers too', run.kc('selection'), 'Active tool: Route Single Track')
        run.says('reading goes on, and it is said that edits wait', run.kc('parts', 'C6'), 'C6', begun, 'Edits wait')
        r = run.kc('py', stdin="with pcb.edit('x') as e: e.move('C6', by=(1, 0))", code=1)
        run.says('an edit waits, then says what the person is at and how they end it', r, 'KiCad is busy: ' + begun, 'nothing was changed', 'kc --wait')
        threading.Timer(4, lambda: bed.key('Escape', 'PCB')).start()
        began_at = time.time()
        r = run.kc('--wait', '60', 'py', stdin="with pcb.edit('x') as e: e.move('C6', by=(1, 0))")
        run.check('one that may wait longer goes in when they are done, the tool still on', time.time() - began_at < 20 and 'Active tool: Route Single Track' in run.kc('selection'), r)
        run.kc('undo')
        bed.key('Escape', 'PCB')
        bed.key('Escape', 'PCB')
        time.sleep(0.5)
        run.says('they are done, and it all answers again', run.kc('parts', 'C6'), 'C6')
        # a rule check leaves the person's editors alone, unless it is to show there
        run.kc('py', stdin=CROWD)
        view = lambda: [open(f, 'rb').read() for f in pictures(run.kc('look'))]
        before = view()
        r = run.kc('erc', '--all', code=None)
        run.check('there is something to find in the schematic', not r.startswith('ERC: 0 errors, 0 warnings'), r)
        r = run.kc('drc', code=1)
        run.check('a check only reports', 'DRC: 1 errors' in r and 'markers' not in r and before == view(), r)
        run.kc('py', stdin='sch.api.run_erc()\npcb.api.run_drc()')  # as the person's own checks
        theirs = view()
        run.check('their own markers are in their views', len(theirs) == 2 and theirs[0] != before[0] and theirs[1] != before[1])
        run.kc('erc', code=None)
        run.kc('drc', code=1)
        run.check('and stay there', theirs == view())
        shown = run.kc('drc', '--show', code=1)
        run.check('the same as with --show', shown.startswith(r), f'{r}\nbut\n{shown}')
        run.says('their markers stay in their editor, and that is said', shown, 'DRC: 1 errors', "the markers stay in the person's board editor", 'Delete Markers')
        r = run.kc('look') + '\n' + run.kc('look', '--all', '-o', f'{out}/marked.png')
        # not of all layers: a plane inside would hide the front
        run.check('so a picture of the board is a plot, without them', r.count("board, F.Cu F.Mask F.SilkS F.CrtYd Edge.Cuts (a plot, as the markers of the "
                  "rule check are in the person's editor)") == 2 and "the person's view of the board" not in r and len(pictures(r)) == 3, r)
        run.kc('undo')
        run.check('a check that only reports leaves them', 'markers stay' not in (r := run.kc('drc')) and '(a plot, as the markers' in run.kc('look'), r)
        r = run.kc('drc', '--show')
        run.check('a check that finds nothing clears them, so it is their view again', 'markers stay' not in r and
                  "the person's view of the board" in run.kc('look'), r)
        variants(run)
        run.says('selection names the variant', run.kc('selection'), "schematic, showing design variant 'Lite':", "board, showing design variant 'Lite':")
    finally:
        bed.down()
    bed = beds.Bed.up(TWICE, f'test-{os.getpid()}')  # one that KiCad changes on opening it
    run.env, run.project = bed.env(), bed.project
    try:
        run.kc('parts', 'R201')  # waits for it: on a loaded computer it opens the files for longer than `status` waits
        run.says('what KiCad did itself is nobody\'s work', run.kc('status'), 'schematic: saved',
                 "board: unsaved: 1 by KiCad itself on opening the file ('Auto-migrate")
        run.says('nor ours to undo', run.kc('undo', code=1), 'nothing to undo')
        run.kc('parts', 'R201')  # what the rules files are now
        # a KiCad of the same user that this cannot reach, as the person's would be with another TMPDIR
        elsewhere = tempfile.mkdtemp(prefix='kc-other-')
        env, run.env = run.env, dict(run.env, TMPDIR=elsewhere)
        try:
            run.says('locked, and it may be another TMPDIR', run.kc('parts', code=1), 'is locked', 'A KiCad of this user is running here', 'another TMPDIR than this')
            run.says('status says it too', run.kc('status'), 'not open; locked', 'another TMPDIR than this')
        finally:
            run.env = env
            shutil.rmtree(elsewhere)
        # the person closes both editors and asks for them again at once
        run.kc('save', '--asked')
        for n in 1, 2, 3:
            for editor in 'PCB', 'Schematic':
                with contextlib.suppress(SystemExit):  # no window: one quits the other too
                    bed.key('ctrl+q', editor)
                time.sleep(0.3)
            r = run.kc('start', '--window')
            run.says(f'start waits for editors that are closing, {n}', r, 'in the open KiCad')
        # the person changes the rules files on disk
        run.kc('parts', 'R201')
        base = bed.project[:-len('.kicad_pro')]
        with open(base + '.kicad_dru', 'w') as f:
            f.write('(version 2)\n')
        r = run.kc('parts', 'R201')
        run.says('a new rules file is told', r, 'meanwhile, a rules file changed on disk', '.kicad_dru (custom rules)')
        run.check('once', 'meanwhile' not in (r := run.kc('parts', 'R201')), r)
        with open(base + '.kicad_pro') as f:
            project = json.load(f)
        project['meta']['written_by_kicad_on_saving'] = 1  # what KiCad's own autosave of the project changes
        with open(base + '.kicad_pro', 'w') as f:
            json.dump(project, f, indent=2)
        run.check('what KiCad writes into the project by itself is not told', 'meanwhile' not in (r := run.kc('parts', 'R201')), r)
        project['net_settings']['classes'][0]['clearance'] = 0.4
        with open(base + '.kicad_pro', 'w') as f:
            json.dump(project, f, indent=2)
        run.says('a net class is', run.kc('parts', 'R201'), 'meanwhile, a rules file changed on disk', '.kicad_pro (net classes and rule settings)')
        run.check('and nothing of ours is', 'meanwhile' not in (r := run.kc('status') + run.kc('drc', code=None) + run.kc('parts')), r)
        run.kc('py', stdin=OUR_CLASS)
        r = run.kc('save', '--asked') + run.kc('parts', 'R201')
        run.check('nor a net class of ours once it is saved', 'rules file' not in r and 'saved' in r, r)
        # the person agreed: the editors are closed as a click would, the KiCad ended, no lock stays
        run.says("the person's KiCad is not ended without their word", run.kc('stop', code=1), 'kc stop --asked')
        # nor while KiCad has asked them something: the last ctrl+q did, as KiCad has changed this board again on opening it
        if not any('Save Changes?' in str(w) for w in bed.windows()):
            bed.key('ctrl+q', 'PCB')
        r = run.kc('stop', '--asked', '--discard', code=None)
        run.says('nor while it asks them something, and that is named', r, 'ask the person', "the dialog 'Save Changes?' is open", 'before closing?')
        bed.key('Escape', 'Save Changes?')
        r = run.kc('py', stdin=STOP_ASKED)
        run.says('ended, with its editors closed and no lock left', r, 'locks []')
    finally:
        bed.down()
    bed = beds.Bed.up(PROJECT, f'test-{os.getpid()}')
    run.env, run.project = bed.env(), bed.project
    try:
        blocks(run)
        several_agents(bed, run)
        reloaded(run)
        anew_is_quiet(bed, run)
    finally:
        bed.down()
    return run


def places(run):
    return [line for line in run.kc('parts', 'C6', 'R8', 'C9').splitlines() if line.startswith(('C6 ', 'R8 ', 'C9 '))]


def blocks(run):
    """A script is taken back as a whole, or its last blocks one by one."""
    before = places(run)
    run.kc('py', stdin=MOVES)
    after = places(run)
    r = run.kc('undo', '--block')
    now = places(run)
    run.check('the last block alone', 'undone: Move C9 (board)' in r and 'Move R8' not in r and
              [line in before for line in now] == [line.startswith('C9 ') for line in now], r)
    r = run.kc('undo')
    run.check('then the rest of the command, and how many that were', 'undone: Move R8 (board)' in r and 'undone: Move C6 (board)' in r and '(2 edit blocks of one command' in r and before == places(run), r)
    run.kc('redo', '--block')
    run.says('redo goes the other way', run.kc('redo'), 'redone: Move R8 (board)', 'redone: Move C9 (board)', '(2 edit blocks of one command')
    run.check('to where it was', after == places(run))
    run.kc('undo')
    run.check('and back in one', before == places(run))
    t = time.time()
    r = run.kc('py', '--minutes', '0.1', code=1, stdin=STUCK)
    run.says('a script that hangs is ended, whatever it catches', r, 'ended after 0.1 min', "1 edit block done, the last 'Move C6'", 'stdin, line ', '`kc undo` takes back')
    run.check('in time', time.time() - t < 20, time.time() - t)
    r = run.kc('py', '--minutes', '0.05', code=1, stdin='def f():\n    while True: pass\nf()')
    run.says('one that only loops, too', r, 'stdin, line 2: ended after 0.05 min', '0 edit blocks done')
    run.says('and what it did is known', run.kc('undo'), 'undone: Move C6 (board)')
    run.check('nothing else is there', before == places(run))


def several_agents(bed, run):
    """Agents in one window: each hears of the others and of the person, and takes back only its own steps."""
    move = lambda ref, pause=0: f"with pcb.edit('Move {ref}') as e: e.move('{ref}', by=(0, 1))\nimport time\ntime.sleep({pause})\n"
    place, route = (functools.partial(run.kc, '--as', name) for name in ('placing', 'routing'))
    places = lambda: [line for line in run.kc('parts', 'C6', 'R8').splitlines() if line.startswith(('C6 ', 'R8 '))]
    env, before = run.env, places()
    place('status')
    run.check('nobody is told of who only asks for the status', 'agent placing' not in (r := route('status')), r)
    place('py', stdin=move('R8'))
    r = route('py', stdin=move('C6'))
    run.says('one hears what another did', r, "agent placing did 'Move R8': changed Footprint R8")
    run.check('once, and nothing of its own', 'agent' not in (r := route('parts', 'R8')), r)
    run.says('and who works here', route('status'), 'working here: ', 'agent placing: `kc py` just now', 'you: `kc parts` just now')
    run.says('and the other of the one', place('show', 'R8'), "agent routing did 'Move C6': changed Footprint C6")
    turned = threading.Timer(5, lambda: bed.key('r', 'PCB'))
    turned.start()
    r = place('py', stdin="import time\nfor k in range(2):\n    with pcb.edit('Look') as e: print('angle', e._part('R8').angle)\n    time.sleep(10 * (not k))\n")
    run.check('what the person does between two blocks of a script is seen by the second', len(a := re.findall(r'^angle (\S+)$', r, re.M)) == 2 and a[0] != a[1], r)
    bed.key('ctrl+z', 'PCB')
    time.sleep(1)
    bed.key('r', 'PCB')
    time.sleep(1)
    run.says('the person is told of to one', place('status'), "the person did 'Rotate': changed Footprint R8")
    run.says('and to the other', route('status'), "the person did 'Rotate': changed Footprint R8")
    bed.key('ctrl+z', 'PCB')
    time.sleep(1)
    now = places()
    run.says("not another's step, nor one below it", place('undo', code=1), "nothing undone: 'Move R8'", "'Move C6' by agent routing", 'reverse edit')
    run.check('nothing changed by that', now == places())
    bed.key('ctrl+z', 'PCB')
    time.sleep(1)
    run.says("the person took back another's", place('status'), "the person undid 'Move C6', which agent routing had made")
    bed.key('ctrl+y', 'PCB')
    time.sleep(1)
    run.says('its own', route('undo'), 'undone: Move C6 (board)')
    run.says('no more than that', route('undo', code=1), 'nothing to undo', 'by you; there are steps by', 'agent placing')
    run.says('and then the one below', place('undo'), 'undone: Move R8 (board)')
    run.check('all as it was', before == places())
    run.says('a name is one line', run.kc('--as', 'a\nb', 'status', code=1), 'is no name for an agent')

    run.env = dict(env, CLAUDE_CODE_SESSION_ID='c0de1234')
    run.kc('status')
    run.kc('py', stdin=move('R8'))
    run.check('a session of one agent hears nothing of itself', 'did' not in (r := run.kc('status')) and 'working here: ' in r, r)
    slow = threading.Thread(target=lambda: run.kc('py', stdin=move('R8', 6)))  # two agents of the session that were given no names
    slow.start()
    time.sleep(3)
    run.kc('py', stdin=move('C6'))
    slow.join()
    run.says('two at once: the notes do not say it was you', run.kc('status'), "another command of this session did 'Move C6'", "this session: `kc py`")
    run.says('and undo says so', run.kc('undo'), 'undone: Move ', '`kc --as NAME` tells them apart')
    run.env = dict(env, CLAUDE_CODE_SESSION_ID='beef1234')
    run.says('a later session can take it up', run.kc('undo', code=1), "an agent without a name (session c0de)", "`kc --as 'session c0de' undo`")
    while 'undone' in run.kc('--as', 'session c0de', 'undo', code=None):
        pass
    run.env = env
    run.check('all as it was again', before == places())
    run.kc('save', '--asked')


def outside(run, clearance):
    """What a git checkout or a script may do to the files of a project: a clearance of the net class, a new symbol in its library"""
    project, library = run.project, f'{os.path.dirname(run.project)}/pic_programmer.kicad_sym'
    settings = json.loads(text(project))
    settings['net_settings']['classes'][0]['clearance'] = clearance
    symbol = re.search(r'\n(\s*)\(symbol "([^"]+)".*?\n\1\)', text(library), re.S)
    more = text(library)[:symbol.end()] + symbol[0].replace(f'"{symbol[2]}', '"PROBE') + text(library)[symbol.end():]
    for path, content in (project, json.dumps(settings, indent=2) + '\n'), (library, more):
        with open(path, 'w') as f:
            f.write(content)


CLASSES = "print('clearance', [c.clearance for c in pcb.api.get_project().get_net_classes() if c.name == 'Default'])\n"


def reloaded(run):
    """Files changed outside, under a window: KiCad reads them, `kc reload` waits for that and says so."""
    run.kc('py', stdin="with pcb.edit('Move R8') as e: e.move('R8', by=(0, 1))")
    run.says('not while something is unsaved', run.kc('reload', code=1), 'nothing reloaded: unsaved edits in the board', "'Move R8'")
    run.kc('undo')
    run.kc('save', '--asked')
    run.kc('show', 'R8')
    view = lambda: re.findall(r'Visible area: .*?Zoom: [\d.]+', run.kc('status'))
    before = view()
    outside(run, 0.123)
    with open(run.files[1], 'a') as f:
        f.write('\n')
    r = run.kc('reload')
    run.says('files changed outside are read', r, 'the board: read anew from its files', 'the schematic: as on disk', "the project's own symbol libraries read anew: pic_programmer",
             "the project's own footprint libraries read anew: footprints")
    run.check('the view stays', before == (after := view()), f'{before}\n{after}')
    run.says('the net class is as in the file', run.kc('py', stdin=CLASSES), 'clearance [123000]')
    run.says('and the new symbol is there', run.kc('lib', 'pic_programmer:PROBE'), 'pic_programmer:PROBE')
    run.says('nothing changed, nothing read', run.kc('reload'), 'the board: as on disk')


def anew_is_quiet(bed, run):
    """A KiCad that opened a document anew: quiet only if the files are what the last command saw, and nothing was unsaved."""
    base = run.project[:-len('.kicad_pro')]
    sheet = f'{os.path.dirname(run.project)}/pic_sockets.kicad_sch'

    def change(path, what, to):  # by hand or by git
        changed = re.sub(what, to, text(path), count=1)
        with open(path, 'w') as f:
            f.write(changed)

    def width(mm):  # of one track
        change(f'{base}.kicad_pcb', r'(\(segment\s[^\0]*?\(width )[\d.]+', rf'\g<1>{mm}')

    def anew(between=lambda: None):
        told = run.kc('stop', '--asked')
        between()
        return told + run.kc('start', '--window')

    # The bed's own KiCad is a child of this process, which does not ask how it ended: it stays as a zombie
    run.says('a KiCad whose parent does not collect it has ended, too', run.kc('stop', '--asked'), 'KiCad ended')
    run.kc('start', '--window')
    run.kc('parts', 'C6')
    run.kc('save', '--asked')
    r = anew()
    run.says('opened anew with the same files: nothing to read again', r, 'the board was opened anew: it is as you last saw it',
             'the schematic was opened anew: it is as you last saw it')
    run.check('and no warning', 'READ AGAIN' not in r, r)
    r = anew(lambda: width(0.33))
    run.says('a board changed in between is to be read again, the schematic not', r, 'the board was opened again', 'READ AGAIN',
             'the schematic was opened anew: it is as you last saw it')
    width(0.34)  # under the running KiCad: what was seen there is not in the file, unless KiCad reads it, which is told
    # it watches its files: whether `parts` finds the board read again already is a matter of time, and then it is the one to tell
    run.says('so is one changed under the running KiCad', run.kc('parts', 'C6') + anew(), 'the board was opened again', 'READ AGAIN')
    r = anew(lambda: change(sheet, r'(\(property "Value" "[^"]*)', r'\1x'))
    run.says('and a sheet below the root', r, 'the schematic was opened again', 'the board was opened anew: it is as you last saw it')
    run.kc('show', 'C6')
    bed.key('Escape', 'PCB')
    bed.click(955, 606, 'PCB')
    bed.key('r', 'PCB')  # the person turns it, and `stop` is the next command
    time.sleep(1)
    r = run.kc('stop', '--asked', '--discard', code=None)
    run.says('what the person did just before is told', r, "meanwhile, in the board:\n  the person did 'Rotate'")
    r = run.kc('start', '--window')
    run.says('and with that thrown away, the board is not as it was seen', r, 'the board was opened again', 'READ AGAIN')


def scratch(project, out, libraries):
    """A copy of a project for a KiCad without a window, with settings of its own: those of a KiCad that never ran, or with
    `libraries`, the stock ones that the project uses. Returns (its Run, the directory to remove)."""
    directory = tempfile.mkdtemp(prefix='kc-')
    for d in ('tmp', 'data', 'files', 'cfg'):
        os.mkdir(f'{directory}/{d}')
    if libraries:
        beds.settings(f'{directory}/cfg', '.'.join(beds.cli('version').split('.')[:2]), project, False)
    env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
    env.update(TMPDIR=f'{directory}/tmp', KICAD_CONFIG_HOME=f'{directory}/cfg', XDG_DATA_HOME=f'{directory}/data',
               XDG_CACHE_HOME=f'{directory}/cache')  # the log of the calls, for `kc log`, is there
    return Run(env, beds.copy_project(project, f'{directory}/files'), out), directory


def text(path):
    with open(path) as f:
        return f.read()


def pictures(told):
    """The files that `kc look` told, if there is something in them."""
    return [f for f in re.findall(r'^/.*\.png$', told, re.M) if os.path.getsize(f)]


def colours(path, x1, y1, x2, y2):
    """How many colours a PNG has between these pixels"""
    with open(path, 'rb') as f:
        data, at, packed = f.read(), 8, b''
    while at < len(data):
        n, kind = int.from_bytes(data[at:at + 4], 'big'), data[at + 4:at + 8]
        if kind == b'IHDR':
            width, height, _, coloured = int.from_bytes(data[at + 8:at + 12], 'big'), int.from_bytes(data[at + 12:at + 16], 'big'), data[at + 16], data[at + 17]
        packed += data[at + 8:at + 8 + n] if kind == b'IDAT' else b''
        at += n + 12
    raw, size = zlib.decompress(packed), {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[coloured]
    long, above, found = width * size, bytes(width * size), set()
    for y in range(min(y2, height)):
        how, line = raw[y * (long + 1)], bytearray(raw[y * (long + 1) + 1:(y + 1) * (long + 1)])
        for i in range(long) if how else ():
            a, b, c = line[i - size] if i >= size else 0, above[i], above[i - size] if i >= size else 0
            p = a + b - c
            line[i] = line[i] + (0, a, b, (a + b) // 2, min((abs(p - v), k, v) for k, v in enumerate((a, b, c)))[2])[how] & 255
        above = line
        if y >= max(0, y1):
            found |= {bytes(line[x * size:(x + 1) * size]) for x in range(max(0, x1), min(x2, width))}
    return len(found)


def with_text(path, wanted):
    try:
        return wanted in open(path).read().replace('\0', ' ')
    except OSError:  # gone
        return False


def cuts(out):
    """KiCad cuts the fill of this board into other rings in a copy than in the open board: that is no change. A hole that is
    in another place is one, though the area stays"""
    demo = f'{DEMOS}/openair-max/One-Air-Max.kicad_pro'
    run, directory = scratch(demo, out, False)
    try:
        shutil.copy(demo.replace('.kicad_pro', '.kicad_pcb'), run.files[1])  # as it is shipped: converted beforehand, it is cut alike
        run.kc('start', '--convert')
        run.says('filled for this KiCad', run.kc('refill'), 'filled anew')
        run.says('the same copper in other rings is up to date', run.kc('refill'), 'all zones are up to date')
        run.kc('save')
        run.kc('stop')
        board = text(run.files[1])  # the vias 0.1 mm to the side, and no fill
        with open(run.files[1], 'w') as f:
            f.write(re.sub(r'(\(via\s+\(at )([\d.]+)', lambda m: f'{m[1]}{float(m[2]) + 0.1:.4f}', board))
        run.kc('start')
        run.says('holes that are elsewhere are not', run.kc('refill'), 'filled anew')
    finally:
        run.kc('stop', '--discard', code=None)
        shutil.rmtree(directory)
    return run


def lock_rules(out):
    """Lock files: what a KiCad that was killed leaves is taken away by `start` if it is certain that no KiCad can own it, else it is refused with
    the reason. The package is called itself, with the processes of this user limited to what this test started (others run here)."""
    run, directory = scratch(PROJECT, out, False)
    python, scripts = f'{beds.REPO}/skills/kicad/.venv/bin/python', f'{beds.REPO}/skills/kicad/scripts'
    sleeper = subprocess.Popen(['sleep', '600'])  # started before the lock: a KiCad that cannot be asked, as far as the rule knows
    time.sleep(1.2)

    def package(code, patch='[]', ns=False):
        prelude = f"import os, json\nfrom kicad_agent import session as S\nS.kicads_of_this_user = lambda: {patch}\n{'' if ns else 'S.hidden = lambda: None'}\nproject = {run.project[:-len('.kicad_pro')]!r}\n"
        command = ['unshare', '-Upf', f'--map-user={os.getuid()}', f'--map-group={os.getgid()}', '--mount-proc'] if ns else []
        r = subprocess.run([*command, python, '-c', prelude + code], env=dict(run.env, PYTHONPATH=f'{beds.PREFIX}/python:{scripts}'), capture_output=True, text=True)
        return r.stdout + r.stderr

    clear = "try:\n    print(S.clear_locks(project))\nexcept S.Problem as e:\n    print('REFUSED', e)\nprint('locks', len(S.locks(project)))\n"
    try:
        run.says('starts', run.kc('start'), 'without a window')
        pid = next(int(d) for d in os.listdir('/proc') if d.isdigit() and with_text(f'/proc/{d}/cmdline', f'api-server --socket {directory}/tmp'))
        lock = f'{os.path.dirname(run.project)}/' + next(f for f in os.listdir(os.path.dirname(run.project)) if f.endswith('.lck'))
        r = package(clear, patch=f'[{pid}]')
        run.says('a running KiCad that has the project is not its lock to take', r, 'REFUSED', 'a running KiCad holds ~', 'locks 1')
        os.kill(pid, 9)
        end = time.time() + 10
        while os.path.exists(f'/proc/{pid}') and time.time() < end:
            time.sleep(0.1)
        run.check('a killed KiCad leaves its lock', os.path.exists(lock))
        owner = json.load(open(lock))
        written = dict(owner)
        del owner['token']  # as KiCad 10 writes them, which holds no system lock
        with open(lock, 'w') as f:
            json.dump(owner, f)
        r = package(clear, patch=f'[{sleeper.pid}]')
        run.says('one that may be running and cannot be asked: refused, with its number', r, 'REFUSED', f'process {sleeper.pid} (sleep)', 'does not answer', 'locks 1')
        with open(lock, 'w') as f:
            json.dump(dict(owner, hostname='elsewhere'), f)
        run.says('another host: refused', package(clear), 'REFUSED', f"is of {owner['username']}@elsewhere", 'locks 1')
        with open(lock, 'w') as f:
            json.dump(owner, f)
        run.says('a network drive: refused', package("S.filesystem = lambda path: 'nfs4'\n" + clear), 'REFUSED', 'nfs4 file system', 'locks 1')
        if shutil.which('unshare') and subprocess.run(['unshare', '-Upf', '--mount-proc', 'true'], capture_output=True).returncode == 0:
            run.says('a PID namespace of its own: refused', package(clear, ns=True), 'REFUSED', 'container or sandbox', 'locks 1')
        else:
            run.check('a PID namespace of its own: refused (no unshare here: not tried)', True)
        run.says('all certain: removed, and said so', package(clear), 'removed ~', 'left by a KiCad that is gone', 'locks 0')
        with open(lock, 'w') as f:
            json.dump(written, f)
        run.says("one of a KiCad that holds a system lock while it lives: free, so removed, whatever runs", package(clear, patch=f'[{sleeper.pid}]'),
                 'removed ~', 'locks 0')
        run.says('and `start` goes on', run.kc('start'), 'without a window')
    finally:
        sleeper.kill()
        run.kc('stop', '--discard', code=None)
        shutil.rmtree(directory)
    return run


def at_a_dialog(out):
    """A KiCad that stands at a question while it starts, and what `kc` says and does meanwhile, there and for another project. And that it is ended as
    the person would close it: what was thrown away is not asked for at the next start."""
    def with_history(project, into, keep):
        """Its newest snapshot has a text on the board that the file lacks"""
        copied = copy(project, into, keep)
        d, here = f'{os.path.dirname(copied)}/.history', os.path.dirname(copied)
        os.mkdir(d)
        for f in os.listdir(here):
            if f.endswith(('.kicad_pro', '.kicad_sch', '.kicad_pcb')):
                shutil.copy(f'{here}/{f}', d)
        board = f"{d}/{os.path.basename(copied).removesuffix('pro')}pcb"
        content = text(board).rstrip()
        with open(board, 'w') as f:
            f.write(content[:-1] + '\t(gr_text "LOST-ONE"\n\t\t(at 20 20 0)\n\t\t(layer "F.SilkS")\n\t)\n)\n')
        for command in ['init', '-q'], ['add', '-A'], ['commit', '-q', '-m', 'Autosave']:
            subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@localhost', '-c', 'commit.gpgsign=false', *command], check=True)
        return copied

    copy, title = beds.copy_project, 'Recover Unsaved Changes'
    beds.copy_project = with_history
    try:
        bed = beds.Bed.up(PROJECT, 'dialog', bare=True)
    finally:
        beds.copy_project = copy
    run = Run(bed.env(), bed.project, out)
    other = Run(bed.env(), copy(PROJECT, f'{bed.dir}/data'), out)
    board = os.path.basename(run.files[1])
    shown = lambda: any(title in w[0] for w in bed.windows())
    servers = lambda: [p for p in beds.inside(bed.dir) if with_text(f'/proc/{p}/cmdline', 'api-server')]

    def quickly(what, seconds, r, *arguments, code=0):
        t = time.time()
        told = r.kc(*arguments, code=code)
        r.check(f'{what}: within {seconds} s', time.time() - t < seconds, f'{time.time() - t:.1f} s')
        return told

    def kill(pids, sig=signal.SIGKILL):
        for p in pids:
            os.kill(p, sig)
        time.sleep(0.5)

    try:
        bed.wait(shown, 'the question')
        for command in ['status'], ['start', '--window'], ['parts', 'C6']:
            r = quickly(f'kc {command[0]} beside a question', 6, run, *command, code=int(command != ['status']))
            run.says('it names the question, the file, and which is older', r, title, f'- {board}: 4 lines more and 0 less than the file, which is older', run.project[:-len('.kicad_pro')])
        r = quickly('another project starts beside it', 15, other, 'start')
        run.says('and is open', r, 'without a window')
        kill(servers())
        r = quickly('so it does after its KiCad was killed, which leaves its socket', 15, other, 'start')
        run.says('and is open', r, 'without a window')
        run.check('in one KiCad', len(servers()) == 1, servers())
        kill(servers())
        both = [subprocess.Popen([beds.SKILL, 'start', '-p', other.project], env=other.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(2)]
        told = [p.communicate()[0] for p in both]
        run.check('two starts at once: one KiCad, open for both', len(servers()) == 1 and all('without a window' in t for t in told), (servers(), told))
        other.kc('stop')
        window = [p for p in beds.inside(bed.dir) if with_text(f'/proc/{p}/cmdline', f'{beds.PREFIX}/bin/kicad ')]
        kill(window, signal.SIGSTOP)
        quickly('another project starts beside a KiCad that does nothing at all', 20, other, 'start')
        run.says('which is told', quickly('kc status', 8, other, 'status'), f'(process {window[0]}) does not say what it has open: no answer within')
        kill(window, signal.SIGCONT)
        other.kc('stop')
        x, y, w, h = next(at for name, *at in bed.windows() if title in name)
        bed.click(x + w // 4, y + h - 18)  # Discard, the left one of two
        bed.wait(lambda: not shown(), 'the answer')
        run.says('once it is answered, `start` goes on', run.kc('start', '--window'), 'in the open KiCad')
        run.check('without what was discarded', 'LOST-ONE' not in run.kc('py', '-', stdin='print(pcb.api.get_as_string())'))

        history = lambda *a: subprocess.run(['git', '-C', f'{os.path.dirname(run.project)}/.history', *a], capture_output=True, text=True).stdout
        for tag in history('tag').split():  # as in the first session of a project
            history('tag', '-d', tag)
        before = text(run.files[1])
        run.kc('py', '-', stdin="with pcb.edit('a note') as e: e.note('THROWN-AWAY', (20, 20))")
        bed.wait(lambda: 'THROWN-AWAY' in history('show', f'HEAD:{board}'), 'the snapshot')
        run.says('ended as by a click', run.kc('stop', '--asked', '--discard'), 'KiCad ended')
        run.check('no lock left', not [f for f in os.listdir(os.path.dirname(run.project)) if f.endswith('.lck')])
        run.check('the file as it was, and the history says that it is saved', text(run.files[1]) == before and 'THROWN-AWAY' not in history('show', f'HEAD:{board}')
                  and 'Last_Save' in history('tag', '--points-at', 'HEAD'), history('log', '-3', '--format=%s%d'))
        run.says('so nothing is asked', run.kc('start', '--window'), 'in the open KiCad')
    except BaseException:
        bed.shot(f'{out}/gave-up.png')
        raise
    finally:
        bed.down()
    return run


MODELS = '''
with pcb.edit('Models') as e:
    a, b = (pcb.part(r).item for r in ('C1', 'C2'))
    a.definition.items = [i for i in a.definition.items if i not in a.definition.models]
    b.definition.models[0].filename = '${KIPRJMOD}/gone.step'
    e.update(a), e.update(b)
'''
VIA_ERRORS = '''
from kipy.proto.common.types.base_types_pb2 import RuleSeverity
print('errors', sum(m.severity == RuleSeverity.RS_ERROR and not m.excluded for m in pcb.drc()[0]))
'''
VIA_GROUND = '''
with pcb.edit('Ground C503') as e:
    v = e.via(near='C503.2')
    e.track('C503.2', v)
at = pcb.pad('C503.2').at
print(sum(abs(t.start.x / 1e6 - at[0]) + abs(t.start.y / 1e6 - at[1]) < 0.01 for t in pcb.api.get_tracks()), 'track from C503.2')
'''
VIA_TOO_NEAR = '''
with pcb.edit('In the way') as e:
    e.via((110, 50), net='/CC2')
    e.track((88, 40), (92, 44), net='/CC1', layer='In2.Cu')
    e.delete(e.via((109, 50), net='/CC2'))
'''
VIA_ONTO = '''
with pcb.edit('Over C503') as e: e.track(pcb.pad('C503.2').at, (84.61, 75.3), net='/CC1', layer='B.Cu')
'''
VIA_AWAY = '''
with pcb.edit('C503 away, and a track where it was') as e:
    here = pcb.pad('C503.2').at
    e.move('C503', by=(0, 60), stubs=True)
    e.track(here, (84.61, 75.3), net='/CC1', layer='B.Cu')
'''
VIA_NO_ROOM = '''
with pcb.edit('No room') as e: e.via(near=(20, 20), net='GND', within=1)
'''
VIA_NEITHER = '''
made = lambda: (len(pcb.api.get_vias()), len(pcb.api.get_tracks()))
before = made()
for what in (dict(near='H101.1'), dict(near='C503.2', net='/CC1'), dict(near='J601.MP'), dict(at=(100, 60), net='')):
    try:
        with pcb.edit('Neither') as e: e.via(**what)
    except Exception as x:
        print(x)
print('nothing set', made() == before)
'''
VIA_PASTE = '''
with pcb.edit('Beside the pad') as e: e.via(near='C101.2', diameter=0.4, drill=0.3)
with pcb.edit('Too near') as e: e.via((83.06, 54.35), net='GND', diameter=0.5, drill=0.3)
with pcb.edit('In the pad') as e: e.via('C101.2', diameter=0.5, drill=0.3)
'''
# A part flipped and then moved, routed in the same block: as in blocks of their own, and no block that was refused leaves a part turned for the next
FLIPPED = '''
import contextlib, io
mm = lambda p: (round(p.x / 1e6, 3), round(p.y / 1e6, 3))
def stands(ref):
    p = pcb.part(ref)
    return p.side, p.at, p.angle % 360, [(str(q), tuple(round(x, 3) for x in q.at), sorted(q.layers)) for q in p.pads]
copper = lambda: {(t.net.name, t.layer, mm(t.start), mm(t.end)) for t in pcb.api.get_tracks()} | {(v.net.name, mm(v.position)) for v in pcb.api.get_vias()}
def tried(ref, *does):
    out, was, start = [], copper(), stands(ref)
    for blocks in ([does], [[d] for d in does]):
        had = {i.id.value for i in (*pcb.api.get_tracks(), *pcb.api.get_vias())}
        with contextlib.redirect_stdout(io.StringIO()):
            for block in blocks:
                with pcb.edit('x') as e:
                    for d in block: d(e)
            out.append((stands(ref), copper() - was))
            with pcb.edit('away') as e:
                for i in (*pcb.api.get_tracks(), *pcb.api.get_vias()):
                    if i.id.value not in had: e.delete(i)
            if pcb.part(ref).side != start[0]:
                with pcb.edit('back') as e: e.flip(ref)
            with pcb.edit('back') as e: e.move(ref, to=start[1], angle=start[2])
        assert stands(ref) == start
    return out[0] == out[1] or out
for ref in ('C101', 'D401'):
    flip, pin = lambda e: e.flip(ref), f'{ref}.2'
    for name, does in {'there': lambda e: e.move(ref, to=(110, 47), angle=30), 'a pad there': lambda e: e.move(ref, to=(110, 47), angle=90, pad='2'), 'near': lambda e: e.move(ref, near=(110, 47), angle=0)}.items():
        print('flipped', ref, name, tried(ref, flip, does, lambda e: e.track(pin, (112, 50)), lambda e: e.via(near=pin)))
    print('flipped', ref, 'last', tried(ref, lambda e: e.move(ref, to=(110, 47), angle=30), flip, lambda e: e.track(pin, (112, 50))))
at = pcb.part('C101').at
for e, x in pcb.first('Turned once', pcb.part('C503').at, (110, 47)): e.flip('C101'), e.move('C101', to=x, angle=0)
print('the first clean one', pcb.part('C101').side, pcb.part('C101').at)
with pcb.edit('Only flipped') as e: e.flip('R103')
'''
BENT = '''
import contextlib
for pad in ('J802.20', 'D403.7'):
    with contextlib.suppress(Exception) if pad == 'J802.20' else contextlib.nullcontext():
        with pcb.edit('Out of a row') as e: e.via(near=pad)
'''
VIA_ON_OWN = '''
with pcb.edit('On its own track') as e: e.via(near=(112.75, 67.55), net='/CC2')
'''
VIA_KEPT_OUT = '''
with pcb.edit('Under the antenna') as e: e.zone(None, ['F.Cu', 'B.Cu'], [(83, 70), (92, 70), (92, 78), (83, 78)], keepout='tracks vias', name='antenna')
'''
VIA_PARTS_OUT = '''
with pcb.edit('No parts here') as e: e.zone(None, 'B.Cu', [(83, 74), (86, 74), (86, 77), (83, 77)], keepout='pads footprints')
'''
VIA_PUSHED = '''
with pcb.edit('C503 onto tracks') as e: e.move('C503', by=(0, 1.2))
'''
VIA_PUSHED_ITSELF = '''
from kicad_agent.board import vec
part = pcb.part('C503')
x, y = part.at
with pcb.edit('Back') as e: e.move(part, by=(0, -1.2))
part = pcb.part('C503')
part.item.position = vec((x, y))
with pcb.edit('And there again') as e: e.update(part.item)
'''
BY_THE_SCRIPT = '''
of = lambda net: [t for t in pcb.api.get_tracks() if t.net.name == net]
mine = lambda: sorted((t for t in of('/CC1') if t.start.y >= 95e6 and t.start.x >= 85e6), key=lambda t: t.start.y)
nets = [n for n, k in __import__('collections').Counter(t.net.name for t in pcb.api.get_tracks()).most_common(12)]
with pcb.edit('Laid') as e:
    for y in range(3): e.track((85, 95 + y), (95, 95 + y), net='/CC1', width=0.2)
with pcb.edit('Changed') as e:
    a, b, c = mine()
    a.width, b.width = 300000, 300000
    c.start = c.end + (c.start - c.end) * 0.5
    for t in (a, b, c): e.update(t)
with pcb.edit('Changed and put back, which is no change') as e: e.update(mine()[0])
with pcb.edit('Over it') as e: e.track((85, 95), (95, 95), net='/CC1', width=0.5)
with pcb.edit('Deleted') as e:
    for t in mine()[:3]: e.delete(t)
with pcb.edit('One') as e: e.remove(mine()[0])
with pcb.edit('Many nets') as e: e.remove([t for n in nets for t in of(n)])
'''
ROOM_FOR = '''
import math
pin = next(q for q in pcb.part('U1').pads if q.net in [x.net for x in pcb.part('C503').pads])
found = pcb.room_for('C503', near=str(pin), side='both')
print(*found, sep='\\n')
print('apart', all(math.dist(a[:2], b[:2]) > 0.4 for a in found for b in found if a is not b), 'sorted', found == sorted(found, key=lambda p: (bool(p.spot.shut), p.spot.gap)))
p = next(p for p in found if p.spot.flip)
with pcb.edit('There') as e:
    e.move('C503', to=p, angle=p.angle)
    e.flip('C503')
part = pcb.part('C503')
print('as said', part.side == p.side, min(abs(math.dist(q.at, pin.at) - p.spot.gap) for q in part.pads if q.net == pin.net) < 0.001)
with pcb.edit('Near') as e:
    e.move('C101', near=(95, 80), pad='1')
    e.move(pcb.part('C102'), near=(95, 80), pad='1', angle=90)
    e.move('C101', near=(95, 80), pad='1')
print('near', [round(math.dist(pcb.pad(f'{c}.1').at, (95, 80)), 1) for c in ('C101', 'C102')])
pcb.room_for('U1', near='C101.1', within=0.2)
'''
CLEAN = '''
def standing(): return pcb.part('C503').at, len(pcb.api.get_tracks()), len(pcb.api.get_vias())
was = standing()
def refused(what, does, **more):
    try:
        with pcb.edit(what, clean=True, **more) as e: does(e)
    except Problem as p: print(f'{what}: {p}')
    print(what, 'left all as it was', standing() == was)
x, y = was[0]
over = pcb.pad('J502.2').at
refused('Onto tracks', lambda e: e.move('C503', by=(-3, 0)))
refused('Alone in a zone', lambda e: e.via((112.6, 45.3), net='/CC1'))
refused('Half allowed', lambda e: e.move('C503', by=(-3, 0)), allow=['+3V3_PI', 'U1', 'R1*'])
for e, at in pcb.first('One of three', (x - 3, y), (x, y + 0.1), (x, y + 0.2)):
    e.move('C503', to=at)
print('the second', pcb.part('C503').at == (x, round(y + 0.1, 6)))
with pcb.edit('Onto tracks, as is meant', clean=True, allow=['+3V3_PI', 'GND', 'U1', 'R107']) as e:
    e.move('C503', by=(-3, 0))
there = pcb.part('C503').at
print('there', there == (x - 3, round(y + 0.1, 6)))
try:
    with pcb.edit('Stays where it is', clean=True) as e: e.move('C503', to=there)
except Problem as p: print(p)
for e, at in pcb.first('Left', (x, y)):
    e.move('C503', to=at)
    break
print('still there', pcb.part('C503').at == there)
with pcb.edit('Back') as e: e.move('C503', to=(x, y))
print('as before', standing() == was)
'''
CLEAN_NONE = '''
with pcb.edit('A first block') as e: e.note('x', (120, 60))
for e, at in pcb.first('Nowhere', (81.71, 74.47), (82.2, 74.47)):
    e.move('C503', to=at)
print('never reached')
'''
# What `first` says of each place is what a block of its own says, though the board is read once; pads are asked once for a group of them
ONCE = '''
import collections, contextlib, io
from kipy.board import Board
from kicad_agent import board
said, asked, judge = [], collections.Counter(), board.BoardEdit._refuse
def judged(self):
    self.against.append(board.Reason('never', set(), 'never'))  # none is to be done
    try: judge(self)
    finally: said.append(([r.text for r in self.against], [str(c) for c in self.changes if 'option ' not in str(c) and '  not ' not in str(c)]))
def counted(command, answer, ask=pcb.fills.ask):
    asked.update([type(command).__name__, *getattr(command, 'types', ())])
    return ask(command, answer)
pcb.fills.ask = counted
def connected(self, *a, does=Board.get_connected_items):  # on a copy in another KiCad
    asked['connected'] += 1
    return does(self, *a)
Board.get_connected_items = connected
board.BoardEdit._refuse = judged
at = {r: pcb.part(r).at for r in ('C503', 'C101', 'C102')}
def does(e, option):
    kind, ref, dx, dy = option
    if kind == 'via': e.track(f'{ref}.1', e.via((at[ref][0] + dx, at[ref][1] + dy), net=e._pad(f'{ref}.1').net))
    elif kind == 'remove': e.remove(ref, stubs=True)
    elif kind == 'keepout': e.zone(None, 'F.Cu', [(100, 60), (104, 60), (104, 64), (100, 64)], keepout='tracks footprints')
    else:
        e.move(ref, by=(dx, dy), stubs=kind == 'stubs')
        if kind == 'flip': e.flip(ref)
options = [('move', 'C503', -3, 0), ('move', 'C503', 0.1 , 0.4), ('via', 'C101', 1, 1), ('via', 'C101', -1, 0.5), ('move', 'C102', 2, 0), ('stubs', 'C102', 1, 1), ('stubs', 'C102', 0, 1), ('flip', 'C503', 0, 1),
           ('remove', 'C101', 0, 0), ('move', 'C101', 0.5, 0), ('keepout', '', 0, 0), ('move', 'C503', -3, 0), ('via', 'C503', 1, 0)]
with contextlib.redirect_stdout(io.StringIO()):
    with contextlib.suppress(Problem):
        for e, option in pcb.first('Together', *options): does(e, option)
    together, reads = said[:], dict(asked)
    said.clear()
    for option in options:
        pcb._before = None
        with contextlib.suppress(Problem), pcb.edit('Alone', clean=True) as e: does(e, option)
    alone, pcb._before = said[:], None
    said.clear(), asked.clear()
    for option in options:
        with contextlib.suppress(Problem), pcb.edit('In a row', clean=True) as e: does(e, option)
for option, a, b, c in zip(options, together, alone, said):
    if not a == b == c: print('OTHERWISE', option, a, b, c)
from kipy.proto.common.types.enums_pb2 import KiCadObjectType as K
kinds = K.KOT_PCB_TRACE, K.KOT_PCB_VIA, K.KOT_PCB_FOOTPRINT
print('the same', len(together) == len(options) and together == alone == said, 'reasons', sum(len(r) for r, _ in said), 'reads', all(0 < x.get(k, 0) < len(options) / 2 for x in (reads, asked) for k in kinds), reads, dict(asked))
asked.clear()
with pcb.edit('Loose') as e: e.remove_loose(dry=True)
pads = sum(bool(q.net) for p in pcb.parts() for q in p.pads)
print('groups', 0 < asked['connected'] < pads / 10, asked['connected'], 'of', pads)
'''
# Blocks in a row: what others do in between is seen, what a block did itself too, and no block is held once it is over
IN_A_ROW = '''
import contextlib, gc, io
from kicad_agent import board
at = pcb.part('C503').at
def says(kept=True):
    if not kept: pcb._before = None
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            with pcb.edit('Asked', clean=True) as e:
                e.move('C503', by=(0, 1.2))
                e.via((30, 20), net='GND')
                e.against.append(board.Reason('never', set(), 'never'))
        except Problem as p: return str(p), [str(c) for c in e.changes]
def behind(name, does):
    before = says()
    does()
    now = says()
    print(name, 'seen', now != before, 'as anew', now == says(False), *([before, now, says(False)] if now == before or now != says(False) else []))
api, net = pcb.api, pcb.net('/CC1')
def laid():
    t = board.Track()
    t.start, t.end, t.layer, t.width, t.net = board.vec((29, 20)), board.vec((31, 20)), pcb.layer('F.Cu'), 200000, next(n for n in api.get_nets() if n.name == net)
    global mine
    mine, = api.create_items([t])
def moved(ref, dx):
    f = pcb.part(ref).item
    f.position = board.vec((f.position.x / 1e6 + dx, f.position.y / 1e6))
    api.update_items([f])
behind('a track laid', laid)
def aside(): mine.start, mine.end = board.vec((29, 20.35)), board.vec((31, 20.35)); api.update_items([mine])
behind('a track moved', aside)
behind('a track gone', lambda: api.remove_items([mine]))
behind('the part itself', lambda: moved('C503', 0.7))
behind('a class', lambda: pcb.net_class('Default', via=0.3))
behind('a limit', lambda: pcb.limits(via=0.2))
def same():
    kept = pcb._before.read.after(pcb._before)
    of = lambda items: {i.id.value: i.proto.SerializeToString(deterministic=True) for i in items}
    return kept, all(of(a) == of(b) for a, b in ((kept.tracks, api.get_tracks()), (kept.vias, api.get_vias()), (kept.get_footprints(), api.get_footprints())))
with contextlib.redirect_stdout(io.StringIO()):
    for k in range(12):
        with pcb.edit(f'Block {k}') as e:
            e.move('C503', by=(0.1, 0), stubs=k == 5)
            v = e.via((30 + k, 20), net='GND', diameter=1)
            if k % 3 == 0: e.track(v, (30 + k, 22), net='GND')
        assert same()[1], k
print('as KiCad has it', same()[1], 'and judged so', says() == says(False))
del e, v
gc.collect()
print('held', sum(isinstance(o, board.BoardEdit) for o in gc.get_objects()), sum(isinstance(o, board.Reading) for o in gc.get_objects()))
'''
RING = '''
pcb.net_class('Default', via=0.45, drill=0.3), pcb.limits(via=0.4, drill=0.2)
c = pcb.api.get_netclass_for_nets(next(n for n in pcb.api.get_nets() if n.name == 'GND'))['GND']
pcb.net_class((c.constituents or [c.name])[0], via=0.45, drill=0.3)
rules = pcb.api.get_design_rules().rules
rules.proto.constraints.min_via_annular_width.value_nm = 100000
pcb.api.set_design_rules(rules)
pcb.refill()
def tried(what, does, **more):
    n = len(pcb.api.get_vias())
    try:
        with pcb.edit(what, **more) as e: does(e)
    except Problem as x: print(what, 'refused:', x)
    print(what, 'made', len(pcb.api.get_vias()) - n > 0)
x, y = pcb.part('C503').at
box = (x - 15, y - 15, x + 15, y + 15)
tried('stitch', lambda e: e.stitch('GND', box, pitch=1))
tried('its own size', lambda e: e.stitch('GND', box, pitch=1, diameter=0.5, drill=0.35))
tried('returns', lambda e: e.return_vias('HDMI_PI.D?_?', 'PCIE_PI.?X_?', within=2))
tried('one', lambda e: e.via(near='C503.2'))
tried('clean', lambda e: e.via(near='C503.2'), clean=True)
tried('meant', lambda e: e.via(near='C503.2'), clean=True, allow='size')
tried('returns that hold', lambda e: e.return_vias('HDMI_PI.D?_?', 'PCIE_PI.?X_?', within=2, diameter=0.5, drill=0.3))
tried('stitch that holds', lambda e: e.stitch('GND', box, pitch=1, drill=0.25))
'''
VIA_NARROWER = '''
x1, y1, x2, y2 = pcb.outline()
with pcb.edit('A narrower board') as e: e.outline((x1, y1), (x2 - 1.5, y2), replace=True)
'''
VIA_RETURNS = '''
with pcb.edit('Return vias') as e: e.return_vias('HDMI_PI.D?_?', 'PCIE_PI.CLK_?', 'PCIE_PI.?X_?', 'USB_C.D_?')
'''


def six_layers(out):
    """A dense demo: what new tracks and vias come too near to, and places for vias."""
    run, directory = scratch(VIA_BOARD, out, False)
    try:
        run.kc('start')
        r = run.kc('drc', code=1)
        run.says('what the person has accepted is counted, not listed', r, ' warnings; 4 more accepted by the person (--accepted lists them)')
        run.check('  neither as open nor by kind', 'J1, J601' not in r and 'dangling_via' not in r, r)
        run.says('but one that lies elsewhere now is open, as in KiCad, and told for what it is', r, "Courtyards overlap: J1, H102 at ", "(the person accepted this at 80.60,24.95, 'Intentional Overlap'; here KiCad takes it for a new one)")
        run.says('and all of it on request', run.kc('drc', '--accepted', code=1), 'accepted by the person:\n  dangling_via: ', '\n  overlapping_footprints: Courtyards overlap: J1, J601 at 100.22,45.95')
        r = run.kc('py', stdin=FLIPPED)
        run.check('a part flipped, moved and routed in one block comes out as in several', r.count('\nflipped ') + r.startswith('flipped ') == 8 and all(l.endswith(' True') for l in r.splitlines() if l.startswith('flipped ')), r)
        run.says('a place that was refused leaves it unturned for the next', r, 'the first clean one back (110.0, 47.0)')
        run.says('tracks that a flip leaves behind are told', r, 'R103 flipped: ', ' track ends that were on its pads are not any more', 'left hanging by R103')
        run.kc('stop', '--discard')
        run.kc('start')
        errors = run.kc('py', stdin=VIA_ERRORS)
        r = run.kc('py', stdin=CLEAN)
        run.says('an edit that is to be clean and is not: nothing is done, each reason is named', r, "Onto tracks: NOTHING DONE for 'Onto tracks', ", 'C503 overlaps ', 'too near to C503 where it is now: track +3V3_PI B.Cu at ',
                 'Onto tracks left all as it was True', ' joins no pad of /CC1: it would get the net of the zone it lies in, ', 'Alone in a zone left all as it was True')
        run.says('what is allowed is no reason, all else is', r, "Half allowed: NOTHING DONE for 'Half allowed', 1 reason:\n  too near to C503 where it is now: via GND at ", 'Half allowed left all as it was True')
        run.says('the first clean one of several places', r, 'option 2 of 3: ', 'the second True')
        run.says('a part that is put where it stands is judged, too', r, 'there True', "NOTHING DONE for 'Stays where it is', ")
        run.says('a loop that was left does nothing and says so', r, 'the loop was left at option 1 of 1: NOTHING DONE', 'still there True', 'as before True')
        r = run.kc('py', stdin=ONCE)
        run.says('many places are judged as each by itself, the board read once; so are blocks in a row', r, 'the same True', 'reads True')
        run.says('what seems loose is tried with one request for each group of pads', r, 'groups True')
        r = run.kc('py', stdin=VIA_GROUND)
        run.says('a via beside a pad, where a track fits too', r, '+ via GND at 85.23,73.93 (the net of C503.2), 0.62 mm from C503.2; on the zone of', '+ track GND B.Cu', ', in place of the one laid before', '\n1 track from C503.2')
        run.check('and nothing to warn of', '!' not in r, r)
        r = run.kc('py', stdin=VIA_RETURNS)
        run.says('return vias where there is room', r, ' 4 had a via within 1 mm, + ', 'no room at ', '/CM5/HDMI_PI.D0_N at 94.15,62.85 (GND: the nearest place is ')
        run.check('none of them too near to anything', '! via' not in r, r)
        run.says('KiCad finds no new error', run.kc('py', stdin=VIA_ERRORS), errors)
        there = 4 + int(re.search(r'\+ (\d+) vias GND', r)[1])
        run.says('a second time there is nothing to do', run.kc('py', stdin=VIA_RETURNS), f'{there} had a via within 1 mm\n')
        r = run.kc('py', stdin=VIA_TOO_NEAR)
        run.says('what a via and a track come too near to is told', r, '! via /CC2 at 110,50: touches via GND; 0.05 mm from via /CM5/DPHY0_P.D3_N (0.2 asked); room at ',
                 "! track /CC1 In2.Cu 88,40 - 92,44: crosses the board's edge at ")
        run.says('and that one took the net of what it lies on', r, '! via /CC2 at 110,50 is of GND now')
        run.says('which KiCad says of', run.kc('drc', code=None), 'edge_clearance')
        run.says('a track over a part', run.kc('py', stdin=VIA_ONTO), 'touches pad C503.2 (GND)')
        r = run.kc('py', stdin=VIA_AWAY)
        run.check('a part that goes in the same block is in no one\'s way', 'touches pad' not in r and '+ track /CC1' in r, r)
        run.says('no room: nothing is done', run.kc('py', code=1, stdin=VIA_NO_ROOM), 'no room for a via GND of ')
        run.says('a via and its track, or neither; none without a net', run.kc('py', stdin=VIA_NEITHER), 'no via: H101.1 has copper on 6 layers, not one side',
                 'no via: C503.2 is of GND, the via of /CC1', 'no net for the via (the net of J601.MP)', 'no net for the via: KiCad would give it', 'nothing set True')
        run.kc('stop', '--discard')
        run.kc('start')
        r = run.kc('py', stdin=IN_A_ROW)
        run.says('between two blocks of a script everything that another does is seen', r, *(f'{x} seen True as anew True' for x in (
            'a track laid', 'a track moved', 'a track gone', 'the part itself', 'a class', 'a limit')))
        run.says('and what the blocks did themselves', r, 'as KiCad has it True and judged so True')
        run.says('none is held but the last', r, '\nheld 1 1')
        run.kc('stop', '--discard')
        run.kc('start')
        r = run.kc('py', stdin=RING)
        holds = 'the size of the net class ', "break the board's limits", '0.075 mm of ring (0.1 at least)', 'diameter=0.5, drill=0.3 or diameter=0.45, drill=0.25; for all of the class pcb.net_class('
        run.check('vias of a size that the limits allow nowhere are not made, whoever asks for them', all(all(h in x for h in holds) for w in ('stitch', 'returns', 'one') for x in [r.partition(f'{w} refused: ')[2].partition('\n')[0]])
                  and all(f'{w} made False' in r for w in ('stitch', 'its own size', 'returns', 'one', 'clean')), r)
        run.says('but if it is meant, or with one that holds', r, 'meant made True', 'returns that hold made True', 'stitch that holds made True')
        run.kc('stop', '--discard')
        run.kc('start')
        r = run.kc('py', stdin=VIA_PASTE)
        run.says('the hole of a via keeps from the paste of its own pad too', r, '+ via GND at 82.96,54.35 (the net of C101.2), 0.59 mm from C101.2')
        run.says('and one told by hand is warned of', r, "! via GND at 83.06,54.35: ", 'its hole 0.055 mm from pad C101.2 (GND): solder paste runs into it (0.1 at least)')
        run.check('but not one in the pad', r.count('solder paste') == 1, r)
        r = run.kc('py', code=1, stdin=BENT)
        run.says('where nothing straight fits beside a pad, a track with one bend does', r, 'mm from J802.20, by one bend: nothing straight fits', '+ track /CM5/SCL0 F.Cu 0.15: 126.15,50.875 - 125.525,50.875 - ')
        run.check('and is in nobody\'s way', '!' not in r, r)
        run.says('if that does not either, it says so', r, 'within 5 mm of D403.7, or none that a track from there reaches, straight or with one bend')
        run.says('its own track is no obstacle', run.kc('py', stdin=VIA_ON_OWN), '+ via /CC2 at 112.75,67.55, 0.00 mm')
        run.says('a new keep-out names what lies in it', run.kc('py', stdin=VIA_KEPT_OUT), "! in a keep-out 'antenna': ", 'track /IO/SCL F.Cu at ', 'track /IO/SCL B.Cu at ', 'via GND at ')
        run.says('pads and parts too, those of one part together', run.kc('py', stdin=VIA_PARTS_OUT), '! in a keep-out: ', ' pads of U1 at ', 'pad C503.2 (GND) at ', '; U1 at ')
        r = run.kc('py', code=1, stdin=CLEAN_NONE)
        run.says('no place is clean: the script ends, and what it did before is named', r, "NOTHING DONE for 'Nowhere', none of 2 options is clean:", "Still on the board, from before it in this script: 'A first block'")
        run.check('nothing after it runs', 'never reached' not in r, r)
        run.says('a part moved onto copper of others', run.kc('py', stdin=VIA_PUSHED), '! too near to C503 where it is now: ', 'track /IO/SCL B.Cu at ', 'via GND at ')
        r = run.kc('py', stdin=VIA_PUSHED_ITSELF)
        run.says('the same if the script has read the part itself, or changes it without `move`', r.partition('And there again')[2], '! too near to C503 where it is now: ', 'track /IO/SCL B.Cu at ')
        run.check('and it is not in its own way', 'overlaps C503' not in r, r)
        repeat = lambda src, more='': run.kc('py', stdin=f"with pcb.edit('Again') as e: e.repeat(['{src}'], ['C101'], at=(95, 80), angle=30{more})\n")
        run.says('a group again: nets of one name in both are left alone', repeat('C102'), '+ 0 tracks and vias of the group at 95,80')
        r = repeat('C102', ', same_nets=True')
        run.says('or copied too, and judged as every new track', r, '+ 5 tracks and vias of the group at 95,80', '! via +5V at 97.3511,80.2823: touches via GND; room at ')
        run.check('nothing foreign in its box', 'not the group' not in r, r)
        run.says('what is not the group\'s in its box is named', repeat('C501', ', same_nets=True'), "! pads of these nets that are not the group's, in its box: C701.1 (+5V), R101.1 (+5V)")
        r = run.kc('py', code=1, stdin=ROOM_FOR)
        run.says('where there is room for a part', r, 'apart True sorted True', 'as said True True', 'no free place for U1 within 0.2 mm of C101.1')
        run.check('it is free there', '!' not in r.partition('no free place')[0] and 'overlaps' not in r, r)
        r = run.kc('py', stdin=BY_THE_SCRIPT)
        block = lambda name: r.partition(f': {name}\n')[2].partition('\nboard: ')[0]
        run.says('tracks that a script changes itself are told: how many of which net, what about them, where', block('Changed'), '~ 2 tracks of /CC1: 0.2 -> 0.3 mm, at 85,9', '~ 1 track of /CC1: moved, at ')
        run.check('  but not what is as it was', '~' not in r.partition('no change')[2].partition('Over it')[0], r)
        run.says('a wider track over one that is there says that this one stays', block('Over it'), "1 track of /CC1 that lay there before", "e.remove_double('/CC1')")
        run.says('what it deletes is told by net, one with its place', block('Deleted') + block('One'), '- 3 tracks of /CC1, at ', '- track /CC1 ')
        run.check('  and of many nets a few lines and a sum', block('Many nets').count('\n  - ') + block('Many nets').startswith('  - ') == 6 and re.search(r'and \d+ tracks more, deleted or changed, of ', block('Many nets')), block('Many nets'))
        run.says('a new outline names what is beyond it', run.kc('py', stdin=VIA_NARROWER), "! beyond the board's edge or too near to it: ", 'pad H103.1 (GND) at ')
        run.kc('stop', '--discard')
        for path in [f'{d}/{f}' for d, _, files in os.walk(f'{directory}/files') for f in files if f.endswith('.kicad_sch')]:
            os.remove(path)
        run.kc('start')
        run.kc('py', stdin=VIA_NARROWER)
        run.says('a project that is only a board can be saved', run.kc('save'), 'board: saved')
    finally:
        run.kc('stop', '--discard', code=None)
        shutil.rmtree(directory)
    return run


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
        run.says('a part of one use is edited in both', run.kc('py', stdin=USES), "R201 2K [\"'Lite': DNP\"] R301 2K []")
        run.says('a part placed in one use is numbered in both', run.kc('py', stdin=NUMBERED),
                 "no numbers yet for 1 of these parts in 1 uses of this sheet, on page 3 'ampli_ht_horizontal': `kc annotate`",
                 'D209:ampli_ht_vertical D309:ampli_ht_horizontal')
        for ref, theirs in ('R201', '7K'), ('R301', '8K'):
            r = run.kc('py', code=1, stdin=MEANWHILE.replace('REF', ref).replace('THEIRS', theirs)) + run.kc('parts', 'R201', 'R301')
            run.says(f'what another changed meanwhile stays, {ref}', r, f'{ref} was changed in the editor', f'R201  {theirs}', f'R301  {theirs}')
        r = run.kc('py', stdin=NAMED)
        run.check('of two uses of a symbol the changed one is named', r.count('R301 was changed in the editor') == 2 and 'R201' not in r, r)
        run.says('a net named by a power symbol keeps its name', run.kc('rename', 'GND', 'EARTH', code=1), 'no label spells')
        run.says('one part is read, not all, and as it is now', run.kc('py', stdin=ONE_PART), 'reads of all 1 1.0', 'A True ampli_ht_horizontal', 'B 11K 11K', 'C 12K',
                 'D no R201 in the schematic 12K', 'E 1.0', 'F no R201 on the board R298', 'G no R298 on the board')
        r = run.kc('py', stdin=USED_MORE)
        run.says('sheets made in one block have page numbers of their own', r, "pages ['4', '5', '6']")
        run.says('a new sheet goes to the sheet of its block', r, "'/mic0/leaf0/'", "'/mic2/leaf1/'")
        run.says('the uses without a page number are told', r, '4 sheets have no page number')
        run.says('a symbol with units', r, "unit 1 'Bank 0', body", 'H1=A (input) left', '1=B (input) left', 'unit 3, body', '4=VDD (power_input) top')
        run.says('of which each pin is told with its unit', run.kc('describe', 'mine:FPGA'), '3 units', 'pin 3=C (input) at -5.08,0, unit 2')
        run.says('the words of a flag are hidden', r, 'flag [(False, False)]')
        run.kc('py', stdin=PAGE_TWICE)
        run.says('a page number that two sheets have is refused, with their names', run.kc('py', code=1, stdin="with sch.edit('Which?', sheet=2) as e: pass"),
                 "2 sheets have the page number '2'", "'ampli_ht_vertical'", "'mic2'", '/mic2/')
        run.says('so is such a name', run.kc('overlaps', '--sheet', 'leaf0', code=1), "3 sheets have the name 'leaf0'", '/mic1/leaf0/')
        run.says('they get their own', run.kc('annotate', '--pages'), '/mic2/ is page', '(was 2, as another)', '/mic1/leaf0/ is page', '(had no number)')
        run.says('and that was all', run.kc('annotate', '--pages'), 'each sheet has a page number of its own')
        run.kc('py', stdin=THEIRS_NUMBER)
        before = run.kc('py', stdin=NUMBERS)
        run.says('a dry run says what would be', run.kc('annotate', '--by-use', '--dry'), 'would be:', "'mic2' (use 3 of 3 of mic.kicad_sch): C341-C342, U341, 1 power symbols")
        run.check('and does nothing', before == run.kc('py', stdin=NUMBERS), before)
        run.kc('annotate', 'mic1', '--by-use')
        after = run.kc('py', stdin=NUMBERS)
        run.check('a use alone is numbered, but for what has a number', {'C77.1:/mic1/', 'U241.1:/mic1/', 'U?.1:/mic2/', 'U?.2:/mic1/leaf0/'} < {*after.split()}
                  and len({'C241.1:/mic1/', 'C242.1:/mic1/'} & {*after.split()}) == 1, after)
        run.kc('annotate')
        after = run.kc('py', stdin=NUMBERS)
        run.check('then the rest, the units of a part together, also on other sheets', '?' not in after and {'U41.1:/mic0/', 'U41.2:/mic0/leaf0/', 'U241.2:/mic1/leaf0/'} < {*after.split()}
                  and re.search(r'(U\d+)\.1:/mic2/', after)[1] == re.search(r'(U\d+)\.2:/mic2/leaf0/', after)[1], after)
        refs = re.findall(r'(\S+)\.(\d+):(\S+)', after)
        run.check('each number once', len({(r, u) for r, u, _ in refs}) == len(refs), after)
        run.kc('py', stdin=NO_NUMBER)
        run.says('ERC tells what has none', run.kc('erc', code=1), 'not annotated')
        run.kc('annotate', '--by-use')
        after = run.kc('py', stdin=NUMBERS)
        run.check('by hundreds from the first use, if none has a number', {'L101.1:/mic0/', 'L102.1:/mic0/', 'L201.1:/mic1/', 'L302.1:/mic2/'} < {*after.split()}, after)
        run.check('no annotation error is left', 'not annotated' not in (r := run.kc('erc', code=None)) and 'uplicate' not in r, r)
    finally:
        run.kc('stop', '--discard', code=None)
        shutil.rmtree(directory)
    return run


CLASS = """
project = pcb.api.get_project()
power = next(c for c in project.get_net_classes() if c.name == 'POWER')
power.track_width = 612000
project.set_net_classes([power])
"""


EXPOSED = """
from kipy.board_types import BoardLayer as L, Footprint, Pad
from kipy.geometry import Vector2
from kipy.proto.board.board_types_pb2 import PadStackShape as Shape, PadType
from kipy.proto.common.types.library_types_pb2 import LibraryType as T
at = lambda x, y: Vector2.from_xy(round(x * 1e6), round(y * 1e6))
def pad(number, x, y, size, layers):
    p = Pad()
    p.number, p.pad_type, p.position = number, PadType.PT_SMD, at(x, y)
    p.padstack.layers = layers
    for layer in p.padstack.copper_layers: layer.shape, layer.size = Shape.PSS_RECTANGLE, at(size, size)
    return p
for name, size, windows in (('EP', 4, []), ('EP_PASTE', 3, [-0.75, 0.75])):
    f = Footprint()
    f.proto.id.library_nickname, f.proto.id.entry_name = 'mine', name
    f.add_item(pad('1', 0, 0, size, [L.BL_F_Cu, L.BL_F_Mask] + [L.BL_F_Paste] * (not windows)))
    if not windows: f.items[0].proto.fab_property = 6  # a heat sink: its paste goes on in spots
    for x in windows:
        for y in windows:
            f.add_item(pad('', x, y, 1, [L.BL_F_Paste]))
    session.client.save_library_footprint(f)
from kicad_agent.session import STOCK
from kipy.common_types import LibraryTableEntry
from kipy.proto.common.types.library_types_pb2 import LibraryTableScope
row = LibraryTableEntry()
row.nickname, row.uri, row.type = 'qfn', f'{STOCK}/footprints/Package_DFN_QFN.pretty', T.LT_FOOTPRINT
session.client.add_library_table_entry(row, LibraryTableScope.LTS_PROJECT)
session.client.load_all_libraries(T.LT_FOOTPRINT)
session.client.wait_for_libraries(T.LT_FOOTPRINT, timeout_s=300)
for ref, name, where in (('U97', 'qfn:QFN-20-1EP_4x4mm_P0.5mm_EP2.5x2.5mm', (148, 108.7)), ('U98', 'mine:EP', (105, 129.5)),
                         ('U99', 'mine:EP_PASTE', (199.5, 102.7))):
    fi = pcb.api.place_footprint_from_library(name, at(*where))
    fi.reference_field.text.value = ref
    for p in fi.definition.pads:
        if p.number == ('21' if ref == 'U97' else '1'):
            net = p.net
            net.name = 'GND'
            p.net = net
    pcb.api.update_items([fi])
with pcb.edit('Under one, and a piece of zone for nothing') as e:
    e.track((103.4, 126), (103.4, 133), layer='B.Cu', net='VCC', width=0.3)
    e.zone('VCC', 'F.Cu', [(184, 59), (186, 59), (186, 60), (184, 60)])
    e.track((184.3, 59.5), (185.3, 59.5), net='VCC', width=0.5)
"""
VIAS = """
with pcb.edit('Vias under the chips') as e:
    e.vias_in('U98.1', pitch=1.2, diameter=0.9, drill=0.5)
    e.vias_in('U99.1', count=4, diameter=0.9, drill=0.5)
    for wrong in (dict(diameter=3.5), dict(pitch=1, count=4)):
        try: e.vias_in('U99.1', **wrong)
        except Problem as x: print('refused:', x)
for ref in ('U98', 'U99'):
    at = pcb.part(ref).at
    print(ref, sorted((round(v.position.x / 1e6 - at[0], 2), round(v.position.y / 1e6 - at[1], 2))
                      for v in pcb.api.get_vias() if abs(v.position.x / 1e6 - at[0]) < 2 and abs(v.position.y / 1e6 - at[1]) < 2))
"""


QFN = """
for kw in (dict(), dict(pitch=0.7), dict(in_paste=True)):
    try:
        with pcb.edit('Vias under the QFN') as e: e.vias_in('U97.21', diameter=0.6, drill=0.3, **kw)
    except Problem as x: print('refused:', x)
    else:
        with pcb.edit('Away again') as e: e.remove([v for v in pcb.api.get_vias() if abs(v.position.x / 1e6 - 148) < 2 and abs(v.position.y / 1e6 - 108.7) < 2])
"""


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
        run.says('a part object is good for one block', run.kc('py', stdin=KEPT), 'used Problem R5 was used in an earlier block',
                 'older Problem R5 was changed in the editor', 'now THEIRS', 'then THEIRS')
        with concurrent.futures.ThreadPoolExecutor(3) as several:
            refs = [r for t in several.map(lambda k: run.kc('py', stdin=AT_ONCE.format(x=round((60 + 8 * k) * 1.27, 2))), range(3)) for r in re.findall(r'placed (\S+) (\S+)', t)[0]]
        run.check('three that place parts at once give each its own number', len(refs) == len(set(refs)) == 6, refs)
        run.kc('py', stdin=f"with sch.edit('Out', sheet=1) as e: e.remove({refs!r})")
        r = run.kc('py', stdin=SMALL_ONES)
        run.says('stacked pin numbers, places as seen from a chip, vias between two fills', r, "pads ['7'] ['1', '2'] ['A1', 'A2', 'A3', 'B7'] ['1,2', '3']", 'of True', 'far from pads and others True',
                 'refused: nothing done: via /pic_sockets/VCC_PIC at 155,130', 'whose net KiCad would give', 'in two 2 3 500000 500000')
        run.kc('export', 'pdf', '-o', f'{out}/framed')
        run.check('the pdf has the frame with the title block', 'Title:' in subprocess.run(['pdftotext', f'{out}/framed/pic_programmer.pdf', '-'], capture_output=True, text=True).stdout)
        r = run.kc('py', stdin=BAD_FOOTPRINT)
        ref = re.search(r'ref (\S+)', r)[1]
        r = run.kc('sync', '--dry', code=1)
        run.says('a footprint that cannot be added is named, last, and it is no success', r.splitlines()[-1], 'NOT DONE', f'{ref}: ', "'NoSuchLibrary:R_0603' not found")
        run.says('so is it when done', run.kc('sync', code=1).splitlines()[-1], 'NOT DONE', f'{ref}: ')
        run.kc('py', stdin=f"with sch.edit('Not that', sheet=1) as e: e.remove('{ref}')")
        run.check('and when it is gone, all is well', 'NOT DONE' not in (r := run.kc('sync')), r)
        run.kc('py', stdin=LOSE_LINK)
        r = run.kc('sync', code=1)
        run.says('a footprint that lost its symbol is not thrown away and added anew unasked', r, 'nothing changed', 'R5', '--by-reference', '--anew')
        run.says('by reference it is linked again', run.kc('sync', '--by-reference'), 'R5')
        run.check('and stays so', 'LINK LOST' not in (r := run.kc('sync', '--dry')) and 'R5' not in r, r)
        run.kc('py', stdin=MARK.format(True))
        r = run.kc('sync', code=1)
        run.says('a part marked not in schematic is not doubled unasked', r, 'nothing changed', "MARKED 'NOT IN SCHEMATIC': R5", "p = pcb.part('R5')", '--anew')
        run.says('and a dry sync says it first', run.kc('sync', '--dry').splitlines()[0], "MARKED 'NOT IN SCHEMATIC': R5")
        run.kc('py', stdin=MARK.format(False))
        run.kc('py', stdin=OWN_OF_BOARD)
        r = run.kc('sync', '--dry')
        run.says('what a sync takes from the board is told by part', r, "'exclude from position files' would come off R5",
                 'R5 R6 would leave their groups', '`kc sync --keep`')
        r = run.kc('sync', '--keep')
        run.says('which can be kept', r, "kept as on the board: 'exclude from position files' is on R5", '`kc undo` twice')
        run.check('and is', run.kc('py', stdin=BOARD_HAS) == 'True [2]', run.kc('py', stdin=BOARD_HAS))
        r = run.kc('sync')
        run.says('else it goes, and that is said', r, "'exclude from position files' came off R5", 'R5 R6 left their groups', '1 group of the board is gone')
        run.check('and has', run.kc('py', stdin=BOARD_HAS) == 'False []', run.kc('py', stdin=BOARD_HAS))
        run.kc('py', stdin=ORDER_NUMBER)
        r = run.kc('export', 'gerbers', 'pos', 'bom', 'pdf', '-o', f'{out}/hand')
        drill = text(f'{out}/hand/gerbers/pic_programmer-PTH.drl')
        run.check('drill files are in millimetres, as the rest', 'METRIC' in drill and 'INCH' not in drill, drill[:300])
        run.says('which, and the origin of the placement file, are said', r, 'drill files: Excellon, millimetres', 'position file: millimetres, from the drill/place origin (',
                 'the pdf is of the schematic', 'The parts also have LCSC', "--fields 'Reference,Value,Footprint,LCSC,${QUANTITY}'")
        run.kc('export', 'bom', '--fields', 'Reference,Value,Footprint,LCSC', '-o', f'{out}/hand')
        r = run.kc('export', 'assembly', '-o', f'{out}/hand')
        words = subprocess.run(['pdftotext', f'{out}/hand/pic_programmer-assembly-front.pdf', '-'], capture_output=True, text=True).stdout.split()
        run.check('an assembly drawing with the names of the parts, for each side that has parts', {'R7', 'C3', 'U4'} <= {*words} and '-assembly-back.pdf' in r and 'back, as their footprints have none on B.Fab: JP1' in r, (r, words[:40]))
        run.says('a STEP file that lacks a 3D model is there all the same, and told', run.kc('export', 'step', '-o', f'{out}/hand'), 'pic_programmer.step\n', 'NOT IN THE STEP FILE, as their 3D models were not found, or are no STEP models: ')
        run.kc('py', stdin=MODELS)
        r = run.kc('look', '--3d', 'C1', 'C2', 'P1', '-o', f'{out}/3d.png')
        run.check('a 3D picture names the parts without a 3D model, and those whose model is not there', re.search(r'NOT IN THE PICTURE, as their 3D model is not where the footprint says: (\w+ )*C2\b', r)
                  and re.search(r'NOT IN THE PICTURE, as their footprint has no 3D model: C1$', r, re.M), r)
        run.kc('export', 'glb', '-o', f'{out}/hand')
        with open(f'{out}/hand/pic_programmer.glb', 'rb') as f:
            head = f.read(20)
            glb = json.loads(f.read(int.from_bytes(head[12:16], 'little')))
        pieces = [(k, x.get('material')) for k, mesh in enumerate(glb['meshes']) for x in mesh['primitives']]
        run.check('a GLB for pictures: one piece for each material of a mesh, not one for each face', head[:4] == b'glTF' and len(pieces) > 3 and len(pieces) < 2 * len(set(pieces)), (len(pieces), len(set(pieces))))
        run.check('an order number is a column when asked for', '"LCSC"' in text(f'{out}/hand/pic_programmer-bom.csv') and 'C25804' in text(f'{out}/hand/pic_programmer-bom.csv'))
        run.kc('py', stdin="with sch.edit('No order number', sheet=1) as e: e.set('R1', LCSC='')")
        r = run.kc('log')
        run.says('what the calls took is in a log, as a table', r, 'of it KiCad', 'kc sync', 'py: board edit', 'py: schematic edit', 'py: reads only', 'edit blocks')
        run.says('by agent too', run.kc('log', '--since', '1h', '--by', 'agent'), 'agent', 'all together')
        r = run.kc('log')
        run.env['KC_LOG'] = '0'
        run.kc('parts', 'R5')
        del run.env['KC_LOG']
        later = run.kc('log')  # the `log` calls themselves are not logged
        run.check('none is written when told so', later == r, later)
        run.kc('py', stdin='import os, signal; os.kill(os.getpid(), signal.SIGKILL)', code=-9)
        rows = {l.split('  ')[0]: l.split() for l in run.kc('log').splitlines()}
        run.check('a call that was killed is counted as cut off', rows.get('py: cut off', [])[3:5] == ['1', '1'], rows)
        mode = os.stat(f"{run.env['XDG_CACHE_HOME']}/kicad-agent/calls.jsonl").st_mode & 0o777
        run.check('the log is for its owner alone', mode == 0o600, oct(mode))
        was, run.env['XDG_CACHE_HOME'] = run.env['XDG_CACHE_HOME'], '/proc/nowhere'
        run.says('a log that cannot be written is told, not an empty table', run.kc('log'), 'nothing is logged from here', 'read-only')
        run.env['XDG_CACHE_HOME'] = was
        run.kc('py', stdin=BY_NAME.replace('PATTERN', '/DATA-*').replace('CLASS', 'POWER'))
        r = run.kc('py', stdin=LOOSE + RENAME)
        lost = 'net class lost: /DATA-RB7 is /SERIAL now and has left POWER (the pattern \'/DATA-*\''
        run.says('a net that is renamed out of its class is told', r, lost)
        run.says('by a dry sync too', run.kc('sync', '--dry'), lost)
        r = run.kc('sync')
        run.says('and by the sync', r, lost)
        run.says('copper follows its net, also what touches nothing', r, '38 tracks, vias and zones went to another net', '1 net has another name, pads and copper with it: /DATA-RB7 -> /SERIAL')
        run.check('none lost its net', 'NO NET' not in r and run.kc('py', stdin='print(len(pcb.no_net()))') == '0', r)
        run.kc('py', stdin=BY_NAME.replace('PATTERN', '/SERIAL').replace('CLASS', 'POWER'))
        r = run.kc('rename', 'SERIAL', 'DATA-RB7')
        run.says('rename brings all copper along', r, '9 labels and sheet pins', 'board: 38 tracks, vias and zones')
        run.says('and the pattern that is its name', r, "net class kept: added the pattern '/DATA-RB7' for POWER, as '/SERIAL' has it")
        run.check('so nothing is lost', 'net class lost' not in r, r)
        run.says('and it is routed', run.kc('describe', 'DATA-RB7'), 'U1.5', 'routed: all joined')
        for pattern in '/DATA-RB7', '/SERIAL':
            run.kc('py', stdin=BY_NAME.replace('PATTERN', pattern).replace('CLASS', ''))
        r = run.kc('rename', 'DATA-RB7', 'OTHER')
        run.check('a rename tells a class lost once, though it goes to the board too', r.count('net class lost') == 1 and "A pattern '/OTHER' would keep it" in r, r)
        run.kc('rename', 'OTHER', 'DATA-RB7')
        run.kc('py', stdin=BY_NAME.replace('PATTERN', '/DATA-*').replace('CLASS', ''))
        run.kc('py', stdin=BY_NAME.replace('PATTERN', '/PC-*').replace('CLASS', 'POWER'))
        r = run.kc('py', stdin="with sch.edit('Two') as e:\n    e.rename_net('PC-DATA-OUT', 'A7')\n    e.rename_net('PC-CLOCK-OUT', 'A6')")
        run.check('nets that leave a class together are told in one line', r.count('net class lost') == 1 and '/PC-CLOCK-OUT, /PC-DATA-OUT (2 nets) are /A6, /A7 now' in r, r)
        run.check('and the second rename of a block does not name the first one\'s net as brought along', 'with it, on the other use' not in r, r)
        run.kc('py', stdin="with sch.edit('Back') as e:\n    e.rename_net('A7', 'PC-DATA-OUT')\n    e.rename_net('A6', 'PC-CLOCK-OUT')")
        run.kc('py', stdin=BY_NAME.replace('PATTERN', '/PC-*').replace('CLASS', ''))
        run.kc('py', stdin=UNLOOSE)
        r = run.kc('py', stdin=MANY_TEXTS)
        run.says('many texts at once, and only what differs', r, 'hidden True', 'texts: nothing to change')
        run.says('a text of its own is found by words and place, changed and removed', r, "text 'rev B' at 102,60", "- text 'rev B' at 102,60", 'left []')
        run.says('the texts drawn in footprints are sized and thinned', r, 'in the footprint of C1')
        run.says('on a sheet too', r, 'sheet True', "text 'other words' at", "- text 'other words'", 'sheet texts False')
        run.says('footprints that no symbol stands for, on either side', r, "marks [('front', 0.0, 2, True), ('back', 0.0, 2, True)]")
        run.says('a new free text on a sheet', r, "+ text 'Checked in the lab' at 60,30", 'note [(60000000, 90.0)]')
        run.says('what is no item is refused with a word on what is', r, '`create` takes items of kipy', 'not str')
        r = run.kc('py', stdin=LOOSE_COPPER)
        run.says('copper that leads nowhere is named, then removed, and no more than it', r, 'would go: 1 via, 4 tracks of /DATA-RB7', 'still there True',
                 '-: 1 via, 4 tracks of /DATA-RB7', 'as before True')
        steps(run, lambda name, editor, function: function())
        run.kc('py', stdin=MOVE)
        run.says('stop keeps unsaved work', run.kc('stop', code=1), 'unsaved')
        run.says('save', run.kc('save'), 'board: saved')
        run.kc('stop')
        run.says('stopped', run.kc('status'), 'not open')
        run.kc('start')
        run.says('and it was saved', run.kc('describe', 'C8'), '100n', 'Capacitor_SMD', '1 /pic_sockets/VCC_PIC')
        run.kc('py', stdin=CLASS)
        run.says('it is unsaved', run.kc('status'), 'board: unsaved: changes through the API')
        run.says('stop keeps it', run.kc('stop', code=1), 'unsaved edits in board')
        run.kc('save')
        run.kc('stop')
        pro = files[1].removesuffix('.kicad_pcb') + '.kicad_pro'
        run.check('and the project file has it', '"track_width": 0.612' in text(pro), text(pro)[:300])
        for path, version in zip(files, (20260306, 20260206)):  # as KiCad 10 writes them
            old = re.sub(r'\(version \d+\)', f'(version {version})', text(path), count=1)
            with open(path, 'w') as f:
                f.write(old)
        with open(files[1], 'w') as f:  # a rule changed, and nobody filled the zone
            f.write(re.sub(r'(\(connect_pads\s+\(clearance )[\d.]+', r'\g<1>0.7', old))
        before = [text(f) for f in files]
        run.says('a project in an older format is read-only', run.kc('start'), 'schematic: read-only', 'board: read-only')
        run.says('no edit', run.kc('py', stdin=MOVE, code=1), 'Ask the person')
        run.kc('export', 'bom', '-o', f'{out}/fab')
        run.says('its zones cannot be filled, which is said', run.kc('drc', code=None), 'WARNING: zones are not as this KiCad fills them', 'read-only')
        run.says('for a plot too', run.kc('export', 'gerbers', '-o', f'{out}/stale'), 'WARNING: zones', '-gerbers.zip')
        run.kc('stop')
        run.check('its files are as they were', before == [text(f) for f in files])
        run.says('converted when asked to', run.kc('start', '--convert'), 'schematic: converted', 'board: converted')
        run.says('and once converted, it says so', run.kc('start', '--convert'), "schematic: nothing to convert", "board: nothing to convert")
        run.says('a plot fills the zones first', run.kc('export', 'gerbers', '-o', f'{out}/filled'), 'zones were out of date: filled anew')
        copper = [text(f'{out}/{d}/gerbers/pic_programmer-bottom_layer.gbl') for d in ('stale', 'filled')]
        run.check('so it is another copper', len(copper[0].splitlines()) != len(copper[1].splitlines()))
        run.check('once', 'filled anew' not in (r := run.kc('drc', code=None)), r)
        run.says('then edits work', run.kc('py', stdin=MOVE), 'R8 to')
        plain = run.kc('look', '--sch', 'R1')
        variants(run)
        run.kc('py', stdin="with sch.edit('R1', sheet=1) as e: e.set('R1', value='10K')")  # only the variant differs now
        seen = pictures(plain + '\n' + run.kc('look', '--sch', 'R1'))
        r = run.kc('py', stdin=SETUP)
        no_net = "board: ! net class CLOCK: no net on the board for "
        run.says('a net class pattern that no net has is set, and told with what may be meant', r, f"pattern /DATA-RB[5-8]\nkept /DATA-RB[5-8]\npattern /DATA-RB?\nkept /DATA-RB?\npattern /[A-D]*-RB?\n{no_net}'/[A-D]*-RB?' ('/[A-D].*-RB.' holds for 2). ",
                 f"{no_net}'DATA-RB?' ('*/DATA-RB?' holds for ", f"{no_net}'/DATA-RB7{{1}}' (a bus to KiCad: '1'). A pattern is for the whole name")
        run.says('net classes and limits by a line each', r, 'class 0.6', "made 0.3 (0.2, 0.15) ['/DATA-RB7'] None",
                 'applies 300000', 'taken []', 'limits 0.15 0.3 0.12')
        run.says('own footprints: saved, changed from a stock one', run.kc('py', stdin=FOOT), 'drills [1200000, 1200000]')  # not in a bed: a footprint library added to a table there leaves the board's libraries "not enabled"
        run.says('and listed', run.kc('lib', '--footprints', 'mine:*'), 'mine:R_DRILL_1.2', 'mine:HOLE')
        run.kc('py', stdin=EXPOSED)
        r = run.kc('drc', code=None)
        run.says('a pad that nothing joins is named', r, 'cut off from the rest of their net:', 'U98.1 [GND] is joined to nothing', 'U99.1 [GND] is joined to nothing')
        run.says('and copper that no pad is on', r, '[VCC] a piece of zone without a pad, 1.98 mm2, with 1 track')
        r = run.kc('py', stdin=QFN)
        run.says('a small QFN has no room between its paste windows, and the way out is named', r, 'refused: no room',
                 '4 places: on a paste window. in_paste=True (holes under the paste too)')
        run.says('so it is where only the centre fits', r, '+ 1 via GND in U97.21; none at 8 places: on a paste window: in_paste=True (holes under the paste too) has room for more')
        run.says('under the paste when asked to, and what that costs', r, '+ 4 vias GND in U97.21; the 4 holes under paste can take all of the solder unless closed')
        r = run.kc('py', stdin=VIAS)
        run.says('vias in an exposed pad, in a grid', r, '+ 9 vias GND in U98.1\n', 'is wider than U99.1', 'say pitch= or count=, not both')
        run.check('clear of the track on the other side', 'U98 [(-0.' in r and '(-1.2,' not in r.split('U99 [')[0].split('U98 [')[1], r)
        run.says('off the paste windows', r, '+ 4 vias GND in U99.1', 'U99 [(-0.75, 0.0), (0.0, -0.75), (0.0, 0.75), (0.75, 0.0)]')
        r = run.kc('drc', code=None)
        run.check('which joins the pads', not re.search(r'U9[89]\.1 \[GND\] is joined|unconnected_items: .*U9[89]', r), r)
        run.kc('py', stdin="with pcb.edit('Away') as e: e.remove(['U97', 'U98', 'U99'], stubs=True); e.unroute('VCC'); e.remove([z for z in pcb.api.get_zones() if z.net and z.net.name == 'VCC'])")
        run.says('two layers to four, with their thicknesses', run.kc('py', stdin=LAYERS), 'layers 4 [210000, 1020000, 210000]')
        run.says('the same by a line', run.kc('py', stdin="print(*pcb.stackup([0.21, 1.02, 0.21], er=4.4), sep='\\n')"), 'top_layer 0.035', 'dielectric 0.21 er 4.4', 'dielectric 1.02 er 4.4')
        run.says('own footprints by a line', run.kc('py', stdin=SETUP_OWN), 'header [(1200000, 2000000)]', "mic [('', ", 'refused')
        run.kc('save')
        run.check('which the saved file has', '"In1.Cu"' in text(run.files[1]) and '(thickness 1.02)' in text(run.files[1]))
        run.kc('py', stdin=RD)
        run.kc('sync', code=None)
        run.kc('py', stdin=RD_PLACED)
        before = run.kc('py', stdin=RD_WHERE)
        ref = before.split()[0]
        run.check('a footprint that is the library\'s is not told as different', ref not in run.kc('sync', code=None))
        run.kc('py', stdin=RD_CHANGED)
        run.says('footprints that differ from the library are named', run.kc('sync', code=None), 'differ from the library now', ref)
        r = run.kc('update', '--footprints')
        run.says('and what an update would change', r, 'would be updated', f'mine:R_DRILL_1.2  {ref}\n    Pad 1 drill size differs', 'nothing was changed: name parts, or --all')
        run.says('updated by name', run.kc('update', ref), f'board: Updated {ref} from library')
        run.check('it is as in the library then', ref not in (r := run.kc('sync', code=None) + run.kc('update')), r)
        run.kc('py', stdin=MODEL_GONE.replace('REF', ref))
        run.says('a 3D model that the library names and that is not there is told before', run.kc('update', ref, '--dry'), 'WARNING', 'gone.step')
        run.says('and at the update, which says it has changed things or keeps what was', run.kc('update', ref), 'WARNING', 'gone.step')
        run.says('a part that is not there', run.kc('update', 'R1', 'R999', code=1), 'no part R999: nothing done')
        lock = f"p = pcb.part({ref!r})\np.item.locked = {{}}\npcb.api.update_items([p.item])"
        run.kc('py', stdin=lock.format(True))
        run.says('a pattern is not the name of a locked part', run.kc('update', f'{ref}*', '--footprints', code=1), f'{ref} not updated: locked')
        run.check('its name is', 'locked' not in (r := run.kc('update', ref, '--footprints')), r)
        run.kc('py', stdin=lock.format(False))
        r = run.kc('py', stdin=OUTLINE)
        run.says('an outline there is says so, and is replaced if told', r, 'refused: the board has an outline already', 'outline (60.0, 30.0, 240.0, 120.0) 4')
        run.says('and two at once are refused too', r, 'refused again: the board has an outline already')
        run.says('a zone that follows the outline, drawn in 0.5 mm', r, 'zone [(60.5, 30.5), (60.5, 119.5), (239.5, 30.5), (239.5, 119.5)]')
        run.says('in one block with a new outline it follows that one, and the last outline is the only one', run.kc('py', stdin=BOTH_IN_ONE), 'zone [(55.5, 30.5), (55.5, 119.5), (239.5, 30.5), (239.5, 119.5)] edge (55.0, 30.0, 240.0, 120.0) 4')
        run.kc('py', stdin=OPEN_OUTLINE)
        run.says('a plan on a malformed outline is refused', run.kc('route', '--all', '--seconds', '5', code=1), 'the board outline is malformed')
        run.says('parts move together', run.kc('py', stdin=TOGETHER), 'D4 to', 'D5 to')
        run.kc('py', stdin="with pcb.edit('Closed again') as e: e.outline((60, 30), (240, 30), (240, 120), (60, 120), replace=True)")
        r = run.kc('py', stdin=TURN)
        run.says('the board turned over: every pad where it should be, on the other side', r, 'wrong 0')
        run.check('  and no word of tracks left behind, as they go along', 'flipped: ' not in r, r)
        run.says('a new sheet, with a part from an own symbol', run.kc('py', stdin=SHEET), '+ sheet New (new.kicad_sch) 20.32,20.32', 'TWO (mine:TWO) at 50.8,50.8')
        objects(run)
        turns(run)
        ended(run)
        run.check('a plot shows the variant that is shown', len({open(f, 'rb').read() for f in seen}) == 2, seen)
        made = f'{os.path.dirname(run.project)}/second/second'
        run.says('a new project', run.kc('start', '--new', made), f'{made}: a KiCad without a window')
        second = Run(run.env, made + '.kicad_pro', out)
        run.says('its schematic takes edits', second.kc('py', stdin="with sch.edit('First') as e: e.place('Device:R', at=(101.6, 101.6), value='1K')\n" + CLASSES), 'R1', 'clearance [')
        second.kc('save')
        run.check('all is on disk', 'Device:R' in text(made + '.kicad_sch') and all(os.path.getsize(made + s) for s in ('.kicad_pcb', '.kicad_pro')))
        run.says('not over one that is there', run.kc('start', '--new', made, code=1), 'nothing made: ', 'there already')
        run.says('nor beside one', run.kc('start', '--new', made[:-6] + 'third', code=1), 'nothing made: ', 'needs one of its own')
        run.says('nor without a name', run.kc('start', '--new', os.path.dirname(made), code=1), 'give the name of the project too')
        second.kc('stop')
        run.failed += second.failed
        run.says('not reloaded with unsaved edits', run.kc('reload', code=1), 'unsaved edits in')
        run.kc('save')
        outside(run, 0.123)
        run.check('without a window a KiCad reads nothing by itself', 'clearance [123000]' not in (r := run.kc('py', stdin=CLASSES)), r)
        run.says('it is started again for that', run.kc('reload'), 'ended and started again: schematic and board')
        run.says('and has the file\'s net class', run.kc('py', stdin=CLASSES), 'clearance [123000]')
        run.says('and the library\'s symbol', run.kc('lib', 'pic_programmer:PROBE'), 'pic_programmer:PROBE')
    finally:
        run.kc('stop', '--discard', code=None)
        shutil.rmtree(directory)
    return run


p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('--gui', action='store_true')
p.add_argument('--headless', action='store_true')
p.add_argument('--locks', action='store_true', help='only the rule about lock files')
p.add_argument('--dialog', action='store_true', help='only a KiCad that stands at a question, and how one with a window is ended')
p.add_argument('--layers', action='store_true', help='only the dense board: what is told of tracks, vias and places on it')
p.add_argument('--film', action='store_true')
p.add_argument('--out', default=f'{tempfile.gettempdir()}/kicad-skill-test')
a = p.parse_args()
began, runs = time.time(), []


def one(kind):
    out = f'{a.out}/{kind}'
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    try:
        runs.append((gui(out, a.film) if kind == 'gui' else headless(out) if kind == 'headless' else lock_rules(out) if kind == 'locks' else at_a_dialog(out) if kind == 'dialog' else six_layers(out) if kind == 'layers'
                     else cuts(out) if kind == 'cuts'
                     else sheet_twice(out)).failed)
    except BaseException:
        runs.append(1)
        raise


kinds = [k for k in ('gui', 'headless') if getattr(a, k) or not (a.gui or a.headless or a.locks or a.layers or a.dialog)]
threads = [threading.Thread(target=one, args=[k]) for k in kinds + ['twice', 'locks', 'layers', 'cuts'] * ('headless' in kinds) + ['locks'] * a.locks + ['layers'] * a.layers + ['dialog'] * (a.dialog or 'gui' in kinds and 'headless' in kinds)]
for t in threads:
    t.start()
for t in threads:
    t.join()
print(f'{time.time() - began:.0f} s, {sum(runs)} failed; pictures in {a.out}')
sys.exit(bool(sum(runs)))
