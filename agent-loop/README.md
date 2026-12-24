# Test beds and tests

Nothing here opens a window on the user's display, but `bed.py watch`: only when the user asked for it.

## Everything at once

    agent-loop/all.sh dist/next kicad-next [LOGS] [SUITE...]     # before a merged branch is published

The suites below on a copy of the build, two at a time, about 15 minutes; one line for each, logs in LOGS. It runs the tests as last
committed, not the working copy: that has checks for faults which only an agent's own build has fixed. So commit a check with its fix.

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
- `KICAD_AGENT_PREFIX`: which KiCad (default `dist/next`). `KICAD_BEDS`: where beds live; keep the path short, a socket's
  name may have about 100 characters.

`bed_control.py` is the process that holds the control and draws the agent's pointer and the sign.

## kicad/: is this KiCad safe to work with?

    agent-loop/kicad/check.py                                # everything on dist/next, side by side, 3 to 4 minutes
    agent-loop/kicad/check.py --build dist/NAME --only drops --only zones
    agent-loop/kicad/check.py --project ~/some/board         # any project, on a scratch copy; --project again for more
    agent-loop/kicad/check.py --list

Run it after every merge, rebase or change to commits, undo or saving. It uses KiCad's demos, ends with 1 if something
failed, and opens no window on your display.
- `headless.py`: without windows. Everything sent back as read must save to the same bytes, parts at odd angles and on the
  back too; commits that are dropped; refused requests, also in the middle of
  a commit; zones, stackup, generators, symbols, libraries, damaged files, `sch upgrade`.
- `windows.py`: in beds. Several edits as one undo step; reads and writes under a dialog; requests during a DRC; OpenGL in
  use; editors, those of the libraries too, opened, closed and closed by force with edits in them.
- The bindings are those of the build, in its `python/`. `KICAD_PYTHON=DIR` takes others.
- Compare with `contents()` (get_as_string), not with the saved file: a save skips a board that is not marked modified.
- `everything.py`: puts together one board and one schematic with nearly everything the file format has, from KiCad's own
  test files and a few items of ours. `every-item-everything` sends all of it back unchanged and prints how many items of
  which kind there were and which words of the format are not covered. `everything.py board|schematic FILE` writes one.
- `changes.py`: the edits in one commit that both drop and undo. A new kind of edit goes there: one method, named in `ALL`.
- `dist/upstream` fails all but `unchanged`, `copies`: where a request is ours it says so ("no handler available").
- Without windows most checks run under glibc's heap checks: use of freed memory shows as a KiCad that died.

## Tests

    agent-loop/test_skill.py [--gui | --headless] [--out DIR] [--film]

The skill step by step on scratch copies of two KiCad demos (pic_programmer; complex_hierarchy, whose one sheet is used
twice), about 2 minutes. In a bed the person takes part (selects, turns a part, presses ctrl+z), and each step is undone at the
end with `kc undo`: the documents must then be what they were before it, and the files untouched. Without a window: library
tables, saving, renaming nets, sync, older formats. Pictures of every step in DIR. Three KiCads at once, two with `--headless`,
one with `--gui`; needs nothing but `kicad/demos` and the stock libraries. For KiCads that have all of `next`.

    agent-loop/test_bed.py PROJECT.kicad_pro [OUT_DIR]

A person and an agent in one bed at the same time, 10 s. The person is a viewer inside a second bed.

    skills/kicad/.venv/bin/python agent-loop/live_test.py dist/live --source kicad-live [--only NAME,...] [--keep]

An agent beside a person in an open KiCad: undo from both sides, who made the unsaved changes (or KiCad on opening), undo by
the ids of updates and fills, keys after a job, jobs on the open document, copper after net renames and splits, zones refilled
in a commit, a commit saved and then dropped, a server stopped during a check, highlighting, what the editor shows, answers
while KiCad is behind or minimised. On copies of KiCad's demos, about 8 minutes; tests named `w_*` open a bed, one at a time.
`--source` is the tree the build was made from, for its protocol; the default is `kicad`. On `dist/upstream`,
`--only rename_nets_headless` shows the fault: the plain rename passes, the one with pads changing sides fails.

    skills/kicad/.venv/bin/python agent-loop/ide_client_test.py dist/ide PROJECT.kicad_pro [--only manager|standalone|diagnostics|switched_off|demo]
        [--canvas software|opengl|vulkan] [--keep]

KiCad's `/ide` server with the real `claude` client: what reaches the model. Prints the texts and times, saves the pictures;
3 to 5 minutes, or run its parts side by side. `demo` checks awkward names, variants and
sheets used twice on a spoiled copy of complex_hierarchy. A mock stands in for the API. Needs Xvfb, openbox, protoc, ImageMagick and `claude`.
