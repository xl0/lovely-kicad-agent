"""Curves for eyes that see a PNG: one strip a vector, the limits of the conditions in red"""
import re

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

from .study import OVER, axis_of, waves


def draw(png, result, wanted, musts):
    out = []
    with_axis = {n: p for n, p in result.plots.items() if axis_of(p) and len(p[axis_of(p)]) > 1}
    for name, plot in with_axis.items():
        x = axis_of(plot)
        asked = [v for v in wanted if not OVER.match(v)] or list(dict.fromkeys([m[0] for m in musts if re.search(r'[(@]', m[0]) and not OVER.match(m[0])])) or [f'v({v})' for v in plot if v != x and '#' not in v and '.' not in v and '@' not in v][:6]
        t = np.real(plot[x])
        fig, axes = plt.subplots(len(asked), sharex=True, squeeze=False, figsize=(10, 1 + 1.9 * len(asked)), layout='constrained')
        for ax, v in zip(axes[:, 0], asked):
            y = np.atleast_1d(waves(plot, v if re.search(r'[(@]', v) else f'v({v})'))
            if x == 'frequency':
                y = 20 * np.log10(np.maximum(y, 1e-30))
                ax.set_xscale('log')
            ax.plot(t, y, lw=1.3, color='#257de0')
            for m in musts:
                if m[0].lower() == v.lower() and x != 'frequency':
                    ax.hlines(m[2], m[3] if m[3] is not None else t[0], m[4] if m[4] is not None else t[-1], color='#c2341a', lw=1.2, ls='--')
            ax.set_ylabel(v + (' dB' if x == 'frequency' else ''), fontsize=9)
            ax.grid(alpha=.3)
            ax.ticklabel_format(axis='y', useOffset=False)
        if x == 'time':
            f, u = next(((f, u) for f, u in ((1, 's'), (1e-3, 'ms'), (1e-6, 'us'), (1e-9, 'ns')) if t[-1] >= f), (1e-12, 'ps'))
            axes[-1, 0].xaxis.set_major_formatter(lambda s, _: f'{s / f:g}')
            axes[-1, 0].set_xlabel(u)
        else:
            axes[-1, 0].set_xlabel('Hz' if x == 'frequency' else x)
        path = png if len(with_axis) == 1 else png.replace('.png', f'-{name}.png')
        fig.savefig(path, dpi=110)
        plt.close(fig)
        out.append(f'{path}  ({", ".join(asked)}{"; dashed: limits" if musts and x != "frequency" else ""})')
    return out
