# Editing the schematic

A point is `'U2.1'` or `'U2.VDD'` (a pin), a pin object, or `(x, y)` in mm. Pins sit on a 1.27 mm grid: keep to it.
One block works on one sheet: `sheet=` (page number, name or path), else that of the first pin or part it mentions.

    with sch.edit('What it does', sheet=2) as e:
        p = e.place('Device:R', at='U2.3', by=(7.62, 0), pin=1, angle=90, value='10k', footprint='...', LCSC='C25804')
        e.wire('U2.3', p.pin(1))               # KiCad finds the way; more pins: joined in a row
        e.power('+3V3', p.pin(2))              # a power symbol; stub=2.54 puts it at the end of a wire
        e.label('SDA', 'U2.4', stub=5.08)      # kind='global' or 'hierarchical'; default local
        e.no_connect('U2.7')
        e.set('R3', value='4.7k', LCSC='...')  # also footprint=, dnp=, in_bom=, new_ref=; of one design variant: variant='Lite'
        e.move('R3', by=(0, 2.54))             # or to=; several: ['R3', 'C4']
        e.text('R3', 'value', by=(0, 2.54))    # or 'reference', a field; to=, angle=0 or 90 as it is to read, visible=
        e.autoplace('R3')                      # KiCad places all its texts beside it; it sees only the part: look
    with sch.edit('No C9', sheet=2) as e:      # not in one block with a move
        e.remove('C9', stubs=True)

- `place`: `at` + `by` is where the symbol's origin goes, or its pin `pin`. `ref` is the next free one if left out.
  `angle` counter-clockwise, `mirror='x'` (upside down) or `'y'`.
- `move` takes the wires along and leaves all connections as they are. If the new place would connect or part something, nothing
  is done and it tells what: try another place. `nets=True` does it all the same, as to drop a two-pin part into a wire.
  `wires=False` leaves the wires behind.
- `remove` leaves the part's wires, and lists what of them, labels and power symbols now serves nothing: `stubs=True` takes
  that along.
- Find symbols with `kc lib LM358` (part of the name) or a glob, `kc lib 'Device:C*'` (with a library: much faster), and see
  the pins with `kc describe Device:LED`.
- `wire`: KiCad draws all wires of a block together, round symbols and texts, so put what belongs together in one block. An end
  may also be a label or a sheet's pin (an object: what `e.label` returns, or from `e.scope`). With an (x, y) among the points
  it goes just there, through whatever is in the way: only where KiCad finds no good way.
- Pins that touch are joined, and so is a pin on a wire. Two wires that only cross are not. Junctions come and go by themselves;
  the no-connect of a pin goes when it gets a wire, label or power symbol.
- A stub leads out of the pin. At a pin that points sideways `power` lies on its side; for one that stands, wire the pin to an
  (x, y) and put the symbol there.
- A sheet used twice is one drawing: an edit on it changes both, parts and nets. Only `variant=` is for the one use.
- Design variants: without `variant=`, `set` changes the default one, also while the person sees another (`kc status` tells). One
  with a value of its own keeps it: `set`, `kc describe` and `kc parts` name those. If it is not clear which they mean, ask.
- Not done here: new sheets, buses, sheet pins, new design variants, what a variant sets on a whole sheet. Ask the person.

## Where to put things

    kc py <<'EOF'
    for p in sch.part('U2').pins: print(p, p.name, p.at, p.out, p.net)     # out: the way a wire leaves, y down
    print([(p.ref, p.at) for p in sch.parts(sheet=2, power=True)])
    EOF

- A wire: what is near and belongs together, as an LED and its resistor, a divider, a capacitor beside the pin it serves.
- A power symbol: supplies and ground, one at each pin.
- The same label at both ends: a signal that goes far, to many pins or past other parts. KiCad refuses only the worst wires (then
  nothing of the block is done); one that `crosses 3` or leads round a part is better a label too.

Signals left to right, supplies up, ground down, pins facing those they go to. No room for a capacitor at its pin, with ground
below: put it in free space nearby, between the supply's own power symbol or label and a GND symbol.
`Device:C` and `Device:R` stand upright with pin 1 on top; `angle=90`: lying, pin 1 left.
Look at the neighbours first (`kc look --sch U2`) and do as they do: spacing, label or wire; take the footprint and
fields of a like part (`kc parts 'C*'`). Leave 2.54 mm between texts; `kc overlaps` finds those that touch.

## Names of nets

`kc rename OLD NEW` does all of it: labels on every sheet, sheet pins, the board. In a block: `e.rename_net('SDA', 'I2C_SDA')`,
then `kc sync`. One label only (this splits the net if others keep the name):

    with sch.edit('Rename a label', sheet=2) as e:
        label, = [l for l in e.scope.get_labels() if l.text.value == 'SDA' and l.position.x == 100330000]   # nm
        label.text.value = 'SDA_3V3'
        e.update(label, e.scope)

A net named by a power symbol has that symbol's name: place another symbol instead. One called `Net-(U1-OUT)` has no name:
put a label on it.

## Reading

    sch.parts(sheet=None, power=False)   # Part: ref, value, at, sheet, pins, fields()
    sch.part('U1').pin('VDD')            # Pin: at, out, name, number, type, net
    sch.net_pins()                       # {net: [Pin]}; a pin alone is in a net `unconnected-(...)`, one with no net under None
    sch.sheets()
