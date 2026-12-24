"""Pointing at things in the person's editors: select, zoom to, highlight a net. Changes nothing in the design."""
from kipy.board_types import ArcTrack, Track, Via

from .schematic import sheet_key
from .session import Problem


def editors(session):
    """The open documents that somebody sees."""
    if session.headless:
        raise Problem('this KiCad has no window: nobody selects or sees anything in it')
    return session.opened()


def show(session, targets, zoom=True):
    """Selects parts (of a pin `U1.3` its part), highlights nets, and brings all of it into view, in every open editor that has it.
    Returns lines that say where."""
    lines = []
    for document in editors(session):
        on_board = document.name == 'board'
        parts = {}
        for p in document.parts() if on_board else document.parts(power=True):
            parts.setdefault(p.ref, p)
        select, view, sheet, nets = [], [], None, []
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
            nets.append(name)
            if on_board:
                r = document.routing(name)
                view += [i for i in r['items'] if isinstance(i, (Track, ArcTrack, Via))] + [p.item for p in r['pads']]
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
            scope.focus_on_items(view, 5000000 if on_board else 25000000)
        if select:
            scope.clear_selection()
            scope.add_to_selection(select)
        done = ['shown' + (f' on sheet {sheet.name!r}' if sheet else '')] if view else []
        if nets:
            done.append('highlighted: ' + ' '.join(document.api.highlight_nets(nets)))
        if done:
            lines.append(f'{document.name}: ' + ', '.join(done))
    if not lines:
        raise Problem(f'nothing found for {" ".join(targets)}')
    return lines


def highlight(session, nets):
    """Highlights nets (none: ends it) in every open editor that has them. Returns lines that say where."""
    lines = []
    for document in editors(session):
        here = []
        for n in nets:
            try:
                here.append(document.net(n))
            except Problem:
                pass
        shown = document.api.highlight_nets(here)
        if shown:
            lines.append(f'{document.name}: highlighted: ' + ' '.join(shown))
    if nets and not lines:
        raise Problem(f'no net {" ".join(nets)}')
    return lines
