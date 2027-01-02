# Code

- `kicad/`: KiCad's source, a repository of its own (ignored here). `agent`: ours, on
  `origin/master` a4429efdb0; the other branches start from it or join it.
  Remote `fork`: github.com/xl0/kicad-source-mirror, a fork of KiCad's GitHub mirror, where
  each branch goes as it is committed. Published commits are not rewritten.
  A branch that is being worked on has a worktree `kicad-<branch>/`; one that is merged into ours has none any more.
- Branch `ide`, for `/ide`, on top of `agent`. `IDE_SERVER`
  (`common/api/ide_server.cpp`) belongs to `KICAD_API_SERVER`; each editor has an `IDE_TOOL` with its own text. Setting
  `api.enable_ide_server`, off by default; variables `KICAD_IDE_SERVER` and `KICAD_AGENT_DIR`. Clearing a selection takes an
  empty range: the client ignores `selection: null` and later sends the old one to the model.
  The text sent by itself has the area of the selection in mm and the places of up to 12 tracks, vias or wires. Half a second after the selection, once pointer,
  buttons and view rest, `IDE_TOOL` draws a picture of it (1000 px) and sends the text again with its path in the second line, as a client may cut the end off.
  Drawing is on the main thread, 15 to 100 ms; PNG on another. Before it, the time is reckoned from the items in the area, zones by their points, and the last
  pictures' real times: over 100 ms there is none, and the text says so. From the first idle event after another selection or an edit on, no text names it.
  The file stays, as the person clicks on while the agent has yet to look: the last 20 of these, counted apart from other files for agents. Nothing is drawn without a client, nor for the editor that only follows the other. Costs: `agent-loop/ide_picture_cost.py`.
  A project has a port of its own, worked out from its path (23000-31999; any free one if that is taken), as a client that lost its
  connection tries only that port again. The server keeps it when another project is opened in the same KiCad: after a restart with that
  one the port is another, and `/ide` is needed once.
- `API_CHANGE_SCOPE::KeepsWindows()`: a client's work doesn't raise, focus or move the pointer. On GTK every wx `SetFocus()` raises the
  window if it isn't the active one: new code that a request reaches must ask it, unless it goes by a frame or a canvas, which do.
  Work that KiCad does by itself, such as a reload, takes a `KEEP_WINDOWS` for the same.
- Branch `files`: reload on outside changes, autosave.
  - `TRACKED_FILES`: what KiCad last read or wrote of each file, its bytes. Everything that writes a document asks it whether the
    file on disk is still that one. A load uses exactly the bytes that were checked, never the file a second time.
  - `LIVE_FILES`, one per editor frame (rules in `include/live_files.h`): polls the files, reloads, saves about a second after an
    edit (`system.file_autosave`, on by default), and holds still while a dialog, a tool or a client's commit is open.
    `PCB_`/`SCH_LIVE_DOCUMENT` is what it needs of an editor. A reload clears the undo list; a save keeps it.
  - Each autosave is a commit in `.history` (`LOCAL_HISTORY`). From a quarter of its limit on (25 MB) the loose objects go into a pack beside the
    earlier ones; no pack is deleted, on which a commit may build meanwhile. All is packed anew only on closing, above the limit.
    Whether the newest holds unsaved work (`differingDocuments`) goes by the files: one of a sheet that nobody uses any more is none (the index keeps all that was ever in it).
    What can't be read, or names sheets in a way that isn't surely understood, counts as used: in doubt KiCad asks.
  - Modal dialogs are known by title and text on any thread (`KICAD_API_SERVER::OpenDialog`), so that the listener can say what a KiCad stands at that is not ready yet.
  - `QuitServer` with a window closes the project manager as a click does: the history is marked as saved, the locks go. SIGTERM does neither.
  - Unsaved edits and a changed file: the person chooses, nothing is merged. Until then no save, `DMS_CONFLICT` in the API.
  - With autosave on, "unsaved" says nothing about what the person did: it is empty a moment later (`GetUnsavedChanges`).
  - An older format is open read-only, by the API's own answer (`GetDocumentModifiedState.read_only`), until `ConvertDocument`.
  - Save As moves the project, its lock and its project file, before any sheet or board is written: what fails after that
    leaves the old project's files as they were.
  - Without a window there is no poll and no autosave: `SaveDocument` is refused if a file has changed or a commit is open.
  - `CloseEditor` with `force` drops the unsaved edits, also with autosave on (`DISCARD_UNSAVED_CHANGES`).
- Branch `openeditor`: `OpenEditor` loads the board or schematic itself, with
  `KICTL_UNATTENDED` (`openUnattended`, `common/api/api_handler_common.cpp`), and has the project manager's action only raise the
  window. What would have been a dialog is the refusal, or a warning in the editor's status or info bar if it opened. A person's
  click still asks. An editor without the project's document (untitled, after a failed load) gets it, unless it holds edits;
  while the person's own is closing the answer is "busy". A window whose load failed is deleted, not closed: closing saves settings.
  Nor does an untitled schematic replace the project's list of top-level sheets (`SyncProject`, `eeschema/sch_live_files.cpp`).
- Branches `route`, `schedit`, `live`, on top of `agent`, for the gaps in
  `docs/api-wishlist.md`: KiCad's own router and dragging; schematic edits that end as the
  editor's do; jobs, checks, showing and undo in an open KiCad.
- Branch `busy`: who has to wait for whom (`common/api/person_at_work.*`, tests `agent-loop/kicad/busy.py`).
  - Only what the person has begun keeps an edit out (`EDA_DRAW_FRAME::BegunWork`): not a tool that is merely on. What is begun is
    known from what tools set anyway: the view pans by itself, or the pointer is kept in the canvas, from the first click to the
    end. The few that don't are listed there, by name. A new tool needs nothing if it does as the others.
  - For an edit a tool that is on is put down and taken up again (`TOOL_PUT_DOWN`, within the request): between two events it may
    point to the item under the pointer, which the edit may free. Lost with it: the net that a zone tool took from the selection.
  - Edits wait up to a second for a hand that moves with a tool on or holds a button (`KICAD_API_SERVER::waitsForHand`): the next click would
    meet a KiCad that is at work. Such a click counts where it was made, if KiCad has moved neither the pointer nor the view since
    (`TOOL_DISPATCHER::isLateClick`). Moves by key, and keys, go by the pointer as it is, as upstream.
  - A drag goes from where the button went down to where it came up, however late KiCad gets to it (`TOOL_DISPATCHER::sendDrag`): GDK merges moves that wait, in the
    end into none, so the release tells of the last bit, or of all. Whether a button is down is asked of the event, not of the mouse now. A tool that is slow to begin asks
    `VIEW_CONTROLS::IsPointerAhead` whether it may still warp the pointer. The menu for a long press waits while the press is over but not handled (`IsPressOver`).
    Keys pass by the queue in which mouse events wait, so a key has these handled first (`HandleClicksBeforeKey`); a drag that Escape has cancelled stays so until the next press.
    The release tells of a last move only if the tools lack some of the way, and not if a key has ended their tool: the next one would begin anew.
  - Reads always go in but while the document is loaded, or an operation yields from inside its work (fill, check).
  - The 3D plugins link `eda_draw_frame.cpp` and are unloaded again: what it calls must not pull in wxAny types (properties panel).
- What a KiCad that stays open holds (measured by `agent-loop/memory_test.py`).
  - malloc has an arena for each thread, and fills and rule checks leave holes in all of them: gigabytes, free but never given back. A thread
    in `pgm_base.cpp` looks at the resident size every 5 s and calls `malloc_trim` when it has grown by 128 MB. It touches nothing that ends before the process.
  - A zone's image on the undo or redo list has no triangles, and shares each layer's polygons with the image stored before it where they are the same (`ZONE::StoreFills`).
    The fills of images must not be changed. Undo copies them (`ZONE::swapData`), and `PutDataInPreviousState` has the triangles made again before connectivity needs them.
  - Which vias and pads have a ring for a zone, where unused rings are removed, is in no undo step and no commit: it follows from the zones' outlines and fills. An undo, redo or revert
    that puts zones back works it out again (`ZONE_FILLER::UpdateFlashing`).
  - The board editor preloads no footprint library (`LIBRARY_FRAMES` in `kiway.cpp`): who reads one loads it first (`LoadEnabledLibrary`, after `BlockUntilLoaded`), and who wants
    all calls `AsyncLoad`. "Not loaded" is not "not there", and after the project's table is read anew an entry is there with the status `INVALID`: also not loaded.
  - Not mended: a window of the schematic loads all symbol libraries at the start, and they stay: 1 GB for the stock ones. ERC loads them all too.
- `kicad-lovely/`: branch `lovely-kicad-2026-12-31-83bc97c545`: all of our work, commit by commit: the fixes of the bug-fix project, then ours.
  What is built from it is the KiCad to use. The name has the date and the commit of upstream that it stands on: a rebase makes a new branch, and nothing published is
  rewritten; README.md and `docs/internals/bridges.md` name it too. Issue 25366 stays out (check `zone-priority`).
  The branches named below went into it; `next` is the same as it was before, with an older form of the fixes.
- `kicad-python/`: the Python bindings, likewise ignored; branch `agent`.
- `build/`: container and scripts that build KiCad into `dist/` (ignored), and run the tests of `agent-loop/` on the build host
  (`agent-loop/all.sh`, `build/ctl/test.sh`) and what can be computed for a review of a public repository's board
  (`agent-loop/remote_review.sh`, `build/ctl/review.sh`).
- `docs/internals/`: for people who build harnesses: the contract with the agent, routing and placement with whole runs. Outputs in it are from real runs on whisper-cam's boards.
  Diagrams: `figures/diagrams.py` with `draw.py`, which refuses text that overlaps or doesn't fit; film strips of a search: `agent-loop/routing/film.py`.
- `skills/kicad/`: the skill. `SKILL.md` and `references/` for the model; `scripts/kc` the command, `scripts/kicad_agent/` the
  library behind it: `session.py` (finding KiCad, the rules about files, the edit block, undo), `calllog.py` (a line for every call of
  `kc`, `kp`, `kr`, `kb` in `~/.cache/kicad-agent/calls.jsonl` when it begins and
  when it ends, for `kc log`; the other skills load it by path), `schematic.py`, `board.py`,
  `facts.py` (what is told about parts, nets, violations), `look.py`, `pointing.py`, `export.py`, `symbol.py` (`session.symbol`: a box with pins as KiCad's own libraries draw it), `boardsetup.py` (net classes, limits, stackup
  as calls on `pcb`; own footprints, `session.footprint`).
  `look.framed` gives the page of KiCad's PDF plot another MediaBox: all that KiCad drew beyond the drawing sheet is in the file.
  The 3D picture (`look.render`) is `kicad-cli pcb render` of a saved copy, niced, on half the CPUs, not the API's render job: that one takes
  every CPU in the person's KiCad and stops its window. Which 3D models it did not find only its trace `3D_CACHE` tells. Its zoom and pivot are reckoned from the board's outline.
  Edits are collected and sent as one request when the block ends (`ApplyEdits`), so no commit stays open. With them goes how the
  items were when read; if one is another now, KiCad does nothing and says what differs. What KiCad works out itself (`MoveItems`)
  is one of the edits (`Edit.then`). All `wire`s between pins are one `ConnectPins` at the end,
  as they take account of each other; pins of a part made in the block have other ids in KiCad (`Edit.made`).
  KiCad leads each round all that connects to anything. So before that, `SchematicEdit._lead` draws those itself that are in line and have on their way only what is to be met.
  `circuit.Joined` judges it: the sheet's nets as the block leaves them, where ends of drawn wires join only what the call named, so that the rest can be told. Afterwards
  `_alone` tells what is still loose, and pairs that are not joined though KiCad said so (an older KiCad's router lost such).
  `SchematicEdit._carried` settles what `move` gives KiCad: junctions with their wires, but no wire that would lie beyond what holds its other end: KiCad lays another back over it, and
  a piece is left. What is left loose even so is found by comparing the open ends of before and after (`_open_ends`).
  After a schematic block, `_lying` tells what the placed things lie on (lines with `!`); `Schematic.free` finds free space.
  `kc reload` (`session.reload`): with a window it waits for `LIVE_FILES` and has the project's own libraries read again (KiCad sees
  a library's new content by itself, but not a second write within the same second); without one it ends
  that KiCad and starts it again, as nothing less brings the project file and the library tables.
  `session.running` asks each KiCad for 3 s at most what it has open, longer only one that may have the project (its lock is there); `client.waits` is why one can't say.
  One `kc` at a time starts a KiCad for a project (`starting`), and takes over a server that a killed `kc` left without documents.
  `kc undo` goes by commit ids noted in `$TMPDIR/kicad/undo-*.json`, a list for each agent; what one `kc` process did is undone together,
  of a script also block by block (`--block`; each block is a group of its own there, those of one process stand in a row).
  `session.limited` ends a script that runs too long (`kc py --minutes`): `TooLong` comes by SIGALRM, never in what is `unbroken`, so that an
  edit that KiCad has made is noted for `undo` first.
  An agent's name (`session.me`: `--as`, `$KC_AGENT`, else the session's) is part of the client name in KiCad, whose list of changes thus says
  who did what. Agents of one session without names share theirs. A sign of that, an edit while another command of the same name runs, is
  noted in `agents-*.json` (`mixed`), and for an hour the notes don't call its steps "yours". `kc status` reads there who works in a project.
  What others did since the last `kc` is told by `session.meanwhile` (KiCad's `GetChangesSince`), each agent's mark in a `seen-*.json` of its own there.
  A KiCad that opened a document anew can't say (incomplete answer): quiet if the files' digest is the one `remember` noted at
  the end of a command (and `kc stop`), with nothing unsaved then or now.
  The project's `.kicad_dru` and the rules in its `.kicad_pro` (net classes, board and ERC settings, not what KiCad writes there on
  every save) are noted there by hash too (`rules_meanwhile`): a change is told once. `kc status` waits for nothing (`running(0)`);
  other commands wait 10 s (`--wait`), then raise `Busy` with KiCad's words. `Busy` is no `Problem`: that means "not there" to lookups.
  From 10 s on `session.announce` says in KiCad's status bar what a command does (`SetClientActivity`, renewed every 5 s; KiCad drops it 15 s
  after the last one).
  `kc erc`/`kc drc` only report (`report_only` of `StartErcTask`/`StartDrcTask`: KiCad leaves the markers in its editors alone). The API can
  neither read nor delete those that `--show` leaves in an open editor: that they are there is noted per
  KiCad run (`Document.left_markers`, `markers-*` in `$TMPDIR/kicad`), and `look` plots instead of letting KiCad draw the editor.
  `kc drc` and `kc export gerbers` fill the zones first (`Board.fill_first`), as part of the last undo group. Whether that is needed
  shows a copy filled in a KiCad of its own (`Board.outdated`): KiCad's own marks miss some, and a needless fill costs the redo list.
  Compared are the copper and the rings of vias and pads that zones give (`rings`), which KiCad keeps apart from the fills.
  With a window the check itself is made on that copy, too, unless `--show`, or `--parity` with a schematic that isn't on disk as it is in the editor: `as_at_home` puts round it
  what a check reads besides (library tables, sheets, what the person has installed).
  The copy's text differing is no proof: KiCad may cut the same copper into other rings (`same_copper`: area and moments by net and layer).
  That look is spared while the fills are proven (`fills.py`): noted is the board's revision, a digest of its copper (what the person is moving counts in no
  revision), the rules on disk, text variables and variant after a fill of all zones or a look that found nothing. A rule check changes the revision by its markers: it is noted anew.
  Without a window a script's edits are filled once: `Fills` stands before the client, sends `ApplyEdits` without the fill, and fills before the first request
  that hangs on fills (all but those in `APART`) and when the command ends. A file notes the debt first, for one that is killed. Who reads zones for their outlines says so (`Fills.outlines`).
  With a window the same, but KiCad keeps the debt: `ApplyEdits.mark_zones` marks the zones that an edit touches, and the undo step has a copy of each as it was, mark
  and fill, so that undo and redo of any of the steps know what is owed (`ZONE_FILLER_TOOL::ZoneRestored`). The person's window stands still during a fill. So one that took
  over `SHORT` last time is made in a copy, in a KiCad without a window, and only the polygons come back (`RefillZones.filled`): KiCad takes them for zones that were not
  marked again since (`marks`), works out what hangs on them (flashing of vias and pads, connections) and adds them to the last undo step, whoever made that; after an undo to
  no step, as what can be redone is to stay. The third try, if the person changes the same zones all the time, is made in the window. A new zone waits without a fill, too.
  Putting a fill back takes 0.3 s on a board of 800 parts, a third each for the fills, for all connections anew and for drawing. Tried and dropped: to update only the
  connections of these zones. It gains 0.03 to 0.08 s, and loose tracks at a free via get another net than by KiCad's full rebuild, which goes by the order of items.
  The copies (`SaveCopyOfDocument`) get the project's settings as they are in memory, saved or not; the files of the person's project are left alone.
  How long a window stands still: `agent-loop/speed/lag.py`.
  Teardrops are zones that KiCad makes itself. A push makes those round an edit anew, their outline for a fill, and marks the new ones; what could change the fill of another has had it made
  anew, too. Which pads need none, as a zone joins them to their track, only a fill of all zones settles, and the clearance of those it drops stays in the other zones. So of a board
  with teardrops the copy is always filled whole, also where that is quick, and what became of its teardrops comes back with the marked zones (`RefillZones.teardrops`, `TEARDROP_MANAGER::TakeFromCopy`:
  by layer, net and outline, as a file has no ids of them): else every check of a copy would find the fills out of date. Not while there is something to redo: then none comes or goes.
  A teardrop's id is its track's and its pad's together. Undo finds items by id: where the one before stayed on the board beside its successor, undo took the wrong one.
  New vias have no teardrops of their own accord, by hand or by `kc route`: the setting is each via's.
  `sheets.py` (`e.new_sheet`, `e.to_sheet`, `e.sheet_pins`): works on each sheet as the block is to leave it (`Drawn`) and sends the difference at the end, all
  sheets in one `ApplyEdits`. An item goes to another sheet by a delete there and a create here with its id. Wires to what stays are cut at the point nearer to either
  side (`_cut`); names are kept by net (`published`), as a global label's name must be no other net's. A hierarchical label never goes: it is its sheet's port.
  `sheet_pins` only looks at names of labels, so it can follow `to_sheet` in the same block, before KiCad knows of any of it.
  New boxes: `_slots` (sides, heights), `_tracks` (uprights between two columns; what can't be drawn gets labels), `_spread` (apart, and to a free place).
  A footprint knows its symbol by the ids of the sheets above it, too: `Board._relink` gives it the new path before KiCad's update. Of a part with units on several
  sheets KiCad knows only those on the one with the lowest page number.
  KiCad gives a sheet's pins only with its box: `relies_on` takes that.
  `circuit.py`: nets compared as sets of pins, and wires as a graph of points (`Wiring`). An edit with `same=True`, or one that turns a part (`SchematicEdit._kept`),
  is judged after it is made and taken back: by KiCad's undo or, without a window, by sending every sheet's items as they were read (`put_back`).
  A pin that all units of a part share is in the circuit once for each, `U2A.7`: one unit's may be open while KiCad gives the pad the others' net.
  Where a turned part goes, and which wires become labels, is judged beforehand by corners and by what is in the way (`_best_place`); KiCad draws the rest.
  The undo file keeps with each schematic step the ids of its items, for `kc overlaps --mine`.
  Board edits of items by kind: `BoardEdit.zone/outline/note`; every other `e.create` says what it made (`Edit.create(say=)`).
  `BoardEdit.vias_in` judges each place by `Room.objections`, not `Room.free`, which keeps out of pads.
  KiCad flips a part last of all, as it says itself where the part's items are then; until then `Footprint.turned` has `at`, `angle`, `side`, pads and courtyard told as they will be, so what follows
  a flip in the block goes by that, and `item` stays what KiCad is sent before the flip. A `Reading` drops parts that a refused block has turned.
  `Room.free(bent=True)`, for `e.via(near=)` where nothing straight fits: 16 ways of one bend at once (`nearest`), places for the via judged once for all of them, the first piece by how far it gets (`run`).
  What the person has accepted (`drc_exclusions`) KiCad knows by kind, items and place: `kc drc` counts it, and tells of an open finding that another place of the same was accepted.
  Plans leave it out of the errors before and after (`route.judged`); `place.fresh_errors` has it as known, as parts take their findings along.
  `kc drc` names what is cut off from each unconnected net (`facts.cut_off`): a marker does not say which end is alone. The groups
  are KiCad's (`GetConnectedItems`); which filled piece of a zone each is on is worked out by the skill.
  What new tracks and vias come too near to is worked out in `room.py` before the block is sent (`BoardEdit._too_near`), on the board as the block leaves it: afterwards KiCad
  may have given them another net. It goes by `boardio.Rules`, tells what KiCad's DRC would (its slack, its way with slots too) and finds places for vias by quartering squares, as
  a place that lacks x mm rules out all within x. New keep-outs and edges and moved parts are held against what was there the same way
  (`Room.upset`). `agent-loop/routing/test_room.py` compares both with the DRC.
  `pcb.edit(clean=True)` and `pcb.first`: what speaks against a block is collected as `Reason`s (kind, names of what is in the way, text) beside the words, and the block
  is refused at the end of `BoardEdit.finish`, before anything is sent: so nothing has to be taken back, with or without a window. A part that `move` or `flip` names counts
  as moved even where it stood (`_placed`), else a bad place that it has already would pass. `allow` goes by names and kinds. Pads are judged as tracks (`Room.from_pad`):
  KiCad's table has no rows from pad to pad. `test_clean.py` holds it against the DRC.
  Places for parts (`Board.room_for`, `e.move(near=)`) come from the same search (`room.nearest`): `Room.spots` turns each pair of a pad and a thing there into a polygon
  that the part's origin has to keep from (`shadows`), pads that are near only once the squares are small.
  Each place found is asked for its pads' ways out (`Room.shut_in`, some 10 ms: step by step the nearest way to 2 mm beyond the courtyard; a pocket
  without one is searched for a place for a via), lenient where in doubt. Parts that move in a block are followed (`Room.shift`), not read anew.
  A block judges its own objects of parts (`BoardEdit._every`): one that the script read itself takes the place of the block's (`BoardEdit._part`).
  What a block reads of the board is a `Reading` (`BoardEdit.read`), its `Room` too. `Board.edit`, and so `pcb.first`, hands it from the block that ended last (`Board._before`) to the
  next (`Reading.after`): what that one changed is put back as it was read. If KiCad's revision is another (any item, net, class or rule, whoever changed it),
  KiCad is asked again, but only of items whose bytes are others objects are made: that takes most of the time, not the asking. A mistake in a block drops all.
  Pads and hulls are kept there only for parts that the block leaves alone (`_as_read`). No `functools.cache` on a method of a block: it holds every block, some 120 MB each on a large board.
  `Room.entries` are found by squares of 5 mm (`Entries`); `Room.upset` looks only round what is new, but at all for a new edge.
  Sizes of vias that break a limit wherever they lie (`Room.ever`) are refused at the end of the block (`_sizes_hold`), if they are the class's or for many at once; which other to take is said, not taken.
  Overlaps of parts go by the convex hull of a courtyard's corners (`Footprint.hull`, `board.crossing`), the upright box first.
  `kc sync` asks for the footprints of each library first (`Board.in_library`): KiCad loads a library for that, and would load all of them within the update,
  while the person's window stands still.
  `kc sync` counts what KiCad reports of new parts and of sheet metadata, unless `--verbose` (`Board.sync`).
  A real sync runs a dry one first and changes nothing if footprints would be deleted and added anew, same reference and footprint
  (their link to the symbols is lost; `--by-reference` keeps them), or added beside one marked 'not in schematic', unless `--anew`.
  Attributes and groups that the sync takes from the board are summed up by part from KiCad's lines; `--keep` turns group transfer off
  and puts the attributes back afterwards in a step of its own (KiCad's import has no switch for them).
  `kc update` (`update.py`) asks KiCad twice: a dry run for what would change, then an edit with the parts named that do. Whose update changes nets
  the answer does not say if no pin of it moves: more dry runs, one for each library symbol, find that out (`changing_nets`).
  The frame of a footprint's children is known to `board.in_board`/`from_board` only. Nets go by sheet and id
  (`schematic.sheet_key`): a sheet used twice has the same ids twice, and `Edit.updated` one item once for each use.
  `part(REF)` remembers only which id a reference has (`Document._known`) and reads that item anew at each call: no counter
  tells of changes in a schematic without a window. A part's own values are those of the
  default design variant, whichever is shown; jobs always get a variant's name, as KiCad's do not agree on what none means
  (`export.pick_variant`). `set` writes all units of a part, KiCad's API only the one.
  A KiCad without a window gets library tables of its own if the person's settings have none.
  Python environment: `uv.lock` there.
- Bindings: every install has those that fit it in `dist/NAME/python/kipy`, made by the build (`build/ctl/bindings.py`) from
  `kicad-python/kipy` and the messages of the tree built. `kc`, `bed.py` and `agent-loop/kicad/` take those of the KiCad they
  talk to; the generated files in `kicad-python/` itself serve only its own tests.
  - `route.py` (`kc route`) makes a plan on a copy, in a KiCad without a window: `boardio.py` writes the board as text for
    `bin/kicad-router` and lays the result; `pairs.py` has KiCad lay differential pairs (`--pairs`), with a way back: the router
    names the pair in the way, which is laid again elsewhere, until two rounds gain nothing. Nets of one length (`--match`) are
    laid first, 1 mm apart, and drawn out by KiCad's `MatchLengths`.
    Open nets with a zone that were not asked for: after the asked ones are laid, `room.py` looks for a place for a via with a straight
    track to each of their open pads near the new lines (`in_doubt`); for those without one the router says if there is a way
    (`shut_in`), now and as it was. On boards over `SMALL` it can't in time: there a pad without such a place before is left out.
    If the new lines closed some in, all is laid once more with these nets taking part, and their copper left away.
    Not from the start: that costs the others vias where nothing was wrong.
    `bundle.py` (`--bundle`): lines in the same order at both ends of a bus, laid first and side by side; `sideBySide` in `router.cpp`: each line as close as it
    goes along the one before it, so that none takes the gap another needs, then all as short as they go, then apart where there is room.
    Nets with a zone that nobody named: the router gets them only once their zone is cut (`cut_off`), without the places that were off the zone before (`were_apart`, `cut_only`), and
    of what it lays each piece goes again that the net holds without (`joins`).
    Equal pieces: KiCad takes any number at one place and no check tells. The router writes necks and last bits to pads once, where a line ends there, and
    nothing its input has; `boardio.once` does the same for what is read and laid, `BoardEdit._each_once` for edits.
    `--seconds` is a budget for all searches (`spent`, `until`): three quarters for the first, each later one half of what is left, KiCad's router the rest; the room for others' vias
    comes on top. Where that time goes: `agent-loop/routing/route_times.py`.
    `--from N`: what plan N laid goes in as `laid` lines, so does what the first search laid where it has to be done again for the room of others' vias: with
    `laid` and without `gentle` the router lays what is new past the rest if it can, and negotiates only for what is left, at the highest price from the start (at the
    low one of a new search all moves, and more was open in the end than before); if more is open in the end than in what it went on from, it gives that back.
    Last lines: KiCad's own router (`RouteConnection`, shove) is asked for each; what it pushed that is not of the plan takes all of it back.
    `mended`: pads that lost their fill, which our grid is too coarse to see, get a via before anything is judged.
    `--spare NET`: the filled copper of the net as it is, as `dear` lines in the snapshot; the router adds that to the price of a cell for all other nets.
    `--keep-off` puts real rule areas on the copy, so that router, KiCad's pairs and meanders and the rule check all go by them; the plan's edits have none.
    A rule area without `keepout_copper` holds for tracks and vias only (`ban` in `boardio.py`): zones fill it, in the router too.
    `fanout.py` (`kc fanout`): `plan` with other work on the copy. Pins go by numbers of their own, all at once to a ring round the part on another layer; the
    piece up to the first via is kept. Ground pins whose vias give way are led anew in the same search, or all stays as it was.
    Tracks from pin to pin of a net (`together`) come after the search, which doesn't know of them: narrower where something lies in the way (`join`), or the pin is led out by
    itself. What KiCad's check finds in the end goes back, pin by pin (`at_fault`).
    `current.py`: PROJECT.power.toml for `kc route`, read by `powerfile.py` of the kicad-physics skill beside this one (nothing is said without either): supplies
    of an ampere or more are spared; those without a zone are laid as wide as their amps want, if half of that is no wider than their smallest pad (the router's
    neck), else told as too thin; the plan's board is left as `after.kicad_pcb` for `kp power --board`.
    `steer.py`: `kc steer`: words into a file in the plan's directory that `hear` in `router.cpp` reads between two rounds; and what the router asks back (`now:`, `fight:`,
    `noway:`, `cuts:` in its log), as `kc route`'s progress tells it.
    `widen.py` (`kc widen`): `plan` with other work on the copy. `Room`'s things and `Rules` say what has to stay free, in a grid of 1 mm cells of its own (`Lines`), as `Room` looks through
    all entries each time. A piece between two bends slides (`_slide`: how far it may from each thing's corners, then `fits` holds the three pieces changed against all); then all get one step
    wider before any gets the next (`free`: the parts of a line that are clear at a width, exactly). What KiCad's check finds goes back, width first, then place (`back`: with who took the room).
    Who cut a zone's fill in two is worked out from the fills (`cutters`): which part of the net came off (`joined`), and beside which track a piece of that part and one of the rest lie that were one.
    KiCad's open line does not say: it joins the nearest items of both parts, and the gap that was shut may be centimetres away.
    Tracks keep their ids (`changed` in the plan): KiCad updates thousands in 0.2 s, but takes up to 3 ms to make one.
    `exits.py` (`kc exits`): `plan` likewise, on `widen.Lines`. `Pin`: a pad, the gaps to pads of other nets beside its long edges, its ends. A `Strand` is a row of KiCad's tracks, cut into
    `Line`s at pads and where something joins; `ways` lists ways from the pad's middle over its end back to a corner of the old line, cheapest first, `mend` takes the first that `hinders` has
    nothing against. All in rounds, as neighbours make room for each other. What KiCad's check finds goes back by strands, with whoever took the room (`home`).
    `lead_out` does all of it for the new tracks of `kc route` and `kc fanout` too, with one more rule check only if something lay in a gap; `boardio.as_laid` takes the pieces that then lie
    beside the grid at a pad for the grid's next lines. Nets that the router then leaves alone (`boardio.grid_steps`) are put back as they were, to the nm, unless
    something new has come too near to them: mended once more from the grid they would end some um elsewhere. A price on these gaps for the router (`dear` lines of net 0, 4 mm a mm) was
    tried on five boards: as many tracks in gaps as without, so there is none.
    `teardrops.py` (`kc teardrops`): `plan` likewise. A rule area named `no teardrops` keeps them out (`kept_out`), by its name alone: KiCad has no such setting.
    They are settings of vias and pads (`Spot`), and KiCad's teardrops, zones, are found back by their ids: that of the track XOR that of the
    pad, and 2 more for the second of a track across a pad. What the rule check finds goes back: the teardrop's own pad, else the nearest ones, twice as many in each round. The plan holds
    only the settings: `--apply` (`settled`) puts them on the pads as they are then. A pad is sent alone, in board coordinates; one of a part that isn't at a right angle with the whole part,
    as KiCad would round its place in the part's frame to another nm. In a window neither way is the slower: 5 s for 4200, most of it KiCad's own work on the teardrops, and the fill.
    `advice.py`: what the answer says beyond the lines: slots that new tracks cut into planes, the part most open lines end at.
    `swap.py` (`--swap`): which net takes which pad of a part. Vias for the pads of zones first, then all pads led out to a ring without a name, then the lines
    to any of these ends, or right to the pads if that is better, then all together; the router knows it as `swap NET FIRST LAST`.
    The copy's pads get the nets, and the rest goes on as always.
    `fitted` lays the router's grid through a BGA whose places for vias the usual one misses (45 degrees, odd pitches).
    The router keeps to its seconds (`stopAt` in `router.cpp`, looked at within each search): what is laid stays, a net whose turn did
    not come is `no-time`, tried again in the next round and told. A search that gets long looks back from its goal (`shutIn`): a pad
    that is shut in shows after some thousand cells, not after all of the board's.
    Vias are moved off pads with solder paste (`toll`) only after all is laid: from the start that cost lines on dense boards.
    No custom rule ends a plan: what the router can't go by is named and left to the DRC on the copy. Lines that may move, but don't fit
    the router's map as they lie (`unfit X Y`, off the grid without a place), are left alone,
    each told with its reason (`held`, `STAYS`). Where the new way tears a line that was whole, that is put back, and with it only
    what can't lie beside it (`in_the_way`, `cost`); what is open then gets one more search in the room that is left. `--apply` refuses a plan that leaves joined lines open, unless `--anyway`.
  - `apply.py` (`--apply`) sends a plan as one `ApplyEdits`. If the board's revision or the custom rules on disk are others by
    then, it is tried on a fresh copy first. A via that it takes up is sent as KiCad has it now if it is still the same
    (`what_it_is`): the plan's was read from a file, which lacks some of what KiCad keeps of one made through the API.
    Nets of the person's copper are compared too: a loose track takes the net of what
    crosses it, which no rule check sees.
  - `along.py`: the copper of a net as a graph; plain numbers in, no KiCad. How far two pads are from each other along it (`ways`; `kc place` too), the least copper all current
    between two parts goes through (`narrowest`: a maximum flow, with mm² of tracks, vias, spokes as limits; a filled area has none), from a pad to the next via through
    the copper of a side (`hole`, squares of 0.1 mm looked at as they are reached), rings of tracks (`rings`).
  - `mating.py`: which way a connector's mouth looks (shape, name, board edge: two must agree) and what stands before it, plain numbers; its distances are our
    judgement, at the top of the file. `plugs.py`: what a part is, its height (package name, or the points of its STEP file, some ms), what plugs into it, with
    sources; the freecad skill reads that table too (`agent_parts.py`), by its path. Both used by kicad-review, there for `kc place`.
  - `place.py` (`kc place`) likewise plans on a copy: `placeio.py` says what each part is for (`roles`) and writes the board for
    `bin/kicad-placer`; the best three tries are routed with `boardio.snapshot`, and the router chooses, never the placer's cost. Some tries mend the board as it
    lies (`mends` in placer.cpp); parts whose move was good for nothing by the router's result go back (`bound`). A part that
    lies far from the pin the netlist speaks for is asked about, not carried there (`roles`, `lying`). Where not all find room at their pins, crystals and
    first capacitors go before others (`Role.grave`), at the very end only: as a weight in the search it crossed lines and kept crystals farther off. Copper: only what serves nothing but parts that move goes
    (`taken_up`). Nets that parts beside the board join are one line for the placer (`seen_through`).
    If the parts and their lines need less than half of the board (`needed`), the rest is taken off the copy first (`cut_out`): fills, rule checks and the
    router's raster (`boardio.snapshot`, `window`) are then small. What each part is for is worked out before, with all parts there (`roles_on`, `elsewhere`).
    How far a part is from its pin along the copper: `placeio.copper_of` and `place.reached` (over `along.py`), for the board as it lies and for each routed try; what is too
    far that way costs a try too.
    What lies on a part's own place is forgiven when places are mended, as somebody put it there; not what KiCad's check calls an error of its copper with that of others
    (`shorts`, `leave` in the placer's text): such a part leaves whatever its lines gain. Places that no try betters are not routed again, and not drawn.
    Ground that tracks to come need (before edges of dense chips, on the way of pairs) costs parts: `placeio.dear_ground`, worked out with all of the board there.
  - `where.py` (`kc place --measure`, `--where PART`): no search and no copy, it reads the open board through `placeio.placement` (the placer's text). `Lie`: the parts on a raster, a
    big number of bits for each row, so that all free places of a shape come from a few shifts. The half perimeters of a group's lines are a term in x plus one in y, both convex
    (`best`): the best free place of each row is beside the lowest column. What stands at the edge has its places along the edge only (`edge`, `ways`). What no longer fits when moved
    as it lies is asked for again with less: `Place.how`. Bound parts and plugs are told apart from chips, never left out (`badly`).
  - `stepwise.py` (`kc place --apply N --steps`): the groups of a plan (`place.belonging`, by roles), their order, and the watch for what the person does between two of
    them. `back.json` in the plan's folder holds what takes back each step taken; what is left is worked out from it and the board (`place.rest`), nothing else is kept.
  - `children.py`: programs that `kc` starts for itself (placer, router, a copy's KiCad) are started by `start`, and run inside `end_with_us`: they end with it,
    however it ends. Every command runs in `end_by_signals`: a signal's handler takes no lock, as it may interrupt itself; a thread hangs up the requests to a
    KiCad after 1 s and ends us after 2, `tidies` called. An edit under way is noted for `undo` even so (`Steps.under_way`).
  - A request to a KiCad that has ended fails at once and says how it ended (`client_at`); what works for one without asking it looks after it (`children.all_there`).
  - `progress.at` says what a long command is at, on stderr every 20 s.
    A part without a courtyard takes the room of its body (`placeio.bodies`), which KiCad's check does not see. Plans have a
    directory of their own (`place.ROOT`). `placer.cpp`: annealing on straight lines (`State`), then with each net laid on a coarse raster
    (`Laid`); parts that belong alike to like chips share one place in the chip's frame (`Units`), so copies are exact by construction.
- `skills/kicad-physics/`: `kp impedance`, `kp drop`, `kp power`, `kp calc` (sums before layout, `calc.py`; its `narrow` is `kp drop --dt`),
  reading the board through `kc py scripts/kicad_physics/dump.py` (one JSON:
  stackup, nets, tracks, vias, pads with shapes and pin types, zones, Edge.Cuts lines). numpy, scipy, pyamg only; `uv.lock` there.
  - `field2d.py`: 2D quasi-static finite volumes on graded grids; values on 2-3 grids, Richardson. `board.py` cuts across tracks
    (exact edge crossings) into sections, laminate only inside the outline; the window grows with plane distance and span
    (25 mm where no plane spans), and a 2× window measures what is left.
    `impedance.py` decides what is checked and solves in a Pool; mends too, in the pool's forked processes (`BOARD`), each
    checked at the net's own sections. `report.py` words it; `picture.py` draws a PDF page by hand (no matplotlib) and has it made a PNG. An answer
    leaves a folder: PNGs (for `drop` one of the volts, one of the current), a page in Markdown, for `drop` all numbers as JSON (`drop.numbers`).
  - `drop.py`: sparse square cells, only where copper is; links from the copper crossing each face; cells holding a gap narrower
    than themselves are refined, else solved joined and cut (bounds); 4h, 2h, h, then h moved (½, ¼) cell, for the value and
    its error. Direct solve up to 1.5 M unknowns; beyond, and past two minutes, it stops unless `--long` (seeded pyamg).
    `Cells` are the copper of a net on one size of cells, `joined` its contacts and one factorisation for any number of currents; `refined` the
    search for cells that are fine enough, for `kp drop` (`one`) and `kp power` (`power.Net.at`) alike.
  - `kp power`: `PROJECT.power.toml` beside the project, never written by a program. `powerfile.py` (standard library only, as `sums.py` and `supplies.py`; for
    `kc route` and `kr` too) reads it, binds its names to the pads (`bind`: currents into and out of each net; `broken`, `questions`) and gives first widths (`needs`).
    `supplies.py`: what the netlist says: nets that look like supplies, the draft, protection diodes, chips that only pass current on.
    What parts pass current on to and no path has: `links`, `behind`, `gaps`, `fuses`; `power.beyond` sends a fuse's short, or 1 A, over it, `shorts` and `gap_words` word it.
    `netlist.py` (in `kc py`): the schematic in the form of `dump.py`, for a draft while the board lacks parts.
    `power.py`: a process for each net (`net_job`): all paths and cases as right-hand sides of one matrix; heat and vias are judged there, by `calc.narrow` and
    `calc.pulse`; drops are added up over a path's nets at the end. A via's worth is the rank-one question what its current would do without it (`alone`).
    `--board X.kicad_pcb` (all commands): a copy in a KiCad of its own.
- `skills/kicad-review/`: `kr`, a review for what ERC and DRC can't see; stdlib only, runs with the kicad skill's Python. `read.py` runs in `kc py` and gives
  the whole open design as one JSON (1 s; 20 to 40 s for 1500 parts); everything else works on that.
  - `design.py`: nets that are ground or a supply and their volts (from the name, only if it says one thing); a supply in pieces joined by
    0 ohm, beads or fuses is one (`rails`), but a pin tied to it that way is no piece; values, part numbers of the common R and C
    series. `words.py`: the text to read, each pin with what else is on its net. `library.py`: pins against KiCad's own symbol of the same name.
  - `checks.py`: each check yields faults (true by the design's data alone), odd things (the agent finds out) or numbers. Right or silent: when in doubt nothing.
    A new one needs a case with and one without the fault in `agent-loop/test_review.py`, and must be quiet or true on the demos.
    `two_in_one`: a line for each net that looks like two, by independent signs. Its worth is two rates, noise on sound designs and joined nets found (`test_review.py --joins`). Tried and left out, all noise: any two
    inputs of a chip on one net, a connector's pins, parts of one kind of which some keep two pins apart, two pull-ups, a resistor from supply to ground.
  - For what is printed, placed and soldered `read.py` works out per pad: mm² of copper and paste (margins of pad, footprint, board; paste openings of their own),
    the hole nearest to its mask opening, and for ground the nearest via **in the same piece of copper on its side** (a straight line crosses gaps in the fill).
    `ways`: from each pin to the capacitors on its net along the copper, by `kicad_agent/along.py` of the kicad skill (plain numbers, no KiCad needed): tracks by
    length, vias by depth, a filled area nothing if it is broad. `Design.way` says what counts of it: a plane only within 20 mm.
    `currents`: which parts a supply's current goes through in series is the netlist's word (`checks.carriers`); for each of their nets the narrowest copper and whether one via carries it all.
    Amperes are mostly not known, so the checks `thin` and `single` compare: with a fuse's rating, with the copper that the same current has on the part's other side, or the net elsewhere.
    `grounds`: the ground ends of small capacitors. `rings`: signals only, as supplies have second ways on purpose. Tried and left out: thin copper at pads under 1 mm (load switches,
    0 ohm: all noise), dead branches (the DRC tells every one), second tracks of supplies.
    `geometry.py` has the areas and distances. Custom rules are not asked. `screws`: the copper round each mounting hole. `plugging`: the connectors, by `mating.py`.
    `heat` of a pad (large, in the middle of its footprint): holes in and beside it, the filled areas they reach.
  - `pins.py`: pin table of a data sheet from `pdftotext -layout`: finds the pages by names that stand beside their number, takes the package's column by
    agreement. What it can't read it prints as it stands there, never as "agrees". `--typed` compares with a table the agent typed, word for word.
    No names as text: `unread` names the pages that speak of pins and hold large pictures.
  - `notes.py`: `PROJECT.review.toml` beside the project: what the person said, and what they accepted with a fingerprint of the parts it hangs on. Volts and amperes are
    `PROJECT.power.toml`'s, read by `powerfile.py` of kicad-physics (`carried`); `[supplies]` here counts for what that one doesn't say. Nets on its paths are `Design.judged`: `kp power` tells of their copper.
  - A net is told by its short name unless several sheets have one of it (`Design.name`); the keys for `kr accept` too.
  - `kr fetch` keeps sheets in `PROJECTDIR/.local/datasheets` (`PART.pdf`, `PART.txt`, `sources.tsv`: only added to, the last line for a file holds; what was asked for is in
    it, so a repeat needs no network). `.local/` gets a `.gitignore` of `*` only when kr makes it. All is fetched into a temporary folder first: a failure leaves nothing.
    `page.py`: `kr page`, pdftoppm's picture with a grid or a cut-out, PNG written with zlib.
  - Only `kr fetch`, `kr page` and `kr order NUMBER` work without a KiCad (and without a project). What goes out says what it is (`AGENT`), and a refusal is told, not got round.
    `kr order` asks skills/kicad-parts first, if it lies beside this one: nothing goes out for what that has.
- `skills/kicad-spice/`: `ks run|model|cut`, ngspice as a library, each run in a process of its own (`engine.py`): its return codes say nothing, so its text is judged (`FAULT`).
  `netlist.py` refuses what it would misread without a word. `study.py`: `*must` and `*vary` lines; runs with steps 1, 1/3, 1/10, 1/30 until two agree within 1 % of the swing,
  the worst value of a condition compared between the last two. `models.py`: one model cut out of a maker's file with what it calls for, LTspice's parts inside parts translated.
  Of 1500 sampled sub-circuits 71 % load as files, 84 % cut out; ngspice 42 and 47 alike, but without code models (`*.cm`) beside the library only half. KiCad's in our builds
  has none: `build/ngspice.sh` makes `dist/ngspice`, which is taken first.
  numpy, matplotlib; `uv.lock` there. Test: `agent-loop/test_spice.py`.
- `skills/kicad-parts/`: `kb find|show|check|cost|fetch`, parts JLCPCB can buy and assemble. Standard library only, no venv.
  - `data.py`: the community snapshot (CDFER/jlcpcb-parts-database; data without licence, so downloaded by the person into
    `~/.cache/kicad-parts`, never shipped or committed) and an index built from it once (a minute or two under load, 460 MB): numbers with
    units, FTS5 words. A quarter of the parts have no subcategory: it is read off the description.
  - `package.py`: package text against footprint name: yes, probable, unsure, no. Never yes on a name that says too little.
  - `check.py`: reads the design by `kc py read.py` (schematic, and the board's footprint fields, which can differ).
  - `cost.py`: dollars a board for several numbers of boards, a row for each order number, price step by the count over all its lines; what has no price is named.
  - `volts.py`: volts of nets by their names or `--volts`, joined through 0 Ohm, beads, fuses; name rules copied from the
    review skill's `design.py`.
  - Where the names don't settle a leadless package, `package.by_pads` compares pin count and size (pads, Fab outline;
    LGA by outline only, BGA by balls), `package.header` pin headers by rows, pins, pitch: probable at most.
  - The snapshot's stock is two to three months old, and it lacks parts that are on sale. `live.py` asks jlcpcb.com's part
    page for a few picked numbers only (`check --live-all`: all, before an order; `check --live`: ten, those not in the snapshot or short, then the lowest in stock, and
    it names the rest: a part with 4032 in the snapshot had 0 44 days later); `canPresaleNumber` there is taken as the stock. lcsc.com refuses programs but for its data
    sheet pages.
  - `KICAD_PARTS_DB`, `KICAD_PARTS_CACHE`, `KICAD_KC`. Test without KiCad or the real data: `agent-loop/test_parts.py`.
- `skills/kicad-render/`: `kv`, pictures of the open board or of a `.glb`, rendered in Blender (Cycles). Standard library only, no venv; Blender by `$KICAD_RENDER_BLENDER` or the PATH, never fetched.
  - `facts.py` (in `kc py`): what the GLB lacks (finish, not populated, places of parts) and a key of the board's text, its variant, the 3D models' files and the KiCad: `kc export glb` runs only when that
    is another (kept in `$TMPDIR/kicad-render/`). A given `.glb` is held against the `.kicad_pcb` near it: older is told.
  - `glb.py` joins the faces that a stock KiCad writes one by one. `looks.py` (colours to materials) and `views.py` (camera) are plain numbers; `scene.py` runs in Blender.
  - Parts without a 3D model are told by reference (`tell`), never replaced, nor their paths corrected: that is the author's work (user, 30 Dec).
  - Parts have no names of materials in a GLB: the colours of KiCad's library are a table (`LIBRARY`), other metals are guessed by colour and told by reference.
  - The solder mask is painted opaque from a picture of the copper under it, rendered first (`copper_map`). Its colour in the GLB is sRGB numbers taken for linear, a fifth darker if from the stackup.
  - Board and shadow are two pictures, laid over each other. What was tried and why it is so: `references/look.md`. Test: `agent-loop/test_render.py`.
- `skills/freecad/`: the FreeCAD skill. `scripts/fc` (standard library only) talks to `addon/AgentBridge`, a FreeCAD add-on that
  `fc install` links into the user Mod directory FreeCAD itself names (26.3: `~/.local/share/FreeCAD/v26-3/Mod`).
  - `agent_bridge.py`: Unix socket `$TMPDIR/freecad-agent/<pid>.sock`; requests reach the GUI thread by a queued Qt signal.
    An edit is `openTransaction` .. `commitTransaction`, dropped on an exception, a dialog the code opened (closed by a
    watchdog) or a new error; validity is checked only for what the edit recomputed. Edits wait ("busy") for the person:
    mouse held, menu, modal dialog, edit mode, task panel, their open step (`App.getActiveTransaction`), a recompute.
    Reads wait only for a recompute: 26.3 recomputes F5 on a worker thread that stops at each signal for the GUI thread.
  - A document observer numbers every change with who made it (agent, person, disk); recompute outputs don't count.
    Files are polled every 2 s: changed on disk is told (status bar, event), a save over it on the status bar and
    report view (no window). Op `save` (`fc save`) works in a FreeCAD `fc start` started (env `FC_AGENT_STARTED`), in
    the person's only with `asked`; it clears the window's modified mark, which `fc stop` goes by.
  - `agent_case.py`: building blocks for cases from `fc board`'s facts (`scripts/board_facts.py`, run by `kc py`):
    Board and Params sheets, sketches on origin planes with formula offsets, rectangles and circles as formulas, and the
    edge plan: every part at an edge, what it is (`agent_parts.py`: kinds and the mating plugs' sizes, from the kicad skill's `plugs.py`),
    opening or why not. Plan and facts stay on BoardModel for the check. `references/case_example.py` puts them
    together for any board (holes, or corner clamps without them; the board as a plug sticking out).
  - `agent_checks.py`: `verdict` (print, put together, hold, use; one line, problems, doubts grouped by kind; exit 1 in
    `fc check`), from interference, `screws` (standoff, pilot, lid hole on each hole's axis, measured from where
    BoardModel now is), plug fit and reach, buttons and LEDs, parts without a model near the case, walls (morphological
    opening of horizontal and vertical sections), overhangs. Sheet aliases are not in `PropertiesList`: `getCellFromAlias`.
  - Parts KiCad marks "do not populate" are in the facts (`dnp`); `case.board` drops them.
  - `agent_pic.py`: own scene and camera, `SoQtOffscreenRenderer` (Coin's own needs GLX, which Xvfb lacks).
  - An edit's answer: volume and solids per body before and after, with warnings for big losses.
  - FreeCAD is not patched: a trial found nothing a patch would earn (`references/sharp-edges.md`, the add-on's rules).
- `agent-loop/freecad/`: its tests, in containers on the build host (`ctl/fcbox`), with a README.
- `agent-loop/`: test beds and tests, with a README. `test_skill.py` is the skill's end-to-end test, on KiCad's demos.
- `docs/api-wishlist.md`: what the skill lacks in KiCad's API, by how much it would help.

`private/notes.md` (ignored): where the test boards and the build host are. This repository is public: nothing about
them goes into it.

## Facts established

- KiCad under Xvfb: `TMPDIR` gives an instance its own API socket
  (`$TMPDIR/kicad/api.sock`, path under about 100 characters), `KICAD_CONFIG_HOME` and
  `XDG_DATA_HOME` its own settings. Reading the selection takes 1.3 ms.
- `/ide`, client 2.1.358, a running session (`agent-loop/ide_reconnect.py`): on a lost connection it retries the same `ws://127.0.0.1:PORT`
  5 times, 1, 2, 4, 8 s apart (last try ~15 s after the loss), then gives up for good: not at the next prompt, not with `autoConnectIde`
  or CLAUDE_CODE_AUTO_CONNECT_IDE (those act only at start; `--ide` too), and a new lock or another port is never looked at. Each try
  reads `<port>.lock` again: a new token is taken up; no lock at all, a lock with a dead pid: the old token is used. At the start a
  lock needs a live `pid`, `authToken`, and a `workspaceFolders` entry equal to or above the cwd; two matching IDEs: no auto connect.
- `/ide`: Claude Code passes `selection_changed`'s `text` to the model as it is, whatever
  the file type, and shows "N lines selected" by the `selection` range. Of the server's
  tools the model sees only `getDiagnostics` and `executeCode`. `at_mentioned` puts
  `@file#L2` in the prompt and the client reads that from disk.
- This machine: Ubuntu 24.04, 16 threads, 62 GB (a full-width KiCad build with
  debug information ran out of memory), docker works.
- Xvnc: agent input through XTEST leaves the user's own pointer alone; the viewer can come and
  go. `tigervncconfig -set AcceptPointerEvents=0` / `AcceptKeyEvents=0` shuts the user out at
  run time (the second needs `-AllowOverride` at the start; a failure shows only on stderr).
- A client's commit belongs to the connection that began it, and is dropped when that closes: keep one connection for it.
- Eeschema: nets read right after an edit may be missing. `RecalculateConnections( nullptr, NO_CLEANUP )` first; "no net" is
  not "not connected".
- Current bindings give a footprint's children in the footprint's own frame. One sent back alone
  is read in board coordinates: update the whole footprint, or fetch the item by its id first.
- `kicad-python/kicad/{api,cmake}` are links to `../../kicad/`: the bindings are generated from
  our protocol files. git does not show them; a fresh clone needs them made again.
- File formats: a document in any older format than the build writes is either converted when
  it is opened or opened read-only: the user is asked, an API client passes the choice
  (default read-only; an agent converts only when the user said yes). Upstream raises the
  format several times a month. `SaveDocument` without edits writes nothing.
- `build/build.sh <tree> <name>` gives an install in `dist/<name>` (280 MB); on the remote host a one-file
  change takes about a minute, all of it 11. KiCad's settings directory is `11.0` now. The
  container builds wxWidgets 3.4 itself: upstream no longer compiles with Ubuntu's 3.2. GTK, GL
  and `libwebkit2gtk-4.1-0` come from the machine it runs on, all else is bundled.
  `wxCHECK2( x, continue )` does not skip in wx 3.4.0: patched in our image, and by a header on `schedit` for other builds.
- A zone's file has no word for "inherited" pad connections: `ZONE::SetPadConnection` makes thermal reliefs of it, as the reader does. A state that only KiCad's
  memory has shows as fills that differ between the open KiCad and kicad-cli (check `zones`).
- Library footprints: the `Footprint` that GetItemsFromLibrary gives and SaveLibraryItem takes carries what a board keeps in
  `FootprintInstance` (fields, attributes, overrides...); its items keep the file's identifiers. Saved again it is the file
  KiCad writes, but for rectangle corners and net tie spaces. `kicad-cli api-server` loads both kifaces at the start, so
  every library request has a handler; it refuses documents of another project while anything is open (CloseAllDocuments).
- All stock footprint libraries take 1.4 GB in memory, the symbols 1.1. A KiCad without a window loads all of a kind only for
  `kc lib` without a library name. The library adapter is shared, but statics are one per kiface: what uses them must be virtual.
- Updates from the libraries (branch `library`, `UpdateSymbolsFromLibrary`, `UpdateFootprintsFromLibrary`) run the code of KiCad's own dialogs:
  `SYMBOL_LIBRARY_UPDATER`, taken out of `DIALOG_CHANGE_SYMBOLS`, and `BOARD::ExchangeFootprint`, split into preparing the new footprint
  and putting it there, so that a dry run touches nothing. A field was edited if its text is not that of the schematic's own copy of the library
  symbol; a board has no such copy, so its clearance overrides stay and are told.
  What becomes of nets is known only from doing it: a dry run does it and takes it back (`tryEdit`), and reads the nets by pads in every design variant.
  Whether symbols differ is decided by what a file would hold (`LIB_SYMBOL::IsSameInFile`): `LIB_SYMBOL::Compare`, and so ERC, the dialogs and
  `SCH_SCREEN::Append`, are blind to names of pins and to pins joined by jumpers.
- A sheet keeps one copy of each library symbol for all symbols that use it. Exchange, undo and revert take all symbols concerned off the
  sheet before the first comes back; else that one finds the other version in use and gets its own under a new name (`lib_name "R_1"`).
  Its copies of the alternate symbols of design variants go with the images of the symbols (`SCH_SYMBOL::ReplacedVariantSymbols`).
- A symbol has one instance per sheet path: what adds one to a sheet in our code must give it one on every path of that sheet
  (`AddOtherPlacements`, `MoveInstancesIntoSheet`), or the other uses of the sheet don't list it.
