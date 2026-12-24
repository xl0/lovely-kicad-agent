# Test beds and tests

Nothing here opens a window on the user's display, but `bed.py watch`: only when the user asked for it.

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
- `KICAD_AGENT_PREFIX`: which KiCad (default `dist/agent`). `KICAD_BEDS`: where beds live; keep the path short, a socket's
  name may have about 100 characters.

`bed_control.py` is the process that holds the control and draws the agent's pointer and the sign.

## Tests

    agent-loop/test_skill.py [--gui | --headless] [--out DIR] [--film]

The skill step by step on scratch copies of two KiCad demos (pic_programmer; complex_hierarchy, whose one sheet is used
twice), about 1 to 2 minutes. In a bed each step is undone at the end with the editor's own undo, and the documents must
then be what they were before it. Without a window: library tables, saving, renaming nets, sync, older formats. Pictures of every
step in DIR. Three KiCads at once; needs nothing but `kicad/demos` and the stock libraries.

    agent-loop/test_bed.py PROJECT.kicad_pro [OUT_DIR]

A person and an agent in one bed at the same time, 10 s. The person is a viewer inside a second bed.

    agent-loop/ide_client_test.py dist/ide PROJECT.kicad_pro [--only manager|standalone|diagnostics|switched_off]

KiCad's `/ide` server with the real `claude` client: what reaches the model. A mock stands in for the API. Needs pynng,
protobuf, Xvfb, openbox, protoc, ImageMagick and `claude`.
