# Code

A person and an agent work in the same open KiCad. KiCad is ours to change; the agent's side is a set of skills: text for the
model and commands. Nothing runs in between: a command starts, talks to KiCad's API, prints, ends.

## Parts

| Where | What |
|---|---|
| `kicad/`, `kicad-*/` | KiCad's source, a repository of its own, ignored here; a worktree for each branch in work |
| `kicad-python/` | our fork of KiCad's Python bindings (`kipy`), branch `agent`, ignored likewise |
| `build/` | builds KiCad in a container into `dist/NAME/` (ignored), here or on a build host; runs the tests there |
| `router/` | `router.cpp` and `placer.cpp`: programs without KiCad, text in, text out; part of every install (`bin/`) |
| `skills/kicad/` | the main skill: `kc`. All others that read an open design do it through `kc` |
| `skills/kicad-physics/` | `kp`: impedance, voltage drop, supply paths, sums before layout |
| `skills/kicad-review/` | `kr`: what ERC and DRC can't see, before a board is ordered |
| `skills/kicad-parts/` | `kb`: parts that JLCPCB can buy and assemble |
| `skills/kicad-spice/` | `ks`: questions to a circuit, by ngspice |
| `skills/kicad-render/` | `kv`: pictures of a board, by Blender |
| `skills/freecad/` | `fc` and a FreeCAD add-on: models together with a person, cases round boards |
| `agent-loop/` | test beds, tests, measurements; its README says how to run them |
| `docs/` | `internals/` for people who build harnesses; `api-wishlist.md`; `transactions.md`, the design of edits; `working-on-kicad.md`, rules for who changes KiCad |
| `private/` | ignored: where the test boards and the build host are |

This repository is public: nothing about private boards, servers or clients goes into it.

## Our KiCad

`kicad-lovely/`, branch `lovely-kicad-DATE-UPSTREAM`, is the one to build and use (`dist/lovely-kicad`). The name has the day and
the upstream commit it stands on. A rebase makes a new branch: nothing published (remote `fork`) is rewritten, and README.md and
`docs/internals/bridges.md` name the branch too. Upstream's fix for issue 25366 stays out (check `zone-priority`).

What it has beyond upstream, and where:

- **API** (`api/proto`, `common/api`, `pcbnew/api`, `eeschema/api`): edits in one request, changes since a revision, undo by commit
  id, jobs and checks on the open document, KiCad's router, library updates, pictures of a view, documents opened without dialogs.
- **Files** (`include/live_files.h`, `TRACKED_FILES`, `LIVE_FILES`, `LOCAL_HISTORY`): an edit is saved about a second later, by
  itself; a file that another program changed is read again. Each save goes into the local history, `.history`.
- **Who waits for whom** (`common/api/person_at_work.*`, `KICAD_API_SERVER`, `TOOL_DISPATCHER`).
- **`/ide`** (`common/api/ide_server.cpp`, an `IDE_TOOL` in each editor): Claude Code's IDE protocol. The selection reaches the model
  by itself, as text with the path of a picture: a copy of the canvas's last frame, as it is on the screen. Off by default: `api.enable_ide_server`.
- **Memory**: freed memory is given back (`pgm_base.cpp`), fills on the undo list share their polygons, the board editor loads
  footprint libraries only when they are needed.

What one breaks there without noticing:

- Everything that writes a document asks `TRACKED_FILES` whether the file on disk is still the one KiCad read. A load uses exactly the
  bytes that were checked, never the file a second time.
- Unsaved edits and a changed file: the person chooses, nothing is merged, and until then nothing is saved.
- A request doesn't raise, focus or move the pointer: new code that a request reaches asks
  `API_CHANGE_SCOPE::KeepsWindows()` before a wx `SetFocus()`, which on GTK raises the window. What KiCad does by itself, such as a
  reload, takes a `KEEP_WINDOWS`.
- Only what the person has *begun* keeps an edit out, not a tool that is merely on. It is known from what tools set anyway: the
  view pans by itself, or the pointer is kept in the canvas, until the end. A new tool that does as the others needs nothing more.
- KiCad keeps the time of the person's last click, key or wheel turn in any of its windows (`PGM_BASE::FilterAppEvent`, `seconds_since_input` of
  `GetEditorView`, `kc status`): an agent that has to close it waits until nobody works there.
- A click counts where it was made, however late KiCad gets to it; a tool that is slow to begin asks
  `VIEW_CONTROLS::IsPointerAhead` before it warps the pointer.
- A dialog that would open during a request is a refusal with its reason instead. An older format opens read-only until
  `ConvertDocument`.
- The polygons of fills on the undo list are shared and must not be changed.
- Which vias and pads have a ring for a zone is in no undo step: it follows from outlines and fills, and is worked out again after an
  undo that puts zones back (`ZONE_FILLER::UpdateFlashing`).
- A library that is "not loaded" is not "not there": who reads one loads it first (`LoadEnabledLibrary`).
- A symbol has one instance for each path of its sheet: what adds one gives it an instance on all of them.
- A sheet keeps one copy of a library symbol for all that use it: an exchange takes all of them off the sheet before the first
  comes back, else it gets a copy under a new name.
- Nets read right after a schematic edit may be missing: `RecalculateConnections( nullptr, NO_CLEANUP )` first.
- The 3D plugins link `eda_draw_frame.cpp` and are unloaded again: nothing it calls may pull in wxAny types.
- `wxCHECK2( x, continue )` does not skip in wx 3.4.0; our build image has it patched.

With a window KiCad polls files and saves by itself. Without one (`kicad-cli api-server`) it does neither: files are written by
`SaveDocument` only, which refuses if the file has changed on disk.

`/ide` has a port for each project, worked out from its path: a client that lost its connection tries the same port again, for some
15 s, then never by itself. After that the person types `/ide`.

## Bindings

Each install has the bindings that fit it in `dist/NAME/python/kipy`, with the messages of the very tree that was built
(`build/ctl/bindings.py`). `kc` and all tests take those of the KiCad they talk to; the generated files inside `kicad-python/` serve
only its own tests. `kicad-python/kicad/{api,cmake}` are links into `kicad/`, which git does not show: a fresh clone needs them made.

## The kicad skill

`SKILL.md` and `references/` are for the model; `references/` is read when a task needs it. `scripts/kc` finds a Python (`uv.lock`)
and the bindings, and runs `scripts/kicad_agent/`:

- `session.py`: finding, starting and ending a KiCad, the rules about files, the block of edits (`Edit`), undo, agents by name. Every
  connection is made here. Its docstring has the rules it enforces.
- `schematic.py`, `sheets.py` (redrawing over sheets), `circuit.py` (nets as sets of pins, wires as a graph), `symbol.py`.
- `board.py`, `room.py` (what a track, via or part comes too near to, and where there is room), `boardsetup.py` (net classes, limits,
  stackup), `fills.py` (when zones are filled), `update.py` (from the libraries).
- `facts.py`, `look.py`, `pointing.py`, `export.py`: what is told, shown and written.
- `route.py` and what hangs on it: `boardio.py` (the board as text for the router, the rules, the result), `apply.py`,
  `pairs.py`, `bundle.py`, `swap.py`, `fanout.py`, `widen.py`, `exits.py`, `teardrops.py`, `steer.py`, `current.py`, `advice.py`.
- `place.py`, `placeio.py` (what each part is for, the text for the placer), `where.py` (measuring, without a search).
- `along.py` (distance and the narrowest copper along a net), `mating.py` and `plugs.py` (connectors): plain numbers, no KiCad; the
  review and FreeCAD skills read them from here by path.
- `children.py` (programs that `kc` starts end with it, however it ends), `progress.py`, `calllog.py` (each call of `kc`, `kp`, `kr`
  and `kb`, for `kc log`).

### Edits

- `with pcb.edit('...') as e:` collects. When the block ends, all goes as **one request**, `ApplyEdits`: one undo step, all or nothing.
  No commit stays open, so nothing can come in between.
- With it goes how each item was **when it was read**. If one is another now, KiCad does nothing and says what differs. The way out is
  to look again and decide again, not to read the item anew and send the same.
- What only KiCad can work out (moving a symbol with its wires, wires between pins, flipping a part) is an edit in the same
  request (`Edit.then`), not a call of its own. KiCad flips a part last of all; what follows in the block takes it as flipped already.
- What speaks against a board edit is worked out before it is sent, by `room.py` on the board as the block leaves it: afterwards a
  track may have taken another net. With `clean=True` such a block is refused, so that nothing has to be taken back.
- Afterwards the answer says what became of it: nets joined and not joined, ends left loose, things laid over others.
- `Reading` is what blocks of one script read of the board, kept while KiCad's revision stays the same. For a schematic without a
  window there is no such counter: parts are read anew at each call.

### Undo, agents, what happened meanwhile

- `kc undo` goes by commit ids, noted for each agent in `$TMPDIR/kicad/undo-*.json`. One `kc` process is one group. It refuses if somebody
  else's step lies on top. An edit that KiCad has made must be noted, whatever ends `kc`: timeouts and signals wait for that.
- An agent's name is `--as`, `$KC_AGENT`, or the session's. It is part of the client's name in KiCad, whose list of changes so
  says who did what. Agents without names of their own share one, and then their undo steps.
- Before its output each command tells what others changed since this agent's last one (`session.meanwhile`, by KiCad's
  `GetChangesSince`), and whether the rules on disk have changed. After KiCad opened a document anew it can't know, and says so.
- Reads always go in, but while a document loads or KiCad fills or checks. Edits wait for what the person has begun: 10 s, then `Busy`.
  `Busy` is not a `Problem`, which to a lookup means "not there".
- **Locks**: one `kc` at a time starts a KiCad for a project. KiCad's own lock files are removed only if it is certain that no
  KiCad owns them; in doubt `kc` refuses. Nobody works on the files instead.
- Saving and ending a person's KiCad only with `--asked`, converting only with `--convert`: both mean that the person said yes.

### Who fills the zones, and when

- An edit doesn't fill. What it owes is filled **once**: before the first request whose answer hangs on copper, else when the command
  ends. `fills.py` stands before the client and sees to it; a request it does not know waits for the fill (`APART`, `hangs`).
- Without a window `kc` keeps the debt, in a file, in case it is killed. With one KiCad keeps it: the edit marks the zones it
  touches (`ApplyEdits.mark_zones`), as a part of its undo step.
- The person's window stands still during a fill. So one that takes long is made in a copy, in a KiCad of its own, and only the
  polygons come back, for zones not marked again since. They join the last undo step; after an undo no step, so that redo stays.
- KiCad's own marks are no proof that zones are filled. `kc drc` and `kc export gerbers` make sure first: by what was noted after the
  last fill, else by filling a copy and comparing the copper. **Fabrication data never leaves with old fills.**
- Teardrops are zones that KiCad makes itself, round each edit. Only a fill of all zones settles them, so on a board with
  teardrops the copy is filled whole. Who asks which nets are poured has to leave them out.

### What KiCad is asked, what is reckoned here

- Asked: what is joined, what is open, nets, rule checks, rules by pairs of nets (`GetRoutingRules`), text sizes, plots, everything about
  libraries. KiCad has the last word; where our sums and the DRC disagree, ours are wrong.
- Reckoned here: distances before an edit (`room.py`, held against the DRC by `test_room.py` and `test_clean.py`), places for vias and
  parts, which parts belong together, what a wire will join.
- Rule checks run with `report_only`: the markers in the person's editors stay as they are, unless `--show`. With a window the board's
  check runs on a copy, as a rule. What the person has accepted is counted, not told as an error.
- `SaveCopyOfDocument` gives the copy for plans, checks and 3D pictures, unsaved edits and settings included. The project's files are
  left alone.

### Ids and frames

- Nets in a schematic go by sheet path and id (`schematic.sheet_key`): a sheet used twice has the same ids twice.
- A footprint knows its symbol by the ids of the sheets above it, too. What takes a symbol to another sheet gives the
  footprint the new path before the board is updated (`Board._relink`), else it is deleted and added anew.
- An item keeps its id when it is changed, moved to another sheet, or widened: undo and links go by it. Pins of a part made in a
  block have other ids in KiCad (`Edit.made`).
- A footprint's pads and texts are in the footprint's own frame; only `board.in_board` and `from_board` know it. A child sent alone is
  read in board coordinates: send the whole footprint, or fetch the child by its id.
- A teardrop's id comes from its track's and its pad's.
- Values are those of the default design variant, whichever is shown; jobs always get a variant's name.

### Plans: route, place and the rest

`kc route`, `fanout`, `widen`, `teardrops` and `place` don't touch the open board. They save a copy, open it in a KiCad without a
window, work there, and judge the result by KiCad's rule check before and after. A plan is a directory with a picture, the
text of the search and `plan.json`.

- `--apply N` puts a plan on the open board as one edit. If the board or its rules have changed since, it is tried on a fresh copy first.
  It is refused if it leaves lines open that were joined. Nets of the person's tracks are compared too: a loose track takes the
  net of what crosses it, and no rule check sees that.
- The router (`router.cpp`) lays all lines at once on a grid and lets them compete for room, dearer in each round. It knows pads,
  copper, areas, widths and clearances; what rules it can't go by is named and left to the DRC. Zones are not in its way: it
  joins again what it cuts off. It keeps to its seconds, and what is laid by then counts.
- KiCad itself lays differential pairs and equal lengths, on the copy.
- The placer (`placer.cpp`) searches by lines and then by ways laid on a coarse raster. Its cost never decides: the best tries are
  routed, and the router chooses. Parts whose move gained nothing go back.
- Equal pieces of copper at one place: KiCad takes any number and no check tells. `boardio.once` keeps them out.

`docs/internals/routing.md` and `placement.md` explain both with whole runs; what was measured is in `agent-loop/routing/README.md` and
`agent-loop/placement/README.md`.

## The other skills

All are commands with the model's text beside them. `kp`, `kr` and `kb check` read the design in one go by a script they hand to
`kc py` (`dump.py`, `read.py`), which writes one JSON; all else works on that, and the tests feed it without a KiCad.

- **kicad-physics** (numpy, scipy, pyamg; `uv.lock`): `field2d.py` solves cross-sections, `impedance.py` decides which; `drop.py` solves the
  copper of a net in square cells; `power.py` all paths of `PROJECT.power.toml`. Each value has an error from several grids.
  `powerfile.py` and `supplies.py` need only the standard library, because `kc route` and `kr` read them too.
- **kicad-review** (standard library): `design.py` (what each net is, by its name and its parts), `checks.py`, `pins.py` (pin tables of data
  sheets), `notes.py` (`PROJECT.review.toml`: what the person said and accepted). A check is right or silent. A new one needs a case with
  the fault and one without in `agent-loop/test_review.py`, and must be quiet or true on the demos.
- **kicad-parts** (standard library): a community snapshot of the parts list, downloaded by the person, never committed: its data has
  no licence. It is months old, so `live.py` asks the shop for the stock of the few that were picked, or of all before an order.
- **kicad-spice** (numpy, matplotlib; `uv.lock`): each run in a process of its own. ngspice's return codes say nothing, so its text is
  judged, and `netlist.py` refuses what it would misread without a word. Steps are refined until two runs agree.
- **kicad-render** (standard library): `scene.py` runs in Blender. The `.glb` is made anew only if the board, its models or KiCad are others.
- **freecad**: `addon/AgentBridge` listens on a socket; requests reach the GUI thread by a Qt signal. An edit is one transaction,
  dropped on any error, and waits for the person as in KiCad. `agent_case.py` builds cases from the board's facts,
  `agent_checks.py` says whether one can be printed, put together and used. FreeCAD itself is not patched.

Files beside a project that the person owns: `PROJECT.power.toml` and `PROJECT.review.toml`. No program writes the first.

## Build and tests

- `build/build.sh TREE NAME` gives `dist/NAME`, on the host in `build/host` if there is one. `build/README.md` has the rest. All is bundled but
  GTK, GL and WebKit. Two builds or rounds of tests run at a time there, others queue.
- `agent-loop/all.sh DIST SOURCE LOGS [SUITE...|--changed]` tries a built KiCad and the skills. It runs skills and tests **as last
  committed** (or those of `TREE=`), each part in a container.
- `agent-loop/bed.py`: KiCad on a display that nobody sees, with a scratch copy of a project. A person can watch and take part.
- A KiCad of one's own needs `TMPDIR` (its socket is `$TMPDIR/kicad/api.sock`, a path under about 100 characters), `KICAD_CONFIG_HOME` and
  `XDG_DATA_HOME` of its own. Never the user's display, settings or KiCad.
- A file in an older format than the build writes opens read-only; upstream raises the format several times a month.
