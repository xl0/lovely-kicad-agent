"""What is set up for a board rather than drawn on it: net classes, the limits of the rule check, the stackup (`Setup`, a part of `Board`),
and own footprints (`session.footprint`, its pads made by `pad`). Lengths in mm. None of this is an undo step."""
import re

from kipy.board_types import BoardLayer, Footprint, Pad
from kipy.common_types import LibraryTableEntry
from kipy.geometry import Vector2
from kipy.project_types import NetClass, NetClassAssignments, NetClassPatternAssignment
from kipy.proto.board.board_types_pb2 import PadStackShape, PadType
from kipy.proto.common.types.library_types_pb2 import LibraryTableScope, LibraryType

from .schematic import matches, mm, vec
from .session import Problem

# a net class's values: ours, kicad-python's
CLASS = {'track': 'track_width', 'clearance': 'clearance', 'via': 'via_diameter', 'drill': 'via_drill'}
LIMITS = {'track': 'min_track_width', 'clearance': 'min_clearance', 'via': 'min_via_size', 'drill': 'min_through_drill', 'ring': 'min_via_annular_width'}
PATTERNS = "A pattern is for the whole name with its sheet: either with * and ?, all else as it stands ('/D*_P'), or a regular expression ('/D[1-8]_.*', no braces), or a bus ('/D[1..8]')"
COPPER, DIELECTRIC = 1, 2  # BoardStackupLayerType


def nm(length):
    return round(length * 1e6)


class Setup:
    def net_classes(self):
        """{name: {'track', 'clearance', 'via', 'drill', 'pair': (width, gap), 'priority', 'nets': [patterns]}}; None: the Default class's."""
        project = self.api.get_project()
        patterns = project.get_net_class_assignments().pattern_assignments
        value = lambda v: None if v is None else v / 1e6
        pair = lambda c: None if c.diff_pair_track_width is None else (value(c.diff_pair_track_width), value(c.diff_pair_gap))
        return {c.name: {**{k: value(getattr(c, a)) for k, a in CLASS.items()}, 'pair': pair(c), 'priority': c.priority,
                         'nets': [r.pattern for r in patterns if r.netclass == c.name]} for c in project.get_net_classes()}

    def net_class(self, name, track=None, clearance=None, via=None, drill=None, pair=None, priority=None, nets=()):
        """Changes a net class, or makes it, and gives it the nets of the patterns in `nets`. Name '': takes these patterns away. Returns
        the class as `net_classes` has it. A pattern that holds for no net of the board is set, too, and told."""
        project = self.api.get_project()
        nets = [nets] if isinstance(nets, str) else list(nets)
        if name:
            every = {c.name: c for c in project.get_net_classes()}
            if not (c := every.get(name)):
                c = NetClass(None)
                c.proto.name, c.priority = name, len(every) - 1  # behind those there are; the lower number wins
            for attribute, length in zip(CLASS.values(), (track, clearance, via, drill)):
                if length is not None:
                    setattr(c, attribute, nm(length))
            if pair:
                c.diff_pair_track_width, c.diff_pair_gap = map(nm, pair)
            if priority is not None:
                c.priority = priority
            project.set_net_classes([c])
        if nets:
            names, missed = [n.name for n in self.api.get_nets() if n.name], []
            has = lambda: [r.pattern for r in project.get_net_class_assignments().pattern_assignments if r.netclass == name]
            for pattern in nets:
                rule, had = NetClassPatternAssignment(), has()
                rule.pattern, rule.netclass = pattern, name
                project.set_net_class_assignments(NetClassAssignments(pattern_assignments=[rule]))
                made = [p for p in has() if p not in had] or [pattern]  # of a bus, one for each member
                if name and not any(matches(p, n) for p in made for n in names):
                    missed.append(f'{pattern!r}' + (f' (a bus to KiCad: {" ".join(map(repr, made[:4]))})' if made != [pattern] else meant(pattern, names)))
            if missed:
                print(f'{self.name}: ! net class {name}: no net on the board for {", ".join(missed)}. {PATTERNS}')
        return self.net_classes().get(name)

    def limits(self, track=None, clearance=None, via=None, drill=None, ring=None):
        """The least that the rule check lets through (the board's constraints). Sets those given; returns all."""
        rules = self.api.get_design_rules().rules
        given = {k: v for k, v in (('track', track), ('clearance', clearance), ('via', via), ('drill', drill), ('ring', ring)) if v is not None}
        for key, length in given.items():
            getattr(rules.proto.constraints, LIMITS[key]).value_nm = nm(length)
        if given:
            self.api.set_design_rules(rules)
            rules = self.api.get_design_rules().rules
        return {k: getattr(rules.proto.constraints, a).value_nm / 1e6 for k, a in LIMITS.items()}

    def stackup(self, dielectrics=None, er=None):
        """The stackup, top to bottom, a line each. `dielectrics`: their thicknesses; one more copper layer than these is enabled, so
        [0.21, 1.02, 0.21] makes a board of four. `er`: the permittivity of all, or of each."""
        if dielectrics:
            count = len(dielectrics) + 1
            if count != self.api.get_copper_layer_count():
                if count % 2:
                    raise Problem(f'{len(dielectrics)} dielectrics make {count} copper layers: a board has an even number')
                self.api.set_enabled_layers(count, [l for l in self.api.get_enabled_layers() if not BoardLayer.Name(l).endswith('_Cu')])
            stackup = self.api.get_stackup()
            each = er if isinstance(er, (list, tuple)) else [er] * len(dielectrics)
            for layer, thickness, e in zip((l for l in stackup.layers if l.type == DIELECTRIC), dielectrics, each, strict=True):
                layer.thickness = layer.dielectric.layers[0].thickness = nm(thickness)  # KiCad keeps it in two places
                if e:
                    layer.dielectric.layers[0].epsilon_r = e
            self.api.update_stackup(stackup)
        elif er:
            raise Problem('er goes with the thicknesses: stackup([...], er=)')
        lines = []
        for l in self.api.get_stackup().layers:
            if l.type == COPPER:
                lines.append(f'{self.api.get_layer_name(l.layer)} {l.thickness / 1e6:g}')
            elif l.type == DIELECTRIC:
                material = f' {l.material_name}' if l.material_name else ''
                lines.append(f'  dielectric {l.thickness / 1e6:g}{material} er {l.dielectric.layers[0].epsilon_r:g}')
        return lines


def meant(pattern, names):
    """What may be meant by a pattern that holds for none of the nets: * and ? put into a regular expression, or a name without its sheet"""
    regex = re.sub(r'(?<!\.)[*?]', lambda m: '.*' if m[0] == '*' else '.', pattern)
    for p in regex, '*/' + pattern, '.*/' + regex:
        if held := sum(bool(matches(p, n)) for n in names):
            return f' ({p!r} holds for {held})'
    return ''


def pad(number, x, y, size, drill=None, shape=None):
    """A pad for `session.footprint`: `size` a diameter or (w, h). Surface mount on the front, or through the board with `drill`; no
    number and a drill as large as the pad: a bare hole. `shape`: 'circle', 'rect', 'oval'; else circle or rect by the size."""
    w, h = size if isinstance(size, (tuple, list)) else (size, size)
    bare = drill and not str(number) and drill >= w
    p = Pad()
    p.number, p.position = str(number), vec((x, y))
    p.pad_type = PadType.PT_NPTH if bare else PadType.PT_PTH if drill else PadType.PT_SMD
    F, B = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu
    p.padstack.layers = [F, B] if bare else [F, B, BoardLayer.BL_F_Mask, BoardLayer.BL_B_Mask] if drill else [F, BoardLayer.BL_F_Paste, BoardLayer.BL_F_Mask]
    kinds = {'circle': PadStackShape.PSS_CIRCLE, 'rect': PadStackShape.PSS_RECTANGLE, 'oval': PadStackShape.PSS_OVAL}
    for layer in p.padstack.copper_layers:
        layer.shape, layer.size = kinds[shape or ('circle' if w == h else 'rect')], vec((w, h))
    if drill:
        p.padstack.drill.diameter = vec((drill, drill))
    return p


def make_footprint(session, name, items=(), like=None, drill=None, size=None, overwrite=False):
    """See `Session.footprint`. Returns (the footprint as saved, lines that tell what was done)."""
    nickname, colon, entry = name.partition(':')
    if not colon or not entry:
        raise Problem(f'{name!r}: an own footprint is named LIBRARY:NAME')
    client, told = session.client, []
    table = LibraryType.LT_FOOTPRINT, LibraryTableScope.LTS_PROJECT
    if nickname not in {r.nickname for r in client.get_library_table(*table).rows}:
        row = LibraryTableEntry()
        row.nickname, row.uri, row.type = nickname, f'${{KIPRJMOD}}/{nickname}.pretty', LibraryType.LT_FOOTPRINT
        client.add_library_table_entry(row, LibraryTableScope.LTS_PROJECT)
        client.create_library(*table, nickname)
        told.append(f'made the library {nickname} (${{KIPRJMOD}}/{nickname}.pretty) in the project\'s table')
        if not session.headless:
            told.append("in the person's KiCad their rule check may now say `library not enabled` of other footprints: a fault of KiCad's; tell them")
    footprint = client.get_library_footprint(like, session.pcb.api.document) if like else Footprint()
    footprint.proto.id.library_nickname, footprint.proto.id.entry_name = nickname, entry
    if drill or size:
        pads = [i for i in footprint.items if isinstance(i, Pad)]
        holed = [p for p in pads if mm(p.padstack.drill.diameter)[0]] or pads
        for p in holed:
            if drill:
                p.padstack.drill.diameter = vec((drill, drill))
            if size:
                for layer in p.padstack.copper_layers:
                    layer.size = vec(size if isinstance(size, (tuple, list)) else (size, size))
    for item in items:
        footprint.add_item(item)
    places = [(p.number, p.position.x, p.position.y) for p in footprint.items if isinstance(p, Pad)]
    if len(places) != len(set(places)):
        raise Problem(f'{name}: two pads of one number at one place, which neither KiCad nor `sync` would say. Nothing was saved')
    client.save_library_footprint(footprint, overwrite=overwrite)
    told.append(f'saved {name}: {len(places)} pads')
    return footprint, told
