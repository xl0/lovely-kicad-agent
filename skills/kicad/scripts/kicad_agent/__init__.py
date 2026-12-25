"""A person's open KiCad, for an agent. `kc` is its command line; in Python:

    from kicad_agent import connect
    s = connect('path/to/project')      # or start(...)
    with s.sch.edit('Add C9') as e: ...
    with s.pcb.edit('Place C9') as e: ...

session: finding KiCad, edits as undo steps, the file rules. schematic, board: reading and editing. facts: what things are, in
words. look: pictures. route: plans for tracks, on a copy; boardio: a board as
text for the router. pointing: select, zoom, highlight. export: files."""
from .facts import describe, selection
from .look import look
from .pointing import highlight, show
from .session import Problem, connect, start

__all__ = ['connect', 'start', 'Problem', 'describe', 'selection', 'look', 'show', 'highlight']
