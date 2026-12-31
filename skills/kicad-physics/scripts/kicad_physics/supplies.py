"""What the netlist says about supplies, for `kp power`: which nets look like one, a first PROJECT.power.toml, the diodes that protect a plug.
Standard library only; the board as dump.py has it. All of it is a guess by names, pin types and part references, and told as one."""
import fnmatch
import json
import re

from .powerfile import is_ground, last, pin_of, volts_of

SUPPLY = re.compile(r'^[+-]\d|^\+|(^|_)(V(CC|DD|BUS|BAT|BATT|IN|OUT|SYS|EE|PP|REF|MOT|M|S|DDA|DDIO|CCA|CCIO|CCB)|PWR|BATT?|AVDD|DVDD|AVCC|DVCC|IOVDD)($|[\d_+-])|(^|_)P?\d+V\d*($|_)', re.I)
ABOUT = re.compile(r'(^|[_~])n?(EN|ENABLE|PG|PGOOD|PWRGD|ON|OFF|OK|DET|DETECT|MON|SENSE|SNS|FB|LED|FLT|FAULT|OC|CTRL|BOOT|DIV|ADC|TP|BTN|BUT|BST|DRV|VDRV|PHASE|MODE|ISET)\d*($|_)|\dV\S*_V(DD|CC)$', re.I)   # a signal about a supply, or what a converter named after its volts has at a pin (12V_VDD)
PLUG = re.compile(r'(J|P|CN|CON|USB|BT|BAT|TB)\d')
NO_CHIP = re.compile(r'(C|R|RS|RN|RV|L|D|Q|F|FB|TP|H|MH|FID|NT|JP|SW|S|Y|M|K|LED)\d')
OUT = re.compile(r'^P?(V?OUT\d*|VO\d*|REGOUT)$', re.I)
SWITCH = re.compile(r'^(SW|LX|PH|PHASE)\d*$', re.I)
IN = re.compile(r'^P?(V?IN\d*|VI|INPUT)$', re.I)
SWITCHER = re.compile(r'\b(buck|boost|step.?(down|up)|DC.?DC|switching|converter|module|charge pump)', re.I)
TVS = re.compile(r'\bTVS|transient|\bESD\b|SM[ABCD]J\d|SM6T|P6[SK]|PESD|TPD\d+E|USBLC|PRTR|RCLAMP|PUSB\d|SP\d{4}|\bIP4\d{3}|varistor', re.I)
POWER_IN, POWER_OUT = 8, 9       # KiCad's EPT_POWER_INPUT, EPT_POWER_OUTPUT


def little(value):
    """Whether a resistor's value says 0.1 ohm or less: 0R, R005, 5mΩ, 0.01, R_0R001_0805"""
    for i, w in enumerate(re.split(r'[\s/;_]', value)):
        if (m := re.fullmatch(r'(\d*)[Rr](\d*)', w)) and (m[1] or m[2]):
            return float(f'{m[1] or 0}.{m[2] or 0}') <= 0.1
        if m := re.fullmatch(r'(\d+(?:\.\d+)?)m(?:R|Ω|[Oo]hms?)?', w):
            return float(m[1]) <= 100
        if i == 0 and re.fullmatch(r'0|0*\.\d+', w):
            return float(w) <= 0.1
    return False


class Netlist:
    def __init__(self, d):
        self.d, self.on, self.of = d, {}, {}
        for i, p in enumerate(d['pads']):
            if not d['parts'].get(p['ref'], {}).get('dnp'):
                self.of.setdefault(p['ref'], []).append(p)
                if p['net']:
                    self.on.setdefault(p['net'], []).append(p)
        names = [last(n) for n in self.on]
        self.name = lambda n: last(n) if names.count(last(n)) == 1 else n.replace('{slash}', '/')

    def nets(self, ref):
        return list(dict.fromkeys(p['net'] for p in self.of[ref] if p['net']))

    def looks(self):
        """{net: [why]} for the nets that look like supplies"""
        d, out = self.d, {}
        filled = {z['net'] for z in d['zones']}
        wide = lambda n: max((s[1] or 0 for s in d['sizes'].get(n, {}).values()), default=0)
        usual = min((wide(n) for n, c in d['nets'].items() if c['class'] == 'Default' and wide(n)), default=0)
        for net, pads in self.on.items():
            if is_ground(net) or net.startswith('unconnected-') or len(pads) < 2:
                continue
            pins = sum(p['pin'][0] in (POWER_IN, POWER_OUT) for p in pads)
            feeds = pins or any(re.match(r'(C|F|FB)\d', p['ref']) for p in pads)     # and no signal of that level (SCL_1V8)
            why = ['its name'] * bool(feeds and SUPPLY.search(last(net)) and not ABOUT.search(last(net)) and not net.startswith('Net-(')) + ['a zone'] * (net in filled)
            why += [f'{pins} supply pins'] * (pins > 1) + [f"class {d['nets'][net]['class']}"] * (usual and wide(net) >= 2 * usual and d['nets'][net]['class'] != 'Default')
            if why:
                out[net] = why
        return out

    def missing(self, bound, power):
        """[(net, [why])] of those that no way of the file has and [skip] does not name, and what [skip] names that is no net"""
        seen = {n for b in bound.drawn for n in b.nets} | {n for p in power['paths'] for n in p.way[::2] + (p.back or ())[::2]}
        named = lambda net, names: any(fnmatch.fnmatchcase(x, n) for x in (net, last(net), net.replace('{slash}', '/')) for n in names)
        return ([(self.name(n), why) for n, why in self.looks().items() if n not in seen and last(n) not in seen and not named(n, power['skip'])],
                [s for s in power['skip'] if not any(named(n, [s]) for n in self.on)])

    # ---- protection

    def diodes(self, protect):
        """[{ref, surge, lines: [(net, pads of it, plug, the plug's pads)], ground: (net, pads of it, plug's pads) or None, why: what is not clear}]:
        parts that are TVS diodes by their value or description, and those of [protect]; pads as indices"""
        index = {}
        for i, p in enumerate(self.d['pads']):
            index.setdefault((p['ref'], p['net']), []).append(i)
        out = []
        for ref in self.of:
            part = self.d['parts'].get(ref, {})
            if ref not in protect and not (re.match(r'(D|TVS|U|Z|RV|VR)\d', ref) and TVS.search(f"{part.get('value')} {part.get('about')} {part.get('footprint')}")):
                continue
            grounds = [n for n in self.nets(ref) if is_ground(n)]
            lines = [(n, index[ref, n], plug, index[plug, n]) for n in self.nets(ref) if not is_ground(n) and not n.startswith('unconnected-')
                     for plug in list(dict.fromkeys(p['ref'] for p in self.on[n] if PLUG.match(p['ref'])))[:1]]
            ground = next(((g, index[ref, g], index[plug, g]) for g in grounds for *_, plug, _ in lines if (plug, g) in index), None)
            why = ('no plug on its lines' if not lines else 'on no ground net' if not grounds else
                   f'its plug {lines[0][2]} has no pad on {grounds[0]}' if not ground else None)
            out.append(dict(ref=ref, surge=protect.get(ref), lines=lines, ground=ground, why=why))
        return out

    # ---- a first file

    def series(self, ref):
        """Whether a part passes a supply on: a fuse, ferrite, net tie or small resistor, a MOSFET by drain and source; the two nets it joins"""
        nets, part = self.nets(ref), self.d['parts'].get(ref, {})
        if re.match(r'Q\d', ref):
            ends = [next((p['net'] for p in self.of[ref] if p['net'] and re.fullmatch(k, pin_of(p), re.I)), None) for k in ('D', 'S')]
            return ends if None not in ends and ends[0] != ends[1] else None
        small = re.match(r'(R|RS)\d', ref) and little(part.get('value') or '')
        return nets if len(nets) == 2 and (small or re.match(r'(F|FB|NT)\d', ref)) else None

    def passes(self, ref):
        """(net in, net out) of a chip that passes current on, as a linear regulator, load switch or eFuse does: it goes back from what the chip
        feeds, not by the chip's own ground pin. None for others, and for converters, whose ground pin does carry it"""
        pins = [(pin_of(p), p) for p in self.of.get(ref, ()) if p['net']]
        if NO_CHIP.match(ref) or any(SWITCH.match(n) for n, _ in pins) or SWITCHER.search(str(self.d['parts'].get(ref, {}).get('about'))):
            return None
        ends = [next((p['net'] for n, p in pins if k.match(n)), None) for k in (IN, OUT)]
        return tuple(ends) if None not in ends and ends[0] != ends[1] and not any(map(is_ground, ends)) else None

    def misread(self, path):
        """What to say of a path whose source or load only passes the current on, though the file has it go back by that part's ground"""
        for ref, load in ([(path.source.part, False)] if path.source else []) + [(e.part, True) for e, _ in path.loads]:
            if (ends := self.passes(ref)) and ref not in path.returns:
                a, b = map(self.name, ends)
                yield (f"does {ref} pass the current on from {a} to {b}, as a linear regulator, load switch or eFuse? Then it is a part of the way, "
                       + (f'[..., "{a}", "{ref}", "{b}"], and what it feeds is the load' if load else f'["{a}", "{ref}", "{b}"] from what feeds {a}')
                       + f': the current comes back from there, not by the ground pin of {ref}, which is judged here for nothing')

    def sources(self):
        """({net: (way to it from the pads of the source, source, why)}, {net: [the same for others that feed it too, by a case of their own]})"""
        feeds, found = {}, self.looks()
        chips = [(net, p) for net in found for p in self.on[net] if not NO_CHIP.match(p['ref'])]
        for net in found:
            for ref in dict.fromkeys(p['ref'] for p in self.on[net] if re.match(r'L\d', p['ref'])):
                far = [n for n in self.nets(ref) if n != net]
                chip = next((q for n in far[:1] for q in self.on[n] if not NO_CHIP.match(q['ref']) and (SWITCH.match(pin_of(q)) or q['pin'][0] in (POWER_OUT, 2))), None)
                if chip and net not in feeds and not any(q['ref'] == chip['ref'] and (q['pin'][0] == POWER_IN or IN.match(pin_of(q))) for q in self.on[net]):    # else a boost converter's input
                    feeds[net] = ([far[0], ref, net], chip['ref'], f'its pin {pin_of(chip) or chip["num"]} drives the inductor {ref}')
        for net, p in chips:                               # an OUT pin beside a switching pin only looks at the output
            if (p['pin'][0] == POWER_OUT or OUT.match(pin_of(p))) and not self.passes(p['ref']) and not any(SWITCH.match(pin_of(q)) for q in self.of[p['ref']]):
                way, source, why = feeds.get(net, ([net], p['ref'], f'its pin {pin_of(p)} gives power'))
                feeds[net] = (way, source, why if p['ref'] in (source, *why.split()) else f"{why}; or {p['ref']} , by a line of its own with a case")
        links = {}
        for ref in self.of:
            for a, b in [ends, ends[::-1]] if (ends := self.series(ref)) else ():
                if not is_ground(a) and not is_ground(b):
                    links.setdefault(a, []).append((ref, b))

        passing = [(ref, *ends) for ref in self.of if (ends := self.passes(ref))]
        for ref, a, b in passing:
            links.setdefault(a, []).append((ref, b))

        def spread(todo):
            while todo:
                net = todo.pop(0)
                way, source, _ = feeds[net]
                for ref, far in links.get(net, []):
                    if far not in feeds and (far in found or any(PLUG.match(p['ref']) or p['pin'][0] == POWER_IN for p in self.on[far])):
                        feeds[far] = (way + [ref, far], source, f'behind {ref}')
                        todo.append(far)
        spread(list(feeds))
        for net in [n for n in found if n not in {b for *_, b in passing}]:    # what no chip feeds comes from a plug
            plugs = list(dict.fromkeys(p['ref'] for p in self.on[net] if PLUG.match(p['ref'])))
            if net not in feeds and plugs:
                feeds[net] = ([net], plugs[0], 'no chip gives power there' + (f'; or is it {" or ".join(plugs[1:4])}?' if plugs[1:] else ', and it is the plug on it'))
                spread([net])
        for ref, a, b in passing:                      # nobody knows what feeds the chip that feeds it
            if b not in feeds:
                feeds[b] = ([a, ref, b], None, f'what feeds {self.name(a)}, before {ref}?')
                spread([b])
        return feeds, {b: [(feeds[a][0] + [ref, b], feeds[a][1], f'behind {ref}') for ref, a, c in passing if c == b and a in feeds and ref not in feeds[b][0] and b not in feeds[a][0]] for b in feeds}

    def origin(self):
        """What the draft says of its source where that is the schematic (netlist.py)"""
        if 'missing' not in self.d:
            return []
        lacks = self.d['missing']
        return [f'# From the schematic: the board lacks {len(lacks)} of its parts ({", ".join(lacks[:8])}{" ..." if len(lacks) > 8 else ""}).' if lacks else '# From the schematic, there is no board yet: a supply that neither its name nor its pins tell is not here.', '']

    def draft(self):
        """The text of a first PROJECT.power.toml: valid, every ampere open"""
        (feeds, others), found = self.sources(), self.looks()
        q = lambda s: json.dumps(s, ensure_ascii=False)
        out = ['# What carries current on this board, for `kp power`. A first draft from the netlist: check each source, ask the person for each "?".',
               '# Amps: 0.6, "15 A", or with the peak "15 A, 31 A for 200 ms". Volts: from the net\'s name unless given.', '',
               *self.origin(), '[limits]          # those of kp unless you say otherwise', '# drop = "3 %"', '# rise = 10       # K, all the time', '# pulse = 100     # K, in a peak', '# alone = 1       # A, through one via with nothing beside it', '']
        named, open_ = set(), []
        driven = {way[0] for way, *_ in feeds.values() if len(way) > 1 and re.match(r'L\d', way[1])}      # a converter's switching node
        for net in list(feeds) + [n for n in found if n not in feeds and n not in driven]:
            way, source, why = feeds.get(net, ([net], None, 'nothing on it says what feeds it'))
            loads = []
            for p in self.on[net]:
                ref = p['ref']
                if ref in (source, *way[1::2]) or ref in [r for r, _ in loads] or NO_CHIP.match(ref) and not re.match(r'(Q|M|K|L|LED)\d', ref):
                    continue
                passes = any(way + [ref] == feeds[n][0][:len(way) + 1] for n in self.nets(ref) if n in feeds)
                if passes or (self.passes(ref) or (None,))[0] == net or not NO_CHIP.match(ref) and not PLUG.match(ref) and p['pin'][0] not in (POWER_IN, POWER_OUT) and not re.match(r'[AP]?V|IN|PV', pin_of(p)) or ref.startswith('Q') and not re.fullmatch('[DS]', pin_of(p)):
                    continue
                loads.append((ref, self.d['parts'].get(ref, {}).get('value', '')))
            if not loads:
                open_.append(net)
                continue
            for way, source, why in (all_ := [(way, source, why), *others.get(net, [])]):
                base = name = re.sub(r'[^\w-]+', '', self.name(net).split('/')[-1], flags=re.A) or 'supply'
                while name in named:
                    name = f"{base}-{len([n for n in named if n.startswith(base)]) + 1}"
                named.add(name)
                names = [q(self.name(x) if i % 2 == 0 else x) for i, x in enumerate(way)]
                out.append(f'[path.{name}]')
                if len(all_) > 1:
                    out.append(f'case = {q("from " + self.name(way[0]))}      # {len(all_)} parts feed {self.name(net)}: one at a time?')
                out += [f'way = {names[0] if len(way) == 1 else "[" + ", ".join(names) + "]"}', f"source = {q(source or '?')}{' ' * 6}# {(source + ': ') if source else ''}{why}"]
                if volts_of(net) is None:
                    out.append('volts = "?"')
                out += [f'[path.{name}.loads]'] + [f'{ref} = "?"{" " * 6}# {" ".join(value.split())}' for ref, value in loads] + ['']
        lone = [n for n in open_ if not any(n in way for m in feeds if m not in open_ for way, *_ in (feeds[m], *others[m]))]
        if lone:
            out += ['# These look like supplies too, but nothing on them seems to draw current. A line of their own, or a reason here:', '[skip]']
            out += [f'# {q(self.name(n))} = "why"      # {", ".join(found.get(n, ["behind a part"]))}' for n in lone] + ['']
        return '\n'.join(out)
