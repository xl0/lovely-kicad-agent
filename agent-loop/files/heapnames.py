#!/usr/bin/python3
"""Who holds the heap, by name: a tree of callers over the accounts that memory_test.py --out leaves.

    agent-loop/files/heapnames.py NAME ACCOUNT [--less ACCOUNT] [--least 20] [--deep 30] [--under FUNCTION] [--flat]

NAME: the build, dist/NAME, whose debug files are still on the build host: the names come from there once, into $TMPDIR/heapnames-NAME.
--less: only what is there beyond that account (growth, or a lower one below zero). --least: MB (a fraction is fine) from which a line is told.
--under: only stacks through a function with this in its name, from there on. --flat: a list of functions, each with all that is held under it.
Functions of the C++ library and unnamed ones are left out of the tree.
"""
import argparse
import bisect
import collections
import gzip
import os
import re
import subprocess
import tempfile

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument('name')
p.add_argument('account')
p.add_argument('--less')
p.add_argument('--least', type=float, default=20)
p.add_argument('--deep', type=int, default=30)
p.add_argument('--under')
p.add_argument('--flat', action='store_true')
a = p.parse_args()
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MAIN = os.path.dirname(subprocess.run(['git', '-C', ROOT, 'rev-parse', '--path-format=absolute', '--git-common-dir'], capture_output=True, text=True, check=True).stdout.strip())
CACHE = f'{tempfile.gettempdir()}/heapnames-{a.name}'
os.makedirs(CACHE, exist_ok=True)


def names(file):
    """([address], [name]) of a file's functions, by address"""
    kept = f'{CACHE}/{os.path.basename(file)}.gz'
    build = lambda text: re.search(r'Build ID: (\w+)', text)[1]
    local = f'{MAIN}/dist/{a.name}/{"bin" if file.endswith(("kiface", "/kicad", "kicad-cli")) else "lib"}/{os.path.basename(file)}'
    if not os.path.exists(kept):
        with open(f'{MAIN}/build/host') as f:
            host = f.read().strip()
        want = build(subprocess.run(['readelf', '-n', local], capture_output=True, text=True, check=True).stdout) if os.path.exists(local) else ''
        command = f'''cd work/projects/lovely-kicad-agent-build/build/{a.name} && f=$(find . -name "{os.path.basename(file)}*" -type f | head -1) && [ -n "$f" ] &&
            readelf -n "$f" | grep -q {want or "x"} && nm -C --defined-only "$f" | gzip'''
        r = subprocess.run(['ssh', host, command], capture_output=True) if want and re.search('kiface|libki|kicad', os.path.basename(file)) else None
        data = r.stdout if r and r.stdout else gzip.compress(subprocess.run(['nm', '-DC', '--defined-only', local if os.path.exists(local) else file], capture_output=True).stdout)
        with open(kept, 'wb') as f:
            f.write(data)
    found = []
    with gzip.open(kept, 'rt', errors='replace') as f:
        for line in f:
            parts = line.rstrip('\n').split(' ', 2)
            if len(parts) == 3 and parts[1] in 'tTwWiu':
                found.append((int(parts[0], 16), parts[2]))
    found.sort()
    return [x for x, _ in found], [y for _, y in found]


def read(path):
    """{stack: bytes}, outermost first"""
    held = collections.Counter()
    with open(path) as f:
        next(f)
        for line in f:
            size, _, *frames = line.split(' ')
            held[tuple(reversed([x.strip() for x in frames]))] += float(size)
    return held


held = read(a.account)
if a.less:
    held.subtract(read(a.less))
tables, told = {}, {}


def name(frame):
    if frame not in told:
        file, _, at = frame.rpartition('+')
        if file not in tables:
            tables[file] = names(file)
        addresses, functions = tables[file]
        i = bisect.bisect_right(addresses, int(at, 16)) - 1
        text = functions[i] if i >= 0 else ''
        text = re.sub(r'\[(abi|clone)[^]]*\]|\bconst\b', '', text)
        while (shorter := re.sub(r'<[^<>]*>', '', text)) != text:
            text = shorter
        text = re.sub(r'\(.*', '', text) if not text.startswith('(anonymous') else text.split('(anonymous namespace)::', 1)[-1].split('(')[0]
        told[frame] = f'{text.strip()}' if text else f'? {os.path.basename(file)}'
    return told[frame]


def plain(function):
    return not re.search(r'(^|\s)(std|__gnu_cxx|tl|BS)::|^\?|operator new|^_|^(g|gtk|gdk)_|^start_thread|^clone|::allocat|^void$|^$', function)


tree, flat, total = collections.Counter(), collections.Counter(), 0
for stack, size in held.items():
    path = [f for f in dict.fromkeys(name(x) for x in stack) if plain(f)]
    if a.under:
        k = next((k for k, f in enumerate(path) if a.under in f), None)
        if k is None:
            continue
        path = path[k:]
    total += size
    for f in path:
        flat[f] += size
    for k in range(min(len(path), a.deep) + 1):
        tree[tuple(path[:k])] += size
print(f'{total / 2**20:.1f} MB in all')
if a.flat:
    for f, size in flat.most_common():
        if size >= a.least * 2**20:
            print(f'{size / 2**20:8.1f}  {f}')
else:
    children = collections.defaultdict(list)
    for path, size in tree.items():
        if path and abs(size) >= a.least * 2**20:
            children[path[:-1]].append((size, path))

    def tell(path, depth):
        for size, child in sorted(children[path], reverse=True):
            print(f'{size / 2**20:8.1f}  {"  " * depth}{child[-1]}')
            tell(child, depth + (len(children[path]) > 1))  # a chain of single callers needs no steps

    tell((), 0)
