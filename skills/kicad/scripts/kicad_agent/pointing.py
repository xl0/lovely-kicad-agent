"""Pointing at things in the person's editors: select, zoom to, highlight a net. Changes nothing in the design."""
from google.protobuf.empty_pb2 import Empty
from kipy.board_types import ArcTrack, Track, Via
from kipy.proto.common.commands import editor_commands_pb2
from kipy.proto.internal import cross_probe_commands_pb2

from .schematic import sheet_key
from .session import Problem


def show(session, targets, zoom=True):
    """Selects parts (of a pin `U1.3` its part) and the copper of nets, highlights nets, and brings all of it into view, in every editor that has it.
    Returns lines that say where."""
    if session.headless:
        raise Problem('this KiCad has no window: there is nobody to show it to')
    lines, nets = [], []
    for document in session.documents():
        on_board = document.name == 'board'
        parts = {}
        for p in document.parts() if on_board else document.parts(power=True):
            parts.setdefault(p.ref, p)
        select, view, sheet = [], [], None
        for t in targets:
            ref, _, number = t.partition('.')
            if ref in parts:
                p = parts[ref]
                select.append(p.item)
                view.append(p.item)
                sheet = sheet or getattr(p, 'sheet', None)
                continue
            try:
                name = document.net(t)
            except Problem:
                continue
            if name not in nets:
                nets.append(name)
            if on_board:
                r = document.routing(name)
                copper = [i for i in r['items'] if isinstance(i, (Track, ArcTrack, Via))] or [p.item for p in r['pads']]
                select += copper  # the highlight reaches the schematic only
                view += copper + [p.item for p in r['pads']]
            else:
                nets_now = document.nets(fresh=True)
                for s in [sheet] if sheet else [s[3] for s in document.sheets()]:
                    here = [i for i in document.api.for_sheet(s).get_lines() + document.api.for_sheet(s).get_labels()
                            if nets_now.get((sheet_key(s), i.id.value)) == name]
                    if here:
                        view, sheet = view + here, s
                        break
        scope = document.api.for_sheet(sheet) if sheet else document.api
        if select and sheet:  # one view: what is on another sheet cannot be selected with it
            select = [i for i in select if i.path.proto == sheet.path.proto]
            view = [i for i in view if not hasattr(i, 'path') or i.path.proto == sheet.path.proto]
        if view and zoom:
            focus = editor_commands_pb2.FocusOnItems()
            focus.document.CopyFrom(scope.document)
            focus.items.extend(i.id for i in view)
            focus.margin.value_nm = 5000000 if on_board else 25000000
            document.api.client.send(focus, Empty)
        if select:
            scope.clear_selection()
            scope.add_to_selection(select)
        if view:
            lines.append(f'shown on the {document.name}' + (f', sheet {sheet.name!r}' if sheet else ''))
    if nets:
        highlight(session, nets)
        lines.append('highlighted in the schematic: ' + ' '.join(nets))
    if not lines:
        raise Problem(f'nothing found for {" ".join(targets)}')
    return lines


def highlight(session, nets):
    """Highlights nets (none: ends it). KiCad's request names no document: with both editors open the schematic's takes it,
    and the board's shows nothing (docs/api-wishlist.md)."""
    command = cross_probe_commands_pb2.HighlightNets()
    command.net_name.extend(nets)
    session.client._client.send(command, cross_probe_commands_pb2.HighlightNetsResponse)
