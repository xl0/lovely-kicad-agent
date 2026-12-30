"""What is in a GLB, from its JSON alone, and joining the faces that a stock KiCad writes one by one. Standard library only."""
import array
import json
import os
import struct
import time

SIZES = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
TYPES = {5121: 'B', 5123: 'H', 5125: 'I'}


class NotAGlb(Exception):
    pass


def read(path):
    """(its JSON, its binary part)"""
    with open(path, 'rb') as f:
        head = f.read(20)
        if len(head) < 20 or head[:4] != b'glTF' or head[16:20] != b'JSON':
            raise NotAGlb(f'{path} is no GLB')
        tree = json.loads(f.read(struct.unpack('<I', head[12:16])[0]))
        more = f.read(8)
        return tree, f.read(struct.unpack('<I', more[:4])[0]) if len(more) == 8 else b''


def write(path, tree, binary):
    text = json.dumps(tree, separators=(',', ':')).encode()
    text += b' ' * (-len(text) % 4)
    binary += b'\0' * (-len(binary) % 4)
    with open(path, 'wb') as f:
        f.write(struct.pack('<4sII', b'glTF', 2, 28 + len(text) + len(binary)) + struct.pack('<I4s', len(text), b'JSON') + text
                + struct.pack('<I4s', len(binary), b'BIN\0'))
        f.write(binary)


def made(path, tree):
    """When it was made, s since 1970: by its own word if it has one, as a copy is younger than what it is of"""
    try:
        said = time.mktime(time.strptime(tree['asset']['extras']['generated_at'], '%Y-%m-%dT%H:%M:%S'))
    except (KeyError, TypeError, ValueError):
        return os.path.getmtime(path)
    return min(said, os.path.getmtime(path))


def older_than(path, tree):
    """The board file that this GLB seems to be of, if that was written after it was made: beside it or up to two folders above, by the
    same name or the only one there. None if there is none, or it is older"""
    stem, folder = os.path.splitext(os.path.basename(path))[0], os.path.dirname(os.path.abspath(path))
    for _ in range(3):
        boards = [f for f in os.listdir(folder) if f.endswith('.kicad_pcb')]
        found = [f for f in boards if f[:-10] == stem] or (boards if len(boards) == 1 else [])
        if found:
            board = os.path.join(folder, found[0])
            return board if os.path.getmtime(board) > made(path, tree) + 1 else None
        folder = os.path.dirname(folder)
    return None


def pieces(tree):
    """(primitives, how many there would be with one for each material of a mesh)"""
    every = [[p.get('material') for p in m['primitives']] for m in tree.get('meshes', [])]
    return sum(map(len, every)), sum(len(set(m)) for m in every)


def joined(tree, binary):
    """The same with one primitive for each material of a mesh: places, normals and triangles, which is all that KiCad writes"""
    out, views, accessors = [], [], []

    def raw(index, width):
        a = tree['accessors'][index]
        v = tree['bufferViews'][a['bufferView']]
        start = v.get('byteOffset', 0) + a.get('byteOffset', 0)
        stride = v.get('byteStride') or width
        if stride == width:
            return binary[start:start + a['count'] * width]
        return b''.join(binary[start + i * stride:start + i * stride + width] for i in range(a['count']))

    def add(data, target, **accessor):
        views.append({'buffer': 0, 'byteOffset': sum(map(len, out)) if not views else views[-1]['byteOffset'] + views[-1]['byteLength'],
                      'byteLength': len(data), 'target': target})
        out.append(data)
        accessors.append({'bufferView': len(views) - 1, **accessor})
        return len(accessors) - 1

    for mesh in tree['meshes']:
        groups = {}
        for p in mesh['primitives']:
            if p.get('mode', 4) != 4 or 'indices' not in p:
                raise NotAGlb('a mesh of something else than indexed triangles: not written by KiCad?')
            groups.setdefault((p.get('material'), 'NORMAL' in p['attributes']), []).append(p)
        mesh['primitives'] = []
        for (material, normals), primitives in groups.items():
            places, turned, triangles, count, low, high = [], [], array.array('I'), 0, [], []
            for p in primitives:
                a = tree['accessors'][p['attributes']['POSITION']]
                places.append(raw(p['attributes']['POSITION'], 12))
                if normals:
                    turned.append(raw(p['attributes']['NORMAL'], 12))
                i = tree['accessors'][p['indices']]
                numbers = array.array(TYPES[i['componentType']], raw(p['indices'], SIZES[i['componentType']]))
                triangles.extend(n + count for n in numbers)
                count += a['count']
                low.append(a['min'])
                high.append(a['max'])
            attributes = {'POSITION': add(b''.join(places), 34962, componentType=5126, count=count, type='VEC3',
                                          min=[min(v) for v in zip(*low)], max=[max(v) for v in zip(*high)])}
            if normals:
                attributes['NORMAL'] = add(b''.join(turned), 34962, componentType=5126, count=count, type='VEC3')
            one = {'attributes': attributes, 'indices': add(triangles.tobytes(), 34963, componentType=5125, count=len(triangles), type='SCALAR')}
            mesh['primitives'].append(one if material is None else {**one, 'material': material})
    data = b''.join(out)
    return {**tree, 'accessors': accessors, 'bufferViews': views, 'buffers': [{'byteLength': len(data)}]}, data
