#!/usr/bin/python3
"""`kc route --apply` beside a person, in a KiCad with a window on a display of its own (agent-loop/bed.py): what they change between the
plan and the board, and while it goes there. Each time the plan is on the board and their change too, or nothing is done and the answer
says why. Some four minutes. Ends with 1 if something failed.

    KICAD_AGENT_PREFIX=dist/NAME test_apply.py [CASE ...]       # without a name: all
    KICAD_AGENT_PREFIX=dist/NAME test_apply.py --large PROJECT  # how long KiCad stands still, for all of a board's tracks"""
import math
import os
import re
import subprocess
import sys
import threading
import time

LOOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, f'{LOOP}/kicad')
from support import ApiError, bed, failed, note, ok, part, same  # noqa: E402  first: it finds kipy

from changes import contents  # noqa: E402
from race import TITLE, Race  # noqa: E402
from windows import PCB, window  # noqa: E402
from kipy.board_types import Group, Track  # noqa: E402
from kipy.geometry import Vector2  # noqa: E402

DEMO = f'{bed.REPO}/kicad/demos/pic_programmer/pic_programmer.kicad_pro'
NETS = ['/CLOCK-RB6', '/DATA-RB7']
MM = 1000000


def kc(w, *arguments):
    """(exit code, what it told)"""
    done = subprocess.run([bed.SKILL, '-p', w.project, *arguments], env=w.env(), capture_output=True, text=True, cwd=w.dir)
    return done.returncode, done.stdout + done.stderr


def planned(w, *arguments):
    """The number of a new plan"""
    code, out = kc(w, 'route', *arguments, '--seconds', '4')
    m = re.search(r'^plan (\d+):', out, re.M)
    if code or not m:
        raise RuntimeError(f'no plan: {out}')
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
        spots = [(min(math.hypot(x - p.x, y - p.y) for p in pads), x, y, t) for t in plan_of(w, number) for k in range(1, 10)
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


def plan_of(w, number):
    """The new tracks and vias of a plan, from its own files"""
    from kipy.proto.common.commands import editor_commands_pb2
    from kipy.proto.board import board_types_pb2
    root = next(d for d, _, files in os.walk(f'{w.dir}/tmp') if os.path.basename(d) == number and 'plan.json' in files)
    with open(f'{root}/edits.pb', 'rb') as f:
        out = []
        for i in editor_commands_pb2.ApplyEdits.FromString(f.read()).as_read[1].items:
            t = board_types_pb2.Track()
            if i.Unpack(t):
                out.append(Track(t))
        return out


def beside_a_person(only):
    with window(DEMO, PCB) as w:
        r = Person(w)
        r.eyes.remove_items(r.of(*NETS))
        r.eyes.refill_zones()
        base = r.now()
        plan, again = planned(w, 'CLOCK-RB6', 'DATA-RB7'), planned(w, 'VCC', '--again')
        same('the plans changed nothing', base, r.now())

        def there(n=plan):
            return {t.id.value for t in plan_of(w, n)} <= {t.id.value for t in r.eyes.get_tracks()}

        def back(steps):
            r.undo(steps)
            same('  undone, all is as before', base, r.now())

        def goes(what, person=None, n=plan, steps=1):
            """The plan goes on the board, with what the person did"""
            if person:
                person()
            theirs = r.now()
            code, out = kc(w, 'route', '--apply', n)
            ok(f'{what}: on the board', not code and there(n) and 'as the plan said' in out and 'NOT AS' not in out, out)
            code, out = kc(w, 'undo')
            ok('  `kc undo` takes it back', not code and theirs == r.now(), out)
            r.undo(redo=True)
            ok('  the person can redo it', there(n))
            back(steps + 1 if person else 1)

        def refused(what, person, why, n=plan, steps=1):
            """Nothing is done, and the answer says why"""
            person()
            theirs = r.now()
            ok(f'{what}: the change is there', theirs != base)
            code, out = kc(w, 'route', '--apply', n)
            ok(f'{what}: refused, and why', code and 'nothing done' in out and re.search(why, out), out)
            note(' / '.join(line for line in out.splitlines() if line.startswith(('kc:', '  '))))
            same('  the board has the person\'s change and nothing else', theirs, r.now())
            back(steps)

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
            ok('nothing changed since: on the board', not code and there() and 'as the plan said' in out, out)
            code, out = kc(w, 'route', '--apply', plan)
            ok('  a second time: refused', code and 'already' in out, out)
            back(1)

        def far_away():
            goes('a change elsewhere', r.far_away)

        def takes_up():
            goes('a plan that takes up tracks', r.far_away, again)

        def part_moved():
            refused('a part moved', r.moves_part, r'CLOCK-RB6')

        def drawn_across():
            refused('a track across a planned one', lambda: r.draws_across(w, plan), r'track of GND .* in the way')

        def pad_deleted():
            refused('a pad deleted', r.deletes_pad, r'CLOCK-RB6')

        def net_renamed():
            refused('a net renamed', r.renames_net, r'no more|CLOCK-RB6')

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
            refused('a track changed that the plan takes up', lambda: r.widen(r.of('VCC')[0]), r'width', again)

        def track_grouped():
            refused('tracks grouped that the plan takes up', lambda: r.group('G', *r.of('VCC')[:2]), r'group', again)

        def checked(runs):
            """Waits until the plan is being tried on the copy"""
            while runs() and not any(name.endswith('.sock') for _, _, names in os.walk(f'{w.dir}/tmp/kicad-route-{os.getuid()}') for name in names):
                time.sleep(0.02)

        def once_while_it_runs():
            def act(runs):
                checked(runs)
                r.far_away()
                ok('the change came before the plan', not there())
            r.widen(r.of('GND')[0]) if r.of('GND') else r.group('H', *r.tracks[:1])
            code, out = meanwhile(act)
            ok('a change while the plan is checked: on the board, with the change', not code and there() and
               r.fresh(r.footprints[0]).value_field.text.value == 'PERSON', out)
            back(3)

        def across_while_it_runs():
            def act(runs):
                checked(runs)
                r.draws_across(w, plan)
                ok('the track came before the plan', not there())
            r.widen(r.of('GND')[0]) if r.of('GND') else r.group('H', *r.tracks[:1])
            code, out = meanwhile(act)
            ok('a track across, drawn while the plan is checked: refused, and why', code and 'nothing done' in out and 'in the way' in out, out)
            ok('  nothing of the plan is there', not there())
            back(2)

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
            ok('  nothing of the plan is there', not there())
            back(steps)

        def any_moment():
            """The track across comes at some moment, before, in or after the plan's: it keeps its net if it was first, else the answer tells"""
            for k in range(8):
                def act(_):
                    nonlocal first
                    time.sleep(0.6 + 0.35 * k)
                    r.draws_across(w, plan)
                    first = not there()
                first = None
                code, out = meanwhile(act)
                good = code and 'nothing done' in out and not there() and r.fresh(r.drawn).net.name == 'GND' if first else there()
                ok(f'a track across after {0.6 + 0.35 * k:.1f} s, {"before the plan: refused" if first else "after the plan"}', good, out)
                back(1 if first else 2)

        def in_the_middle_of_a_move():
            r.select(r.footprints[0])
            w.key('m', TITLE)
            time.sleep(0.5)
            t = time.time()
            code, out = kc(w, 'route', '--apply', plan)
            ok('the person holds a part: refused as busy', code and 'busy' in out, f'{time.time() - t:.0f} s {out}')
            w.key('Escape', TITLE)
            time.sleep(0.5)
            r.eyes.clear_selection()
            same('  nothing changed', base, r.now())

        for case in (nothing_changed, far_away, takes_up, part_moved, drawn_across, pad_deleted, net_renamed, undoes, track_changed, track_grouped,
                     once_while_it_runs, across_while_it_runs, any_moment, all_the_time, in_the_middle_of_a_move):
            if not only or case.__name__ in only:
                part(case)


def standstill(project):
    """All tracks and vias of a board, first removed, go there as one request, as --apply sends it: how long it takes, and how long KiCad
    answers nobody meanwhile"""
    with window(project, PCB) as w:
        b, other = (w.client(300000) for _ in range(2))
        b = b.get_board()
        items = [*b.get_tracks(), *b.get_vias()]
        for count in sorted({min(n, len(items)) for n in (100, 1000, 3000, len(items))}):
            some = items[:count]
            for filled in (False, True):
                b.remove_items(some)
                gaps, going = [], True

                def asks():
                    while going:
                        t = time.time()
                        other.ping()
                        gaps.append(time.time() - t)
                        time.sleep(0.01)
                thread = threading.Thread(target=asks)
                thread.start()
                t = time.time()
                answer = b.apply_edits([b.create_command(some)], 'all', refill_zones=filled)
                took = time.time() - t
                going = False
                thread.join()
                note(f'{count} items{", zones filled" if filled else ""}: {took:.1f} s, KiCad silent for {max(gaps):.1f} s at a time' + (', zones stale' if answer.zones_stale else ''))
                ok(f'{count} items: made', answer.changed, answer.message)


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
                for t in w.titles():
                    if t.startswith('Refill'):
                        seen.append(t)
                        w.key('Escape', t)
                time.sleep(0.03)
        going, seen = True, []
        thread = threading.Thread(target=cancels)
        thread.start()
        code, out = kc(w, 'route', '--apply', plan)
        going = False
        thread.join()
        note(f'windows seen: {sorted(set(seen))}')
        ok('the person cancels the filling: that is told', not code and 'STILL FILLED AS BEFORE' in out, out)
        r.undo()
        same('  undone, all is as before', base, r.now())


if __name__ == '__main__':
    if sys.argv[1:2] == ['--large']:
        part(long_filling, os.path.abspath(sys.argv[2]))
        part(standstill, os.path.abspath(sys.argv[2]))
    else:
        beside_a_person(sys.argv[1:])
    print(f'{len(failed)} failed')
    raise SystemExit(bool(failed))
