# Plan

A person and a coding agent work in the same open KiCad: the agent edits schematic and
board live, points at things, and sees what the person has selected. Usable from any
board repository and any agent harness.

Two deliverables:
- **Our KiCad**: upstream's development branch plus our changes. We change it freely:
  a missing or bad API is fixed in KiCad, not worked around in scripts. No plan to
  submit upstream.
- **A skill** (`skills/kicad`: SKILL.md and scripts), harness-independent. It assumes our
  KiCad. No separate bridge process and no MCP server of ours.

Decisions (user, 2026-12-23):
- KiCad itself serves `/ide` (Claude Code's IDE protocol). Without it everything still
  works: a script asks KiCad for the selection.
- Python, on KiCad's own bindings (kicad-python), in a fork rebased often: edits are short scripts, so a real language is
  needed, and faults are fixed at the source.
- KiCad is built in a container, never against a host's packages; big builds on a remote host.
- Demonstrations and tests run on a virtual display (TigerVNC's Xvnc). No windows on the
  user's desktop, but for a viewer they ask for: they can watch, take part, or be locked
  out while the agent drives.
- The open KiCad document is the one source of truth. Agents edit through KiCad's API,
  never the files of an open project; each edit is one undo step. An edit the API can't
  make is a gap to fix in KiCad.
  No scripts that redraw a whole schematic over the user's edits.
- The layout harness and benchmark is a separate project, later a test case for this one.

## Finish line (user, 25 Dec: "at some point, it's good enough to use")

Reached: our branch of KiCad has it all. The agent hears what the person did meanwhile, `kc route --apply` lays nets, pairs and equal lengths on
the open board, and whole jobs were tried on copies of two real boards. From here on only what use of it shows.

All other open points below: only if they turn up in use. Rebased on upstream of 31 Dec; each rebase makes a new branch (CODE.md).
Beyond KiCad itself, one repository with several skills (user, 25 Dec), each published after the user has seen it:
- [x] `skills/kicad-physics`: impedance, crosstalk, voltage drop; reviewed twice with independent solvers
- [x] `kp calc`: the few sums agents get wrong from memory, no collection of everything; on the board: `kp drop --dt`
- [x] `skills/freecad`: a FreeCAD model together, cases around boards; reviewed three times by a newcomer. Not yet: a case printed for real
- [x] `skills/kicad-review`, a design review before a board is ordered; measured by fresh agents on boards with faults put in by others, and on real ones
- [x] `skills/kicad-spice`: questions to a circuit with SPICE. Not yet: loop gain of converters, the board's own copper in the netlist
- [ ] Heat, later
- [x] `skills/kicad-parts`: parts to buy (JLCPCB). Then: one reader of volts and values with the review skill;
      lifecycle if a source for it turns up

## TODO

- [x] Build: container, runs remotely or here, result runs on this machine
- [x] Port what is still needed of the November patches onto upstream; bindings alike
- [x] `/ide` in KiCad, branch `ide`: selection live, "send to agent", highlighted nets; DRC/ERC as
      diagnostics
- [x] Views as PNG, also on `ide`: the user's viewport, a crop, the whole board; from the live document; paths in the text
      with "send to agent" only, since a picture takes 75-225 ms
- [x] Files: edits save themselves; an outside change (git checkout) reloads the document.
      No merging: with unsaved edits the user picks a side, the other goes to local history
- [x] Skill on `dist/lovely-kicad`: open, look, select, edit, undo, check, sync, export. Parts are dragged with their wires in the
      schematic. Read-only and conversion as KiCad says
- [x] Skill: `kc route`, a plan with picture and DRC first; `--apply` puts it on the board as one undo step
- [x] Skill: `kc place`, places for parts by the netlist, routed as a proof (`router/placer.cpp`). To do: places from nothing that a person
      would choose too (`agent-loop/placement/README.md`), roles from the schematic's drawing
- [x] Virtual-display test bed in `agent-loop/`, which a person can watch and take part in
- [x] One branch with everything, on top of the bug-fix project's `fixes`, rebased on upstream of 31 Dec, tested as a whole before each publication (`agent-loop/all.sh`)
- [ ] Reported from use on 31 Dec, two dense boards routed (340 parts with a BGA in half an hour, none open); none blocks:
      `kc route` of a few nets also lays open supplies that have a zone, and took up 0.4 mm supply tracks where areas join already; `kc fanout` planned three clearance errors
      under a BGA; `kc route --width` broke clearances at fine pads; `--keep-off` counts vias that are there and makes their nets unreachable; `kc look` cuts pictures at the
      page's edge; `[1-8]` in a net class pattern matches nothing without a word; `pcb.first` is very slow from 50 places on; `remove_loose` takes minutes on a large
      board; `kp power --draft` reads the board only, not the schematic; `kb check` missed a part whose live stock was 0
      `e.move` with `e.hanging` left a loose piece of wire where a label stood at the corner
- [ ] `kr`: nets whose pins don't fit each other, and parts with both ends on one net. Shorts put into a netlist on purpose: a project's own checks found half of them
- [ ] KiCad's command line tests (`agent-loop/kicad_cli_tests.sh`) run by hand, not in `all.sh`: the test image has no `PIL`
- [ ] Speed, measured (`agent-loop/speed/`, `kc log`): an edit's time on a large board is KiCad's zone fill, during which the person's window
  stands still. First: a script's one fill at its end also in a window, as part of the last undo step; only touched zones and layers;
  a rule check of what changed only, once it misses nothing. No native core, no other language: it would touch a fifth of the time
- [ ] Review: see-through pictures of the copper, tile by tile, for the reader; narrow necks of filled areas on boards without a PROJECT.power.toml
- [ ] The properties panel keeps what is being typed when the other editor's file changes on disk
- [ ] BGA of 784 balls, 12 layers (vme-wren): all but some of its 608 lines are laid in ten minutes, if the via fits between the balls. Going on from such a plan lays more of
      it. Several legs within one search were tried, too: worse at the same time. Not tried: its DDR4 bus with `--match`, `--swap` at that size
- [ ] The API's gaps (`docs/api-wishlist.md`)
- [ ] Transactions, instead of "the person wins" (still there for schematics, to be removed): an agent's edit is one moment for the
      person. 1. (done) A whole edit in one request, all or nothing, refused if the person
      changed one of its items meanwhile. 2. (done) The agent is told what the person changed between its edits. No lock (user, 25 Dec):
      single requests leave nothing to lock. 3. Long work, as routing, on a copy, applied by 1. Design in `docs/transactions.md`
- [ ] Routing by an agent: our own router (`router/`), with pairs that make way, nets of one length, buses side by side (`--bundle`)
      and lines that choose their pad on an FPGA (`--swap`). To do: speed, which pays where threads don't: half of the time each round lays the nets with
      zones anew from nothing, instead of only what was cut; meanders as
      tuning patterns, a way that keeps off pads for nets that need meanders.
      `GetRoutingRules` with hundreds of rules that name single nets: 150 take 2 s, 400 take 29 s
- [ ] From a trial of `kc steer` on a dense board (309 parts, one agent each; words did not get more lines laid: 21 open, 19 without any; the agent that led out the fine-pitch
      part first left 5): a picture of the search as it stands. `--may-move` where most of the board is off the router's grid, as in older or imported ones: nothing of that can move
- [ ] `kc widen`: arcs stay as they are; lines for an impedance are known by names of classes and rules only
- [ ] PROJECT.power.toml: `kc route` lays supplies without a zone as wide as their amps want; vias side by side, and a width for each branch, are still to do
- [ ] `kc route`, from the same board: `--cost LAYER=` for some nets only. (An early word whether a run beats the last plan: nets in conflict at half time are right in 66 % of pairs of
      runs only; the lines open when it begins to better what is laid are, in 92 %, and are told)
- [ ] `kc place --measure`: two parts that stand badly together, as only one is moved at a time; parts whose places depend on each other without a net that says so
- [ ] Small: tables that `kr pins` can't read; loss of a board with the way back through ground for thermal models; rows of labels on silkscreen
- [ ] DRC: an `uncoupled` rule that holds in an area only should couple a track inside with its partner outside
- [ ] `SaveCopyOfDocument` raises the board's revision, and `overwrite` leaves an old project and rules file beside the copy
      (worked around in `apply.py`; not in the version of 31 Dec either)
- [ ] API: a request to delete a rule check's markers; after `kc drc --show`/`kc erc --show` with findings `kc look` can only plot
- [ ] Clicks count where they were made, also when KiCad is late, and edits wait for the person's hand. To do: a click whose
      release KiCad gets to after the next press is lost; touchpads and Wayland were not tried
- [ ] Memory: with a board of 12 MB edited every 5 s, what is in use grows by some 5 MB a minute (`history_test.py --heap`); undo steps
      with whole zone fills in them, perhaps
- [ ] What an open commit has changed on a board is drawn, and can be clicked, where it is
- [x] Cheaper saving, `fastsave`: 90 % of an autosave's time on the main thread is making the text (about 140 ms for a
      3 MB board, 230 ms for 6 MB). Same bytes, faster numbers, UUIDs and line breaks. Writing in the background only if that
      isn't enough: each part of it is a new way to lose work
- [x] `OpenEditor` opens unattended: no dialogs, refuses with the reason while there is something to recover
- [x] All of it together on copies of two real boards
- [x] Our KiCad on the fork, branch by branch as committed; the bindings at `xl0/kicad-python`, branch `agent`
- [x] The build puts the bindings, with the protocol of that very KiCad, into the install; the skill uses those
- [ ] Bugs of the bindings fixed in our fork of them; the skill's workarounds go
- [ ] Try it from a second harness (pi)
- [ ] FreeCAD: watch upstream's V2 topological naming: when released, `agent-loop/freecad/tests/naming_v2.py` says whether
      sketches on faces may be allowed
