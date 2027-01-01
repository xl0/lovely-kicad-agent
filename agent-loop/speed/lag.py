#!/usr/bin/env python3
"""For how long does a person's KiCad window stand still while an agent works in it? One yardstick, as speed.py is for how long the agent waits.

    lag.py run OUT.json PROJECT.kicad_pro [--tree DIR] [--build dist/NAME] [--steps loop,drc] [--cpus 16-23] [--here]
    lag.py table BEFORE.json [AFTER.json]

run: on the build host (`build/host`), in a container on --cpus (as many as a person's computer has); --here: on this machine. PROJECT is copied into a bed: both
editors open, saving by themselves, as a person has them. Each step is a command of `kc` or a few (`STEPS`), on small parts of that very board.

Beside them two that ask nothing of KiCad but what a window owes a person:
  hand    the pointer goes to and fro over the board: how long until the cross is drawn where it is
  loop    _NET_WM_PING, as a window manager asks whether a window hangs: how long until it is answered. It is also answered in the middle of a fill
          that shows its progress, when the window takes nothing from the hand
A wait over 0.1 s is a gap. Each belongs to what KiCad was asked for in that time (the request that covers most of it; `itself`: none, such as saving).
table: for each step its seconds, and of the hand's gaps how many are over 0.1, 0.5 and 2 s, and the longest; then the gaps by cause."""
import argparse
import collections
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import speed  # noqa: E402

LIMITS = 0.1, 0.5, 2
MOVE = "with pcb.edit('Move') as e: e.move(REFS[0], by=(@0.1, 0))"
AWAY = "with pcb.edit('Away') as e: e.remove([i for i in (*pcb.api.get_tracks(), *pcb.api.get_vias()) if i.id.value in old])"
# '@' and REFS as in speed.py. What a step changes, the next one of the same name puts back
STEPS = {
    'rest': [['sleep']],
    'read': [['parts', 'U1'], ['nets', '*GND*'], ['py', 'print(len(pcb.parts()), len(pcb.api.get_tracks()), len(pcb.api.get_zones()))']],
    'text': [['py', "with pcb.edit('Text') as e: e.note('lag', pcb.part(REFS[0]).at)"]],
    'edit': [['py', MOVE], ['py', MOVE.replace('@', '-@')]],
    'loop': [['py', "for ref in REFS[:5]:\n    with pcb.edit('Move ' + ref) as e: e.move(ref, by=(@0.1, 0))\nfor ref in REFS[:5]:\n    with pcb.edit('Back ' + ref) as e: e.move(ref, by=(-@0.1, 0))"]],
    'asks': [['py', "for ref in REFS[:3]:\n    with pcb.edit('Move ' + ref) as e: e.move(ref, by=(@0.1, 0))\n    print(pcb.routing(pcb.part(ref).pads[0].net)['groups'])"]],
    'undo': [['undo']],
    'look': [['look', 'REFS0']],
    'drc': [['drc']],
    'edit-drc': [['py', MOVE], ['drc']],
    'sync': [['sync', '--dry']],
    'update': [['py', "with sch.edit('Text') as e: e.set(REFS[0], lag='@1')"], ['sync']],
    'route': [['route', 'NET0']],
    'widen': [['widen', 'NET0']],
    'place': [['place', 'REFS0']],
    'teardrops': [['teardrops'], ['teardrops', '--apply', '1'], ['undo']],
}


def person(display, out, x, y):
    """Runs beside: writes a line for each answer, [kind, asked, seconds]"""
    from Xlib import X, Xatom, display as displays
    from Xlib.ext import xtest
    from Xlib.protocol import event
    d, side = displays.Display(display), 24
    root, n = d.screen().root, 0
    ping, protocols = d.intern_atom('_NET_WM_PING'), d.intern_atom('WM_PROTOCOLS')
    root.change_attributes(event_mask=X.SubstructureNotifyMask)
    clients = root.get_full_property(d.intern_atom('_NET_CLIENT_LIST'), Xatom.WINDOW).value
    named = lambda w: (w.get_full_property(d.intern_atom('_NET_WM_NAME'), 0) or type('', (), {'value': b''})).value.decode(errors='replace')
    window = next(w for w in (d.create_resource_object('window', i) for i in clients) if 'PCB Editor' in named(w))
    look = lambda at: root.get_image(at[0] - side // 2, at[1] - side // 2, side, side, X.ZPixmap, 0xffffffff).data
    places = [(x, y), (x + 90, y + 50)]
    with open(out, 'w', buffering=1) as f:
        asked = waits = None
        moved, before = None, None
        hand_from = ping_from = again = nudge = 0
        while True:
            now = time.time()
            if moved and (now - moved > 0.004) and look(places[n % 2]) != before:
                f.write(json.dumps(['hand', moved, time.time() - moved]) + '\n')
                moved, hand_from = None, now + 0.03
            elif moved and now > again:  # a hand goes on moving: a window that takes nothing now has dropped the move
                nudge, again = not nudge, now + 0.05
                xtest.fake_input(d, X.MotionNotify, x=places[n % 2][0] + nudge, y=places[n % 2][1])
                d.sync()
            if not moved and now > hand_from:
                n += 1
                before = look(places[n % 2])
                xtest.fake_input(d, X.MotionNotify, x=places[n % 2][0], y=places[n % 2][1])
                d.sync()
                moved = time.time()
                again = moved + 0.05
            while d.pending_events():
                e = d.next_event()
                if e.type == X.ClientMessage and e.client_type == protocols and e.data[1][0] == ping and waits and e.data[1][1] == waits:
                    f.write(json.dumps(['loop', asked, time.time() - asked]) + '\n')
                    waits, ping_from = None, now + 0.03
            if not waits and now > ping_from:
                asked, waits = now, int(now * 1000) % 2 ** 31
                window.send_event(event.ClientMessage(window=window, client_type=protocols, data=(32, [ping, waits, window.id, 0, 0])))
                d.sync()
            time.sleep(0.004)


def measure(project, steps, tree):
    """In the container (or here): {step: {seconds, hand, loop, requests, said}}"""
    os.environ['KICAD_BED_AUTOSAVE'] = '1'
    with tempfile.TemporaryDirectory(prefix='lag', dir='/tmp') as d:
        os.environ['KICAD_BEDS'] = f'{d}/b'
        from bed import Bed
        bed, hand, found = Bed.up(project, 'b'), None, {}
        try:
            env = bed.env() | {'KICAD_PROJECT': bed.project.removesuffix('.kicad_pro'), 'PYTHONPATH': f'{HERE}/hook', 'KC_TIMES': f'{d}/times', 'KC_REQUESTS': f'{d}/requests'}
            kc = lambda command, text=None: speed.ran([f'{tree}/skills/kicad/scripts/kc', *command], text, env=env)
            kc(['status'])
            refs = json.loads(kc(['py'], speed.PICK)[3].rpartition('REFS ')[2])
            net = kc(['py'], f'print("NET", next(p.net for p in pcb.part({refs[0]!r}).pads if p.net != "GND"))')[3].rpartition('NET ')[2].strip()
            bed.place('PCB Editor', 0, 0, 1900, 1040)
            time.sleep(5)
            hand = subprocess.Popen([sys.executable, __file__, 'person', bed.display, f'{d}/person', '900', '520'])
            time.sleep(1)
            for n, name in enumerate(steps):
                open(f'{d}/requests', 'w').close()
                begun, said = time.time(), []
                for command in STEPS[name.split('#')[0]]:
                    if command == ['sleep']:
                        time.sleep(10)
                        continue
                    script = None
                    if command[0] == 'py':
                        sign = '-' if steps[:n].count(name) % 2 else ''
                        script, command = f'refs = {json.dumps(refs)}\n' + command[1].replace('REFS', 'refs').replace('@', sign or '+').replace('-+', '-').replace('--', ''), ['py']
                    said.append(kc([{'REFS0': refs[0], 'NET0': net}.get(c, c) for c in command], script)[3])
                seconds = time.time() - begun
                time.sleep(4)  # what KiCad does afterwards, such as saving
                if hand.poll() is not None:
                    sys.exit('the person is gone')
                end, waits = time.time(), []
                while sum(t + s > end for _, t, s in waits) < 2:  # a wait is told only when it is over
                    time.sleep(0.2)
                    with open(f'{d}/person') as f:
                        waits = [json.loads(l) for l in f if l.endswith('\n')]
                waits = [w for w in waits if begun <= w[1] < end]
                with open(f'{d}/requests') as f:
                    asked = [r for r in map(json.loads, f) if not r[0].startswith('copy:')]
                x = found[name + '#' * (name in found) + str(n) * (name in found)] = dict(seconds=seconds, requests=asked, said=[s.replace(d, 'DIR') for s in said], begun=begun)
                for kind in 'hand', 'loop':
                    x[kind] = [[t, s, cause(t, t + s, asked)] for k, t, s in waits if k == kind and s > LIMITS[0]]
                    x[kind + ' median'] = sorted(s for k, _, s in waits if k == kind)[sum(k == kind for k, *_ in waits) // 2] if any(k == kind for k, *_ in waits) else None
                print(f'{name}: {seconds:.1f} s; the hand waited {numbers(x["hand"])}; the loop {numbers(x["loop"])}', flush=True)
                if 'Traceback' in ''.join(said) or os.environ.get('LAG_SAID'):
                    print(*said, sep='\n', flush=True)
            bed.shot(f'{d}/end.png')
        finally:
            if hand:
                hand.send_signal(signal.SIGKILL)
            if os.environ.get('LAG_LOG'):
                print(open(f'{bed.dir}/kicad.log', errors='replace').read(), flush=True)
            bed.down()
    return found


def cause(a, b, requests):
    """The request that KiCad was at for most of this time, `itself` if for most of it there was none. It does one at a time: of several that wait it is the first"""
    shares, at = collections.Counter(), a
    for name, begun, ended in sorted(requests, key=lambda r: r[1]):
        shares[name] += max(0, min(b, ended) - max(at, begun))
        at = max(at, min(b, ended))
    return max(shares, key=shares.get) if sum(shares.values()) > (b - a) / 2 else 'itself'


def numbers(gaps):
    return ''.join(f'{sum(s > l for _, s, _ in gaps):5}' for l in LIMITS) + f'{max((s for _, s, _ in gaps), default=0):7.2f}{sum(s for _, s, _ in gaps):7.1f}'


def table(before, after=None):
    files = [json.load(open(f)) for f in (before, after) if f]
    head = ''.join(f'{">" + str(l):>5}' for l in LIMITS) + f'{"longest":>7}{"sum":>7}'
    print(f'{"the hand":24}' + '  |'.join(f'{"seconds":>8} {head}' for _ in files))
    for step in files[0]:
        print(f'{step:24}' + '  |'.join(f'{f[step]["seconds"]:8.1f} {numbers(f[step]["hand"])}' for f in files if step in f))
    for kind in 'hand', 'loop':
        by = [collections.defaultdict(list) for _ in files]
        for f, b in zip(files, by):
            for x in f.values():
                for gap in x[kind]:
                    b[gap[2]].append(gap)
        print(f'\n{kind + " by cause":24}' + '  |'.join(f'{"":8} {head}' for _ in files))
        for c in sorted(set().union(*by), key=lambda c: -sum(s for b in by for _, s, _ in b[c])):
            print(f'{c:24}' + '  |'.join(f'{"":8} {numbers(b[c])}' for b in by))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    of = p.add_subparsers(dest='do', required=True)
    run, inside, show, hand = (of.add_parser(x) for x in ('run', 'inside', 'table', 'person'))
    run.add_argument('out')
    for q in run, inside:
        q.add_argument('project')
        q.add_argument('--steps', type=lambda s: s.split(','), default=[*STEPS], help=', '.join(STEPS))
        q.add_argument('--tree', default=speed.TREE)
    run.add_argument('--build')
    run.add_argument('--cpus', default='16-23', help='of the build host')
    run.add_argument('--here', action='store_true')
    show.add_argument('before')
    show.add_argument('after', nargs='?')
    for x in 'display', 'out', 'x', 'y':
        hand.add_argument(x, type=int if x in 'xy' else str)
    a = p.parse_args()
    if a.do == 'table':
        return table(a.before, a.after)
    if a.do == 'person':
        return person(a.display, a.out, a.x, a.y)
    if a.do == 'inside':
        print('RESULT ' + json.dumps(measure(a.project, a.steps, a.tree)), flush=True)
        return
    main = speed.main_folder()
    a.build = os.path.realpath(a.build or f'{main}/dist/lovely-kicad')
    if a.here:
        os.environ['KICAD_AGENT_PREFIX'] = a.build
        os.environ.setdefault('KICAD_AGENT_PYTHON', f'{main}/skills/kicad/.venv/bin/python')
        found = measure(os.path.realpath(a.project), a.steps, a.tree)
    else:
        folder, name = os.path.split(os.path.realpath(a.project))
        say = ' '.join(f'-e {k}=1' for k in ('LAG_SAID', 'LAG_LOG') if os.environ.get(k))
        found, = speed.on_host(a, main, {name.removesuffix('.kicad_pro'): f'python3 /r/agent-loop/speed/lag.py inside /p/{os.path.basename(folder)}/{name} --steps {",".join(a.steps)} --tree /r'},
                               len(speed.cpu_list(a.cpus)), [(f'/p/{os.path.basename(folder)}', 'project', folder)], say).values()
    with open(a.out, 'w') as f:
        json.dump(found, f, indent=1)
    table(a.out)


if __name__ == '__main__':
    main()
