"""Runs ngspice as a library, each run in a process of its own: it keeps a global state, and some faults end the process.

    run(text) -> Run(plots={'tran1': {'time': array, 'out': array, 'v1#branch': array}}, measures={'name': number}, said=[lines])

ngspice says "done" whatever happened: its return codes are 0 for a circuit that it threw away. So what counts is its text (`FAULT`)."""
import collections
import ctypes
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
from ctypes.util import find_library

import numpy as np

if __name__ != '__main__':
    from .netlist import Wrong

Run = collections.namedtuple('Run', 'plots measures said')
FAULT = re.compile(r'\berror\b|fatal|aborted|timestep too small|no convergence|not converge|failed|unknown (device|model|parameter|subckt)|unrecognized parameter|undefined|not a valid|, ignored|- ignored'
                   r'|can.t find|could not find|no such|singular matrix|too (few|many) param|out of interval|bad syntax|gave up', re.I)
FINE = re.compile(r'spinit|gmin step|source stepping|dynamic gmin|starting|using compat|no error|ngspice.dll cannot|circuit not parsed|any circuits loaded|checkvalid', re.I)


def library():
    """The ngspice to use: $KICAD_SPICE_LIB, a newer one built for this repository, the one of KiCad, the system's"""
    here = os.path.dirname(os.path.realpath(__file__))
    dist = os.path.realpath(f'{here}/../../../../dist')
    prefix = os.environ.get('KICAD_AGENT_PREFIX') or f'{dist}/lovely-kicad'
    for path in (os.environ.get('KICAD_SPICE_LIB'), f'{dist}/ngspice/lib/libngspice.so.0', f'{prefix}/lib/libngspice.so.0', *glob.glob('/usr/lib/*/libngspice.so.0'), *glob.glob('/usr/lib*/libngspice.so.0')):
        if path and os.path.exists(path):
            return os.path.realpath(path)
    if found := find_library('ngspice'):
        return found
    raise Wrong('no ngspice library found. KiCad brings one (libngspice.so.0): set KICAD_SPICE_LIB to its path')


def code_models(path):
    """What ngspice needs beside it for POLY sources and digital parts; [] if this library has none"""
    for d in (os.path.join(os.path.dirname(path), 'ngspice'), *glob.glob('/usr/lib/*/ngspice')):
        if found := sorted(glob.glob(f'{d}/*.cm')):
            return found if d.startswith(os.path.dirname(path)) or path.startswith('/usr/lib') else []
    return []


def run(text, seconds=60, compat='psa', keep=None, allow=''):
    """compat: how makers' models are read, 'psa' for PSpice's language, 'ltpsa' for LTspice's too. keep: only these vectors. allow: a pattern of complaints that are fine here"""
    lib = library()
    with tempfile.TemporaryDirectory(prefix='spice-') as d:
        job = dict(text=text, compat=compat, keep=keep, d=d, lib=lib, models=code_models(lib))
        try:
            done = subprocess.run([sys.executable, '-I', os.path.abspath(__file__)], input=json.dumps(job), text=True, capture_output=True, timeout=seconds)
        except subprocess.TimeoutExpired:
            raise Wrong(f'no result after {seconds:g} s: a shorter .tran, a coarser step, or --seconds') from None
        said = []
        if os.path.exists(f'{d}/log'):
            with open(f'{d}/log') as f:
                said = [l for l in f.read().split('\n') if l.strip()]
        faults = [l for l in dict.fromkeys(said) if FAULT.search(l) and not FINE.search(l) and not (allow and re.search(allow, l, re.I))]
        if faults or done.returncode:
            raise Wrong(explained(faults, said) or f'ngspice ended with {done.returncode}: {" / ".join(said[-3:])}{done.stderr[-300:]}')
        plots = {}
        for path in sorted(glob.glob(f'{d}/*.npz')):
            with np.load(path) as f:
                plots[os.path.basename(path)[:-4]] = {k: f[k] for k in f.files}
    if not plots:
        raise Wrong('nothing was simulated: no .op, .dc, .ac or .tran in it?')
    measures = {m[1].lower(): float(m[2]) for l in said if (m := re.match(r'\s*([a-z_]\w*)\s*=\s*([-+]?[\d.]+e[-+]\d+)', l, re.I))}
    return Run(plots, measures, said)


def explained(faults, said):
    """The complaints with the line after each, which often is the one at fault, and what helps"""
    out = []
    for f in faults[:6]:
        k = said.index(f)
        out.append(f + (f'\n    {said[k + 1]}' if k + 1 < len(said) and re.search(r'line|substitute', f) and said[k + 1] not in faults else ''))
    text = '\n'.join(out)
    if m := re.search(r'singular matrix:\s*check nodes? (\S+)', text):
        text += (f'\n{m[1][:-7]} is in a loop of voltage sources and coils without any resistance: give one some mOhm' if m[1].endswith('#branch') else
                 f'\n{m[1]} has no way for direct current (only capacitors or an open pin?): join it to ground with 1G, or say what it starts at')
    if 'timestep too small' in text:
        text += '\nMostly an edge without a duration, an ideal switch on an inductor, or a model at its limits: give edges ns, switches a resistance, loops some mOhm'
    if re.search(r'no such vector as .*[-+*/]', text):
        text += '\nA .meas takes one vector, no sums. Averages and power: *must avg(v(d)*i(Vd)) < 0.2, or name avg(...), rms(...), integral(...) after the file'
    elif 'failed' in text and '.meas' in text.lower() or 'out of interval' in text:
        text += '\nA .meas found nothing to measure: the level is never reached, or not in this time'
    return text


class Vector(ctypes.Structure):  # vector_info of sharedspice.h
    _fields_ = [('name', ctypes.c_char_p), ('type', ctypes.c_int), ('flags', ctypes.c_short), ('real', ctypes.POINTER(ctypes.c_double)),
                ('complex', ctypes.POINTER(ctypes.c_double)), ('length', ctypes.c_int)]


def worker():
    job = json.load(sys.stdin)
    ng, log = ctypes.CDLL(job['lib']), open(job['d'] + '/log', 'w', buffering=1)
    text, number, ptr = ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p
    ng.ngSpice_AllPlots.restype = ng.ngSpice_AllVecs.restype = ctypes.POINTER(text)
    ng.ngGet_Vec_Info.restype = ctypes.POINTER(Vector)

    def told(line, *_):
        log.write(re.sub(r'^(stderr|stdout) ', '', line.decode(errors='replace')) + '\n')
        return 0
    calls = (ctypes.CFUNCTYPE(number, text, number, ptr)(told), ctypes.CFUNCTYPE(number, text, number, ptr)(lambda *_: 0),
             ctypes.CFUNCTYPE(number, number, ctypes.c_bool, ctypes.c_bool, number, ptr)(lambda status, *_: log.write(f'ngspice gave up with status {status}\n') and 0))
    ng.ngSpice_Init(*calls, None, None, None, None)
    for m in job['models']:
        ng.ngSpice_Command(f'codemodel {m}'.encode())
    if job['compat']:
        ng.ngSpice_Command(f'set ngbehavior={job["compat"]}'.encode())
    lines = [l.encode() for l in job['text'].split('\n')]
    if not any(l.strip().lower() == b'.end' for l in lines):
        lines.append(b'.end')
    if ng.ngSpice_Circ((text * (len(lines) + 1))(*lines, None)):
        log.write('error: ngspice did not take the circuit\n')
        return
    ng.ngSpice_Command(b'run')

    def names(a):
        i = 0
        while a[i]:
            yield a[i].decode()
            i += 1
    for plot in list(names(ng.ngSpice_AllPlots())):
        if plot == 'const':
            continue
        out = {}
        for name in list(names(ng.ngSpice_AllVecs(plot.encode()))):
            if job['keep'] and name not in job['keep'] and name not in ('time', 'frequency'):
                continue
            v = ng.ngGet_Vec_Info(f'{plot}.{name}'.encode()).contents
            if v.length:
                out[name] = np.ctypeslib.as_array(v.real, (v.length,)).copy() if v.real else np.ctypeslib.as_array(v.complex, (v.length, 2)).copy().view(complex)[:, 0]
        if out:
            np.savez(f'{job["d"]}/{plot}', **out)


if __name__ == '__main__':
    worker()
