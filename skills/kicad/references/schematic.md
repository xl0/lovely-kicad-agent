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
        e.text('R3', 'value', by=(0, 2.54))    # from where it is; or to=. 'reference', a field; angle=0 or 90 to read, visible=
        e.autoplace('R3')                      # KiCad places all its texts beside it; it sees only the part: look
    with sch.edit('No C9', sheet=2) as e:      # not in one block with a move
        e.remove('C9', stubs=True)

- `place`: `at` + `by` is where the symbol's origin goes, or its pin `pin`. `ref` is the next free one if left out.
  `angle` is counter-clockwise, `mirror='x'` (upside down) or `'y'`.
- `move` takes the wires along, not the power symbols (name them too), and leaves all connections as they are. If the new place
  would connect or part something, nothing is done and it tells what: try another place. `nets=True` does it all the same, as to
  drop a two-pin part into a wire. `wires=False` leaves the wires behind.
- `remove` leaves the part's wires, and lists what of them, labels and power symbols now serves nothing: `stubs=True` takes
  that along. Also for a list, or items from `e.scope.get_labels()` and `get_lines()`.
- Find symbols with `kc lib LM358` (part of the name) or a glob, `kc lib 'Device:C*'` (with a library: much faster), and see
  the pins with `kc describe Device:LED`.
- `wire`: KiCad draws all wires of a block together, round symbols and texts, so put what belongs together in one block. An end
  may also be a label or a sheet's pin (an object: what `e.label` returns, or from `e.scope`). With an (x, y) among the points
  it goes just there, through whatever is in the way: only where KiCad finds no good way.
- Pins that touch are joined, and so is a pin or a wire's end on a wire. Two wires that only cross are not. Junctions come and go
  by themselves; the no-connect of a pin goes when it gets a wire, label, power symbol or a new part's pin.
- A stub leads out of the pin, and `power` points that way: ground stands upright only at a pin that points down. Elsewhere wire
  the pin to an (x, y) and put it there.
- A sheet used twice is one drawing: an edit on it changes both, parts and nets. Only `variant=` and references are for the one
  use. A part placed there is `U?` on the other: `place` names those, give each a free one in a block of its own:
  `e.set(next(p for p in sch.parts('3') if p.ref == 'U?'), new_ref='U7')`, with the page number or name of that use.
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

KiCad's API saves a symbol into a library of the project's table. Changes go into the library at once and no undo takes them back.
The symbol is then there for `e.place('mine:TWO', ...)`, `kc describe mine:TWO`, `kc lib 'mine:*'`.

    from kipy.common_types import LibraryTableEntry
    from kipy.geometry import Vector2
    from kipy.proto.common.types.base_types_pb2 import ElectricalPinType as E
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope as S, LibraryType as T
    from kipy.schematic_types import SchematicPin, SchematicSymbol
    row = LibraryTableEntry()
    row.nickname, row.uri, row.type = 'mine', '${KIPRJMOD}/mine.kicad_sym', T.LT_SYMBOL
    session.client.add_library_table_entry(row, S.LTS_PROJECT)      # writes the project's sym-lib-table; once
    session.client.create_library(T.LT_SYMBOL, S.LTS_PROJECT, 'mine')       # makes the file; once
    new = SchematicSymbol()                                         # from nothing: a body (`SchematicGraphicShape`) is more of the same
    new.proto.id.library_nickname, new.proto.id.entry_name = 'mine', 'TWO'
    new.reference_field.text.value, new.value_field.text.value = 'U', 'TWO'
    new.footprint_field.text.value = 'mine:MIC_SOUNDHOLE'           # optional
    for number, y, kind in ('1', -2.54, E.EPT_INPUT), ('2', 2.54, E.EPT_TRISTATE):
        pin = SchematicPin()                                        # position and length in nm, in the symbol's own frame, y up
        pin.number, pin.name, pin.electrical_type, pin.length, pin.position = number, 'P' + number, kind, 2540000, Vector2.from_xy(-5080000, round(y * 1e6))
        new.add_item(pin)
    session.client.save_library_symbol(new)

A stock symbol with a pin of another type (two microphones on one data line: `EPT_OUTPUT` makes an ERC error, `EPT_TRISTATE` does not):

    s = session.client.get_library_symbol('Device:R')               # any symbol the libraries have
    s.proto.id.library_nickname, s.proto.id.entry_name = 'mine', 'R_TRI'
    s.pins[0].electrical_type = E.EPT_TRISTATE                      # E.keys() lists the types
    session.client.save_library_symbol(s)

## New sheets

A sheet is a sheet symbol; the file is made when the schematic is saved. Its page number is the next free one.

    from kipy.schematic_types import SheetPin, SheetSymbol
    from kipy.proto.schematic.schematic_types_pb2 import SheetSide
    from kicad_agent.schematic import vec
    sheet = SheetSymbol()
    sheet.position, sheet.size = vec((20.32, 20.32)), vec((25.4, 12.7))
    sheet.name_field.text.value, sheet.filename_field.text.value = 'Power', 'power.kicad_sch'
    with sch.edit('A sheet') as e: e.create(sheet)
    page = next(n for n, name, *_ in sch.sheets() if name == 'Power')
    with sch.edit('Its parts', sheet=int(page)) as e:               # parts, wires and labels as on any sheet
        r = e.place('Device:R', at=(50.8, 50.8))
        e.label('IN', r.pin(1), kind='hierarchical', stub=2.54)     # the sheet's own side of a connection

The sheet's side of it is a pin on the symbol (add it in the root sheet's block, one per hierarchical label, same text):

    sheet = next(s for s in sch.api.get_sheet_symbols() if s.name_field.text.value == 'Power')
    pin = SheetPin()
    pin.text.value, pin.side, pin.position = 'IN', SheetSide.SHS_LEFT, vec((20.32, 25.4))     # on the symbol's left edge
    sheet.pins = [*sheet.pins, pin]
    with sch.edit('Sheet pin') as e: e.update(sheet)

## A new project

In a KiCad without a window (a person's KiCad: ask them). Save what is open first; the new project's directory is made too.

    from google.protobuf.empty_pb2 import Empty
    from kipy.proto.common.commands.project_commands_pb2 import CloseAllDocuments
    from kipy.proto.common.types.base_types_pb2 import DocumentType as D
    c = session.client
    c._client.send(CloseAllDocuments(), Empty)                  # another project's documents are in the way: refused otherwise
    c.create_document('/work/second/second.kicad_sch', D.DOCTYPE_SCHEMATIC)
    c.create_document('/work/second/second.kicad_pcb', D.DOCTYPE_PCB)
    c.get_schematic().save(); c.get_board().save()              # now the files and `second.kicad_pro` are there

`sch` and `pcb` of that script are the old project's and gone: go on in a new `kc` in `/work/second` (`kc start`, then as always). A project has
libraries of its own: those of `mine` are not in the new one (add their rows again, copy `mine.pretty` and `mine.kicad_sym`).

## Reading

    sch.parts(sheet=None, power=False)   # Part: ref, value, at, sheet, pins, fields()
    sch.part('U1').pin('VDD')            # Pin: at, out, name, number, type, net
    sch.net_pins()                       # {net: [Pin]}; a pin alone is in a net `unconnected-(...)`, one with no net under None
    sch.sheets()
