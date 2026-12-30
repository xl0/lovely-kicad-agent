"""Runs in Blender: `blender -b --factory-startup -P scene.py -- JOB.json`. Loads a GLB of KiCad's, gives it materials, light and a camera for each
shot, and renders. What it did goes to the job's `report` as JSON. One unit of the scene is 1 mm, the board's top is at z = 0."""
import json
import math
import os
import re
import sys
import tempfile
import time

import bpy
import numpy as np
from mathutils import Matrix, Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import looks  # noqa: E402
import views  # noqa: E402

SURFACES = ('copper', 'pad', 'via', 'silkscreen', 'soldermask', 'PCB')


def linear(srgb):
    return (*looks.to_linear(srgb), 1.)


def bounds(o):
    c = [o.matrix_world @ Vector(v) for v in o.bound_box]
    return [min(p[i] for p in c) for i in range(3)] + [max(p[i] for p in c) for i in range(3)]


def union(boxes):
    boxes = list(boxes)
    return [min(b[i] for b in boxes) for i in range(3)] + [max(b[i] for b in boxes) for i in range(3, 6)]


class Nodes:
    """A material and short words for its nodes"""

    def __init__(self, name):
        self.material = bpy.data.materials.new(name)
        self.material.use_nodes = True
        self.tree = self.material.node_tree
        self.tree.nodes.clear()
        self.out = self.new('OutputMaterial')

    def new(self, kind, **inputs):
        node = self.tree.nodes.new('ShaderNode' + kind)
        for k, v in inputs.items():
            self.set(node, k, v)
        return node

    def set(self, node, name, value):
        socket = node.inputs[name if isinstance(name, int) else name.replace('_', ' ')]
        if isinstance(value, bpy.types.NodeSocket):
            self.tree.links.new(value, socket)
        else:
            socket.default_value = value

    def principled(self, **inputs):
        node = self.new('BsdfPrincipled', **inputs)
        self.tree.links.new(node.outputs[0], self.out.inputs['Surface'])
        return node

    def bevel(self, radius, samples=6):
        node = self.new('Bevel', Radius=radius)
        node.samples = samples
        return node.outputs[0]


# ---- loading

def load(path):
    """Imports the GLB; returns ({reference: its objects}, {surface: its objects})"""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=path)
    objects = list(bpy.data.objects)
    root = next(o for o in objects if o.parent is None and o.children)
    root.matrix_world = Matrix.Scale(1000, 4) @ root.matrix_world
    bpy.context.view_layer.update()
    parts, surfaces, given = {}, {}, {o.name for o in objects}

    def ref(name):  # a part with several 3D models is there several times, and Blender numbers what is called the same
        return name[:-4] if re.search(r'\.\d{3}$', name) and name[:-4] in given else name
    for o in objects:
        if o.type != 'MESH':
            continue
        above = o
        while above.parent and above.parent != root:
            above = above.parent
        kind = o.data.name.split('.')[0].rsplit('_', 1)[-1]  # BOARD_soldermask: the board's own surfaces
        if above.name.startswith('=>') or above is o and kind in SURFACES:
            surfaces.setdefault(kind if kind in SURFACES else 'other', []).append(o)
        else:
            parts.setdefault(ref(above.name), []).append(o)
    if 'PCB' not in surfaces:
        fail(f'{path}: no board in it (KiCad names it ..._PCB)')
    return root, parts, surfaces


# ---- materials

def copper_map(job, surfaces, everything, box, top, longer):
    """A picture from straight above of what lies under the solder mask: 1 copper, .5 laminate, 0 a hole. With it the mask is painted: opaque, as
    a real one nearly is, lighter over copper and raised there. Cheaper and quieter than looking through a transparent sheet"""
    scene = bpy.context.scene
    shown = {o: o.hide_render for o in everything}
    paint = {}
    for level in (1., .5):
        n = Nodes(f'level {level}')
        emission = n.new('Emission', Color=(level, level, level, 1))
        n.tree.links.new(emission.outputs[0], n.out.inputs['Surface'])
        paint[level] = n.material
    before = {}
    for o in everything:
        kind = next((k for k in ('copper', 'pad', 'via', 'PCB') if o in surfaces.get(k, ())), None)
        o.hide_render = kind is None
        if kind:
            before[o] = list(o.data.materials)
            for i in range(len(o.data.materials)):
                o.data.materials[i] = paint[.5 if kind == 'PCB' else 1.]
    x1, y1, _, x2, y2, _ = box
    w, h = x2 - x1, y2 - y1
    camera = bpy.data.objects.new('map', bpy.data.cameras.new('map'))
    scene.collection.objects.link(camera)
    camera.data.type, camera.data.ortho_scale = 'ORTHO', max(w, h)
    camera.data.clip_end = 200
    camera.matrix_world = Matrix.Translation(((x1 + x2) / 2, (y1 + y2) / 2, 100 if top else -100)) @ (Matrix() if top else Matrix.Rotation(math.pi, 4, 'Y'))
    scene.camera = camera
    r = scene.render
    r.resolution_x, r.resolution_y = max(4, round(longer * w / max(w, h))), max(4, round(longer * h / max(w, h)))
    r.film_transparent = False
    scene.world = None
    scene.cycles.samples, scene.cycles.use_denoising = 8, False
    scene.view_settings.view_transform = 'Raw'
    r.image_settings.file_format, r.image_settings.color_mode, r.image_settings.color_depth = 'PNG', 'BW', '8'
    r.filepath = os.path.join(tempfile.mkdtemp(dir=job['tmp']), 'map.png')
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(r.filepath)
    image.colorspace_settings.name = 'Non-Color'
    image.pack()
    bpy.data.objects.remove(camera)
    for o, materials in before.items():
        for i, m in enumerate(materials):
            o.data.materials[i] = m
    for o, hidden in shown.items():
        o.hide_render = hidden
    return image


def mask_material(name, bare, over_copper, image, box, top, origin):
    n = Nodes(name)
    place = n.new('TexCoord')
    place.object = origin
    split = n.new('SeparateXYZ', Vector=place.outputs['Object'])
    x1, y1, _, x2, y2, _ = box

    def share(value, low, high):
        node = n.new('MapRange', Value=value)
        node.clamp = False
        for k, v in (('From Min', low), ('From Max', high), ('To Min', 0.), ('To Max', 1.)):
            node.inputs[k].default_value = v
        return node.outputs[0]
    uv = n.new('CombineXYZ', X=share(split.outputs[0], *((x1, x2) if top else (x2, x1))), Y=share(split.outputs[1], y1, y2))
    texture = n.new('TexImage', Vector=uv.outputs[0])
    texture.image, texture.extension, texture.interpolation = image, 'EXTEND', 'Cubic'
    level = texture.outputs['Color']
    ramp = n.new('MapRange', Value=level)
    ramp.inputs['From Min'].default_value, ramp.inputs['From Max'].default_value = .5, 1.
    mix = n.new('MixRGB', Color1=linear(bare), Color2=linear(over_copper), Fac=ramp.outputs[0])
    hole = n.new('MapRange', Value=level)
    hole.inputs['From Min'].default_value, hole.inputs['From Max'].default_value, hole.inputs['To Min'].default_value = 0., .5, .45
    dark = n.new('MixRGB', Fac=1., Color1=mix.outputs[0], Color2=hole.outputs[0])
    dark.blend_type = 'MULTIPLY'
    raised = n.new('Bump', Height=level, Distance=.07, Strength=1.)
    # printed lacquer is not even: a slow swell in how glossy it is, and a fine one in its surface
    slow, fine = n.new('TexNoise', Vector=place.outputs['Object'], Scale=.12, Detail=2.), n.new('TexNoise', Vector=place.outputs['Object'], Scale=1.6, Detail=2.)
    rough = n.new('MapRange', Value=slow.outputs[0])
    for k, v in (('From Min', .3), ('From Max', .7), ('To Min', .33), ('To Max', .46)):
        rough.inputs[k].default_value = v
    uneven = n.new('Bump', Height=fine.outputs[0], Distance=.02, Strength=.35, Normal=raised.outputs[0])
    n.principled(Base_Color=dark.outputs[0], Roughness=rough.outputs[0], Specular_IOR_Level=.24, Normal=uneven.outputs[0])
    return n.material


def board_materials(job, surfaces, everything, box, origin, only):
    """Paints what is the board itself. `only`: the sides that will be seen"""
    colour, rough = looks.FINISHES[job['finish']]
    n = Nodes('finish')
    n.principled(Base_Color=linear([v / 255 for v in colour]), Metallic=1., Roughness=rough)
    finish = n.material
    n = Nodes('laminate')
    found = tuple(surfaces['PCB'][0].data.materials[0].node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value)[:3]
    fr4 = looks.near(found, (.42, .45, .29), .02)
    n.principled(Base_Color=linear((.70, .65, .46) if fr4 else found), Roughness=.75, Specular_IOR_Level=.3)
    laminate = n.material
    for kind, material in (('copper', finish), ('pad', finish), ('via', finish), ('PCB', laminate)):
        for o in surfaces.get(kind, ()):
            for i in range(len(o.data.materials)):
                o.data.materials[i] = material
    for kind in ('soldermask', 'silkscreen'):
        for o in surfaces.get(kind, ()):
            b = bounds(o)
            top = (b[2] + b[5]) / 2 > (box[2] + box[5]) / 2
            source = o.data.materials[0].node_tree.nodes.get('Principled BSDF')
            srgb = tuple(source.inputs['Base Color'].default_value)[:3]  # of the board's surfaces the numbers in the GLB are sRGB
            if kind == 'soldermask':
                bare, over, words = looks.mask(job['mask'], srgb)
                if top not in only:
                    continue
                image = copper_map(job, surfaces, everything, box, top, job['map'])
                o.data.materials[0] = mask_material(f'mask {"top" if top else "bottom"}', bare, over, image, box, top, origin)
                REPORT['mask'] = words
            else:
                asked = job['silk'] and looks.colour(job['silk'])
                n = Nodes('silkscreen')
                n.principled(Base_Color=linear(asked or [min(v, .93) for v in srgb]), Roughness=.7, Specular_IOR_Level=.2)
                o.data.materials[0] = n.material


def part_material(kind, srgb, made={}):
    """One material for each kind and colour"""
    key = kind, tuple(round(v, 3) for v in srgb)
    if key in made:
        return made[key]
    n = Nodes(f'{kind} ' + ','.join(f'{v:.2f}' for v in srgb))
    if kind in ('tin', 'steel'):
        n.principled(Base_Color=linear((.80, .80, .79) if kind == 'tin' else (.60, .60, .61)), Metallic=1. if kind == 'tin' else .85,
                     Roughness=.32 if kind == 'tin' else .40, Normal=n.bevel(.04))
    elif kind == 'gold':
        n.principled(Base_Color=linear((.96, .78, .44)), Metallic=1., Roughness=.28, Normal=n.bevel(.03))
    elif kind == 'copper':
        n.principled(Base_Color=linear((.80, .42, .25)), Metallic=1., Roughness=.35, Normal=n.bevel(.03))
    elif kind == 'clear':
        n.principled(Base_Color=linear(srgb), Roughness=.15, Transmission_Weight=.8)
    elif kind == 'mark':
        n.principled(Base_Color=linear((.62, .61, .58)), Roughness=.8, Specular_IOR_Level=.1)
    else:
        # black that is really black loses its shape
        light = max(srgb)
        c = tuple(.13 + v * .25 for v in srgb) if light < .2 else tuple(min(v, .90) for v in srgb)
        grain = n.new('TexNoise', Scale=9., Detail=3.)
        place = n.new('TexCoord')
        n.set(grain, 'Vector', place.outputs['Object'])
        scale = n.new('Mapping', Vector=place.outputs['Object'])
        scale.inputs['Scale'].default_value = (1000, 1000, 1000)  # the parts' own frames are in metres
        n.set(grain, 'Vector', scale.outputs[0])
        rough = n.new('Bump', Height=grain.outputs[0], Distance=.006, Strength=.6, Normal=n.bevel(.06))
        n.principled(Base_Color=linear(c), Roughness=.35 if kind == 'ceramic' else .5, Specular_IOR_Level=.3, Normal=rough.outputs[0])
    made[key] = n.material
    return n.material


def colours_of(objects):
    """What a part is painted with, the largest first: [(slots, kind, guessed, sRGB, share of its surface)]"""
    found = {}
    for o in objects:
        if not o.data.materials:
            o.data.materials.append(None)
        areas = np.zeros(max(1, len(o.material_slots)))
        n = len(o.data.polygons)
        area_of, slot_of = np.empty(n, np.float32), np.empty(n, np.int32)
        o.data.polygons.foreach_get('area', area_of)
        o.data.polygons.foreach_get('material_index', slot_of)
        np.add.at(areas, np.minimum(slot_of, len(areas) - 1), area_of)
        for slot, covers in zip(o.material_slots, areas):
            if not slot.material:  # its 3D model has no colours
                one = found.setdefault(((.55, .55, .56), None, 0.), [[], 0.])
                one[0].append(slot)
                one[1] += covers
                continue
            source = slot.material.node_tree.nodes.get('Principled BSDF')
            srgb = looks.to_srgb(source.inputs['Base Color'].default_value)
            alpha, metallic = source.inputs['Alpha'].default_value, source.inputs['Metallic'].default_value
            if source.inputs['Roughness'].default_value > .95:  # the file says nothing: glTF takes that for rough metal
                metallic = 0.
            one = found.setdefault((tuple(round(v, 3) for v in srgb), round(alpha, 2), metallic), [[], 0.])
            one[0].append(slot)
            one[1] += covers
    whole = sum(v[1] for v in found.values()) or 1.
    return [(slots, *(looks.kind_of(srgb, alpha, metallic, covers / whole) if alpha is not None else ('plain', False)), srgb, covers / whole)
            for (srgb, alpha, metallic), (slots, covers) in sorted(found.items(), key=lambda i: -i[1][1])]


def part_materials(job, parts):
    for ref, objects in parts.items():
        found = colours_of(objects)
        for number, (slots, kind, guess, srgb, _) in enumerate(found, 1):
            rule = looks.override(ref, number, job['parts'])
            if rule in looks.METALS:
                kind, guess = rule, False
            elif rule and rule != 'hide':
                kind, srgb, guess = 'plastic', looks.colour(rule), False
            if kind == 'plain' or guess and kind in looks.METALS:
                DOUBTS.setdefault(ref, []).append((kind, f'{ref}.{number}' if len(found) > 1 else ref))
            for slot in slots:
                slot.link = 'OBJECT'
                slot.material = part_material(kind, srgb)
    REPORT['unused'] = [f'{r[0]}' + (f'.{r[1]}' if r[1] > 1 else '') for r in job['parts'] if not any(looks.fnmatch.fnmatchcase(ref, r[0]) for ref in parts)]


# ---- light, camera, picture

def device(job):
    """Turns on the graphics card; says which"""
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    if job['cpu']:
        scene.cycles.device = 'CPU'
        return 'CPU'
    preferences = bpy.context.preferences.addons['cycles'].preferences
    for kind in ('OPTIX', 'CUDA', 'HIP', 'ONEAPI', 'METAL'):
        try:
            preferences.compute_device_type = kind
        except TypeError:  # this Blender is built without it
            continue
        preferences.refresh_devices()
        cards = [d for d in preferences.devices if d.type == kind]
        if cards:
            for d in preferences.devices:
                d.use = d.type == kind
            scene.cycles.device = 'GPU'
            return f'{kind}: ' + ', '.join(sorted({d.name for d in cards}))
    fail('Cycles finds no graphics card that it can use (OptiX, CUDA, HIP, oneAPI, Metal). On the processor: --cpu, minutes instead of seconds')


def area(name, at, target, size, strength, colour=(1, 1, 1)):
    """A softbox. `strength`: how bright its face is, whatever its size"""
    light = bpy.data.lights.new(name, 'AREA')
    light.shape, light.size, light.size_y = 'RECTANGLE', *size
    light.energy = strength * size[0] * size[1] * math.pi
    light.color = colour
    o = bpy.data.objects.new(name, light)
    o.location = at
    o.rotation_euler = (Vector(target) - Vector(at)).to_track_quat('-Z', 'Y').to_euler()
    bpy.context.scene.collection.objects.link(o)
    return o


def world(low, high):
    """Even light all round, brighter from above: `low` at the horizon, `high` at the top"""
    w = bpy.data.worlds.new('studio')
    w.use_nodes = True
    t = w.node_tree
    place, split, ramp = t.nodes.new('ShaderNodeTexCoord'), t.nodes.new('ShaderNodeSeparateXYZ'), t.nodes.new('ShaderNodeMapRange')
    t.links.new(place.outputs['Generated'], split.inputs[0])
    t.links.new(split.outputs[2], ramp.inputs[0])
    ramp.inputs['From Min'].default_value, ramp.inputs['From Max'].default_value = -.1, 1.
    ramp.inputs['To Min'].default_value, ramp.inputs['To Max'].default_value = low, high
    t.nodes['Background'].inputs['Color'].default_value = (.97, .985, 1, 1)
    t.links.new(ramp.outputs[0], t.nodes['Background'].inputs['Strength'])
    return w


def sun(name, direction, target, strength, wide, colour=(1, 1, 1)):
    """Light from the same direction everywhere. `wide`: degrees, how soft its shadows are"""
    light = bpy.data.lights.new(name, 'SUN')
    light.energy, light.angle, light.color = strength, math.radians(wide), colour
    o = bpy.data.objects.new(name, light)
    o.rotation_euler = (-Vector(direction)).to_track_quat('-Z', 'Y').to_euler()
    bpy.context.scene.collection.objects.link(o)
    return o


def frame_of(shot, parts, surfaces, middle, flip):
    """What a shot is of, the board turned as it will be seen: (points that have to be in the picture, those that have to be
    sharp, the middle, its reach, the box round everything), or None if nothing is there to choose from"""
    board = union(bounds(o) for o in surfaces['PCB'])
    of_parts = {ref: union(bounds(o) for o in objects) for ref, objects in parts.items() if not all(o.hide_render for o in objects)}
    whole = union([board, *of_parts.values()])
    if not shot['close']:
        reach = max(whole[3] - whole[0], whole[4] - whole[1])
        # a corner that holds only the empty air beside a tall part would make the picture larger for nothing
        points = [p for q in [board, *of_parts.values()] for p in views.corners(q)]
        return points, points, Vector(((whole[0] + whole[3]) / 2, (whole[1] + whole[4]) / 2, board[5])), reach, whole
    if 'refs' in shot:
        shot['what'] = 'around ' + ' '.join(shot['refs'])
        # by themselves not nearer than 6 mm: a lone resistor needs something round it
        box = views.around([(q[0], q[1], q[3], q[4]) for q in (of_parts.get(r) or shot['at'][r] for r in shot['refs'])], 1. if shot['tight'] else 6.)
    elif 'box' in shot:
        box = shot['box']
        if flip:
            box = [2 * middle.x - box[2], box[1], 2 * middle.x - box[0], box[3]]
        shot['what'] = 'the area asked for'
    else:
        up = {r: q for r, q in of_parts.items() if q[5] - board[5] > board[2] - q[2]}
        weigh = [(q[0], q[1], q[3], q[4], min(sum(len(o.data.polygons) for o in parts[r]), 1500) ** .5) for r, q in up.items()]
        wide = min(max(.3 * max(board[3] - board[0], board[4] - board[1]), 14.), 45.)
        if len(weigh) < 3:
            return None
        box = views.busiest(weigh, (board[0], board[1], board[3], board[4]), wide, wide * .62)
        inside = [r for r, q in up.items() if q[0] >= box[0] and q[1] >= box[1] and q[3] <= box[2] and q[4] <= box[3]]
        most = sorted(inside, key=lambda r: -(up[r][3] - up[r][0]) * (up[r][4] - up[r][1]))[:3]
        shot['what'] = 'the busiest place, around ' + ' '.join(most)
        shot['sharp'] = most
    # parts named count with their height; of an area those that lie within, and of what reaches far beyond only the board under it
    points = [(x, y, board[5]) for x in (box[0], box[2]) for y in (box[1], box[3])]
    for r, q in of_parts.items():
        if (r in shot['refs'] if 'refs' in shot else True) and q[5] > board[5] and q[0] > box[0] - 1 and q[1] > box[1] - 1 and q[3] < box[2] + 1 and q[4] < box[3] + 1:
            points += views.corners([q[0], q[1], board[5], q[3], q[4], q[5]])
    sharp = [p for r in shot.get('refs') or shot.get('sharp', ()) if r in of_parts for p in views.corners([*of_parts[r][:2], max(of_parts[r][2], board[5]), *of_parts[r][3:]])] or points
    reach = max(box[2] - box[0], box[3] - box[1])
    return points, sharp, Vector(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2, board[5])), reach, whole


def doubtful(parts, board, place):
    """Notes which of the guesses are of parts in this picture: on the side that is up, or beyond the board's edge. `place`: where in the picture a point is"""
    for ref, doubts in DOUBTS.items():
        shown = [o for o in parts[ref] if not o.hide_render]
        if not shown:
            continue
        box = union(bounds(o) for o in shown)
        beyond = box[0] < board[0] - .5 or box[1] < board[1] - .5 or box[3] > board[3] + .5 or box[4] > board[4] + .5
        x, y = zip(*map(place, views.corners(box)))
        if (side_of(box, board) == 'top' or beyond) and max(x) > 0 and min(x) < 1 and max(y) > 0 and min(y) < 1:
            for kind, which in doubts:
                into = REPORT['plain'] if kind == 'plain' else REPORT['guessed'].setdefault(kind, [])
                if which not in into:
                    into.append(which)


def shoot(job, shot, root, parts, surfaces, origin):
    scene, r = bpy.context.scene, bpy.context.scene.render
    made = []
    b = union(bounds(o) for o in surfaces['PCB'])
    middle = Vector(((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, 0))
    flip = shot['side'] == 'bottom'
    # for the bottom the board is turned over, light and floor stay
    turn = Matrix.Translation(middle) @ Matrix.Rotation(math.pi, 4, 'Y') @ Matrix.Translation(-middle) if flip else Matrix()
    before = root.matrix_world.copy(), origin.matrix_world.copy()
    root.matrix_world, origin.matrix_world = turn @ before[0], turn @ before[1]
    bpy.context.view_layer.update()
    found = frame_of(shot, parts, surfaces, middle, flip)
    if not found:
        root.matrix_world, origin.matrix_world = before
        REPORT['skipped'] = 'no close-up: hardly a part here has a 3D model. Name parts, or an --area'
        return
    points, sharp, target, reach, whole = found

    camera = bpy.data.objects.new('camera', bpy.data.cameras.new('camera'))
    scene.collection.objects.link(camera)
    made.append(camera)
    lens = camera.data
    lens.sensor_fit = 'HORIZONTAL'
    w, h = shot['size']
    straight = shot['elevation'] >= 89.9
    frame = views.axes(shot['azimuth'], shot['elevation'])
    right, up, forward = (Vector(v) for v in frame)
    if straight:
        x, y = [Vector(p).dot(right) for p in points], [Vector(p).dot(up) for p in points]
        wide, high = max(x) - min(x), max(y) - min(y)
        if not h:  # the same strip on all sides
            strip = wide * (1 / (1 - 2 * shot['margin']) - 1)
            h = round(w * min(max((high + strip) / (wide + strip), .3), 1.6) / 2) * 2
        lens.type = 'ORTHO'
        lens.ortho_scale = max(wide, high * w / h) / (1 - 2 * shot['margin'])
        at = (max(x) + min(x)) / 2 * right + (max(y) + min(y)) / 2 * up + Vector((0, 0, 3 * reach + 100))
    else:
        if not h:
            h = views.height_for(points, frame, shot['fov'], w, shot['margin'], 1.5 if shot['close'] else 1.)
        at = Vector(views.perspective(points, frame, shot['fov'], w / h, shot['margin']))
        lens.angle = math.radians(shot['fov'])
        if shot['blur']:
            lens.dof.use_dof = True
            lens.dof.focus_distance = (target - at).dot(forward)
            lens.dof.aperture_fstop = lens.lens / 1000 / (views.aperture(at, frame, shot['fov'], target, sharp) * shot['blur'])  # Cycles: focal length in m, whatever the unit
    if h > w:  # `width` is of the longer side
        w, h = round(w * w / h / 2) * 2, w
    far = (at - target).length
    lens.clip_start, lens.clip_end = max(.1, far / 100), far * 20
    camera.matrix_world = Matrix.Translation(at) @ Matrix((right, up, -forward)).transposed().to_4x4()

    # the light goes with the camera, so each shot has the same
    turned = Matrix.Rotation(math.radians(shot['azimuth']), 4, 'Z')
    d, light = reach * (2.2 if shot['close'] else 1.), 1.12 * job['light']

    def lamp(name, direction, distance, size, strength, colour=(1, 1, 1)):
        made.append(area(name, target + (turned @ Vector(direction).normalized()) * distance * d, target, (size[0] * d, size[1] * d), strength, colour))
    if straight:  # seen from above, lamps near the board make one half of the gold bright and the other brown
        made.append(sun('key', turned @ Vector((-.5, .6, 1.)), target, 1.6 * light, 60, (1, .985, .96)))
        scene.world = world(.35 * light, .75 * light)
    else:
        lamp('key', (-.75, .5, 1.2), 1.6, (1.7, 1.7), 1.8 * light, (1, .985, .96))
        lamp('front', (.45, -1.3, 1.), 1.9, (2., 1.2), 1.5 * light, (.97, .985, 1))
        lamp('rim', (.6, 1.4, .5), 1.7, (1.6, .35), 2. * light)
        scene.world = world(.35 * light, .5 * light)
    floor = bpy.data.objects.new('floor', bpy.data.meshes.new('floor'))  # throws light back at the board; the camera sees only the shadow on it
    size, z = reach * 40, whole[2] - .05
    floor.data.from_pydata([(-size, -size, z), (size, -size, z), (size, size, z), (-size, size, z)], [], [(0, 1, 2, 3)])
    n = Nodes('floor')
    n.principled(Base_Color=(.8, .8, .8, 1), Roughness=.9)
    floor.data.materials.append(n.material)
    scene.collection.objects.link(floor)
    made.append(floor)

    if straight:
        place = lambda p: (.5 + (Vector(p) - at).dot(right) / lens.ortho_scale, .5 + (Vector(p) - at).dot(up) / lens.ortho_scale * w / h)
    else:
        place = lambda p: views.seen_from(at, frame, shot['fov'], w / h, p)
    doubtful(parts, union(bounds(o) for o in surfaces['PCB']), place)

    scene.camera = camera
    r.resolution_x, r.resolution_y, r.resolution_percentage = w, h, 100
    r.film_transparent = True
    c = scene.cycles
    c.samples, c.use_adaptive_sampling, c.adaptive_threshold = job['samples'], True, .01
    c.use_denoising, c.denoiser = True, 'OPENIMAGEDENOISE'
    c.denoising_use_gpu = not job['cpu']
    c.max_bounces, c.sample_clamp_indirect = 8, 6.
    c.caustics_reflective = c.caustics_refractive = False
    # not AgX: it pales strong colours. This one leaves them and only holds back what would be plain white
    try:
        scene.view_settings.view_transform = 'Khronos PBR Neutral'
    except TypeError:
        scene.view_settings.view_transform = 'Standard'
    scene.view_settings.look = 'None'
    r.image_settings.file_format, r.image_settings.color_mode, r.image_settings.color_depth = 'PNG', 'RGBA', '16'
    t = time.time()

    def picture(name):
        r.filepath = os.path.join(job['tmp'], name)
        bpy.ops.render.render(write_still=True)
        return pixels(r.filepath)
    floor.visible_camera = False
    seen, shadow = picture('board.png'), 0.
    if job['shadow']:  # by itself, so that it can be made lighter without touching the board's edges
        solid = [o for objects in (*parts.values(), *surfaces.values()) for o in objects]
        floor.visible_camera = floor.is_shadow_catcher = True
        for o in solid:
            o.visible_camera = False
        c.samples = min(job['samples'], 64)
        shadow = picture('shadow.png')[..., 3:] * job['shadow']
        for o in solid:
            o.visible_camera = True
        c.samples = job['samples']
    lay(seen, shadow, shot['out'], job['background'])
    REPORT['shots'].append({'out': shot['out'], 'what': shot.get('what') or f'the whole board, its {shot["side"]}, ' + ('from straight above' if straight else 'at an angle'),
                            'size': [w, h], 'seconds': round(time.time() - t, 1)})
    if job['blend']:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.splitext(shot['out'])[0] + '.blend', copy=True)
    for o in made:
        bpy.data.objects.remove(o)
    root.matrix_world, origin.matrix_world = before
    bpy.context.view_layer.update()


def pixels(path):
    """Height x width x 4, as the screen shows them, colours not multiplied by alpha"""
    image = bpy.data.images.load(path)
    image.colorspace_settings.name = 'Non-Color'
    image.alpha_mode = 'CHANNEL_PACKED'
    w, h = image.size
    p = np.empty(w * h * 4, np.float32)
    image.pixels.foreach_get(p)
    bpy.data.images.remove(image)
    return p.reshape(h, w, 4)


def lay(board, shadow, out, background):
    """Lays the board on its shadow (an alpha, or 0) and both on the background, by what the screen shows, so that a white one is white. None:
    stays transparent. A colour gets a little lighter towards the middle"""
    h, w = board.shape[:2]
    a = board[..., 3:]
    p = np.empty_like(board)
    if background:
        c = np.array(looks.colour(background), np.float32)
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        away = np.hypot(x / w - .5, y / h - .55)[..., None]
        ground = c - np.clip(away - .15, 0, 1) * .16 * np.minimum(c, .9) * (c.min() < .999)
        ground = ground + (np.random.default_rng(1).random((h, w, 1), np.float32) - .5) / 255  # else the gradient shows steps
        p[..., :3] = board[..., :3] * a + np.clip(ground, 0, 1) * (1 - shadow) * (1 - a)
        p[..., 3] = 1
    else:
        p[..., 3:] = a + shadow * (1 - a)
        p[..., :3] = board[..., :3] * a / np.maximum(p[..., 3:], 1e-4)
    new = bpy.data.images.new('out', w, h, alpha=True, is_data=True)
    new.alpha_mode = 'CHANNEL_PACKED'
    new.pixels.foreach_set(p.ravel())
    new.filepath_raw, new.file_format = out, 'PNG'
    new.save()
    bpy.data.images.remove(new)


def side_of(box, board):
    """Where a part mostly is"""
    return 'top' if box[5] - board[5] >= board[2] - box[2] else 'bottom'


def main(job):
    root, parts, surfaces = load(job['glb'])
    REPORT['blender'] = bpy.app.version_string.split()[0]
    REPORT['device'] = '' if job['colours'] is not None else device(job)
    if job['colours'] is not None:
        for ref in job['colours'] or sorted(parts):
            if ref not in parts:
                fail(f'{ref}: no such part in the GLB' + ' (no 3D model)' * (ref in job['places']))
            REPORT['colours'][ref] = [(kind, guess, '#' + ''.join(f'{round(v * 255):02x}' for v in srgb), share) for _, kind, guess, srgb, share in colours_of(parts[ref])]
        return
    board = union(bounds(o) for o in surfaces['PCB'])
    for shot in job['shots']:  # before minutes go into it
        for ref in shot.get('refs', ()):
            if ref not in parts and ref not in job['places']:
                fail(f'{ref}: neither a shot (angle, top, bottom, close) nor a part of this board' + ' that the GLB has a 3D model of' * (not job['places']))
        if 'refs' in shot:
            sides = [side_of(union(bounds(o) for o in parts[r]), board) if r in parts else job['places'][r][2] for r in shot['refs']]
            shot['side'] = shot['side'] or max(sides, key=sides.count)
            flip = board[0] + board[3]
            shot['at'] = {}  # of parts without a model: a little round their place, as the board will lie
            for r, (x, y, _) in ((r, job['places'][r]) for r in shot['refs'] if r in job['places']):
                x = flip - x if shot['side'] == 'bottom' else x
                shot['at'][r] = [x - 1, -y - 1, board[5], x + 1, -y + 1, board[5]]
        shot['side'] = shot['side'] or 'top'
    REPORT['parts'] = sorted(parts)
    REPORT['hidden'] = [r for r in parts if r in job['hidden']]
    for ref in parts:
        if ref in job['hidden'] or looks.hidden(ref, job['parts']):
            for o in parts[ref]:
                o.hide_render = True
    origin = bpy.data.objects.new('origin', None)
    bpy.context.scene.collection.objects.link(origin)
    everything = [o for o in bpy.data.objects if o.type == 'MESH']
    part_materials(job, parts)
    board_materials(job, surfaces, everything, board, origin, {s['side'] == 'top' for s in job['shots']})
    for shot in job['shots']:
        shoot(job, shot, root, parts, surfaces, origin)


def fail(words):
    print('kv: ' + words, flush=True)
    sys.exit(4)


DOUBTS = {}  # {reference: [(kind, reference with the number of the colour)]} of what is guessed
REPORT = {'shots': [], 'guessed': {}, 'plain': [], 'colours': {}, 'mask': 'none in the GLB'}
job = json.load(open(sys.argv[sys.argv.index('--') + 1]))
main(job)
with open(job['report'], 'w') as f:
    json.dump(REPORT, f)
