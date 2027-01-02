# Net classes, limits, stackup

Not edits: no undo, so keep what you read, and put it back if it came out wrong. mm. Net classes live in the project's `.kicad_pro`, which is written with the board.

    pcb.net_classes()                       # {name: {'track', 'clearance', 'via', 'drill', 'pair', 'priority', 'nets'}}; None: as the Default class
    pcb.net_class('POWER', track=0.6)       # changes it, or makes it: clearance=, via=, drill=, pair=(width, gap), priority= (the lower wins)
    pcb.net_class('CLOCK', track=0.3, nets=['/CLK*', '/SCK'])    # and gives it the nets of these patterns; net_class('', nets='/CLK*') takes one away
    pcb.limits(track=0.15, via=0.5, drill=0.3, ring=0.1, clearance=0.15)   # the least the check lets through; none given: what they are
    pcb.stackup()                           # a line for each copper layer and dielectric, top to bottom
    pcb.stackup([0.21, 1.02, 0.21], er=4.5) # the dielectrics' thicknesses: 1.6 mm of four layers; the copper layers are enabled to match

- A pattern holds for a net's whole name with its sheet (`/CPU/D1`): with `*` and `?`, all else as it stands (`/D*_P`), or as a regular expression (`/D[1-8]_.*`, not
  `/D[1-8]_*`), or a bus (`/D[1..8]`).
- A net that is renamed or moves to another sheet may fall out of its class: edits and `kc sync` say `net class lost`. Add a pattern for the new name.
- What applies to a net after all of it, directive labels in the schematic included: `pcb.api.get_netclass_for_nets(pcb.api.get_nets())` (`constituents[0]`).
- KiCad's default limits (0.2 mm track, 0.5 / 0.3 mm via) may be above what a class asks for: lower them, or the check complains of every such track.
- Tracks that lie already keep their width.
