"""Routes some nets of a board that a person works on meanwhile. Takes a kipy Board, open in any KiCad.

The board is read, the router works outside KiCad, and nothing on the board changes till the end. Then it is read again: what no
longer fits is laid again around what is there now, and only then all goes on the board, as one step to undo."""
import collections
import fnmatch
import os
import subprocess
import tempfile
import time

from kicad_agent.boardio import MM, as_laid, lay, ratsnest, snapshot


def nets_in(board, region):
    """Names of nets with a pad in x0, y0, x1, y1 (mm)"""
    a, b, c, d = region
    return {p.net.name for p in board.get_pads() if p.net.name and a <= p.position.x / MM <= c and b <= p.position.y / MM <= d}


def taken_up(board, nets, within):
    """Ids of the tracks and vias a job may lay anew: of its nets, not locked, in no group, all of it inside"""
    grouped = {i.value for g in board.get_groups() for i in g.proto.items}
    ok = lambda p: not within or (within[0] <= p.x / MM <= within[2] and within[1] <= p.y / MM <= within[3])
    return {x.id.value for x, ends in [(t, (t.start, t.end)) for t in board.get_tracks()] + [(v, (v.position,)) for v in board.get_vias()]
            if x.net.name in nets and not x.locked and x.id.value not in grouped and all(map(ok, ends))}


def route(board, router, nets, movable=(), within=None, redo=False, step=0.1, planes=(), costs=None, pairs=(), widths=(), options=(), message='Route', tries=4, during=None):
    """nets: names, with * for any. redo: take up what they have, except what is locked or in a group; otherwise only what is open
    is laid. movable: nets that may give way: they stay as they are unless the room is needed, but for those with something locked, in
    a group or off the router's grid, which are not touched. during: called while the router works (for tests). Returns a dict."""
    t0, spent, work = time.time(), collections.Counter(), tempfile.mkdtemp(prefix='job')
    every = {n.name for n in board.get_nets() if n.name}
    names = {n for n in every if any(fnmatch.fnmatchcase(n, p) for p in nets)}
    if missing := [p for p in nets if not any(fnmatch.fnmatchcase(n, p) for n in every)]:
        raise ValueError(f'no such nets: {missing}')
    give = {n for n in every - names if any(fnmatch.fnmatchcase(n, p) for p in movable)}
    before, laid, result = None, [], f'{work}/result'
    for k in range(tries):
        t = time.time()
        gone = taken_up(board, names, within) if redo else set()
        if give:
            head = snapshot(board, step, planes, names, costs, pairs, gone=gone, within=within, widths=widths)[0][:2000]
            free = taken_up(board, give, None)
            give -= {x.net.name for x in (*board.get_tracks(), *board.get_vias()) if x.net.name in give and x.id.value not in free}
            as_is = as_laid(board, give, head)
            give = {n for n, _ in as_is}
            gone |= taken_up(board, give, None)
            laid = laid or as_is
        text, numbers, _ = snapshot(board, step, planes, names | give, costs, pairs, gone=gone, within=within, widths=widths)
        spent['read'] += time.time() - t
        if text == before:
            break
        before = text
        open(f'{work}/snapshot', 'w').write(text + ''.join(f'laid {i} {corners}\n' for name, corners in laid for i, n in numbers.items() if n == name))
        t = time.time()
        with open(f'{work}/log', 'w') as log:
            process = subprocess.Popen([router, f'{work}/snapshot', result, *options, *(['gentle=1'] if give else []), *(['tidy=1', 'seconds=30'] if k else [])], stderr=log)
            if during:
                during(k)
            if process.wait():
                raise RuntimeError(open(f'{work}/log').read())
        spent['router'] += time.time() - t
        lines = [x.split(maxsplit=2) for x in open(result)]
        laid = [(numbers[int(i)], rest.strip()) for what, i, rest in (x for x in lines if x[0] == 'laid')]
        kept = [x.strip() for x in open(f'{work}/log') if 'stay as they were' in x]
        print(f'  pass {k + 1}: {time.time() - t:.1f} s; {kept[0] if kept else "all new"}', flush=True)
    else:
        raise RuntimeError(f'the board changed during each of {tries} passes; nothing was laid')
    t = time.time()
    items = lay(board, result, numbers, message, gone)
    names |= give
    spent['apply'] = time.time() - t
    still = collections.Counter(e.net.name for e in ratsnest(board))
    return dict(passes=k, laid=len(items), taken_up=len(gone), open={n: still[n] for n in names if still[n]}, seconds=round(time.time() - t0, 1), **{k: round(v, 1) for k, v in spent.items()})
