"""PROJECT.review.toml, beside the project: what the person said about the board and what they have accepted. TOML, so that they can
read and change it. Nothing here writes to it but `accept` and `begin`, and those only add."""
import datetime
import hashlib
import json
import os
import tomllib

from . import checks
from .design import last

START = '''# What a review of this board has to know. Written with the person's answers; change it as you like.
# fab = "who makes it, layers, copper thickness"
# use = "what it runs from, where, how warm"

# A supply: its volts (most and least if they vary), the most it carries, and which of its loads take how much.
# [supplies."+5V"]
# volts = 5.0
# amps = 2.0

# What is plugged in, and whether from outside (a person can touch it, a long cable).
# [connectors]
# J1 = "USB-C from a PC or a charger"
'''


def path_of(project):
    return project + '.review.toml'


def read(project):
    path = path_of(project)
    if not os.path.exists(path):
        return {}
    with open(path, 'rb') as f:
        try:
            return tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise SystemExit(f'kr: {path}: {e}')


def begin(project):
    path = path_of(project)
    if not os.path.exists(path):
        with open(path, 'x') as f:
            f.write(START)
    return path


def fingerprint(d, about):
    """Of parts, pins and nets as they are now: another one tells that what was accepted is another thing today."""
    seen = []
    for name in sorted(about):
        part = d.parts.get(name) or d.parts.get(name.partition('.')[0])
        nets = [n for n in d.nets if n == name or last(n) == name]
        if part:
            seen.append([name, part['value'], part['footprint'], sorted([q['num'], q['net'] or ''] for q in part['pins'])])
        elif nets:
            seen.append([name, sorted([r, q['num'], d.parts[r]['value']] for n in nets for r, q in d.nets[n])])
        else:  # a check of the whole board ('wick:in_pads'): what it says, with its count and places
            seen.append([name, sorted(text for _, _, who, text in checks.run(d) if name in who)])
    return hashlib.sha1(json.dumps(seen).encode()).hexdigest()[:12]


def accept(d, project, what, about, why):
    entry = {'what': what, 'about': sorted(about), 'why': why, 'date': datetime.date.today().isoformat(), 'was': fingerprint(d, about)}
    with open(begin(project), 'a') as f:
        f.write('\n[[accepted]]\n' + ''.join(f'{k} = {json.dumps(v, ensure_ascii=False)}\n' for k, v in entry.items()))
    return entry


def standing(d, notes):
    """[(entry, whether it still holds)] of what was accepted."""
    return [(a, a.get('was') in (None, fingerprint(d, a.get('about', [])))) for a in notes.get('accepted', [])]
