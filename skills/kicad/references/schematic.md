# Editing the schematic

A point is `'U2.1'` or `'U2.VDD'` (a pin), a pin object, or `(x, y)` in mm. Pins sit on a 1.27 mm grid: keep to it.
One block works on one sheet: `sheet=` (page number, name or path), else that of the first pin or part it mentions; needed if
the block begins with a place (x, y).

    with sch.edit('What it does', sheet=2) as e:
        p = e.place('Device:R', at='U2.3', by=(7.62, 0), pin=1, angle=90, value='10k', footprint='...', LCSC='C25804')     # also ref=, mirror=, dnp=, in_bom=
        e.wire('U2.3', p.pin(1))               # KiCad finds the way; more pins: joined in a row
        e.power('+3V3', p.pin(2))              # a power symbol; stub=2.54 puts it at the end of a wire
        e.label('SDA', 'U2.4', stub=5.08)      # kind='global' or 'hierarchical'; default local
        e.no_connect('U2.7')
        e.set('R3', value='4.7k', LCSC='...')  # also footprint=, dnp=, in_bom=, new_ref=; of one design variant: variant='Lite'
        e.move('R3', by=(0, 2.54))             # or to=; several: ['R3', 'C4']
        e.text('R3', 'value', by=(0, 2.54))    # or to=; also 'reference', a field; angle=, visible=, size=; many at once: 'R*'
        e.autoplace('R3')                      # KiCad places all its texts beside it; it sees only the part: look
        e.note('0.1 % for the ADC', (60, 30))  # a free text. Later by its words: e.text('0.1 %*', words='1 %'), by=, remove=True
    with sch.edit('Turn R3') as e:             # a block of its own, without move and remove
        e.turn('R3', 90)                       # counter-clockwise, from how it is; e.mirror('R3', 'x'): upside down, 'y': left to right
    with sch.edit('No C9', sheet=2) as e:      # not in one block with a move
        e.remove('C9', stubs=True)             # stubs: with the wires, labels and power symbols that serve nothing else

- `place`: `at` + `by` is where the symbol's origin goes, or its pin `pin`. `angle` turns it counter-clockwise from how the library has it: `Device:R` and
  `Device:C` stand, pin 1 on top (`angle=90`: lying, pin 1 left); an LED lies, pin 1 (K) left (`angle=90`: K below).
- Find symbols with `kc lib 'Device:C*'` (with a library: much faster), footprints with `kc lib --footprints 'R_0603*'`, pins with `kc describe Device:LED`.
- `wire`: put what belongs together in one block, KiCad then draws the wires round each other. An end may be what `e.label` returns. With an (x, y) among the
  points it goes just there, through whatever is in the way.
- Pins that touch are joined, and so is a pin or a wire's end on a wire. Two wires that only cross are not.
- `power` points the way the pin does: ground stands upright only at a pin that points down. Elsewhere wire the pin to an (x, y) and put it there.
- `move` draws the wires along; labels and power symbols at their ends stay, unless named: `e.move(['R3', *e.hanging('R3.1', 'R3.2')], by=...)`.
  If the new place would join or part something, nothing is done; `nets=True` does it all the same.
- A part into a wire that is there: `e.remove(e.wires('U4.2', 'RV1.2'))` first, then wire both ends to the part.
- To change a part, `turn`, `mirror`, `move` or `set` it. Never remove it and place it anew: its footprint on the board would go, too.
- `e.wires('U1.3')`, `e.wires('U1.3', 'R4.1')`, `e.hanging('U1.3')`: the wires at a pin, between two, all that hangs on it; for `remove` and `move`.
- `sch.edit('Tidy up', same=True)`: for what shall change the drawing only; all is taken back if any pin is joined to others afterwards.
- A sheet file used several times is one drawing: an edit on it changes all uses. [sheets.md](sheets.md)
- Design variants: without `variant=`, `set` changes the default one, also while the person sees another. If it is not clear which they mean, ask.
- Own symbols: [libraries.md](libraries.md). Not done here: buses, new design variants. Ask the person.

## Where to put things

    kc py <<'EOF'
    for p in sch.part('U2').pins: print(p, p.name, p.at, p.out, p.net)     # out: the way a wire leaves, y down
    print(sch.free(40, 25, near='U2.4'))     # (x1, y1, x2, y2) of the nearest free place, 40 x 25 mm. near=(x, y): with sheet=
    EOF

Look at the neighbours first (`kc look --sch U2`) and do as they do; take the footprint and fields of a like part (`kc parts 'C*'`, `kc describe C3`).
Signals left to right, supplies up, ground down.

Don't squeeze parts between an IC and the wires beside it: draw the whole circuit in a free place, with the same label there and at the pin. An R or C with a
label or power symbol at each end takes 15 x 20 mm.
- A wire: within a circuit, and to a pin it stands beside.
- A power symbol: supplies and ground, one at each pin.
- The same label at both ends: what goes far or past other parts, and instead of a wire that crosses others or leads round a part.

## Names and numbers

`kc rename OLD NEW` renames a net: labels on every sheet, sheet pins, the board. A net named by a power symbol has that symbol's name: place another symbol
instead. One called `Net-(U1-OUT)` has no name: put a label on it.

`place` takes the next free reference. `kc annotate` numbers what is still `R?`; a number that is there never changes.

## Reading

    sch.parts(sheet=None, power=False)   # Part: ref, value, at, sheet, pins, fields()
    sch.part('U1').pin('VDD')            # Pin: at, out, name, number, type, net
    sch.net_pins()                       # {net: [Pin]}; a pin alone is in a net `unconnected-(...)`, one with no net under None
    sch.sheets()                         # [(page number, name, path, sheet)]
    before = sch.circuit(); ...; print(sch.compare(before))     # what is joined otherwise now, whatever the names of the nets

To the board: `kc sync`, [board.md](board.md).
