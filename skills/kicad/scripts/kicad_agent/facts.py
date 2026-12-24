"""What parts, nets, selections and rule violations are, in lines a model can use: references, pins and net names, never
ids or single tracks."""
import collections
import re

from kipy.board_types import ArcTrack, FootprintInstance, Pad, Track, Via, Zone
from kipy.proto.board import board_rules_pb2
from kipy.proto.common.types.base_types_pb2 import ElectricalPinType, RuleSeverity
from kipy.proto.schematic import schematic_rules_pb2
from kipy.schematic_types import SchematicPin, SchematicSymbolInstance

from .board import layer_name
from .schematic import mm, natural, sheet_key
from .session import Problem

FEW = 6  # so many parts or nets of a selection are told in full; more are grouped


def names(items, limit=40):
    items = [str(i) for i in items]
    return ' '.join(items[:limit]) + (f' ... ({len(items)})' if len(items) > limit else '')


def groups(refs):
    """`C1 C2 C3 R7` as `3 C: C1 C2 C3; 1 R: R7`."""
    kinds = collections.defaultdict(list)
    for r in sorted(set(refs), key=natural):
        kinds[re.match(r'\D*', r).group()].append(r)
    return '; '.join(f'{len(v)} {k}: {names(v, 12)}' for k, v in kinds.items())


def part_lines(session, ref):
    """A part in the schematic and on the board, with its pins and their nets."""
    lines, pins = [], {}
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
        lines.append(f'part {ref} {u.value} ({u.lib}){dnp}')
        lines += [f'  schematic: sheet {p.sheet.name!r} at {p.at[0]:g},{p.at[1]:g}' +
                  (f', unit {p.unit}' if len(units) > 1 else '') for p in units]
        extra = {k: v for k, v in u.fields().items() if v}
        if extra:
            lines.append('  fields: ' + ', '.join(f'{k}={v}' for k, v in extra.items()))
        session.sch.nets(fresh=True)
        for p in units:
            for q in p.pins:
                pins[q.number] = (q.name, q.net)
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
    lines.append('  pins: ' + '  '.join(f'{n}{"=" + name if name and name != n else ""} {short(net)}'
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
        pins = [str(p) for p in session.sch.net_pins().get(full, [])]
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
              f'({ElectricalPinType.Name(q.electrical_type)[4:].lower()}) at {mm(q.position)[0]:g},{mm(q.position)[1]:g}'
              for q in sorted(s.pins, key=lambda q: natural(q.number))]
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
    """What the person has selected, in either editor: parts and nets first, the rest counted.

    To be KiCad's own request once it exists (docs/api-wishlist.md): it will know highlighted nets too."""
    if session.headless:
        raise Problem('this KiCad has no window, so nobody selects in it')
    lines, told_parts = [], set()
    for document in session.documents():
        items = document.api.get_selection()
        if not items:
            continue
        refs, nets, pins, other = [], collections.defaultdict(collections.Counter), [], collections.Counter()
        ids = collections.defaultdict(set)  # of a sheet used twice KiCad does not tell which one the person is on: the nets of both
        for (_, key), net in document.nets(fresh=True).items() if document.name == 'schematic' else ():
            ids[key].add(net)
        for i in items:
            if isinstance(i, (SchematicSymbolInstance, FootprintInstance)):
                refs.append(i.reference_field.text.value)
            elif isinstance(i, (Pad, SchematicPin)):
                pins.append(i.id.value)
            elif isinstance(i, (Track, ArcTrack, Via, Zone)):
                nets[i.net.name if not isinstance(i, Zone) or i.net else ''][type(i).__name__.replace('Arc', '').lower()] += 1
            elif i.id.value in ids:
                kind = type(i).__name__.replace('Schematic', '').replace('Line', 'wire').lower()
                for net in ids[i.id.value]:
                    nets[net][kind.replace('locallabel', 'label')] += 1
            else:
                text = getattr(getattr(i, 'text', None), 'value', None) or getattr(i, 'value', None)
                other[f'text {text!r}' if isinstance(text, str) and text else type(i).__name__] += 1
        lines.append(f'selected on the {document.name}:')
        if pins:
            every = ([(p, q) for p in document.parts(True) for q in p.pins] if ids else
                     [(p, q) for p in document.parts() for q in p.pads])
            for p, q in every:
                if q.id in pins:
                    lines.append(f'  pin {q}{" " + q.name if ids else ""}: net {short(q.net)}')
        if len(set(refs)) <= FEW:
            for r in dict.fromkeys(refs):
                lines += ['  ' + l for l in part_lines(session, r)] if r not in told_parts else [f'  part {r}: as above']
                told_parts.add(r)  # KiCad passes a selection on to the other editor
        else:
            lines.append(f'  {len(set(refs))} parts: {groups(refs)}')
        for name, kinds in sorted(nets.items(), key=lambda n: natural(n[0] or '')):
            picked = ', '.join(f'{n} {k}{"s" if n > 1 else ""}' for k, n in kinds.items())
            if len(nets) <= FEW and name:
                told = net_lines(session, name) if not name.startswith('unconnected-') else ['no net']
                lines += [f'  {told[0]}', f'    (by {picked} of it)'] + ['  ' + l for l in told[1:]]
            else:
                lines.append(f'  net {name or "none"}: {picked}')
        if other:
            lines.append('  also: ' + ', '.join(f'{n} {k}' if n > 1 else k for k, n in other.items()))
    return lines or ['nothing is selected']


def violations(document, markers, everything=False):
    """Rule check markers as lines: errors in full, warnings counted by kind (in full with `everything`). Returns
    (lines, number of errors)."""
    label, places = {}, {}
    if document.name == 'board':
        kinds = board_rules_pb2.DrcErrorType
        for p in document.parts():
            label[p.item.id.value] = p.ref
            for q in p.pads:
                label[q.id] = f'pad {q} [{short(q.net)}]'
        for i in document.api.get_items():
            if isinstance(i, (Track, ArcTrack)):
                label[i.id.value] = f'track [{i.net.name}] {layer_name(i.layer)}'
            elif isinstance(i, Via):
                label[i.id.value] = f'via [{i.net.name}]'
            elif isinstance(i, Zone):
                label[i.id.value] = f'zone [{i.net.name if i.net else "-"}]'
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
    markers = [m for m in markers if not m.excluded]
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
        told[f'{"error" if m in errors else "warning"} {kind}: {m.description}: {what}'
             f' at {m.position.x_nm / 1e6:.2f},{m.position.y_nm / 1e6:.2f}{sheet}'] += 1
    lines += [k + (f' (x{n})' if n > 1 else '') for k, n in told.items()]
    if not everything:
        counted = collections.Counter(kinds.Name(m.error_type).partition('_')[2].lower() for m in markers if m not in errors)
        lines += [f'{n} x {k} (warning)' for k, n in counted.most_common()]
    return lines, len(errors)

