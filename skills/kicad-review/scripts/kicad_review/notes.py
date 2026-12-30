"""PROJECT.review.toml, beside the project: what the person said about the board and what they have accepted. TOML, so that they can
read and change it. Nothing here writes to it but `accept` and `begin`, and those only add.
What the supplies carry stands in PROJECT.power.toml of the kicad-physics skill, for all programs once (`carried`). [supplies] here counts for what that one doesn't say."""
import datetime
import hashlib
import json
import math
import os
import sys
import tomllib

from . import checks, design

START = '''# What a review of this board has to know. Written with the person's answers; change it as you like.
# fab = "who makes it, layers, copper thickness"
# use = "what it runs from, where, how warm"

# Volts and amperes of the supplies belong into PROJECT.power.toml beside this file: `kp power --draft` (kicad-physics skill) prints a first one, and
# `kp power` and `kc route` read it too. Here only what has no path there: the most volts at an input, a reference, or everything without that skill.
# [supplies.VIN]
# volts = 20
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


PHYSICS = os.path.join(os.path.dirname(os.path.realpath(__file__)), '../../../kicad-physics/scripts')


def carried(project, data, said):
    """What PROJECT.power.toml says of the supplies: ({net: {volts, amps, peak}}, {nets on its paths}, {nets it leaves out, looked at}, [lines to tell]), all empty
    without that file"""
    path = project + '.power.toml'
    if not os.path.exists(path):
        return {}, set(), set(), []
    file = os.path.basename(path)
    if not os.path.isdir(PHYSICS):
        return {}, set(), set(), [f'{file} is NOT READ: the kicad-physics skill, which knows its form, is not beside this one']
    if PHYSICS not in sys.path:
        sys.path.append(PHYSICS)
    from kicad_physics import powerfile
    try:
        power = powerfile.read(path)
    except powerfile.Problem as e:
        return {}, set(), set(), [f'NOT READ: {e}']
    pads = [{'ref': ref, 'num': q['num'], 'net': q['net'], 'pin': (q['type'], q['pin']), 'drill': q['hole']} for ref, f in data.get('board', {'footprints': {}})['footprints'].items() for q in f['pads']] or [
        {'ref': ref, 'num': q['num'], 'net': q['net'], 'pin': (q['type'], q['name'])} for ref, p in data['parts'].items() for q in p['pins']]
    bound = powerfile.bind(power, pads)
    unsaid = {net for d in bound.drawn if d.open for net in d.nets}
    supplies = {net: {} if net in unsaid else {'amps': round(n['cont'], 3), 'peak': round(n['peak'], 3)} for net, n in powerfile.needs(bound, pads).items() if not design.is_ground(net)}
    for d in bound.drawn:
        net = next((n for n in d.nets if d.path.way[-1] in (n, n.replace('{slash}', '/'), powerfile.last(n))), None)
        by_name = net and design.volts_in(net)
        if net and d.path.volts and abs(by_name or 0) != d.path.volts:
            supplies[net]['volts'] = math.copysign(d.path.volts, by_name or 1)
    lines = [f'{file} does not fit the design any more: {name}: {why}' for name, why in bound.broken] + [f'{file} leaves open: {name}: {what}' for name, what in bound.questions]
    for name, old in said.get('supplies', {}).items():
        for net, new in supplies.items():
            if name in (net, design.last(net)):
                between = {'volts': (new.get('volts'),) * 2, 'amps': (new.get('amps'), new.get('peak'))}
                if differ := [f'{old[k]:g} {k}, there {low:g}' for k, (low, high) in between.items() if k in old and low is not None and not 0.99 * abs(low) <= abs(old[k]) <= 1.01 * abs(high)]:
                    lines.append(f'{os.path.basename(path_of(project))} says otherwise of {name}: {"; ".join(differ)}. {file} counts: which one is right? Take it out of the other')
    return supplies, {net for d in bound.drawn for net in d.nets}, set(power['skip']), lines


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
        nets = d.of_name(name)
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
