#!/usr/bin/env python3
"""`kc` as ever, and in the end where the time of a plan went: each search (what it was given, what it took), rule checks, fills, the rest.

    route_times.py -p PROJECT route ...      in the environment of `kc` (KICAD_AGENT_PREFIX: that of the KiCad which has the project open; the skill's Python)"""
import atexit
import functools
import os
import runpy
import sys
import time

sys.path[:0] = [f'{os.path.dirname(os.path.abspath(__file__))}/../../skills/kicad/scripts', f'{os.environ["KICAD_AGENT_PREFIX"]}/python']
from kicad_agent import route  # noqa: E402

begun, took, depth = time.time(), [], []


def watched(name, what=lambda *a: ''):
    real = getattr(route, name)

    @functools.wraps(real)
    def f(*a, **more):
        t = time.time()
        depth.append(name)
        try:
            return real(*a, **more)
        finally:
            depth.pop()
            if not depth:  # what one of them calls is in its time
                took.append((t - begun, time.time() - t, name, what(*a)))
    setattr(route, name, f)


watched('router', lambda d, k, text, options, threads, seeds: f'{k}: ' + ' '.join(x for x in options if x.startswith(('seconds', 'tidy', 'polish', 'gentle'))) + f' seeds={seeds}')
for name_ in 'judged', 'refill', 'lay', 'copied', 'ratsnest', 'snapshot', 'copper', 'as_laid', 'pushed_through', 'picture':
    watched(name_)


def told():
    whole, sums = time.time() - begun, {}
    for at, s, name, what in took:
        if name == 'router' or s > 2:
            print(f'{at:6.1f} s  {s:6.1f} s  {name} {what}')
        n, all_ = sums.get(name, (0, 0))
        sums[name] = n + 1, all_ + s
    print(f'{whole:.1f} s in all: ' + ', '.join(f'{name} {s:.1f} ({n})' for name, (n, s) in sorted(sums.items(), key=lambda x: -x[1][1])) + f', the rest {whole - sum(s for _, s in sums.values()):.1f}')


atexit.register(told)
sys.argv[0] = 'kc'
runpy.run_module('kicad_agent', run_name='__main__', alter_sys=True)
