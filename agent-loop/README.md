# Test beds and tests

Nothing here opens a window on the user's display, but `bed.py watch`: only when the user asked for it.
`P` below is `skills/kicad/.venv/bin/python`. What a script can do beyond this: its first lines, or `--help`.

## Everything at once

    agent-loop/all.sh [--here] DIST SOURCE [LOGS] [SUITE...]     # dist/lovely-kicad and the tree it was built from
    agent-loop/all.sh DIST SOURCE LOGS parts render              # these suites only; -slow: all but that one
    agent-loop/all.sh DIST SOURCE LOGS --changed                 # those that concern what differs from master

- With `build/host`, on the build host: each part in a container, 20 side by side, 4 to 10 minutes; it waits while two builds run there.
  A FAIL line as soon as a part fails, its words in `LOGS/SUITE/PART.log`. "lost the server": start it again (`build/README.md`).
  `--here`: on this machine, on a copy of the build, 15 to 30 minutes.
- It runs the skills and tests **as last committed**. For uncommitted ones put this before it:
  `TREE=$(GIT_INDEX_FILE=/tmp/idx sh -c 'git read-tree HEAD && git add FILES... && git write-tree')`.
- `--changed` goes by the table `concern` in all.sh: a path that has no row there, and another KiCad than `dist/lovely-kicad`, mean all.
  A new test file gets a row.
- One command in such a container: `RUN='$python agent-loop/X.py "$build" ...' agent-loop/all.sh DIST SOURCE LOGS`.
- What fails now and then, eight times at once: `RUN='agent-loop/many.sh 8 $python agent-loop/routing/test_route.py --part between_pads'`.

| Suite | What | Files |
|---|---|---|
| `check` | is this KiCad safe to work with: nothing lost or changed unasked, undo, refusals, libraries, memory, focus | `kicad/check.py` |
| `slow` | a client beside a person who has a tool, menu or dialog in use (`window-busy-*`). Goes by the clock: a failure may be the host's | `kicad/busy.py` |
| `edits`, `edits-window` | `ApplyEdits`, without a window and beside a person | `kicad/transactions*.py` |
| `live` | an agent beside a person: undo from both sides, jobs, refills, a KiCad that is behind | `live_test.py` |
| `files` | files that change under an open KiCad, autosave, conflicts, `kill -9`, opening | `files_test.py`, `files/` |
| `ide` | `/ide` with the real `claude` and a mock of its API | `ide_client_test.py` |
| `skill` | `kc` from end to end; wires; fills; `room.py` and `clean` against the DRC; the router alone | `test_skill.py`, `test_wires.py`, `test_fills.py`, `routing/` |
| `sheets` | a redraw over sheets | `test_sheets.py` |
| `route`, `place` | `kc route`, `fanout`, `widen`, `exits`, `teardrops`, `place` | `routing/`, `placement/` |
| `physics`, `review`, `parts`, `spice`, `render` | the other skills | `test_NAME.py` |

Not in it, as they take long or only measure: see "By hand". `freecad/` has a README of its own.

## bed.py: KiCad on a virtual display

    agent-loop/bed.py up path/to/x.kicad_pro --name N       # scratch copy, own X display, settings and API socket; both editors open
    bed.py run N skills/kicad/scripts/kc -p COPY status     # COPY: the project `up` printed
    bed.py shot N out.png "PCB Editor"
    bed.py click N 700 500 --window PCB;  bed.py key N ctrl+z --window PCB;  bed.py drag N 300 300 900 700 --window Schematic
    bed.py film N start out.mp4;  bed.py film N stop
    bed.py down N
    bed.py list;  bed.py watch NAME [--view-only]           # the beds that are up; a viewer on the user's display: only if they asked

- A person can watch and take part. While the agent does something of several steps the screen says so and their input is ignored:
  `with bed.control('why'):`, or `bed.py control N WHY CMD...`. It comes back by itself, also if the program dies.
- The copy has the project's `.git`, and is converted to the running KiCad's format (`--keep-format`: not).
- Only the stock libraries that the project uses are set up; `--all-libraries` takes 3.5 GB.
- Edits stay unsaved until something saves them, which most tests count on. `KICAD_BED_AUTOSAVE=1`: KiCad saves by itself, as for the user.
- `KICAD_AGENT_PREFIX`: which KiCad (default `dist/lovely-kicad`), for all tests. `KICAD_BEDS`: where beds live; keep that path short.
- Needs `tigervnc-standalone-server tigervnc-common tigervnc-viewer openbox ffmpeg python3-xlib python3-pil`.
- `test_bed.py PROJECT.kicad_pro`: a person and an agent in one bed, 10 s. In `all.sh` with `--here` only: the
  test image has no viewer. So run it by hand after a change to `bed.py` or `bed_control.py`.

## kicad/: is this KiCad safe to work with?

    agent-loop/kicad/check.py [--build dist/NAME] [--only drops zones] [--skip window-busy-] [--project ~/some/board] [--list]
    agent-loop/kicad/transactions.py [NAME...]               # ApplyEdits; `windows`: beside a person

After every merge, rebase or change to commits, undo or saving. On KiCad's demos, or scratch copies of any project.

- `headless.py`, `windows.py`: without and with windows. `changes.py` has the edits that both drop and undo: a new kind of edit goes
  there, one method, named in `ALL`. `everything.py` makes a board and a schematic with nearly all that the file format has.
- `busy.py`: every tool, by mouse and keys, on and begun. A new tool: a row in `TOOLS`. What a move ends in is judged by where the part
  belongs, not by what came of it at leisure. `--check table` only prints what KiCad answers.
- `focus.py`: each request beside a window of another program. A new kind of request goes into `requests_of`.
- `race.py`, `drawing.py`: a client and a person on one board at once; what is drawn and can be clicked after an edit.
- `memory.py`: what stays in memory. `library_update*.py`: updates from libraries; `small.py` writes projects of a few parts as text.
- `zone_priority.py`: fails on a build with upstream's fix for issue 25366, which is not wanted.
- Compare by `contents()`, not by the saved file: a save skips a board that is not marked modified.
- Without windows most checks run under glibc's heap checks: use of freed memory shows as a KiCad that died.
- To trace tools without a new build: `KICAD_ENABLE_WXTRACE=1 WXTRACE=KICAD_TOOL_STACK`, into the bed's `kicad.log`.

## Tests of the skills

- `test_skill.py [--gui|--headless|--dialog] [--out DIR]`: step by step on copies of demos, about 3 minutes, a picture of each step in DIR.
  In the end `kc undo` takes all back: the documents must be what they were.
- `test_wires.py [--seeds 1:300]`, `test_sheets.py --only random --demo video --seeds 1:300`: random work, the circuit before and after is the judge.
  After a change to how wires or sheets are drawn run some hundred seeds by hand.
- `test_fills.py [headless|window|steps|random|random-window] [--teardrops]`: does `kc` know when zones are filled, and do undo and redo bring back
  the board to the byte?
- `test_physics.py [--part NAME]` (with that skill's Python): against exact formulas, measurements and sums by hand, 45 s. `--demo`: through `kc`.
- `test_review.py`: each check on a small design with the fault and without, 1 s. `--demo`: twelve demos; a new finding there is either true and
  goes into `FOUND`, or a false alarm. `--keep DIR` leaves each design's JSON to try checks on. `--joins N FILE.json...`: how well
  joined nets are found. How well an agent reviews this doesn't tell: that takes boards with faults that somebody else put in.
- `test_parts.py`: on invented parts. Never put rows of the real database into a test: its data has no licence.
- `test_spice.py` (with that skill's Python), 20 s. `test_render.py [--blender]`: after a change to `scene.py` look at real pictures, large.

## files/

    P agent-loop/files_test.py dist/NAME --source TREE [--only NAME,...] [--jobs 3] [--keep]
    agent-loop/files/random_runs.py dist/NAME [--seed 1] [--runs 8] [--take 3,8]

`scenarios.py` has the scenarios, each in a bed of its own, `driver.py` what drives them, `preload.c` makes reads of a file fail and finds KiCad's buttons.
No text put in by either side may be missing from both the files and the local history. `all.sh` takes the short ones, all take 25 minutes.
`random_runs.py`: the same dangers in random order; a failure prints the command that repeats it, and `--take` with ever fewer steps finds the cause.

## By hand

- `P history_test.py dist/NAME [--minutes 10] [--kills 6]`: the local history of a large board under constant edits; no state may be missing.
- `kicad_cli_tests.sh [INSTALL] [pytest arguments]`: KiCad's own command line tests, here, 3 to 4 minutes. After a rebase.
- `qa_cmake_check.py MERGED_TREE BASE_TREE`: source lists of KiCad's tests that a merge left wrong.
- `memory_test.py PROJECT.kicad_pro [--window] [--work move,move-fill,drc:5]`: what KiCad takes in memory and what each kind of work adds;
  `files/heapnames.py` says who holds it, by function. Gigabytes on a large board: on the build host, by `RUN=`.
- `speed/speed.py run OUT.json`, then `table BEFORE.json AFTER.json`: seconds, CPU and memory of the everyday commands on three demos.
- `speed/lag.py run OUT.json BOARD.kicad_pro`, then `table`: how long the person's window stands still while an agent works. To judge by: none
  over 0.5 s in ordinary edits, none over 0.1 s in reads. Measure before and after at the same time.
- `P ide_picture_cost.py dist/NAME PROJECT.kicad_pro`: what a picture for an agent costs the person.
- `power_demos.py [--out DIR] [--jobs N] [NAME...]`: `kp power` on KiCad's demos with made-up amps: does it crash, how long does it take.
- `routing/README.md`, `placement/README.md`: comparing ways to route and to place.
- `one_kicad.sh [-t MINUTES] COMMAND...`: runs COMMAND when no other KiCad without a window runs on this machine.

## remote_review.sh: what can be computed for a review, on the build host

    agent-loop/remote_review.sh https://HOST/REPO.git COMMIT FOLDER OUT [--drops FILE]

For a board in a public repository. FOLDER has the `.kicad_pro`, OUT is a new directory here. `kr read`, DRC, ERC, impedance, voltage drops, plots
and 3D pictures, side by side; read `OUT/index.md` first: failed steps, then a line for each. "ran" means that a step did its work,
not that the board is right.

- A line of FILE for each `kp drop`: `5V --source U2.6 --load J8.1,J8.2=0.5   # < 50 mV`. A return in GND is a line of its own.
- Only FOLDER is fetched, in a container of its own; the steps run without a network, and nothing of the repository is run. Libraries and
  models outside FOLDER are missing then: the index names them.
- It takes `dist/lovely-kicad` and the skills of `master`; `SKILLS=TREE-ISH` for others. Exit code 1: a step failed; 2: nothing was computed.
- The host's part: `build/ctl/review.sh`, `review_clone.sh`; the steps: `review_steps.py`.
