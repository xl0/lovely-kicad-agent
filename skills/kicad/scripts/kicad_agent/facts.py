"""What parts, nets, selections and rule violations are, in lines a model can use: references, pins and net names, never
ids or single tracks."""
import collections
import math
import tempfile

from kipy.board_types import ArcTrack, FootprintInstance, Track, Via, Zone
from kipy.proto.board import board_rules_pb2
from kipy.proto.common.types.base_types_pb2 import ElectricalPinType, RuleSeverity
from kipy.proto.schematic import schematic_rules_pb2
from kipy.schematic_types import SchematicPin

from .board import layer_name
from .boardio import flat
from .pointing import editors
from .room import inside, sides
from .schematic import mm, natural, pads_of, sheet_key
from .session import Problem, describe as describe_item

NETS, GROUPS = 10, 6  # of the unconnected ones, so many are told, and of each so many of what is cut off


def names(items, limit=40):
    items = [str(i) for i in items]
    return ' '.join(items[:limit]) + (f' ... ({len(items)})' if len(items) > limit else '')


def in_file(what, lines):
    """The path of a new file with these lines, for this user only"""
    with tempfile.NamedTemporaryFile('w', prefix=f'kc-{what}-', suffix='.txt', delete=False) as f:
        f.write('\n'.join(lines) + '\n')
    return f.name


def part_lines(session, ref):
    """A part in the schematic and on the board, with its pins and their nets."""
    lines, pins, unseen = [], {}, set()
    try:
        units = [p for p in session.sch.parts(power=ref.startswith('#')) if p.ref == ref]
    except Problem:  # a board without a schematic
        units = []
    board = next((p for p in session.pcb.parts() if p.ref == ref), None) if has_board(session) else None
    if not units and not board:
        raise Problem(f'no part {ref}')
    if units:
        u = units[0]
        dnp = ', do not populate' if u.item.attributes.do_not_populate else ''
        bom = ', not in BOM' if u.item.attributes.exclude_from_bill_of_materials else ''
        lines.append(f'part {ref} {u.value} ({u.lib}){dnp}{bom}')
        lines += [f'  schematic: sheet {p.sheet.name!r} at {p.at[0]:g},{p.at[1]:g}' +
                  (f', unit {p.unit}' if len(units) > 1 else '') for p in units]
        extra = {k: v for k, v in u.fields().items() if v}
        if extra:
            lines.append('  fields: ' + ', '.join(f'{k}={v}' for k, v in extra.items()))
        lines += [f'  in design variant {v}' for v in u.variants()]
        on_sheets = session.sch.on_sheets()
        lines += dict.fromkeys(f'  all of sheet {p.sheet.name!r}: {w}' for p in units for w in on_sheets[sheet_key(p.sheet)])
        session.sch.nets(fresh=True)
        for p in units:
            for q in p.pins:
                for n in pads_of(q.number):
                    pins[n] = (q.name, q.net)
                    if q.hidden:
                        unseen.add(n)
    else:
        lines.append(f'part {ref} {board.value} (not in the schematic)')
    if board:
        lines.append(f'  board: {board.lib} at {board.at[0]:g},{board.at[1]:g} {board.angle:g}° {board.side}')
        for p in board.pads:
            name, net = pins.get(p.number, ('', p.net))
            if (net or '') != p.net and not (net or '').startswith('unconnected-'):
                lines.append(f'  pad {p.number}: board has {p.net or "no net"}, schematic {net}: `kc sync` is due')
            pins.setdefault(p.number, (name, p.net))
    elif units and has_board(session):
        lines.append(f'  board: not there yet ({units[0].footprint or "no footprint set"})')
    lines.append('  pins: ' + '  '.join(f'{n}{"=" + name if name and name != n else ""}{" (hidden)" if n in unseen else ""} {short(net)}'
                                        for n, (name, net) in sorted(pins.items(), key=lambda i: natural(i[0])) if n))
    return lines


def short(net):
    return '-' if not net or net.startswith('unconnected-') else net


def has_board(session):
    return any(d.name == 'board' for d in session.documents())


def net_lines(session, name):
    """A net: its pins, class and, on the board, how far it is routed."""
    lines, pins, full = [], [], None
    try:
        full = session.sch.net(name)
        pins = [f'{p.part.ref}.{n}' for p in session.sch.net_pins().get(full, []) for n in pads_of(p.number)]
    except Problem:
        pass
    if not has_board(session):
        if not full:
            raise Problem(f'no net {name}')
        return [f'net {full}: {names(sorted(pins, key=natural))}']
    if not full or full in {n.name for n in session.pcb.api.get_nets()}:
        full = session.pcb.net(name)
    else:
        return [f'net {full}: {names(sorted(pins, key=natural))}', '  not on the board yet: `kc sync`']
    r = session.pcb.routing(full)
    pads = sorted({str(p) for p in r['pads']}, key=natural)
    c = net_class(session, full)
    lines.append(f'net {full} (class {c}): {names(pads)}')
    missing = sorted(set(pins) - set(pads), key=natural)
    if missing:
        lines.append(f'  in the schematic also: {names(missing)}: `kc sync` is due')
    joined = [sorted(set(g), key=natural) for g in r['groups']]
    if len(pads) < 2:
        lines.append('  a single pad')
    elif len(joined) == 1:
        lines.append('  routed: all joined')
    else:
        lines.append(f'  not routed: {len(joined) - 1} connections missing between ' + ' | '.join(names(g, 12) for g in joined[:12]))
    lines.append('  ' + '; '.join(filter(None, [
        f'{r["length"]:.1f} mm of track, ' + '/'.join(f'{w:g}' for w in r['widths']) + ' wide, on ' +
        ' '.join(map(layer_name, r['layers'])) if r['widths'] else 'no track',
        f'{r["vias"]} vias' if r['vias'] else '', f'zones on {" ".join(map(layer_name, r["zones"]))}' if r['zones'] else ''])))
    return lines


def net_class(session, name):
    from kipy.board_types import Net
    net = Net()
    net.name = name
    c = session.pcb.api.get_netclass_for_nets(net)[name]
    real = [n for n in c.proto.constituents if n != 'Default']
    return '+'.join(real) or 'Default'


def symbol_lines(session, name):
    """A library symbol: what to know before it is placed. Its pins are in mm from its origin, unturned."""
    s = session.library_item(name)
    p = s.proto
    lines = [f'symbol {name}: {s.description_field.text.value or "no description"}']
    lines.append('  ' + '; '.join(filter(None, [f'reference {s.reference_field.text.value}', f'value {s.value_field.text.value}',
                                                f'footprint {s.footprint_field.text.value}' if s.footprint_field.text.value else 'no footprint set',
                                                f'footprints like {" ".join(p.footprint_filters)}' if p.footprint_filters else '',
                                                f'{p.unit_count} units' if p.unit_count > 1 else ''])))
    lines += [f'  pin {q.number}{"=" + q.name if q.name not in ("", "~", q.number) else ""} '
              f'({ElectricalPinType.Name(q.electrical_type)[4:].lower()}{"" if q.visible else ", hidden"}) at {mm(q.position)[0]:g},{mm(q.position)[1]:g}' +
              (f', unit {unit or "any"}' if p.unit_count > 1 else '')
              for unit, q in sorted(((c.unit, c.item) for c in s.items if isinstance(c.item, SchematicPin)), key=lambda i: natural(i[1].number))]
    return lines


def describe(session, target):
    """The lines for a part (`U1`), a pin (`U1.3`), a net (`/SCL`, `SCL`) or a library symbol (`Device:LED`)."""
    if ':' in target:
        return symbol_lines(session, target)
    if '.' in target and not target.startswith('/'):
        ref = target.partition('.')[0]
        try:
            pin = session.sch.pin(target)
        except Problem as problem:
            if any(p.ref == ref for p in session.sch.parts(power=True)):
                raise problem
        else:
            session.sch.nets(fresh=True)
            line = f'pin {pin} {pin.name} ({pin.type}) at {pin.at[0]:g},{pin.at[1]:g} on sheet {pin.sheet.name!r}'
            return [line] + (net_lines(session, pin.net) if short(pin.net) != '-' else ['  not connected'])
    try:
        return part_lines(session, target)
    except Problem:
        pass
    try:
        return net_lines(session, target)
    except Problem as problem:
        raise Problem(f'no part {target}, and {problem}') from None


def selection(session):
    """What the person has selected and highlighted and what they see, in KiCad's words, of each open editor."""
    lines = []
    for document in editors(session):
        told = document.api.describe_selection().splitlines() or ['nothing is selected']
        lines += [f'{document.name}{document.showing()}:'] + ['  ' + l for l in told + document.api.get_view().text.splitlines()]
    return lines


def overlaps(schematic, sheet, only=None):
    """Texts of a sheet that sit on another or that a line runs through. KiCad's checks do not look at this. `only`: where one of these items has a part in it."""
    scope = schematic.api.for_sheet(schematic.sheet(sheet))
    found = [o for o in scope.get_text_overlaps() if only is None or {o.item.value, o.other_item.value} & only]
    ids = {i.value: i for o in found for i in (o.item, o.other_item)}
    name = {i.id.value: describe_item(i) for i in scope.get_items_by_id(list(ids.values()))} if ids else {}
    return [f'{o.box.position.x_nm / 1e6:.1f},{o.box.position.y_nm / 1e6:.1f} {" ".join(filter(None, (name[o.item.value], o.field, repr(o.text))))} ' +
            (f'is on {" ".join(filter(None, (name[o.other_item.value], o.other_field, repr(o.other_text))))}' if o.other_text else
             f'has a line of {name[o.other_item.value]} through it') for o in found]


def cut_off(pcb, markers):
    """For each net that the markers call unconnected: what is not joined to the rest of it, in lines. A marker names two items
    that lack a line, not which of them is alone, and of a zone only that it is one. Nothing of a net whose pads are all
    unrouted: there the markers say all. A piece of zone with nothing on it is none of these: KiCad warns of it as isolated copper."""
    unconnected = [m for m in markers if board_rules_pb2.DrcErrorType.Name(m.error_type).endswith('_UNCONNECTED_ITEMS')]
    if not unconnected:
        return []
    api, named = pcb.api, {q.id: str(q) for p in pcb.parts() for q in p.pads}
    pads, tracks, zones = api.get_pads(), [*api.get_tracks(), *api.get_vias()], [z for z in api.get_zones() if not z.is_rule_area()]
    net_of = {i.id.value: i.net.name for i in (*pads, *tracks, *zones) if i.net}
    wanted = {net_of.get(i.value) for m in unconnected for i in m.items} - {None, ''}
    copper = set(api.get_enabled_layers())
    found = {}
    for net in sorted(wanted, key=natural):
        left = {i.id.value: i for i in (*pads, *tracks) if net_of.get(i.id.value) == net}
        groups = []  # (pads, tracks and vias, ids of the zones) of what copper joins
        while left:
            first = next(iter(left.values()))
            joined = {i.id.value for i in api.get_connected_items(first)} | {first.id.value}
            mine = [left.pop(i) for i in list(left) if i in joined]
            groups.append(([i for i in mine if i.id.value in named], [i for i in mine if i.id.value not in named], joined))
        # The area of the filled pieces that each group lies on: KiCad says which zone a group is joined to, not which piece of it
        area, filled = [0] * len(groups), [(z, layer, q) for z in zones if net_of.get(z.id.value) == net
                                            for layer, polygons in z.filled_polygons.items() for q in polygons]
        shapes = {}  # by layer: {pad's id: its outline}
        for layer in {layer for _, layer, _ in filled}:
            on = [p for some, _, _ in groups for p in some if layer in p.padstack.layers]
            shapes[layer] = {p.id.value: flat(s.proto.outline) for p, s in zip(on, api.get_pad_shapes_as_polygons(on, layer) if on else []) if s}
        for z, layer, q in filled:
            outline, holes = flat(q.proto.outline), [flat(h) for h in q.proto.holes]
            edges = [s for line in (outline, *holes) for s in sides(line)]
            size = lambda line: abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in sides(line))) / 2
            for n, (some, lines, joined) in enumerate(groups):
                # On it: a via or track end in the piece, a pad's middle in it, or a corner of it (a thermal spoke's) in the pad
                if z.id.value in joined and (
                        any(inside(edges, mm(p)) for i in lines for p in ([i.position] if isinstance(i, Via) else [i.start, i.end])
                            if (layer in i.padstack.layers if isinstance(i, Via) else i.layer == layer)) or
                        any(inside(edges, mm(p.position)) or any(inside(sides(shape), c) for c in outline)
                            for p in some if (shape := shapes[layer].get(p.id.value)))):
                    area[n] += size(outline) - sum(map(size, holes))
        most = sorted((len(g[0]) for g in groups), reverse=True)
        rest = next((n for n, g in enumerate(groups) if len(g[0]) == most[0] and most[0] > (most[1] if len(most) > 1 else 0)), None)
        if all(len(some) == 1 and not lines for some, lines, _ in groups):
            continue
        told = []  # (order, words)
        for n, (some, lines, _) in enumerate(groups):
            if n == rest:
                continue
            vias = sum(isinstance(i, Via) for i in lines)
            what = [f'{k} {word}{"s" if k > 1 else ""}' for k, word in ((len(lines) - vias, 'track'), (vias, 'via')) if k]
            if some:
                who = names(sorted((named[p.id.value] for p in some), key=natural), 8)
                alone = ('is joined to nothing' if not what else f'is joined to no other pad, only to {" and ".join(what)}') if len(some) == 1 else \
                        'are joined only to each other'
                told.append(((0, len(some), natural(who)), f'{who} [{net}] {alone}'))
                continue
            at = mm(lines[0].position if isinstance(lines[0], Via) else lines[0].start)
            if area[n]:
                told.append(((1, area[n]), f'[{net}] a piece of zone without a pad, {area[n]:.3g} mm2, with {" and ".join(what)}, at {at[0]:.2f},{at[1]:.2f}'))
            else:
                told.append(((2, len(lines)), f'[{net}] {" and ".join(what)} joined to no pad at {at[0]:.2f},{at[1]:.2f}'))
        if told:
            found[net] = [words for _, words in sorted(told)]
    lines = []
    order = sorted(found, key=lambda net: len(found[net]))  # a net that is nearly whole is the one that something was forgotten in
    for net, told in [(net, found[net]) for net in order[:NETS]]:
        lines += [f'  {words}' for words in told[:GROUPS]] + [f'  [{net}] and {len(told) - GROUPS} more cut off'] * (len(told) > GROUPS)
    if len(found) > NETS:
        lines.append(f'  and {len(found) - NETS} more nets: {names(order[NETS:], 20)}: `kc describe NET`')
    return ['cut off from the rest of their net:', *lines] if lines else []


def violations(document, markers, everything=False):
    """Rule check markers as lines: errors in full, warnings counted by kind (in full with `everything`). Returns
    (lines, number of errors)."""
    label, places, points, zones, accepted = {}, {}, {}, set(), {}  # points: an item's id: where it can be joined (its pad, ends, via, corners of a zone), for `unconnected_items`
    if document.name == 'board':
        kinds = board_rules_pb2.DrcErrorType
        about = lambda m: (m.error_type, frozenset(i.value for i in m.items))
        accepted = {about(x.marker): x for x in document.api.get_design_rules().rules.proto.exclusions if x.marker.items}
        for p in document.parts():
            label[p.item.id.value] = p.ref
            for q in p.pads:
                label[q.id] = f'pad {q} [{short(q.net)}]'
                points[q.id] = [q.at]
            for x in (*p.item.definition.items, p.item.reference_field.text, p.item.value_field.text):
                if isinstance(i := getattr(getattr(x, 'id', None), 'value', None), str):  # that of a field may be a number
                    label.setdefault(i, f'{"text" if isinstance(getattr(x, "value", None), str) else "drawing"} of {p.ref}')
        for i in document.api.get_items():
            if isinstance(i, (Track, ArcTrack)):
                label[i.id.value] = f'track [{i.net.name}] {layer_name(i.layer)}'
                points[i.id.value] = [mm(i.start), mm(i.end)]
            elif isinstance(i, Via):
                label[i.id.value] = f'via [{i.net.name}]'
                points[i.id.value] = [mm(i.position)]
            elif isinstance(i, Zone):
                label[i.id.value] = f'zone [{i.net.name if i.net else "-"}]'
                points[i.id.value] = [mm(n.point) for n in i.outline.outline.nodes if n.has_point]
                zones.add(i.id.value)
            elif not isinstance(i, FootprintInstance):
                label.setdefault(i.id.value, type(i).__name__)
    else:
        kinds = schematic_rules_pb2.ErcErrorType
        nets = document.nets(fresh=True)
        label = {k: f'wire [{short(v)}]' for k, v in nets.items()}  # by sheet and id
        for p in document.parts(power=True):
            label[sheet_key(p.sheet), p.item.id.value] = p.ref
            for q in p.pins:
                label[sheet_key(p.sheet), q.id] = f'pin {q} {q.name}'.rstrip()
        places = {s.path.proto.path[-1].value: s.name for _, _, _, s in document.sheets()}
    errors = [m for m in markers if m.severity == RuleSeverity.RS_ERROR]
    lines = []
    told = collections.Counter()
    for m in markers if everything else errors:
        kind = kinds.Name(m.error_type).partition('_')[2].lower()
        sheet, on = '', None
        if places and m.HasField('main_item_sheet_path'):
            on = tuple(i.value for i in m.main_item_sheet_path.path)
            sheet = f' on {places.get(m.main_item_sheet_path.path[-1].value, "?")!r}'
        what = ', '.join(dict.fromkeys(label.get((on, i.value) if places else i.value, 'item') for i in m.items))
        here = m.position.x_nm / 1e6, m.position.y_nm / 1e6
        to = ''
        if kind == 'unconnected_items' and len(m.items) == 2 and all(i.value in points for i in m.items):
            # The marker has one place, where the missing line starts; its other end is the nearest point of the item that is not there
            ids = [i.value for i in m.items]
            near = {i: min((math.dist(here, p), p) for p in points[i]) for i in ids}
            far = max(ids, key=lambda i: near[i][0])
            to = f' to {"about " if far in zones else ""}{near[far][1][0]:.2f},{near[far][1][1]:.2f}'
        if accepted and not m.excluded and (x := accepted.get(about(m))):  # KiCad knows them by their place, which moves with the items, or with another KiCad
            to += f' (the person accepted this at {x.marker.position.x_nm / 1e6:.2f},{x.marker.position.y_nm / 1e6:.2f}{x.comment and f", {x.comment!r}"}; here KiCad takes it for a new one)'
        told[f'{"" if m.excluded else "error " if m in errors else "warning "}{kind}: {m.description}: {what}'
             f' at {here[0]:.2f},{here[1]:.2f}{to}{sheet}'] += 1
    lines += [k + (f' (x{n})' if n > 1 else '') for k, n in told.items()]
    if not everything:
        counted = collections.Counter(kinds.Name(m.error_type).partition('_')[2].lower() for m in markers if m not in errors)
        lines += [f'{n} x {k} (warning)' for k, n in counted.most_common()]
    return lines, len(errors)

