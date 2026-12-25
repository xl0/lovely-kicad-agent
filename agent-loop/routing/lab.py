#!/usr/bin/env python3
"""Tries ways to route a board and compares them. See README.md.

    lab.py strip BOARD.kicad_pro OUT           OUT/original and OUT/bare: converted, zones filled; bare without tracks
    lab.py batch BARE_DIR OUT_DIR [...]        the router on a snapshot, the result put on a copy
    lab.py freerouting BARE_DIR OUT_DIR --jar JAR
    lab.py judge DIR... [--original DIR]       a line each, and a picture
    lab.py distance DIR OUT CLASS CLASS MM MOST   lays anew what runs nearer than MM to the other class for more than MOST mm
    lab.py beside DIR CLASS CLASS MM           which nets run how far nearer than that to each other
    lab.py picture DIR OUT.png

Run it with the skill's Python: skills/kicad/.venv/bin/python."""
import argparse
import collections
import contextlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
KICAD = os.environ['KICAD_AGENT_PREFIX'] = os.path.abspath(os.environ.get('KICAD_AGENT_PREFIX', f'{HERE}/../../dist/lovely-kicad'))
sys.path[:0] = [f'{KICAD}/python', HERE, f'{HERE}/../../skills/kicad/scripts']

from kipy import KiCad  # noqa: E402
from kipy.proto.board import board_types_pb2 as bt  # noqa: E402
from kipy.proto.common.types.base_types_pb2 import DocumentType  # noqa: E402
from kipy.proto.common.types.enums_pb2 import KiCadObjectType as Kind  # noqa: E402

import job  # noqa: E402
from kicad_agent.boardio import MM, distance, flat, lay, ratsnest, refill, snapshot  # noqa: E402

CLI = f'{KICAD}/bin/kicad-cli'
LAB = os.environ.get('ROUTING_LAB', tempfile.gettempdir())
ROUTER = os.environ.get('BATCH', f'{KICAD}/bin/kicad-router')


def env():
    home = f'{LAB}/home'
    return dict(os.environ, KICAD_CONFIG_HOME=f'{home}/config', XDG_DATA_HOME=f'{home}/data', XDG_CACHE_HOME=f'{home}/cache')


def cli(*args):
    return subprocess.run([CLI, *map(str, args)], env=env(), check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout


def pcb_of(directory):
    """The board of a directory made here: the project's name is noted in it"""
    return f'{directory}/{open(f"{directory}/.board").read()}.kicad_pcb'


@contextlib.contextmanager
def opened(pcb, save=False):
    """The board, open in a KiCad without a window"""
    work = tempfile.mkdtemp(prefix='k', dir=LAB)
    log = open(f'{work}/log', 'w')
    server = subprocess.Popen([CLI, 'api-server', '--socket', f'{work}/s'], env=env(), stdout=log, stderr=log)
    try:
        while not os.path.exists(f'{work}/s'):
            if server.poll() is not None:
                raise SystemExit('KiCad did not start: ' + open(f'{work}/log').read())
            time.sleep(0.05)
        kicad = KiCad(socket_path=f'ipc://{work}/s', client_name='lab', timeout_ms=900000)
        kicad.open_document(pcb, DocumentType.DOCTYPE_PCB)
        board = kicad.get_board()
        yield board
        if save:
            board.save()
    finally:
        server.terminate()
        server.wait()
        shutil.rmtree(work)


def strip(project, out):
    name, source = os.path.basename(project)[:-len('.kicad_pro')], os.path.dirname(os.path.abspath(project))
    original, bare = f'{out}/original', f'{out}/bare'
    os.makedirs(out)
    shutil.copytree(source, original, ignore=shutil.ignore_patterns('*.kicad_sch', '*-backups', '*.step', '*.wrl', '*.kicad_prl', '*.png', '.git'))
    open(f'{original}/.board', 'w').write(name)
    cli('pcb', 'upgrade', pcb_of(original))
    with opened(pcb_of(original), save=True) as board:
        refill(board)
    shutil.copytree(original, bare)
    with opened(pcb_of(bare), save=True) as board:
        board.remove_items([*board.get_tracks(), *board.get_vias()])
        refill(board)
        return len(ratsnest(board))


def copy_of(source, out):
    if os.path.exists(out):
        shutil.rmtree(out)
    shutil.copytree(source, out)
    return pcb_of(out)


def batch(bare, out, step, planes, rounds, options, costs=None, pairs=(), guides=(), only=None):
    """Lays all that is open. What the filled zones lose to the tracks is laid in the next round."""
    t0, spent = time.time(), collections.Counter()
    with opened(copy_of(bare, out), save=True) as board:
        for k in range(rounds):
            t = time.time()
            text, names, connections = snapshot(board, step, planes, only, costs, pairs, guides)
            spent['snapshot'] += time.time() - t
            if not connections:
                break
            open(f'{out}/snapshot{k}', 'w').write(text)
            t = time.time()
            with open(f'{out}/log{k}', 'w') as log:
                subprocess.run([ROUTER, f'{out}/snapshot{k}', f'{out}/result{k}', *options], stderr=log, check=True)
            spent['router'] += time.time() - t
            t = time.time()
            lay(board, f'{out}/result{k}', names)
            spent['commit'] += time.time() - t
            print(f'{out}: round {k}: {connections} to lay, {len(ratsnest(board))} open after;', open(f'{out}/log{k}').read().strip().split('\n')[-1], flush=True)
    json.dump({'total': time.time() - t0, **spent}, open(f'{out}/.times', 'w'))
    print(f'{out}: {time.time() - t0:.0f} s, of it ' + ', '.join(f'{k} {v:.1f}' for k, v in spent.items()), flush=True)


def freerouting(bare, out, jar, passes, threads, seconds):
    """Specctra out, Freerouting without network, Specctra back"""
    pcb = copy_of(bare, out)
    out = os.path.abspath(out)
    cli('pcb', 'export', 'specctra', '-o', f'{out}/board.dsn', pcb)
    t = time.time()
    # unshare: a network of its own with nothing in it. This version has no switch for its look at new releases
    command = ['unshare', '-rn', 'java', f'-Djava.io.tmpdir={out}', '-jar', os.path.abspath(jar), f'--user_data_path={out}/fr', '-da',
               '--gui.enabled=false', '--api_server.enabled=false', '--profile.allow_telemetry=false', '--usage_and_diagnostic_data.disable_analytics=true',
               '-de', f'{out}/board.dsn', '-do', f'{out}/board.ses', '-mt', str(threads),
               # -mp is not heeded without a window; the time limit is, and then writes what there is
               f'--router.max_passes={passes}', f'--router.job_timeout={seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}']
    with open(f'{out}/log0', 'w') as log:
        try:
            subprocess.run(command, stdout=log, stderr=log, timeout=seconds + 120, cwd=out)
        except subprocess.TimeoutExpired:
            print(f'{out}: did not stop by itself')
    spent = time.time() - t
    if not os.path.exists(f'{out}/board.ses'):
        raise SystemExit(f'{out}: no session, see log0')
    from kipy.proto.board import board_commands_pb2 as bc
    with opened(pcb, save=True) as board:
        command = bc.ImportSpecctraSession(board=board.document) if 'board' in bc.ImportSpecctraSession.DESCRIPTOR.fields_by_name else bc.ImportSpecctraSession()
        for field in bc.ImportSpecctraSession.DESCRIPTOR.fields:
            if field.type == field.TYPE_STRING:
                setattr(command, field.name, f'{out}/board.ses')
            elif field.message_type and field.message_type.name == 'DocumentSpecifier':
                getattr(command, field.name).CopyFrom(board.document)
        print(board.client.send(command, bc.ImportSpecctraSessionResponse))
        refill(board)
    json.dump({'total': time.time() - t, 'router': spent}, open(f'{out}/.times', 'w'))


# ---- judging

SERIOUS = ('clearance', 'shorting_items', 'tracks_crossing', 'hole_clearance', 'hole_to_hole', 'holes_co_located', 'copper_edge_clearance', 'track_width',
           'via_diameter', 'annular_width', 'starved_thermal', 'items_not_allowed', 'track_dangling', 'via_dangling', 'isolated_copper', 'invalid_outline')


def violations(directory):
    out = f'{directory}/drc.json'
    cli('pcb', 'drc', '--format', 'json', '--severity-all', '--refill-zones', '-o', out, pcb_of(directory))
    report = json.load(open(out))
    return collections.Counter(v['type'] for v in report['violations']), len(report['unconnected_items'])


def judge(directory, original=None):
    r = dict(name=directory)
    with opened(pcb_of(directory)) as board:
        refill(board)
        tracks, vias = board.get_tracks(), board.get_vias()
        r['open'] = len(ratsnest(board))
        r['length'] = sum(t.length() for t in tracks) / MM
        r['vias'] = len(vias)
        r['layers'] = {bt.BoardLayer.Name(k)[3:-3]: round(v) for k, v in _sum((t.layer, t.length() / MM) for t in tracks).items()}
        r['fills'] = {f'{z.net.name if z.net else "-"}@{bt.BoardLayer.Name(k)[3:-3]}': (len(v), round(sum(_area(flat(q.proto.outline)) - sum(_area(flat(h)) for h in q.proto.holes) for q in v)))
                      for z in board.get_zones() if z.proto.type == bt.ZT_COPPER for k, v in z.filled_polygons.items()}
    r['drc'], r['unconnected'] = violations(directory)
    if os.path.exists(f'{directory}/.times'):
        r['times'] = json.load(open(f'{directory}/.times'))
    if original:
        r['more'] = dict(r['drc'] - original['drc'])
    return r


def beside(directory, one, other, gap):
    """[(mm, net, net)]: how far tracks of nets in class `one` run nearer than gap to one of class `other` on the same layer"""
    with opened(pcb_of(directory)) as board:
        classes = {n: c.name for n, c in board.get_netclass_for_nets(board.get_nets()).items()}
        tracks = [(t.net.name, t.layer, t.width / MM, (t.start.x / MM, t.start.y / MM), (t.end.x / MM, t.end.y / MM)) for t in board.get_tracks()]
    near, out = collections.defaultdict(list), collections.Counter()
    for net, layer, w, a, b in tracks:
        if other in classes[net]:
            for k in range(n := max(1, int(math.dist(a, b)))):  # by pieces of a millimetre, found by their place
                p, q = [(a[0] + (b[0] - a[0]) * t / n, a[1] + (b[1] - a[1]) * t / n) for t in (k, k + 1)]
                near[layer, int(p[0]), int(p[1])].append((net, w, p, q))
    for net, layer, w, a, b in tracks:
        if one in classes[net]:
            for k in range(n := max(1, round(math.dist(a, b) / 0.2))):
                p = (a[0] + (b[0] - a[0]) * (k + 0.5) / n, a[1] + (b[1] - a[1]) * (k + 0.5) / n)
                for who in {m for x in range(-2, 3) for y in range(-2, 3) for m, v, c, d in near[layer, int(p[0]) + x, int(p[1]) + y]
                            if distance(p, c, d) < (w + v) / 2 + gap - 0.001}:
                    out[net, who] += math.dist(a, b) / n
    return sorted(((round(v, 1), *k) for k, v in out.items()), reverse=True)


def distances(directory, out, one, other, gap, most, planes, costs, options):
    """Lays those of `other` anew that run beside one of `one` for more than `most` mm; a few of the rest may give way"""
    copy_of(directory, out)
    pairs = set()
    for _ in range(5):
        bad = [x for x in beside(out, one, other, gap) if x[0] > most]
        print('beside for too long:', bad or 'none', flush=True)
        if not bad:
            return
        pairs |= {(a, b, gap) for _, a, b in bad}
        with opened(pcb_of(out), save=True) as board:
            poured = {z.net.name for z in board.get_zones() if z.net}
            print(job.route(board, ROUTER, sorted({b for *_, b in bad}), redo=True, planes=planes, costs=costs,
                            pairs=sorted(pairs), movable=[n.name for n in board.get_nets() if n.name and n.name not in poured], options=options))


def _sum(pairs):
    out = collections.Counter()
    for k, v in pairs:
        out[k] += v
    return out


def _area(p):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1]))) / 2


def picture(directory, out, layers=None, dpi=200):
    """The copper layers side by side as KiCad plots them, front and back in one, tracks over pads"""
    work = tempfile.mkdtemp(prefix='p', dir=LAB)
    pcb = pcb_of(directory)
    names = layers or 'B.Cu,F.Cu,F.Mask,B.Mask,Edge.Cuts'
    cli('pcb', 'export', 'pdf', '--mode-single', '--drill-shape-opt', '0', '-l', names, '-o', f'{work}/x.pdf', pcb)
    subprocess.run(['pdftoppm', '-r', str(dpi), '-png', '-singlefile', f'{work}/x.pdf', f'{work}/x'], check=True)
    subprocess.run(['convert', f'{work}/x.png', '-trim', '+repage', '-bordercolor', 'white', '-border', '10', out], check=True)
    shutil.rmtree(work)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='what', required=True)
    s = sub.add_parser('strip'); s.add_argument('project'); s.add_argument('out')
    s = sub.add_parser('batch'); s.add_argument('bare'); s.add_argument('out')
    s.add_argument('--step', type=float, default=0.1); s.add_argument('--planes', default=''); s.add_argument('--rounds', type=int, default=3)
    s.add_argument('--costs', default='', help='LAYER:COST[:h|v],...'); s.add_argument('--pairs', default='', help='CLASS_OR_NET:CLASS_OR_NET:MM,...: more clearance between these')
    s.add_argument('options', nargs='*', help='key=value for batch')
    s = sub.add_parser('freerouting'); s.add_argument('bare'); s.add_argument('out'); s.add_argument('--jar', required=True)
    s.add_argument('--passes', type=int, default=30); s.add_argument('--threads', type=int, default=1); s.add_argument('--seconds', type=int, default=600)
    s = sub.add_parser('judge'); s.add_argument('dirs', nargs='+'); s.add_argument('--original'); s.add_argument('--picture', action='store_true')
    s = sub.add_parser('distance'); s.add_argument('dir'); s.add_argument('out'); s.add_argument('one'); s.add_argument('other'); s.add_argument('gap', type=float)
    s.add_argument('most', type=float); s.add_argument('--planes', default=''); s.add_argument('--costs', default=''); s.add_argument('options', nargs='*')
    s = sub.add_parser('beside'); s.add_argument('dir'); s.add_argument('one'); s.add_argument('other'); s.add_argument('gap', type=float)
    s = sub.add_parser('picture'); s.add_argument('dir'); s.add_argument('out'); s.add_argument('--layers'); s.add_argument('--dpi', type=int, default=200)
    a = p.parse_args()
    costs = {x.split(':')[0]: (float(x.split(':')[1]), (x.split(':') + ['-'])[2]) for x in getattr(a, 'costs', '').split(',') if x}
    if a.what == 'strip':
        print(strip(a.project, a.out), 'connections')
    elif a.what == 'batch':
        pairs = [(x.split(':')[0], x.split(':')[1], float(x.split(':')[2])) for x in a.pairs.split(',') if x]
        batch(a.bare, a.out, a.step, a.planes.split(','), a.rounds, a.options, costs, pairs)
    elif a.what == 'freerouting':
        freerouting(a.bare, a.out, a.jar, a.passes, a.threads, a.seconds)
    elif a.what == 'judge':
        original = judge(a.original) if a.original else None
        for r in ([original] if original else []) + [judge(d, original) for d in a.dirs]:
            print(f"{r['name']}: open {r['open']} ({r['unconnected']}), {r['length']:.0f} mm, {r['vias']} vias, {r['layers']}; "
                  f"DRC {'more than original ' + str(r['more']) if 'more' in r else dict(r['drc'])}; fills {r['fills']}; {r.get('times', '')}", flush=True)
        if a.picture:
            for d in a.dirs:
                picture(d, f'{d}.png')
    elif a.what == 'distance':
        distances(a.dir, a.out, a.one, a.other, a.gap, a.most, a.planes.split(','), costs, a.options)
    elif a.what == 'beside':
        for x in beside(a.dir, a.one, a.other, a.gap)[:10]:
            print(*x)
    else:
        picture(a.dir, a.out, a.layers, a.dpi)


if __name__ == '__main__':
    main()
