"""Clashes per round of two searches, from the router's logs: rounds.py OUT.png JOINT.log LATE.log"""
import re
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

INK, SOFT = '#191919', '#666666'
fig, ax = plt.subplots(figsize=(9, 3.6))
for path, color, name, at in ((sys.argv[2], '#257de0', 'all 151 nets at once', (60, 45)), (sys.argv[3], '#c2571a', "the MCU's 27 nets, after the other 124", (13.5, 1105))):
    with open(path) as f:
        r = [(int(a), int(b)) for a, b in re.findall(r'round (\d+): \d+ nets in conflict at (\d+)', f.read())]
    ax.plot(*zip(*r), color=color, lw=2)
    ax.plot(*r[-1], 'o', color=color, ms=8, mec='white', mew=2)
    ax.text(*at, name, color=INK, fontsize=10.5, va='center')
ax.set_yscale('log')
ax.set(xlim=(0, 108), ylim=(3, 8000), xlabel='round', yticks=[10, 100, 1000], yticklabels=['10', '100', '1000'])
ax.set_title('Places where nets clash, by round (log scale)', loc='left', fontsize=11, color=INK)
ax.tick_params(colors=SOFT, length=0), ax.xaxis.label.set_color(SOFT)
ax.grid(axis='y', color='#e4e4e4', lw=.8), ax.set_axisbelow(True), ax.minorticks_off()
for s in ax.spines.values():
    s.set_visible(False)
fig.tight_layout(), fig.savefig(sys.argv[1], dpi=130)
