# Editing the board

A point is `'U2.1'` (a pad) or `(x, y)` in mm as KiCad's status bar shows it.

    with pcb.edit('What it does') as e:
        e.move('C5', to=(120, 80), angle=90)        # or by=(dx, dy), or near='U2.1': the closest free place
        e.text('C5', by=(0, -1.5), angle=0)         # its reference, or field='value'; to=, visible=
        e.track('C5.2', (122, 80.7), width=0.3)     # layer='F.Cu', net of the first pad, width of the net's class
        e.track('C5.1', (118, 80), (116, 78), 'U2.1')   # from pad to pad, through points
        e.via((122, 80.7), net='GND')               # size of the net's class, or diameter=, drill=
        e.unroute('SCL')                            # its tracks and vias
        e.remove('TP3', stubs=True)
        e.assign(pcb.no_net(), 'SCL')               # tracks, vias, zones: here those without a net
        e.flip('C6')                                # to the other side; after its other edits
    pcb.refill()                                    # or `kc refill`: zones do not follow edits by themselves

- `move` says which parts it now overlaps and how many track ends no longer meet its pads. Tracks do not follow a part.
- `move` and `remove` list the tracks and vias left hanging: those that lead from the pad to nothing else than one more pad,
  branch or plane. `stubs=True` removes them too.
- A pad with a hole may be what joins tracks on two layers. Then the part's going opens a connection between others: it says
  "open now at x,y" and keeps those tracks; a via there closes it.
- `near` looks at courtyards only, not at tracks: look at the result.
- `track` draws straight lines where told and checks nothing: `kc drc` does. There is no router. For more than short hops
  ask the person to route, after showing them the net (`kc show NET`).
- Zones: refill before `kc look`, `kc drc` or gerbers matter. It is an undo step of its own. A zone that was never filled looks
  like no zone: `pcb.unfilled()`.

## From the schematic

`kc sync` is "Update PCB from Schematic" with both documents as they are open; nothing needs saving. It names the new parts,
which KiCad drops beside the board: place them. It is one undo step. Parts are matched by their link to the symbol;
`--by-reference` for boards that lost it.

KiCad gives a net's new name to the copper that touches a pad. Loose copper ends without a net: `sync` warns, with places.
`kc rename` gives it the new one.

## Reading

    pcb.parts()                  # Footprint: ref, at, angle, side, lib, pads, text_at, box()
    pcb.pad('U1.3').at
    pcb.routing('/SCL')          # pads, groups (pads that copper joins), length, widths, layers, vias, zones, items
    pcb.outline()

## Good placement

A decoupling capacitor goes at the pin it serves, its ground pad with a via beside it. Turn parts so that joined pads face
each other. Look before (`kc look U2`) and after.
