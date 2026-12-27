"""What agent-loop/remote_review.sh computes of a board, in its container on the build host. /project: the folder of the clone (read only), /drops.txt,
/commit, /r: the skills; everything goes to /out, with index.md first to read. Each step has a log and a copy of the project of its own; steps run
side by side, and one that fails doesn't stop the others. Python's standard library only."""
import concurrent.futures
import glob
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

OUT, FOLDER = '/out', os.environ['REVIEW_FOLDER']
KC, KR, KP = (f'/r/skills/{s}/scripts/{c}' for s, c in (('kicad', 'kc'), ('kicad-review', 'kr'), ('kicad-physics', 'kp')))
CLI = os.environ['KICAD_AGENT_PREFIX'] + '/bin/kicad-cli'
CPUS = len(os.sched_getaffinity(0))
LIMIT = 3600   # seconds a command may take
started = time.time()


class Failed(Exception):
    pass


class Step:
    """`run(...)` runs a command, its output to the step's log, and gives it; `project` is a copy that it may do with as it likes"""

    def __init__(self, name):
        self.name, self.t, self.log = name, time.time(), f'{OUT}/log/{name}.log'
        self.tmp = f'/tmp/steps/{name}'
        os.makedirs(self.tmp + '/tmp')
        self.env = dict(os.environ, TMPDIR=self.tmp + '/tmp')
        self.on = False

    def copy(self):
        shutil.copytree(f'/project/{FOLDER}', f'{self.tmp}/{FOLDER}')
        for d, _, files in os.walk(self.tmp):
            for f in files:
                if f.startswith('~') and f.endswith('.lck'):
                    os.remove(f'{d}/{f}')
        self.project = f'{self.tmp}/{FOLDER}/{PROJECT}'

    def run(self, *command, fine=(0,), ran=None):
        """fine: the exit codes of a command that did its work; `ran`: or with this in its output, whatever its code"""
        with open(self.log, 'a') as log:
            log.write(f'$ {shlex.join(command)}\n')
            log.flush()
            begin = log.tell()
            p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=self.env, cwd=self.tmp, start_new_session=True)
            late = threading.Timer(LIMIT, lambda: os.killpg(p.pid, signal.SIGKILL))
            late.start()
            p.wait()
            late.cancel()
            with open(self.log, errors='replace') as f:
                f.seek(begin)
                out = f.read()
            log.seek(0, os.SEEK_END)
            log.write(f'(exit {p.returncode})\n\n')
        if p.returncode not in fine and not (ran and re.search(ran, out)):
            last = [l for l in out.strip().split('\n') if l.strip()] or ['no output']
            raise Failed(f'{os.path.basename(command[0])} {command[3] if len(command) > 3 and command[1] == "-p" else command[1]}: ' +
                         (f'ended after {LIMIT} s' if p.returncode == -signal.SIGKILL else f'exit {p.returncode}: {last[-1].strip()[:300]}'))
        return out

    def kicad(self):
        self.copy()
        self.on = True
        self.run(KC, '-p', self.project, 'start')

    def kc(self, *a, **o):
        return self.run(KC, '-p', self.project, *a, **o)

    def end(self):
        if self.on:
            subprocess.run([KC, '-p', self.project, 'stop', '--discard'], env=self.env, capture_output=True, timeout=60)


def line(text, pattern):
    return next((l.strip() for l in text.split('\n') if re.search(pattern, l)), '')


def collection(s):
    s.kicad()
    os.makedirs(f'{OUT}/review', exist_ok=True)
    out = s.run(KR, '-p', s.project, 'read', '--json', f'{OUT}/review/design.json')
    for f in glob.glob(f'{s.tmp}/tmp/kicad-review/*/*.txt'):
        shutil.copy(f, f'{OUT}/review/')
    with open(f'{OUT}/review/read.txt', 'w') as f:
        f.write(out)
    count = dict(re.findall(r'^(FAULTS|ODD):.*\((\d+)\)$', out, re.M))
    return f'{count.get("FAULTS", "?")} faults, {count.get("ODD", "?")} odd: review/read.txt, then design.txt and numbers.txt there'


def erc(s):
    s.kicad()
    return line(s.kc('erc', '--all', fine=(0,), ran=r'(?m)^ERC: '), '^ERC: ')


def drc(s):
    s.kicad()
    return line(s.kc('drc', '--parity', '--all', fine=(0,), ran=r'(?m)^DRC: '), '^DRC: ')


def board(s):
    """The board as a file, which impedance and drops are computed from: no KiCad for each of them"""
    s.kicad()
    s.kc('py', '/r/skills/kicad-physics/scripts/kicad_physics/dump.py', '/tmp/board.json')
    return 'the board as a file, for impedance and drops'


def impedance(s):
    os.makedirs(f'{OUT}/impedance', exist_ok=True)
    said = []
    for name, nets in (('targets', []), ('all', ['*'])):   # what the project's classes ask for; then every net, measured without a target too
        out = s.run(KP, 'impedance', *nets, '--board', '/tmp/board.json', '--all', '--long', '--jobs', str(CPUS), '-o', f'{OUT}/impedance/{name}.png')
        with open(f'{OUT}/impedance/{name}.txt', 'w') as f:
            f.write(out)
        if head := line(out, '^kp impedance: '):
            rows = re.search(r'^Other problems, worst first:\n(.*)', out, re.M)
            targets = [l for l in out.split('\n') if l.startswith(('Target', 'On target'))]
            said.append(f'{name}: {head.split(": ", 2)[2]}. ' + ' '.join(targets)[:500] + (f'. The worst of the rest: {rows[1].strip()[3:203]}' if rows else ''))
        else:
            said.append(f'{name}: ' + line(out, '^No net class').split(' Ask ')[0])
    return '; '.join(said)


def drop(net, options, wanted, name):
    def work(s):
        os.makedirs(f'{OUT}/drops', exist_ok=True)
        out = s.run(KP, 'drop', net, *options, '--board', '/tmp/board.json', '-o', f'{OUT}/drops/{name}.png')
        with open(f'{OUT}/drops/{name}.txt', 'w') as f:
            f.write(out)
        loads = [(float(mv), pads, err) for pads, mv, err in re.findall(r'^  (\S+) \([\d.]+ A\): ([\d.]+) mV ±([\d.]+)', out, re.M)]
        if not loads:
            raise Failed('no drop in the answer: ' + out.strip().split('\n')[-1][:200])
        mv, pads, err = max(loads)
        limit = re.search(r'<\s*([\d.]+)\s*mV', wanted)
        verdict = '' if not limit else ': **OVER**' if mv > float(limit[1]) else ': holds'
        source = options[options.index('--source') + 1]
        doubt = '; ' + l + ' (`--long` in its line goes on)' if (l := line(out, r'^NOT RESOLVED')) else ''
        return f'{net} from {source}: most {mv:.1f} mV ±{err} at {pads}' + (f'; wanted {wanted}{verdict}' if wanted else '') + doubt
    return work


def plots(s):
    s.copy()
    pcb = s.project.replace('.kicad_pro', '.kicad_pcb')
    layers = re.findall(r'^\t\t\(\d+ "([^"]+\.Cu)"', open(pcb, errors='replace').read(400_000), re.M)
    if not layers:
        raise Failed('no copper layers in the file')
    os.makedirs(f'{OUT}/plots', exist_ok=True)
    s.run(CLI, 'pcb', 'export', 'pdf', '--mode-multipage', '-l', ','.join(layers), '--cl', 'Edge.Cuts', '--scale', '0', '-o', f'{OUT}/plots/copper.pdf', pcb)
    s.run('pdftoppm', '-png', '-r', '300', f'{OUT}/plots/copper.pdf', f'{OUT}/plots/page')
    pages = sorted(glob.glob(f'{OUT}/plots/page-*.png'))
    if len(pages) != len(layers):
        raise Failed(f'{len(pages)} pages for {len(layers)} layers')
    for n, (page, layer) in enumerate(zip(pages, layers), 1):
        os.rename(page, f'{OUT}/plots/{n}-{layer}.png')
    return f'{len(layers)} copper layers: plots/copper.pdf, a page each, and as PNG'


def three_d(s):
    s.kicad()
    os.makedirs(f'{OUT}/3d', exist_ok=True)
    lost = []
    for side in ('top', 'bottom', 'front', 'back', 'left', 'right'):
        try:
            s.kc('look', '--3d', '--all', '--side', side, '--width', '2000', '-o', f'{OUT}/3d/{side}.png')
        except Failed as e:
            lost.append(f'{side}: {e}')
    if lost:
        raise Failed('; '.join(lost))
    return '3d/: top, bottom and the four edges'


def outside():
    """What the project's files name that lies outside its folder, which was not fetched"""
    found = set()
    for f in glob.glob(f'/project/{glob.escape(FOLDER)}/**/*', recursive=True):
        if os.path.isfile(f) and (f.endswith('-lib-table') or f.endswith(('.kicad_pcb', '.kicad_pro', '.kicad_sch'))):
            found |= set(re.findall(r'\$\{KIPRJMOD\}/(\.\./[^"\s)]*)', open(f, errors='replace').read()))
    return sorted(found)


def work(name, does, after=None):
    if after:
        after.result()
    s = Step(name)
    try:
        said, good = does(s), True
    except Exception as e:   # told in the index, first of all; the others go on
        said, good = (str(e) if isinstance(e, Failed) else f'{type(e).__name__}: {e}'), False
    try:
        s.end()
    except Exception:
        pass
    took = time.time() - s.t
    shutil.rmtree(s.tmp, ignore_errors=True)
    print(f'{"ran   " if good else "FAILED"} {name}  {took:.0f} s  {said[:160]}', flush=True)
    return name, good, took, said


def read_drops():
    """[(net, options, what is wanted)] of the lines `NET OPTIONS... # WANTED`"""
    out = []
    for text in open('/drops.txt'):
        command, _, wanted = text.partition('#')
        if command.strip():
            net, *options = shlex.split(command)
            out.append((net, options, wanted.strip()))
    return out


found = sorted(glob.glob(f'/project/{glob.escape(FOLDER)}/*.kicad_pro'))
if len(found) != 1:
    sys.exit(f'FAILED: {len(found)} projects in {FOLDER}: {", ".join(map(os.path.basename, found)) or "none"}')
PROJECT = os.path.basename(found[0])
drops = read_drops()
with concurrent.futures.ThreadPoolExecutor(CPUS) as pool:
    first = pool.submit(work, 'board', board)
    jobs = [first, *(pool.submit(work, n, f) for n, f in (('collection', collection), ('drc', drc), ('erc', erc), ('plots', plots), ('3d', three_d)))]
    jobs.append(pool.submit(work, 'impedance', impedance, first))
    for k, (net, options, wanted) in enumerate(drops, 1):
        name = f'drop-{k:02}-{re.sub(r"[^A-Za-z0-9_.+-]", "_", net)}'
        jobs.append(pool.submit(work, name, drop(net, options, wanted, name), first))
    results = [j.result() for j in jobs]

sha, when, title = (open('/commit').read().split('\n') + ['', ''])[:3]
version = subprocess.run([CLI, 'version'], capture_output=True, text=True).stdout.strip()
bad = [r for r in results if not r[1]]
cell = lambda t: t.replace('|', '\\|').replace('\n', ' ')
lines = [f'# {FOLDER}/{PROJECT}', '',
         f'{len(bad)} of {len(results)} steps FAILED' if bad else f'All {len(results)} steps ran', '',
         *(f'- **FAILED {name}**: {cell(said)} (log/{name}.log)' for name, _, _, said in bad), *[''] * bool(bad),
         f'- Repository: {os.environ["REVIEW_URL"]}, commit {sha} of {when}: {title}',
         f'- KiCad {version}; skills {os.environ.get("REVIEW_SKILLS", "?")}',
         f'- {time.time() - started:.0f} s on {CPUS} CPUs. "Ran" means that a step did its work, not that the board is right.',
         *([f'- Only this folder was fetched. Its files name others outside, which were not there (libraries, 3D models): {", ".join(outside()[:12])}'] if outside() else []), '',
         '| Step | | s | Result |', '|---|---|---|---|', *(f'| {name} | {"ran" if good else "FAILED"} | {took:.0f} | {cell(said)} |' for name, good, took, said in results), '',
         'Each step\'s whole output: log/STEP.log.', '']
with open(f'{OUT}/index.md', 'w') as f:
    f.write('\n'.join(lines))
with open(f'{OUT}/index.json', 'w') as f:
    json.dump({'commit': sha, 'steps': [dict(zip(('name', 'ran', 'seconds', 'said'), r)) for r in results]}, f, indent=1)
sys.exit(1 if bad else 0)
