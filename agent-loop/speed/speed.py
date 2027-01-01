#!/usr/bin/env python3
"""How long the everyday commands of `kc` take, and whether they still say the same: one yardstick to hold ideas against.

    speed.py run OUT.json [--tree DIR] [--build dist/NAME] [--demos small,middle,large] [--ops read,edit] [--repeat 3] [--cpus 16-27] [--window | --here]
    speed.py table BEFORE.json [AFTER.json]

run: on the build host (`build/host`), each demo in a container of its own on 4 CPUs of --cpus, KiCad without a window; --here: on this machine, one after
the other; --window: in a KiCad with its windows on a virtual display that saves by itself, as a person has it. --tree: whose skills/kicad is measured (default: the tree this file is in; as it lies there, recorded or not). table: seconds, and for two
files the ratio and whether the answers are the same.

wall: of the command, the quickest of --repeat (of what takes over a minute once only). python: CPU of `kc` itself; waited: for KiCad's answers; kicad: CPU
of the KiCad with the project open and of all that `kc` started (the KiCad for a copy). MB: the most memory of a process of the command. Of one file
the table also has the requests waited for longest, seconds x how many; `copy:` is what went to a KiCad of our own."""
import argparse
import concurrent.futures
import glob
import hashlib
import json
import os
import shlex
import shutil
import socket as socket_module
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.dirname(os.path.dirname(HERE))
DEMOS = {'small': 'pic_programmer/pic_programmer', 'middle': 'openair-max/One-Air-Max', 'large': 'vme-wren/vme-wren'}
# '@' is 1 and -1 in turn, so that the board is every second time as it was; REFS: small parts of the demo
MOVE = "with pcb.edit('Move') as e: e.move(REFS[0], by=(@0.1, 0))"
OPS = {
    'python': None,
    'help': [['--help']],
    'nothing': [['py']],
    'ping50': [['py', "for _ in range(50): session.client.ping()"]],
    'read': [['parts', 'U1']],
    'nets': [['nets', '*GND*']],
    'edit': [['py', MOVE]],
    'track': [['py', "p, q = pcb.part(REFS[0]).pads[:2]\nwith pcb.edit('Track') as e: e.track(p.at, (p.at[0] + 1, p.at[1] + 1), net=p.net)\n"
                     "with pcb.edit('Away') as e: e.remove([t for t in pcb.api.get_tracks() if t.end == Vector(p.at[0] + 1, p.at[1] + 1)])"]],
    'loop': [['py', "for ref in REFS:\n    with pcb.edit('Move ' + ref) as e: e.move(ref, by=(@0.1, 0))"]],
    'check': [['py', MOVE], ['drc']],
    'sync': [['sync', '--dry']],
}
PICK = """import json
rows = [p for p in pcb.parts() if len(p.pads) == 2 and p.ref.rstrip('0123456789') in ('C', 'R') and not p.item.locked]
front = [p for p in rows if p.side == 'front']
rows = front if len(front) >= 20 else rows
print('REFS ' + json.dumps([p.ref for p in rows[::max(1, len(rows) // 20)][:20]]))"""
VECTOR = "from kipy.geometry import Vector2\nVector = lambda x, y: Vector2.from_xy(round(x * 1e6), round(y * 1e6))\n"


def ran(command, text=None, **kw):
    """(wall, CPU, MB, what it said, exit code) of a command and all that it started and waited for"""
    with tempfile.TemporaryFile('w+') as said, tempfile.TemporaryFile('w+') as given:
        given.write(text or '')
        given.seek(0)
        t = time.perf_counter()
        p = subprocess.Popen(command, stdin=given, stdout=said, stderr=subprocess.STDOUT, **kw)
        _, status, use = os.wait4(p.pid, 0)
        wall = time.perf_counter() - t
        p.returncode = os.waitstatus_to_exitcode(status)
        said.seek(0)
        return wall, use.ru_utime + use.ru_stime, use.ru_maxrss / 1024, said.read(), p.returncode


def cpu_of(pid):
    with open(f'/proc/{pid}/stat') as f:
        fields = f.read().rpartition(')')[2].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')


def measure(name, ops, repeat, tree, demos, window=False):
    """Runs in the container (or here): {op: {wall, kc, kicad, mb, answers, all}} of one demo"""
    kc, found = f'{tree}/skills/kicad/scripts/kc', {}
    with tempfile.TemporaryDirectory(prefix='sp', dir='/tmp') as d:
        source, t, bed = f'{demos}/{DEMOS[name]}', time.time(), None
        env = {k: v for k, v in os.environ.items() if not k.startswith(('KICAD_API', 'KC_', 'CLAUDE'))}
        if window:
            os.environ |= {'KICAD_BEDS': f'{d}/b', 'KICAD_BED_AUTOSAVE': '1'}
            sys.path.insert(0, os.path.dirname(HERE))
            from bed import Bed
            bed = Bed.up(source + '.kicad_pro', 'b')
            env = bed.env() | {'KICAD_PROJECT': bed.project.removesuffix('.kicad_pro')}
        else:
            shutil.copytree(os.path.dirname(source), f'{d}/p')
            os.mkdir(f'{d}/t')
            env |= {'TMPDIR': f'{d}/t', 'KICAD_PROJECT': f'{d}/p/{os.path.basename(source)}'}

        def step(command, refs, sign):
            script = command[1].replace('REFS', 'refs').replace('@', '' if sign > 0 else '-') if len(command) > 1 and command[0] == 'py' else None
            if script:
                script = VECTOR + f'refs = {json.dumps(refs)}\n' + script
            x = ran([kc, *(command[:1] if script else command)], script, env=env | {'KC_TIMES': f'{d}/times', 'PYTHONPATH': f'{HERE}/hook'})
            with open(f'{d}/times') as f:
                own = json.loads(f.read())
            os.remove(f'{d}/times')
            return *x, own

        def must(command, text=None):
            *_, said, code = ran([kc, *command], text, env=env)
            if code:
                sys.exit(f'{name}: kc {" ".join(command)}: {said}')
            return said
        try:
            must(['start', *['--convert'] * (not window)])
            socket, = glob.glob(f"{env['TMPDIR']}/kicad/a*.sock")
            with socket_module.socket(socket_module.AF_UNIX) as s:
                s.connect(socket)
                pid = struct.unpack('3i', s.getsockopt(socket_module.SOL_SOCKET, socket_module.SO_PEERCRED, 12))[0]
            refs = json.loads(must(['py'], PICK).rpartition('REFS ')[2])
            print(f'{name}: open after {time.time() - t:.0f} s, parts {" ".join(refs)}', flush=True)
            for op in ops:
                runs, n = [], 0
                while n < repeat and (n < 2 or runs[-1]['wall'] < 60) or n == 0:
                    if op == 'python':
                        x = ran([f'{tree}/skills/kicad/.venv/bin/python', '-c', 'pass'])
                        did, used = [(*x, {'python': x[1], 'waits': {}})], 0
                    else:
                        before = cpu_of(pid)
                        did = [step(c, refs, 1 if n % 2 == 0 else -1) for c in OPS[op]]
                        used = cpu_of(pid) - before
                    own, waits = sum(x[5]['python'] for x in did), {}
                    for name_, (t, k) in (w for x in did for w in x[5]['waits'].items()):
                        waits[name_] = [waits.get(name_, [0, 0])[0] + t, waits.get(name_, [0, 0])[1] + k]
                    runs.append(dict(wall=sum(x[0] for x in did), python=own, waited=sum(t for t, _ in waits.values()), kicad=used + sum(x[1] for x in did) - own, mb=max(x[2] for x in did), waits=waits,
                                     answer='\n'.join(x[3] for x in did).replace(d, 'DIR'), codes=[x[4] for x in did]))
                    n += 1
                    if n == 1 and runs[0]['wall'] > 60:  # once, but put back what it moved
                        if op in ('edit', 'loop', 'check'):
                            step(OPS[op][0], refs, -1)
                        break
                else:
                    if n % 2 and op in ('edit', 'loop', 'check'):
                        step(OPS[op][0], refs, -1)
                best = min(runs, key=lambda r: r['wall'])
                found[op] = {k: best[k] for k in ('wall', 'python', 'waited', 'kicad', 'mb', 'waits')} | {'answers': [r['answer'] for r in runs], 'codes': [r['codes'] for r in runs], 'all': [r['wall'] for r in runs]}
                print(f'{name} {op}: {best["wall"]:.2f} s', flush=True)
            with open(f'/proc/{pid}/status') as f:
                found['kicad MB'] = next(int(l.split()[1]) / 1024 for l in f if l.startswith('VmHWM'))
        finally:
            bed.down() if bed else ran([kc, 'stop', '--discard'], env=env)
    return found


def main_folder():
    """Where the things are that git does not have: the Python environment, KiCad's demos, the build host's name"""
    return os.path.dirname(subprocess.run(['git', '-C', HERE, 'rev-parse', '--path-format=absolute', '--git-common-dir'], check=True, capture_output=True, text=True).stdout.strip())


def cpu_list(text):
    return [n for part in text.split(',') for a, _, b in [part.partition('-')] for n in range(int(a), int(b or a) + 1)]


def on_host(a, main, commands, each=4, folders=(), options=''):
    """{name: its RESULT} of these commands, each in a container of its own on `each` of a.cpus. folders: [(where, name there, path)] they see besides"""
    host, base, run = open(f'{main}/build/host').read().strip(), 'work/projects/lovely-kicad-agent-build/speed', f'{int(time.time())}-{os.getpid()}'
    build, venv = os.path.realpath(a.build), f'{main}/skills/kicad/.venv'
    prefix, uv = open(f'{build}/.prefix').read().strip().rstrip('/'), os.path.dirname(os.path.dirname(os.readlink(f'{venv}/bin/python')))
    libraries = os.environ.get('KICAD_LIBRARY_DATA') or '/usr/share/kicad-nightly'
    ssh = ['ssh', '-o', 'ConnectTimeout=20', '-o', 'ServerAliveInterval=15', host]
    tag = 'lovely-kicad-test:' + hashlib.sha256(open(f'{TREE}/build/ctl/Dockerfile.test', 'rb').read()).hexdigest()[:12]
    store = subprocess.run([*ssh, f'mkdir -p {base}/{run} && docker image inspect {tag} > /dev/null && ls -t {base}/../test/store'], check=True, capture_output=True, text=True).stdout.split()
    mounts = []

    def put(where, there, path, kind, below='', *options):
        """Our own copies, writable: Python keeps what it compiled beside them, as at home. Linked to those of all.sh where these are the same"""
        last = [f'--link-dest=../../test/store/{x}{below}' for x in store if x.startswith(kind + '-')][:1]
        subprocess.run(['rsync', '-az', '--delete', f'--rsync-path=flock {base}/lock rsync', '--exclude=__pycache__', *options, *last, f'{path}/', f'{host}:{base}/{there}/'], check=True)
        mounts.append(f'-v $HOME/{base}/{there}:{where}')
    try:
        short = lambda p: hashlib.sha1(p.encode()).hexdigest()[:8]
        put('/r', run, a.tree, 'tests', '', '--include=/skills', '--include=/skills/kicad', '--exclude=/skills/kicad/.venv', '--include=/skills/kicad/**', '--exclude=*')
        subprocess.run(['rsync', '-azR', '--exclude=__pycache__', *(f'{TREE}/./agent-loop/{x}' for x in ('speed', 'bed.py', 'bed_control.py')), f'{host}:{base}/{run}/'], check=True)  # this one, whatever the tree has
        put('/r/skills/kicad/.venv', 'venv', venv, 'venv')
        put(uv, 'python', os.path.realpath(uv), 'python')
        put('/demos', 'demos', f'{main}/kicad/demos', 'tree', '/demos')
        put(prefix, f'build-{short(build)}', build, 'build')
        put(libraries, 'libraries', libraries, 'libraries')
        for where, there, path in folders:
            put(where, f'{run}-{there}', path, there, '', '--exclude=.history', '--exclude=*.lck')
        cpus = cpu_list(a.cpus)

        def one(k, name):
            mine = ','.join(map(str, cpus[each * k % len(cpus):][:each]))
            inside = f'mkdir -p $HOME && {commands[name]}'
            command = f'docker run --rm --init --name kicad-speed-{run}-{name} --cpuset-cpus {mine} --shm-size 1g --user $(id -u):$(id -g) -e HOME=/tmp/home -e LANG=C.UTF-8 ' \
                      f'-e KICAD_AGENT_PREFIX={prefix} {options} {" ".join(mounts)} {tag} bash -c {shlex.quote(inside)}'
            p = subprocess.Popen([*ssh, command], stdout=subprocess.PIPE, text=True)
            for line in p.stdout:
                if line.startswith('RESULT '):
                    return json.loads(line[7:])
                print(line, end='', flush=True)
            sys.exit(f'{name}: no result (container kicad-speed-{run}-{name}, ended with {p.wait()})')
        with concurrent.futures.ThreadPoolExecutor(max(1, len(cpus) // each)) as pool:
            return dict(zip(commands, pool.map(one, range(len(commands)), commands)))
    finally:
        subprocess.run([*ssh, f'docker ps -aq --filter name=^kicad-speed-{run}- | xargs -r docker rm -f > /dev/null; rm -rf {base}/{run} {base}/{run}-*'])


def table(before, after=None):
    a = json.load(open(before))
    b = json.load(open(after)) if after else None
    head = ''.join(f'{x:>8}' for x in ('wall', 'python', 'waited', 'kicad')) + f'{"MB":>6}'
    print(f'{"":17}{head}' + (f'  |{head}{"times":>8}  answers' if b else ''))
    row = lambda x: ''.join(f'{x[k]:8.2f}' for k in ('wall', 'python', 'waited', 'kicad')) + f'{x["mb"]:6.0f}'
    for demo, ops in a.items():
        for op, x in ops.items():
            y = b and b.get(demo, {}).get(op)
            if isinstance(x, float):
                print(f'{demo + " " + op:17}{x:38.0f}' + (f'  |{y:38.0f}' if y else ''))
            elif y:
                n = min(len(x['answers']), len(y['answers']))
                print(f'{demo + " " + op:17}{row(x)}  |{row(y)}{x["wall"] / y["wall"]:8.1f}  {"same" if x["answers"][:n] == y["answers"][:n] else "OTHERS"}')
            else:
                print(f'{demo + " " + op:17}{row(x)}' + ('  ' + ', '.join(f'{k} {t:.2f} x{n}' for k, (t, n) in sorted(x['waits'].items(), key=lambda w: -w[1][0])[:4]) if not after else ''))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    of = p.add_subparsers(dest='do', required=True)
    run, inside, show = of.add_parser('run'), of.add_parser('inside'), of.add_parser('table')
    run.add_argument('out')
    inside.add_argument('demo')
    for q in run, inside:
        q.add_argument('--ops', type=lambda s: s.split(','), default=[*OPS], help=', '.join(OPS))
        q.add_argument('--repeat', type=int, default=3)
        q.add_argument('--tree', default=TREE)
        q.add_argument('--window', action='store_true')
    run.add_argument('--build')
    run.add_argument('--demos', type=lambda s: s.split(','), default=[*DEMOS])
    run.add_argument('--cpus', default='16-27', help='of the build host')
    run.add_argument('--here', action='store_true')
    show.add_argument('before')
    show.add_argument('after', nargs='?')
    a = p.parse_args()
    if a.do == 'table':
        return table(a.before, a.after)
    if a.do == 'inside':
        print('RESULT ' + json.dumps(measure(a.demo, a.ops, a.repeat, a.tree, '/demos', a.window)), flush=True)
        return
    main = main_folder()
    a.build = a.build or f'{main}/dist/lovely-kicad'
    if a.here:
        os.environ.setdefault('KICAD_AGENT_PYTHON', f'{main}/skills/kicad/.venv/bin/python')
        os.environ['KICAD_AGENT_PREFIX'] = os.path.realpath(a.build)
        found = {d: measure(d, a.ops, a.repeat, a.tree, f'{main}/kicad/demos', a.window) for d in a.demos}
    else:
        more = f'--ops {",".join(a.ops)} --repeat {a.repeat} --tree /r{" --window" * a.window}'
        found = on_host(a, main, {d: f'python3 /r/agent-loop/speed/speed.py inside {d} {more}' for d in a.demos})
    with open(a.out, 'w') as f:
        json.dump(found, f, indent=1)
    table(a.out)


if __name__ == '__main__':
    main()
