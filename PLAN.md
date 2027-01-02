# Plan

A person and a coding agent work in the same open KiCad: the agent edits live, points at things and sees what the person has
selected. Usable from any board's repository and any agent harness. Two deliverables: **our KiCad** (upstream's development branch
and our changes) and **skills**. It is good enough to use; from here on only what use of it shows.

**New code only if**
- (a) a document can be lost or damaged,
- (b) fabrication data can be wrong without a word, or
- (c) it happened in real use: say where.

Everything else gets one line in the list below. First look whether something can go instead.

## Decided (user)

- A missing or bad API is fixed in KiCad, not worked around in scripts. No plan to submit upstream. No bridge process, no MCP server of ours.
- The open document is the one source of truth: edits through the API, each one undo step; no files of an open project are written.
- KiCad itself serves `/ide`; without it everything still works. KiCad is built in a container.
- Tests run on a virtual display. No windows on the user's desktop but those they ask for.
- Each skill is published after the user has seen it.

## Open

KiCad
- [ ] Rings of vias and pads can be wrong after some undos of fills, until the next fill (which `kc export gerbers` makes)
- [ ] A fill gives a loose track at a free via another net, silently and beyond undo
- [ ] Teardrops: while there is something to redo a fill adds and removes none, so `kc drc` may fill in the person's window
- [ ] The properties panel keeps what is being typed when the other editor's file changes on disk
- [ ] Late KiCad: quick drags and keys in the moment of an agent's edit can be lost. Accepted: the user stops the agent before they edit
- [ ] The window stands still for about 1 s at most beside an agent on a large board (`agent-loop/speed/lag.py`)
- [ ] Memory: the symbol libraries stay loaded, 1 GB
- [ ] API: the title block is that of the sheet on the screen; no request deletes a rule check's markers; `SaveCopyOfDocument` raises the
      board's revision; `GetRoutingRules` is slow with hundreds of rules for single nets. More: `docs/api-wishlist.md`
- [ ] DRC: an `uncoupled` rule for an area should couple a track inside with its partner outside
- [ ] Bugs of the bindings fixed in our fork of them; the skill's workarounds go
- [ ] (b) `kc sync` says nothing of old tracks that short once a schematic edit has split their net; `kc drc` finds them

Routing and placement
- [ ] Places from nothing that a person would choose too; roles from the schematic's drawing
- [ ] Router: speed where zones are laid anew each round; meanders beside pads; going on with BGAs of hundreds of balls
- [ ] `--may-move` on boards off the router's grid; `--cost` for some nets only; a picture of a running search
- [ ] Supplies without a zone: vias side by side, a width for each branch
- [ ] `kc route` under some creepage rules (KiCad's test issue24853): the rule check on the copy gives no sign for 120 s, and the plan is given up
- [ ] `kc widen`: arcs stay as they are; impedance lines are known by class and rule names only
- [ ] `kc place --measure` moves one part at a time: two that stand badly together are not found
- [ ] `pcb.first` on large boards: `Room.upset` goes through all entries for each place

Other skills
- [ ] Review: nets joined by mistake with one far off are mostly missed; see-through pictures of the copper; narrow necks of fills
- [ ] Physics: heat; the way back through ground in thermal sums
- [ ] SPICE: loop gain of converters, the board's own copper in the netlist
- [ ] Parts: one reader of volts and values with the review skill; lifecycle, if a source turns up
- [ ] `kr pins`: tables it can't read
- [ ] FreeCAD: a case printed for real; upstream's V2 naming, when released (`agent-loop/freecad/tests/naming_v2.py`)

Tests
- [ ] Some go by the clock and fail now and then: suite `slow`, `place hold`, `ide pictures`
- [ ] `agent-loop/kicad_cli_tests.sh` by hand only: the test image lacks `PIL`
- [ ] Try it from a second harness (pi)
