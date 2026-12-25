# FreeCAD: tests of skills/freecad

FreeCAD 26.3 (the official AppImage, checked by sha256) runs in containers on the build host, never here. Each
container has its own X display; the person is played by real input through xdotool (double-clicks in the tree,
OK and Cancel, middle-button drags, ctrl+z, F5) or by code that FreeCAD's event loop runs later (`as_person`, only
with `FC_AGENT_TESTS=1`).

    agent-loop/freecad/boards.sh DIR            # here: the boards, from KiCad's demos through kc and `fc board`
    agent-loop/freecad/ctl/fcbox setup          # once per host: the AppImage, extracted, and the image
    agent-loop/freecad/ctl/fcbox sync DIR       # skills/freecad, these tests and the boards to the host
    agent-loop/freecad/ctl/fcbox up 1           # container lovely-freecad-1: FreeCAD with the add-on, as `fc install` puts it
    agent-loop/freecad/ctl/fcbox x 1 python3 tests/test_case.py
    agent-loop/freecad/ctl/fcbox fetch 1 OUT    # box 1's /out (its own) and the pictures fc look left in it
    agent-loop/freecad/ctl/fcbox restart 1;  fcbox down 1

`FCBOX_HOST` names the host (else `build/host`); `FREECAD_CPUS` the CPUs (default 104-119: keep within those `build/cpus`
names, at most 40). Each box has its own `/out`; `sync` adds boards and never deletes others'. The containers have no
network. The tests print a line per check and end with exit code 1 if one failed. The add-on stops a request past its
time limit or when its client goes away; only a FreeCAD stuck inside C++ needs `fcbox restart`.

| Test | What | About |
|---|---|---|
| `test_way_in.py` | edits wait while the person drags, edits a sketch, has a dialog or task panel open, or recomputes; reads go on | 1 min |
| `test_undo.py` | one edit one undo step, all or nothing, the person's changes noticed, `set_if`, the agent's own undo | 1 min |
| `test_rules.py` | reads wait during F5 on the worker thread (and so don't stall it); a dialog the agent opens is closed; a file changed on disk is told, saving over it is told without a window; op save refused in the person's FreeCAD unless asked | 2 min |
| `test_limits.py` | time limits: an endless read and edit stopped (the edit rolled back, undo list as before), a client that goes away, a long C++ call | 1 min |
| `test_selection.py` | clicks described in words, pointing, the audit of sketches on faces, `to_plane` | 1 min |
| `test_pictures.py` | sides, sections, labels; the person's camera stays | 1 min |
| `test_naming.py` | the minimal case of a face losing its name (corner radius 6, then wall 1.6): refused, the breach found by the checks, gone on planes | 1 min |
| `naming_v2.py` | not a test of ours: exit 0 if a FreeCAD keeps that face (26.3 does not; for when upstream's V2 naming is released) | 1 min |
| `test_case.py` | the example case for pic_programmer, checks, pictures, the board changed in KiCad brought in with one edit; the same recipe on royalblue54L_feather | 5 min |
| `test_cases.py [NAME..]` | the recipe on stickhub, cm5_minima, openair-max, royalblue54L_feather, each judged by the check (what it must say is in the test) | 6 min |
| `test_review.py` | one check per fault a reviewer found (edit warnings, check on a non-case, true hole depth and first feature, status, undo words, plug that does not pass, pillar through a part; buttons only a pen reaches, a window that misses, a thin wall named by its opening) | 5 min |
| `test_breaks.py [NAME..]` | eight breaks of the cm5 case `fc check` must call NOT READY with the right problem: pilot hole off, standoffs gone, board moved, pilot as wide as the screw, lid screw hole off, floor and lid top 0.3 mm, opening narrower than the plug | 6 min |
| `test_plugs.py` | plugs modelled at the table's size go through every opening of three cases to their socket; negative control: openings as narrow as the socket stop them | 3 min |
| `test_ready.py` | a case where READY is right (feather, headers not fitted, button plungers, the lid as high as J4 needs); pictures closed, open, with plugs | 2 min |
| `test_params.py` | twenty parameter changes in a row, each against a fresh build | 15 min |
| `test_cli.py` | `fc` itself, with `fc start` on xvfb-run; `fc show` on a stale face, `fc save`, `fc stop` with and without unsaved changes | 1 min |
| `test_settings.py` | the settings setup.md recommends: `MODE=set` writes them, restart, then it tries Revit navigation, undo depth, the task panel beside the view | 1 min |
| `test_stress.py [S]` | agent and person in random order for S seconds (default 300): no crash, a valid part at the end | 5 min |

`time_report.py` times each part of `checks.report` on the example case (a tool, not a test).
