---
name: kicad
description: >-
  Work on a KiCad schematic or board together with a person, live, in the KiCad they have open: see what they
  selected, show them things, look at the drawing, edit with one undo step per change, update the board from the
  schematic, run ERC and DRC, export fabrication files. Use for any task on a KiCad project (.kicad_pro, .kicad_sch,
  .kicad_pcb), and when the person says "this part", "the selected net" or the like about one. Also works on a
  project nobody has open.
---

# KiCad, together with a person

One command, `scripts/kc` in this directory. It talks to the running KiCad through its API. It is not on the PATH: where
`kc` stands below, write its absolute path. Run it in the project's directory, or name the project with `-p`.
`kc COMMAND --help` tells the rest.
First time on a machine, or "no Python" / "no KiCad": [references/setup.md](references/setup.md).

Units are mm, y points down. Parts go by reference (`U1`), pins and pads as `U1.3` or `U1.VDD`, nets by name
(`SCL` will do for `/SCL`).

## Rules

1. **The open document is the truth.** Never write a project's `.kicad_sch`, `.kicad_pcb` or `.kicad_pro` yourself,
   nor with another tool. Edit through `kc py`. If KiCad's API can't do an edit, say so and ask the person to do it.
2. **Files may be behind.** What reads files (git, `kicad-cli`, grep) sees the edits only after `kc save`.
3. **Saving in the person's KiCad is their decision**: unsaved edits may be theirs. `kc save` refuses there. Once they
   agreed: `kc save --asked`. In a KiCad without a window, which only you use, just `kc save`. There an edit alone stays in
   memory, but `look`, `sync`, `rename` and `export` have to save the document first; they say so.
4. **"Locked" means stop.** Some KiCad that can't be reached has the project. Pass on what the message says; don't delete
   lock files and don't work on the files instead.
5. **Never convert a project on your own.** One in an older format than this KiCad writes is read-only (`kc start` and
   `kc status` say so): looking, checks and exports work, edits are refused. Editing needs converting it for good: the KiCad
   it is from can't open it any more. Tell the person that and ask; only when they said yes: `kc start --convert`. It saves
   the documents as they are open, unsaved edits included.
6. **The person works at the same time.** Read again before each edit, make small edits with a message that says what they
   do (it is the name in their Undo menu), and change only what was asked for.

## Start

    kc status        # which projects are open where, and what is unsaved
    kc start         # connect to the KiCad that has the project; if none has, start one without a window

`kc start --window` opens a KiCad on the person's screen: only if they asked for that. `kc stop` ends one without a window.

## See

    kc selection             # what the person means by "this": parts with pins, nets with length, layers, what is unrouted
    kc describe U1 SCL       # the same facts, by name; `Device:LED`: a library symbol's pins
    kc parts 'C*' U2         # reference, value, footprint, place
    kc nets SDA '*USB*'      # nets and their pins
    kc look U1 C3            # PNG of the board around these; prints its path (a new one each time) and the area in mm. Then view it
    kc look --all            # all of it; `--sch` for the schematic, `--side back`, `--layers F.Cu,Edge.Cuts`
    kc show U1 SCL           # select, zoom and highlight in the person's editors: when you talk about a thing, show it
    kc highlight SCL         # without moving their view; `--off` ends it

## Edit

Python on standard input. `sch` and `pcb` are the open documents. One `with` block is one undo step: it is sent whole when
the block ends, or not at all if anything in it fails. It prints what changed, for the schematic every pin whose net is
another than before: read that, it shows shorts and lost connections. A call outside a `with` block is refused.

    kc py <<'EOF'
    with sch.edit('Decouple U2.1') as e:
        c = e.place('Device:C', at='U2.1', by=(-12.7, 2.54), pin=1, value='100n',
                    footprint='Capacitor_SMD:C_0603_1608Metric')
        e.wire('U2.1', c.pin(1))
        e.power('GND', c.pin(2))
    EOF
    kc sync --dry            # what "Update PCB from Schematic" would do; without --dry: does it, lists what is to be placed
                             # and warns of copper that changed or lost its net
    kc rename SDA I2C_SDA    # a net: its labels on every sheet, then the board
    kc py <<'EOF'
    with pcb.edit('Place C5 at U2.1') as e:
        e.move('C5', near='U2.1', angle=90)
    EOF

- [references/schematic.md](references/schematic.md): place, wire, label, power, texts, set, move, remove
- [references/board.md](references/board.md): move, flip, texts, tracks, vias, zones, sync
- [references/sharp-edges.md](references/sharp-edges.md): read before you use `sch.api` / `pcb.api` directly, or when KiCad
  does something odd

After an edit: `kc look` at it. A drawing can be right electrically and unreadable. There is no undo for you yet: `kc undo`
says what to do instead.

## Check and hand over

    kc erc                   # after schematic edits
    kc overlaps              # texts on a sheet that sit on each other or on a wire
    kc drc                   # after board edits; `--parity`: also whether board and schematic agree. With a window, zones are
                             # judged as last filled: `kc refill` first. Its first line says so, and which zones have no copper
    kc export gerbers pos bom pdf step -o DIR

`erc` and `drc` end with exit code 1 if there are errors. Report errors that were there before you, don't fix them unasked.
