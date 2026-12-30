#!/usr/bin/env python3
"""The kicad-render skill as far as it goes without Blender, a graphics card and KiCad: finding Blender, colours to materials, the camera, old and split GLBs, the
command line. `python3 agent-loop/test_render.py`, standard library only. With --blender (and $KICAD_RENDER_BLENDER) one small picture on the graphics card too."""
import array
import contextlib
import io
import json
import math
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.join(HERE, '..', 'skills', 'kicad-render', 'scripts')
sys.path.insert(0, SKILL)
from kicad_render import __main__ as kv  # noqa: E402
from kicad_render import blender, glb, looks, views  # noqa: E402

BLENDER = '--blender' in sys.argv and sys.argv.remove('--blender') is None


def box(x1, y1, z1, x2, y2, z2):
    """Corners and triangles of a box, each face with corners of its own, as KiCad writes them: [(corners, normals, triangles)]"""
    faces = []
    for axis in range(3):
        for end in (0, 1):
            u, v = [a for a in range(3) if a != axis]
            low, high = (x1, y1, z1), (x2, y2, z2)
            corners = []
            for a, b in ((0, 0), (1, 0), (1, 1), (0, 1)):
                p = [0.] * 3
                p[axis], p[u], p[v] = (high if end else low)[axis], (high if a else low)[u], (high if b else low)[v]
                corners += p
            normal = [0.] * 3
            normal[axis] = 1. if end else -1.
            faces.append((corners, normal * 4, [0, 1, 2, 0, 2, 3]))
    return faces


def made(path, meshes, materials, when=None):
    """A GLB of [(node, mesh, [(material, faces)])], a primitive for each face. Millimetres, z up in, metres, y up out"""
    data, views_, accessors, nodes, out = bytearray(), [], [], [{'children': list(range(1, len(meshes) + 1))}], []

    def add(values, kind, **more):
        raw = array.array(kind, values).tobytes()
        data.extend(b'\0' * (-len(data) % 4))
        views_.append({'buffer': 0, 'byteOffset': len(data), 'byteLength': len(raw)})
        data.extend(raw)
        accessors.append({'bufferView': len(views_) - 1, **more})
        return len(accessors) - 1
    turn = lambda v, scale: [w * scale for i in range(0, len(v), 3) for w in (v[i], v[i + 2], -v[i + 1])]
    for node, mesh, groups in meshes:
        primitives = []
        for material, faces in groups:
            for corners, normals, triangles in faces:
                c = turn(corners, .001)
                primitives.append({'attributes': {
                    'POSITION': add(c, 'f', componentType=5126, type='VEC3', count=len(c) // 3, min=[min(c[i::3]) for i in range(3)], max=[max(c[i::3]) for i in range(3)]),
                    'NORMAL': add(turn(normals, 1), 'f', componentType=5126, type='VEC3', count=len(c) // 3)},
                    'indices': add(triangles, 'H', componentType=5123, type='SCALAR', count=len(triangles)), 'material': material})
        nodes.append({'name': node, 'mesh': len(out)})
        out.append({'name': mesh, 'primitives': primitives})
    tree = {'asset': {'version': '2.0', **({'extras': {'generated_at': when}} if when else {})}, 'scene': 0, 'scenes': [{'nodes': [0]}], 'nodes': nodes, 'meshes': out,
            'materials': [{'name': f'mat_{i}', 'pbrMetallicRoughness': {'baseColorFactor': [*c, 1.], **more}} for i, (c, more) in enumerate(materials)],
            'accessors': accessors, 'bufferViews': views_, 'buffers': [{'byteLength': len(data)}]}
    glb.write(path, tree, bytes(data))


def small(path, when=None):
    """A board of 30 x 20 mm with a chip"""
    sheet = lambda z: [([5, -25, z, 35, -25, z, 35, -5, z, 5, -5, z], [0, 0, 1] * 4, [0, 1, 2, 0, 2, 3])]
    body, rough = {'metallicFactor': 0., 'roughnessFactor': .8}, {}
    made(path, [('=>[0:1:1:1]', 'small_PCB', [(0, box(5, -25, 0, 35, -5, 1.5))]), ('=>[0:1:1:2]', 'small_pad', [(1, box(12, -19, 1.5, 20, -11, 1.54))]),
                ('=>[0:1:1:3]', 'small_soldermask', [(2, sheet(1.545))]), ('U1', 'chip', [(3, box(13, -18, 1.55, 19, -12, 3)), (4, box(12.5, -17, 1.55, 13, -13, 2))])],
         [((.42, .45, .29), body), ((.5, .5, .5), {'metallicFactor': 1., 'roughnessFactor': .4}), ((.0063, .185, .508), body),
          (looks.to_linear((.148, .145, .145)), rough), (looks.to_linear((.824, .820, .781)), rough)], when)


class Finding(unittest.TestCase):
    def test_blender(self):
        with tempfile.TemporaryDirectory() as d:
            program = os.path.join(d, 'blender')
            with self.assertRaises(blender.NoBlender) as e:
                blender.find({'PATH': d})
            self.assertIn('blender.org/download', str(e.exception))
            with open(program, 'w') as f:
                f.write('#!/bin/sh\n')
            os.chmod(program, stat.S_IRWXU)
            self.assertEqual(blender.find({'PATH': d}), program)
            self.assertEqual(blender.find({'PATH': '', blender.VARIABLE: program}), program)
            self.assertEqual(blender.find({'PATH': '', blender.VARIABLE: d}), program)
            with self.assertRaises(blender.NoBlender) as e:    # one that is set and wrong is not passed over
                blender.find({'PATH': d, blender.VARIABLE: d + '/none'})
            self.assertIn('there is no program', str(e.exception))


class Colours(unittest.TestCase):
    def test_kinds(self):
        for srgb, kind, guess in (((.148, .145, .145), 'plastic', False), ((.824, .820, .781), 'tin', False), ((.859, .738, .496), 'gold', False),
                                  ((.379, .270, .215), 'ceramic', False), ((.75, .75, .76), 'steel', True), ((.05, .05, .05), 'plastic', False),
                                  ((.98, .98, .98), 'plastic', True), ((.1, .3, .8), 'plastic', False), ((.85, .70, .30), 'gold', True), ((.94, .90, .80), 'plastic', False)):
            self.assertEqual(looks.kind_of(srgb), (kind, guess), srgb)
        self.assertEqual(looks.kind_of((.69, .60, .53), share=.1), ('tin', True))    # pins
        self.assertEqual(looks.kind_of((.69, .60, .53), share=.8)[0], 'plastic')    # a housing
        self.assertEqual((looks.kind_of((1, 1, 0), share=.1)[0], looks.kind_of((1, 1, 0), share=.9)[0]), ('gold', 'plastic'))
        self.assertEqual(looks.kind_of((.75, .75, .76), share=.01), ('mark', False))    # the dot at pin 1
        self.assertEqual(looks.kind_of((.2, .2, .2), metallic=.8), ('steel', False))

    def test_mask(self):
        default, set_, own = (.08, .2, .14), (.0063, .185, .508), (.8 * .2, .8 * .4, .8 * .6)    # as KiCad writes them
        self.assertEqual(looks.mask(None, default)[2], 'green, as the stackup names no colour')
        self.assertEqual(looks.mask(None, set_)[2], 'blue, from the stackup')
        self.assertIn('#336699', looks.mask(None, own)[2])
        self.assertEqual(looks.mask('Black', set_)[2], 'black, as asked')
        self.assertEqual(looks.mask('#ff0000', set_)[1], (1., 0., 0.))
        for name, (kicad, *_) in looks.MASKS.items():    # each is told from all others
            if name != 'green':
                self.assertEqual(looks.mask(None, [.8 * v / 255 for v in kicad])[2], f'{name}, from the stackup')
        for wrong in ('blurple', '#12', '1,2', '300,0,0'):
            with self.assertRaises(ValueError):
                looks.colour(wrong)

    def test_parts(self):
        rules = kv.rules(['J*=white', 'J1=steel', 'J1.2=#102030', 'C3=hide'])
        self.assertEqual(looks.override('J1', 1, rules), 'steel')
        self.assertEqual(looks.override('J1', 2, rules), '#102030')
        self.assertEqual(looks.override('J2', 1, rules), looks.NAMES['white'])
        self.assertIsNone(looks.override('J2', 2, rules))
        self.assertTrue(looks.hidden('C3', rules) and not looks.hidden('J1', rules))
        for wrong in ('J1', 'J1=shiny', '=steel'):
            with self.assertRaises((kv.Wrong, ValueError)):
                kv.rules([wrong])


class Camera(unittest.TestCase):
    BOARD = views.corners((0, -50, 0, 100, 0, 10)) + views.corners((90, -10, 0, 95, -5, 40))

    def test_fits(self):
        """All corners are in the picture, and one touches the margin on both sides of the tighter direction"""
        for azimuth in (-28, 0, 60, 180):
            for elevation in (15, 42, 80):
                for aspect in (.7, 1.5, 2.4):
                    frame = views.axes(azimuth, elevation)
                    at = views.perspective(self.BOARD, frame, 20, aspect, .07)
                    x, y = zip(*(views.seen_from(at, frame, 20, aspect, p) for p in self.BOARD))
                    self.assertGreaterEqual(min(*x, *y), .07 - 1e-9)
                    self.assertLessEqual(max(*x, *y), .93 + 1e-9)
                    self.assertAlmostEqual(max(max(x) - min(x), max(y) - min(y)), .86, 6)

    def test_axes(self):
        right, up, forward = views.axes(0, 90)
        for got, wanted in ((right, (1, 0, 0)), (up, (0, 1, 0)), (forward, (0, 0, -1))):
            for a, b in zip(got, wanted):
                self.assertAlmostEqual(a, b)
        self.assertGreater(views.axes(-28, 40)[2][0], 0)    # from the left it looks to the right

    def test_height(self):
        frame = views.axes(-28, 42)
        h = views.height_for(self.BOARD, frame, 20, 1500, .07)
        at = views.perspective(self.BOARD, frame, 20, 1500 / h, .07)
        x, y = zip(*(views.seen_from(at, frame, 20, 1500 / h, p) for p in self.BOARD))
        self.assertAlmostEqual(max(x) - min(x), .86, 2)
        self.assertAlmostEqual((1 - max(y) + min(y)) * h, .14 * 1500, delta=30)    # the same strip above and below

    def test_sharp(self):
        """What has to be sharp blurs by the share allowed at most"""
        frame, target = views.axes(-28, 34), (50, -25, 10)
        at = views.perspective(self.BOARD, frame, 20, 1.5, 0)
        near = views.aperture(at, frame, 20, target, views.corners((45, -30, 0, 55, -20, 10)))
        all_ = views.aperture(at, frame, 20, target, self.BOARD)
        self.assertLess(all_, near)
        depth = lambda p: views.dot([a - b for a, b in zip(p, at)], frame[2])
        wide = 2 * depth(target) * math.tan(math.radians(10))
        worst = max(all_ * abs(depth(p) - depth(target)) / depth(p) / wide for p in self.BOARD)
        self.assertAlmostEqual(worst, .0012, 6)

    def test_busiest(self):
        boxes = [(10, 10, 12, 12, 1), (70, 30, 72, 32, 5), (74, 33, 76, 35, 5)]
        x1, y1, x2, y2 = views.busiest(boxes, (0, 0, 100, 50), 20, 12)
        self.assertTrue(x1 <= 70 and y1 <= 30 and x2 >= 76 and y2 >= 35 and x1 >= 0 and y2 <= 50)
        self.assertEqual(views.busiest([], (0, 0, 10, 10), 20, 12), (0, 0, 10, 10))
        self.assertEqual(views.around([(1, 1, 2, 2)], 5), (-1, -1, 4, 4))


class Files(unittest.TestCase):
    def test_old(self):
        with tempfile.TemporaryDirectory() as d:
            g, b, now = f'{d}/out/x.glb', f'{d}/x.kicad_pcb', time.time()
            os.mkdir(f'{d}/out')
            stamp = lambda t: time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(t))
            small(g, stamp(now - 1000))
            self.assertIsNone(glb.older_than(g, glb.read(g)[0]))    # no board near
            open(b, 'w').close()
            os.utime(b, (now - 2000,) * 2)
            self.assertIsNone(glb.older_than(g, glb.read(g)[0]))
            os.utime(b, (now - 500,) * 2)    # the file itself is younger: a copy
            self.assertEqual(glb.older_than(g, glb.read(g)[0]), b)
            os.rename(b, f'{d}/other.kicad_pcb')    # the only board there
            self.assertTrue(glb.older_than(g, glb.read(g)[0]))
            open(f'{d}/third.kicad_pcb', 'w').close()    # which of the two is it?
            self.assertIsNone(glb.older_than(g, glb.read(g)[0]))
            with open(f'{d}/no.glb', 'w') as f:
                f.write('nothing')
            with self.assertRaises(glb.NotAGlb):
                glb.read(f'{d}/no.glb')

    def test_joined(self):
        """The same triangles at the same places, by material"""
        def triangles(tree, data):
            found = []
            for m in tree['meshes']:
                for p in m['primitives']:
                    def values(i, kind, n):
                        a = tree['accessors'][i]
                        v = tree['bufferViews'][a['bufferView']]
                        start = v['byteOffset'] + a.get('byteOffset', 0)
                        return array.array(kind, data[start:start + a['count'] * n])
                    xyz = values(p['attributes']['POSITION'], 'f', 12)
                    a = tree['accessors'][p['attributes']['POSITION']]
                    self.assertEqual([round(min(xyz[i::3]), 6) for i in range(3)], [round(v, 6) for v in a['min']])
                    wide = tree['accessors'][p['indices']]['componentType'] == 5125
                    i = values(p['indices'], 'I' if wide else 'H', 4 if wide else 2)
                    corners = [tuple(xyz[3 * k:3 * k + 3]) for k in i]
                    found += [(m['name'], p['material'], *corners[k:k + 3]) for k in range(0, len(corners), 3)]
            return sorted(found)
        with tempfile.TemporaryDirectory() as d:
            small(f'{d}/x.glb')
            tree, data = glb.read(f'{d}/x.glb')
            before = triangles(tree, data)
            self.assertEqual(glb.pieces(tree), (25, 5))
            glb.write(f'{d}/y.glb', *glb.joined(tree, data))
            tree, data = glb.read(f'{d}/y.glb')
            self.assertEqual(glb.pieces(tree), (5, 5))
            self.assertEqual(triangles(tree, data), before)


class Command(unittest.TestCase):
    def shots(self, *arguments):
        return kv.shots(kv.p.parse_intermixed_args(arguments))

    def test_shots(self):
        self.assertEqual([s['name'] for s in self.shots()], ['angle', 'top', 'bottom', 'close'])
        two = self.shots('top', 'U1', '--final', 'J3')
        self.assertEqual([s['name'] for s in two], ['top', 'U1-J3'])
        self.assertEqual((two[1]['refs'], two[1]['side'], two[1]['size']), (['U1', 'J3'], None, [2800, None]))
        area, = self.shots('--area', '30,20,10,5', '--side', 'bottom')
        self.assertEqual((area['box'], area['side']), ([10, -20, 30, -5], 'bottom'))    # y up
        # how much is taken by what the picture is of: by itself, and as asked, in close-ups too
        share = lambda *a: [round(1 - 2 * s['margin'], 3) for s in self.shots(*a)]
        self.assertEqual(share('angle', 'close', 'U1', '--area', '0,0,9,9'), [.86, 1, .62, 1])
        self.assertEqual(share('angle', 'close', 'U1', '--area', '0,0,9,9', '--fill', '.5'), [.5] * 4)
        name = lambda *a: [s['name'] for s in self.shots(*a)]
        self.assertEqual(name('U1', 'U2', 'U3', 'U4', 'U5', 'U6'), ['U1-U2-U3-U4-U5-U6'])
        self.assertEqual(name(*(f'C{i}' for i in range(9))), ['C0-C1-C2-C3-C4-and-4-more'])
        self.assertEqual(name('U1', '--name', 'converters'), ['converters'])
        self.assertEqual(name('angle', 'U1', '--name', 'v2'), ['v2-angle', 'v2-U1'])
        self.assertTrue(self.shots('U1', '-o', 'docs/hero.png')[0]['file'].endswith('/docs/hero.png'))
        turned = self.shots('--turn', '10', '--tilt', '60')
        self.assertEqual([(s['azimuth'], s['elevation']) for s in turned], [(10, 60), (0, 90), (10, 60), (10, 60)])    # straight above stays so
        self.assertEqual(self.shots('U1', '--tilt', '90')[0]['azimuth'], 0)    # texts upright
        for wrong in (['--area', '1,2,3'], ['--area', '1,1,1,5'], ['--size', '12'], ['--tilt', '3'], ['--fill', '9'], ['-o', 'x.png'], ['U1', '--name', 'a/b'], ['U1', '--name', 'a', '-o', 'x.png']):
            with self.assertRaises(kv.Wrong):
                self.shots(*wrong)

    @unittest.skipUnless(BLENDER, 'without --blender')
    def test_picture(self):
        with tempfile.TemporaryDirectory() as d:
            small(f'{d}/small.glb')
            open(f'{d}/small.kicad_pcb', 'w').close()
            os.utime(f'{d}/small.kicad_pcb', (time.time() + 60,) * 2)
            done = subprocess.run([f'{SKILL}/kv', '-p', f'{d}/small.glb', 'angle', 'U1', '--size', '300', '--samples', '8', '-o', d], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            for wanted in ('OLD GLB', 'solder mask: blue, from the stackup', 'joined into 5', 'around U1'):
                self.assertIn(wanted, done.stdout)
            self.assertTrue(os.path.getsize(f'{d}/angle-trial.png') > 5000 and os.path.getsize(f'{d}/U1-trial.png') > 5000)
            done = subprocess.run([f'{SKILL}/kv', '-p', f'{d}/small.glb', 'U7', '-o', d], capture_output=True, text=True)
            self.assertEqual(done.returncode, 1)
            self.assertIn('U7: neither a shot', done.stderr)


if __name__ == '__main__':
    unittest.main()
