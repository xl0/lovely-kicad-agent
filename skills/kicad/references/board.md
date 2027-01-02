# Editing the board

A point is `'U2.1'` (a pad) or `(x, y)` in mm as KiCad's status bar shows it.

    with pcb.edit('What it does', clean=True) as e:     # clean: all of it or, if anything speaks against it, nothing (below)
        e.move('C5', to=(120, 80), angle=90)        # or by=(dx, dy), or near='U2.1': the closest free place; several: ['C5', 'C6']
        e.move('J1', to='U2.7', pad='3', angle=0)   # pad='3': it is that pad that goes there; angle alone: turns about it
        e.flip('C6')                                # to the other side, mirrored left to right. Give place and angle after it
        e.text('C5', by=(0, -1.5), angle=0)         # its reference, or field='value'; to=, visible=, size=; 'R*'; free=True: to the first free place beside it.
                                                    # angle counts from the part
        e.track('C5.1', (118, 80), 'U2.1', width=0.3)   # from pad to pad, through points. Layer: that of the pad, else F.Cu, or layer=; width: of the net's class
        v = e.via(near='C5.2')                      # where one fits, and a track from that pad to it
        e.via((122, 80.7), net='GND')               # size of the net's class, or diameter=, drill=
        e.track('C6.2', v)                          # a via is a point as well, here for another pad of its net
        e.unroute('SCL')                            # its tracks and vias
        e.remove('TP3', stubs=True)                 # stubs: with the tracks that lead nowhere then; so for move
        e.zone('GND', ['F.Cu', 'B.Cu'], [(100, 80), (140, 80), (140, 110), (100, 110)])     # or 'outline': the board's, inset=0.5; clearance=, min_width=, priority=,
                                                    # solid=True: pads joined without spokes, for amperes
        e.zone(None, ['F.Cu'], [(100, 80), (110, 80), (110, 90)], keepout='copper vias')    # a keep-out; also tracks, pads, footprints
        e.outline((100, 80), (140, 110))            # Edge.Cuts: two corners a rectangle, more a closed loop; replace=True takes the old one away
        e.note('rev A', (120, 112), layer='B.SilkS', size=1.5)
        e.part('MountingHole:MountingHole_3.2mm_M3', 'H1', (105, 85))   # one that has no symbol: holes, fiducials, logos

More than short hops: `kc route`, [routing.md](routing.md). More than a few parts: `kc place`, [placing.md](placing.md).

- `near=` and `pcb.room_for` try the part's angle and that turned by quarters: beside a chip that stands at 45 degrees say `angle=45`, too.
- Tracks do not follow a part: `move` says how many ends no longer meet its pads. `stubs=True`, then lay them anew.
- A wider `e.track` over one that is there leaves that one: `e.remove_double('+5V')` takes it.
- Vias in numbers: `e.vias_in('U26.6')` in an exposed pad, `e.stitch('GND', (80, 50, 120, 90), pitch=5)` between the zones of a net, `e.return_vias('CLK*')`
  beside the layer changes of fast nets. Fill first: `pcb.refill()`.
- Zones that an edit touches are filled by themselves at the end of the script, so one script with ten blocks is quicker than ten scripts. Before a picture of
  the copper: `kc refill`.
- Also there: `e.turn_over()` (the whole board), `e.remove_loose(dry=True)`, `e.assign(pcb.no_net(), 'SCL')`, `e.repeat` ([placing.md](placing.md)). What each takes:
  `kc py <<< 'from kicad_agent.board import BoardEdit; help(BoardEdit.stitch)'`.

## Clean, or not at all

    with pcb.edit('Ground at U5.8', clean=True) as e:
        v = e.via((81.9, 103.9), net='GND'); e.track('U5.8', v)
    for e, at in pcb.first('Place J4', (119, 58), (127.5, 28)): e.move('J4', to=at, angle=90)      # the first place that is clean; no `break`
    for e, p in pcb.first('C12 to U3', *pcb.room_for('C12', near='U3.4')): e.move('C12', to=p, angle=p.angle)

Take it by default: without `clean` it is done all the same, shorts too, and told with a `!`. With it nothing goes to KiCad if anything would be too near, overlap, or join nothing: the script ends there, exit
code 1, with every reason; blocks before it stay. What is meant to be so: `allow=['U5', 'GND', 'overlap']`, by what is in the way or the kind of reason; not to get
an edit through. One change, one block: move, vias and tracks together. `kc drc` when the job is done finds the rest.

## From the schematic

`kc sync` is "Update PCB from Schematic" with both documents as they are open; nothing needs saving. New parts land beside the board: place them. Footprints whose
symbol is gone are removed, and fields, groups and "do not place" come from the schematic over what the board has: look at `kc sync --dry` first. Tracks stay: where a
net was split, or a pad has another net now, the old ones may short: `kc drc`, then `e.unroute`. Exit code 1: the
board is not up to date, and it says why.

## Good placement

A decoupling capacitor goes at the pin it serves, its ground pad with a via beside it. Turn parts so that joined pads face each other. Connectors, switches, lights
and antennas are for the case and the hand: with the person. Look before (`kc look U2`) and after.

## Reading

    pcb.parts()                  # Footprint: ref, at, angle, side, lib, pads, text_at, box()
    pcb.pad('U1.3').at           # on the board. KiCad's own `.item.position` is as seen from the part, unturned
    pcb.routing('/SCL')          # a dict: pads, groups (pads that copper joins), length, widths, layers, vias (how many), zones (their layers), items
                                 # (tracks, vias, pads, in nm: single ones for e.remove)
    pcb.room_for('C12', near='U3.4')    # a list of free places, the nearest first: p.x, p.y, p.angle
    pcb.outline()

## Net classes, own footprints

Net classes, limits, stackup: [rules.md](rules.md). Own footprints, and `kc update` for parts that differ from their library: [libraries.md](libraries.md).
