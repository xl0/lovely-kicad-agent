# Editing the schematic

A point is `'U2.1'` or `'U2.VDD'` (a pin), a pin object, or `(x, y)` in mm. Pins sit on a 1.27 mm grid: keep to it.
One block works on one sheet: `sheet=` (page number, name or path), else that of the first pin or part it mentions.

    with sch.edit('What it does', sheet=2) as e:
        p = e.place('Device:R', at='U2.3', by=(7.62, 0), pin=1, angle=90, value='10k', footprint='...', LCSC='C25804')
        e.wire('U2.3', p.pin(1))               # any number of points; corners where two are not in line
        e.power('+3V3', p.pin(2))              # a power symbol; stub=2.54 puts it at the end of a wire
        e.label('SDA', 'U2.4', stub=5.08)      # kind='global' or 'hierarchical'; default local
        e.no_connect('U2.7')
        e.set('R3', value='4.7k', LCSC='...')  # also footprint=, dnp=, new_ref=
        e.move('R3', by=(0, 2.54))
        e.remove('C9')

- `place`: `at` + `by` is where the symbol's origin goes, or its pin `pin`. `ref` is the next free one if left out.
  `angle` counter-clockwise, `mirror='x'` (upside down) or `'y'`. Find names with `kc lib PATTERN`.
- Junctions are added where wires or pins make one. Two wires that only cross are not joined.
- `move` and `remove` leave the part's wires. Remove and draw them again:

      for w in sch.api.for_sheet(sch.sheet(2)).get_lines():   # inside the block; w.start, w.end are in nm
          if ...: e.remove(w)

- Not done here: new sheets, buses, sheet pins. Ask the person.

## Reading

    sch.parts(sheet=None, power=False)   # Part: ref, value, at, sheet, pins, fields()
    sch.part('U1').pin('VDD')            # Pin: at, out (its way off the body), name, number, type, net
    sch.net_pins()                       # {net: [Pin]}; a pin alone is in a net `unconnected-(...)`, one with no net under None
    sch.sheets()

## Layout that reads well

Signals left to right, supplies up, ground down. A capacitor goes beside the pin it serves, on a short wire, not on a label
across the sheet. Leave 2.54 mm between texts; `kc overlaps` finds those that touch. Look at the neighbours first
(`kc look --sch U2`) and do as they do: spacing, label or wire, field positions.
