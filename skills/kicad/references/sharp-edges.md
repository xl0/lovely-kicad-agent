# Sharp edges of KiCad's API

They matter once you use `sch.api`, `pcb.api` or `session.client` (kicad-python's objects) for something not wrapped. Even then send changes through a block
(`e.create(item)`, `e.update(item)`, `e.delete(item)`; `e.then(sch.api.move_command(...), items)` for another request with them): it makes the undo step, does all or nothing,
refuses what the person changed since it was read, and lets `kc undo` know. Never call `begin_commit` or `save` yourself: a change left open blocks the person's saving and undo.
`CloseEditor` without `force` waits for the person.

- An object that one block has used is refused by the next. Read again, or give the reference.
- A block notices what the person changed meanwhile only in what it changes or names. For other things that it was thought out for: `e.relies_on(sch.part('U7'))`.
- Pads, texts and shapes of a footprint come in its own frame, turned and mirrored with it: use `pad.at` and `text_at`, not `item.position`. Change a pad or text by updating the whole
  footprint, not the child alone.
- kicad-python's `flip_items` leaves the object you passed stale; use the one it returns.
- A sheet used twice: the same ids stand for two parts and two nets. Ask `sch.nets()` with `(sheet_key(sheet), id)`.
- `kc look` shows a board in the layers the person has visible. If something seems to be missing: `--layers`.

Files changed on disk (git, a script) a KiCad with a window reads by itself in 1-2 s, unless there are unsaved edits or something is begun; one without a window does not.
`kc reload` is right for both. Placed parts keep their symbol and footprint until `kc update`.
