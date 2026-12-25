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

- `move` says which parts it now overlaps and how many track ends no longer meet its pads. Tracks do not follow a part.
- `move` and `remove` list the tracks and vias left hanging: those that lead from the pad to nothing else than one more pad,
  branch or plane. `stubs=True` removes them too.
- A pad with a hole may be what joins tracks on two layers. Then the part's going opens a connection between others: it says
  "open now at x,y" and keeps those tracks; a via there closes it.
- `near` looks at courtyards only, not at tracks: look at the result.
- `track` draws straight lines where told and checks nothing: `kc drc` does. For more than short hops: `kc route`,
  [routing.md](routing.md).
- Zones that an edit touches are filled anew in the same undo step. What else is out of date `kc drc` and `kc export gerbers`
  fill, and say so; `kc undo` takes it back with your last edit. Before a picture of the copper: `kc refill`.

## From the schematic

`kc sync` is "Update PCB from Schematic" with both documents as they are open; nothing needs saving. It names the new parts,
which KiCad drops beside the board: place them. Footprints whose symbol is gone are removed: see `kc sync --dry` first. Parts
are matched by their link to the symbol; `--by-reference` for boards that lost it. Copper goes to another net with its pads;
if some is left without a net, `sync` warns.
What it cannot do (a footprint that is in no library of the table, say) it names last, one part each, and it ends with exit code 1: the
board is not up to date then, and that part is not on it.

## Reading

    pcb.parts()                  # Footprint: ref, at, angle, side, lib, pads, text_at, box()
    pcb.pad('U1.3').at
    pcb.routing('/SCL')          # pads, groups (pads that copper joins), length, widths, layers, vias, zones, items
    pcb.outline()

## Good placement

A decoupling capacitor goes at the pin it serves, its ground pad with a via beside it. Turn parts so that joined pads face
each other. Look before (`kc look U2`) and after.
