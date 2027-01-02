# Sheets, a new project

## A new project

    kc start --new /work/second/second            # makes the directory, an empty schematic and board, and leaves them open without a window

Then go on there (`cd /work/second`, or `-p`). `--window`: in a window on the person's screen, only if they want that. Own libraries of another project are not in it.

## New sheets, parts to another one

One block for all of it, without other edits: one undo step over all sheets.

    kc py <<'EOF'
    with sch.edit('Power and connectors on sheets of their own', sheet=1, same=True) as e:   # sheet=: the one that is redrawn
        e.new_sheet('Power', at=(30.48, 20.32))              # its box about here; file power.kicad_sch (or file=). inside='Power': its box on that sheet
        e.new_sheet('Connectors', at=(101.6, 20.32))
        e.to_sheet((92, 18, 339, 98), 'Power')               # all that is drawn in the area x1, y1, x2, y2
        e.to_sheet(['J3', 'J5', 'C4'], 'Connectors')         # or parts, with the wires, labels and power symbols among them; also to a sheet that is there
        e.sheet_pins()                                       # all nets with global labels go by sheet pins now, but for supplies
    EOF

Look first (`kc look --sch --all --sheet 1`): areas are best where the drawing has frames. Tell the person before a large one: everything moves. Then look at every sheet, and `kc sync`.

- `same=True` always: if any pin came to be joined to others, all is taken back and it says which.
- `to_sheet` keeps each part, so its footprint. A wire to what stays is cut: a global label at both ends; so call `sheet_pins` after it, which replaces them.
- `e.sheet_pins('SDA', 'SPI_*')`: only these. `e.sheet_pins('SDA', 'SCL', sheets=['MCU', 'Power'])`: these go from one to the other; put a label at the pin first where there is none.
- Put boxes that share many nets side by side.
- The nets have other names then (`/SDA`, `/Power/SDA`): "net class lost" means that rules went with the name. Give the classes patterns for the new names ([rules.md](rules.md)).

## A sheet used several times

It is one drawing: an edit on it changes all uses, parts and nets. Only `variant=` and references are for the one use. Parts placed there are `U?` in the other uses until

    kc annotate                         # the next free numbers, page by page; --dry
    kc annotate --by-use                # C314 in the third use is what C14 is in the numbered one. Run it before anything there has a number (`ref='C?'`)
    kc annotate --pages                 # a page number of its own for each sheet

Another use of a sheet that is there, with a pin by hand:

    from kipy.schematic_types import SheetPin, SheetSymbol
    from kipy.proto.schematic.schematic_types_pb2 import SheetSide
    from kicad_agent.schematic import vec
    box = SheetSymbol()
    box.position, box.size = vec((20.32, 20.32)), vec((25.4, 12.7))
    box.name_field.text.value, box.filename_field.text.value = 'Channel 2', 'channel.kicad_sch'      # the file of the first
    with sch.edit('A second channel', sheet=1) as e: e.create(box)
    box = next(s for s in sch.api.for_sheet(sch.sheet(1)).get_sheet_symbols() if s.name_field.text.value == 'Channel 2')
    pin = SheetPin()
    pin.text.value, pin.side, pin.position = 'IN', SheetSide.SHS_LEFT, vec((20.32, 25.4))     # on the box's left edge; `IN`: a hierarchical label on the sheet
    box.pins = [*box.pins, pin]
    with sch.edit('Sheet pin') as e: e.update(box)

Then `e.wire('U1.3', pin)` with the pin read again from `get_sheet_symbols()`.
