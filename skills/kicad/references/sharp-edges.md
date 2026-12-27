# Sharp edges of KiCad's API

`sch`, `pcb` and `session` hide these. They matter once you use `sch.api`, `pcb.api` or `session.client`
(kicad-python's objects) for something not wrapped. Even then send changes through a block (`e.create(item)`,
`e.update(item)`, `e.delete(item)`): it makes the undo step, does all or nothing, refuses what the person changed
since it was read, and lets `kc undo` know. `e.then(sch.api.move_command(...), items)` sends another request with them.
An object that one block has used is refused by the next: it doesn't show what is there now. Read again, or give the reference.

**The person**
- "KiCad is busy: ...": the message says what the person has begun and how they end it. Nothing was changed. Ask them, try later, or
  `kc --wait SECONDS`. In a script it is the exception `Busy`, not a `Problem`: a part that can't be looked up now is not "not there".
- Read while they move something, it is told where it hangs at that moment, not where it was or will be; new tracks, wires and
  outlines are told once they are done. Nets of the schematic are those from before; if they can't be, that is refused as busy.
- Never call `begin_commit` or `save` yourself: a change left open blocks the person's saving and undo.
- `CloseEditor` without `force` waits for the person to answer about unsaved edits: don't use it.
- `kc look` shows a board in the layers the person has visible. If something seems to be missing: `--layers`.

**Footprints**
- Pads, texts and shapes of a footprint: they come in the footprint's own frame, turned and mirrored with it. Only
  `board.in_board(footprint, point)` and `board.from_board` know. Use `pad.at` and `text_at`, not `item.position`.
- Change a pad or text by updating the whole footprint, not the child alone.
- kicad-python's `flip_items` leaves the object you passed stale; use the one it returns.
- Its boxes of turned shapes have negative widths: `board.upright`.

**Schematic**
- A sheet used twice: the same ids stand for two parts and two nets. Ask `sch.nets()` with `(sheet_key(sheet), id)`.
- A schematic with a sheet that can't be read may open with a part missing or not at all.

**Without a window**
- No selection, no zoom, no highlight, no undo. `kc stop --discard` drops all since the last save.

**A project in an older format (read-only)**
- Also one from an earlier development build. KiCad refuses to change or save it until it is converted.

## Files changed on disk

By git, a script or another program, while the project is open. `kc reload` brings all of it; what comes without:

| Changed | KiCad with a window | without a window |
|---|---|---|
| board, sheets, also new and removed ones | by itself in 1-2 s, view and selection stay | no |
| `.kicad_pro` (net classes, settings), library tables | by itself in 1-2 s | no |
| `.kicad_dru` | with the next check | with the next check |
| a symbol or footprint, new or changed, in a library that was there | at once, for what is placed or updated from then on | the same |

With a window KiCad waits while there are unsaved edits in that file (it asks the person which to keep), something is begun, a dialog or
the simulator is open; and it loads nothing by itself if the person turned that off. `kc reload` refuses if anything is unsaved.
Parts that are placed keep their symbol and footprint until `kc update`.
