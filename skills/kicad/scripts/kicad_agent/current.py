"""What carries current, for `kc route`: from PROJECT.power.toml, which the person and `kp power` of the kicad-physics skill beside this one keep. No file: nothing is said."""
import math
import os
import sys

from kipy.board_types import Via

from .board import layer_name
from .facts import names as some, short

LEAST = 1  # A: from there on a supply's filled copper is spared
MM = 1e6


def carried(path, parts):
    """({net: what it carries, as `needs` of powerfile.py has it}, lines about what of the file does not fit the board). path: of the file"""
    if not os.path.exists(path):
        return {}, []
    beside = os.path.realpath(f'{os.path.dirname(os.path.realpath(__file__))}/../../../kicad-physics/scripts')
    if not os.path.isdir(beside):
        return {}, [f'{os.path.basename(path)} is not looked at: the kicad-physics skill, which reads it, is not beside this one']
    if beside not in sys.path:
        sys.path.append(beside)
    from kicad_physics import powerfile
    try:
        power = powerfile.read(path)
    except powerfile.Problem as e:
        return {}, [f'NOT LOOKED AT: {e}']
    pads = [dict(ref=p.part.ref, num=p.number, net=p.net, pin=(p.item.proto.symbol_pin.type, p.item.proto.symbol_pin.name),
                 drill=p.item.proto.pad_stack.drill.diameter.x_nm / MM if p.item.proto.type == 1 else 0) for part in parts for p in part.pads]
    bound = powerfile.bind(power, pads)
    return powerfile.needs(bound, pads), [f'{os.path.basename(path)} does not fit the board any more: {"; ".join(f"{n}: {why}" for n, why in bound.broken)}'] * bool(bound.broken)


def amps(need):
    return f'{need["cont"]:.2g} A' + (f', {need["peak"]:.2g} for {need["seconds"]:g} s' if need['peak'] > need['cont'] else '')


def as_wide(needs, nets, parts, rules):
    """{net: mm} for those of `nets` whose current wants more than their class's width, if such a track gets to all of the net's pads: near them it may be half as wide.
    A small pin would stay open: `too_thin` tells of its net"""
    least = {}  # {net: mm, the narrow side of its smallest pad}
    for p in (p for part in parts for p in part.pads):
        size = p.item.padstack.copper_layers[0].size
        least[p.net] = min(least.get(p.net, math.inf), min(size.x, size.y) / MM)
    out = {}
    for n in nets & needs.keys():
        want = math.ceil(needs[n]['width'][0] * 10 - 1e-6) / 10
        sizes = [rules.size(rules.group[n], x).track_width for x in rules.layers]
        if want / 2 <= least[n] and want > max(s.opt or s.min for s in sizes) / MM and all(not s.HasField('max') or want <= s.max / MM for s in sizes):
            out[n] = want
    return out


def too_thin(needs, tracks, poured):
    """A line about nets whose new tracks are all thinner than their current wants for heat. tracks: new ones; poured: nets with a zone, which carries the most"""
    widest = {}
    for t in tracks:
        if not isinstance(t, Via) and t.net.name in needs and t.net.name not in poured:
            widest[t.net.name] = max(widest.get(t.net.name, (0, None)), (t.width / MM, layer_name(t.layer)))
    out = []
    for n, (w, layer) in sorted(widest.items()):
        want = needs[n]['width'][layer not in ('F.Cu', 'B.Cu')]
        if want > w + 0.0005:
            out.append((n, w, layer, want))
    return [f'TOO THIN FOR ITS CURRENT: ' + some([f'{short(n)} carries {amps(needs[n])}, which wants {want:.2f} mm on {layer}, and has {w:g} mm at its widest;' for n, w, layer, want in out], 6).rstrip(';')
            + '. Lay it again: --width ' + ' '.join(f"'{n}={want + 0.0499:.1f}'" for n, *_, want in out[:6])] if out else []
