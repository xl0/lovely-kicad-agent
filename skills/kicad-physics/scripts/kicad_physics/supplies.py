"""What the netlist says about supplies, for `kp power`: which nets look like one, a first PROJECT.power.toml, the diodes that protect a plug.
Standard library only; the board as dump.py has it. All of it is a guess by names, pin types and part references, and told as one."""
import fnmatch
import json
import re

from .powerfile import Surge, is_ground, last, pin_of, volts_of

SUPPLY = re.compile(r'^[+-]\d|^\+|(^|_)(V(CC|DD|BUS|BAT|BATT|IN|OUT|SYS|EE|PP|REF|MOT|M|S|DDA|DDIO|CCA|CCIO|CCB)|PWR|BATT?|AVDD|DVDD|AVCC|DVCC|IOVDD)($|[\d_+-])|(^|_)P?\d+V\d*($|_)', re.I)
ABOUT = re.compile(r'(^|[_~])n?(EN|ENABLE|PG|PGOOD|PWRGD|ON|OFF|OK|DET|DETECT|MON|SENSE|SNS|FB|LED|FLT|FAULT|OC|CTRL|BOOT|DIV|ADC|TP|BTN|BUT|BST|DRV|VDRV|PHASE|MODE|ISET)\d*($|_)|\dV\S*_V(DD|CC)$', re.I)   # a signal about a supply, or what a converter named after its volts has at a pin (12V_VDD)
PLUG = re.compile(r'(J|P|CN|CON|USB|BT|BAT|TB)\d')
CONNECTOR = re.compile(r'\bconn(ector)?s?\b|(^|[ _])conn_|\bJST|header|receptacle|terminal.?block', re.I)      # one of another reference (PM1, I2C2), by its texts
NO_CHIP = re.compile(r'(C|R|RS|RN|RV|L|D|Q|F|FB|TP|H|MH|FID|NT|JP|SW|S|Y|M|K|LED)\d')
OUT = re.compile(r'^P?(V?OUT\d*|VO\d*|REGOUT)$', re.I)
SWITCH = re.compile(r'^(SW|LX|PH|PHASE)\d*$', re.I)
IN = re.compile(r'^P?(V?IN\d*|VI|INPUT)$', re.I)
SWITCHER = re.compile(r'\b(buck|boost|step.?(down|up)|DC.?DC|switching|converter|module|charge pump)', re.I)
TVS = re.compile(r'\bTVS|transient|\bESD\b|SM[ABCD]J\d|SM6T|P6[SK]|PESD|TPD\d+E|USBLC|PRTR|RCLAMP|PUSB\d|SP\d{4}|\bIP4\d{3}|varistor', re.I)
FUSE = re.compile(r'(F|FU|PF|PTC)\d')
PTC = re.compile(r'PTC|resett|poly.?(fuse|switch)|multifuse|SMDC?-?\d{3}|SMF\d|\d{4}L\d', re.I)
# A short until the fuse trips, where nobody has said it: the slow end of what the makers give as the longest time (references/power.md). PTC: (hold current up to, s) at 8 A
SHORT_PTC = ((0.5, 0.15), (0.75, 0.2), (1.25, 0.5), (1.5, 1.5), (2, 2), (3, 5))
SHORT_FUSE = (2.5, 5)            # so many times its amps, s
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
        known = self.known(bound, power)
        return ([(self.name(n), why) for n, why in self.looks().items() if not known(n) and not self.named(n, power['skip'])],
                [s for s in power['skip'] if not any(self.named(n, [s]) for n in self.on)])

    def named(self, net, names):
        return any(fnmatch.fnmatchcase(x, n) for x in (net, last(net), net.replace('{slash}', '/')) for n in names)

    def known(self, bound, power):
        """Whether a net is on a way of the file"""
        seen = {n for b in bound.drawn for n in b.nets} | {n for p in power['paths'] for n in p.way[::2] + (p.back or ())[::2]}
        return lambda net: net in seen or last(net) in seen or net.replace('{slash}', '/') in seen

    # ---- what hangs behind a part that passes current on

    def links(self):
        """{net: [(part, the net it passes current on to)]}: what `series` joins, and coils that no chip switches, both ways; diodes, regulators, load switches: one way"""
        out, coil = {}, lambda nets: len(nets) == 2 and not any(p['pin'][0] != POWER_IN and not NO_CHIP.match(p['ref']) and not self.plug(p['ref']) for n in nets for p in self.on[n])
        for ref in self.of:
            both = self.series(ref) or (self.nets(ref) if re.match(r'L\d', ref) and coil(self.nets(ref)) else None)
            one = None if both else self.diode(ref) if re.match(r'D\d', ref) else self.passes(ref)
            for a, b in [both, both[::-1]] if both else [one] if one else ():
                if not is_ground(a) and not is_ground(b):
                    out.setdefault(a, []).append((ref, b))
        return out

    def behind(self, net, stop, links):
        """{net: the way to it, (net, part, net ...)}: `net` and all that parts pass its current on to, without the nets of `stop`"""
        out, todo = {net: (net,)}, [net]
        while todo:
            a = todo.pop(0)
            for ref, b in links.get(a, ()):
                if b not in out and not stop(b):
                    out[b] = out[a] + (ref, b)
                    todo.append(b)
        return out

    def takers(self, net):
        """(plugs, chips with a supply pin) on a net"""
        refs = lambda want: list(dict.fromkeys(p['ref'] for p in self.on[net] if want(p)))
        return refs(lambda p: self.plug(p['ref'])), refs(lambda p: p['pin'][0] == POWER_IN and not NO_CHIP.match(p['ref']) and not self.plug(p['ref']))

    def plug(self, ref):
        part = self.d['parts'].get(ref, {})
        text = f"{part.get('value')} {part.get('about')} {part.get('footprint')}"
        return bool(PLUG.match(ref) or not NO_CHIP.match(ref) and CONNECTOR.search(text) and 'jumper' not in text.lower() and len(self.nets(ref)) > 1)

    def gaps(self, bound, power):
        """[{near, parts, net, ways, plugs: [(ref, net)], chips: [ref], told}]: the nets that a described supply reaches through a part and that are on no way.
        told: whether to ask about it: not if [skip] has it, nor if it leads neither to a plug nor to a chip's supply pin, nor if it is behind a load of the file and has no plug:
        then its amps are known"""
        known, links, out, told = self.known(bound, power), self.links(), {}, set()
        ways = {n for p in power['paths'] for n in p.way[::2]} | {n for b in bound.drawn for _, _, hops in b.loads for n, *_ in hops}
        loads, sources = {e.part for p in power['paths'] for e, _ in p.loads}, {p.source.part for p in power['paths'] if p.source}
        for near in self.on:
            if is_ground(near) or not {near, last(near), near.replace('{slash}', '/')} & ways:
                continue
            for ref, net in links.get(near, ()):
                if net in out:
                    out[net]['parts'] += [ref] * (ref not in out[net]['parts'])
                elif net not in told and not known(net) and ref not in sources:
                    behind = self.behind(net, known, links)
                    asked = [n for n in behind if not self.named(n, power['skip'])]
                    plugs = [(r, n) for n in asked for r in self.takers(n)[0] if r not in sources]
                    chips = list(dict.fromkeys(r for n in asked for r in self.takers(n)[1]))
                    out[net] = dict(near=near, parts=[ref], net=net, ways=behind, plugs=plugs, chips=chips, told=net in asked and bool(plugs or chips and ref not in loads))
                    told |= set(behind)
        return list(out.values())

    def fuse(self, ref, said=None):
        """(what it lets through in a short until it trips, as a Surge, or None; whether that is only typical, and then of what)"""
        part = self.d['parts'].get(ref, {})
        if said and said.amps and said.seconds:
            return said, None
        value = part.get('value') or ''
        amps = re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s?(m?)A(?![A-Za-z])', value)
        amps = float(amps[1]) * (1e-3 if amps[2] else 1) if amps else None
        if PTC.search(f"{ref} {value} {part.get('about')} {part.get('footprint')}"):
            code = re.search(r'(?:SMF|\dL|SMDC?|P|-)(\d{3})(?!\d)', value)        # MF-MSMF050, 1206L050, BSMD1206-050: hold current in 10 mA
            amps = amps or code and int(code[1]) / 100
            seconds = next((s for a, s in SHORT_PTC if (amps or 0.5) <= a), None)
            return (Surge(8.0, seconds, ''), f'a PTC of {amps:g} A' if amps else 'a PTC of 0.5 A, its value says none') if seconds else (None, None)
        return (Surge(SHORT_FUSE[0] * amps, SHORT_FUSE[1], ''), f'a fuse of {amps:g} A') if amps else (None, None)

    def shorted(self, net, stop, sources, links):
        """[(plug, way from the net to it)] of the plugs behind a fuse, `net` being the one after it; what is behind another fuse or a chip that limits its current is theirs"""
        return [(r, way) for n, way in self.behind(net, stop, links).items() if not any(FUSE.match(x) or self.passes(x) for x in way[1::2]) for r in self.takers(n)[0] if r not in sources]

    def fuses(self, bound, power, gaps):
        """[{ref, near, before, plugs: [(ref, way from the net behind the fuse to it)], surge, typical}] of the fuses with a plug behind them, which a cable may
        short; before: pads (indices) by which the current comes to the net before the fuse"""
        links, out = self.links(), {}
        sources = {p.source.part for p in power['paths'] if p.source}

        def add(ref, near, before, net, stop):
            plugs = self.shorted(net, stop, sources, links)
            if plugs and ref not in out:
                surge, typical = self.fuse(ref, power['protect'].get(ref))
                out[ref] = dict(ref=ref, near=near, before=before, net=net, plugs=plugs, surge=surge, typical=typical)
        comes = {n: into for b in bound.drawn for _, _, hops in b.loads for n, into, _ in reversed(hops)}
        for b in bound.drawn:
            whole = {x: n for n in b.nets for x in (last(n), n.replace('{slash}', '/'), n)}
            way = [whole.get(x) if i % 2 == 0 else x for i, x in enumerate(b.path.way)]
            for i in range(1, len(way), 2):
                for ref in way[i]:
                    if FUSE.match(ref) and way[i - 1] and way[i + 1]:
                        add(ref, way[i - 1], comes.get(way[i - 1]), way[i + 1], lambda n, up=set(way[:i:2]): n in up)
        for g in gaps:
            for ref in filter(FUSE.match, g['parts']):
                add(ref, g['near'], comes.get(g['near']), g['net'], lambda n: n not in g['ways'])
            for net, way in g['ways'].items():
                if len(way) > 1 and FUSE.match(way[-2]):
                    add(way[-2], way[-3], (self.pads((way[-4] if len(way) > 3 else g['parts'][0]), way[-3]),), net, lambda n: n not in g['ways'] or n == way[-3])
        return list(out.values())

    def pads(self, ref, net):
        return tuple(i for i, p in enumerate(self.d['pads']) if p['ref'] == ref and p['net'] == net)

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
            if FUSE.match(ref) or ref not in protect and not (re.match(r'(D|TVS|U|Z|RV|VR)\d', ref) and TVS.search(f"{part.get('value')} {part.get('about')} {part.get('footprint')}")):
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
        return nets if len(nets) == 2 and (small or FUSE.match(ref) or re.match(r'(FB|NT)\d', ref)) else None

    def diode(self, ref):
        """(anode's net, cathode's) of a diode that is no light and no protection"""
        part = self.d['parts'].get(ref, {})
        text = f"{part.get('value')} {part.get('about')} {part.get('footprint')}"
        ends = [next((p['net'] for p in self.of[ref] if p['net'] and re.fullmatch(k, pin_of(p), re.I)), None) for k in ('A', 'K')]
        return ends if None not in ends and ends[0] != ends[1] and not TVS.search(text) and not re.search(r'LED|light.emitting|zener', text, re.I) else None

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
        links, passing = self.links(), [(ref, *ends) for ref in self.of if (ends := self.passes(ref))]

        def spread(todo):
            while todo:
                net = todo.pop(0)
                way, source, _ = feeds[net]
                for ref, far in links.get(net, []):
                    if far not in feeds and (far in found or any(any(self.takers(n)) for n in self.behind(far, feeds.__contains__, links))):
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
                if passes or (self.passes(ref) or (None,))[0] == net or not NO_CHIP.match(ref) and not self.plug(ref) and p['pin'][0] not in (POWER_IN, POWER_OUT) and not re.match(r'[AP]?V|IN|PV', pin_of(p)) or ref.startswith('Q') and not re.fullmatch('[DS]', pin_of(p)):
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
        links, sources = self.links(), {source for _, source, _ in feeds.values()}
        fuses = {way[i]: way[i + 1] for way, *_ in feeds.values() for i in range(1, len(way), 2) if FUSE.match(way[i]) and self.shorted(way[i + 1], lambda n: n in way[:i], sources, links)}
        if fuses:
            out += ['# Fuses with a plug behind them: what each lets through in a short until it trips ("time to trip" in its data sheet), as "8 A for 0.15 s".', '[protect]']
            out += [f'{ref} = "?"      # {" ".join(self.d["parts"].get(ref, {}).get("value", "").split())}' for ref in fuses] + ['']
        lone = [n for n in open_ if not any(n in way for m in feeds if m not in open_ for way, *_ in (feeds[m], *others[m]))]
        if lone:
            out += ['# These look like supplies too, but nothing on them seems to draw current. A line of their own, or a reason here:', '[skip]']
            out += [f'# {q(self.name(n))} = "why"      # {", ".join(found.get(n, ["behind a part"]))}' for n in lone] + ['']
        return '\n'.join(out)
