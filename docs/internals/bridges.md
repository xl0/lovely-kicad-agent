# The bridges: KiCad and FreeCAD

## An edit beside a person

The open document is the only truth. The agent never writes project files. An edit is a block of Python; everything in it is collected and sent as one request at the end:

```python
with pcb.edit('SD_CMD: its way out first', clean=True) as e:
    e.unroute('/UART_MOD_TX')
    v = e.via((145.12, 95.72), net='/SD_CMD', diameter=.45, drill=.25)
    e.track('XA1.62', v, width=.127)
```
```
board: SD_CMD: its way out first
  - 24 tracks and vias of /UART_MOD_TX
  + via /SD_CMD at 145.12,95.72
  + track /SD_CMD F.Cu 0.127: 145.33,96.45 - 145.12,95.72
```

![An edit carries what it relies on; KiCad refuses it if the person has changed that](images/edit.svg)

What this is in harness terms:

- **Optimistic concurrency.** `ApplyEdits` carries the items as the agent read them. KiCad compares them with the document as it is and refuses the whole edit if one differs. No locks, no merge.
  The agent reads again and decides anew. It is the same idea as a file-edit tool that wants the old string.
- **One edit, one undo step, with a name.** The person's Ctrl+Z takes it back. `kc undo` does too, but only as long as the person has done nothing after it.
- **`clean=True`: checked before it is sent.** Tracks, vias and parts are held against KiCad's own rule table in `kc`, before anything goes out. Whatever speaks against the edit refuses all of it, with
  reasons. So a wrong guess costs one call and no cleaning up. Without it the edit is made and the same findings come as lines with `!`.
- **"Meanwhile" lines.** Each answer begins with what others did since this agent's last call (`GetChangesSince`): `meanwhile, in the board: the person did 'Move'`. It is how the
  model learns that its last edit was undone, without asking.
- **The person goes first.** While they drag, draw or type, an edit waits up to ten seconds, then the agent gets "busy" and why. Reading always works.
- **Selection as context.** With `/ide`, Claude Code gets the selection with each message, as from a code editor: what it is, where in mm, and the path of a picture of what the person sees. Elsewhere the agent runs `kc selection`.
- **Several agents** have names (`KC_AGENT=routing`). They see each other's edits in the same lines, under these names.

This needs a KiCad of our own: [a branch](https://github.com/xl0/kicad-source-mirror/tree/lovely-kicad-2026-12-31-83bc97c545) with the requests above, files saved and read again by themselves, and rule checks that leave the person's markers
alone. The file format is KiCad 11's.

### Two ways it is used

- **A KiCad with a window:** the person's. Small edits, seen at once.
- **A KiCad without a window** (`kc start`): for projects nobody has open, and for all planning. It has no undo, and nothing reaches the disk before `kc save`. While these pages were made, a `kc stop --discard` lost a
  placement that was not saved. As plans are files, `kc place --apply 1`, `2`, `3` had it back in seconds.

## FreeCAD

![An add-on takes Python over a local socket; the case takes its numbers from the board](images/freecad.svg)

FreeCAD is not patched. An add-on opens a Unix socket, `fc` sends Python that runs in FreeCAD's GUI thread. The contract is the same (one named undo step, all or nothing, refusal if the person changed what the
edit relied on), but the failure modes differ, and so do the answers:

- **FreeCAD hardly ever says that something is wrong.** A pocket that removes nothing is a success for it. So the answer to every edit is what happened to each body:

      Base: 47665.6 -> 52216.2 mm3 (+10 %), 1 -> 1 solids
      Lid:  62010.5 -> 68891.5 mm3 (+11 %), 1 -> 1 solids

  A body that lost a third of itself or fell in two gets a warning. For the model that replaces the glance at the screen.
- **The code blocks the window.** So 30 s for reading and 120 s for an edit, then it is rolled back. One long operation in the geometry kernel can't be stopped.
- **The model has to last.** The agent is asked for sizes in a spreadsheet and formulas in sketches, not numbers in code: the next change, by whomever, is then one cell.
- **The board is an input.** `fc board` takes outline, holes, parts and what stands at the edges from the open KiCad, as `facts.json` beside the 3D model. The openings of a case take their positions from there, so
  a connector that moves takes its opening along when the board is fetched again.
- **`fc check` is the rule check that FreeCAD lacks:** wall thickness, overhangs, screws on one axis, room for the plugs, lights hidden under a lid. It answers "ready, with 4 doubts" and names them. Nothing has been
  printed yet: it is geometry only.
