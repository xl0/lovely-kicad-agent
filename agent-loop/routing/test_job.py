#!/usr/bin/env python3
"""A person at work on the board during a job: what is not the job's stays as it is, and the result has no new errors.

    test_job.py DIR OUT NET,NET* [X0,Y0,X1,Y1]        DIR: routed by `lab.py batch`. A region takes all nets with a pad in it instead

Takes up the job's nets but for one locked track, starts the job, and while the router works lays three tracks where the lines
were, and moves a part."""
import collections
import fnmatch
import json
import sys

import lab
import job
from kicad_agent.boardio import MM, refill
from kipy.board_types import Track
from kipy.geometry import Vector2
from kipy.proto.board import board_types_pb2 as bt


def errors(directory, person=frozenset(), laid=None):
    """DRC errors by kind, without those that the person made: between their items and any that the job (laid) did not lay"""
    lab.violations(directory)
    found = [(v['type'], {i['uuid'] for i in v['items']}) for v in json.load(open(f'{directory}/drc.json'))['violations']]
    return collections.Counter(kind for kind, ids in found if not (ids & person and not ids & (laid or set())))


def main():
    source, out, nets = sys.argv[1], sys.argv[2], sys.argv[3].split(',')
    region = tuple(map(float, sys.argv[4].split(','))) if len(sys.argv) > 4 else None
    person, before = {}, errors(source)
    with lab.opened(lab.copy_of(source, out), save=True) as board:
        copper = lambda: {x.id.value: x for x in (*board.get_tracks(), *board.get_vias())}
        poured = {z.net.name for z in board.get_zones() if z.proto.type == bt.ZT_COPPER and z.net}
        if region:
            nets = sorted(job.nets_in(board, region) - poured)
        mine = {n.name for n in board.get_nets() if n.name not in poured and any(fnmatch.fnmatchcase(n.name, p) for p in nets)}
        tracks = [x for x in copper().values() if x.net.name in mine and hasattr(x, 'start')]
        locked, ways = tracks[0], [t for t in tracks[1:] if t.length() > 4 * MM][:3]
        locked.locked = True
        board.update_items([locked])
        board.remove_items([x for x in copper().values() if x.net.name in mine and x.id.value != locked.id.value])
        refill(board)
        start = copper()
        part = next(f for f in board.get_footprints() if any(p.net.name in mine for p in f.definition.pads) and len(f.definition.pads) < 4)
        other = next(n for n in board.get_nets() if n.name in poured)

        def during(k):
            if k:
                return
            new = []
            for t in ways:
                (x, y), dx, dy = ((t.start.x + t.end.x) / 2, (t.start.y + t.end.y) / 2), t.end.x - t.start.x, t.end.y - t.start.y
                s = Track()
                s.layer, s.width, s.net, n = t.layer, t.width, other, (dx * dx + dy * dy) ** 0.5 / (0.4 * MM)
                s.start, s.end = Vector2.from_xy(round(x - dy / n), round(y + dx / n)), Vector2.from_xy(round(x + dy / n), round(y - dx / n))
                new.append(s)
            commit = board.begin_commit()
            person.update({i.id.value: i for i in board.create_items(new)})
            part.position = Vector2.from_xy(part.position.x + 300000, part.position.y)
            board.update_items([part])
            board.push_commit(commit, 'person')

        result = job.route(board, lab.ROUTER, sorted(mine), redo=True, options=['threads=4', 'seconds=60', 'tidy=5'], during=during)
        end = copper()
        changed = [i for i, x in {**start, **person}.items() if i not in end or end[i].proto != x.proto]
    moved = {part.id.value, *(p.id.value for p in part.definition.pads)}
    more = errors(out, moved | set(person), set(end) - set(start) - set(person)) - before
    print(result)
    print(f'{len(mine)} nets, moved {part.reference_field.text.value}; changed or gone of what was not the job\'s: {len(changed)}; new errors: {dict(more)}')
    sys.exit(bool(changed or more or result['open'] or result['passes'] < 2))


if __name__ == '__main__':
    main()
