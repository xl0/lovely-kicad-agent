#!/usr/bin/python3
"""`kc route --apply` beside a person, in a KiCad with a window on a display of its own (agent-loop/bed.py): what they change between the
plan and the board, and while it goes there. Each time the plan is on the board and their change too, or nothing is done and the answer
says why. Some seven minutes. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_apply.py [CASE ...]       # without a name: all
    KICAD_AGENT_PREFIX=dist/NAME test_apply.py --large PROJECT  # how long KiCad stands still, for all of a board's tracks"""
import collections
import math
import os
import re
import subprocess
import sys
import threading
import time

LOOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, f'{LOOP}/kicad')
from support import Headless, bed, failed, note, ok, part, same  # noqa: E402  first: it finds kipy

from changes import contents  # noqa: E402
from race import TITLE, Race  # noqa: E402
from windows import PCB, window  # noqa: E402
from kipy.board_types import Group, Track, Via, unwrap  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402
from kipy.proto.board import board_routing_rules_pb2 as rr  # noqa: E402
from kipy.proto.board.board_types_pb2 import ZT_TEARDROP  # noqa: E402
from kipy.proto.common.commands import editor_commands_pb2  # noqa: E402

DEMO, HUB, BUS = (f'{bed.REPO}/kicad/demos/{x}.kicad_pro' for x in ('pic_programmer/pic_programmer', 'stickhub/StickHub', 'interf_u/interf_u'))
NETS = ['/CLOCK-RB6', '/DATA-RB7']
CASES = ('nothing_changed', 'far_away', 'takes_up', 'gets_wider', 'teardrops', 'part_moved', 'drawn_across', 'pad_deleted', 'net_renamed', 'undoes', 'track_changed', 'track_grouped',
         'once_while_it_runs', 'across_while_it_runs', 'any_moment', 'all_the_time', 'rules_file_changed', 'person_is_busy')  # of beside_a_person; all.sh has a part for each
MM = 1000000


def kc(w, *arguments):
    """(exit code, what it told)"""
    done = subprocess.run([bed.SKILL, '-p', w.project, *arguments], env=w.env(), capture_output=True, text=True, cwd=w.dir)
    return done.returncode, done.stdout + done.stderr


def planned(w, *arguments):
    """The number of a new plan"""
    code, out = kc(w, 'route', *arguments, '--seconds', '15' if '--match' in arguments else '4')  # the router keeps to them
    m = re.search(r'^plan (\d+):', out, re.M)
    if code or not m:
        raise RuntimeError(f'no plan: {out[-170:]}')
    return m[1]


class Person(Race):
    """Changes the board as another client, or with keys. Each change is one undo step"""

    def of(self, *nets):
        return [t for t in (*self.eyes.get_tracks(), *self.eyes.get_vias()) if t.net.name in nets]

    def pads(self, net):
        """[(footprint, pad)]"""
        return [(f, p) for f in self.eyes.get_footprints() for p in f.definition.pads if p.net.name == net]

    def far_away(self):
        """Something that is in nobody's way"""
        f = self.fresh(self.footprints[0])
        f.value_field.text.value = 'PERSON'
        self.eyes.update_items(f)

    def moves_part(self):
        self.select(self.pads(NETS[0])[0][0])
        self.press('m', *['Right'] * 4, 'Return')
        self.eyes.clear_selection()

    def draws_across(self, w, number):
        """A short track of another net across a planned one, as far from all pads as can be: it touches nothing yet"""
        pads = [p.position for p in self.eyes.get_pads()]
        spots = [(min(math.hypot(x - p.x, y - p.y) for p in pads), x, y, t) for t in plan_of(w, number) if type(t) is Track for k in range(1, 10)
                 for x, y in [(t.start.x + (t.end.x - t.start.x) * k // 10, t.start.y + (t.end.y - t.start.y) * k // 10)]]
        _, x, y, t = max(spots, key=lambda s: s[0])
        d = (0, MM // 2) if abs(t.end.x - t.start.x) > abs(t.end.y - t.start.y) else (MM // 2, 0)
        new = Track()
        new.net, new.layer, new.width = next(n for n in self.eyes.get_nets() if n.name == 'GND'), t.layer, 200000
        new.start, new.end = (Vector2.from_xy(x + s * d[0], y + s * d[1]) for s in (-1, 1))
        self.drawn = self.eyes.create_items(new)[0]

    def deletes_pad(self):
        f, p = self.pads(NETS[0])[0]
        f.definition.items = [i for i in f.definition.items if not hasattr(i, 'id') or i.id.value != p.id.value]
        self.eyes.update_items(f)

    def renames_net(self):
        changed = {}
        for f, p in self.pads(NETS[0]):
            f = changed.setdefault(f.id.value, f)
            for q in f.definition.pads:
                if q.net.name == NETS[0]:
                    net = q.net
                    net.name = '/RENAMED'
                    q.net = net
        self.eyes.update_items(list(changed.values()))

    # What the plans are tried with. `base`: the board without them and without a change of the person's

    def there(self, n):
        lies = lambda x: (x.id.value, x.position.x, x.position.y, x.diameter) if isinstance(x, Via) else (x.id.value, x.start.x, x.start.y, x.end.x, x.end.y, x.width)
        return set(map(lies, plan_of(self.w, n))) <= set(map(lies, (*self.eyes.get_tracks(), *self.eyes.get_vias())))

    def back(self, steps):
        self.undo(steps)
        same('  undone, all is as before', self.base, self.now())

    def goes(self, what, n, person=None):
        """The plan goes on the board, with what the person did. `kc` tells that, once, and nothing of its own"""
        kc(self.w, 'status')  # whatever there is to tell from before
        if person:
            person()
        theirs = self.now()
        code, out = kc(self.w, 'route', '--apply', n)
        ok(f'{what}: on the board', not code and self.there(n) and 'as the plan said' in out and 'NOT AS' not in out, out)
        told = out.partition('meanwhile')[2].partition('(KiCad')[0].partition('\nplan ')[0]
        ok('  what the person did is told, nothing of ours', bool(person) == bool(told) and not re.search("your|kicad-agent|Route|no undo step", told), out)
        out = kc(self.w, 'status')[1]
        ok('  the next command has nothing to tell', 'meanwhile' not in out, out)
        code, out = kc(self.w, 'undo')
        ok('  `kc undo` takes it back, in one step', not code and theirs == self.now() and 'meanwhile' not in out, out)
        self.undo(redo=True)
        ok('  the person can redo it', self.there(n))
        self.back(2 if person else 1)
        out = kc(self.w, 'status')[1]
        note('told after the person redid and undid: ' + ' / '.join(line.strip() for line in out.partition('meanwhile')[2].splitlines()[1:4] if line.startswith('  the')))

    def refused(self, what, n, person, why):
        """Nothing is done, and the answer says why"""
        person()
        theirs = self.now()
        ok(f'{what}: the change is there', theirs != self.base)
        code, out = kc(self.w, 'route', '--apply', n)
        ok(f'{what}: refused, and why', code and 'nothing done' in out and re.search(why, out), out)
        note(' / '.join(line for line in out.splitlines() if line.startswith(('kc:', '  '))))
        same("  the board has the person's change and nothing else", theirs, self.now())
        self.back(1)


def plan_of(w, number):
    """The new tracks, arcs and vias of a plan, from its own files"""
    root = next(d for d, _, files in os.walk(f'{w.dir}/tmp') if os.path.basename(d) == number and 'plan.json' in files)
    with open(f'{root}/edits.pb', 'rb') as f:
        return [unwrap(i) for i in editor_commands_pb2.ApplyEdits.FromString(f.read()).as_read[1].items]


def beside_a_person(only):
    """Single nets, and tracks that are taken up"""
    with window(DEMO, PCB) as w:
        r = Person(w)
        r.eyes.remove_items(r.of(*NETS))
        r.eyes.refill_zones()
        base = r.base = r.now()
        plan, again = planned(w, 'CLOCK-RB6', 'DATA-RB7'), planned(w, 'VCC', '--again')
        same('the plans changed nothing', base, r.now())

        def meanwhile(act):
            """Runs --apply and `act`(whether it still runs) beside it"""
            out = []
            t = threading.Thread(target=lambda: out.extend(kc(w, 'route', '--apply', plan)))
            t.start()
            act(t.is_alive)
            t.join()
            return out

        def nothing_changed():
            code, out = kc(w, 'route', '--apply', plan)
            ok('nothing changed since: on the board', not code and r.there(plan) and 'as the plan said' in out, out)
            code, out = kc(w, 'route', '--apply', plan)
            ok('  a second time: refused', code and 'already' in out, out)
            r.back(1)

        def far_away():
            r.goes('a change elsewhere', plan, r.far_away)

        def takes_up():
            r.goes('a plan that takes up tracks', again, r.far_away)

        def gets_wider():
            out = kc(w, 'widen', 'VCC', '--width', 'VCC=0.9,1.2')[1]
            r.goes('wider tracks', re.search(r'^plan (\d+):', out, re.M)[1], r.far_away)

        def teardrops():
            n = re.search(r'^plan (\d+):', kc(w, 'teardrops')[1], re.M)[1]
            drops = lambda: sum(z.proto.type == ZT_TEARDROP for z in r.eyes.get_zones())
            r.goes('teardrops', n, r.far_away)
            r.moves_part()
            theirs = [(f.id.value, f.position, f.orientation) for f in r.eyes.get_footprints()]
            code, out = kc(w, 'teardrops', '--apply', n)
            ok('teardrops, after a part with pads of the plan was moved: on the board', not code and drops() > 100 and 'as the plan said' in out, out)
            ok('  it stays where it was put, as all others do', theirs == [(f.id.value, f.position, f.orientation) for f in r.eyes.get_footprints()])
            ok('  `kc undo`: none is left', not kc(w, 'undo')[0] and not drops())
            r.back(1)

        def part_moved():
            r.refused('a part moved', plan, r.moves_part, r'CLOCK-RB6')

        def drawn_across():
            r.refused('a track across a planned one', plan, lambda: r.draws_across(w, plan), r'track of GND .* in the way')

        def pad_deleted():
            r.refused('a pad deleted', plan, r.deletes_pad, r'CLOCK-RB6')

        def net_renamed():
            r.refused('a net renamed', plan, r.renames_net, r'no more|CLOCK-RB6')

        def undoes():
            # the last steps are the filling and the removing
            before = r.now()
            r.undo(2)
            ok('the person undoes: the old tracks are back', r.of(*NETS))
            theirs = r.now()
            code, out = kc(w, 'route', '--apply', plan)
            ok('  refused, and why', code and 'nothing done' in out and 'laid meanwhile' in out, out)
            same('  nothing else changed', theirs, r.now())
            r.undo(2, redo=True)
            same('  redone, all is as before', before, r.now())

        def track_changed():
            r.refused('a track changed that the plan takes up', again, lambda: r.widen(r.of('VCC')[0]), r'width')

        def track_grouped():
            r.refused('tracks grouped that the plan takes up', again, lambda: r.group('G', *r.of('VCC')[:2]), r'group')

        def checked(runs):
            """Waits until the plan is being tried on the copy"""
            while runs() and not any(name.endswith('.sock') for _, _, names in os.walk(f'{w.dir}/tmp/kicad-route-{os.getuid()}') for name in names):
                time.sleep(0.02)

        def once_while_it_runs():
            def act(runs):
                checked(runs)
                r.far_away()
                ok('the change came before the plan', not r.there(plan))
            r.widen(r.of('GND')[0]) if r.of('GND') else r.group('H', *r.tracks[:1])
            code, out = meanwhile(act)
            ok('a change while the plan is checked: on the board, with the change', not code and r.there(plan) and
               r.fresh(r.footprints[0]).value_field.text.value == 'PERSON', out)
            r.back(3)

        def across_while_it_runs():
            def act(runs):
                checked(runs)
                r.draws_across(w, plan)
                ok('the track came before the plan', not r.there(plan))
            r.widen(r.of('GND')[0]) if r.of('GND') else r.group('H', *r.tracks[:1])
            code, out = meanwhile(act)
            ok('a track across, drawn while the plan is checked: refused, and why', code and 'nothing done' in out and 'in the way' in out, out)
            ok('  nothing of the plan is there', not r.there(plan))
            r.back(2)

        def all_the_time():
            steps = 0

            def act(runs):
                nonlocal steps
                while runs():
                    t = r.fresh(r.tracks[0])
                    t.locked = not t.locked
                    r.eyes.update_items(t)
                    steps += 1
                    time.sleep(0.4)
            code, out = meanwhile(act)
            ok('changes all the time: refused, and why', code and 'changed again' in out, out)
            ok('  nothing of the plan is there', not r.there(plan))
            r.back(steps)

        def any_moment():
            """The track across comes at some moment, before, in or after the plan's: it keeps its net if it was first, else the answer tells"""
            for k in range(8):
                def act(_):
                    nonlocal first
                    time.sleep(0.6 + 0.35 * k)
                    r.draws_across(w, plan)
                    first = not r.there(plan)
                first = None
                code, out = meanwhile(act)
                good = code and 'nothing done' in out and not r.there(plan) and r.fresh(r.drawn).net.name == 'GND' if first else r.there(plan)
                ok(f'a track across after {0.6 + 0.35 * k:.1f} s, {"before the plan: refused" if first else "after the plan"}', good, out)
                r.back(1 if first else 2)

        def rules_file_changed():
            """An editor or `git` writes the custom rules beside the open board: KiCad's watcher sees it, nobody tells it"""
            path = f'{os.path.splitext(w.project)[0]}.kicad_dru'

            def wide():
                """Whether the table has the rule"""
                table = r.eyes.client.send(rr.GetRoutingRules(board=r.eyes.document), rr.RoutingRules)
                return [s.track_width.min for g in table.groups if NETS[0] in g.nets for s in g.sizes] == [777000]
            def write():
                with open(path, 'w') as f:
                    f.write(f"""(version 1)\n(rule wide (constraint track_width (min 0.777mm) (opt 0.777mm)) (condition "A.NetName == '{NETS[0]}'"))\n""")
            ok('the table is without the rule', not wide())
            first, revision = planned(w, 'CLOCK-RB6'), r.eyes.revision()
            write()
            time.sleep(1.5)
            ok('with unsaved edits KiCad asks the person whose version is to hold, and goes by the old one', not wide() and r.eyes.revision() == revision)
            code, out = kc(w, 'route', '--apply', first)
            ok('  a plan from before: refused, and why', code and 'nothing done' in out and 'width' in out and not r.there(first), out)
            os.remove(path)
            time.sleep(1.5)
            r.eyes.save()
            write()
            t = time.time()
            w.wait(wide, 'the changed rules in the table', 10)
            note(f'in the table after {time.time() - t:.1f} s')
            n = planned(w, 'CLOCK-RB6')
            widths = {i.width for i in plan_of(w, n) if type(i) is Track}
            ok('a plan goes by it', widths == {777000}, widths)
            code, out = kc(w, 'route', '--apply', plan)
            ok('the plan from before: refused, and why', code and 'nothing done' in out and 'width' in out, out)
            ok('  nothing of it is there', not r.there(plan))
            code, out = kc(w, 'route', '--apply', n)
            ok('the new one: on the board', not code and r.there(n), out)
            r.back(1)
            r.eyes.save()
            os.remove(path)
            w.wait(lambda: not wide(), 'the rules without the file', 10)

        def person_is_busy():
            """While they hold a part or draw a track, KiCad refuses, and `kc` waits for them 10 s"""
            def holds():
                r.select(r.footprints[0])
                w.key('m', TITLE)

            def draws():
                w.click(960, 600, TITLE)
                w.key('x', TITLE)

            for what, begins, begun in ('holds a part', holds, 'a move begun'), ('draws a track', draws, 'a track begun'):
                def ends():
                    for _ in range(3):  # the track, the tool, the selection
                        w.key('Escape', TITLE)
                        time.sleep(0.3)
                    r.eyes.clear_selection()
                begins()
                time.sleep(0.7)
                r.eyes.client.send(rr.GetRoutingRules(board=r.eyes.document), rr.RoutingRules)
                end = time.time() + 5  # their click and key take a moment on a busy machine
                while begun not in (told := r.eyes.get_view().busy_with) and time.time() < end:
                    time.sleep(0.1)
                ok(f'the person {what}: reading goes on, and KiCad says what they have begun', begun in told, told)
                t = time.time()
                code, out = kc(w, 'route', '--apply', plan)
                ok('  --apply: refused, in plain words', code and f'KiCad is busy: the PCB editor has {begun}' in out and 'nothing was changed' in out and 'Traceback' not in out, out)
                note(f'after {time.time() - t:.0f} s: {out.strip()}')
                ends()
                same('  nothing changed', base, r.now())
                r.eyes.client.send(rr.GetRoutingRules(board=r.eyes.document), rr.RoutingRules)
                begins()
                timer = threading.Timer(4, ends)
                timer.start()
                code, out = kc(w, 'route', '--apply', plan)
                timer.join()
                ok('  they are done after 4 s: `kc` has waited, and the plan is on the board', not code and r.there(plan), out)
                r.back(1)

        cases = locals()
        for case in CASES:
            if not only or case in only:
                part(cases[case])


def pairs_and_meanders():
    """Pairs with vias, which take up those that are there; nets drawn out to one length, on a board that is bare otherwise"""
    for what, demo, kind, lines in (('pairs', HUB, 'Via', ('U5D?', 'U1D?', '--again', '--pairs')), ('meanders', BUS, 'ArcTrack', ('/D?', '--match', '/D?=1'))):
        with window(demo, PCB) as w:
            r = Person(w)
            if what == 'meanders':
                r.eyes.remove_items([*r.eyes.get_tracks(), *r.eyes.get_vias()])
            r.eyes.refill_zones()
            r.base = r.now()
            n = planned(w, *lines)
            same('the plan changed nothing', r.base, r.now())
            kinds = collections.Counter(type(i).__name__ for i in plan_of(w, n))
            ok(f'{what}: the plan has them', kinds[kind], kinds)
            part(r.goes, f'{what}, nothing changed since', n)
            part(r.goes, f'{what}, and a change elsewhere', n, r.far_away)
            part(r.refused, f'{what}: a track across', n, lambda: r.draws_across(w, n), r'track of GND .* in the way|crossing|clearance|short')
            if what == 'pairs':
                taken = next(t for t in r.of('/U5D+') if type(t) is Track)
                part(r.refused, f'{what}: a track changed that is taken up', n, lambda: r.widen(taken), r'width')
            kc(w, 'route', '--apply', n)
            r.back(1)
            out = kc(w, 'status')[1]
            ok('that the person has undone it is told', re.search(r"the person undid your 'Route .*plan", out), out)


def standstill(project):
    """Tracks and vias of a board, first removed, go there as one request, as --apply sends it: how long KiCad answers nobody meanwhile. Beside it
    how long the same takes on a copy without a window, and only the filling there: what a forecast can be made of"""
    with window(project, PCB) as w, Headless(project, 'board') as h:
        b, other, c = w.client(300000).get_board(), w.client(300000), h.kicad.get_board()
        every = [*b.get_tracks(), *b.get_vias()]
        for count in 100, 1000, 3000, 3000:
            some, silent, times = every[:count], [], []
            for board in b, c:
                board.remove_items_by_id([i.id for i in some])
                board.refill_zones(max_poll_seconds=300)
            going = True

            def asks():
                while going:
                    t = time.time()
                    other.ping()
                    silent.append(time.time() - t)
                    time.sleep(0.01)
            thread = threading.Thread(target=asks)
            thread.start()
            answers = []
            for board in b, c:
                t = time.time()
                answers.append(board.apply_edits([board.create_command(some)], 'all', refill_zones=True))
                times.append(time.time() - t)
                if board is b:
                    going = False
                    thread.join()
            t = time.time()
            c.refill_zones(max_poll_seconds=300, poll_interval_seconds=0.05)
            note(f'{len(some)} items: {times[0]:.1f} s, KiCad silent for {max(silent):.1f} s at a time. A copy: {times[1]:.1f} s, only filled {time.time() - t:.1f} s. '
                 f'Load {os.getloadavg()[0]:.0f}')
            ok(f'{len(some)} items: made', all(a.changed for a in answers), [a.message for a in answers])


def long_filling(project):
    """A plan on a board whose zones take seconds: that is said before, about as long as it is; and the person cancels the filling"""
    with window(project, PCB) as w:
        r = Person(w)
        poured = {z.net.name for z in r.eyes.get_zones() if z.net}
        pads = [p.net.name for p in r.eyes.get_pads()]
        nets = sorted({n for n in pads if pads.count(n) == 2 and n not in poured and not n.endswith(('+', '-', 'P', 'N')) and 'unconnected' not in n and r.of(n)})[:12]
        r.eyes.remove_items(r.of(*nets))
        r.eyes.refill_zones()
        base = r.now()
        plan = planned(w, *nets)
        for what in 'at once', 'tried on a copy first':
            t = time.time()
            code, out = kc(w, 'route', '--apply', plan)
            said, was = re.search(r'stand still for some (\d+) s', out), re.search(r'on the board, in ([\d.]+) s', out)
            ok(f'{what}: on the board', not code and was, out)
            note(f'{time.time() - t:.1f} s in all; said {said and said[1]} s, was {was and was[1]} s')
            r.undo()
            same('  undone, all is as before', base, r.now())

        def cancels():
            while going:
                w.key('Escape', 'PCB Editor')
                time.sleep(0.1)
        going = True
        thread = threading.Thread(target=cancels)
        thread.start()
        code, out = kc(w, 'route', '--apply', plan)
        going = False
        thread.join()
        ok('the person cancels the filling: that is told', not code and 'STILL FILLED AS BEFORE' in out, out)
        r.undo()
        same('  undone, all is as before', base, r.now())


if __name__ == '__main__':
    if sys.argv[1:2] == ['--large']:
        part(long_filling, os.path.abspath(sys.argv[2]))
        part(standstill, os.path.abspath(sys.argv[2]))
    else:
        if sys.argv[1:] != ['pairs_and_meanders']:
            part(beside_a_person, sys.argv[1:])
        if len(sys.argv) == 1 or 'pairs_and_meanders' in sys.argv:
            part(pairs_and_meanders)
    print(f'{len(failed)} failed')
    raise SystemExit(bool(failed))
