# Own symbols and footprints, updates from the libraries

Saved into a library of the project (`mine`, made if the project has none of that name). No undo takes that back.

## Own symbols

    session.symbol('mine:SPH0655', left=['SEL:input', 'WS=1:input'], right=['BCLK:input', 'DATA:output'],
                   top=['VDD:power_in'], bottom=['GND:power_in'], reference='MK', footprint='mine:MIC', datasheet='https://...')
    with sch.edit('A mic') as e: e.place('mine:SPH0655', at=(120.65, 63.5))

A box with pins. A pin is `'NAME'`, `'NAME=NUMBER'`, `'NAME:TYPE'` or `'NAME=NUMBER:TYPE'`; the type is `input output bidirectional tristate passive free unspecified
power_in power_out open_collector open_emitter no_connect` (`passive` if left out). Unnumbered pins are numbered 1, 2, ... in the order left, right, top, bottom:
**it prints each pin with its number, check them against the footprint's pads.**

Several units: `units=[dict(name='Bank 0', left=[...], right=[...]), dict(name='Power', top=[...]), ...]` in place of the sides. Placed one by one, with one number:
`u = e.place('mine:FPGA', at=...)`, then `e.place('mine:FPGA', at=..., unit=2, ref=u.ref)`.

A stock symbol changed (a pin of another type):

    from kipy.proto.common.types.base_types_pb2 import ElectricalPinType as E
    s = session.client.get_library_symbol('Device:R')
    s.proto.id.library_nickname, s.proto.id.entry_name = 'mine', 'R_TRI'
    s.pins[0].electrical_type = E.EPT_TRISTATE                      # E.keys() lists the types
    session.client.save_library_symbol(s)

A hidden power pin (`pin.visible = False`) **joins the global net of its own name**, whatever is drawn to it: keep every pin visible.
`kc erc` says `lib_symbol_mismatch` for an own symbol placed in the same session, until the schematic is saved and opened again. It means nothing then.

## Own footprints

    session.footprint('mine:HDR2_1.2', like='Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical', drill=1.2, size=2.0)
    from kicad_agent.boardsetup import pad   # pad(number, x, y, diameter or (w, h), drill=, shape=); no number and drill=size: a bare hole
    mic = session.footprint('mine:MIC', [pad('', 0, 0, 0.6, drill=0.6), pad(1, -1.5, -1.5, 0.8), pad(2, 1.5, -1.5, 0.8), pad(3, 0, 1.7, 0.8)])

Then `e.set('MK1', footprint='mine:MIC')` in the schematic, `kc sync`, `kc look MK1`, `kc drc`. `overwrite=True` replaces one. In the person's KiCad a new library makes their DRC say
"library not enabled" for the board's other libraries: do it in a KiCad without a window if you can.
What else it needs, such as silkscreen, a courtyard, a keep-out, is added to the returned object with kicad-python (`fp.add_item(shape)`, then
`session.client.save_library_footprint(fp, overwrite=True)`). 3D models: set whole vectors, `m.offset = Vector3D.from_xyz(0, 0.77, 0)`; `m.offset.y = 0.77` changes a copy and is lost.

## Updates from the libraries

A placed symbol or footprint is a copy: when its library changes it stays as it was, and `kc erc` says `lib_symbol_mismatch`, `kc drc` `lib_footprint_mismatch`.

    kc update                        # which parts differ, and what an update would change in each. Changes nothing
    kc update U1 'C*'                # does it: symbols and footprints, one undo step for each document; --dry: only tells; --symbols, --footprints
    kc update --all --footprints     # all that differ, but for locked parts

What the person has of their own stays: references, values, places, nets, fields they changed. A part whose nets or tracks would come off is left alone and named; `--anyway` if that is
wanted, then join the pins and route those pads again. After it: `kc sync` if it says so, `kc erc`, `kc drc`.
