#!/usr/bin/python3
"""Does `kc` know when the zones of a board are filled (skills/kicad, fills.py)? A stale fill passed as good is what must not happen.

    agent-loop/test_fills.py [headless|window|steps|random|random-window ...] [--demo openair-max/One-Air-Max] [--seeds 1:6] [--teardrops]

headless, window: after each kind of change `kc` must not take the fills for proven; after a fill, a check and a look it must. In a window the
person makes the changes, too. steps: in a window, the one fill of a script with several blocks, and undo and redo of all or some of them by kc and by the
person: the board to the byte as it was, and no stale fill passed as good; and `kc drc` on a copy says what a check in the window would. random: scripts of random
edits, once with a fill after each block, once with the one at the end: the copper by net and layer and the net of every item must be the same, and another
fill must change nothing (random-window: in a window). --teardrops: steps and random on a board whose pads and vias all have teardrops."""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KC = f'{os.path.dirname(HERE)}/skills/kicad/scripts/kc'
DEMOS = os.environ.get('KICAD_DEMOS') or f'{os.path.dirname(HERE)}/kicad/demos'
failed = []


def check(what, good, more=''):
    print(('ok    ' if good else 'WRONG ') + what + f' {more}' * bool(more and not good), flush=True)
    if not good:
        failed.append(what)


def kc(env, *command, script=None, code=0):
    r = subprocess.run([KC, *command], input=script or '', env=env, capture_output=True, text=True)
    if code is not None and r.returncode != code:
        sys.exit(f'kc {" ".join(command)}: {r.returncode}\n{script}\n{r.stdout}{r.stderr}')
    return r.stdout + r.stderr


def proven(env):
    return 'PROVEN True' in kc(env, 'py', script="print('PROVEN', pcb.fills.proven())")


# What is true whatever the notes say: a copy is filled and compared
TRUTH = """import json, os
if os.path.exists(pcb.fills.proof): os.remove(pcb.fills.proof)
print('STALE', pcb.outdated())"""
CONTENT = """
import json
from kipy.proto.board.board_types_pb2 import ZT_TEARDROP
from kicad_agent.board import copper
zones = [z for z in pcb.api.get_zones() if not z.is_rule_area()]
nets = {i.id.value: i.net.name for i in (*pcb.api.get_tracks(), *pcb.api.get_vias(), *pcb.api.get_pads(), *zones) if i.net}
key = lambda i: json.dumps([type(i).__name__, i.net.name, str(i.start if hasattr(i, 'start') else i.position), str(getattr(i, 'end', '')), getattr(i, 'layer', 0)])
print('CONTENT ' + json.dumps([sorted(map(key, (*pcb.api.get_tracks(), *pcb.api.get_vias()))), sorted(nets[p.id.value] for p in pcb.api.get_pads() if p.net),
                               sorted([net, layer, [round(x, 3) for x in s]] for (net, layer), s in copper(zones, (0, 0)).items()),
                               sorted([z.net.name, str(z.proto.layers), str(z.proto.outline)] for z in zones if z.proto.type == ZT_TEARDROP)]))
"""
# In the same KiCad: with a via that joins two nets by mistake one that opens the board anew fills it otherwise, whatever was filled before
AGAIN = """from kicad_agent.board import same_copper
zones = lambda: [z for z in pcb.api.get_zones() if not z.is_rule_area()]
was = zones()
pcb.api.refill_zones(poll_interval_seconds=0.02)
print('SAME', same_copper(was, zones()))"""
MOVE = "with pcb.edit('Move') as e: e.move(%r, by=(%g, 0))"
RAW = """p = pcb.part(%r)
from kipy.geometry import Vector2
p.item.position = p.item.position + Vector2.from_xy(300000, 0)
pcb.api.update_items(p.item)"""

# What else can make a fill stale. Each is a change by a client, as it is by the person in KiCad's own dialogs; the project's come first
CHANGES = {
    'a raw edit': RAW,
    'a changed zone': "z = next(z for z in pcb.api.get_zones() if not z.is_rule_area())\nz.clearance += 100000\npcb.api.update_items(z)",
    'a text variable': "v = pcb.api.get_project().get_text_variables()\nv['TRIED'] = 'x'\npcb.api.get_project().set_text_variables(v)",
    'the title block': "t = pcb.api.get_title_block_info()\nt.title += ' tried'\npcb.api.set_title_block_info(t)",
    'the clearance of a net class': '''from kipy.proto.common.types.base_types_pb2 import MapMergeMode
c = pcb.api.get_project().get_net_classes()
c[0].clearance = (c[0].clearance or 0) + 50000
pcb.api.get_project().set_net_classes(c, MapMergeMode.MMM_MERGE)''',
    "the board's least clearance": "r = pcb.api.get_design_rules().rules\nr.constraints.min_clearance += 50000\npcb.api.set_design_rules(r)",
    'the stackup': "s = pcb.api.get_stackup()\nnext(l for l in s.layers if l.layer == 3).thickness += 5000\npcb.api.update_stackup(s)",
    'another layer': "pcb.api.set_enabled_layers(pcb.api.get_copper_layer_count() + 2, pcb.api.get_enabled_layers())",
    'another design variant shown': "pcb.api.add_variant('tried')\npcb.api.set_current_variant('tried')",
}


TEARDROPS = ('(teardrops (best_length_ratio 0.5) (max_length 1) (best_width_ratio 1) (max_width 2) (curved_edges no) (filter_ratio 0.9) (enabled yes) (allow_two_segments yes)'
             ' (prefer_zone_connections yes))')


def with_teardrops(project):
    """Every pad and via of the board gets teardrops with the next fill of all zones"""
    path = f'{project}.kicad_pcb'
    with open(path) as f:
        text = re.sub(r'\n\t*\(teardrops\n.*?\n\t*\)(?=\n)', '', f.read(), flags=re.S)
    for start, end in (r'\t\t\(pad "', r'\t\t'), (r'\t\(via\n', r'\t'):
        text = re.sub(rf'(\n{start}(?:(?!\n{end}\)).)*?)(\n\t*\(uuid )', rf'\1\n{TEARDROPS}\2', text, flags=re.S)
    with open(path, 'w') as f:
        f.write(text)


PREPARE = []  # what is done to each project before it is opened


class Headless:
    def __init__(self, demo, d):
        shutil.copytree(os.path.dirname(f'{DEMOS}/{demo}'), f'{d}/p')
        os.mkdir(f'{d}/t')
        self.project = f'{d}/p/{os.path.basename(demo)}'
        for change in PREPARE:
            change(self.project)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('KICAD_API', 'KC_', 'CLAUDE'))} | {'TMPDIR': f'{d}/t', 'KICAD_PROJECT': self.project}
        kc(self.env, 'start', '--convert')

    def __enter__(self):
        return self

    def __exit__(self, *_):
        kc(self.env, 'stop', '--discard', code=None)


class Window:
    def __init__(self, demo, d, *prepare):
        os.environ['KICAD_BEDS'] = d
        import bed as beds
        beds.BEDS = d
        source = f'{DEMOS}/{demo}'
        if prepare := [*PREPARE, *prepare]:
            shutil.copytree(os.path.dirname(source), f'{d}/s/p')
            source = f'{d}/s/p/{os.path.basename(demo)}'
            for change in prepare:
                change(source)
        self.bed = beds.Bed.up(f'{source}.kicad_pro', 'b')
        self.project = self.bed.project.removesuffix('.kicad_pro')
        self.env = self.bed.env() | {'KICAD_PROJECT': self.project}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.bed.down()


def part_of(env):
    return kc(env, 'py', script="print('PART', next(p.ref for p in pcb.parts() if len(p.pads) == 2 and any(q.net == 'GND' for q in p.pads) and not p.item.locked))").split('PART ')[1].split()[0]


def headless(demo, _):
    with tempfile.TemporaryDirectory(prefix='tf', dir='/tmp') as d, Headless(demo, d) as h:
        env, part = h.env, part_of(h.env)
        check('nothing is proven of a board just opened', not proven(env))
        kc(env, 'drc', code=None)
        check('proven after a check', proven(env))
        kc(env, 'drc', code=None)
        kc(env, 'look')
        check('proven after another, and a look', proven(env))
        kc(env, 'py', script=MOVE % (part, 0.3))
        check('proven after an edit, with the fill at the end', proven(env) and 'STALE False' in kc(env, 'py', script=TRUTH))

        def undone(what, script=None, do=None):
            kc(env, 'refill')
            before = proven(env)
            kc(env, 'py', script=script) if script else do()
            check(f'not proven any more after {what}', before and not proven(env), f'(before: {before})')
        for what, script in CHANGES.items():
            undone(what, script % part if script is RAW else script)
        rules = f'{h.project}.kicad_dru'
        had = open(rules).read() if os.path.exists(rules) else '(version 1)\n'

        def write(path, text):
            with open(path, 'w') as f:
                f.write(text)
        undone('a new custom rule on disk', do=lambda: write(rules, had + '(rule wide (constraint clearance (min 0.9mm)))\n'))
        write(rules, had)
        with open(f'{h.project}.kicad_pro') as f:
            pro = json.load(f)
        pro['net_settings']['classes'][0]['clearance'] = 0.77
        undone('another clearance on disk', do=lambda: write(f'{h.project}.kicad_pro', json.dumps(pro)))
        kc(env, 'refill')
        # A script that is killed between its edits and its fill
        p = subprocess.Popen([KC, 'py'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True)
        p.stdin.write(MOVE % (part, 0.3) + "\nprint('NOW', flush=True)\nimport time; time.sleep(60)")
        p.stdin.close()
        while 'NOW' not in p.stdout.readline():
            pass
        check('fills are owed while a script runs', not proven(env))
        others = kc(env, 'py', script=TRUTH)
        check('another command that asks for fills has them made', 'STALE False' in others and 'not filled' not in others, others)
        kc(env, 'py', script=MOVE % (part, 0.3) + "\nimport os; os.kill(os.getpid(), 9)", code=-signal.SIGKILL)
        p.kill()
        p.wait()
        said = kc(env, 'parts', 'U1')
        check('the next command makes up for a killed one, and says so', 'not filled after the last edits' in said and proven(env), said)
        kc(env, 'py', script=MOVE % (part, 0.3) + '\n1 / 0', code=1)
        check('filled after a script that fails', proven(env) and 'STALE False' in kc(env, 'py', script=TRUTH))
        kc(env, 'py', '--minutes', '0.05', script=MOVE % (part, -0.3) + '\nwhile True: pass', code=1)
        check('filled after a script that took too long', proven(env))
        said = kc(env, 'py', script=MOVE % (part, 0.3) + "\nz = [z for z in pcb.api.get_zones() if not z.is_rule_area()]\nprint('OWED', pcb.fills.owed())")
        check('filled before a script reads zones', 'OWED False' in said, said)
        kc(env, 'refill')
        before = proven(env)
        kc(env, 'stop', '--discard')
        kc(env, 'start')
        check('not proven any more in a KiCad that was started anew', before and not proven(env))

        # Rings that the zones give are kept apart from the fills: older versions lost some by an undo
        kc(env, 'py', script="with pcb.edit('No unused rings') as e:\n    for v in pcb.api.get_vias():\n        v.padstack.unconnected_layer_removal = 2\n        e.update(v)")
        kc(env, 'refill')
        kc(env, 'save')
        kc(env, 'stop')
        with open(f'{h.project}.kicad_pcb') as f:
            text = f.read()
        write(f'{h.project}.kicad_pcb', lost := re.sub(r'\(zone_layer_connections "[^)]*\)', '(zone_layer_connections)', text, count=5))
        kc(env, 'start')
        check('rings that are missing in the file, with the fills as they should be: out of date', lost != text and 'STALE True' in kc(env, 'py', script=TRUTH))
        kc(env, 'refill')
        kc(env, 'save')
        with open(f'{h.project}.kicad_pcb') as f:
            check('  and there again after a fill', re.findall(r'zone_layer_connections[^)]*', f.read()) == re.findall(r'zone_layer_connections[^)]*', text))


def window(demo, _):
    from bed import Bed
    with tempfile.TemporaryDirectory(prefix='tf', dir='/tmp') as d:
        os.environ['KICAD_BEDS'] = d
        import bed as beds
        beds.BEDS = d
        bed = Bed.up(f'{DEMOS}/{demo}.kicad_pro', 'b')
        try:
            env = bed.env() | {'KICAD_PROJECT': bed.project.removesuffix('.kicad_pro')}
            part = part_of(env)
            check('nothing is proven of a board just opened', not proven(env))
            kc(env, 'drc', code=None)
            check('proven after a check', proven(env))
            kc(env, 'drc', code=None)
            check('proven after another', proven(env))

            def undone(what, script=None, do=None):
                kc(env, 'refill')
                kc(env, 'drc', code=None)
                before = proven(env)
                kc(env, 'py', script=script) if script else do()
                time.sleep(1.5)
                check(f'not proven any more after {what}', before and not proven(env), f'(before: {before})')
            undone('an edit of ours', MOVE % (part, 0.3))
            undone('its undo', do=lambda: kc(env, 'undo'))
            undone('its redo', do=lambda: kc(env, 'redo'))
            undone('undo by the person', do=lambda: bed.key('ctrl+z', 'PCB Editor'))
            undone('redo by the person', do=lambda: bed.key('ctrl+y', 'PCB Editor'))
            for what, script in CHANGES.items():
                undone(what, script % part if script is RAW else script)

            def turn():
                kc(env, 'py', script=f"pcb.api.clear_selection(); pcb.api.add_to_selection([pcb.part({part!r}).item])")
                bed.key('r', 'PCB Editor')
            undone('the person turned a part', do=turn)

            kc(env, 'refill')
            kc(env, 'py', script=RAW % part)
            said = kc(env, 'drc', code=None)
            check('a check of stale fills has them filled, says so, and they are proven then', 'filled anew' in said and proven(env), said)

            def drag():
                kc(env, 'py', script=f"pcb.api.clear_selection(); pcb.api.add_to_selection([pcb.part({part!r}).item])")
                bed.click(900, 500, 'PCB Editor')
                kc(env, 'py', script=f"pcb.api.clear_selection(); pcb.api.add_to_selection([pcb.part({part!r}).item])")
                bed.key('m', 'PCB Editor')
            undone('the person began to move a part', do=drag)
            kc(env, 'py', script='pcb.fills.note(pcb.fills.basis())')
            before = proven(env)
            for _ in range(10):
                bed.key('Right')
            time.sleep(1)
            check('nor after they moved on', before and not proven(env), f'(before: {before})')
            bed.key('Escape')
            time.sleep(1)

            def reload():
                kc(env, 'save', '--asked')
                path = env['KICAD_PROJECT'] + '.kicad_pcb'
                with open(path) as f:
                    text = f.read()
                with open(path, 'w') as f:
                    f.write(text.replace('(clearance 0.', '(clearance 0.1', 1))
                kc(env, 'reload')
            undone('the file was read anew', do=reload)
        finally:
            bed.down()


OWED = "print('OWED', pcb.fills.owed())\n"
TEXT = "import hashlib\nprint('TEXT', hashlib.sha1(pcb.api.get_as_string().encode()).hexdigest(), 'STEPS', len(pcb.api.get_unsaved_changes().changes))"
CHECKS = """import collections, json
from kipy.proto.board.board_rules_pb2 import DrcErrorType
from kipy.proto.common.types.base_types_pb2 import RS_ERROR
def say(markers):
    told = collections.Counter()
    for m in markers:
        if 'LIB_FOOTPRINT' in DrcErrorType.Name(m.error_type):  # a library that is missing is told at the first footprint from it, and a copy has them in another order
            m.ClearField('items')
            m.ClearField('position')
        told[str(m)] += 1
    return told
pcb.fill_first()
for parity in (False, True):
    here, (copy, _) = pcb.api.run_drc(test_schematic_parity=parity, report_only=True), pcb.drc(parity)
    print('ALIKE', say(here) == say(copy), len(here), 'EXCLUDED', sum(m.excluded for m in copy), list((say(here) - say(copy)).items())[:2], list((say(copy) - say(here)).items())[:2])
from google.protobuf.json_format import MessageToDict
one = next(m for m in sorted(copy, key=str) if m.items and not m.excluded and m.severity == RS_ERROR)
print('MARKER', json.dumps({k: v for k, v in MessageToDict(one, preserving_proto_field_name=True).items() if k in ('error_type', 'position', 'items', 'layer')}))
"""


def steps(demo, _):
    with tempfile.TemporaryDirectory(prefix='tf', dir='/tmp') as d, Window(demo, d) as w:
        env = w.env
        parts = kc(env, 'py', script="print('PARTS', *[p.ref for p in pcb.parts() if len(p.pads) == 2 and any(q.net == 'GND' for q in p.pads) and not p.item.locked][:4])").split('PARTS ')[1].split()[:4]
        text = lambda: kc(env, 'py', script=TEXT).split('TEXT ')[1].split()[0]
        owed = lambda: 'OWED True' in kc(env, 'py', script=OWED)
        stale = lambda: 'STALE False' not in kc(env, 'py', script=TRUTH)
        key = lambda k: (w.bed.key(k, 'PCB Editor'), time.sleep(1.5))
        kc(env, 'refill')
        before, number = text(), int(kc(env, 'py', script=TEXT).split('STEPS ')[1].split()[0])
        said = kc(env, 'py', script='\n'.join(MOVE % (p, 0.3) + '\n' + OWED for p in parts[:3]))
        check('no fill between the blocks of a script', said.count('OWED True') == 3, said)
        check('but one at its end', not owed() and not stale())
        after, steps = text(), int(kc(env, 'py', script=TEXT).split('STEPS ')[1].split()[0])
        check('which is no undo step of its own', after != before and steps == number + 3, f'{number} {steps}')
        kc(env, 'undo')
        check('undo of all blocks: the board is as it was', not owed() and text() == before)
        kc(env, 'redo')
        check('redo: as after them', not owed() and text() == after)
        key('ctrl+z')
        check('undo by the person: it is known that fills are owed', owed())
        # As long as there is something to redo no teardrop comes or goes: then `outdated` may find, and say, that others are needed
        check('and they are made for who asks', (not stale() or PREPARE) and not owed())
        key('ctrl+y')
        check('redo by the person: as after the script', not owed() and text() == after)
        for _ in range(3):
            key('ctrl+z')
        check('undo of all by the person: as it was', not owed() and text() == before)
        for _ in range(3):
            key('ctrl+y')
        check('and redo', not owed() and text() == after)
        kc(env, 'undo', '--block')
        check('undo of the last block: filled for the others', not owed() and (not stale() or PREPARE))
        kc(env, 'redo')
        check('and what was undone can be redone', not owed() and text() == after)
        said = kc(env, 'py', script='\n'.join(MOVE % (p, -0.3) + f'\npcb.routing(pcb.part({p!r}).pads[0].net)\n' + OWED for p in parts[:2]))
        check('a script that asks what is connected has the zones filled for it', said.count('OWED False') == 2, said)
        kc(env, 'py', script=MOVE % (parts[0], 0.3) + "\nimport os; os.kill(os.getpid(), 9)", code=-signal.SIGKILL)
        check('a killed script leaves it known that fills are owed', owed())
        check('and the next one that asks has them made', not stale() and not owed())

        # The person turns a part between two blocks
        where = "p = pcb.part(%r)\nprint('AT', p.at, p.angle)" % parts[3]
        was = kc(env, 'py', script=where).split('AT ')[1].splitlines()[0]
        p = subprocess.Popen([KC, 'py'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True)
        p.stdin.write(f"pcb.api.clear_selection(); pcb.api.add_to_selection([pcb.part({parts[3]!r}).item])\n" + MOVE % (parts[0], 0.3) + "\nprint('NOW', flush=True)\nimport time; time.sleep(4)\n" + MOVE % (parts[1], 0.3))
        p.stdin.close()
        while 'NOW' not in p.stdout.readline():
            pass
        w.bed.key('r', 'PCB Editor')
        p.wait()
        now = kc(env, 'py', script=where).split('AT ')[1].splitlines()[0]
        check("the person's edit between two blocks stays, and all is filled", p.returncode == 0 and now != was and not owed() and not stale(), f'{was} {now}')

        def while_filled_aside(script, do):
            """Runs a script, and what the person does once the KiCad that fills a copy for it is there"""
            p = subprocess.Popen([KC, 'py'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, text=True)
            p.stdin.write(script)
            p.stdin.close()
            while p.poll() is None and subprocess.run(['pgrep', '-f', 'kicad-cli api-server'], stdout=subprocess.DEVNULL).returncode:
                time.sleep(0.05)
            there = p.poll() is None
            do()
            return there, p.wait(), p.stdout.read()

        def drag():
            w.bed.key('m', 'PCB Editor')
            for _ in range(40):
                w.bed.key('Right')
                time.sleep(0.1)
            w.bed.key('Return')
        kc(env, 'refill')
        was, before = kc(env, 'py', script=where).split('AT ')[1].splitlines()[0], text()
        kc(env, 'py', script=f"pcb.api.clear_selection(); pcb.api.add_to_selection([pcb.part({parts[3]!r}).item])")
        there, code, said = while_filled_aside(MOVE % (parts[0], 0.3), drag)
        now = kc(env, 'py', script=where).split('AT ')[1].splitlines()[0]
        # Not `stale`: a zone that the part only comes near to KiCad misses after the person's own move, script or not
        check('the person moves a part while a copy is filled: it stays where they put it, and nothing is owed', there and not code and now != was and not owed(), f'{there} {code} {was} {now} {said}')
        for _ in range(2):
            key('ctrl+z')
        check('and their undo of both brings back what was', not owed() and text() == before)

        said = kc(env, 'py', code=None, script=f'''import kicad_agent.fills; kicad_agent.fills.SHORT = 0
x, y = pcb.part({parts[0]!r}).at
with pcb.edit('Keep-out') as e: e.zone(None, 'B.Cu', [(x - 2, y - 2), (x + 2, y - 2), (x + 2, y + 2), (x - 2, y + 2)], keepout='copper')
''' + OWED)
        check('a new keep-out area is not filled itself, in a copy either, but the zones round it are', 'cannot be filled' not in said and not owed() and not stale() and text() != before, said)
        kc(env, 'undo')
        check('and undone', not owed() and text() == before)

        said = kc(env, 'py', script=CHECKS)
        check('a check of a copy says what one in the window does', said.count('ALIKE True') == 2, said)
        marker = said.split('MARKER ')[1].splitlines()[0]

    def accept(project):
        with open(f'{project}.kicad_pro') as f:
            pro = json.load(f)
        pro['board']['design_settings']['drc_exclusions'] = [{'marker': json.loads(marker), 'comment': 'meant so'}]
        with open(f'{project}.kicad_pro', 'w') as f:
            json.dump(pro, f)
    with tempfile.TemporaryDirectory(prefix='tf', dir='/tmp') as d, Window(demo, d, accept) as w:
        said = kc(w.env, 'py', script=CHECKS)
        check('also of what the person has accepted', said.count('ALIKE True') == 2 and said.count('EXCLUDED 1') == 2, said)


# Of a seed the same edits each time: moves, tracks, vias, copper taken up, zones changed, texts
RANDOM = """
import random
r = random.Random(%d)
import contextlib, io
from kipy.board_types import Track, Via
from kipy.proto.board.board_types_pb2 import ZT_COPPER
parts = [p.ref for p in pcb.parts() if p.pads and not p.item.locked]
for k in range(%d):
    kind = r.choice(['move', 'move', 'track', 'via', 'unroute', 'zone', 'text', 'turn', 'remove'])
    ref, dx, dy, a = r.choice(parts), r.uniform(-2, 2), r.uniform(-2, 2), r.random()
    try:
        with pcb.edit(f'{k} {kind} {ref}') as e:
            q = pcb.part(ref).pads[0]
            if kind == 'move': e.move(ref, by=(round(dx, 2), round(dy, 2)), stubs=a < 0.3)
            elif kind == 'turn': e.move(ref, angle=90)
            elif kind == 'track' and q.net: e.track(q.at, (round(q.at[0] + 3 * dx, 2), round(q.at[1] + 3 * dy, 2)), net=q.net, layer='B.Cu' if a < 0.5 else 'F.Cu')
            elif kind == 'via' and q.net: e.via(at=(round(q.at[0] + 5 * dx, 2), round(q.at[1] + 5 * dy, 2)), net=q.net if a < 0.5 else 'GND')
            elif kind == 'unroute' and q.net and q.net != 'GND': e.unroute(q.net)
            elif kind == 'remove': e.remove(sorted(pcb.api.get_vias(), key=lambda v: (v.position.x, v.position.y))[int(a * 5)])
            elif kind == 'text': e.note('T', (q.at[0] + dx, q.at[1] + dy))
            elif kind == 'zone':
                z = sorted((z for z in pcb.api.get_zones() if z.proto.type == ZT_COPPER), key=lambda z: z.id.value)[0]
                z.clearance = round(100000 * (1 + 5 * a)); e.update(z)
    except Problem as error:
        print('Problem:', error)
"""
EACH = """from kicad_agent.fills import Fills
Fills.changes_copper = staticmethod(lambda command: False)  # as KiCad does it by itself
Fills._beside = lambda self, *what: self.ask(*what)
"""


def random_(demo, seeds, kind=Headless):
    for seed in seeds:
        found = {}
        for way in ('each', 'end'):
            with tempfile.TemporaryDirectory(prefix='tf', dir='/tmp') as d, kind(demo, d) as h:
                if kind is Window or PREPARE:  # where only what an edit touches is filled, either way, and nothing is proven: so both begin with all filled. That makes teardrops, too
                    kc(h.env, 'refill')
                script, t = RANDOM % (seed, 12), time.time()
                said = kc(h.env, 'py', script=EACH * (way == 'each') + script)
                t = time.time() - t
                if kind is Window:
                    check(f'seed {seed}: nothing owed at the end', 'OWED False' in kc(h.env, 'py', script=OWED))
                    if PREPARE and way == 'each':  # KiCad by itself judges by the old fill which teardrops a zone spares
                        kc(h.env, 'refill')
                    elif PREPARE:
                        check(f'seed {seed}: and a fill of a copy finds nothing else', 'STALE False' in kc(h.env, 'py', script=TRUTH))
                elif way == 'each':
                    kc(h.env, 'refill')
                else:
                    check(f'seed {seed}: proven at the end', proven(h.env))
                    again = kc(h.env, 'py', script=AGAIN)
                    check(f'seed {seed}: and another fill changes nothing', 'SAME True' in again, again)
                content = kc(h.env, 'py', script=CONTENT)
                found[way] = re.sub(r', at [-\d., ]+( \.\.\.)?', '', said), json.loads(content.split('CONTENT ')[1].splitlines()[0]), t
        a, b = found['each'], found['end']
        check(f'seed {seed}: the same said', a[0] == b[0], f'\n{a[0]}\n---\n{b[0]}')
        for n, what in enumerate(('tracks and vias, their nets', 'nets of pads')):
            check(f'seed {seed}: the same {what} ({len(a[1][n])})', a[1][n] == b[1][n], str([x for x in a[1][n] if x not in b[1][n]][:5] + ['|'] + [x for x in b[1][n] if x not in a[1][n]][:5]))
        check(f'seed {seed}: the same teardrops ({len(a[1][3])})', a[1][3] == b[1][3], str([x for x in a[1][3] if x not in b[1][3]][:5] + ['|'] + [x for x in b[1][3] if x not in a[1][3]][:5]))
        far = [(x, y) for x, y in zip(a[1][2], b[1][2]) if x[:2] != y[:2] or any(abs(p - q) > 0.01 + 1e-6 * abs(p) for p, q in zip(x[2], y[2]))]
        check(f'seed {seed}: the same copper ({len(a[1][2])} by net and layer), {a[2]:.1f} s and {b[2]:.1f} s', len(a[1][2]) == len(b[1][2]) and not far, str(far[:3]))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('parts', nargs='*', default=[])
    p.add_argument('--demo', default='openair-max/One-Air-Max')
    p.add_argument('--seeds', default='1:3')
    p.add_argument('--teardrops', action='store_true')
    a = p.parse_args()
    if a.teardrops:
        PREPARE.append(with_teardrops)
    first, _, last = a.seeds.partition(':')
    for part in a.parts or ['headless', 'window', 'steps', 'random', 'random-window']:
        print(f'== {part}', flush=True)
        {'headless': headless, 'window': window, 'steps': steps, 'random': random_, 'random-window': lambda *a: random_(*a, Window)}[part](a.demo, range(int(first), int(last or first) + 1))
    print(f'{len(failed)} wrong' if failed else 'all well')
    sys.exit(bool(failed))
