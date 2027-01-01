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

One command, `scripts/kc` in this directory. It talks to the running KiCad through its API. It is not on the PATH: where
`kc` stands below, write its absolute path. Run it in the project's directory, or name the project with `-p`.
`kc COMMAND --help` tells the rest.
First time on a machine, or "no Python" / "no KiCad": [references/setup.md](references/setup.md).

Units are mm, y points down. Parts go by reference (`U1`), pins and pads as `U1.3` or `U1.VDD`, nets by name
(`SCL` will do for `/SCL`).

## Rules

1. **The open document is the truth.** Never write a project's `.kicad_sch`, `.kicad_pcb` or `.kicad_pro` yourself,
   nor with another tool. Edit through `kc py`. If that can't do an edit, say so and ask the person to do it.
2. **The person's KiCad saves by itself**, about a second after each edit, theirs or yours. To take an edit back: `kc undo`.
   In a KiCad without a window, which only you use, only `kc save` writes the files. All else here works on the document as it is
   open; what reads files (git, `kicad-cli`, grep) sees edits only after a save.
3. **If the person has turned that off, saving is their decision**: `kc save` refuses then and tells whose changes are unsaved.
   Once they agreed: `kc save --asked`. The same if KiCad asks them what to do with a file that another program has changed.
4. **"Locked" means: not by you.** A lock file left by a KiCad that ended badly is removed by `kc start` itself, only if it is certain that
   no KiCad owns it (the lock is this user's, on this host and a local disk; every process is visible; no KiCad of this user could hold it), and it says
   what it removed. Else it refuses and says what is not certain, with the process number if there is one: pass that on (a KiCad of the person's on
   another `TMPDIR`: [references/setup.md](references/setup.md)). Never delete lock files yourself, and don't work on the files instead.
   `kc stop --asked` ends the person's KiCad (editors closed, no lock left): only once they said so.
5. **Never convert a project on your own.** One in an older format is read-only: you can look, check and export. Editing needs
   converting it for good: the KiCad it is from can't open it any more. Tell the person that and ask; only when they said yes:
   `kc start --convert`.
6. **The person works at the same time.** Read again before each edit, make small edits with a message that says what they
   do (it is the name in their Undo menu), and change only what was asked for. "Unsaved" in `kc status` does not tell what they
   have changed: it is about the last second. What they did since your last command is told once, before the output of the next
   one: "meanwhile, in the board: the person did 'Move': changed Footprint C5". Take it into account. If they undid an edit of
   yours, they don't want it: don't make it again, ask. "READ AGAIN": KiCad can't tell what has changed, so nothing you know of
   that document is certain. A changed `.kicad_dru` or the rules in `.kicad_pro` (net classes, check settings) is told the same
   way: "meanwhile, a rules file changed on disk"; then what `kc drc` and `kc route` say may differ from before.

7. **Other agents may work here too.** If you know of one, or start one, each takes a name: `kc --as placing COMMAND`, in every command
   (or the variable `KC_AGENT`). Then each is told what the others did, "agent placing did 'Move C5'", and `kc undo` keeps to its own
   steps: it refuses if another's lies on top. `kc status` names who works here. The person reads it too, in KiCad's status bar while a
   command takes long: "agent placing: planning places, 3 min". Sub-agents of one session can't be told apart without:
   put the name into their brief. To look needs no name.

## Start

    kc status        # which projects are open, whose changes are unsaved, what the person sees; answers at once, also when they are
                     # in the middle of something (a track, a dialog), and then says what it cannot tell
    kc start         # connect to the KiCad that has the project; if none has, start one without a window

`kc start --window` opens a KiCad on the person's screen: only if they asked for that (it waits for one that is just closing its
editors). `kc stop` ends one without a window. `kc start --new DIR/NAME` makes a new project first.

`kc reload` after files of the project were changed on disk (git, a script): it waits until KiCad holds what is there, or says what it
waits for. What is read without it: [references/sharp-edges.md](references/sharp-edges.md), "Files changed on disk".

"KiCad is busy": the person has something begun that an edit would disturb (a track, an outline, a move, a value being typed, a
dialog). An edit waits 10 s, then says what it is and how they end it; KiCad tells them that you wait. `kc --wait 300 COMMAND` waits
longer. Reading goes on, and a tool that is only switched on is in nobody's way. While KiCad loads, fills zones or checks, all waits.

## See

    kc selection             # what the person means by "this", in either editor: parts, pins, nets, how far routed
    kc describe U1 SCL       # the same facts, by name; `Device:LED`: a library symbol's pins
    kc parts 'C*' U2         # reference, value, footprint, place on the board
    kc nets SDA '*USB*'      # nets and their pins
    kc look                  # a PNG of what the person sees, for each editor. Prints its path and area in mm: view the file
    kc look U1 C3            # the board around these; `--sch`: the schematic. Or --area x1,y1,x2,y2
    kc look --all            # all of the board or, with `--sch`, the sheet. Also --sheet 2, --side back, --layers F.Cu,Edge.Cuts
    kc look --3d             # the board in 3D as it is open, from the top; --side bottom|left|..., --rotate=-45,0,45, or around U1 C3. Names the
                             # parts whose 3D model is missing: that is for the board's author to mend
    kc show U1 SCL           # zoom to, select and highlight in the person's editors: when you talk about a thing, show it
    kc highlight SCL         # without moving their view; `--off` ends it

## Edit

Python on standard input. `sch` and `pcb` are the open documents. One `with` block is one undo step: it is sent whole when
the block ends, or not at all if anything in it fails. It prints what changed, for the schematic every pin whose net is
another than before: read that, it shows shorts and lost connections. `!`: what a thing you placed lies on.
"R3 was changed in the editor since it was read (what: old -> new)": the person was at it meanwhile and nothing was done. Read
again and decide anew. That is noticed for what the block changes and the parts whose pins or pads it names; for others that it was
thought out for (`u = sch.part('U7')`): `e.relies_on(u)`. A part object is good for
one block; for the next one read it again or give its reference.

    kc py <<'EOF'
    with sch.edit('Decouple U2.1') as e:                # a 100n beside the supply pin: joined to the pin, and to ground
        c = e.place('Device:C', at='U2.1', by=(-12.7, 2.54), pin=1, value='100n',
                    footprint='Capacitor_SMD:C_0603_1608Metric')
        e.wire('U2.1', c.pin(1))
        e.power('GND', c.pin(2))
    EOF
    kc py <<'EOF'
    with sch.edit('Move R3 up') as e:                   # its wires follow, as when the person drags it
        e.move('R3', by=(0, -2.54))
    EOF
    kc rename SDA I2C_SDA    # a net: its labels on every sheet, and the board if nothing else waits to go there
    kc annotate              # numbers for all that is still `R?`, as in the other uses of a sheet that is used several times
    kc sync --dry            # what "Update PCB from Schematic" would do; without --dry: does it, lists what is to be placed
    kc update                # parts that are not as in their libraries any more, and what an update would change; `kc update U1 'C*'`, `--all`: does it
    kc py <<'EOF'
    with pcb.edit('Place C5 at U2.1', clean=True) as e: # clean: nothing is done if it would be too near to anything
        e.move('C5', near='U2.1', angle=90)
    for e, at in pcb.first('J4', (90, 70), (90, 75)):   # the first clean one of these
        e.move('J4', to=at)
    EOF
    kc undo                  # takes back what your last command did, in both editors; again: the one before. `kc redo`
                             # `--block`: of a script with several blocks only the last one

A script ends after 30 minutes, between two blocks and not counting what it waited for the person: `kc py --minutes N` for longer work. Every
5 minutes it tells at which line it is, and how many blocks are done.

- [references/schematic.md](references/schematic.md): place, wire, label, power, texts, set, move, turn, remove, own symbols, sheets: new ones, parts
  to another one, sheet pins for global labels, also for a whole redraw. Read it before the first schematic edit
- [references/board.md](references/board.md): move, flip, texts, tracks, vias, zones, sync, net classes, stackup, own footprints. Likewise for the board
- [references/routing.md](references/routing.md): `kc route 'SPI_*'` plans tracks for open lines, with a rule check and a picture; `kc fanout J3` first where pins are fine;
  `--apply N` puts the plan on the open board as one undo step; `--swap U3`: the lines choose among an FPGA's balls themselves;
  `kc steer` says a word to a search that is at work, where it asks for judgement; `kc exits` leads tracks that lie in the gap
  between two pads out over the end of their pad (new ones of `route` and `fanout` are so already); last of all `kc widen`: tracks slide apart and get wider where there is room,
  and `kc teardrops` on vias and pads, or off
- [references/placing.md](references/placing.md): `kc place --new` plans places for parts, `--at U3` for those that belong to U3: roles from the netlist,
  what repeats placed alike, routed as a proof; `--apply N` as with routes. Before a board is routed: `--measure` says in seconds which chips and plugs stand badly for
  their lines, `--where J5` where one would stand better
- [references/sharp-edges.md](references/sharp-edges.md): read before you use `sch.api` / `pcb.api` directly, or when KiCad
  does something odd

After an edit `kc look` at it: it can be right and unreadable. `kc undo` refuses if the person changed something since: ask.
`kc log --since 8h` tells what your calls took, by command or `--by agent`, from a log that stays on this machine (`KC_LOG=0`: none).

## Check and hand over

    kc erc                   # after schematic edits
    kc overlaps --mine       # texts on a sheet that sit on each other or on a line, of what you made or changed; without --mine: all
    kc drc --parity          # when the board is done, and whether board and schematic agree; before the last save, as it fills zones that are out of date.
                             # What the person has accepted in KiCad is only counted: --accepted lists it. It is theirs to accept more
    kc export gerbers pos bom pdf step -o DIR    # from the open documents, unsaved edits too (`kicad-cli` on the file takes the last save); of design variants the
                             # one shown, which it names; or --variant NAME. `glb`: for Blender and the like; `assembly`: a PDF a side for who fits the parts

`erc` and `drc` end with exit code 1 if there are errors. Report errors that were there before you, don't fix them unasked.
They only report: markers and exclusions in the person's editor stay as they are. When they want to see the findings there: `--show`, which
puts them in place of the markers there were. The API can't clear those, the person can (Inspect > Design Rules Checker > Delete Markers), and
pictures of that editor come from a plot then, without the markers: of the front, or the layer they work on; `--side back` or `--layers` for others.

`export` tells what the files are: `gerbers` also gives drill files (Excellon, millimetres, page coordinates like the gerbers), `pos` is in
millimetres from the board's drill/place origin if the person set one, `pdf` is the schematic (all sheets), not the board. The BOM has
the columns `Reference,Value,Footprint,${QUANTITY}`: for order numbers name the field, `--fields 'Reference,Value,Footprint,LCSC,${QUANTITY}'`
(`kc describe R1` shows which fields a part has: LCSC, MPN, ...).
