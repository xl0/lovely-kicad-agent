"""skills/kicad-spice against sums done another way, and against what ngspice would get wrong without a word: 20 s, no KiCad.

    skills/kicad-spice/.venv/bin/python agent-loop/test_spice.py"""
import os
import re
import subprocess
import sys
import tempfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KS, EXAMPLES = f'{ROOT}/skills/kicad-spice/scripts/ks', f'{ROOT}/skills/kicad-spice/examples'
sys.path.insert(0, f'{ROOT}/skills/kicad-spice/scripts')
from kicad_spice import models, study  # noqa: E402
from kicad_spice.netlist import Wrong, read, replaced, value  # noqa: E402

failed = []


def check(what, ok, more=''):
    print(('ok    ' if ok else 'FAIL  ') + what)
    if not ok:
        failed.append(what)
        print('   ', str(more)[:900])


def near(what, got, want, share=0.01):
    check(f'{what}: {got:.5g}, by another way {want:.5g}', abs(got - want) <= share * abs(want))


def ks(*arguments, text=None):
    r = subprocess.run([KS, *arguments], input=text, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def example(name, **changed):
    with open(f'{EXAMPLES}/{name}.cir') as f:
        text = f.read()
    for k, v in changed.items():
        text = replaced(text, k, v)
    text, _ = read(text)
    r, before, _ = study.answered(text)
    return next(iter(r.plots.values())), [study.looked(r, m)[0] for m in study.cases(text)[0]], text


def steps(f, y, t):
    """Runge-Kutta over the times t"""
    out = [np.array(y, float)]
    for a, h in zip(t, np.diff(t)):
        y = out[-1]
        k1 = f(a, y); k2 = f(a + h / 2, y + h / 2 * k1); k3 = f(a + h / 2, y + h / 2 * k2); k4 = f(a + h, y + h * k3)
        out.append(y + h / 6 * (k1 + 2 * k2 + 2 * k3 + k4))
    return np.array(out)


def sums():
    # The energy of a cable in a capacitor, without losses
    p, (top,), _ = example('cable-cut', Cbulk=1e-12, Rcable=1e-6)
    near('cable cut off, one capacitor: highest volts', top, 24 + 20 * np.sqrt(2e-6 / 10e-6), 0.02)
    # The same circuit by equations of our own
    p, (low,), _ = example('rail-short')

    def rail(t, y):
        i, c = y
        g = np.interp(t, (20e-6, 20.1e-6, 25.1e-6, 25.2e-6), (0, 1, 1, 0))
        load = 1 / 25 + (1 / (5e-3 + 20e-3) if g > 0.55 else 0)
        v = (i + c / 15e-3) / (load + 1 / 15e-3)
        return np.array([(5 - i * 20e-3 - v) / 200e-9, (v - c) / 15e-3 / 100e-6])
    t = np.linspace(0, 60e-6, 60001)
    y = steps(rail, (0.2, 4.996), t)
    g = np.interp(t, (20e-6, 20.1e-6, 25.1e-6, 25.2e-6), (0, 1, 1, 0)) > 0.55
    v = (y[:, 0] + y[:, 1] / 15e-3) / (1 / 25 + g / 25e-3 + 1 / 15e-3)
    near('a shorted neighbour on the rail: lowest volts', low, v[t > 10e-6].min(), 0.02)
    # A capacitor that loses capacitance with the volts, and no electrolytic: by its charge
    p, (top,), _ = example('hot-plug', celko=1e-12)

    def plug(t, y):
        i, q = y
        v = 22 * np.tan(q / (20e-6 * 22))
        return np.array([((12 if t > 1e-6 else 0) - i * 30e-3 - v) / 1.5e-6, i - v / 100])
    y = steps(plug, (0.0, 0.0), np.linspace(0, 40e-6, 20001))
    near('plugged in, ceramic capacitors that lose capacitance: highest volts', top, (22 * np.tan(y[:, 1] / (20e-6 * 22))).max(), 0.01)
    # Constant power from a source with resistance: a square root
    p, (low,), _ = example('converter-chain')
    near('converter behind a converter: its input', low, (9 + np.sqrt(81 - 4 * 0.2 * 30)) / 2, 0.002)
    code, out = ks('run', '-', '--nominal', text=replaced(open(f'{EXAMPLES}/converter-chain.cir').read(), 'watts', 105))
    check('  with more watts than V^2 / 4R it collapses, and that is told', code == 3 and out.startswith('FAILS'), out)
    # Watts into thermal resistances and capacitors: the integral
    p, (hot,), _ = example('slow-switch')
    t = np.linspace(0, 5e-3, 200001)
    amps = np.minimum(150, 30 * np.maximum(0, 2000 * t - 3) ** 2)
    watts = (24 - 0.03 * amps) * amps
    near('slowly on into a short: degrees after 5 ms', hot, 50 + sum(np.trapezoid(watts * r / tau * np.exp(-(t[-1] - t) / tau), t) for r, tau in ((0.05, 5e-5), (0.2, 1e-3), (0.4, 2e-2))))
    # Charge shared between two capacitors
    p, worst, _ = example('adc-settling', Cf=470e-12)
    near('ADC pin with 470 pF', worst[1], 24 / 11 * (1 - 8 / 478 * np.exp(-0.9e-6 / (100e3 / 11 * 478e-12))), 0.002)
    # Two poles: the overshoot of a damped oscillation
    p, (top,), _ = example('load-step')
    z = 1e6 / 2 / np.sqrt(2 * np.pi * 1e6 * 1e6)
    near('op-amp on 10 nF: height of the overshoot', top, 0.1 * (1 + np.exp(-np.pi * z / np.sqrt(1 - z * z))), 0.02)
    # The diode carries all of the cable's current at first
    p, (low, amps), _ = example('short-off')
    near('short switched off: volts below ground', -low, 1.05 * 0.025865 * np.log(amps / 1e-6) + amps * 5e-3, 0.02)
    near('  and the diode\'s current falls by V/L', float(np.interp(20e-6, p['time'], p['lcable#branch'])), None or steps(
        lambda t, y: -(1.05 * 0.025865 * np.log(np.maximum(y, 1e-6) / 1e-6 + 1) + y * 55e-3) / 2e-6, (float(np.interp(15.3e-6, p['time'], p['lcable#branch'])),), np.linspace(15.3e-6, 20e-6, 2001))[-1, 0], 0.03)


def misread():
    top = '* t\nV1 in 0 10\n'
    for what, text, words in (
            ('1M for a resistor', top + 'R1 in 0 1M\n.op', 'Meg'), ('1k5', top + 'R1 in 0 1k5\n.op', '1.5k'), ('4R7', top + 'R1 in 0 4R7\n.op', 'write 4.7'), ('1F', top + 'R1 in a 1\nC1 a 0 1F\n.op', 'femto'),
            ('a decimal comma', top + 'R1 in 0 1,5k\n.op', 'point'), ('no title', 'V1 in 0 10\nR1 in 0 1k\n.op', 'title'), ('a/{b*c}', top + '.param p=2\nB1 o 0 V=V(in)/{p*5}\nR1 o 0 1k\n.op', '({p*5})'.replace('p*5', 'b*c')),
            ('a name twice', top + 'RL in 0 1k\nRl in 0 2k\n.op', 'twice'), ('no ground', '* t\nV1 a b 1\nR1 a b 1\n.op', 'called 0'), ('a part without a value', top + 'R1 in 0\n.op', 'token'),
            ('a blank before the unit', top + 'R1 in 0 1 k\n.op', 'blank'), ('a node without a way to ground', top + 'C1 in a 1u\nC2 a 0 1u\n.op', '1G'), ('an unknown model', top + 'D1 in 0 DX\n.op', 'dx')):
        code, out = ks('run', '-', text=text)
        check(f'{what}: refused, and told', code == 1 and words.lower() in out.lower(), out)
    code, out = ks('run', '-', text=top + 'R1 in out 1k\nR2 ouf 0 1k\n.op')
    check('a misspelt node: told before the numbers', code == 0 and 'NODE ouf HAS ONE CONNECTION' in out, out)
    code, out = ks('run', '-', text='* t\nV1 a 0 1\nR1 a 0 1k\nB1 o 0 V=V(b)\nR2 o 0 1k\nR3 b 0 1k\nI1 0 b 1m\n.op')
    check('  a node that an expression reads: nothing said', 'ONE CONNECTION' not in out and re.search(r'v\(o\)\s+1$', out, re.M), out)
    code, out = ks('run', '-', 'v(c)', text='* rings, with a coarse step\nV1 in 0 PWL(0 0 1n 10)\nR1 in a 1\nL1 a c 1u\nC1 c 0 10n\n.tran 100n 12.6u\n*must v(c) < 18.6')
    most = 10 * (1 + np.exp(-np.pi * 0.05 / np.sqrt(1 - 0.05 ** 2)))
    check('a ringing circuit with a coarse step is run finer until it settles', code == 0 and abs(float(re.search(r'at worst ([\d.]+)', out)[1]) - most) < 0.03, f'{most} {out}')


def scripts():
    text = '* t\n.param tau=1m tend={5*tau}\nV1 a 0 1\nR1 a b 1k\nC1 b 0 1u IC=0\n.tran {tau/100} {tend} uic\n*must v(b) > 0.99 from 4.9m : charged\n*vary R1 1% : as bought\n'
    code, out = ks('run', '-', text=text)
    check('.tran with parameters, words after a tolerance', code == 0 and '993.3m' in out and 'to 5m' in out, out)
    code, out = ks('run', '-', text=text.replace('1u IC=0', "Q='1u*V(b)' IC=0"))
    check('IC= at a capacitor with Q=: refused, with what to write', code == 1 and '.ic v(b)=' in out, out)
    code, out = ks('run', '-', text='* t\n.control\nset controlswait\ntran 10u 1m\nmeas tran top MAX v(a)\nfourier 1k v(a)\nplot v(a)\n.endc\nV1 a 0 SIN(0 1 1k)\nR1 a 0 1')
    check('a .control block: its analysis and its .meas are run, the rest is told', code == 0 and 'top = 1' in out and 'LEFT OUT: fourier' in out, out)


def tolerances():
    code, out = ks('run', '-', text='* divider\nV1 in 0 10\nR1 in out 1k\nR2 out 0 1k\n.op\n*must v(out) > 4.96\n*must v(out) < 5.2\n*vary R1 1%\n*vary R2 1%\n*vary V1 9.9..10.1')
    worst = 9.9 * 990 / (990 + 1010)
    check('corners: the worst one is found', code == 3 and 'HOLDS with the values as given: v(out) > 4.96' in out and re.search(r'FAILS at \d of 8: v\(out\) > 4.96: worst ([\d.]+)', out) and
          abs(float(re.search(r'worst ([\d.]+)', out)[1]) - worst) < 1e-3 and 'HOLDS at all of 8: v(out) < 5.2' in out, out)
    many = '* chain\nV1 n0 0 10\n' + '\n'.join(f'R{k} n{k} n{k + 1} 1k' for k in range(8)) + '\nR9 n8 0 1k\n.op\n*must v(n8) > 1.0\n' + '\n'.join(f'*vary R{k} 5%' for k in (*range(8), 9))
    code, out = ks('run', '-', text=many)
    found = re.search(r'worst ([\d.]+)(m?) with', out)
    near('nine tolerances, not all corners: the worst of all', float(found[1]) * (1e-3 if found[2] else 1), 10 * 950 / (950 + 8 * 1050), 0.001)
    code, out = ks('run', '-', text='* t\nV1 a 0 SIN(0 2 1k)\nR1 a b 3\nR2 b 0 1\n.tran 10u 5m\n*must avg(v(b)*i(V1)) > -0.2\n*must avg(-1*v(a)*i(V1)) < 0.6 from 1m to 4m : watts\n*must rms(v(a)) > 1.41 from 1m to 4m')
    watts = re.search(r'< 600m \(watts\): ([\d.]+)m', out)
    check('means over a time: watts, rms', code == 0 and watts and abs(float(watts[1]) - 500) < 1 and re.search(r'rms\(v\(a\)\) > 1.41: 1.414', out), out)
    code, out = ks('run', '-', 'avg(v(a))', 'v(a)', '--from', '1m', '--to', '1.5m', text='* t\nV1 a 0 SIN(0 2 1k)\nR1 a 0 3\n.tran 10u 5m')
    check('  and in the table, between two times', re.search(r'avg\(v\(a\)\): 1.273', out) and re.search(r'mean 1.273, rms 1.414', out), out)
    code, out = ks('run', '-', text='* t\nV1 in 0 10\nR1 in out 1k\nR2 out 0 1k\n.op\n*must v(out) > 5.9\n*must v(out) < 6.6\n*vary R1 1%\n*try R1 620 680 820\n*try R2 1k 1.2k')
    good = [l.split()[:2] for l in out.split('\n') if l.endswith('HOLDS')]
    ends = lambda r, q: [10 * q / (q + r * k) for k in (0.99, 1.01)]
    want = [[f'{r}', n] for r in (620, 680, 820) for q, n in ((1000, '1k'), (1200, '1.2k')) if min(ends(r, q)) > 5.9 and max(ends(r, q)) < 6.6]
    check('which values do, at the corners of the tolerances too', code == 0 and good == want and want, f'{want} {out}')
    for line in ('*must v(out) 3', '*vary R1', '*vary R7 1%', '*must v(out) > 3 from x'):
        code, out = ks('run', '-', text=f'* t\nV1 out 0 1\nR1 out 0 1k\n.op\n{line}')
        check(f'{line!r} is not passed over', code == 1 and line.split()[1] in out, out)


MODELS = '''* some parts
.SUBCKT GOOD in out
C1 in out 1u Rser=10m Rpar=1k ; of LTspice
G1 0 out in 0 1m Rpar=2k noiseless
X1 out inner
.ENDS GOOD
.subckt inner a
R1 a 0 {rx}
D1 a 0 DM
.ends
.param rx=5k
.model DM D(IS=1e-14 mfg=ACME type=silicon Iave=1
+ RS=0.1)
* threshold 3 V, 20 A/V2
.model SWITCH VDMOS(Rg=3 Vto=3 Kp=20 Rd=5m Rs=2m Cgdmax=1n Cgdmin=0.1n Cgs=1n Cjo=0.5n Is=1p mfg=ACME Vds=60 Ron=10m Qg=20n)
.subckt BROKEN a b
R1 a b 1k
'''


def makers():
    with tempfile.TemporaryDirectory() as d:
        path = f'{d}/parts.lib'
        with open(path, 'wb') as f:
            f.write(MODELS.replace('1u R', '1\xb5 R').encode('cp1252'))
        code, out = ks('model', path)
        check('what is in a file', '2 sub-circuits, 2 models' in out, out)
        lines, head, words, notes = models.found(path, 'good')
        text = '\n'.join(lines)
        check('a sub-circuit with all that it needs, nothing of its broken neighbour', '.subckt inner' in text and 'DM' in text and 'rx=5k' in text and 'BROKEN' not in text and 'mfg' not in text, text)
        check("LTspice's resistors inside other parts stand on their own", re.search(r'RC1x\d+rser in n_\w+ 10m\nC1 n_\w+ out 1u\nRC1x\d+rpar in out 1k', text) and 'noiseless' not in text and notes, text)
        code, out = ks('model', path, 'GOOD')
        check('  ngspice takes it', code == 0 and 'finds a working point' in out, out)
        code, out = ks('model', path, 'SWITCH', '--at', '10')
        check('a MOSFET is measured: threshold, on-resistance', re.search(r'threshold .*: 2\.[6-9]\d V', out) and 7 < float(re.search(r'at 10 V, 10 A: ([\d.]+) mOhm', out)[1]) < 20, out)
        code, out = ks('model', path, 'none')
        check('one that is not there: told what is', code == 1 and 'good' in out, out)
        with open(path, 'w') as f:
            f.write('* LTspice Encrypted File\n* Begin: LTspice Encrypted\n')
        code, out = ks('model', path, 'X')
        check('an encrypted one: told', code == 1 and 'encrypted' in out, out)


check('numbers as ngspice reads them', np.allclose([value(x) for x in ('4.7k', '1Meg', '1M', '10uF', '5%', '2mil')], [4700, 1e6, 1e-3, 10e-6, 5, 50.8e-6]) and value('x') is None)
for part in (misread, scripts, tolerances, makers, sums):
    part()
print(f'{len(failed)} failed')
sys.exit(bool(failed))
