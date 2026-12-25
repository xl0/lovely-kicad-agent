# Editing the board

A point is `'U2.1'` (a pad) or `(x, y)` in mm as KiCad's status bar shows it.

    with pcb.edit('What it does') as e:
        e.move('C5', to=(120, 80), angle=90)        # or by=(dx, dy), or near='U2.1': the closest free place
        e.move('J1', to='U2.7', pad='3', angle=0)   # pad='3': it is that pad that goes there (or by); angle alone: turns about it
        e.text('C5', by=(0, -1.5), angle=0)         # its reference, or field='value'; to=, visible=
        e.track('C5.2', (122, 80.7), width=0.3)     # layer='F.Cu', net of the first pad, width of the net's class
        e.track('C5.1', (118, 80), (116, 78), 'U2.1')   # from pad to pad, through points
        e.via((122, 80.7), net='GND')               # size of the net's class, or diameter=, drill=
        e.unroute('SCL')                            # its tracks and vias
        e.remove('TP3', stubs=True)
        e.assign(pcb.no_net(), 'SCL')               # tracks, vias, zones: here those without a net
        e.flip('C6')                                # to the other side; after its other edits
        e.zone('GND', 'B.Cu', [(100, 80), (140, 80), (140, 110), (100, 110)])   # layers: one name or a list; clearance=, min_width=, priority=
        e.outline((100, 80), (140, 110))            # Edge.Cuts: two corners a rectangle, more a closed loop; layer=, width=
        e.note('rev A', (120, 112), layer='B.SilkS', size=1.5)    # a text of its own (`e.text` is a part's)

- Anything else made with `e.create(item)` (kicad-python's objects) is named in the report too, as `+ shape Edge.Cuts ...`. Its net:
  `e.assign([zone], 'GND')` takes a name; `pcb.net('GND')` only completes one to its full name (a string, not a `Net`).
- `move` says which parts it now overlaps and how many track ends no longer meet its pads. Tracks do not follow a part.
- `move` and `remove` list the tracks and vias left hanging: those that lead from the pad to nothing else than one more pad,
  branch or plane. `stubs=True` removes them too.
- A pad with a hole may be what joins tracks on two layers. Then the part's going opens a connection between others: it says
  "open now at x,y" and keeps those tracks; a via there closes it.
- `near` looks at courtyards (their corners, so parts at odd angles are no wider than they are) and stays inside the outline, not at
  tracks: look at the result. A point outside the outline finds nothing, and it says so.
- `track` draws straight lines where told and checks nothing: `kc drc` does. For more than short hops: `kc route`,
  [routing.md](routing.md).
- Zones that an edit touches are filled anew in the same undo step. What else is out of date `kc drc` and `kc export gerbers`
  fill, and say so; `kc undo` takes it back with your last edit. Before a picture of the copper: `kc refill`.

## From the schematic

`kc sync` is "Update PCB from Schematic" with both documents as they are open; nothing needs saving. It names the new parts,
which KiCad drops beside the board: place them. Footprints whose symbol is gone are removed: see `kc sync --dry` first. Parts
are matched by their link to the symbol; `--by-reference` for boards that lost it. It tells in full what is changed on parts that were
there (a footprint field, a group, ...) and counts what is routine (fields and pins of new parts, sheet names and unit metadata): `--verbose` lists all. Copper goes to another net with its pads;
if some is left without a net, `sync` warns.
What it cannot do (a footprint that is in no library of the table, say) it names last, one part each, and it ends with exit code 1: the
board is not up to date then, and that part is not on it.

## Net classes, stackup

The project's net classes and the board's stackup are not edits: no undo, so keep what you read, and put it back if it came out wrong.
Net classes live in the project's `.kicad_pro`, which KiCad writes with its other files.
`e.track` and `e.via` take the width and size of the net's class as it is then.

    from kipy.project_types import NetClassAssignments, NetClassPatternAssignment
    project = pcb.api.get_project()
    for c in project.get_net_classes(): print(c.name, c.track_width, c.clearance, c.via_diameter, c.via_drill)    # nm
    power = next(c for c in project.get_net_classes() if c.name == 'POWER')
    power.track_width = 600000
    project.set_net_classes([power])                         # merges by name; the Default class is 'Default'
    rule = NetClassPatternAssignment()
    rule.pattern, rule.netclass = '/DATA*', 'POWER'          # an empty netclass removes the pattern
    project.set_net_class_assignments(NetClassAssignments(pattern_assignments=[rule]))
    pcb.api.get_netclass_for_nets(pcb.api.get_nets())        # {net name: NetClass}, what applies after all of it

Net classes that the schematic gives by a directive label are not in `get_net_class_assignments`, but in `get_netclass_for_nets`.
The stackup (layers, thicknesses, materials): a dielectric's thickness is in two places, change both:

    stackup = pcb.api.get_stackup()
    core = next(l for l in stackup.layers if l.type == 2)    # BSLT_DIELECTRIC; l.layer, l.thickness (nm), l.material_name
    core.thickness = core.dielectric.layers[0].thickness = 1000000
    pcb.api.update_stackup(stackup)                          # copper layers are enabled to match; a layer with items on it is refused

## Own footprints

KiCad's API cannot save a footprint yet; this is the stopgap until it can. A footprint is a `.kicad_mod` file in a `.pretty` folder, and the
folder is a library in the project's table.

1. Make `mine.pretty` in the project's directory and write `mine.pretty/PAD2.kicad_mod` in it (start from a stock footprint's file: the
   libraries' `.pretty` folders have them).
2. Add the library, once (it writes the project's `fp-lib-table`):

       kc py <<'EOF'
       from kipy.common_types import LibraryTableEntry
       from kipy.proto.common.types.library_types_pb2 import LibraryTableScope as S, LibraryType as T
       row = LibraryTableEntry()
       row.nickname, row.uri, row.type = 'mine', '${KIPRJMOD}/mine.pretty', T.LT_FOOTPRINT
       session.client.add_library_table_entry(row, S.LTS_PROJECT)
       EOF
3. `kc lib --footprints 'mine:*'` lists what it has. In a KiCad without a window do it before any reload: until some lookup of footprints
   was made, "nobody to answer ReloadLibrary". (Symbols likewise: `kc lib 'mine:*'`.)
4. After a change of a file, `session.client.reload_library(T.LT_FOOTPRINT, S.LTS_PROJECT, ['mine'])`, then `session.client.wait_for_libraries()`. A
   changed file was seen without it in a test; the reload makes sure.

`mine:PAD2` is then a footprint like the others: `e.set('R1', footprint='mine:PAD2')` in the schematic, `kc sync`; look at it on the board.
Custom pads, rings of copper and paste arcs written in the file came out right, at 0 and at 37 degrees.

## Reading

    pcb.parts()                  # Footprint: ref, at, angle, side, lib, pads, text_at, box()
    pcb.pad('U1.3').at
    pcb.routing('/SCL')          # pads, groups (pads that copper joins), length, widths, layers, vias, zones, items
    pcb.outline()

## Good placement

A decoupling capacitor goes at the pin it serves, its ground pad with a via beside it. Turn parts so that joined pads face
each other. Look before (`kc look U2`) and after.
