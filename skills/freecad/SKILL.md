---
name: freecad
description: >-
  Work on a FreeCAD model together with a person, live, in the FreeCAD they have open: see what they selected, show
  them things, look at the model from any side or in section, edit with one undo step per change and take it back,
  check a design (interference, openings, walls, overhangs), and build cases around KiCad boards that follow the board
  when it changes. Use for any task on a FreeCAD document (.FCStd), and when the person says "this face", "the
  selected sketch" or the like about one. Also works with a FreeCAD nobody watches.
---

# FreeCAD, together with a person

One command, `scripts/fc` in this directory (Python 3, nothing to install). It talks to the person's FreeCAD through the
AgentBridge add-on (`addon/`), which FreeCAD loads at its start. Where `fc` stands below, write its absolute path.
`fc --help` tells the rest. First time on a machine, or "no FreeCAD answers": [references/setup.md](references/setup.md).

Units are mm and degrees; z is up. Objects go by their internal name (`Pad001`), elements as `Body.Pocket.Face7`.

## Rules

1. **The open document is the truth.** Never write an `.FCStd` yourself or with another program while it is open.
   Edit through `fc edit`. If that can't do something, say so and ask the person.
2. **Saving is the person's.** Edits stay in the open document; FreeCAD saves when the person does. Don't save their
   document unless they asked. `fc save` refuses in their FreeCAD; when they tell you to save (or to save under a new name),
   `fc save --asked [PATH]`. A FreeCAD you started yourself (`fc start`) you save yourself: `fc save PATH`, then `fc save`.
3. **The person works at the same time.** Read again before each edit, make small edits with a message that says what
   they do (it is the name in their Undo menu), and change only what was asked for. "busy: ..." means they are at
   work (dragging, a sketch or dialog open, a recompute running): `fc` waits; if it keeps saying so, tell them what
   you wait for. "changed": they changed what your edit relied on; read again and decide anew.
4. **Sketches go on planes, not on faces.** Put every sketch on the body's origin planes (or a datum plane) with its
   offset as a formula, and every dimension as a formula over spreadsheet aliases. A sketch on a face of a solid loses
   its place when an earlier change alters that face's topology (FreeCAD 26.3's topological naming). `fc audit` lists
   the sketches that hang on faces; when you find the person's, tell them and offer `lib.to_plane`; do not move them unasked.
5. **Look and check after each edit.** `fc look` and view the picture; for a case also `fc check`. A model can be valid
   and wrong: a pocket that removes nothing is no error to FreeCAD. A case that looks wrong is wrong.
6. **Don't set what already is.** Setting a property to its value still opens a step and empties the person's redo
   list: use `lib.set_if(obj, 'Length', 12)` where a value may already be right.

## Start

    fc status        # which FreeCADs answer, their documents, busy or not
    fc start         # only for work nobody watches: a FreeCAD on a virtual display; fc save PATH, fc stop ends it

## See

    fc selection             # what the person means by "this": faces, edges, sketches, in words, with the feature that made them
    fc show Body.Pocket.Face7 "this wall?"   # select it for them and put a marker there, outside the document
                                             # (a face that is not there any more: one line, exit 2)
    fc look                  # a PNG of the visible model from iso; prints its path: view the file
    fc look Base Lid --side left             # front back left right top bottom iso iso2, or a direction x,y,z
    fc look Base --section y=-114.6          # cut at a plane, looking at the cut; cut faces filled
    fc look Base --labels all                # visible faces named (Face7), as the agent's code calls them
    fc audit                 # sketches and datums that hang on faces of solids (see rule 4)
    fc events                # what the person (and other programs, on disk) did since you last asked

The person's view is never moved: pictures come from the agent's own camera.

## Edit

Python on standard input. `doc` is the active document (`-d NAME` for another). `out` comes back as JSON. Also at hand:
`App`, `Gui`, `Part`, `Sketcher`, `lib` (selection, pointing, audit, `to_plane`, `set_if`), `pic` (pictures), `case`
(building blocks for cases), `checks`.

    fc read <<'EOF'
    out['params'] = {a: doc.Params.get(a) for a in ('wall', 'gap')}
    EOF
    fc edit "Wall 2.5 mm" --relies-on Params <<'EOF'
    doc.Params.set(doc.Params.getCellFromAlias('wall'), '2.5')
    EOF
    fc undo                  # takes back your last edit, if it is still the last step and the person did nothing since

An edit is one undo step, sent whole and recomputed: an exception, a dialog your code opens (it is closed again at once), or
a feature the recompute leaves in error drops all of it and says why. Time limits: a read 30 s, an edit 120 s (`--limit S`
for more); past it the code is stopped ("stopped"), an edit rolled back. The person's FreeCAD stands still while your
code runs: keep requests short. One long FreeCAD operation (a boolean, a recompute) can't be cut short: "stopping".
`--allow-errors` keeps a broken feature: only when you say so to the person.

The answer says what you made, removed and changed (`touched`), how each body's volume and number of solids changed
(`bodies`), and what others did since your last request (`others_since`). `warnings` stand out: a body that lost more
than a third of its volume, or fell apart into several solids. Read them: "ok" means FreeCAD had no error, not that the
model is what you meant.

`--relies-on A,B`: the objects your edit was thought out on (what you read before it). If the person changed one of
them since your last request, the edit is refused ("changed", with what they did): read again and decide anew. Name
the spreadsheet (`Params`) when you computed a value from its cells.

- [references/modelling.md](references/modelling.md): parametric models a person can go on with: spreadsheets,
  sketches on planes, formulas, holes, fillets, what breaks. Read it before the first modelling edit
- [references/case.md](references/case.md): a case around a KiCad board, from `fc board` to the checks, and how it
  follows the board when it changes
- [references/sharp-edges.md](references/sharp-edges.md): read when FreeCAD does something odd

## Check and hand over

    fc check Base Lid --flip Lid             # can it be printed, put together and used? (Lid printed upside down)
    fc look ...                              # the pictures you show the person

`fc check` answers in a few lines: READY, "ready, with N doubts", or NOT READY (exit 1); the problems, with the parts
by name ("Lid cuts into J2 and J3 at H1 (4.4 mm3)", "H102: the pilot hole is 1.4 mm off the board's hole"); the doubts
grouped by kind. A doubt is what the person has to do or know (LEDs under the lid, a part without a 3D model close to
the case, a plug size that is typical): pass each on. `--verbose`: each doubt alone, and what is fine. On a document
without a board it checks what it can (solids, walls, overhangs) and says what it did not. `--json` gives the
measurements instead. Report what the checks found, also what was there before you. Export (STEP, STL) only when asked:
`Part.export([doc.Base], '/path/base.step')` or `Mesh.export(...)` in `fc read`.
