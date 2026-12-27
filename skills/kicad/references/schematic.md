# Editing the schematic

A point is `'U2.1'` or `'U2.VDD'` (a pin), a pin object, or `(x, y)` in mm. Pins sit on a 1.27 mm grid: keep to it.
One block works on one sheet: `sheet=` (page number, name or path; refused if several have it), else that of the first pin or part it mentions.

    with sch.edit('What it does', sheet=2) as e:
        p = e.place('Device:R', at='U2.3', by=(7.62, 0), pin=1, angle=90, value='10k', footprint='...', LCSC='C25804')     # also dnp=, in_bom=
        e.wire('U2.3', p.pin(1))               # KiCad finds the way; more pins: joined in a row
        e.power('+3V3', p.pin(2))              # a power symbol; stub=2.54 puts it at the end of a wire; any name, below
        e.label('SDA', 'U2.4', stub=5.08)      # kind='global' or 'hierarchical'; default local
        e.no_connect('U2.7')
        e.set('R3', value='4.7k', LCSC='...')  # also footprint=, dnp=, in_bom=, new_ref=; of one design variant: variant='Lite'
        e.move('R3', by=(0, 2.54))             # or to=; several: ['R3', 'C4']
        e.turn('R3', 90)                       # counter-clockwise, from how it is; e.mirror('R3', 'x'): upside down, 'y': left to right
        e.text('R3', 'value', by=(0, 2.54))    # from where it is; or to=. 'reference', a field; angle=0 or 90 to read, visible=
        e.text(['R3', 'R4'], 'value', visible=False)   # many at once, or 'R*'; size= mm; only what differs is changed
        e.text('Power*', words='Supply', by=(0, -2.54))  # a free text, by its words, its place (x, y) or as read: also size=, angle=, remove=True
        e.autoplace('R3')                      # KiCad places all its texts beside it; it sees only the part: look
    with sch.edit('No C9', sheet=2) as e:      # not in one block with a move
        e.remove('C9', stubs=True)

- `place`: `at` + `by` is where the symbol's origin goes, or its pin `pin`. `ref` is the next free one if left out.
  `angle` is counter-clockwise, `mirror='x'` (upside down) or `'y'`.
- `move` takes the wires along, not the power symbols (name them too), and leaves all connections as they are. If the new place
  would connect or part something, nothing is done and it tells what: try another place. `nets=True` does it all the same, as to
  drop a two-pin part into a wire. `wires=False` leaves the wires behind.
- `turn` and `mirror` keep the part (its id, so the board's link to it): never remove it and place it anew. A label, ground or stub that hangs on a pin turns
  along, to other pins KiCad draws the wires anew, its texts are placed anew. If a pin came to be joined to others, nothing is done:
  move it to where there is room first. In a block without `move` and `remove`.
- Wires without looking for coordinates, each a list for `remove` or `move`: `e.wires('U1.3')` those that end at the pin, `e.wires('U1.3', 'R4.1')` those of
  the way between the two, `e.hanging('U1.3')` all that hangs on the pin and serves nothing else: stub, label, ground.
- `sch.edit('Tidy up', same=True)`: if any pin is joined to others afterwards, whatever the names of the nets, all of it is taken back and it says which.
  For what shall change the drawing only.
- `power` takes the symbol of that name from `power:`, else from the project's libraries; if there is none, a stock one that gets the name as its
  value, which names the net. The report says which. Another one: `e.power('mine:VDDA', pin)`, or `lib='power:VBUS'`.
- `move`, `remove` and `update` also take symbols, wires and boxes of sheets as read from `e.scope` or `sch.api`.
- `remove` leaves the part's wires, and lists what of them, labels and power symbols now serves nothing: `stubs=True` takes
  that along. Also for a list, or items from `e.scope.get_labels()` and `get_lines()`.
- Find symbols with `kc lib LM358` (part of the name) or a glob, `kc lib 'Device:C*'` (with a library: much faster), and see
  the pins with `kc describe Device:LED`.
- `wire`: KiCad draws all wires of a block together, round symbols and texts, so put what belongs together in one block. An end
  may also be a label or a sheet's pin (an object: what `e.label` returns, or from `e.scope`). With an (x, y) among the points
  it goes just there, through whatever is in the way: only where KiCad finds no good way.
  Between two pins in line it goes straight, through the open ends of other wires that lie on the way (of a net with no other pin, or the same
  net) and says so; KiCad's own way would go round them and leave them open. An end of a net with other pins is not met: that would be a short.
- Pins that touch are joined, and so is a pin or a wire's end on a wire. Two wires that only cross are not. Junctions come and go
  by themselves; the no-connect of a pin goes when it gets a wire, label, power symbol or a new part's pin.
- A stub leads out of the pin, and `power` points that way: ground stands upright only at a pin that points down. Elsewhere wire
  the pin to an (x, y) and put it there. `power('PWR_FLAG', ...)` hides its words: they would lie on the labels beside it.
- A sheet file used several times is one drawing: an edit on it changes all uses, parts and nets. Only `variant=` and references are for
  the one use. A part placed there is `U?` in the others until they are numbered, below.
- Design variants: without `variant=`, `set` changes the default one, also while the person sees another (`kc status` tells). One
  with a value of its own keeps it: `set`, `kc describe` and `kc parts` name those. If it is not clear which they mean, ask.
- Not done here: buses, new design variants, what a variant sets on a whole sheet, new projects. Ask the person. New sheets and
  own symbols: below.

## Where to put things

    kc py <<'EOF'
    for p in sch.part('U2').pins: print(p, p.name, p.at, p.out, p.net)     # out: the way a wire leaves, y down
    print(sch.free(40, 25, near='U2.4'))     # (x1, y1, x2, y2) of the nearest free place, 40 x 25 mm. near=(x, y): with sheet=
    EOF

Don't squeeze parts between an IC and the wires beside it: draw the whole circuit in a free place, with the same label there and
at the pin. An R or C with a label or power symbol at each end takes 15 x 20 mm.

- A wire: within a circuit, and to a pin it stands beside, as a decoupling capacitor to its supply's wire.
- A power symbol: supplies and ground, one at each pin. A supply that has none: its label.
- The same label at both ends: what goes far or past other parts. KiCad refuses only the worst wires (then nothing of the block
  is done); one that `crosses 3` or leads round a part is better a label too.

Signals left to right, supplies up, ground down: a capacitor to ground hangs below its signal. `angle` turns a symbol from how the
library has it: `Device:C` and `Device:R` stand, pin 1 on top (`angle=90`: lying, pin 1 left); an LED lies, pin 1 (K) left
(`angle=90`: K below).
Look at the neighbours first (`kc look --sch U2`) and do as they do; take the footprint and fields of a like part
(`kc parts 'C*'`).

A library symbol that changed after it was placed (`lib_symbol_mismatch` in `kc erc`): `kc update U1`, [board.md](board.md), From the libraries.

## Numbers for parts

`place` numbers a part in the use of the sheet that it is placed in. What has no number (`R?`) in some use gets one, power symbols too, by

    kc annotate [SHEET ...] [--dry]     # the next free numbers, page by page
    kc annotate --by-use                # C314 in the third use of a sheet file is what C14 is in the numbered one; --by-use 1000: C3014
    sch.annotate(3, 'mic4', by_use=100, dry=False)     # the same in a script

A number that is there never changes. The units of a part stay together, in each use as in the numbered one. With `--by-use` a number that is taken
gives way to the next free one of its hundred: for C101, C201, ... all along, run it before anything on that sheet has a number (`ref='C?'`).

## Names of nets

`kc rename OLD NEW` does all of it: labels on every sheet, sheet pins, the board. In a block: `e.rename_net('SDA', 'I2C_SDA')`,
then `kc sync`. One label only (this splits the net if others keep the name):

    with sch.edit('Rename a label', sheet=2) as e:
        label, = [l for l in e.scope.get_labels() if l.text.value == 'SDA' and l.position.x == 100330000]   # nm
        label.text.value = 'SDA_3V3'
        e.update(label, e.scope)

A net named by a power symbol has that symbol's name: place another symbol instead. One called `Net-(U1-OUT)` has no name:
put a label on it.

## Own symbols

A box with pins, saved into a library of the project (made, with its row in the table, if the project has none of that name). No undo takes it back.

    session.symbol('mine:SPH0655', left=['SEL:input', 'WS=1:input'], right=['BCLK:input', 'DATA:output'],
                   top=['VDD:power_in'], bottom=['GND:power_in'], reference='MK', footprint='mine:MIC', datasheet='https://...')
    with sch.edit('A mic') as e: e.place('mine:SPH0655', at=(120.65, 63.5))

A pin is `'NAME'`, `'NAME=NUMBER'`, `'NAME:TYPE'` or `'NAME=NUMBER:TYPE'`; the type is `input output bidirectional tristate passive free
unspecified power_in power_out open_collector open_emitter no_connect` (`passive` if left out). Unnumbered pins are numbered 1, 2, ... in the
order left, right, top, bottom, skipping numbers given: **it prints each pin with its number, check them against the footprint's pads.** The body
is sized for the names, its pins 2.54 apart and 2.54 long, on the grid, with fields above and below as in KiCad's own libraries. Several units, a box
for each: `units=[dict(name='Bank 0', left=[...], right=[...]), dict(name='Power', top=[...]), ...]` in place of the sides. Placed one by one, with one number:
`u = e.place('mine:FPGA', at=...)`, then `e.place('mine:FPGA', at=..., unit=2, ref=u.ref)`, also on another sheet, in a block of its own. Other
shapes, or a drawing: the raw way below, from a stock symbol or from nothing; both are saved with `session.client.save_library_symbol(s)`.

A hidden power pin (`pin.visible = False`) **joins the global net of its own name**, whatever is drawn to it: a buffer's supply became `VDD`.
Keep every pin visible; if one must be hidden, check `kc nets` after placing. From nothing, set what a stock symbol has (look at one:
`session.client.get_library_symbol('Sensor_Audio:SPH0645LM4H')`):
- the symbol: `show_pin_names = show_pin_numbers = True` and `proto.pin_name_offset.value_nm = 508000` (else no names, numbers);
  the fields (`reference_field`, `value_field`) `visible` and `proto.allow_auto_place = True` (else both texts stay on the body when placed),
  text size 1.27 mm (`text.attributes.size`); a `SchematicSymbolChild` has `unit` and `body_style` 1 for all its items;
- a pin: `visible = True`, `name_text_size = number_text_size = 1270000`, `orientation` the way the pin points *into* the body, so
  `SPO_RIGHT` for one on the left; its `position` is the outer end, in nm, **y down** (a pin on top has a negative y: the stock microphone's VDD
  is at -7.62 mm);
- the body: a `SchematicGraphicShape` whose `proto.shape.rectangle` has the corners, stroke 254000 nm, and
  `proto.shape.attributes.fill.fill_type = GFT_FILLED_WITH_BACKGROUND_BODY_COLOR` (the yellow one).
`kc erc` says `lib_symbol_mismatch` for an own symbol that was placed in the same session, until the schematic is saved and opened again: KiCad
compares the pins of its copy in the library and in the sheet in another order. It means nothing here.

A stock symbol with a pin of another type (two microphones on one data line: `EPT_OUTPUT` makes an ERC error, `EPT_TRISTATE` does not):

    from kipy.proto.common.types.base_types_pb2 import ElectricalPinType as E
    s = session.client.get_library_symbol('Device:R')               # any symbol the libraries have
    s.proto.id.library_nickname, s.proto.id.entry_name = 'mine', 'R_TRI'
    s.pins[0].electrical_type = E.EPT_TRISTATE                      # E.keys() lists the types
    session.client.save_library_symbol(s)

## New sheets

A sheet is a sheet symbol; the file is made when the schematic is saved. Its page number is the next free one. With the file name of a sheet that is
there it is another use of that. Sheets inside of it, and those that a person numbered twice, get a number of their own by `kc annotate --pages`.

    from kipy.schematic_types import SheetPin, SheetSymbol
    from kipy.proto.schematic.schematic_types_pb2 import SheetSide
    from kicad_agent.schematic import vec
    sheet = SheetSymbol()
    sheet.position, sheet.size = vec((20.32, 20.32)), vec((25.4, 12.7))
    sheet.name_field.text.value, sheet.filename_field.text.value = 'Power', 'power.kicad_sch'
    with sch.edit('A sheet') as e: e.create(sheet)
    with sch.edit('Its parts', sheet='Power') as e:            # parts, wires and labels as on any sheet
        r = e.place('Device:R', at=(50.8, 50.8))
        e.label('IN', r.pin(1), kind='hierarchical', stub=2.54)     # the sheet's own side of a connection

The sheet's side of it is a pin on the symbol (add it in the root sheet's block, one per hierarchical label, same text):

    sheet = next(s for s in sch.api.get_sheet_symbols() if s.name_field.text.value == 'Power')
    pin = SheetPin()
    pin.text.value, pin.side, pin.position = 'IN', SheetSide.SHS_LEFT, vec((20.32, 25.4))     # on the symbol's left edge
    sheet.pins = [*sheet.pins, pin]
    with sch.edit('Sheet pin') as e: e.update(sheet)

## A new project

    kc start --new /work/second/second            # makes the directory, an empty schematic and board, and leaves them open without a window
    kc start --new /work/second/second --window   # in a window of its own on the person's screen, beside the others: only if they want that

It needs a directory of its own. Then go on there (`cd /work/second`, or `kc -p /work/second`). A project has
libraries of its own: those of `mine` are not in the new one (add their rows again, copy `mine.pretty` and `mine.kicad_sym`).

## Reading

    sch.parts(sheet=None, power=False)   # Part: ref, value, at, sheet, pins, fields()
    sch.part('U1').pin('VDD')            # Pin: at, out, name, number, type, net
    sch.net_pins()                       # {net: [Pin]}; a pin alone is in a net `unconnected-(...)`, one with no net under None
    sch.sheets()
    before = sch.circuit(); ...; print(sch.compare(before))     # what is joined otherwise now, whatever the names of the nets; [] if nothing
                                                                # also over days: `kc circuit > before.json`, `kc circuit --compare before.json`
