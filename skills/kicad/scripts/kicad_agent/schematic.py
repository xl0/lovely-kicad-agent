"""The open schematic: parts, pins and nets, and small edits. Millimetres on the sheet, y down, as KiCad shows them."""
import collections
import contextlib
import fnmatch
import itertools
import math
import os
import re
import time
import uuid

from kipy.errors import ApiError
from kipy.geometry import Vector2
from kipy.proto.common.types.base_types_pb2 import KIID, ElectricalPinType, PageOrientation, PageSize
from kipy.proto.common.types.library_types_pb2 import LibraryTableScope, LibraryType
from kipy.proto.schematic import schematic_types_pb2 as st
from kipy.schematic_types import (BusEntry, GlobalLabel, HierarchicalLabel, Junction, LocalLabel, NoConnectMarker, SchematicField,
                                  SchematicLine, SchematicPin, SchematicSymbolInstance, SchematicText, SheetInstance, SheetPin, SheetSymbol)

from .session import SOCKETS, Busy, Document, Edit, Problem, describe, held

REFS, PROMISED = f'{SOCKETS}/refs.json', 120  # references given to new parts: {project: {reference: [process, when given, when its block was sent or 0]}}, for so many seconds
GRID = 1.27  # pins and wire ends lie on multiples of this
STUB = 2.54
ASIDE = 3 * GRID  # how far a part that turns may go for a straight wire: so far from the origin are the pins of R, C, D and LED
OUT = {st.SPO_RIGHT: (-1, 0), st.SPO_LEFT: (1, 0), st.SPO_UP: (0, 1), st.SPO_DOWN: (0, -1)}  # a pin's way off its body
TURN = {st.SSO_90: lambda x, y: (y, -x), st.SSO_180: lambda x, y: (-x, -y), st.SSO_270: lambda x, y: (-y, x)}
ANGLES = {0: st.SSO_0, 90: st.SSO_90, 180: st.SSO_180, 270: st.SSO_270}
PAGES = {getattr(PageSize, f'PS_{name}'): size for name, size in dict(  # landscape; else it is the person's own size
    A5=(210, 148), A4=(297, 210), A3=(420, 297), A2=(594, 420), A1=(841, 594), A0=(1189, 841), GERBER=(812.8, 812.8),
    ANSI_A=(279.4, 215.9), ANSI_B=(431.8, 279.4), ANSI_C=(558.8, 431.8), ANSI_D=(863.6, 558.8), ANSI_E=(1117.6, 863.6),
    US_LETTER=(279.4, 215.9), US_LEGAL=(355.6, 215.9), US_LEDGER=(431.8, 279.4)).items()}
EDGES = {st.SHS_LEFT: (-1, 0), st.SHS_RIGHT: (1, 0), st.SHS_TOP: (0, -1), st.SHS_BOTTOM: (0, 1)}  # the way a wire leaves a sheet's pin
SPIN = {(-1, 0): st.SLSS_LEFT, (1, 0): st.SLSS_RIGHT, (0, -1): st.SLSS_UP, (0, 1): st.SLSS_BOTTOM}

APART = 'move and remove in blocks of their own; `kc undo` takes back both, if one `kc py` made them'  # what hangs loose is found before a move


# What is not taken for a new field's name: arguments of one call given to another, or meant for one
NO_FIELD = {'angle', 'rotation', 'mirror', 'at', 'to', 'by', 'pin', 'unit', 'ref', 'reference', 'new_ref', 'lib', 'position', 'orientation', 'sheet', 'variant', 'dnp', 'in_bom',
            'on_board', 'in_pos_files', 'datasheet', 'description'}


def mm(v):
    return round(v.x / 1e6, 4), round(v.y / 1e6, 4)


def vec(point):
    return Vector2.from_xy(round(point[0] * 1e6), round(point[1] * 1e6))


def pads_of(number):
    """The pads that a pin's number means: '[1,3-5]' is 1, 3, 4 and 5 (KiCad's stacked pins; a backslash before a sign that means itself), any other is one"""
    if not (number.startswith('[') and number.endswith(']')):
        return [number]
    out = []
    for item in re.findall(r'(?:\\.|[^,\\])+', number[1:-1]):
        m = re.fullmatch(r'\s*([^\d\\-]*)(\d+)-([^\d\\-]*)(\d+)\s*', item)
        if m and m[1] == m[3] and int(m[2]) <= int(m[4]):
            out += [f'{m[1]}{n}' for n in range(int(m[2]), int(m[4]) + 1)]
        else:
            out.append(re.sub(r'\\([][,\\-])', r'\1', item.strip()))
    return out


class Pin:
    """A pin of a placed part: `part`, `number`, `name`, `at` (x, y), `out` (its way off the body), `type`, `net`, `hidden`. `number` may stand for
    several pads: `pads_of`."""

    def __init__(self, part, pin):
        self.part, self.id = part, pin.id.value
        self.number, self.name = pin.number, '' if pin.name == '~' else pin.name
        self.hidden = not pin.visible
        self.type = ElectricalPinType.Name(pin.electrical_type)[4:].lower()
        self.at = part.place(mm(pin.position))
        self.out = tuple(round(v) for v in part.turn(OUT.get(pin.orientation, (0, 0))))
        self.sheet = part.sheet

    @property
    def net(self):
        return self.part.document.nets().get((sheet_key(self.sheet), self.id))

    def __str__(self):
        return f'{self.part.ref}.{self.number}'

    __repr__ = __str__


class Part:
    """A placed symbol (one unit of it, on one sheet). `item` is kicad-python's object."""

    def __init__(self, document, sheet, item):
        self.document, self.sheet, self.item = document, sheet, item

    ref = property(lambda s: s.item.reference)
    value = property(lambda s: s.item.value)
    footprint = property(lambda s: s.item.footprint_field.text.value)
    lib = property(lambda s: f'{s.item.proto.lib_id.library_nickname}:{s.item.proto.lib_id.entry_name}')
    at = property(lambda s: mm(s.item.position))
    unit = property(lambda s: s.item.unit)
    power = property(lambda s: s.item.reference.startswith('#'))
    angle = property(lambda s: {v: k for k, v in ANGLES.items()}.get(s.item.transform.orientation, 0))

    def turn(self, v):
        """From the symbol's own frame to the sheet's directions."""
        t = self.item.transform
        x, y = TURN.get(t.orientation, lambda x, y: (x, y))(*v)
        return (-x if t.mirror_y else x), (-y if t.mirror_x else y)

    def place(self, v):
        x, y = self.turn(v)
        return round(self.at[0] + x, 4), round(self.at[1] + y, 4)

    @property
    def pins(self):
        style = self.item.body_style or 1  # none yet on one just made
        return [Pin(self, c.item) for c in self.item.definition.items
                if isinstance(c.item, SchematicPin) and c.unit in (None, 0, self.unit) and c.body_style in (None, 0, style)]

    def pin_like(self, pin):
        """The same pin, where it is now"""
        return next(p for p in self.pins if p.id == pin.id)

    def pin(self, key):
        """By number, else by name if only one pin has it."""
        for test in (lambda p: p.number == str(key), lambda p: str(key) in pads_of(p.number), lambda p: p.name == str(key)):
            found = [p for p in self.pins if test(p)]
            if len(found) == 1 or found and len({p.at for p in found}) == 1:
                return found[0]
        raise Problem(f'{self.ref} has no single pin {key!r}: ' + ' '.join(f'{p.number}={p.name}' for p in self.pins))

    def fields(self):
        return {f.name: f.text.value for f in self.item.user_fields}

    def variants(self):
        """What design variants have otherwise than the part itself, in words: ["'Lite': Value=22K, DNP"]."""
        told = []
        for v in self.item.variants:
            words = [f'{k}={text}' for k, text in sorted(v.fields.items())]
            if v.symbol_override:
                words.append(f'another symbol, {v.symbol_override.name}')
            for f in v.proto.attributes.DESCRIPTOR.fields:
                if (on := getattr(v.proto.attributes, f.name)) != getattr(self.item.proto.attributes, f.name):
                    words.append({'do_not_populate': ('fitted', 'DNP'), 'exclude_from_bill_of_materials': ('in BOM', 'not in BOM')}[f.name][on]
                                 if f.name in ('do_not_populate', 'exclude_from_bill_of_materials') else f'{f.name}={on}')
            if words:
                told.append(f'{v.name!r}: ' + ', '.join(words))
        return told

    def __repr__(self):
        return f'{self.ref} {self.value}'


class Schematic(Document):
    name = 'schematic'

    def __init__(self, session, api):
        super().__init__(session, api)
        self._nets = None

    def sheets(self):
        """[(page number, name, path as shown, SheetInstance)], the root first."""
        return [(s.page_number, s.name, s.path.path_human_readable, s) for s in self.api.get_hierarchy()]

    def sheet(self, key=None):
        """A sheet by page number, name or path; the only one if there is one. Refused if several have that number or name."""
        if isinstance(key, SheetInstance):
            return key
        sheets = self.sheets()
        if key is None and len(sheets) == 1:
            return sheets[0][3]
        for i, what in enumerate(('page number', 'name', 'path')):
            found = [s for s in sheets if s[i] == str(key)]
            if len(found) == 1:
                return found[0][3]
            if found:
                raise Problem(f'{len(found)} sheets have the {what} {str(key)!r}: ' + '; '.join(f'{n} {name!r}' for n, name, *_ in found) +
                              '. By its path: ' + ' '.join(path for _, _, path, _ in found) + '; `kc annotate --pages` gives each its own number' * (not i))
        raise Problem(('which sheet?' if key is None else f'no sheet {key!r}:') + ' ' +
                      '; '.join(f'{n} {name!r}' for n, name, *_ in sheets))

    def parts(self, sheet=None, power=False):
        """Every placed Part, power symbols and flags only on request."""
        found = []
        for s in [self.sheet(sheet)] if sheet is not None else [s[3] for s in self.sheets()]:
            found += [Part(self, s, i) for i in self.api.for_sheet(s).get_symbols()]
        found.sort(key=lambda p: natural(p.ref) + [p.unit])
        if sheet is None:
            self._known = {}
            for p in (p for p in found if not p.ref.endswith('?')):  # of which there may be hundreds
                self._known.setdefault(p.ref, []).append((p.sheet, p.item.id, p.unit))
        return [p for p in found if power or not p.power]

    def _units(self, ref):
        """The Parts of that reference, one for each unit"""
        with contextlib.suppress(ApiError):  # one is gone
            found = [Part(self, sheet, self.api.for_sheet(sheet).get_items_by_id([i])[0]) for sheet, i, _ in self._known.get(ref, ())]
            if found and all((p.ref, p.unit) == (ref, k[2]) for p, k in zip(found, self._known[ref])):
                return found
        return [p for p in self.parts(power=True) if p.ref == ref]

    def part(self, ref):
        """By reference; of several units, the first (`U1` is unit 1; its other units through `parts`)."""
        for p in self._units(ref):
            return p
        raise Problem(f'no {ref} in the schematic')

    def pin(self, name):
        """`U1.3` or `U1.VDD`, whichever unit it is on."""
        ref, _, key = name.partition('.')
        units = self._units(ref)
        if not units:
            raise Problem(f'no {ref} in the schematic')
        for u in units[:-1]:
            if any(key in (p.number, p.name, *pads_of(p.number)) for p in u.pins):
                return u.pin(key)
        return units[-1].pin(key)

    def nets(self, fresh=False):
        """{(sheet_key, id of a wire, label or pin): net name}: in a sheet used twice the same id is on two nets."""
        if self._nets is None or fresh:
            self._nets = {(sheet_key(s), i.value): net.name
                          for net in self.api.get_netlist() for s in net.sheets for i in s.items}
        return self._nets

    def net_pins(self, power=False):
        """{net: [Pin]}, single-pin nets included; unconnected pins are under None."""
        found, seen = {}, set()
        self.nets(fresh=True)
        for part in self.parts(power=power):
            for pin in part.pins:
                if (str(pin), pin.net) not in seen:  # stacked pins and units share
                    seen.add((str(pin), pin.net))
                    found.setdefault(pin.net, []).append(pin)
        return found

    def net(self, name):
        """The full name of a net given as `/SCL`, `SCL` or `Sheet/SCL`."""
        return match_net(name, set(self.nets().values()))

    def above(self):
        """{sheet_key: [the SheetSymbol of that sheet and of those it is in, the outermost first]}."""
        found = {}
        for *_, s in self.sheets():  # one above before those on it
            for y in self.api.for_sheet(s).get_sheet_symbols():
                found[(*sheet_key(s), y.id.value)] = [*found.setdefault(sheet_key(s), []), y]
        return found

    def on_sheets(self):
        """{sheet_key: what is set on the sheet, or on one above it, for all that is on it}: ['DNP', "design variant 'Lite': not in BOM"]."""
        def words(y):
            own = [w for on, w in ((y.dnp, 'DNP'), (y.exclude_from_bom, 'not in BOM')) if on]
            for v in y.variants:
                other = [('DNP' if v.dnp else 'fitted')] * (v.dnp != y.dnp)
                other += [('not in BOM' if v.exclude_from_bom else 'in BOM')] * (v.exclude_from_bom != y.exclude_from_bom)
                own += [f'design variant {v.name!r}: ' + ', '.join(other)] * bool(other)
            return own
        return {sheet_key(s): [] for *_, s in self.sheets()} | {k: [w for y in ys for w in words(y)] for k, ys in self.above().items()}

    def free(self, width, height, near, sheet=None):
        """(x1, y1, x2, y2) of the nearest free place of that size to `near`, a pin or a point (then name the `sheet`): clear of all
        that is drawn, inside the frame, off the title block. The last two as in KiCad's own drawing sheet, as the API has no others."""
        pin = self.pin(near) if isinstance(near, str) else near if isinstance(near, Pin) else None
        x, y = pin.at if pin else near
        scope = self.api.for_sheet(pin.sheet if pin else self.sheet(sheet))
        w, h = page_size(scope)
        taken = [(w - 120, h - 44, w, h)]
        for b in scope.get_item_bounds(scope.get_items()):  # of all, it has the markers of a check too
            p, s = b.full.position, b.full.size
            taken.append((p.x_nm / 1e6 - GRID, p.y_nm / 1e6 - GRID, (p.x_nm + s.x_nm) / 1e6 + GRID, (p.y_nm + s.y_nm) / 1e6 + GRID))
        return nearest_free(taken, width, height, (w, h), (x, y))

    def annotate(self, *sheets, by_use=0, dry=False):
        """Numbers for all that has none (`R?`), in every use of its sheet, on all sheets or on these; what has one keeps it. The next free ones,
        page by page; `by_use=100` on sheets whose file is used several times: C314 in the third use is what C14, or C114, is in the numbered one.
        Units that share a number in one use of a sheet share one in the others. Returns how many symbols got one."""
        pages = sorted(self.sheets(), key=lambda s: natural(s[0]))
        files = collections.defaultdict(list)
        for *_, s in pages:
            files[s.filename].append(sheet_key(s))
        page = {sheet_key(s): i for i, (*_, s) in enumerate(pages)}
        use = {k: (i + 1, len(keys)) for keys in files.values() for i, k in enumerate(keys) if len(keys) > 1}
        every, chosen = self.parts(power=True), {sheet_key(self.sheet(s)) for s in sheets} or set(page)
        of, units, taken = collections.defaultdict(dict), collections.defaultdict(list), set()  # {id: {sheet_key: Part}}, {reference: [Part]}
        for p in every:
            if not p.ref.endswith('?'):
                of[p.item.id.value][sheet_key(p.sheet)] = p
                units[p.ref].append(p)
                taken.add(p.ref)
        groups = {}  # what gets one number: [Part]
        meant = {}  # the same: (the reference of the like in another use, a number that it has to take)
        for p in sorted((p for p in every if p.ref.endswith('?') and sheet_key(p.sheet) in chosen), key=lambda p: (page[sheet_key(p.sheet)], p.at)):
            here, several = sheet_key(p.sheet), p.item.definition.unit_count > 1
            alike = lambda path: next((i for i, (a, b) in enumerate(zip(here[::-1], path[::-1])) if a != b), 0)  # so many sheets at the end are the same
            there = max(of[p.item.id.value], key=alike, default=None)
            twin = of[p.item.id.value][there] if there else None
            key, given = (p.item.id.value, here), None
            if several and twin:  # units may be on other sheets, below the same one: those are of this use, too
                n = alike(there)
                stem, its = here[:len(here) - n], there[:len(there) - n]
                key = twin.ref, stem
                given = next((q.ref for u in units[twin.ref] if sheet_key(u.sheet)[:len(its)] == its
                              if (q := of[u.item.id.value].get(stem + sheet_key(u.sheet)[len(its):]))), None)
            elif several:  # numbered nowhere: one of each unit to a part, as they lie
                like = p.ref, p.lib, p.value, here
                key = next((*like, i) for i in itertools.count() if p.unit not in [q.unit for q in groups.get((*like, i), ())])
            groups.setdefault(key, []).append(p)
            meant[key] = twin and twin.ref, meant.get(key, (0, None))[1] or given
        new, later = {}, []

        def number(prefix, first, end=math.inf):
            """The next free reference from there on"""
            for n in itertools.count(first):
                if n >= end:
                    raise Problem(f'more than {by_use - 1} {prefix} on a sheet: by_use=1000')
                if (ref := f'{prefix}{n:0{4 if prefix.startswith("#") else 1}d}') not in taken:
                    return ref
        for key, parts in sorted(groups.items(), key=lambda g: (page[sheet_key(g[1][0].sheet)], natural(meant[g[0]][0] or ''))):
            (twin, given), prefix, (k, _) = meant[key], parts[0].ref.rstrip('?'), use.get(sheet_key(parts[0].sheet), (0, 0))
            if not given and by_use and k and not prefix.startswith('#'):
                given = f'{prefix}{k * by_use + int(re.search("[0-9]*$", twin)[0] or 0) % by_use}' if twin else None
                if not given or given in taken:  # after those that can have theirs
                    later.append((key, prefix, k * by_use + 1, (k + 1) * by_use))
                    continue
            new[key] = given or number(prefix, 1)
            taken.add(new[key])
        for key, *what in later:
            new[key] = number(*what)
            taken.add(new[key])
        told, scopes = collections.defaultdict(list), {}
        for key, parts in groups.items():
            for p in parts:
                told[sheet_key(p.sheet)].append(new[key])
        lines = []
        for n, name, _, s in pages:
            if refs := told.get(sheet_key(s)):
                k, all_ = use.get(sheet_key(s), (0, 0))
                power = sum(r.startswith('#') for r in refs)
                lines.append(f'page {n} {name!r}' + f' (use {k} of {all_} of {s.filename})' * bool(k) + ': ' + ', '.join(
                    [*spans({r for r in refs if not r.startswith('#')}), *[f'{power} power symbols'] * bool(power)]))
        if not dry and new:
            with Edit(self, 'Annotate') as e:
                for key, parts in groups.items():
                    for p in parts:
                        p.item.reference = new[key]
                        e.update(p.item, scopes.setdefault(sheet_key(p.sheet), self.api.for_sheet(p.sheet)))
                e.changes += lines
        else:
            print('\n'.join(['would be:', *lines] if new else ['all have a number']))
        return sum(map(len, groups.values()))

    def number_pages(self, dry=False):
        """A page number of its own for each sheet that has that of one before it, or none"""
        pages, symbols, lines = self.sheets(), {k: ys[-1] for k, ys in self.above().items() if ys}, []
        free = map(str, itertools.count(1))
        with contextlib.nullcontext() if dry else Edit(self, 'Page numbers') as e:
            seen, all_ = set(), {n for n, *_ in pages}
            for n, name, path, s in sorted(pages, key=lambda p: sheet_key(p[3]) in symbols):  # those without a symbol, at the top, first: they keep theirs
                if (n in seen or not n) and sheet_key(s) not in symbols:
                    lines.append(f'{path} {name!r}, a sheet at the top, has no page number of its own: that only the person can change')
                elif n in seen or not n:
                    n = next(i for i in free if i not in all_)
                    lines.append(f'{path} is page {n} ' + (f'(was {s.page_number}, as another)' if s.page_number else '(had no number)'))
                    if not dry:
                        y = symbols[sheet_key(s)]
                        y.page_number = n
                        e.update(y, self.api.for_sheet(next(t for *_, t in pages if sheet_key(t) == sheet_key(s)[:-1])))
                seen.add(n)
            if not dry:
                e.changes += lines
        return lines

    def circuit(self):
        """{frozenset of pins, as 'U1.3': net}: what is joined, for `compare`"""
        from .circuit import circuit
        return circuit(self)

    def compare(self, before):
        """What is joined otherwise than in `before`, a `circuit()`: a line each, [] if every net joins the pins it did, whatever its name"""
        from .circuit import compare
        return compare(before, self.circuit())

    def edit(self, message, sheet=None, same=False):
        """with sch.edit('Add C9', sheet=2) as e: ... One undo step; see SchematicEdit. `same`: taken back if any pin is joined to others then."""
        return SchematicEdit(self, message, sheet, same)

    def erc(self, show=False):
        """The markers of KiCad's rule check. `show`: they take the place of those in the person's editor."""
        markers = self.api.run_erc(report_only=not show)
        if show:
            self.left_markers(bool(markers))
        return markers


def nearest_free(taken, width, height, page, near, corner=False):
    """(x1, y1, x2, y2) on the grid of 2.54 mm, clear of the boxes `taken`, inside the frame of a page of that size: the nearest to the point, by its nearest
    side or by its upper left `corner`"""
    step, (x, y), (w, h) = 2 * GRID, near, page
    places = [(i * step, j * step, i * step + width, j * step + height)
              for i in range(5, int((w - 12 - width) / step) + 1) for j in range(5, int((h - 12 - height) / step) + 1)]
    places.sort(key=lambda p: math.dist((x, y), p[:2] if corner else (min(max(x, p[0]), p[2]), min(max(y, p[1]), p[3]))))
    for p in places:
        if not any(meet(p, t) for t in taken):
            return tuple(round(v, 2) for v in p)
    raise Problem(f'no free place of {width:g} x {height:g} mm on that sheet')


def spans(refs):
    """['C1-C12', 'C14', 'R3']"""
    out = []
    for ref in sorted(refs, key=natural):
        prefix, n = re.fullmatch(r'(.*?)(\d*)', ref).groups()
        if out and n and out[-1][0] == prefix and int(n) == out[-1][2] + 1:
            out[-1][2] += 1
        else:
            out.append([prefix, int(n or 0), int(n or 0)])
    return [f'{p}{a or ""}' + f'-{p}{b}' * (b > a) for p, a, b in out]


def sheet_key(sheet):
    """A SheetInstance (or what else has its `path`) as a key."""
    return tuple(i.value for i in getattr(sheet.path, 'proto', sheet.path).path)


def matches(pattern, name):
    """Whether a net class's pattern holds for a net, as KiCad does it: for the whole name, as a regular expression or with * and ?"""
    with contextlib.suppress(re.error):
        if re.search('^' * (pattern[:1] != '^') + pattern + '$' * (pattern[-1:] != '$'), name):
            return True
    return re.fullmatch(re.escape(pattern).replace(r'\*', '.*').replace(r'\?', '.'), name)


def net_classes_left(project, before, after):
    """One line for each net that has lost a class as its name changed: patterns go by the name (classes from labels in the
    schematic go along with the net). `before`, `after`: {pin: its net's name}."""
    names, moves = set(after.values()), {}
    for pin, old in before.items():
        new = after.get(pin)
        if old and new and old not in names and not old.startswith('unconnected-') and not new.startswith('unconnected-'):
            moves.setdefault(old, collections.Counter())[new] += 1
    if not moves:
        return []
    rules = project.get_net_class_assignments()

    def classes(name):
        """{class: the pattern that gives it}"""
        return {r.netclass: r.pattern for r in rules.pattern_assignments if matches(r.pattern, name)}

    lost_by = {}  # what is lost and what is left: [(old name, new name)]
    for old, found in sorted(moves.items(), key=lambda i: natural(i[0])):
        new = found.most_common(1)[0][0]
        had = classes(old)
        has = {*classes(new), *(c for a in rules.assignments if a.net == new for c in a.netclasses)}  # assignments: from labels
        if lost := sorted(had.keys() - has):
            lost_by.setdefault((tuple((c, had[c]) for c in lost), tuple(sorted(has))), []).append((old, new))
    lines = []
    for (lost, has), nets in lost_by.items():
        (old, new), more = nets[0], len(nets) - 1
        olds, news = (', '.join(names[:3]) + ' ...' * (len(names) > 3) for names in zip(*nets))
        keep = f'A pattern {new!r} would keep it'
        if more:
            # one pattern for all, where each new name is the old one with the same in front, as '/' from a sheet
            front = new.removesuffix(old)
            wider = [front + pattern for _, pattern in lost]
            one = all(n == front + o and all(matches(w, n) for w in wider) for o, n in nets)
            keep = ('The pattern' + 's' * (len(wider) > 1) + f' {", ".join(map(repr, wider))} would keep them') if one else 'Patterns for the new names would keep them'
        lines.append(f'net class lost: {olds}{f" ({len(nets)} nets) are" if more else " is"} {news} now and {"have" if more else "has"} left ' +
                     ', '.join(f'{c} (the pattern {pattern!r} does not hold for the new name{"s" * bool(more)})' for c, pattern in lost) +
                     f', {"they have" if more else "it has"} {", ".join(has) or "Default"}. {keep} (references/board.md, "Net classes")')
    return lines


def net_classes_along(project, renamed):
    """A pattern that is literally a net's old name is added for its new one (`renamed`: {old: new}). The old one stays: project
    settings have no undo, and the board may have the old name still. Returns lines that tell it."""
    from kipy.project_types import NetClassAssignments, NetClassPatternAssignment
    rules, known = project.get_net_class_assignments().pattern_assignments, {c.name for c in project.get_net_classes()}
    added, lines = [], []
    for old, new in renamed.items():
        for r in rules:
            if r.pattern == old and r.netclass in known and all(o.pattern != new for o in rules):
                added.append(NetClassPatternAssignment())
                added[-1].pattern, added[-1].netclass = new, r.netclass
                lines.append(f'net class kept: added the pattern {new!r} for {r.netclass}, as {old!r} has it (that one stays)')
    if added:
        project.set_net_class_assignments(NetClassAssignments(pattern_assignments=added))
    return lines


def text_targets(what, parts, free):
    """What `e.text` is told to change: ([parts], [texts of their own]). `parts`, `free`: functions that read them; a text of its own
    is (words, (x, y), item, ...). A string is a reference or a glob of them, and only if no part fits, a text's words."""
    if isinstance(what, list):
        found = [text_targets(w, parts, free) for w in what]
        return [p for f, _ in found for p in f], [t for _, f in found for t in f]
    if hasattr(what, 'ref'):
        return [what], []
    if isinstance(what, str):
        if found := [p for p in parts() if fnmatch.fnmatchcase(p.ref, what)]:
            return found, []
        if texts := [t for t in free() if t[0] == what] or [t for t in free() if fnmatch.fnmatchcase(t[0], what)]:
            return [], texts
        raise Problem(f'no part {what!r} and no text with these words')
    if isinstance(what, tuple):
        if texts := [t for t in free() if math.dist(t[1], what) < 1]:
            return [], texts
        raise Problem(f'no text within 1 mm of {what[0]:g},{what[1]:g}; there are: ' +
                      (', '.join(f'{t[0]!r} at {t[1][0]:g},{t[1][1]:g}' for t in free()[:8]) or 'none'))
    if texts := [t for t in free() if t[2].id.value == what.id.value]:
        return [], texts
    raise Problem(f'{what!r} is no text of its own')


def match_net(name, names):
    if name in names:
        return name
    found = sorted(n for n in names if n.split('/')[-1] == name.split('/')[-1] and n.endswith(name))
    if not found and '/' in name[1:]:  # one that has a slash in its name, written {slash} by KiCad
        name = name[0] + name[1:].replace('/', '{slash}')
        found = sorted(n for n in names if n.endswith(f'/{name.lstrip("/")}'))
    if len(found) == 1:
        return found[0]
    raise Problem(f'no net {name!r}' if not found else f'{name!r} is one of ' + ', '.join(found))


def natural(text):
    return [int(p) if p.isdigit() else p for p in re.split(r'(\d+)', text)]


class SchematicEdit(Edit):
    """What can be done inside `with sch.edit(...) as e`. A point is `'U2.1'` (a pin), a Pin, a label or a sheet's pin
    as read from `sch.api`, or (x, y) in mm.
    Everything goes to one sheet: the one named, else that of the first pin or part mentioned."""

    def __init__(self, document, message, sheet=None, same=False):
        super().__init__(document, message)
        self._scopes = {}
        self.sheet = document.sheet(sheet) if sheet is not None or len(document.sheets()) == 1 else None
        self._begun = time.time()  # what others have placed since is not in `_parts`
        self._parts = {(p.ref, p.unit): p for p in document.parts(power=True)}
        self._circuit = document.circuit()
        self._before = {p: n or None for pins, n in self._circuit.items() for p in pins}
        self._same, self._kept, self._as_was = same, [], None  # `_kept`: pins that are to stay joined to what they are, whatever else the block does
        if same:
            self._note()
        self._left = {}  # id of a removed part: (reference, where its pins were, take along what hangs there)
        self._moved = False
        self._open_ends = set()  # of wires: where they were before a move, and where it takes them
        self._texts = []  # symbols that turned, whose texts KiCad is to place
        self._pairs = []  # [(Pin or label, the same)] for KiCad to join
        self._joined = set()  # where the pins are that get a wire, label, power symbol or another part's pin
        self._placed = set()  # ids of parts and labels that are placed, or whose texts are: `report` says what they lie on
        self._texted = set()  # those of them with a text that `text` has put somewhere
        self._own_texts = None  # the texts of their own, once `text` has read them
        self._drawn = []  # wires drawn by places: [(a, b)]
        self._ways = []  # the same, by calls: [(the corners, those of them that the call names)]
        self._passed = []  # what a wire was led round, though it is open or loose: [(its place, how many wires are there, in words, one end, the other)]
        self.renamed = {}  # net: its new name
        # Of the calls that span sheets (sheets.py)
        self.new_sheets, self.drawn = {}, {}  # {name: SheetInstance}, {sheet_key: sheets.Drawn}
        self.published = {}  # {net: name of the global labels that hold it together, where `to_sheet` cut it}
        self.nets_of = {i: n for (_, i), n in document.nets().items()}  # {id: net} before the block, and of what `to_sheet` adds
        self.placed_on = {}  # {sheet_key: ids of labels made}
        self._promised = set()  # references given to symbols that are not in `_parts`

    def _note(self):
        """What `_taken_back` needs without a window, where there is no undo"""
        if self._as_was is None and self.document.session.headless:
            self._as_was = [(s, s.get_items()) for s in (self.at_sheet(s) for *_, s in self.document.sheets())]

    def _taken_back(self):
        if self.document.session.headless:
            from .circuit import put_back
            answer = put_back(self.document, self._as_was)
            left = self.document.compare(self._circuit) or answer.message
            return f'made, and NOT taken back whole ({left}): `kc stop --discard` drops all since the last save' if left else 'nothing done'
        try:
            self.document.session.steps.take_back(self.document)
        except (ApiError, Busy) as e:
            return f'made, and NOT taken back ({e}): `kc undo`'
        return 'nothing done'

    def at_sheet(self, sheet):
        """`sch.api` of a sheet: one object for each, as a block's items go by it"""
        return self._scopes.setdefault(sheet_key(sheet), self.document.api.for_sheet(sheet))

    def relies_on(self, *what):
        for w in what:
            if isinstance(w, SheetPin):  # KiCad gives them with their sheet's box only
                box = next((b for b in self.scope.get_sheet_symbols() for p in b.pins if p.id.value == w.id.value and p.position == w.position), None)
                if box is None:
                    raise Problem(f'the sheet pin {w.text.value!r} was moved or deleted in the editor since it was read: nothing done, read again')
                w = box
            super().relies_on(w)

    def _where(self, item):
        """The scope of an item that none was named with: a symbol and a sheet's box know their sheet; else the block's, or without one the sheet in the editor"""
        path = getattr(item.proto, 'path', None)
        if path is not None and path.path and (sheet := next((s for *_, s in self.document.sheets() if s.path.proto.path == path.path), None)):
            return self.at_sheet(sheet)
        return self.scope if self.sheet is not None else None

    def _on(self, sheet):
        if self.sheet is None:
            self.sheet = sheet
        elif sheet.path.proto != self.sheet.path.proto:
            raise Problem(f'this edit is on sheet {self.sheet.name!r}, that is on {sheet.name!r}: one edit, one sheet')

    @property
    def scope(self):
        self._check()
        if self.sheet is None:
            self.sheet = self.document.sheet()
        if not hasattr(self, '_scope'):
            self._scope = self.at_sheet(self.sheet)
        return self._scope

    def create(self, item, scope=None, say=True):
        """Adds an item to the block's sheet; without one, to that in the editor, or without a window the root."""
        if isinstance(item, SheetSymbol) and not item.page_number:  # KiCad counts before any of the block's sheets is there: all would get one number
            taken = {n for n, *_ in self.document.sheets()} | {i.page_number for _, i in (*self.created, *self.new.values()) if isinstance(i, SheetSymbol)}
            item.page_number = next(n for n in map(str, itertools.count(1)) if n not in taken)
        self._faced(item)
        return super().create(item, scope or (self.scope if self.sheet is not None else None), say)

    @staticmethod
    def _faced(item):
        """The names of a sheet's pins run into its box, whatever they were copied from"""
        for p in item.pins if isinstance(item, SheetSymbol) else ():
            if p.side in EDGES:
                p.spin_style = SPIN[tuple(-v for v in EDGES[p.side])]

    def update(self, item, scope=None):
        self._faced(item)
        return super().update(item, scope or self._where(item))

    def delete(self, item, scope=None):
        super().delete(item, scope or self._where(item))

    def _scope_of(self, part):
        if isinstance(part, Part) and (self.sheet is None or sheet_key(part.sheet) != sheet_key(self.sheet)):
            return self.at_sheet(part.sheet)
        return self.scope

    def _pin(self, name):
        if isinstance(name, Pin):
            return name
        ref, _, key = name.partition('.')
        for (r, _), p in self._parts.items():
            if r == ref and any(key in (q.number, q.name) for q in p.pins):
                return p.pin(key)
        raise Problem(f'no pin {name}')

    def _part(self, ref):
        if isinstance(ref, Part):
            return ref
        if isinstance(ref, SchematicSymbolInstance):  # as read from `scope`
            sheet = next(s for *_, s in self.document.sheets() if s.path.proto.path == ref.proto.path.path)
            return Part(self.document, sheet, ref)
        for (r, _), p in self._parts.items():
            if r == ref:
                return p
        raise Problem(f'no {ref} in the schematic')

    def _point(self, p):
        """(x, y), the way out of a pin there or None."""
        if isinstance(p, (str, Pin)):
            pin = self._pin(p)
            self._on(pin.sheet)
            self.relies_on(pin)
            return pin.at, pin.out
        if hasattr(p, 'position'):  # a label, or a sheet's pin
            self.relies_on(p)
            return mm(p.position), EDGES.get(p.side) if isinstance(p, SheetPin) else None
        if any(abs(v / GRID - round(v / GRID)) > 1e-3 for v in p):
            near = sorted(itertools.product(*({math.floor(v / GRID + 1e-3), math.ceil(v / GRID - 1e-3)} for v in p)),
                          key=lambda q: math.dist(p, (q[0] * GRID, q[1] * GRID)))
            raise Problem(f'{p[0]:g},{p[1]:g} is off the {GRID} mm grid: a wire or pin there would not connect. Nearest on it: ' +
                          '  '.join(f'{x * GRID:g},{y * GRID:g}' for x, y in near))
        return (round(p[0], 4), round(p[1], 4)), None

    def place(self, lib, at, by=(0, 0), pin=None, ref=None, value=None, footprint=None, angle=0, mirror=None, unit=1, dnp=None, in_bom=None, **fields):
        """Puts a library symbol on the sheet and returns its Part. `at`: a point, moved `by` (dx, dy); the symbol's
        origin goes there, or its pin `pin`. `ref`: the next free one if left out. `mirror`: 'x' (upside down) or 'y'. `dnp`, `in_bom`, fields: as in `set`."""
        (x, y), _ = self._point(at)
        library = self.document.session.library_item(lib)
        s = SchematicSymbolInstance()
        p = s.proto
        p.id.value = str(uuid.uuid4())
        s.definition = library
        p.lib_id.CopyFrom(library.proto.id)
        p.unit.unit = unit
        for f in ('reference', 'value', 'footprint', 'datasheet', 'description'):
            getattr(p, f'{f}_field').CopyFrom(getattr(library.proto, f'{f}_field'))
        p.attributes.CopyFrom(library.proto.attributes)
        self._attributes(p, dnp, in_bom)
        s.transform.orientation = ANGLES[angle % 360]
        s.transform.mirror_x, s.transform.mirror_y = mirror == 'x', mirror == 'y'
        part = Part(self.document, self.sheet or self.document.sheet(), s)
        s.reference = ref or self._free(library.reference_field.text.value)
        x, y = x + by[0], y + by[1]
        if pin is not None:
            dx, dy = part.pin(pin).at
            x, y = x - dx, y - dy
        s.position = vec((round(x / GRID) * GRID, round(y / GRID) * GRID))
        if value is not None:
            s.value = value
        if footprint is not None:
            s.footprint_field.text.value = footprint
        self._fields(part, fields)
        for name in ('reference', 'value', 'footprint', 'datasheet', 'description'):
            f, there = getattr(s, f'{name}_field'), getattr(library, f'{name}_field')
            f.text.position = s.position  # where KiCad finds their places, if the symbol lets it (`allow_auto_place`, as the stock ones do)
            if not there.allow_auto_place:  # else where the library has it, turned and mirrored with the part
                (lx, ly), a = mm(there.text.position), math.radians(angle)
                lx, ly = -lx if mirror == 'y' else lx, -ly if mirror == 'x' else ly
                f.text.position = vec((s.position.x / 1e6 + lx * math.cos(a) + ly * math.sin(a), s.position.y / 1e6 - lx * math.sin(a) + ly * math.cos(a)))
        self._parts[part.ref, unit] = part
        self.create(s, self.scope, say=False)
        self._placed.add(p.id.value)
        self._joined |= {q.at for q in part.pins}
        self.changes.append(f'+ {part.ref} {part.value} ({part.lib}) at {part.at[0]:g},{part.at[1]:g}')
        self._footprint_known(footprint)
        return part

    def _free(self, prefix):
        prefix = prefix.rstrip('?0123456789') or 'U'
        with held(REFS) as given:  # another agent may be placing parts too
            mine, now = os.getpid(), time.time()
            for project in list(given):
                given[project] = {r: v for r, v in given[project].items() if now - v[1] < PROMISED}
                if not given[project]:
                    del given[project]
            here = given.setdefault(self.document.session.project, {})
            others = {r for r, (pid, _, sent) in here.items() if pid != mine and (not sent or sent > self._begun)}
            taken = {int(r[len(prefix):]) for r in {r for r, _ in self._parts} | self._promised | others if r.startswith(prefix) and r[len(prefix):].isdigit()}
            n = next(i for i in range(1, 100000) if i not in taken)
            here[ref := f'{prefix}{n:0{4 if prefix.startswith("#") else 1}d}'] = [mine, now, 0]
        return ref

    def _end(self, kind):
        """A block that comes to nothing gives its numbers back. One that is sent keeps them only for blocks that had begun by then: later ones read them from KiCad"""
        failed = True
        try:
            done = super()._end(kind)
            failed = bool(kind)
            return done
        finally:
            with held(REFS) as given:
                here = given.get(self.document.session.project, {})
                for r in [r for r, (pid, _, sent) in here.items() if pid == os.getpid() and not sent]:
                    if failed:
                        del here[r]
                    else:
                        here[r][2] = time.time()

    def _footprint_known(self, name):
        """Says if a footprint's library is in no table: KiCad takes it, and only the board's update would fail"""
        nickname = (name or '').partition(':')[0]
        with contextlib.suppress(Problem):  # no tables at all
            if nickname and nickname not in self.document.session.libraries('footprint'):
                self.changes.append(f'! the footprint library {nickname!r} is not in the tables of this KiCad: `kc sync` could not put {name} on the board')

    def next_power(self):
        self._promised.add(ref := self._free('#PWR'))
        return ref

    def new_sheet(self, name, at, size=(25.4, 12.7), file=None, inside=None):
        """A new sheet, its box about at `at` on the block's sheet, or on the one named `inside`. `sheet_pins` makes it as large as its pins need, and
        moves it to the nearest place that is free then."""
        from . import sheets
        self._check()
        return sheets.new_sheet(self, name, at, size, file, inside)

    def to_sheet(self, what, sheet, wires=True, at=None):
        """Takes to `sheet` (also a new one of the block) all that is drawn in an area (x1, y1, x2, y2) of the block's sheet; or parts, by reference or a
        list, with the wires, labels and power symbols among them, or without. They keep their ids, references and fields, so the board
        keeps its footprints. A wire to what stays is cut: a global label at both ends, or the supply's symbol. `at`: its upper left corner there."""
        from . import sheets
        self._check()
        sheets.to_sheet(self, what, sheet, wires, at)

    def sheet_pins(self, *names, sheets=None, wires=2):
        """Leads nets from sheet to sheet by sheet pins and hierarchical labels, in place of their global labels: all nets that have such, but for supplies,
        or those named ('SPI_*' too). `sheets`: join the nets of these names on these sheets, whatever labels they have there. On the sheet
        above: a wire where up to `wires` ends face each other on new sheets, else a label at each pin; `wires=0`: labels only."""
        from . import sheets as module
        self._check()
        module.sheet_pins(self, names, sheets, wires)

    @staticmethod
    def _attributes(own, dnp, in_bom):
        if dnp is not None:
            own.attributes.do_not_populate = dnp
        if in_bom is not None:
            own.attributes.exclude_from_bill_of_materials = not in_bom

    @staticmethod
    def _fields(part, fields):
        have = {f.name: f for f in part.item.user_fields}
        if wrong := [name for name in fields if name not in have and name in NO_FIELD]:
            raise Problem(f'nothing done: {", ".join(wrong)} is no argument here, and would have become a field of that name')
        for name, text in fields.items():
            if name not in have:
                f = SchematicField()
                f.name, f.visible = name, False
                f.text.position = part.item.position
                have[name] = f
            have[name].text.value = str(text)
        if fields:
            part.item.user_fields = list(have.values())

    def wire(self, a, b, *more):
        """Joins pins: KiCad draws, when the block ends, all wires of the block together, round symbols and texts. With a place (x, y)
        among the points: straight from one to the next, with a corner where two are not in line."""
        points = a, b, *more
        ends = [self._point(p) for p in points]
        self._joined |= {p for p, out in ends if out}
        if not any(isinstance(p, (tuple, list)) for p in points):
            self._check()
            items = [self._pin(p) if isinstance(p, str) else p for p in points]
            self._pairs += zip(items, items[1:])
            return
        line = [ends[0][0]]
        for (a, out), (b, into) in zip(ends, ends[1:]):
            if a[0] != b[0] and a[1] != b[1]:
                upright = out[1] if out else into and not into[1]
                line.append((a[0], b[1]) if upright else (b[0], a[1]))
            line.append(b)
        line = self._draw(line, {p for p, _ in ends})
        if len(line) < 2:
            self.changes.append(f'no wire needed: {" and ".join(map(str, points))} touch at {line[0][0]:g},{line[0][1]:g}')

    def _draw(self, line, named):
        """Wires from corner to corner, just there. `named`: those of the corners that are meant to join what is there. Returns the corners that differ."""
        line = [p for p, before in zip(line, [None] + line) if p != before]  # pins that touch need no wire
        for a, b in zip(line, line[1:]):
            w = SchematicLine()
            w.proto.id.value = str(uuid.uuid4())
            w.start, w.end, w.type = vec(a), vec(b), st.SLT_WIRE
            self.create(w, self.scope, say=False)
            self._drawn.append((a, b))
        if len(line) > 1:
            self._ways.append((line, named))
            self.changes.append('+ wire ' + ' - '.join(f'{x:g},{y:g}' for x, y in line))
        return line

    def _lead(self):
        """Before KiCad draws the wires between pins. It leads each round all that connects to anything: also round an open end, a loose label or a pin of the
        same net that lies between two pins in line. Then the wire is drawn here, straight through these, unless something else lies on the way too. What is
        open or loose and stays off a wire is noted for `_alone`. And tells what the wires drawn by places join besides the points they were given."""
        from .circuit import Joined
        place = lambda end: end.at if isinstance(end, Pin) else mm(end.position)
        joined, ends = Joined(self, [line for line, _ in self._ways]), [(a, b, place(a), place(b)) for a, b in self._pairs]
        corners = collections.Counter(p for line, _ in self._ways for p in line)
        given, told = {p for _, named in self._ways for p in named}, set()
        for line, named in self._ways:
            for p in named:  # what the call puts together
                joined.join(p)
        was = {p: joined.nets(p) for p in joined.things}
        for *_, p, q in ends:
            joined.join(p, q)
        for line, named in self._ways:  # with the ends that nothing else is at, such as a stub's with its label
            labels = {p: {words for _, words, _ in joined.things.get(p, ())} for p in line}
            joined.join(line[0], *(p for p in line if p in named or not joined.others(p) and len(labels[p]) < 2 and (labels[p] or p in given or corners[p] == 1)))
        for line, named in self._ways:
            also = [p for p in dict.fromkeys(p for a, b in zip(line, line[1:]) for p in joined.on(a, b)) if p not in named and p not in told and not joined.one(line[0], p) and (
                corners[p] or joined.others(p) and not joined.is_open(p) or joined.named(p) and joined.named(line[0]))]  # else a loose label, or one the block puts there
            told.update(also)
            if also:
                worse = any(joined.named(p) or len(joined.pins(p)) > 1 for p in also)
                self.changes.append(f'{"!" * worse or " "} the wire {" - ".join(f"{x:g},{y:g}" for x, y in line)} also joins what lies on it: ' + ', '.join(map(joined.words, also)))
            joined.join(*line, *also)
        rest = []
        for pair, (a, b, p, q) in zip(self._pairs, ends):
            straight, on, meets = p[0] == q[0] or p[1] == q[1], [], []
            if not joined.by_wires(p, q):
                ways = [(p, q)] if straight else [w for c in ((p[0], q[1]), (q[0], p[1])) for w in ((p, c), (c, q))]
                on = [t for t in dict.fromkeys(t for w in ways for t in joined.on(*w)) if t not in (p, q)]
            if straight and not self._moved:  # where the wires are after a move only KiCad knows
                own = [t for t in on if t in was and was[t] in (was[p], was[q])]
                loose = [t for t in on if t not in own and not joined.one(t, p) and joined.is_open(t)]
                named = [t for t in loose if joined.named(t)]
                if named and (joined.named(p) or not joined.one(*named)):  # one net, one name
                    loose = [t for t in loose if t not in named]
                if all(t in own or t in loose or joined.one(t, p) for t in on):
                    meets = [t for t in own if joined.ways(t) < 2 and (was[p] != was[q] or not joined.is_pin(t))] + loose
                    meets.sort(key=lambda t: math.dist(t, p))
            if meets:
                self._draw([p, *meets, q], {p, q, *meets})
                self.changes.append('  it meets on the way: ' + ', '.join(map(joined.words, meets)))
                joined.join(p, *meets)
                continue
            rest.append(pair)
            for t in on:
                if joined.ways(t) == 0 and not joined.is_pin(t) or straight and not joined.one(t, p) and (
                        joined.is_open(t) or joined.is_pin(t) and len(joined.pins(t)) < 2 and not joined.named(t)):
                    self._passed.append((t, joined.ways(t), joined.words(t), a, b))
        self._pairs = rest

    def _connect(self):
        """The request for the wires that KiCad is to draw."""
        def ident(end):
            if not isinstance(end, Pin):
                return end.id
            if sum(p.number == end.number for p in end.part.pins) > 1:  # the number doesn't tell which
                return KIID(value=end.id)
            return end.part.item.id, end.number  # the ids of the pins are others once KiCad has made the symbol

        return self.scope.connect_command([(ident(a), ident(b)) for a, b in self._pairs])

    def _connected(self, response):
        from kipy.proto.schematic.schematic_editing_pb2 import CS_ALREADY_CONNECTED, CS_OK, CS_USE_LABELS, ConnectPinsResponse

        refused, result = [], ConnectPinsResponse.FromString(response.value)
        self.by_kicad |= {w.id.value for w in _wires(result)}
        for ends, r in zip(self._pairs, result.pairs):
            a, b = map(a_name, ends)
            if r.status == CS_OK:
                self.changes.append(f'+ wire {a} to {b}: ' + ' - '.join(f'{p.x_nm / 1e6:g},{p.y_nm / 1e6:g}' for p in r.path) +
                                    (f', crosses {r.crossings}' if r.crossings else ''))
            elif r.status == CS_ALREADY_CONNECTED:
                self.changes.append(f'no wire needed: {a} and {b} are connected already')
            else:
                refused.append(f'{a} to {b}: {"" if r.status == CS_USE_LABELS else "others would be connected too, "}{r.message}')
        if refused:
            raise Problem('nothing done, KiCad finds no good way for a wire. ' + '; '.join(refused) + '. Put `e.label` with the same name at '
                          'both ends or, for a supply or ground, `e.power`; or place the part nearer. If you see a good way, draw it: '
                          '`e.wire(pin, (x, y), pin)`')

    def _stub(self, at, stub):
        """A wire `stub` mm long out of a pin; the point it ends at and its direction."""
        p, out = self._point(at)
        if out:
            self._joined.add(p)
        if stub and out:
            end = (round(p[0] + out[0] * stub, 4), round(p[1] + out[1] * stub, 4))
            self._draw([p, end], {p})
            return end, out
        return p, out

    def power(self, net, at, stub=0, lib=None):
        """A power symbol at a point, or at the end of a stub out of a pin: that of the net's name in `power` or the project's libraries, else a stock
        one that gets the name as its value; or `lib`. Ground stands upright under its point, a supply above; at a pin that points
        sideways it lies that way. The words of a PWR_FLAG are hidden."""
        p, out = self._stub(at, stub)
        if not lib and ':' in net:
            lib, net = net, net.partition(':')[2]
        lib = lib or self._power_symbol(net)
        pins = self.document.session.library_item(lib).pins
        ground = bool(pins) and OUT.get(pins[0].orientation) == (0, -1)  # its body hangs below its pin
        angle = 0
        if out and out[0]:
            angle = {(1, True): 90, (-1, True): 270, (1, False): 270, (-1, False): 90}[out[0], ground]
        elif out and (out[1] < 0) == ground:
            angle = 180
        part = self.place(lib, p, angle=angle, value=net)
        if lib.endswith(':PWR_FLAG'):  # its shape says it all, its words lie on the labels beside it
            part.item.value_field.visible = False
        return part

    def _power_symbol(self, net):
        client = self.document.session.client
        own = [r.nickname for r in client.get_library_table(LibraryType.LT_SYMBOL, LibraryTableScope.LTS_PROJECT).rows if not r.disabled]
        for nickname in ['power', *own]:
            with contextlib.suppress(ApiError):
                if client.get_library_symbol(f'{nickname}:{net}').proto.type in (st.SST_GLOBAL_POWER, st.SST_LOCAL_POWER):
                    return f'{nickname}:{net}'
        lib = 'power:GND' if re.search('GND|VSS|VEE', net, re.I) else 'power:VCC'
        self.changes.append(f'  no power symbol {net} in the libraries: {lib} with that value, which names the net')
        return lib

    def label(self, net, at, stub=2.54, kind='local'):
        """A label on a point, or at the end of a stub out of a pin. kind: 'local' (this sheet), 'global', 'hierarchical'."""
        p, out = self._stub(at, stub)
        if not out:  # a point: off the end of the wire that ends there
            from .circuit import off_end
            out = off_end([*((mm(i.start), mm(i.end)) for i in self.scope.get_lines() if i.type in (st.SLT_WIRE, st.SLT_BUS)), *self._drawn], p, None)
        item = {'local': LocalLabel, 'global': GlobalLabel, 'hierarchical': HierarchicalLabel}[kind]()
        item.proto.id.value = str(uuid.uuid4())
        item.position = vec(p)
        item.text.value = net
        item.spin_style = SPIN[out or (1, 0)]
        self.create(item, self.scope, say=False)
        self._placed.add(item.id.value)
        self.changes.append(f'+ {kind} label {net} at {p[0]:g},{p[1]:g}')
        return item

    def no_connect(self, at):
        p, _ = self._point(at)
        item = NoConnectMarker()
        item.proto.id.value = str(uuid.uuid4())
        item.position, item.proto.size.value_nm = vec(p), 1219200  # KiCad's own, 48 mil: one without a size is a point there
        self.changes.append(f'+ no-connect at {p[0]:g},{p[1]:g}')
        return self.create(item, self.scope, say=False)

    def set(self, ref, value=None, footprint=None, dnp=None, new_ref=None, in_bom=None, variant=None, **fields):
        """Changes a part, all units of it: value, footprint, "do not populate", whether it is in the bill of materials, reference, other
        fields. Of the default design variant or, but for the reference, what `variant` has otherwise."""
        part = self._part(ref)
        self._on(part.sheet)
        told = part.ref + (f' in design variant {variant!r}' if variant else '') + ': ' + ', '.join(f'{k} {v}' for k, v in dict(
            value=value, footprint=footprint, dnp=dnp, ref=new_ref, in_bom=in_bom, **fields).items() if v is not None)
        if variant:
            if variant not in (names := [v.name for v in self.document.api.get_variants()]):
                raise Problem(f'no design variant {variant!r}: ' + (', '.join(map(repr, names)) or 'the project has none'))
            if new_ref is not None:
                raise Problem('the reference is the same in all design variants')
        # KiCad takes units that differ, and then makes a bill of materials with both values and refuses to sync
        for p in [part] + [p for p in self._parts.values() if p.ref == part.ref and p.unit != part.unit and not p.ref.endswith('?')]:
            s = p.item
            if variant:
                texts = {k: str(v) for k, v in {'Value': value, 'Footprint': footprint, **fields}.items() if v is not None}
                if missing := texts.keys() - {'Value', 'Footprint', 'Datasheet', 'Description', *p.fields()}:  # KiCad drops them silently
                    raise Problem(f'{part.ref} has no field {", ".join(missing)}: set it without `variant` first, in a block of its own')
                records = s.proto.variants.variants
                own = next((r for r in records if r.name == variant), None)
                if own is None:  # a new one starts as the part is
                    own = records.add(name=variant, attributes=s.proto.attributes)
                own.fields.update(texts)
            else:
                own = s.proto
                if value is not None:
                    s.value = value
                if footprint is not None:
                    s.footprint_field.text.value = footprint
                if new_ref is not None:
                    s.reference = new_ref
                self._fields(p, fields)
            self._attributes(own, dnp, in_bom)
            self.update(s, self.scope if sheet_key(p.sheet) == sheet_key(self.sheet) else self.document.api.for_sheet(p.sheet))
        self._footprint_known(footprint)
        self.changes.append(told if variant else '; design variant '.join([told, *part.variants()]))
        return part

    def note(self, text, at, size=1.27, angle=0):
        """A free text on the block's sheet, `size` mm high, `angle` 0 or 90. To change one: `e.text`."""
        t = SchematicText()
        t.value, t.position = text, vec(at)
        t.text.attributes.size, t.text.attributes.angle = vec((size, size)), angle
        x, y = mm(t.position)
        self.changes.append(f'+ text {text!r} at {x:g},{y:g}')
        return self.create(t, say=False)

    def text(self, ref, field='value', to=None, by=None, angle=None, visible=None, words=None, size=None, remove=False):
        """Texts. `ref`: parts, by reference, 'R*' or a list: the text of their `field` ('reference', 'value', 'LCSC'...). Or texts of their
        own: by their words ('rev*'), by the place (x, y) of one, or as read from `sch.api`; on the block's sheet, without one on all.
        `to` a point (one text) or `by` (dx, dy), off the grid if need be; `angle` as it is to read: 0 or 90; `visible`; `size` mm high.
        Texts of their own also: `words`, `remove`."""
        def free():
            if self._own_texts is None:
                sheets = [self.sheet] if self.sheet else [s[3] for s in self.document.sheets()]
                self._own_texts = list({i.id.value: (i.value, mm(i.top_left if hasattr(i, 'top_left') else i.position), i, s)
                                   for s in sheets for i in self.document.api.for_sheet(s).get_text()}.values())
            return self._own_texts

        def parts():
            return self.document.parts(sheet=self.sheet) if self.sheet else self.document.parts()
        # one reference alone: as for other methods, the part's first unit
        found, texts = ([self._part(ref)], []) if isinstance(ref, Part) or isinstance(ref, str) and any(r == ref for r, _ in self._parts) else \
            text_targets(ref, parts, free)
        if to is not None and len(found) + len(texts) > 1:
            raise Problem(f'`to` is for one text, these are {len(found) + len(texts)}: `by`')
        if found and (words is not None or remove):
            raise Problem("the words of a part's text are `e.set`; `visible=False` hides one")
        if texts and visible is not None:
            raise Problem('a text of its own cannot be hidden: `remove=True`')
        sheets = {sheet_key(s): s for s in (*(p.sheet for p in found), *(t[3] for t in texts))}
        if len(sheets) == 1:
            self._on(*sheets.values())
        scope = lambda sheet: self.scope if len(sheets) == 1 else self.document.api.for_sheet(sheet)

        def state(text, shown):
            return mm(text.position), text.attributes.angle, text.attributes.size.x, text.value, shown
        lines, same, without = [], 0, []
        for part in found:
            own = {'reference': part.item.reference_field, 'value': part.item.value_field, 'footprint': part.item.footprint_field}
            users = list(part.item.user_fields)
            f = own.get(field.lower()) or next((u for u in users if u.name == field), None)
            if f is None:
                if len(found) == 1:
                    raise Problem(f'{part.ref} has no field {field!r}: ' + ', '.join([*own, *(u.name for u in users)]))
                without.append(part.ref)
                continue
            before = state(f.text, f.visible)
            if by is not None or to is not None:
                f.text.position = vec(to if by is None else (before[0][0] + by[0], before[0][1] + by[1]))
            if angle is not None:  # KiCad turns it with the symbol
                f.text.proto.attributes.angle.value_degrees = (angle + (90 if part.angle in (90, 270) else 0)) % 180
            if size is not None:
                f.text.attributes.size = vec((size, size))
            if visible is not None:
                f.visible = visible
            if state(f.text, f.visible) == before:
                same += 1
                continue
            if field.lower() not in own:
                part.item.user_fields = users
            self.update(part.item, scope(part.sheet))
            if len(sheets) == 1 and f.visible:  # what overlaps is looked for on one sheet; a hidden text covers nothing
                self._placed.add(part.item.id.value)
                self._texted.add(part.item.id.value)
            x, y = mm(f.text.position)
            lines.append(f'{part.ref} {field} at {x:g},{y:g}' + ('' if f.visible else ', hidden'))
        for had, at, item, sheet in texts:
            if remove:
                self.delete(item, scope(sheet))
                lines.append(f'- text {had!r} at {at[0]:g},{at[1]:g}')
                continue
            box = hasattr(item, 'top_left')
            attributes = item.textbox.attributes if box else item.text.attributes
            state_of = lambda: (mm(item.top_left if box else item.position), attributes.angle, attributes.size.x, item.value)
            before = state_of()
            if words is not None:
                item.value = words
            if size is not None:
                attributes.size = vec((size, size))
            if angle is not None:
                attributes.angle = angle
            if by is not None or to is not None:
                dx, dy = by if by is not None else (to[0] - at[0], to[1] - at[1])
                for corner in ('top_left', 'bottom_right') if box else ('position',):
                    x, y = mm(getattr(item, corner))
                    setattr(item, corner, vec((x + dx, y + dy)))
            if state_of() == before:
                same += 1
                continue
            self.update(item, scope(sheet))
            x, y = state_of()[0]
            lines.append(f'text {item.value!r} at {x:g},{y:g}')
        self.changes += lines if len(lines) <= 5 else [f'{len(lines)} texts changed, the first: {"; ".join(lines[:3])}']
        if without:
            self.changes.append(f'no field {field!r} on: {" ".join(without[:8])}' + ' ...' * (len(without) > 8))
        if same:
            self.changes.append(f'texts: {"nothing to change, " if not lines else ""}{same} {"is" if same == 1 else "are"} so already')

    def rename_net(self, old, new):
        """Gives a net another name: every label and sheet pin that spells the old one, on all sheets. A sheet used twice has its
        labels once: its other net of that name follows. `renamed` has all of them, {old: new}."""
        document = self.document
        nets = document.nets(fresh=True)
        full = document.net(old)
        base = full.split('/')[-1]
        new = new.removeprefix(full[:len(full) - len(base)]).replace('/', '{slash}')  # a slash in a name, as KiCad writes it
        self.renamed[full] = full[:len(full) - len(base)] + new
        count, kept, done = 0, set(), set()
        for *_, sheet in document.sheets():
            scope, key = document.api.for_sheet(sheet), sheet_key(sheet)
            mine = [i for i in scope.get_labels() if nets.get((key, i.id.value)) == full]
            for box in [i for i in scope.get_items() if isinstance(i, SheetSymbol)]:
                pins = list(box.pins)
                hit = [p for p in pins if nets.get((key, p.id.value)) == full and p.text.value.replace('/', '{slash}') == base]
                if hit and box.id.value not in done:
                    for p in hit:
                        p.text.value = new
                    box.pins = pins
                    done.add(box.id.value)
                    count += len(hit)
                    self.update(box, scope)
            for i in mine:
                if i.text.value.replace('/', '{slash}') != base:
                    kept.add(i.text.value)
                elif i.id.value not in done:  # a sheet used twice has its labels once
                    i.text.value = new
                    done.add(i.id.value)
                    count += 1
                    self.update(i, scope)
        if not count:
            raise Problem(f'no label spells {base!r}: the net has its name from a power symbol or a pin. Place another symbol, or a label')
        along = {n: n[:len(n) - len(base)] + new for (_, key), n in nets.items() if key in done and n.split('/')[-1] == base}
        self.renamed.update(along)
        for n in self.renamed.values():
            if n in nets.values():
                raise Problem(f'there is a net {n} already: the two would become one')
        others = ' '.join(n for o, n in along.items() if o != full)  # not what the block renamed before
        self.changes.append(f'net {full} renamed to {self.renamed[full]}: {count} label{"s" if count > 1 else ""} and sheet pins' +
                            (f'; with it, on the other use of the sheet: {others}' if others else '') + (f'; other labels on it stay: {" ".join(sorted(kept))}' if kept else ''))

    def move(self, refs, by=None, to=None, wires=True, nets=False):
        """Moves a part, or a list of them, by (dx, dy), or the first one's origin to a point. Wires follow and labels stay on them, as when
        the person drags. Would that connect or part any pins, the edit is refused and says which; `nets=True` moves all the same, as
        to put a part into a wire. `wires=False` leaves the wires where they are."""
        from kipy.proto.schematic.schematic_editing_pb2 import MS_NETS_WOULD_CHANGE, MoveItemsResponse  # not in every KiCad's bindings
        things = [self._part(r) if isinstance(r, (str, Part, SchematicSymbolInstance)) else r for r in (refs if isinstance(refs, (list, tuple)) else [refs])]
        told_of = list(things)
        for box in [t for t in things if isinstance(t, SheetSymbol)] if wires else ():  # with its pins' own wires and labels, which else would be drawn out
            there = {t.id.value for t in things if not isinstance(t, Part)}
            things += [i for i in self.hanging(*box.pins) if i.id.value not in there]
        parts = [p for p in things if isinstance(p, Part)]
        for p in parts:
            self._on(p.sheet)
        if self._left:
            raise Problem(APART)
        first = mm(getattr(getattr(things[0], 'item', things[0]), 'position', None) or things[0].start)
        if by and all(abs(v / GRID - round(v / GRID)) < 1e-3 for v in (first[0] + by[0], first[1] + by[1])):  # also one that brings it back on the grid
            dx, dy = by
        else:
            (x, y), _ = self._point(by or to)
            dx, dy = (x, y) if by else (x - first[0], y - first[1])
        d, held, scope = vec((dx, dy)), {}, self.scope
        if wires:
            things, held = self._carried(things, dx, dy)
            told_of = [t for t in told_of if getattr(t, 'item', t).id.value not in held]
        items = [getattr(p, 'item', p) for p in things]

        def told(response):
            result = MoveItemsResponse.FromString(response.value)
            if result.status == MS_NETS_WOULD_CHANGE:
                changes = [f'{c.description}: {c.old_net or "no net"} -> {c.new_net or "no net"}' for c in result.net_changes]
                raise Problem('nothing done: the move would change what is connected: ' + '; '.join(changes[:12]) + f' and {len(changes) - 12} more' * (len(changes) > 12) +
                    '. Another place, or `nets=True` if that is meant')
            drawn = _wires(result)
            self.by_kicad |= {w.id.value for w in drawn}
            if others := [w for w in drawn if w.id.value not in {i.id.value for i in items}]:
                lines = [' - '.join('{:g},{:g}'.format(*p) for p in w) for w in sorted(sorted((mm(w.start), mm(w.end))) for w in others)]
                self.changes.append(f'  {len(lines)} wire{"s" * (len(lines) > 1)} drawn along: ' + ', '.join(lines[:4]) + ' ...' * (len(lines) > 4))

        self.then(scope.move_command(items, d, drag=wires, allow_net_changes=nets), items, scope, told)
        self._placed |= {i.id.value for i in items}
        self._moved = True
        for s in (p.item for p in parts):  # as KiCad will do, for what follows in the block
            s.position += d
            for f in [s.reference_field, s.value_field, s.footprint_field, s.datasheet_field, s.description_field, *s.user_fields]:
                f.text.position += d
        self.changes += [f'{p.ref} to {p.at[0]:g},{p.at[1]:g}' if isinstance(p, Part) else f'{describe(p)}, moved by {dx:g},{dy:g}' for p in told_of]
        self.changes += [f'{describe(w)} is not moved but drawn along: its end at {p[0]:g},{p[1]:g} is on what stays' for w, p in held.values()]
        return told_of[0]

    def _ends(self, parts, own=()):
        """((points, lines) of what stays, the same of what moves, [junctions that stay]) on the block's sheet. Points: those of pins, labels and the like; lines: wires
        and buses. own: the ids of what moves"""
        found, junctions = ((set(), []), (set(), [])), []
        for i in [*self._scope.get_items(), *(i for s, i in self.created if s is self._scope)]:
            points, lines = found[i.id.value in own]
            if i.id.value in self.removed:
                continue
            if isinstance(i, SchematicLine):
                lines += [i] * (i.type in (st.SLT_WIRE, st.SLT_BUS))
            elif isinstance(i, Junction):
                junctions += [i] * (i.id.value not in own)
            elif isinstance(i, SheetSymbol):
                points.update(mm(p.position) for p in i.pins)
            elif isinstance(i, BusEntry):
                points.update((mm(i.position), mm(i.position + i.size)))
            elif isinstance(i, (LocalLabel, GlobalLabel, HierarchicalLabel, NoConnectMarker)):
                points.add(mm(i.position))
        for p in parts:
            if p.sheet.path.proto == self.sheet.path.proto and p.item.id.value not in self.removed:
                found[p.item.id.value in own][0].update(q.at for q in p.pins)
        return *found, junctions

    def _carried(self, things, dx, dy):
        """(what is to be moved with the junctions on it, but not the wires that would come to lie beyond what they lead to and stays; {id() of such a wire: (it, its
        end there)}). KiCad draws these along by itself: told to move one, it lays another back over it to that end, and the piece beyond is loose. A junction that
        is not moved it leads a wire to."""
        from .circuit import touches
        stays, moves, junctions = self._ends(self._parts.values(), {getattr(t, 'item', t).id.value for t in things})
        at = lambda i: (mm(i.start), mm(i.end))
        on = lambda side, p, but=None: p in side[0] or any(l is not but and touches(p, *at(l)) for l in side[1])
        ends = open_ends(stays[1] + moves[1], stays[0] | moves[0])
        self._open_ends |= {(round(x + a, 4), round(y + b, 4)) for x, y in self._open_ends | ends for a, b in ((0, 0), (dx, dy))}
        held = {}
        for w in moves[1]:
            for p, q in at(w), at(w)[::-1]:
                away = q[0] - p[0], q[1] - p[1]
                if abs(dx * away[1] - dy * away[0]) < 1e-6 and dx * away[0] + dy * away[1] < 0 and on(stays, p) and not on(stays, q) and on(moves, q, w):
                    held[w.id.value] = w, p
        stays[1].extend(w for w, _ in held.values())
        along = [j for j in junctions if on(moves, mm(j.position)) and not on(stays, mm(j.position))]
        return [t for t in things if getattr(t, 'item', t).id.value not in held] + along, held

    def wires(self, a, b=None):
        """The wires that end at a pin, a label or a point; or, with `b`, those of the way from one to the other. For `remove` and `move`."""
        from .circuit import Wiring
        ends = [self._point(p)[0] for p in (a, b) if p is not None]
        lines = {i.id.value: i for i in self.scope.get_lines() if i.type == st.SLT_WIRE}
        if b is None:
            return [i for i in lines.values() if ends[0] in (mm(i.start), mm(i.end))]
        ways, p, found = Wiring(lines.values(), ends).ways(ends[0]), ends[1], {}
        if p not in ways:
            raise Problem(f'no wires lead from {a} to {b}' + (': they are joined by labels or power symbols' if isinstance(a, (str, Pin)) and isinstance(b, (str, Pin)) and (
                net := self._pin(a).net) and net == self._pin(b).net else ''))
        while p != ends[0]:
            p, key = ways[p]
            found[key] = lines[key]
        return list(found.values())

    def hanging(self, *pins):
        """What hangs on these pins and serves nothing else: wires, labels, power symbols, a no-connect: all that the wires reach if there is no other pin and one name at
        most, else up to the next pin or branch. For `remove` and `move`."""
        return [i for i, *_ in self._hanging([(p, [self._point(p)[0]], False) for p in pins], free=True)]

    def turn(self, ref, angle, wires=True, nets=False, at_origin=False):
        """Turns a part counter-clockwise by 90, 180 or 270 degrees, from how it is, about its origin, or at most 3.81 beside it if a wire is straight then
        (not with `at_origin=True`, nor if the person has it selected). What hangs on its pins alone, such
        as a label or a ground, turns along; wires to other pins are drawn anew, or labels in place of one that would lead round the part. If any pin of it would be joined to
        others then, nothing is done (`nets=True`: it is all the same). `wires=False` leaves all that where it is. Its texts are placed anew."""
        if angle % 360 not in (90, 180, 270):
            raise Problem('turn by 90, 180 or 270 degrees')
        turned = {90: lambda x, y: (y, -x), 180: lambda x, y: (-x, -y), 270: lambda x, y: (-y, x)}[angle % 360]

        def change(t):
            back = -1 if t.mirror_x != t.mirror_y else 1  # KiCad turns first, then mirrors
            t.orientation = ANGLES[({v: k for k, v in ANGLES.items()}.get(t.orientation, 0) + back * angle) % 360]
        return self._transform(ref, change, turned, wires, nets, at_origin, f'turned by {angle}')

    def mirror(self, ref, axis, wires=True, nets=False, at_origin=False):
        """Mirrors a part: 'x' upside down, 'y' left to right. The rest as with `turn`."""
        if axis not in ('x', 'y'):
            raise Problem("mirror 'x' (upside down) or 'y' (left to right)")

        def change(t):
            if axis == 'x':
                t.mirror_x = not t.mirror_x
            else:
                t.mirror_y = not t.mirror_y
        return self._transform(ref, change, (lambda x, y: (x, -y)) if axis == 'x' else (lambda x, y: (-x, y)), wires, nets, at_origin, 'upside down' if axis == 'x' else 'left to right')

    def _transform(self, ref, change, turned, wires, nets, at_origin, told):
        from .circuit import Wiring, named_pins
        part = self._part(ref)
        self._on(part.sheet)
        if self._left or self._moved:
            raise Problem(APART)
        ox, oy = part.at
        before, dx, dy, said = part.pins, 0, 0, len(self.changes)

        def there(p):
            x, y = turned(p[0] - ox, p[1] - oy)
            return round(ox + x + dx, 4), round(oy + y + dy, 4)
        if wires:
            if not nets:
                self._note()
                self._kept += [name for name, _ in named_pins(part)]
            items = self.scope.get_items()
            labels = [i for i in items if isinstance(i, (LocalLabel, GlobalLabel, HierarchicalLabel))]
            others = [q for p in self._parts.values() if sheet_key(p.sheet) == sheet_key(part.sheet) and p.item.id.value != part.item.id.value for q in p.pins]
            others += [q for i in items if isinstance(i, SheetSymbol) for q in i.pins]
            where = lambda q: q.at if isinstance(q, Pin) else mm(q.position)
            lines = [i for i in items if isinstance(i, SchematicLine) and i.type == st.SLT_WIRE]
            wiring = Wiring(lines, [where(q) for q in (*before, *others, *labels)])
            along, ways, done = [], {}, set()  # what turns with it; {a pin's place: (the pin, the wires up to the next branch, what to lead a wire to, where they go first)}
            for at in dict.fromkeys(p.at for p in before):
                alone = [i for i, *_ in self._hanging([(part.ref, [at], False)], free=part) if i.id.value not in done]
                done |= {i.id.value for i in alone}
                ends = [i for i in alone if not isinstance(i, SchematicLine)]
                if ends or alone and not any(where(q) in wiring.of and wiring.of[where(q)] == wiring.of.get(at) for q in (*others, *labels)):
                    along.append((at, alone, ends))
                    continue
                near = sorted((q for q in (*others, *labels) if where(q) == at or wiring.of.get(where(q), -1) == wiring.of.get(at, -2)), key=lambda q: math.dist(where(q), at))
                near = near or [p for p in before if p.at != at and wiring.of.get(p.at, -1) == wiring.of.get(at, -2)]  # two pins of its own, joined
                if near:
                    to, back = at, None
                    while math.dist(to, at) < 2 * STUB and len(on := [p for p, _ in wiring.edges.get(to, ()) if p != back]) == 1:
                        to, back = on[0], to
                    ways[at] = next(p for p in before if p.at == at), alone, near[0], to if to != at else where(near[0])
            (dx, dy), behind = self._best_place(part, there, turned, ways, lines, along, at_origin or self._selected(part))
            for at, alone, ends in along:
                if to := self._shorter(at, alone, ends, turned):
                    wire, end = next(i for i in alone if i is not ends[0]), ends[0]
                    wire.start, wire.end, end.position, end.spin_style = vec(at), vec(to[0]), vec(to[0]), SPIN[to[1]]
                for i in alone:
                    self._turned(i, there, turned)
            for at, (pin, alone, to, first) in ways.items():
                p = there(at)
                if p == at:
                    continue
                if straight := at not in behind and self._in_line(p, at, first, alone):  # KiCad would leave each pin its own way, with a jog
                    alone = [straight]
                    self.wire(p, first)
                for i in alone:
                    self.delete(i, self.scope)
                if at not in behind and not straight and (to, pin) not in self._pairs:
                    self._pairs.append((pin, to))
        change(part.item.transform)
        if dx or dy:
            d = vec((dx, dy))
            part.item.position += d
            for f in [part.item.reference_field, part.item.value_field, part.item.footprint_field, part.item.datasheet_field, part.item.description_field, *part.item.user_fields]:
                f.text.position += d
        self.update(part.item, self.scope)
        self._pairs = [tuple(part.pin_like(q) if isinstance(q, Pin) and q.part is part else q for q in pair) for pair in self._pairs]
        self._texts.append(part.item)
        self._placed.add(part.item.id.value)
        self.changes.insert(said, (f'{part.ref} moved by {dx:g},{dy:g} to {part.at[0]:g},{part.at[1]:g} for a straight wire, and ' if dx or dy else f'{part.ref} ') + told)
        for at in behind if wires else ():
            self._by_name(part.pin_like(ways[at][0]), ways[at][2], labels)
        return part

    def _selected(self, part):
        """Whether the person has it selected, or a text or pin of it"""
        if self.document.session.headless:
            return False
        own = {part.item.id.value, *(p.id for p in part.pins)}
        texts = [f.proto for f in (part.item.reference_field, part.item.value_field, part.item.footprint_field, *part.item.user_fields)]  # which have no id
        return any(i.proto in texts if isinstance(i, SchematicField) else i.proto.id.value in own for i in self.document.api.get_selection())

    def _best_place(self, part, there, turned, ways, lines, along, stays):
        """((dx, dy), the places of pins whose wire would have to go round the part itself). Where a part that turns goes: it stays, or a pin that has a wire to elsewhere stays, or
        comes to the height of its wire, if the wires get less corners by that and nothing is in the way."""
        every = {b.id.value: b for b in self.scope.get_item_bounds()}
        if part.item.id.value not in every:
            return (0, 0), []
        sides = lambda b: (b.position.x_nm / 1e6, b.position.y_nm / 1e6, (b.position.x_nm + b.size.x_nm) / 1e6, (b.position.y_nm + b.size.y_nm) / 1e6)
        turn = lambda b: box(there(b[:2]), there(b[2:]))
        own, hanging = turn(sides(every[part.item.id.value].body)), {i.id.value for _, alone, _ in along for i in alone}
        going = {part.item.id.value, *hanging, *(i.id.value for _, alone, *_ in ways.values() for i in alone)}
        symbols = {p.item.id.value for p in self._parts.values()}
        solid = [sides(b.body) for k, b in every.items() if k in symbols and k not in going]
        soft = [sides(f.box) for k, b in every.items() if k not in going for f in b.fields] + [sides(b.full) for k, b in every.items() if k not in going and k not in symbols]
        taken = []
        for at, alone, ends in along:
            for i in alone:
                if i.id.value in every:
                    b = sides(every[i.id.value].full)
                    if to := self._shorter(at, alone, ends, turned):
                        (x, y), (wx, wy) = to
                        long, high = max(b[2] - b[0], b[3] - b[1]), min(b[2] - b[0], b[3] - b[1])
                        b = box((x, y), (x + wx * long - abs(wy) * high, y + wy * long - abs(wx) * high)) if i is ends[0] else box(at, (x, y))
                    taken.append(turn(b))
        found = []
        for pivot in (None,) if stays else (None, *ways):
            full = [a - b for a, b in zip(pivot, there(pivot))] if pivot else (0, 0)
            for dx, dy in dict.fromkeys(((full[0], 0), (0, full[1]), tuple(full))):
                if max(abs(dx), abs(dy)) > ASIDE + 1e-3:
                    continue
                put = lambda b: (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy)
                body, corners, behind, left = put(own), 0, [], [i for i in lines if i.id.value not in going]
                for at, (pin, alone, _, to) in ways.items():
                    p, out = tuple(round(a + b, 4) for a, b in zip(there(at), (dx, dy))), turned(*pin.out)
                    if p == at:
                        left += alone
                        continue
                    v = to[0] - p[0], to[1] - p[1]
                    ahead, aside = v[0] * out[0] + v[1] * out[1], abs(v[0] * out[1] + v[1] * out[0])
                    side = 0 if out[1] else 1  # the axis across its way
                    edge = max(p[side] - body[side], body[side + 2] - p[side])
                    corners += (0 if aside < 1e-3 or ahead < 1e-3 else 1) if ahead > -1e-3 else 2 if aside > edge + GRID else 5
                    if ahead <= -1e-3 and aside <= edge + GRID:
                        behind.append(at)
                less = body[0] + 0.2, body[1] + 0.2, body[2] - 0.2, body[3] - 0.2
                if (dx or dy) and (any(meet(body, o) for o in solid) or any(meet(box(mm(i.start), mm(i.end)), less) for i in left)):
                    continue
                crowded = sum(meet(put(b), o) for b in (own, *taken) for o in (*solid, *soft))
                found.append((corners + crowded + bool(dx or dy), math.hypot(dx, dy), (dx, dy), behind))
        return min(found)[2:]

    def _shorter(self, at, alone, ends, turned):
        """(where a label is to be, its way) at a stub that is long for the text along the wire: a quarter turn would make a long upright of it"""
        if len(alone) == 2 and len(ends) == 1 and isinstance(ends[0], (LocalLabel, GlobalLabel)) and not turned(1, 0)[0]:
            wire, end = next(i for i in alone if i is not ends[0]), mm(ends[0].position)
            if {mm(wire.start), mm(wire.end)} == {at, end} and (long := math.dist(at, end)) > 2 * STUB:
                way = tuple(round((b - a) / long) for a, b in zip(at, end))
                return (round(at[0] + way[0] * STUB, 4), round(at[1] + way[1] * STUB, 4)), way

    @staticmethod
    def _in_line(p, at, to, alone):
        """The wire from `at` to `to`, if one from `p` can take its place"""
        axis = 0 if at[1] == to[1] == p[1] else 1 if at[0] == to[0] == p[0] else None
        if axis is not None and (p[axis] - to[axis]) * (at[axis] - to[axis]) > 0:
            return next((i for i in alone if isinstance(i, SchematicLine) and {mm(i.start), mm(i.end)} == {at, to}), None)

    def _by_name(self, pin, to, labels):
        """Joins a pin to what it was joined to by labels in place of a wire, or by a power symbol"""
        net, to = pin.net or '', pin.part.pin_like(to) if isinstance(to, Pin) and to.part is pin.part else to
        if any(p.power and p.value == net for p in self._parts.values()):
            self.power(net, pin, stub=STUB)
            self.changes.append(f'  {pin}: a wire would lead round the part, so a power symbol')
            return
        nets = self.document.nets()
        there = next((i for i in labels if nets.get((sheet_key(pin.sheet), i.id.value)) == net), None)
        name = there.text.value if there else f'{pin.part.ref}_{re.sub("[^A-Za-z0-9+-]", "", pin.name) or pin.number}'
        kind = {GlobalLabel: 'global', HierarchicalLabel: 'hierarchical'}.get(type(there), 'local')
        self.label(name, pin, stub=STUB, kind=kind if kind == 'global' else 'local')
        if not there:
            self.label(name, to, stub=0)
        self.changes.append(f'  {pin}: a wire would lead round the part, so labels {name}')

    def _turned(self, item, there, turned):
        """A wire, label, no-connect or power symbol that turns with a part's pin. A power symbol is drawn upright again where it can be"""
        if isinstance(item, SchematicLine):
            item.start, item.end = vec(there(mm(item.start))), vec(there(mm(item.end)))
        elif isinstance(item, SchematicSymbolInstance):
            power = Part(self.document, self.sheet, item)
            pin = power.pins[0]
            to, (dx, dy) = there(pin.at), turned(*pin.out)
            for angle in ANGLES:  # its pin points back to where it hangs
                item.transform.orientation = ANGLES[angle]
                if power.pins[0].out == (dx, dy):
                    break
            at = power.pins[0].at
            item.position = vec((power.at[0] + to[0] - at[0], power.at[1] + to[1] - at[1]))
            self.update(item, self.scope)
            self._texts.append(item)
            return
        else:
            item.position = vec(there(mm(item.position)))
            if hasattr(item, 'spin_style'):
                item.spin_style = SPIN[turned(*next(k for k, v in SPIN.items() if v == item.spin_style))]
                self._placed.add(item.id.value)
        self.update(item, self.scope)

    def autoplace(self, *refs):
        """Lets KiCad find places for the texts of parts anew, also where they were placed by hand."""
        items = [self._part(r).item for r in refs]
        for r in refs:
            self._on(self._part(r).sheet)
        scope = self.scope
        self.then(scope.autoplace_command(items), items, scope)
        self._placed |= {i.id.value for i in items}
        self.changes.append(f'texts of {" ".join(map(describe, items))} placed anew')

    def remove(self, what, stubs=False):
        """A part by reference, or any item read from `sch.api` (a wire, a label), or a list. A part's wires, labels and power symbols
        stay: those that served nothing else are told or, with `stubs`, removed too."""
        if isinstance(what, (list, tuple)):
            for w in what:
                self.remove(w, stubs)
            return
        if isinstance(what, (str, Part, SchematicSymbolInstance)):
            part = self._part(what)
            self._on(part.sheet)
            if self._moved:
                raise Problem(APART)
            self._left[part.item.id.value] = part.ref, [p.at for p in part.pins], stubs
            what = part.item
        self.delete(what, self.scope)
        self.changes.append(f'- {describe(what)}')

    def _hanging(self, places, free=None):
        """What served only pins that are gone, or that are there, with `free`, True or their Part: [(item, the part's reference, take along)] of `places`, the same
        with the points of the pins. From there along wires that touch something else at one place at most, up to the next pin, branch or label
        that others need."""
        from .circuit import Wiring
        gone = set(self.removed) | ({free.item.id.value} if isinstance(free, Part) else set())
        made = [i for s, i in self.created if s is self.scope]
        items = [i for i in [*self.scope.get_items(), *made] if i.id.value not in gone]
        wires = {i.id.value: (mm(i.start), mm(i.end), i) for i in items if isinstance(i, SchematicLine) and i.type == st.SLT_WIRE}
        labels = {i.id.value: (mm(i.position), i) for i in items if isinstance(i, (LocalLabel, GlobalLabel, HierarchicalLabel, NoConnectMarker))}
        fixed = {mm(p.position) for i in items if isinstance(i, SheetSymbol) for p in i.pins}
        fixed |= {end for i in items if isinstance(i, BusEntry) for end in (mm(i.position), mm(i.position + i.size))}
        for p in self._parts.values():
            if p.sheet.path.proto == self.sheet.path.proto and p.item.id.value not in gone:
                if p.power and len(p.pins) == 1:
                    labels[p.item.id.value] = p.pins[0].at, p.item
                else:
                    fixed |= {q.at for q in p.pins}
        found = []
        if free is True:
            fixed -= {p for _, ps, _ in places for p in ps}
            wiring = Wiring([w[2] for w in wires.values()], fixed | {l[0] for l in labels.values()})

            def names(i):
                if isinstance(i, NoConnectMarker) or isinstance(i, SchematicSymbolInstance) and i.value_field.text.value == 'PWR_FLAG':
                    return set()
                return {(GlobalLabel, i.value_field.text.value) if isinstance(i, SchematicSymbolInstance) else (type(i), i.text.value)}
            for ref, points, stubs in places:
                group = set().union(*(wiring.groups[wiring.of[p]] for p in points if p in wiring.of))
                there = [k for k, l in labels.items() if l[0] in group]
                if not group & fixed and len(set().union(*(names(labels[k][1]) for k in there))) < 2:  # all that its wires reach, though they branch
                    found += [(wires.pop(k)[2], ref, stubs) for k in [k for k, w in wires.items() if w[0] in group]]
                    found += [(labels.pop(k)[1], ref, stubs) for k in there]

        def on(p, wire):
            return p in wire[:2] or inside(p, *wire[:2])

        for ref, points, stubs in sorted(places, key=lambda l: not l[2]):
            todo = list(points)
            while todo:
                p = todo.pop()
                for key, wire in list(wires.items()):
                    if p in wire[:2]:
                        others = [w for k, w in wires.items() if k != key]
                        held = {q for q in fixed | {l[0] for l in labels.values()} if on(q, wire)}
                        held |= {q for w in others for q in w[:2] if on(q, wire)} | {q for q in wire[:2] if any(on(q, w) for w in others)}
                        if len(held) < 2:
                            found.append((wires.pop(key)[2], ref, stubs))
                            todo += held | set(wire[:2])
                if p not in fixed and not any(on(p, w) for w in wires.values()):
                    for key in [k for k, l in labels.items() if l[0] == p]:
                        found.append((labels.pop(key)[1], ref, stubs))
        return found

    def finish(self):
        if self.drawn:
            from . import sheets
            sheets.finish(self)
        told = {}
        for item, ref, stubs in self._hanging(self._left.values()) if self._left else ():
            if stubs:
                self.delete(item, self.scope)
            told.setdefault((ref, stubs), []).append(getattr(getattr(item, 'value_field', None), 'text', item))
        for (ref, stubs), items in told.items():
            what = ', '.join(i.value if hasattr(i, 'value') else f'label {i.text.value}' if hasattr(i, 'text') else describe(i) for i in items)
            self.changes.append(f'  removed with {ref}: {what}' if stubs else f'  left hanging by {ref}: {what} (stubs=True takes them along)')
        self._asked = [*self._pairs]  # `_pairs` is what is left for KiCad
        if self._pairs or self._ways:
            self._lead()
        for i in self.scope.get_items() if self._joined else ():
            if isinstance(i, NoConnectMarker) and mm(i.position) in self._joined and i.id.value not in self.removed:
                self.delete(i, self.scope)
                self.changes.append('- the no-connect at {:g},{:g}'.format(*mm(i.position)))
        if self._texts:  # last: in between, KiCad joins wires in one line, and those to be changed yet would be gone
            self.then(self.scope.autoplace_command(self._texts), self._texts, self.scope)
        if self._pairs:
            self.then(self._connect(), told=self._connected)

    def report(self):
        """Every pin whose net is another than before: what was meant, and what was not."""
        from .circuit import named_pins
        circuit = self.document.circuit()
        after = {p: n or None for pins, n in circuit.items() for p in pins}
        others = lambda c, p: {q for pins in c if p in pins for q in pins if q in self._before and q in after}
        if self._same and circuit.keys() != self._circuit.keys() or any(others(circuit, p) != others(self._circuit, p) for p in self._kept):
            why = '; '.join(self.document.compare(self._circuit))
            raise Problem(f'{self._taken_back()}, as pins would be joined otherwise than before: {why}' + ('. A part that turns needs room: move it first, or `nets=True` if that is meant' if self._kept else ''))
        lost_classes = net_classes_left(self.document.api.get_project(), self._before, after)
        if self.drawn:
            from . import sheets
            sheets.pages(self)
            other = {n: circuit[pins] for pins, n in self._circuit.items() if circuit.get(pins, n) != n}
            self.renamed.update(other)
            if other:
                self.changes.append(f'{len(other)} net{"s have" * (len(other) > 1) or " has"} another name: ' + ', '.join(f'{a} -> {b}' for a, b in sorted(other.items(), key=lambda i: natural(i[0]))[:12]) +
                                    ' ...' * (len(other) > 12))
            if circuit.keys() == self._circuit.keys():
                self.changes.append('the same circuit: every net joins the pins it did')
        self._before = {p: self.renamed.get(n, n) for p, n in self._before.items()}
        told = {}  # what is said of a pin: those pins
        for pin in after:
            if after[pin] != self._before.get(pin) and not (after[pin] or '').startswith('unconnected-'):
                told.setdefault((f'{self._before[pin]} -> ' if pin in self._before else '') + f'{after[pin]}', set()).add(pin)
        lost = {p for p in self._before if p in after and (after[p] or 'unconnected-').startswith('unconnected-')
                and not (self._before[p] or 'unconnected-').startswith('unconnected-')}
        whole = {}  # 'U2.7': the names of that pin in all units that share it
        for part in self.document.parts():
            for name, pin in named_pins(part):
                whole.setdefault(str(pin), set()).add(name)
        some = lambda pins: {w for w, names in whole.items() if names <= pins} | {n for names in whole.values() if not names <= pins for n in names & pins}
        self.changes += [f'{pin}: {what}' for pin, what in sorted(((p, what) for what, pins in told.items() for p in some(pins)), key=lambda i: natural(i[0]))]
        if lost:
            self.changes.append('no longer connected: ' + ', '.join(sorted(some(lost), key=natural)))
        self.changes += lost_classes
        bare = [p for p in self.document.parts() if p.ref.endswith('?') and p.item.id.value in self._placed] if self._placed else ()
        if bare:
            there = {sheet_key(p.sheet): f'{p.sheet.page_number} {p.sheet.name!r}' for p in bare}
            self.changes.append(f'no numbers yet for {len({p.item.id.value for p in bare})} of these parts in {len(there)} uses of this sheet, on page ' +
                                ', '.join([*there.values()][:4]) + ' ...' * (len(there) > 4) + ': `kc annotate`, or as C314 in the third use `kc annotate --by-use`')
        made = {i.id.value for _, i in self.new.values() if isinstance(i, SheetSymbol)}
        if made and (lines := self.document.number_pages(dry=True)):
            self.changes.append(f'! {len(lines)} sheets have no page number, or that of another: `kc annotate --pages` gives each its own')
        if self._placed or self._drawn:
            self.changes += self._lying(self._scope, self._placed)
        if self._placed or self._asked:
            self.changes += self._alone()
        if self._moved:
            stays, _, _ = self._ends(self.document.parts(power=True))
            for p in sorted(open_ends(stays[1], stays[0]) - self._open_ends):
                self.changes.append('! the move has left the end of a wire open at {0:g},{1:g}: look, `e.remove(e.wires(({0:g}, {1:g})))` takes it away'.format(*p))
        for key, labels in self.placed_on.items():
            d = self.drawn[key]
            self.changes += [f'{line} (sheet {d.sheet.name!r})' for line in self._lying(d.scope, labels)]

    def _alone(self):
        """A line for each label of this block that is on no wire or pin, for what a wire of it was led round and is still as open as before, and for wires that KiCad took for
        drawn, by others of the block, though they are not."""
        from .circuit import Joined
        now, seen, told = Joined(self), set(), {}
        for p, ways, words, a, b in self._passed:
            if now.ways(p) <= ways and words == now.words(p):
                seen.add(p)
                told.setdefault(tuple(repr(str(end)) if isinstance(end, Pin) else '({:g}, {:g})'.format(*mm(end.position)) for end in (a, b)), []).append(words)
        lines = [f'! on the way from {a} to {b}, and NOT joined: {", ".join(words)}. If that is meant, through its place (x, y): `e.remove(e.wires({a}, {b})); e.wire({a}, (x, y), {b})`'
                 for (a, b), words in told.items()]
        for a, b in self._asked:
            p, q = (end.at if isinstance(end, Pin) else mm(end.position) for end in (a, b))
            if p in now.things and q in now.things and not now.one(p, q):
                lines.append(f'! {a_name(a)} and {a_name(b)} are NOT joined, though KiCad has taken them for it: the same wire again, in a block of its own')
        for i in self._scope.get_labels():
            if i.id.value in self._placed and (p := mm(i.position)) not in seen and now.ways(p) == 0 and not now.is_pin(p) and not now.on_bus(p):
                lines.append(f'! {now.words(p)} is on no wire or pin')
        return lines

    def _lying(self, scope, placed_ids):
        """A line for each part, label or drawn wire of this block that lies on something, or whose texts do."""
        items = {i.id.value: i for i in scope.get_items()}
        every = scope.get_item_bounds()  # has the markers of a check too
        bounds = {b.id.value: b for b in every if isinstance(items.get(b.id.value), (SchematicSymbolInstance, SheetSymbol))}
        wires = [(mm(i.start), mm(i.end)) for i in items.values() if isinstance(i, SchematicLine) and i.type == st.SLT_WIRE]
        found = {}  # name: {which text of it, '' for itself: {what it lies on: None}}

        def name(key):
            i = items[key]
            if isinstance(i, SchematicSymbolInstance):
                return i.reference + (f' {i.value}' if i.reference.startswith('#') else '')
            return f'label {i.text.value!r}' if isinstance(i, (LocalLabel, GlobalLabel, HierarchicalLabel)) else describe(i)

        def on(who, what, text=''):
            found.setdefault(who, {}).setdefault(text, {})[what] = None

        def body(key, less):
            p, s = bounds[key].body.position, bounds[key].body.size
            return p.x_nm / 1e6 + less, p.y_nm / 1e6 + less, (p.x_nm + s.x_nm) / 1e6 - less, (p.y_nm + s.y_nm) / 1e6 - less

        def pins(key):
            """[(the end of a pin, its way out, the box of its line)]. The line is a point if the body reaches past the end."""
            x0, y0, x1, y1 = body(key, 0)
            for p in bounds[key].pins:
                if not p.hidden:
                    x, y = p.position.x_nm / 1e6, p.position.y_nm / 1e6
                    root = {(-1, 0): (max(x, x0), y), (1, 0): (min(x, x1), y),
                            (0, -1): (x, max(y, y0)), (0, 1): (x, min(y, y1))}[p.direction_x, p.direction_y]
                    yield (round(x, 4), round(y, 4)), (p.direction_x, p.direction_y), box((x, y), root)

        def through(wire, key):
            """Whether a wire runs through a body: not one that leaves a pin inside its box, as that of an LED."""
            a, b = wire
            leaves = any(p == q and (r[0] - p[0]) * d[0] + (r[1] - p[1]) * d[1] > 0 for p, d, _ in pins(key) for q, r in ((a, b), (b, a)))
            return meet(box(a, b), body(key, 0.2)) and not leaves

        def told(wire):
            return 'wire ' + ' - '.join(f'{x:g},{y:g}' for x, y in wire)

        placed = [k for k in items if k in placed_ids]
        width, height = page_size(scope)
        for b in every:
            p, s = b.full.position, b.full.size
            if b.id.value in placed and (min(p.x_nm, p.y_nm) < 0 or p.x_nm + s.x_nm > width * 1e6 or p.y_nm + s.y_nm > height * 1e6):
                on(name(b.id.value), 'the edge of the sheet or beyond')
        for k in placed:
            if k not in bounds:
                continue
            own = {end: line for end, _, line in pins(k)}
            for w in wires:
                if through(w, k):
                    on(name(k), told(w))
                elif any(meet(box(*w), line) for line in own.values()):
                    on(name(k), told(w), 'pins')
            for o in bounds:
                if o == k or o in placed and placed.index(o) < placed.index(k):
                    continue
                if meet(body(k, 0.5), body(o, 0.5)):
                    on(name(k), name(o))
                elif any(meet(body(k, 0.2), line) and end not in own for end, _, line in pins(o)):
                    on(name(k), f'the pins of {name(o)}')
                elif any(meet(body(o, 0.2), line) and end not in {e for e, *_ in pins(o)} for end, line in own.items()):
                    on(name(k), name(o), 'pins')
        for w in self._drawn:
            for k in bounds:
                if k not in placed and through(w, k):
                    on(told(w), name(k))
        for o in scope.get_text_overlaps([items[k] for k in placed]) if placed else ():
            own, other = o.item.value, o.other_item.value
            if own == other:  # some symbols are made so: only what this block did
                if own in self._texted:
                    on(name(own), 'its own symbol or text', o.field.lower())
            elif own in placed:
                text = f' {o.other_field or "text"} {o.other_text!r}' if o.other_text and other in bounds else ''
                on(name(own), name(other) + text, o.field.lower())
            else:
                on(name(other), name(own) + (f' {o.field} {o.text!r}' if o.field else ''), o.other_field.lower())
        return [f'! {who}: ' + '; '.join((f'its {text} on ' if text else 'on ') + ', '.join(whats) for text, whats in sorted(texts.items()))
                for who, texts in found.items()]


def open_ends(lines, points):
    """The ends of wires, and of buses, at none of the points and on no other line"""
    from .circuit import Wiring
    edges = Wiring(lines, points).edges
    return {p for i in lines for p in (mm(i.start), mm(i.end)) if len(edges[p]) < 2 and p not in points}


def a_name(end):
    """Of an end of a wire: a pin, a label or a sheet's pin"""
    return str(end) if isinstance(end, Pin) else end.text.value


def _wires(response):
    """The wires that KiCad made or changed, of the response to a move or to pins to be joined"""
    found = []
    for packed in (*response.updated_items, *response.created_items):
        line = st.SchematicLine()
        if packed.Unpack(line) and line.type == st.SLT_WIRE:
            found.append(SchematicLine(line))
    return found


def page_size(scope):
    """(width, height) of a sheet's page."""
    page = scope.get_page_settings()
    w, h = PAGES[page.page_size] if page.page_size in PAGES else mm(page.user_page_size)
    return (h, w) if page.orientation == PageOrientation.PO_PORTRAIT else (w, h)


def box(a, b):
    return min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])


def meet(a, b):
    return a[0] < b[2] - 1e-6 and b[0] < a[2] - 1e-6 and a[1] < b[3] - 1e-6 and b[1] < a[3] - 1e-6


def inside(p, a, b):
    """p on the wire a-b, not at its ends. Wires run along x or y."""
    return (a[0] == b[0] == p[0] and min(a[1], b[1]) < p[1] < max(a[1], b[1])
            or a[1] == b[1] == p[1] and min(a[0], b[0]) < p[0] < max(a[0], b[0]))
