"""kv: pictures of a KiCad board, rendered in Blender."""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

from . import blender, glb, looks

HERE = os.path.dirname(os.path.realpath(__file__))
KC = os.environ.get('KICAD_KC') or os.path.normpath(os.path.join(HERE, '../../../kicad/scripts/kc'))
SHOTS = {  # azimuth: degrees round the board from its near edge; elevation: above it; fov: of the lens; seen from the side it shows
    'angle': dict(side='top', azimuth=-28, elevation=42, fov=20),
    'top': dict(side='top', azimuth=0, elevation=90, fov=0),
    'bottom': dict(side='bottom', azimuth=-28, elevation=42, fov=20),
    'close': dict(side=None, azimuth=-28, elevation=34, fov=20),
}
FILL = {'whole': .86, 'refs': .62, 'box': 1.}
TRIAL, FINAL = dict(samples=48, width=1500, map=4096), dict(samples=200, width=2800, map=8192)
p = argparse.ArgumentParser(prog='kv', description=__doc__, epilog='Trials first; --final when the person likes what they see.')
p.add_argument('what', nargs='*', metavar='SHOT|REF', help="angle, top, bottom, close (what is busiest); without any all four. Anything else is a part: one close-up around all that are named. "
               '`kv where`: the Blender it takes; `kv colours REF...`: the colours of parts, for --part')
p.add_argument('-p', '--project', help="as kc's: any file of the project or its directory; or a .glb that KiCad wrote")
p.add_argument('--area', help='a close-up of x1,y1,x2,y2: mm, as `kc look` tells and takes them')
p.add_argument('--side', choices=('top', 'bottom'), help='of a close-up; by itself: where the parts are')
p.add_argument('--final', action='store_true', help=f'{FINAL["samples"]} samples, {FINAL["width"]} pixels wide; else {TRIAL["samples"]} and {TRIAL["width"]}')
p.add_argument('-o', '--out', help='folder for the pictures, or for a single one its file, .png; by itself a folder of its own in the temporary folder')
p.add_argument('--name', help='of the file, without .png; of several pictures what their names begin with')
g = p.add_argument_group('the board')
g.add_argument('--mask', help=f'solder mask: {", ".join(looks.MASKS)}, or #rrggbb. By itself as in the stackup')
g.add_argument('--silk', help='silkscreen: white, black or #rrggbb')
g.add_argument('--finish', choices=[*looks.FINISHES], help='of the bare copper; by itself as in the stackup, gold if it names none')
g.add_argument('--part', action='append', default=[], metavar='REF=WHAT', help="another look for a part, or for all like 'J*'. WHAT: "
               f"{', '.join(looks.KINDS)}, {', '.join(looks.NAMES)}, #rrggbb, or hide. It goes to the colour that covers most of the part; REF.2 is the second one (`kv colours REF`)")
g.add_argument('--dnp', action='store_true', help='show parts marked "do not populate", too')
g.add_argument('--fresh', action='store_true', help="have KiCad make the GLB anew, though the board hasn't changed")
g = p.add_argument_group('the picture')
g.add_argument('--background', default='#e9ebee', help='#rrggbb, white, black, or none: transparent, with the shadow')
g.add_argument('--turn', type=float, help=f'degrees round the board: 0 from its near edge, negative from the left (now {SHOTS["angle"]["azimuth"]})')
g.add_argument('--tilt', type=float, help=f'degrees above it, 10 to 90 = straight from above (now {SHOTS["angle"]["elevation"]}, close-ups {SHOTS["close"]["elevation"]})')
g.add_argument('--fill', type=float, help=f'how much of the width (or height) is taken by the board (now {FILL["whole"]}), or in a close-up by the parts named (now {FILL["refs"]}), '
               f'by the area or busiest place (now {FILL["box"]:g})')
g.add_argument('--size', help='WIDTH or WIDTHxHEIGHT in pixels; the height fits the board by itself')
g.add_argument('--light', type=float, default=1., help='brighter or darker: 1')
g.add_argument('--shadow', type=float, default=.6, help='how dark: 0 (none) to 1, now 0.6')
g.add_argument('--blur', type=float, default=1., help='of what is behind and before a close-up: 1; 0: all sharp')
g.add_argument('--samples', type=int)
g.add_argument('--cpu', action='store_true', help='without a graphics card: minutes a picture, on all processors')
g.add_argument('--blend', action='store_true', help='keep the scene of each picture as a .blend, to go on by hand')


class Wrong(Exception):
    pass


def kc(project, *arguments):
    done = subprocess.run([KC, *(['-p', project] if project else []), *arguments], capture_output=True, text=True)
    if done.returncode:
        raise Wrong(f'kc: {(done.stderr or done.stdout).strip()}')
    return done.stdout.strip()


def board(a, say):
    """The GLB to take and what is known of the board: that of the open project, made anew if it isn't the same board as last time; or a file"""
    if a.project and a.project.endswith('.glb'):
        path = os.path.abspath(a.project)
        if not os.path.exists(path):
            raise Wrong(f'{path}: not there')
        tree, _ = glb.read(path)
        newer = glb.older_than(path, tree)
        when = lambda t: time.strftime('%Y-%m-%d %H:%M', time.localtime(t))
        if newer:
            say(f'WARNING: OLD GLB: {newer} was written {when(os.path.getmtime(newer))}, the GLB made {when(glb.made(path, tree))}: the picture may show another board. '
                '`-p PROJECT` takes the board as it is')
        say('from a file, so not known: finish of the copper, parts not to populate, missing 3D models')
        return path, {'finish': None, 'dnp': [], 'places': {}}, folder(a, path)
    if not os.path.exists(KC):
        raise Wrong(f'the kicad skill is not beside this one ({KC}; or $KICAD_KC): give a .glb with -p')
    with tempfile.TemporaryDirectory() as tmp:
        kc(a.project, 'py', os.path.join(HERE, 'facts.py'), f'{tmp}/facts.json')
        with open(f'{tmp}/facts.json') as f:
            facts = json.load(f)
        out = folder(a, facts['project'])
        keep = work(facts['project'])
        path = os.path.join(keep, f'{facts["key"]}.glb')
        if a.fresh or not os.path.exists(path):
            told = kc(a.project, 'export', 'glb', '--variant', facts['variant'], '--out', tmp).splitlines()
            made = next(line for line in told if line.endswith('.glb'))
            for old in os.listdir(keep):  # of boards as they were
                if re.fullmatch(r'\w{16}\.(glb|txt)', old):
                    os.remove(os.path.join(keep, old))
            with open(path[:-4] + '.txt', 'w') as f:
                f.write('\n'.join(line for line in told if line != made and not line.startswith('design variant')))
            shutil.move(made, path)
        else:
            say('the board is as it was: the GLB of last time serves')
    with open(path[:-4] + '.txt') as f:
        for line in filter(None, f.read().splitlines()):
            say(line)
    return path, facts, out


def work(project):
    path = os.path.realpath(project)
    d = os.path.join(tempfile.gettempdir(), 'kicad-render', f'{os.path.basename(path).removesuffix(".glb")}-{hashlib.sha1(path.encode()).hexdigest()[:6]}')
    os.makedirs(d, exist_ok=True)
    return d


def folder(a, project):
    d = os.path.abspath(os.path.dirname(a.out) or '.' if a.out.endswith('.png') else a.out) if a.out else work(project)
    os.makedirs(d, exist_ok=True)
    return d


def numbers(text, count, what):
    try:
        found = [float(v) for v in text.split(',')]
    except ValueError:
        found = []
    if len(found) != count:
        raise Wrong(f'{what}: {count} numbers with commas between them, not {text!r}')
    return found


def called(refs):
    """A file name out of references: all of them, or how many more there are"""
    clean = [re.sub(r'[^\w.+-]', '_', r) for r in refs]
    return '-'.join(clean) if len(refs) <= 6 else '-'.join(clean[:5]) + f'-and-{len(refs) - 5}-more'


def shots(a):
    """The shots asked for, as scene.py takes them"""
    names = list(dict.fromkeys(w for w in a.what if w in SHOTS))
    refs = [w for w in a.what if w not in SHOTS]
    asked = [dict(SHOTS[n], name=n) for n in names] or ([] if refs or a.area else [dict(SHOTS[n], name=n) for n in SHOTS])
    if refs:
        asked.append(dict(SHOTS['close'], name=called(refs), refs=refs))
    if a.area:
        x1, y1, x2, y2 = numbers(a.area, 4, '--area')
        x1, x2, y1, y2 = min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)
        if x2 - x1 < 1 or y2 - y1 < 1:
            raise Wrong('--area: at least 1 mm each way')
        asked.append(dict(SHOTS['close'], name=f'area-{x1:g}-{y1:g}', box=[x1, -y2, x2, -y1], side=a.side or 'top'))
    width, height = (FINAL if a.final else TRIAL)['width'], None
    if a.size:
        found = re.fullmatch(r'(\d+)(?:x(\d+))?', a.size)
        if not found or not all(100 <= int(v) <= 16000 for v in found.groups() if v):
            raise Wrong('--size: WIDTH or WIDTHxHEIGHT, 100 to 16000 pixels')
        width, height = int(found[1]), found[2] and int(found[2])
    if a.tilt is not None and not 10 <= a.tilt <= 90:
        raise Wrong('--tilt: 10 to 90 degrees')
    if a.fill is not None and not .2 <= a.fill <= 1:
        raise Wrong('--fill: 0.2 to 1')
    for s in asked:
        close = s['name'] not in ('angle', 'top', 'bottom')
        if s['name'] != 'top':
            s['elevation'] = s['elevation'] if a.tilt is None else a.tilt
            s['azimuth'] = a.turn if a.turn is not None else s['azimuth'] if s['elevation'] < 89.9 else 0
        if close and a.side:
            s['side'] = a.side
        s.update(size=[width, height], margin=(1 - (a.fill or FILL['refs' if 'refs' in s else 'box' if close else 'whole'])) / 2, tight=a.fill is not None, blur=a.blur if close else 0, close=close)
    if a.out and a.out.endswith('.png'):
        if len(asked) > 1 or a.name:
            raise Wrong('-o FILE.png is for a single picture' + ', and names it already' * bool(a.name) + ': else a folder, and --name')
        asked[0]['file'] = os.path.abspath(a.out)
    if a.name:
        if not re.fullmatch(r'[\w.+-]+', a.name) or a.name.endswith('.png'):
            raise Wrong('--name: letters, digits, - _ . +, without .png')
        for s in asked:
            s['name'] = a.name if len(asked) == 1 else f'{a.name}-{s["name"]}'
    return asked


def rules(texts):
    """--part: [(pattern, number of the colour, what)]"""
    found = []
    for t in texts:
        pattern, equal, what = t.partition('=')
        m = re.fullmatch(r'(.+?)(?:\.(\d+))?', pattern)
        if not equal or not m:
            raise Wrong(f"--part {t!r}: REF=WHAT, as in 'J1=steel'")
        what = looks.NAMES.get(what, what)
        if what not in (*looks.KINDS, 'hide'):
            try:
                looks.colour(what)
            except ValueError:
                raise Wrong(f"--part {t!r}: WHAT is {', '.join((*looks.KINDS, *looks.NAMES))}, hide or #rrggbb") from None
        found.append((m[1], int(m[2] or 1), what))
    return found


def main():
    a = p.parse_intermixed_args()
    begun = time.time()
    say = lambda line: print(line, flush=True)
    try:
        program = blender.find()
        if a.what == ['where']:
            say(program)
            return 0
        listing = a.what[:1] == ['colours']
        named = {'white': '#ffffff', 'black': '#17181a'}
        for value in (a.mask, a.silk):
            if value and value.lower() not in looks.MASKS:
                looks.colour(value)
        background = None if a.background == 'none' else named.get(a.background, a.background)
        if background:
            looks.colour(background)
        asked, parts = [] if listing else shots(a), rules(a.part)
        path, facts, out = board(a, say)
        named_refs = a.what[1:] if listing else next((s['refs'] for s in asked if 'refs' in s), [])
        quality = FINAL if a.final else TRIAL
        finish = a.finish or looks.FINISH_OF.get((facts['finish'] or '').lower())
        with tempfile.TemporaryDirectory(prefix='kv-') as tmp:
            tree, data = glb.read(path)
            many, few = glb.pieces(tree)
            if many > 2 * few:
                say(f'this KiCad writes each face on its own ({many}): joined into {few}, which Blender loads far faster')
                path = os.path.join(tmp, 'joined.glb')
                glb.write(path, *glb.joined(tree, data))
            del tree, data
            for s in asked:
                s['out'] = s.get('file') or os.path.join(out, f'{s["name"]}{"" if a.final else "-trial"}.png')
            made = blender.run(program, dict(
                glb=path, tmp=tmp, report=os.path.join(tmp, 'report.json'), shots=asked, samples=a.samples or quality['samples'], map=quality['map'], cpu=a.cpu,
                mask=a.mask, silk=a.silk and named.get(a.silk, a.silk), finish=finish or 'gold', background=background, light=a.light, shadow=a.shadow,
                blend=a.blend, hidden=[] if a.dnp else facts['dnp'], places=facts['places'], parts=parts, colours=named_refs if listing else None))
    except (Wrong, ValueError, RuntimeError, OSError, glb.NotAGlb, blender.NoBlender) as e:
        print(f'kv: {e}', file=sys.stderr)
        return 1
    if listing:
        for ref, colours in made['colours'].items():
            say(f'{ref}: ' + '; '.join(f'{i}. {kind}{" (guessed)" * guess} {colour} {share:.0%}' for i, (kind, guess, colour, share) in enumerate(colours, 1)))
        return 0
    tell(a, facts, finish, made, say)
    say(f'{time.time() - begun:.0f} s in all, on {made["device"]}, Blender {made["blender"]}')
    return 0


def names(refs, most=14):
    order = sorted(refs, key=lambda r: [int(t) if t.isdigit() else t for t in re.split(r'(\d+)', r)])
    return ' '.join(order[:most]) + (f' and {len(order) - most} more' if len(order) > most else '')


def tell(a, facts, finish, made, say):
    for s in made['shots']:
        say(s['out'] + f'  ({s["what"]}; {s["size"][0]}x{s["size"][1]}, {s["seconds"]:g} s)')
    if made.get('skipped'):
        say(made['skipped'])
    say(f'solder mask: {made["mask"]}. Bare copper: {finish or "gold"}, ' + (
        'as asked' if a.finish else f'from the stackup ({facts["finish"]})' if finish else 'a guess, as the stackup names no finish' if facts['places'] else 'a guess'))
    lost, bare = (sorted(set(facts.get(k, ())) - set(made['parts']) - set(facts['dnp'])) for k in ('named', 'bare'))
    if lost:
        say(f'NOT IN THE PICTURE, as KiCad does not find or cannot export their 3D model: {names(lost, 30)}. That is for the board\'s author to mend: '
            'the model or its path in the footprint\'s properties')
    if bare:
        say(f'NOT IN THE PICTURE, as their footprint has no 3D model at all: {names(bare, 30)}. Also for the author')
    if made['hidden']:
        say(f'left out, as marked "do not populate": {names(made["hidden"])}; --dnp shows them')
    if made['guessed']:
        say('GUESSED to be metal by colour alone, look at them in the pictures: ' + '; '.join(f'{kind}: {names(which)}' for kind, which in made['guessed'].items())
            + ". Wrong? --part 'REF=white' (or black, #rrggbb), with the number if there is one: J3.2 is the second colour of J3, as `kv colours J3` lists them")
    if made['plain']:
        say(f"3D models without any colour, so plain grey: {names(set(made['plain']))}; --part 'REF=black' (or steel, white, ...) gives them one")
    if made['unused']:
        say('--part met no part: ' + ', '.join(made['unused']))
    if int(made['blender'].split('.')[0]) < 5:
        say(f'WARNING: tried only with Blender 5.3, this one is {made["blender"]}: look closely')


def logged(main):
    """`main()`, as a line in the log of the kicad skill (`kc log`), if that skill is beside this one."""
    path = os.path.join(HERE, '../../../kicad/scripts/kicad_agent/calllog.py')
    if not os.path.exists(path):
        return main()
    spec = importlib.util.spec_from_file_location('calllog', path)
    log = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(log)
    return log.logged('kv', main)


if __name__ == '__main__':
    sys.exit(logged(main))
