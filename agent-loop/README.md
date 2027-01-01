# Test beds and tests

Nothing here opens a window on the user's display, but `bed.py watch`: only when the user asked for it.

## Everything at once

    agent-loop/all.sh [--here] dist/lovely-kicad kicad-lovely [LOGS] [SUITE...]     # before a merged branch is published

The suites below; one line for each, logs in LOGS. It runs the tests as last committed, not the working copy: that has checks for
faults which only an agent's own build has fixed. So commit a check with its fix. To try uncommitted tests:
`TREE=$(GIT_INDEX_FILE=/tmp/idx sh -c 'git read-tree HEAD && git add FILES... && git write-tree')` before it.
With `build/host`, on the build host: every check, test, scenario and demo in a container of its own, 20 side by side, 4 to 10
minutes, and it waits while two builds run there; a FAIL line as soon as a part fails, `LOGS/SUITE/PART.log`. "lost the server"
if the connection goes: start it again (`build/README.md` has how). `--here`: on this machine, on a copy of the build, three
suites at a time, 15 to 30 minutes.
One command instead of the suites, in such a container: `RUN='$python agent-loop/X.py "$build" ...' agent-loop/all.sh BUILD SOURCE LOGS`.
What fails now and then, eight times at once: `RUN='agent-loop/many.sh 8 $python agent-loop/routing/test_route.py --part between_pads'`, the words of each in `LOGS/run/it/run/K.txt`.

## kicad_cli_tests.sh: KiCad's own command line tests

    agent-loop/kicad_cli_tests.sh [INSTALL] [pytest arguments]     # default dist/lovely-kicad; here, 3 to 4 minutes

`qa/tests/cli` of kicad-lovely (`SOURCE=` another tree) with the suite's own settings and libraries, from a copy. Don't set
`KICAD_CONFIG_HOME` for the suite by hand: it then sets up neither, and ERC reports 8 libraries missing. Not part of `all.sh`.

## remote_review.sh: what can be computed for a review, on the build host

    agent-loop/remote_review.sh https://HOST/REPO.git COMMIT FOLDER OUT [--drops FILE]

For a board in a public repository: nothing is computed on this machine. FOLDER is the one with the `.kicad_pro`, COMMIT a whole
hash or a branch, OUT a new directory here. Read `OUT/index.md` first: failed steps, then the commit, versions and a line for each step.

- What runs, side by side on 16 CPUs: `kr read` (`review/`), `kc drc --parity` and `kc erc` (`log/`), `kp impedance` for what the
  classes ask and for every net (`impedance/`), `kp drop` (`drops/`), the copper layers (`plots/`), 3D from six sides (`3d/`).
- FILE has a line for each `kp drop`, with what is wanted: `5V --source U2.6 --load J8.1,J8.2=0.5   # < 50 mV`. The index says whether
  it holds. A return in GND is a line of its own: source at the load's ground pins, load at the supply's. Add the two yourself.
- "ran" means that a step did its work, not that the board is right. Exit code 1: a step failed; 2: nothing was computed.
- Only FOLDER is fetched, without credentials, in a container of its own; the steps run in another without a network. Nothing of the
  repository is run. Libraries and 3D models outside FOLDER are missing then: the index names them.
- One review at a time, but it doesn't wait for the tests' slots. Containers and clone go at the end, after Ctrl-C at once, and after a
  lost connection within two minutes.
- It takes KiCad from `dist/lovely-kicad` and the skills of `master`; `SKILLS=TREE-ISH` for others.

The host's part is `build/ctl/review.sh` and `review_clone.sh`; the steps are in `review_steps.py`; `store.sh` is shared with `all.sh`.

## Watching an agent work

    agent-loop/bed.py list               # the beds that are up
    agent-loop/bed.py watch NAME         # a viewer on your display; --view-only to only look
    (close the viewer whenever you like: the bed goes on)

You can click and type in it too. While the agent does something of several steps the screen says so and your input is
ignored; it comes back by itself, also if the agent's program dies.

## bed.py: KiCad on a virtual display

    bed.py up path/to/x.kicad_pro --name N       # scratch copy, own X display, settings and API socket; both editors open
    bed.py run N skills/kicad/scripts/kc -p COPY status     # COPY: the project `up` printed
    bed.py shot N out.png "PCB Editor"
    bed.py click N 700 500 --window PCB;  bed.py key N ctrl+z --window PCB
    bed.py drag N 300 300 900 700 --window Schematic        # with the button down: a selection box, or something moved
    bed.py film N start out.mp4;  bed.py film N stop
    bed.py down N

`bed.py --help` has all of it. Any number at once; `up` takes 3 to 7 s.
- The copy has the project's `.git` (a worktree's is left out: git there would work on the real index). KiCad's local
  history is on, and starts empty.
- The copy is converted to the running KiCad's file format, so git shows that as a change; `--keep-format` leaves it, to see
  what KiCad does with an older project (it opens it read-only, or asks).
- Only the stock libraries the project uses are set up; `--all-libraries` costs 36 s of processor time and 3.5 GB.
- A script that points in several steps holds the control: `with bed.control('why'):`, or `bed.py control N WHY CMD...`.
- Needs `sudo apt install tigervnc-standalone-server tigervnc-common tigervnc-viewer openbox ffmpeg python3-xlib python3-pil`.
- Edits stay unsaved until something saves them, which most tests count on. `KICAD_BED_AUTOSAVE=1`, for any of the tests below
  too: KiCad saves them by itself, as it does for the user.
- `KICAD_AGENT_PREFIX`: which KiCad (default `dist/lovely-kicad`). `KICAD_BEDS`: where beds live; keep the path short, a socket's
  name may have about 100 characters.

`bed_control.py` is the process that holds the control and draws the agent's pointer and the sign.

## kicad/: is this KiCad safe to work with?

    agent-loop/kicad/check.py                                # everything on dist/lovely-kicad, side by side, about 10 minutes
    agent-loop/kicad/check.py --build dist/NAME --only drops zones
    agent-loop/kicad/check.py --project ~/some/board         # any project, on a scratch copy; --project again for more
    agent-loop/kicad/check.py --list
    agent-loop/kicad/transactions.py                         # ApplyEdits, without a window, 12 minutes; `windows`: beside a person, 14 minutes

The times of `transactions.py` are those of one KiCad on a quiet machine; beside other suites count on 17 minutes each. `loads`, which
opens every demo, is 9 of the 12 minutes: 3 for `jetson-agx-thor-baseboard` and nearly 3 for `vme-wren`.

Run it after every merge, rebase or change to commits, undo or saving. It uses KiCad's demos, ends with 1 if something
failed, and opens no window on your display.
- `headless.py`: without windows. Everything sent back as read must save to the same bytes, parts at odd angles and on the
  back too; commits that are dropped; refused requests, also in the middle of
  a commit; zones, stackup, generators, symbols, libraries, damaged files, `sch upgrade`. Footprints of every kind (stock
  ones, the project's, those of the board with nearly everything) read and saved to a library: the file KiCad writes itself.
  Each library request as the first after the start; documents of another project; a new project, sheet and library.
- `windows.py`: in beds. Several edits as one undo step; reads and writes under a dialog; requests during a DRC; OpenGL in
  use; editors, those of the libraries too, opened, closed and closed by force with edits in them; a footprint the editor
  holds unsaved changes to is not saved over; a new sheet on a new file, undone and redone by the person.
  `window-copies`, and `copies` without a window: a copy leaves the files of the project as they were, to the time stamp.
- `memory.py` (checks `library-memory`, `window-library-memory`): what the footprint libraries cost, counted per footprint in the
  tables: updates of the board without a window load only the libraries they name, and there is never a second copy. And a library
  that another program changes is still read again.
- `library_update.py` (checks `library-update-*`, `window-library-update`): a library of complex_hierarchy changes after its parts were placed. What
  an update tells beforehand, what it does and what it leaves alone; ERC, DRC and nets before and after; undo byte for byte.
  `library_update_small.py` has the cases that hurt, on projects of a few parts that `small.py` writes as text: use that for a design just so.
- `focus.py` (checks `window-focus-*`): each kind of request, one by one, beside a window of another program: KiCad's windows stay
  where they are, and the keyboard and the pointer the person's; what they do themselves still raises. Alone, `focus.py --desk follow`
  prints a table of what disturbs what. A new kind of request goes into `requests_of`. Also files that another program writes,
  `untouched` (keys in an editor that an agent opened and nobody has clicked in) and `activity` (the line in the status bar).
- `zone_priority.py` (check `zone-priority`, or alone: `zone_priority.py dist/NAME`): overlapping zones of one net, the lower
  one must fill what the higher leaves open. A build with the fix for 25366, which is not wanted, fails it.
- What the tools do can be traced without a new build: `KICAD_ENABLE_WXTRACE=1 WXTRACE=KICAD_TOOL_STACK`, into the bed's `kicad.log`.
- `busy.py` (checks `window-busy-*`): what a client can do while the person has a tool, a menu or a dialog in the editor. Every tool, by
  mouse and keys, in two states: on, with nothing begun (edits go in, the tool stays on), and begun (edits are refused with the
  tool's name and the way out, reads go in). `drawn`: what is drawn after an edit under the tool is what it would have been.
  `late`: KiCad's process is stopped while the person clicks and goes on, with and without an edit, or goes on while the
  button is down again, or while the pointer comes to the place and rests there: clicks must land where they were made.
  `quick`: quick hands on a KiCad that is at work, such as a click just after `m`, or Escape in a drag: as at leisure.
  `symbol-editor`: a pin moved by quick keys; a lost step shows on a desktop rather than on the build host.
  What a move ends in is judged by where the part belongs, not by what came of it at leisure: a fault that is always there passes that.
  `slow`: drags, boxes, moves by key and clicks while KiCad gets a quarter of its time (stopped 60 of every 80 ms) or stands: they count in full. No loaded
  machine needed; `--times 10` for how often of 10. `waits`: an edit
  lets the person's hand go first. `box`: what is begun while a selection box is open. `chance`: random order under heap checks. `busy.py --check table --build dist/X` only prints what KiCad answers. A new tool: a row in `TOOLS`.
- `race.py`: a person and a client at work on the same board, in beds and under heap checks: a commit that is to end while
  the person moves something, the point editor's handles, tools on nested groups. `chance` makes random edits of groups and
  their members from a seed, `intact` says what is wrong with a board's groups.
- `drawing.py`: what a client changes is drawn and can be clicked where it is, also if it was selected. Compares pictures of
  the canvas; `Canvas` turns places on the board into places on the screen.
- The bindings are those of the build, in its `python/`. `KICAD_PYTHON=DIR` takes others.
- Compare with `contents()` (get_as_string), not with the saved file: a save skips a board that is not marked modified.
- `everything.py`: puts together one board and one schematic with nearly everything the file format has, from KiCad's own
  test files and a few items of ours. `every-item-everything` sends all of it back unchanged and prints how many items of
  which kind there were and which words of the format are not covered. `everything.py board|schematic FILE` writes one.
- `changes.py`: the edits in one commit that both drop and undo. A new kind of edit goes there: one method, named in `ALL`.
- `dist/upstream` fails all but `unchanged`, `copies`: where a request is ours it says so ("no handler available").
- Without windows most checks run under glibc's heap checks: use of freed memory shows as a KiCad that died.

## Tests

    agent-loop/test_skill.py [--gui | --headless | --dialog] [--out DIR] [--film]

The skill step by step on scratch copies of KiCad demos (pic_programmer; complex_hierarchy, whose one sheet is used
twice), about 3 minutes. In a bed the person takes part (selects, turns a part, presses ctrl+z), and each step is undone at the
end with `kc undo`: the documents must then be what they were before it, and the files untouched. Without a window: library
tables, saving, renaming nets, sync, older formats; on cm5_minima (6 layers) what new tracks and vias come too near to, places for vias.
`--dialog`, a minute: a KiCad that stands at a question while it starts, or does nothing at all: what `kc` says of it, and that another project's start doesn't wait for it; and a
KiCad with a window ended by `kc stop --asked`. Pictures of every step in DIR. Four KiCads at once, three with `--headless`, one with `--gui`; needs nothing but `kicad/demos` and the stock libraries. For KiCads that have all of `lovely-kicad`.

    agent-loop/test_wires.py [--only cases|random|moves] [--seeds 1:300]

What wires, labels and stubs of the skill join and what is said of it, on an empty sheet, a minute. `random`: resistors, labels and wires at random; the circuit is
the judge: what was asked for is joined, and nothing else unless the answer says so. `moves`: a part with stubs, branches
and labels at random is moved with what hangs on it: no wire's end may be left loose. After a change to `_lead`, `_carried`, `_hanging` or `circuit.Joined`, or to KiCad's `SCH_WIRE_ROUTER`, some hundred seeds.

    agent-loop/test_sheets.py [--only demo|random|bed] [--out DIR]
    agent-loop/test_sheets.py --only random --demo video --seeds 1:300

A redraw over sheets with the skill, 3 minutes. `demo`: tiny_tapeout, one crowded sheet with 198 global labels, to six sheets with sheet pins: ids, the circuit,
ERC, and what the board keeps. `bed`: the same in a window, undone and done again by the person. `random`: parts or areas picked at random go to a new
sheet, and the circuit before and after is the judge; what is refused must say why. After a change to `sheets.py` run some hundred seeds by hand, on several demos.

    skills/kicad-physics/.venv/bin/python agent-loop/test_physics.py [--demo] [--part NAME[:K]] [--jobs N]

skills/kicad-physics against known answers, in parts run side by side (`SIDE_BY_SIDE` in the file; all.sh's suite `physics`
runs each in a container): the field solver against exact formulas, the board check on synthetic boards, `kp drop` against
closed forms, `kp calc` against others' examples and measurements, an independent review's cases with its own expected values (`review-*`), the command's answers to bad input
(`use`), `kp power` against sums by hand on an invented motor board (`power`, `power-file`). About 45 s on 8 to 24 CPUs, a minute on 4 (the thermal-relief cases are the longest). `--demo` also runs both commands
through `kc` on a copy of cm5_minima in a KiCad without a window, a minute.

    agent-loop/power_demos.py [--out DIR] [--jobs N] [NAME...]

`kp power` on KiCad's demos, each with its own draft, as it is and with made-up amps: does it crash, how long does it take. On the build host:
`RUN='python3 agent-loop/power_demos.py --jobs 2 --out /logs/run/demos' agent-loop/all.sh ...`.

    skills/kicad/.venv/bin/python agent-loop/test_review.py [--demo [NAME...]]

What the script of skills/kicad-review decides, 1 s: every check on a small design with the fault and on the same without it, part numbers, pin
tables. `--keep DIR` leaves each demo's JSON of `read.py` (all.sh does, in its logs): try a check on them without a KiCad. `--demo`, a minute, in a KiCad without a window: `kr read` of twelve demos against the netlist of kicad-cli, an unsaved edit it must see, and
the faults it tells there; in one of them (tiny_tapeout) faults of assembly are written into the file and must be found. Each of those was looked at by hand (`FOUND`): a new one is either true and goes in the list, or a false alarm.
`--joins N FILE.json...` (from `--keep`, or `kr read --json`) tells how well nets joined by mistake are found: what is told of the design as it is, then how often a line names the net when two are joined,
N times two of all, N times two at one part; `blind`: where ERC is silent too. 60 joins take a minute, with 1300 nets ten. On 17 sound designs, 31 Dec 2026: 15 lines in 4400 nets, one of them a fault (wrong
pin names in a symbol of openair-max); found 89 % at one part, 33 % of any two. openair-max and whisper-cam's carrier were kept out while it was made (5 lines, 94 %, 21 %): keep others out before tuning it.
A new check needs a case with the fault and one without. How well an agent reviews with the skill this doesn't tell: that takes boards with faults
somebody else has put in, and fresh agents.

    agent-loop/one_kicad.sh [-t MINUTES] COMMAND...

For KiCads without a window on a machine that others work on: waits until none runs, then runs COMMAND (`kc start`, what is to be done, `kc stop`) and
keeps its turn until that has ended. It ends a KiCad that COMMAND left behind, never another's. It helps only as far as all go through it:
the KiCads of those who don't are waited for, but may start in the middle.

    agent-loop/test_fills.py [headless|window|steps|random|random-window ...] [--demo DEMO] [--seeds 1:3] [--teardrops]

Does `kc` know when zones are filled (fills.py)? After each kind of change, by a client, by the person, on disk, it must look again; a script that fills once
at its end, or is killed before it, must leave the board as one that fills after each block. `steps`: in a window, undo and redo of all or some of its blocks, by `kc`
and by the person, bring back the board to the byte; and `kc drc`, on a copy, says what a check in the window does. 2 to 4 minutes each. `--teardrops`: steps and random on a copy whose pads
and vias all have teardrops (`with_teardrops` writes them into the text of any board).

    agent-loop/test_bed.py PROJECT.kicad_pro [OUT_DIR]

A person and an agent in one bed at the same time, 10 s. The person is a viewer inside a second bed.

    skills/kicad/.venv/bin/python agent-loop/live_test.py dist/live --source kicad-live [--only NAME,...] [--keep]

An agent beside a person in an open KiCad: undo from both sides, who made the unsaved changes (or KiCad on opening), undo by
the ids of updates and fills, keys after a job, jobs on the open document, copper after net renames and splits and under new parts, zones refilled
in a commit, a commit saved and then dropped, a server stopped during a check, highlighting, what the editor shows, answers
while KiCad is behind or minimised. On copies of KiCad's demos, about 8 minutes; tests named `w_*` open a bed, one at a time.
`--source` is the tree the build was made from, for its protocol; the default is `kicad`. On `dist/upstream`,
`--only rename_nets_headless` shows the fault: the plain rename passes, the one with pads changing sides fails.

    skills/kicad/.venv/bin/python agent-loop/files_test.py dist/files --source kicad-files [--only NAME,...] [--jobs 3] [--keep]

Files that change under an open KiCad, and edits it saves by itself: git checkouts, conflicts, damaged and read-only files, a
full disk, two KiCads on one project, `kill -9`, older formats, dialogs that hold a load up. No text put in by either side may
be missing from both the files and the local history. `files/scenarios.py` has the scenarios, each in a bed of its own on a
copy of a demo, `files/driver.py` what drives them, `files/preload.c` reads KiCad's info bars, finds its buttons and makes
reads of a file fail, all or from the Nth on. A line per scenario, with all it checked if it failed; `--keep` leaves logs and
pictures. About 25 minutes with `--jobs 4`, `all.sh` takes the short ones; `times_large` only when named.
Needs a C compiler and protoc.

    agent-loop/files/random_runs.py PREFIX [--seed 1] [--runs 8] [--take 3,8] [--without page,view]

The same dangers in random order: edits by hand and by API in one or two KiCads, other programs writing, `kill -9`, and is any
edit lost? A seed decides every step before KiCad starts. A failure prints the lost marks, the steps, and the command that
repeats it; `--take` with ever fewer steps finds the cause. About 2 minutes a run, 3 at a time.

    python3 agent-loop/files/same_bytes.py OLD_PREFIX NEW_PREFIX DIRECTORY... [--jobs 6]

Do two builds write the same files? Every board, sheet, footprint and symbol library below the directories is saved by OLD, then
that by both, and the bytes compared. Works on copies. Drawing sheets are left out, kicad-cli can't save them.

    python3 agent-loop/files/same_netlists.py OLD_PREFIX NEW_PREFIX DIRECTORY... [--jobs 4]

Do two builds find the same nets? Compares the exported netlists of every project below the directories: for merges.

    skills/kicad/.venv/bin/python agent-loop/ide_client_test.py dist/ide PROJECT.kicad_pro [--only manager|pictures|standalone|diagnostics|switched_off|restart|demo]
        [--canvas software|opengl|vulkan] [--keep]

KiCad's `/ide` server with the real `claude` client: what reaches the model. Prints the texts and times, saves the pictures;
3 to 5 minutes, or run its parts side by side. `restart` ends KiCad and starts it again: the client must come back by itself. `pictures`: what KiCad tells by itself of
the place of a selection, and its picture: named with this selection only, there for 20 more, drawn only with a client and while the hand rests. `demo` checks awkward names, variants and
sheets used twice on a spoiled copy of complex_hierarchy. A mock stands in for the API. Needs Xvfb, openbox, protoc, ImageMagick and `claude`.

    skills/kicad/.venv/bin/python agent-loop/ide_picture_cost.py dist/NAME PROJECT.kicad_pro [--sides 1000,700] [--out DIR]

What a picture for an agent costs the person, by area and pixels, and what KiCad reckoned before it drew one by itself. For quiet numbers on the build host,
by `RUN`; the numbers in `common/api/ide_tool.cpp` come from pic_programmer, video, One-Air-Max, vme-wren and jetson-agx-thor-baseboard.

    taskset -c 0-3 python3 agent-loop/ide_reconnect.py same|token|port|nolock|pid|two [--down 1,10,60] [--start flag|env|config|none] [--watch 40]
    taskset -c 0-3 python3 agent-loop/ide_reconnect.py lock ok deadpid nopid otherfolder parentfolder childfolder nofolders badtoken notoken second

Does a running `claude` come back to an /ide server that went away? A fake WebSocket IDE (stdlib + `websockets`), the real client in a private
config dir and HOME, the mock API; no KiCad. One line a run, logs in /tmp/iderXXXX (debug.log has the client's `MCP server "ide"` lines). Findings: CODE.md.

### history_test.py: the local history of a large board under constant edits

    skills/kicad/.venv/bin/python agent-loop/history_test.py dist/NAME [--minutes 10] [--kills 6] [--no-close]

A board of 12 MB, an edit every 5 s, each saved and put into the history: CPU time, memory and the size of the history by the minute; then
KiCad killed while it packs, and a project closed with a history over its limit. No state may be missing. Not in `all.sh`: it takes a
quarter of an hour. Memory differs with the number of CPUs: measure it on a large machine.

### memory_test.py: what KiCad takes in memory, and what each kind of work adds

    agent-loop/memory_test.py PROJECT.kicad_pro [--window] [--libraries] [--work move,move-fill,drc:5] [--times 50] [--batches 4] [--out DIR]
    agent-loop/files/heapnames.py NAME DIR/ACCOUNT [--less DIR/ACCOUNT] [--least 20] [--flat]     # who holds it, by function, for dist/NAME

One line after opening each editor, then one after each batch: resident size, what is in use on the heap, what is free there, KB in use for each time. Read, move a part
or lay tracks with and without a fill, fill, save, checks, pictures, sync, undo: `WORK` in the script. Growth in use has an owner: heapnames.py tells it, from samples of
call stacks (`files/heapprof.c`, preloaded). Growth of the resident size alone is freed memory that malloc keeps.
`--pings`: another client asks all the time, and the line says how long the answers took. Where KiCad calls `malloc_trim` the line says how often, how long, and how long
the main thread waited for memory meanwhile; `HEAP_NO_TRIM=1` leaves it out, to see what it is worth.
On a large board it takes gigabytes: on the build host, with `RUN=` of all.sh. The checks `memory-given-back`, `window-undo-fills`, `window-undo-fills-dropped` and `window-undo-limit` (`max_undo_items`) hold what was mended. `window-undo-rings` and `window-undone-fill`: the rings of vias and pads after undo and redo of fills, in the file and in the picture. `window-undo-teardrops`: teardrops likewise, and none left behind beside its successor.
Whisper-cam's array (14 MB, 790 parts), window, stock libraries: 4.2 GB when opened, of which 1.4 GB are the stock footprints and 1.0 GB the symbols; without a window 0.5 GB.

## After a merge of KiCad branches

    python3 agent-loop/qa_cmake_check.py MERGED_TREE BASE_TREE

Source lists in `qa/**/CMakeLists.txt` that a merge left with an entry twice or one for a file that is not there, only those
BASE_TREE (the tree merged into, or `git archive` of it) does not have already.
## test_spice.py: the SPICE skill

    skills/kicad-spice/.venv/bin/python agent-loop/test_spice.py        # 20 s, no KiCad

The skill's examples against sums done another way (formulas, equations stepped by ourselves), and netlists that ngspice misreads without a word. ngspice with its
code models comes from `build/ngspice.sh`.

## test_parts.py: the parts skill

    python3 agent-loop/test_parts.py

`kb` on a tiny database of invented parts and an invented design: no KiCad, no download, no network. Never put rows of the
real database into a test: its data has no licence. `kb check --design FILE.json` (what `read.py` writes) checks a design
without KiCad.

## test_render.py: the pictures skill

    python3 agent-loop/test_render.py                # finding Blender, colours to materials, the camera, old and split GLBs, the command line
    KICAD_RENDER_BLENDER=... python3 agent-loop/test_render.py --blender        # and two tiny pictures on the graphics card, 12 s

Whether a picture is good no test tells: after a change to `scene.py` render a small board, a large one and one with missing 3D models, and look at each, large.

## freecad/

The tests of `skills/freecad`, with FreeCAD in containers on the build host: `freecad/README.md`.

## speed/: how long `kc` takes

    agent-loop/speed/speed.py run before.json;  (change something)  agent-loop/speed/speed.py run after.json
    agent-loop/speed/speed.py table before.json after.json

The everyday commands on a small, a middle and a large demo, on the build host: seconds, CPU of `kc` and of KiCad, memory, and
whether the answers are the same. Without a window unless `--window`: as a person has KiCad, which answers small requests
in a tenth of the time. `--tree` measures another working copy, `--build` another KiCad, `--ops read,edit --demos small` some of it.

`speed/lag.py` asks the other question: for how long does the person's window stand still while an agent works in it?

    agent-loop/speed/lag.py run before.json some/board.kicad_pro;  ...  agent-loop/speed/lag.py run after.json some/board.kicad_pro --build dist/NAME
    agent-loop/speed/lag.py table before.json after.json

In a bed that saves by itself a hand moves the pointer over the board all the time, while `kc` reads, edits, checks: each wait over 0.1 s, by step and by what
KiCad was asked for then. To judge by: none over 0.5 s in ordinary edits, none over 0.1 s in reads. Measure before and after at the same time, on `--cpus` of
their own, as the host has other work. `LAG_SAID=1` prints what the commands say, `LAG_LOG=1` KiCad's own log.

## routing/

A router outside KiCad, jobs beside a person, and what compares ways to route: `routing/README.md`.

## placement/

Places for parts: the test of `kc place`, and a lab that compares placements by routing them: `placement/README.md`.
