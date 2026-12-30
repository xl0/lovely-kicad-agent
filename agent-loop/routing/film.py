"""Shows a search from inside: builds a copy of the router or placer that writes down its state as it goes, runs it on the text that a plan
was made from, and draws chosen moments side by side. For people, and to see why a search doesn't come to its end.

    film.py router SNAPSHOT OUT.png --at 1 3 6 10 20 tidy --window 95,72,226,140 [seconds=52 tidy=15 threads=4 ...]
    film.py placer BOARD    OUT.png --at 0 12 end         --window 114,54,186,134 [seconds=30 seeds=3 threads=3 ...]

SNAPSHOT is `snapshot0` of a plan of `kc route`, BOARD the `board` or `bare` of one of `kc place`. --at: rounds of the router, or `legal`, `polish`,
`tidy`; states of the placer's first try by number, 13 with straight lines and some 10 with laid ones, then `end`. The snapshot has the net names of the
design in it. Needs g++ and matplotlib (that of the system will do)."""
import argparse
import math
import os
import re
import subprocess
import tempfile

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RED, BLUE, HOT = '#c23b3b', '#3563c9', '#ff9d00'
# What goes into the copies: (after or before this text, the new text)
ROUTER = [('// Lines side by side from one row of pads to another, in this order', '''void film( const string& name )
{
    ofstream o( "film-" + name );
    for( auto& n : nets ) if( n.pours.empty() ) for( auto& p : n.paths )
    {
        for( Cell s : p.states ) { Cell q = s % NXY; int L = s / NXY; o << cx( q % NX ) << "," << cy( q / NX ) << "," << L << "," << ( layerRoutable[L] && taken( trackMap( n.cls, L ), q ) > 1 ) << " "; }
        o << "\\n";
    }
}
'''), ('        if( bad < least ) { least = bad; since = it; }', '        film( to_string( it ) );\n'), ('    if( talk ) cerr << "legal: "', '    film( "legal" );\n'),
          ('    // Then, for as long as there is time: a net takes', '    film( "polish" );\n'), ('    // Between two cells a diagonal comes some um closer', '    film( "tidy" );\n')]
PLACER = [('Result anneal( int seed )\n{', '''int filmed = 0;
template <class S2> void film( const State& s, const S2& s2, const string& name, double T )
{
    ofstream o( "film-" + name ); o << "# " << T << " " << s.wire << " " << s.cross << " " << s.over << "\\n";
    for( size_t i = 0; i < parts.size(); i++ ) o << "p " << i << " " << s.at[i].x << " " << s.at[i].y << " " << s.ang[i] << " " << parts[i].free << "\\n";
    for( int e = 0; e < NE; e++ ) if( s.enet[e] >= 0 ) o << "l " << s.ax[e] << " " << s.ay[e] << " " << s.bx[e] << " " << s.by[e] << " " << s.elayer[e] << "\\n";
}
'''), ('const int m = movers[rnd() % movers.size()], q = -1 - m;', 'if( seed == 1 && k % max( 1l, (long) moves / 12 ) == 0 ) film( s, s2, to_string( filmed++ ), T );\n            '),
          ('    Result r; r.at = s.at;', '    if( seed == 1 ) film( s, s, "end", 0 );\n')]


def built(what, changes, d):
    with open(f'{ROOT}/router/{what}.cpp') as f:
        text = f.read()
    for at, new in changes:
        if text.count(at) != 1:
            raise SystemExit(f'{what}.cpp has changed: {at!r} is there {text.count(at)} times')
        text = text.replace(at, new + at)
    with open(f'{d}/{what}.cpp', 'w') as f:
        f.write(text)
    subprocess.run(['g++', '-O3', '-fopenmp', '-std=c++20', '-o', f'{d}/{what}', f'{d}/{what}.cpp'], check=True)
    return f'{d}/{what}'


def router(ax, path):
    lines, colours, hot, vias = [], [], [], []
    with open(path) as f:
        for p in ([tuple(map(float, q.split(','))) for q in l.split()] for l in f):
            for a, b in zip(p, p[1:]):
                if a[2] == b[2]:
                    lines.append([a[:2], b[:2]]), colours.append(BLUE if a[2] else RED)
                else:
                    vias.append(a[:2])
            hot += [q[:2] for q in p if q[3]]
    ax.add_collection(LineCollection(lines, colors=colours, linewidths=.7))
    ax.scatter(*zip(*vias or [(0, 0)]), s=3, c='k', zorder=3, linewidths=0)
    ax.scatter(*zip(*hot or [(0, 0)]), s=9, c=HOT, zorder=4, alpha=.55, linewidths=0)


def placer(ax, path, board):
    yards, edges, lines, colours = {}, [], [], []
    with open(board) as f:
        for k in map(str.split, f):
            if k and k[0] == 'yard':
                yards.setdefault(int(k[1]), []).append([(float(x), float(y)) for x, y in zip(k[4::2], k[5::2])])
            elif k and k[0] == 'edge':
                edges.append([tuple(map(float, k[1:3])), tuple(map(float, k[3:5]))])
    with open(path) as f:
        for k in map(str.split, f):
            if k[0] == 'p':
                x, y, a = map(float, k[2:5])
                c, s, free = math.cos(math.radians(a)), math.sin(math.radians(a)), k[5] == '1'
                for q in yards.get(int(k[1]), ()):
                    ax.add_patch(plt.Polygon([(x + u * c + v * s, y - u * s + v * c) for u, v in q], fc='#7cc48d' if free else '#dddddd', ec='#1d7a36' if free else '#9a9a9a', lw=.6, zorder=2))
            elif k[0] == 'l':
                v = list(map(float, k[1:5]))
                lines.append([v[:2], v[2:]]), colours.append(RED if k[5] == '0' else BLUE)
    ax.add_collection(LineCollection(lines, colors=colours, linewidths=.6, zorder=3))
    ax.add_collection(LineCollection(edges, colors='k', linewidths=.8))


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('what', choices=['router', 'placer']), a.add_argument('text'), a.add_argument('out'), a.add_argument('--at', nargs='+', required=True)
    a.add_argument('--window', required=True), a.add_argument('--columns', type=int, default=3), a.add_argument('--keep', help='a folder for the states and the log')
    a, more = a.parse_known_args()
    x0, y0, x1, y1 = map(float, a.window.split(','))
    text = os.path.abspath(a.text)
    d = a.keep or tempfile.mkdtemp()
    os.makedirs(d, exist_ok=True)
    done = subprocess.run([built(a.what, ROUTER if a.what == 'router' else PLACER, d), text, f'{d}/result', 'seed=1', *more], cwd=d, stderr=subprocess.PIPE, text=True, check=True)
    with open(f'{d}/log', 'w') as f:
        f.write(done.stderr)
    clashes = dict(re.findall(r'round (\d+): (\d+ nets in conflict at \d+ places)', done.stderr))
    rows = math.ceil(len(a.at) / a.columns)
    wide = 5.2 if a.what == 'router' else 4.4
    figure, axes = plt.subplots(rows, a.columns, figsize=(wide * a.columns, (wide * (y1 - y0) / (x1 - x0) + .42) * rows), squeeze=False)
    for ax in axes.flat[len(a.at):]:
        ax.axis('off')
    for ax, at in zip(axes.flat, a.at):
        if a.what == 'router':
            router(ax, f'{d}/film-{at}')
            title = f'round {at}: {clashes[at]}' if at in clashes else f'after "{at}"'
        else:
            placer(ax, f'{d}/film-{at}', text)
            with open(f'{d}/film-{at}') as f:
                T, wire, cross, over = map(float, f.readline().split()[1:])
            title = f'{at}: {wire:.0f} mm, {cross:.0f} crossings, {over:.0f} mm overlap' + (f', T {T:.2g}' if T else '')
        ax.set(xlim=(x0, x1), ylim=(y1, y0), aspect='equal', xticks=[], yticks=[])
        ax.set_title(title, fontsize=10, loc='left')
    figure.tight_layout()
    figure.savefig(a.out, dpi=110)
    print(a.out, d)


main()
