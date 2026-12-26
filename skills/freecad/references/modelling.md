# Models a person can go on with

Build the way a careful person would, so that they can take over by changing a number:

- **Numbers live in a spreadsheet.** `case.sheet(doc, 'Params', [(alias, value, note), ...])`: one row per dimension, with a
  note saying what it is. Formulas refer to them as `Params.wall`. Aliases must not look like a cell (`x1`, `ab12`) or a
  unit (`t`, `m`, `in`, `ft`): FreeCAD refuses them ("conflicts with a reserved unit token").
- **Every sketch on a plane.** `case.sketch(body, 'Cavity', 'XY', 'Board.thick')`: the body's origin plane XY, XZ or YZ,
  moved along its normal by a formula. Not on a face: see "What breaks" below.
- **Every sketch fully constrained, every dimension named and a formula.** `case.rect(sk, 'inner', (x0, y0), (x1, y1))`
  and `case.circle(sk, 'so1', (x, y), d)` take global coordinates as formulas and make the constraints (`inner_u`,
  `inner_du`, `so1_d` ...); the person sees them in the sketch and in the constraint list, bound to the sheet.
- **Features in the order a person would make them**, named for what they are (`CavityPocket`, `StandoffPads`), one
  feature per kind of thing: all standoffs in one sketch and one Pad, all screw holes in one Pocket. 40 holes as 40
  pockets take 3.2 s to recompute and grow with every one; as one pocket of 40 circles, 0.3 s.
- **Direction by intent**: `case.extrude(body, 'Pocket', name, sk, length, toward=(0, 0, -1))` sets `Reversed` from where
  the material should go, whatever way the sketch's plane faces (FreeCAD's XZ plane faces -Y).
- Fillets and chamfers name edges (`Edge3`); take them right after the feature that made the edges
  (`case.vertical_edges(shape, points)` finds them by place), before later features multiply the edges.
- One body per printed part. A Part::Feature holding an imported shape (the board) is not a body: keep it outside.

## After each edit

`fc look` from the sides that matter, and a section through what you changed. Then the checks that fit: for a case
`fc check`. FreeCAD's own "valid" says little: a pocket that misses the part removes nothing and is valid.

## What breaks: faces that lose their names

A sketch attached to a face (`AttachmentSupport = [(Pad, 'Face6')]`) follows that face by its topological name. When an
earlier change alters the face's history, for example a cavity that now breaks through a rounded corner and so
cuts the floor a little, the face gets another name and 26.3 does not find it: "AttachEngine3D: subshape not found
CavityPocket.?Face15". The edit is refused as a whole then (rule of `fc edit`); in the person's own hands the model is
broken until they reattach the sketch. Sketches on planes with formula offsets have nothing to lose.

People coming from Inventor sketch on faces all the time. When you find such sketches (`fc audit`, or when the person
asks why something broke), say which and why, and offer to move them:

    fc edit "Standoffs' sketch onto the XY plane" <<'EOF'
    lib.to_plane(doc.Standoffs, 'Params.floor - Params.standoff_h')   # keeps it where it is; the formula: its height from now on
    EOF

Only when they agree. `to_plane` works for sketches parallel to XY, XZ or YZ; others need a datum plane.

## Reading what is there

    fc read <<'EOF'
    out['tree'] = [(o.Name, o.TypeId, o.Label) for o in doc.Objects]
    out['sketch'] = lib.object_words(doc.Cavity)                       # constraints named, fully constrained or not
    out['formulas'] = {o.Name: o.ExpressionEngine for o in doc.Objects if o.ExpressionEngine}
    out['params'] = {doc.Params.getAlias(c): doc.Params.get(c) for c in doc.Params.getUsedCells() if doc.Params.getAlias(c)}
    EOF

## Changing a dimension

    fc edit "Wall 2.5 mm" <<'EOF'
    doc.Params.set(doc.Params.getCellFromAlias('wall'), '2.5')
    EOF

Then look: a dimension that makes geometry collide (a cavity through a corner, a lip into a standoff) recomputes
without an error; the checks find it.
