"""The volts of a design's nets, as far as their names say them. Copied from the review skill's design.py (GROUND, VOLTS, ABOUT,
`volts_in`, `feeds`); here the nets that are one at DC are taken together too: through resistors up to 1 ohm, beads and fuses."""
import re

from . import spec

GROUND = re.compile(r'(GND|VSS|EARTH|CHASSIS)|^0V$', re.I)
VOLTS = re.compile(r'(?<![\dA-Z.,])([+-]?)P?(\d+)(?:V(\d+)|[.,p](\d+)V|V)(?!\d)', re.I)
# a signal about a supply, or what a converter named after its volts has at a pin (12V_VDD)
ABOUT = re.compile(r'(^|[_~{ ])n?(EN|ENABLE|PG|PGOOD|PWRGD|ON|OFF|OK|BAD|DET|DETECT|MON|SENSE|SNS|FB|LED|FLT|FAULT|OC|CTRL|SW|BOOT|DIV|ADC|TP|BUT|BTN|BUTTON|KEY|PHASE|BST|LX|VDRV|DRV)'
                   r'\d*($|[_} ])|\dV?PG$|\dV\d*[_ ]V[A-Z{]+\}?$', re.I)
SUPPLY_FIRST = re.compile(r'[+-]|P?\d+V|P?\d+[.,]\d+V|V(CC|DD|BUS|IN|BAT)|(A|D|IO)V[CD]', re.I)
# the voltage that a TVS of these series lets a net have (its stand-off), from its name
TVS = re.compile(r'(?<![A-Z])(?:SM[ABCD]J|SMF)(\d+(?:\.\d+)?)C?A(?![A-Z0-9])', re.I)


def last(net):
    """A net's name without its sheet."""
    return net.replace('{slash}', '|').split('/')[-1].replace('|', '/')


def is_ground(net):
    return not net.startswith('Net-(') and bool(GROUND.search(last(net)))


def volts_in(name):
    """What a net's name says: +3V3 -> 3.3, 12V_IN -> 12, -5V -> -5; None if nothing, or if it says two things."""
    if name.startswith('Net-(') or ABOUT.search(last(name)) or re.search(r'\dV?\s?[-/]\s?\d', last(name)):
        return None
    found = {(-1 if sign == '-' else 1) * float(f'{a}.{b or c or 0}') for sign, a, b, c in VOLTS.findall(last(name).replace('_', ' '))}
    return found.pop() if len(found) == 1 else None


class Nets:
    """`parts` as read.py writes them: `nets` [names of the nets on its pins], `pins` [[net, pin type]] where KiCad said them."""

    def __init__(self, parts, told=None):
        """`told` {net: V}: what the names don't say, by the net's name with or without its sheet. ValueError if there is no such net."""
        fitted = {ref: p for ref, p in parts.items() if not p['dnp']}
        on = {}    # net: [(ref, pin type)]
        for ref, p in fitted.items():
            for net, kind in p.get('pins') or [(n, '') for n in p.get('nets', [])]:
                on.setdefault(net, []).append((ref, kind))
        parent = {}

        def top(net):
            while net in parent:
                net = parent[net]
            return net
        for ref, p in fitted.items():
            prefix, nets = re.match(r'[A-Za-z]*', ref)[0].upper(), p.get('nets', [])
            ohms = spec.ohms(p['value']) if prefix == 'R' else None
            if len(nets) == 2 and (prefix in ('FB', 'F') or ohms is not None and ohms <= 1) and top(nets[0]) != top(nets[1]):
                parent[top(nets[0])] = top(nets[1])
        said = {}    # {net: V}
        for name, volts in (told or {}).items():
            nets = [n for n in on if n == name] or [n for n in on if last(n).lower() == name.lstrip('/').lower()]
            if not nets:
                close = sorted(n for n in on if name.strip('/').lower() in n.lower())[:5]
                raise ValueError(f'no net {name}' + (f'; with that in the name: {" ".join(close)}' if close else ''))
            said.update(dict.fromkeys(nets, volts))
        groups = {}
        for net in on:
            groups.setdefault(top(net), []).append(net)
        self.group = {}    # net: (volts or None, name to call it by, (ref, value, volts) of a TVS on it or None)
        for nets in groups.values():
            found = {}    # {volts: the net whose name says so}
            for net in nets:
                v = volts_in(net)
                if v is not None and (SUPPLY_FIRST.match(last(net)) or any(
                        kind in ('power_input', 'power_output') or ref.startswith('C') and any(map(is_ground, fitted[ref].get('nets', [])))
                        for ref, kind in on[net])):
                    found[v] = net
            tvs = [(ref, fitted[ref]['value'], float(m[1])) for net in nets for ref, _ in on[net]
                   if (m := TVS.search(fitted[ref]['value'])) and any(map(is_ground, fitted[ref].get('nets', [])))]
            given = {said[n]: n for n in nets if n in said}
            if len(given) > 1:
                raise ValueError(f'{" and ".join(given.values())} are one at DC and were told {" and ".join(f"{v:g} V" for v in given)}')
            if given:
                (v, name), = given.items()
            elif any(map(is_ground, nets)):
                v, name = 0, next(n for n in nets if is_ground(n))
            elif found:
                v = max(found, key=abs)
                name = found[v]
            else:    # a name that someone gave, before one of KiCad's
                v, name = None, min(nets, key=lambda n: (n.startswith('Net-('), len(n), n))
            for net in nets:
                self.group[net] = v, last(name), max(tvs, key=lambda t: t[2]) if tvs else None

    def across(self, part):
        """(volts over a two-pin part or None, the net or nets to call it by, a TVS on them or None); None if it has not two nets."""
        nets = part.get('nets', [])
        if len(nets) != 2 or any(n not in self.group for n in nets):
            return None
        a, b = (self.group[n] for n in nets)
        if a[0] is not None and b[0] is not None:
            high = max(a, b, key=lambda g: abs(g[0]))
            return abs(a[0] - b[0]), high[1], None
        unknown = [g for g in (a, b) if g[0] != 0]
        return None, ' and '.join(dict.fromkeys(g[1] for g in unknown)), max((g[2] for g in unknown if g[2]), key=lambda t: t[2], default=None)
