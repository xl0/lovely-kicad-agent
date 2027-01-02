"""What a plan of `kc route` does to filled copper of other nets, and where no via fits."""
import collections
import math

from kipy.board_types import Via
from kipy.proto.board import board_types_pb2 as bt

from .board import layer_name
from .boardio import PAD, VIA, flat
from .facts import names as some, short
from .room import Area, sides

MM = 1e6
CUT = 5  # mm of others' tracks in a supply's filled copper: less is not worth a word
BALLS = 36  # pads in a grid from which on a part is taken for one that lines must get out from under


def fills(board, planes):
    """{(layer, net): [Area]}: the pieces of its zones on these layers (In1), as they are filled"""
    out = collections.defaultdict(list)
    for z in board.get_zones():
        if z.proto.type == bt.ZT_COPPER and z.net and z.net.name:
            for layer, polygons in z.filled_polygons.items():
                if layer_name(layer).removesuffix('.Cu') in planes:
                    out[layer, z.net.name] += [Area([side for line in (p.proto.outline, *p.proto.holes) for side in sides(flat(line))]) for p in polygons]
    return out


def across(supplies, tracks):
    """(net, layer, whose track, mm of it) wherever one of these tracks lies in the filled copper of another net"""
    for (layer, net), there in supplies.items():
        for t in tracks:
            if not isinstance(t, Via) and t.layer == layer and t.net.name != net:
                (x, y), (u, v) = ((p.x / MM, p.y / MM) for p in (t.start, t.end))
                long = math.dist((x, y), (u, v))
                n = max(1, math.ceil(long / 0.5))
                if mm := sum(any(piece.has((x + (u - x) * (k + 0.5) / n, y + (v - y) * (k + 0.5) / n)) for piece in there) for k in range(n)) * long / n:
                    yield net, layer, t.net.name, mm


def lies_in(supplies, tracks):
    """{net: mm of its tracks in this copper of others}"""
    out = collections.Counter()
    for _, _, whose, mm in across(supplies, tracks):
        out[whose] += mm
    return out


def cuts(supplies, tracks, spared, usual):
    """A line about filled copper of supplies that tracks of others now cut. supplies: `fills` before, of ground the planes only. No rule check minds that; the volts and the heat do"""
    found = collections.defaultdict(lambda: [0, collections.Counter(), collections.Counter()])  # {net: [mm, by layer, by whose tracks]}
    for net, layer, whose, mm in across(supplies, tracks):
        found[net][0] += mm
        found[net][1][layer_name(layer)] += mm
        found[net][2][whose] += mm
    told = [(n, mm, by, whose) for n, (mm, by, whose) in sorted(found.items(), key=lambda x: -x[1][0]) if mm >= CUT]
    if not told:
        return []
    line = 'CUTS FILLED COPPER OF SUPPLIES, which no rule check minds: ' + '; '.join(
        f'{short(n)} {mm:.0f} mm ({", ".join(f"{k} {x:.0f}" for k, x in by.most_common(3))}; most of it by {some([short(w) for w, _ in whose.most_common(5)])})' for n, mm, by, whose in told[:6]) + (f'; and {len(told) - 6} nets more' if len(told) > 6 else '')
    left = [n for n, *_ in told if n not in spared]
    return [line + '. If it carries current: ' + (f'--spare {" ".join(short(n) for n in left[:6])} makes each mm there cost {usual} (NET=TIMES: another price); ' if left else 'a higher price, or --keep-off; ') + 'with --from and the number of this plan only the nets that cut them are laid anew. Then `kp drop` tells what is left']


def no_via_between(parts, rules, nets):
    """Lines about parts with their pads in a grid, as a BGA, where the via that a net class asks for fits nowhere between four of them: nothing gets out from under those.
    nets: those with open lines"""
    out = []
    for part in parts:
        pads = [p for p in part.pads if p.net in nets]
        if len(part.pads) < BALLS or not pads:
            continue
        pitch = min(math.dist(pads[0].at, q.at) for q in part.pads if q.id != pads[0].id)
        turned = math.radians(part.angle)
        way = [(pitch * math.cos(turned + k * math.pi / 2), -pitch * math.sin(turned + k * math.pi / 2)) for k in range(4)]
        within = [p for p in pads if all(any(math.dist((p.at[0] + x, p.at[1] + y), q.at) < 0.02 for q in part.pads) for x, y in way)]
        wants = collections.defaultdict(list)
        for p in within:
            g, layer = rules.group[p.net], rules.layers[0 if part.side == 'front' else -1]
            via = max(rules.size(g, x).via_diameter.opt or rules.size(g, x).via_diameter.min for x in rules.layers) / MM
            copper = p.item.padstack.copper_layers[0]
            size = max(copper.size.x, copper.size.y) / MM
            to_pad = pitch / math.sqrt(2) - size / 2 if copper.shape == bt.PSS_CIRCLE else (pitch - size) / math.sqrt(2)  # from the middle between four to a ball, or to a corner
            clear = rules.row(VIA, g, (PAD, g, None), layer)[0]
            most = 2 * (to_pad - clear)
            if most < via - 1e-6:
                wants[round(via, 3), round(size, 3), clear, round(most, 2)].append(p)
        for (via, ball, clear, most), ps in wants.items():
            out.append(f'NO VIA FITS BETWEEN THE PADS OF {part.ref}, {pitch:.3g} mm apart and {ball:g} wide: {len(ps)} of its lines ask for one of {via:g} mm, and {most:g} is the most with {clear:g} mm of '
                       'clearance. More time does not help: a net class, or a rule area at the part, with a smaller via and a hole that the fab drills')
    return out
