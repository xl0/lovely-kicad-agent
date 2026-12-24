# Sharp edges of KiCad's API

`sch`, `pcb` and `session` hide these. They matter once you use `sch.api`, `pcb.api` or `session.client`
(kicad-python's objects) for something not wrapped. Even then send changes through a block (`e.create(item)`,
`e.update(item)`, `e.delete(item)`): it makes the undo step, drops everything on failure, and refuses what the person
changed since it was read.

**A block and the person**
- A change left open would block the person's saving. Never call `begin_commit` yourself.
- "KiCad is busy": a dialog is open, a check runs, or something hangs on the person's pointer. Nothing was changed. Ask them
  or try later.
- Undo belongs to the person. There is no request for it: to take back an edit of yours, make the reverse one, or ask.

**Footprints**
- Pads, texts and shapes of a footprint: in which frame they come depends on KiCad's version (the board's, or the
  footprint's own, turned and mirrored). Only `board.in_board(footprint, point)` and `board.from_board` know. Use `pad.at` and
  `text_at`, not `item.position`.
- Change a pad or text by updating the whole footprint, not the child alone.
- Flip and then update in one block leaves two footprints with one id. `flip` refuses that.
- kicad-python's `flip_items` leaves the object you passed stale; use the one it returns.
- Its boxes of turned shapes have negative widths: `board.upright`.

**Schematic**
- KiCad's editor adds junctions and tidies fields; its API does not. The block adds the junctions, and places the fields only
  of parts it placed.
- A symbol turned 180° and mirrored about x is stored wrongly by KiCad. `place` uses the equal 0° and y.
- The API gives no size for a symbol or text. `kc overlaps` measures them in a drawing.
- A schematic with a sheet that can't be read may open with a part missing or not at all.

**Without a window**
- No selection, no zoom, no highlight, no undo.
- Plots, netlist and fabrication files come from the file, read once, not from the open document. `for_jobs()` saves and
  reopens it; use the object it returns.

**A project in an older format (read-only)**
- Also one from an earlier development build. The skill compares the files with what this KiCad writes; KiCad itself would convert them at the first save without a word. So no
  `sch.api.save()` or `pcb.api.save()`: `kc save` checks.
- `kc drc` does not refill its zones first: it judges them as saved.

**With a window**
- Zones are refilled by themselves only if the person's preferences say so.
- DRC is some 30 times slower than without a window: the progress dialog repaints everything.
- After a plot or DRC through the API, ctrl+z in the editor may do nothing from then on; Edit > Undo and the button work.
  Tell the person if they wonder.
- With both editors open a net is highlighted in the schematic only. `kc show NET` also selects its copper on the board.
- `CloseEditor` without `force` waits for the person to answer about unsaved edits: don't use it.
