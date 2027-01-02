---
name: kicad
description: >-
  Work on a KiCad schematic or board together with a person, live, in the KiCad they have open: see what they
  selected and what they look at, show them things, look at the drawing, edit with one undo step per change and take
  it back, update the board from the schematic, run ERC and DRC, export fabrication files. Use for any task on a KiCad
  project (.kicad_pro, .kicad_sch, .kicad_pcb), and when the person says "this part", "the selected net" or the like
  about one. Also works on a project nobody has open.
---

# KiCad, together with a person

One command, `scripts/kc` in this directory. It is not on the PATH: where `kc` stands below, write its absolute path. Run it in the
project's directory, or name the project with `-p`. `kc COMMAND --help` has the options.
First time on a machine, or "no Python" / "no KiCad": [references/setup.md](references/setup.md).

Units are mm, y points down. Parts go by reference (`U1`), pins and pads as `U1.3` or `U1.VDD`, nets by name (`SCL` will do for `/SCL`).

## Rules

1. **The open document is the truth.** Never write `.kicad_sch`, `.kicad_pcb` or `.kicad_pro` yourself, nor with another tool: edit through
   `kc`. What it can't do, ask the person to do. What reads files (git, `kicad-cli`, grep) sees edits only after a save.
2. **A KiCad with a window saves by itself**, a second after each edit. Take an edit back with `kc undo`, not through the files. If `kc save`
   refuses, saving is the person's decision: ask, then `kc save --asked`.
   **Without a window** nobody else is there: only `kc save` writes the files, and there is no undo: make the reverse edit.
3. **The person works at the same time.** Read again before each edit. Make small edits, each with a message that says what it does (the name in
   their Undo menu), and change only what was asked for. "meanwhile, ..." before a command's output is what they, or other agents, did since your
   last one: take it into account. If they undid an edit of yours, don't make it again: ask. So too if `kc undo` refuses.
4. **Ask first**, and do it only after their yes: converting a project in an older format (`kc start --convert`; until then it is read-only, after it
   the older KiCad can't open it any more), a window on their screen (`kc start --window`), ending their KiCad (`kc stop --asked`).
   If they have agreed but not said when: once `kc status` says that they have done nothing in it for a quarter of an hour and nothing is unsaved.
5. **"Locked"**: another KiCad has the project. Pass on what it says. Don't delete lock files, and don't work on the files instead.
6. **Other agents**: each takes a name, `kc --as NAME COMMAND` in every command (or `KC_AGENT`); put it into a sub-agent's brief. `kc undo` keeps to
   your own steps then.

## Start

    kc status        # which projects are open, whose changes are unsaved, what the person sees, when they last clicked, scrolled or typed there
    kc start         # connect to the KiCad that has the project; if none has, start one without a window. `kc stop` ends that one
    kc reload        # after files of the project were changed on disk (git, a script)

"KiCad is busy": the person has begun something that an edit would disturb. Nothing was changed: tell them, or wait longer, `kc --wait 300 COMMAND`.

## See

    kc selection             # what the person means by "this"; selected in both editors: the one with the keyboard focus
    kc describe U1 SCL       # parts, pins, nets in full; `Device:LED`: a library symbol's pins
    kc parts 'C*' U2         # reference, value, footprint, place
    kc nets SDA '*USB*'      # nets and their pins
    kc look                  # a PNG of what the person sees: prints its path, view the file
    kc look U1 C3            # the board around these; --sch: the schematic; or --area x1,y1,x2,y2, --all, --sheet 2, --side back (seen through the board), --layers F.Cu,Edge.Cuts
    kc look --3d             # the board in 3D, from the top; --side bottom
    kc show U1 SCL           # zoom to and select it in the person's editors: when you talk about a thing, show it

## Edit

Python on standard input. `sch` and `pcb` are the open documents. One `with` block is one undo step: done as a whole when the block ends, or, if
anything in it fails, not at all. It prints what changed, for the schematic every pin whose net is another now. Read that: it shows shorts and lost
connections. `!` marks what looks wrong.

    kc py <<'EOF'
    with sch.edit('Decouple U2.1') as e:                # a 100n beside the supply pin: joined to the pin, and to ground
        c = e.place('Device:C', at='U2.1', by=(-12.7, 2.54), pin=1, value='100n',
                    footprint='Capacitor_SMD:C_0603_1608Metric')
        e.wire('U2.1', c.pin(1))
        e.power('GND', c.pin(2))
    EOF
    kc sync                  # "Update PCB from Schematic": new parts land beside the board. --dry: only tells
    kc py <<'EOF'
    with pcb.edit('Place C5 at U2.1', clean=True) as e: # clean: nothing is done if it would be too near to anything
        e.move('C5', near='U2.1')
    EOF
    kc undo                  # what your last command did, in both editors; again: the one before. `kc redo`

"was changed in the editor since it was read": nothing was done. Read again and decide anew. That is noticed only for what the block changes or names.
A part object is good for one block.
After an edit `kc look` at it: it can be right and unreadable.

Read before the first edit of the kind:
- [references/schematic.md](references/schematic.md): place, wire, label, set, move, turn, remove; rename nets, number parts
- [references/board.md](references/board.md): move, flip, texts, tracks, vias, zones, outline; `kc sync`

For more than a few parts or tracks, plans: made on a copy, with a rule check and a picture, put on the board by `--apply N`:
- [references/placing.md](references/placing.md): `kc place`
- [references/routing.md](references/routing.md): `kc route`

Seldom needed:
- [references/libraries.md](references/libraries.md): own symbols and footprints; placed parts up to their library's version
- [references/sheets.md](references/sheets.md): a new project; new sheets, parts to another sheet, a sheet used several times
- [references/rules.md](references/rules.md): net classes, limits, stackup
- [references/sharp-edges.md](references/sharp-edges.md): before you use `sch.api` / `pcb.api` directly, or when KiCad does something odd

## Check and hand over

    kc erc                   # after schematic edits
    kc overlaps --mine       # texts on a sheet that sit on each other or on a line; without a window leave out --mine
    kc drc --parity          # when the board is done, and whether it agrees with the schematic; before the last save, as it may fill zones
    kc export gerbers pos bom pdf step -o DIR    # from the open documents, unsaved edits too. gerbers: with drill files; pdf: the schematic

`erc` and `drc` end with exit code 1 if there are errors. Report those that were there before you, don't fix them unasked. Accepting a finding is the
person's business. Order numbers in the BOM: `--fields 'Reference,Value,Footprint,LCSC,${QUANTITY}'`.
