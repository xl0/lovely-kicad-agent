# Editing the board

A point is `'U2.1'` (a pad) or `(x, y)` in mm as KiCad's status bar shows it.

    with pcb.edit('What it does') as e:
        e.move('C5', to=(120, 80), angle=90)        # or by=(dx, dy), or near='U2.1': the closest free place
        e.move(['C5', 'C6'], by=(1, 0))             # several together: overlaps are judged when the block ends, with all of them moved
        e.move('J1', to='U2.7', pad='3', angle=0)   # pad='3': it is that pad that goes there (or by); angle alone: turns about it
        e.text('C5', by=(0, -1.5), angle=0)         # its reference, or field='value'; to=, visible=
        e.text('R*', field='value', visible=False)  # many at once: 'R*' or a list; size= mm; only what differs is changed
        e.text('R*', field='texts', size=0.8, thickness=0.12)  # those drawn in the footprints; thickness= for reference and value too
        e.text('rev*', words='rev B', size=1.5)     # a text of its own, by its words, its place (x, y) or as read: also to=, by=, angle=, remove=True
        e.text('C5', free=True)                     # to the first place round the part that covers no pad, courtyard or text (their real boxes, from KiCad); told if none
        e.track('C5.2', (122, 80.7), width=0.3)     # layer: that of the pad if it is on one only, else F.Cu (`layer=`); net of the first pad; width of its class
        e.track('C5.1', (118, 80), (116, 78), 'U2.1')   # from pad to pad, through points
        e.via((122, 80.7), net='GND')               # size of the net's class, or diameter=, drill=
        v = e.via(near='C5.1')                      # the nearest place where one fits, and a straight track from that pad too; or near=(x, y), net=; within=5 mm
        e.track('C5.1', v)                          # a via is a point as well
        e.vias_in('U26.6')                          # in an exposed pad: a grid pitch=1 mm apart, or at most count=; diameter=, drill=. Each wholly
                                                    # in the pad, its hole off the paste windows, clear of what is on the other side; says what has no room.
                                                    # in_paste=True: under the paste too, for a small QFN with no room between its windows; told: how much of the solder the holes can take
        e.return_vias('CLK*', 'USB_*')              # vias between the planes where these change layers and have none within=1 mm; '*': all but supplies
        e.unroute('SCL')                            # its tracks and vias
        e.remove_loose(dry=True)                    # alone in its block: tracks and vias that lead nowhere; nets ('USB*'), area=. No pad is parted
        e.remove('TP3', stubs=True)
        e.assign(pcb.no_net(), 'SCL')               # tracks, vias, zones: here those without a net
        e.flip('C6')                                # to the other side; after its other edits
        e.turn_over()                               # the whole board over, about the middle of its outline: parts, copper, zones, drawings (not with others in the block)
        e.zone('GND', 'B.Cu', [(100, 80), (140, 80), (140, 110), (100, 110)])   # layers: one name or a list; clearance=, min_width=, priority=
        e.zone('GND', ['F.Cu', 'B.Cu'], 'outline', inset=0.5)       # points='outline': the board's outline (rectangle or closed loop of lines), drawn in
        e.zone(None, ['F.Cu', 'B.Cu'], [(100, 80), (110, 80), (110, 90), (100, 90)], keepout='copper vias')    # a keep-out: no net; also tracks, pads, footprints
        e.outline((100, 80), (140, 110))            # Edge.Cuts: two corners a rectangle, more a closed loop; layer=, width=. One there already: refused,
                                                    # `replace=True` takes the old away. `kc route` refuses on an outline that is not closed
        e.note('rev A', (120, 112), layer='B.SilkS', size=1.5)    # a new text of its own

- Anything else made with `e.create(item)` (kicad-python's objects) is named in the report too, as `+ shape Edge.Cuts ...`. Its net:
  `e.assign([zone], 'GND')` takes a name; `pcb.net('GND')` only completes one to its full name (a string, not a `Net`).
- A track that is told to run on a layer its pad is not on says so (`! C37.2 is on B.Cu, the track on F.Cu`). A block that hides or moves more than 5 texts counts them.
- `move` says which parts it overlaps, as they all stand when the block ends, and how many track ends no longer meet its pads. Tracks do not follow a part.
- `move` and `remove` list the tracks and vias left hanging: those that lead from the pad to nothing else than one more pad,
  branch or plane. `stubs=True` removes them too.
- A pad with a hole may be what joins tracks on two layers. Then the part's going opens a connection between others: it says
  "open now at x,y" and keeps those tracks; a via there closes it.
- `near` looks at courtyards (their corners, so parts at odd angles are no wider than they are) and stays inside the outline, not at
  tracks: look at the result. A point outside the outline finds nothing, and it says so.
- `track` and `via` go where told. What they come too near to is told when the block ends, by the rules that hold there (net classes, custom
  rules, holes, edge, keep-outs), and for a via the nearest place with room:
  `! via /CC2 at 110,50: touches via GND; 0.05 mm from via /D3_N (0.2 asked); room at 109.78,49.49`. No `!` means that `kc drc` finds nothing too
  near either. Zones of other nets are no hit: they are filled anew round it. `kc drc` keeps the last word, on what is not looked at: what a custom
  `physical_clearance` asks to silkscreen, creepage, solder mask that is open over two nets, lengths, pairs, and pads of one part near those of another.
  Rules that KiCad can't tell the place of are taken to hold everywhere, and named.
- The other way round too: a new or changed keep-out or outline, and a part that you moved, name what was there and does not go with them:
  `! in a keep-out 'antenna': track /SCL F.Cu at 89.55,76.5 and 11 more; via GND at 85.02,78.16; 7 pads of U1`, `! too near to C503 where it is now: ...`,
  `! beyond the board's edge or too near to it: ...`. Zones are not named: they are filled anew round a keep-out.
- `! via /CC1 at 85.45,73.98 is of GND now`: KiCad gives a track or via that joins no pad of its net the net of the copper it lies on (a zone will do), and
  no rule check says so. Draw a via and the track that joins it in one block.
- `e.via(near=)` keeps out of pads that are soldered and bare copper, and says which zones of its net it lands on. Its hole stays 0.1 mm from any
  pad with solder paste, 0.15 where there is room (heat pads aside); a via told by hand that comes nearer is warned of. No room: nothing is done, the block ends.
- `e.return_vias`: a signal's return current runs in the nearest plane; where the signal goes to a layer with another plane of the same net, a via beside it
  joins the two. It names places without room (and how far the nearest is: `within=2`), and those between planes of two nets, where a capacitor
  belongs. `kp impedance` (kicad-physics) names the same places and prints the call. For fast nets: a slow one needs none.
- Time, on a board of 2,500 tracks and vias without a window: `return_vias('*')` 3 s (72 s with 31,000), `turn_over` 5 s.
- For more than short hops: `kc route`, [routing.md](routing.md).
- Zones that an edit touches are filled anew in the same undo step. What else is out of date `kc drc` and `kc export gerbers`
  fill, and say so; `kc undo` takes it back with your last edit. Before a picture of the copper: `kc refill`.

## From the schematic

`kc sync` is "Update PCB from Schematic" with both documents as they are open; nothing needs saving. It names the new parts,
which KiCad drops beside the board: place them. Footprints whose symbol is gone are removed: see `kc sync --dry` first. Parts
are matched by their link to the symbol; `--by-reference` for boards that lost it. Where a footprint would go and one of the same reference
and footprint would come, `kc sync` changes nothing and says so; `--anew` if they are meant to be other parts. So too where the
board's footprint of a part is marked 'not in schematic' and a second one would come: take the mark off it.
Fields, groups and the attributes 'exclude from position files / BOM / simulation' and 'do not place' come from the schematic, over what
the board has: `--dry` names the parts; `--keep` leaves them their groups and these attributes. It tells in full what is changed on parts that were
there (a footprint field, a group, ...) and counts what is routine (fields and pins of new parts, sheet names and unit metadata): `--verbose` lists all. It also names the parts whose footprint
is not as in their library any more (pads, number of shapes, 3D models): `sync` leaves those as they are, `kc update` (below) exchanges them.
Copper goes to another net with its pads; if some is left without a net, `sync` warns.
What it cannot do (a footprint that is in no library of the table, say) it names last, one part each, and it ends with exit code 1: the
board is not up to date then, and that part is not on it.

## From the libraries

A placed symbol or footprint is a copy: when its library changes, it stays as it was, and `kc erc` says `lib_symbol_mismatch`, `kc drc`
`lib_footprint_mismatch`. `kc update` is KiCad's "Update Symbols / Footprints from Library", for the documents as they are open:
A net tie that was moved or changed gets that warning too, "Net tie pad groups differ": KiCad writes its group `1,2` back as `1, 2`. The tie
works as before; `kc update REF` mends the spelling.

    kc update                        # which parts differ, and what an update would change in each. Changes nothing
    kc update U1 'C*' --dry          # the same for these
    kc update U1 'C*'                # does it: symbols (all units, on all sheets) and footprints, one undo step for each document.
                                     # A locked part only by its own name, not for a `*`
    kc update --all --footprints     # all that differ, but for locked parts; or --symbols

Parts or `--all` without `--dry` change the documents. Where the library names a 3D model whose file is not there, both say so, and a part
whose old model is there keeps its models.

- What the person has of their own stays: references, values, places, nets, variants, texts on the board, and a symbol's field whose text was
  changed on the sheet (it says "keeps its Footprint"). `--fields Footprint Datasheet` takes the library's all the same, `--texts` its places and
  sizes of texts, `--attributes` DNP, not in BOM and the like, `--overrides` a footprint's clearance, mask, paste and thermal settings.
  3D models are the library's, unless `--keep-models`.
- A symbol is left alone if nets would change, on any sheet and in any design variant (pins that move, come or go, a power symbol that is not global
  any more, pins joined inside), and a footprint if its pads move off their tracks or come to touch copper of other nets. It says which and
  where. If that is wanted: `--anyway`, then join the pins and route those pads again. Zones it does not look at: fill them.
- Units of a part go together or not at all. A symbol's pin map (which pad a pin goes to) stays the schematic's; `--overrides` takes the library's.
- After it: `kc sync` if it says that a symbol has another footprint now or that pads were added or have other numbers; then `kc erc`, `kc drc`.

## Net classes, stackup

The project's net classes and the board's stackup are not edits: no undo, so keep what you read, and put it back if it came out wrong.
Net classes live in the project's `.kicad_pro`, which is written with the board: a change marks it unsaved (the schematic if there is no board).
`e.track` and `e.via` take the width and size of the net's class as it is then.

    from kipy.project_types import NetClass, NetClassAssignments, NetClassPatternAssignment
    project = pcb.api.get_project()
    for c in project.get_net_classes(): print(c.name, c.track_width, c.clearance, c.via_diameter, c.via_drill)    # nm
    power = next(c for c in project.get_net_classes() if c.name == 'POWER')
    power.track_width = 600000
    project.set_net_classes([power])                         # merges by name; the Default class is 'Default'
    clock = NetClass(proto=type(power.proto)())              # a new class: a copy of one (not `NetClass(proto=power.proto)`: that is the same object)
    clock.proto.CopyFrom(power.proto)
    clock.proto.name, clock.priority, clock.track_width = 'CLOCK', 1, 300000     # `name` has no setter; the lower priority number wins
    project.set_net_classes([clock])
    rule = NetClassPatternAssignment()
    rule.pattern, rule.netclass = '/DATA*', 'POWER'          # an empty netclass removes the pattern
    project.set_net_class_assignments(NetClassAssignments(pattern_assignments=[rule]))
    for r in project.get_net_class_assignments().pattern_assignments: print(r.pattern, r.netclass)    # those there are
    pcb.api.get_netclass_for_nets(pcb.api.get_nets())        # {net name: NetClass}, what applies after all of it

A pattern holds for a net's whole name, as a regular expression or with `*` and `?`. A net that is renamed or moves to another sheet
may fall out of it: edits and `kc sync` say `net class lost`. `kc rename` adds the pattern of the old name for the new one,
if it is literally the name; wildcards it leaves. Give classes by patterns: a `NetClassAssignment` to one net does not last, the
schematic writes that list anew from its labels. Then add a pattern for the new name, and remove the old one if nothing else needs it.

`get_netclass_for_nets` gives, for a net with an assignment, a merged class named `Effective for net: NAME`: the values are the ones that
apply (clearance, track width, ... taken from the classes by priority), and `constituents` names the classes that went into it, the winning
one first, `Default` last: `c.constituents[0] if c.constituents else c.name` is the class that applied. A net with none has `Default`
itself, `constituents` None.

KiCad's default limits (0.2 mm track, 0.5 / 0.3 mm via) may be above what a class asks for: lower them, or the check complains of every such track. `set_design_rules`
wants the `rules` of what `get_design_rules` returns, not the response; it goes into the project file at the next save.

    rules = pcb.api.get_design_rules().rules
    k = rules.proto.constraints                              # nm; also min_clearance, min_via_annular_width, hole_to_hole_min, ...
    k.min_track_width.value_nm, k.min_via_size.value_nm, k.min_through_drill.value_nm = 150000, 500000, 300000
    pcb.api.set_design_rules(rules)

Net classes that the schematic gives by a directive label are not in `get_net_class_assignments`, but in `get_netclass_for_nets`.
The stackup (layers, thicknesses, materials): a dielectric's thickness is in two places, change both:

    stackup = pcb.api.get_stackup()
    core = next(l for l in stackup.layers if l.type == 2)    # BSLT_DIELECTRIC; l.layer, l.thickness (nm), l.material_name
    core.thickness = core.dielectric.layers[0].thickness = 1000000
    pcb.api.update_stackup(stackup)                          # copper layers are enabled to match; a layer with items on it is refused

From 2 to 4 layers (or 6, ...): enable the copper layers, then **set every thickness**; the stackup KiCad makes keeps the old core and adds two
0.48 mm layers, a board of 2.4 mm. None of it can be undone (`kc undo` has nothing; windowless or in the person's KiCad, tried both).

    from kipy.board_types import BoardLayer as L
    b = pcb.api
    b.set_enabled_layers(4, [l for l in b.get_enabled_layers() if not L.Name(l).endswith('_Cu')])   # the count, and the others as they are
    stackup = b.get_stackup()
    thickness = iter([210000, 1020000, 210000])              # nm, top to bottom: the three dielectrics of 1.6 mm with four coppers of 35 um
    for l in stackup.layers:
        if l.type == 2: l.thickness = l.dielectric.layers[0].thickness = next(thickness); l.dielectric.layers[0].epsilon_r = 4.5
    b.update_stackup(stackup)                                # copper (type 1) has `thickness` too; read it back: b.get_stackup()

After a `kc save` the file has `In1.Cu`, `In2.Cu` and the `(stackup ...)` with these values.

## Own footprints

Footprints are saved into a library of the project's table, which must exist (`create_library` makes it, once). In the person's KiCad,
a new row in the footprint table makes their DRC say "library not enabled" (`lib_footprint_issues`) for the board's other libraries: a fault of
KiCad's, not yet mended; tell them, and do it in a KiCad without a window if you can. The change is in
KiCad and in the file at once, no reload; no undo takes it back. Then `mine:MIC` is a footprint like the others.

    from kipy.common_types import LibraryTableEntry
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope as S, LibraryType as T
    row = LibraryTableEntry()
    row.nickname, row.uri, row.type = 'mine', '${KIPRJMOD}/mine.pretty', T.LT_FOOTPRINT
    session.client.add_library_table_entry(row, S.LTS_PROJECT)       # writes the project's fp-lib-table
    session.client.create_library(T.LT_FOOTPRINT, S.LTS_PROJECT, 'mine')    # makes mine.pretty

From a stock one with other sizes: read it, change it, save it under another name. Its items lie at the origin, unturned, in mm * 1e6.

    from kipy.board_types import Pad
    from kipy.geometry import Vector2
    fp = session.client.get_library_footprint('Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical', pcb.api.document)   # a library of the table
    fp.proto.id.library_nickname, fp.proto.id.entry_name = 'mine', 'PinHeader_1x02_drill1.2'
    for p in (i for i in fp.items if isinstance(i, Pad)):
        p.padstack.drill.diameter = Vector2.from_xy(1200000, 1200000)
        for layer in p.padstack.copper_layers: layer.size = Vector2.from_xy(2000000, 2000000)
    session.client.save_library_footprint(fp)             # overwrite=False: refuses if it is there; delete_library_footprint('mine:NAME')

A keep-out in a footprint: a `Zone` made as `e.zone` makes it (`zone.proto.type = ZT_RULE_AREA`, `zone.proto.ClearField('copper_settings')`, `zone.proto.rule_area_settings.keepout_tracks = True`, its `outline` and `layers`), `fp.add_item(zone)`.

From nothing (`fp.items = []` empties a read one; `del fp.proto.items[:]` leaves it as it was): a microphone with a 0.6 mm hole at the origin, a ring of copper, three pads and paste arcs.

    import math
    from kipy.board_types import BoardArc, BoardCircle, BoardLayer as L, Footprint, Pad
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import PadStackShape as Shape, PadType
    nm = lambda v: round(v * 1e6)
    at = lambda x, y: Vector2.from_xy(nm(x), nm(y))
    def pad(number, kind, x, y, size, drill=None, layers=(L.BL_F_Cu, L.BL_F_Paste, L.BL_F_Mask)):
        p = Pad()
        p.number, p.pad_type, p.position = number, kind, at(x, y)
        p.padstack.layers = list(layers)
        for layer in p.padstack.copper_layers: layer.shape, layer.size = Shape.PSS_CIRCLE, at(*size)
        if drill: p.padstack.drill.diameter = at(drill, drill)
        return p
    mic = Footprint()
    mic.proto.id.library_nickname, mic.proto.id.entry_name = 'mine', 'MIC_SOUNDHOLE'
    mic.add_item(pad('', PadType.PT_NPTH, 0, 0, (0.6, 0.6), drill=0.6, layers=(L.BL_F_Cu, L.BL_B_Cu)))
    for number, (x, y) in {'1': (-1.5, -1.5), '2': (1.5, -1.5), '3': (0, 1.7)}.items():
        mic.add_item(pad(number, PadType.PT_SMD, x, y, (0.8, 0.8)))
    ring = BoardCircle()                                   # a shape on copper has no net: a pad, if it is to have one
    ring.layer, ring.center, ring.radius_point = L.BL_F_Cu, at(0, 0), at(1.1, 0)
    ring.attributes.stroke.width = nm(0.5)
    mic.add_item(ring)
    for a in (200, 20):                                    # paste arcs: start, a point on it, end
        arc = BoardArc()
        arc.layer = L.BL_F_Paste
        arc.start, arc.mid, arc.end = (at(1.1 * math.cos(math.radians(d)), 1.1 * math.sin(math.radians(d))) for d in (a - 40, a, a + 40))
        arc.attributes.stroke.width = nm(0.2)
        mic.add_item(arc)
    pads = [(p.number, p.position.x, p.position.y) for p in mic.items if isinstance(p, Pad)]
    assert len(pads) == len(set(pads)), 'two pads of one number at one place'     # neither save nor sync says so
    session.client.save_library_footprint(mic)

Reference and value are `REF**` and the name unless the footprint has those fields. A 3D model of a footprint (`fp.models`): set the whole vector,
`m.offset = Vector3D.from_xyz(0, 0.77, 0)` (`from kipy.geometry import Vector3D`; mm, as in the file; also `scale`, `rotation`); `m.offset.y = 0.77` changes a copy and
is lost. Use it: `e.set('MK1', footprint='mine:MIC_SOUNDHOLE')`
in the schematic, `kc sync`, move it (also at 37 degrees), `kc look MK1`, `kc drc`. A footprint that the footprint editor holds unsaved is refused.

## The same group again, elsewhere

A group of parts placed and routed once, then at other places and angles: KiCad's API has no multi-channel tool. This does it for parts and their tracks and
vias (tried on a demo, parts turned to 37 degrees). The copies are parts that are on the board already (`kc sync`) on the same side, their pads numbered
as those of the group. Copper is taken for the nets the group has of its own, by their pads: those whose name is another in the copy (`MIC1_CLK` to `MIC2_CLK`). A net
of one name in both (GND, a shared supply) is left to a zone or `kc route`; `same_nets=True` copies it too, which round a sensor is most of the copper. All of these
nets inside the box is taken then: so nothing of theirs may lie there that is not the group's, or it is copied too. Pads of other parts there are named; for
tracks and vias of a neighbour look yourself, and make `margin` smaller.
Arcs, zones and what lies outside the group's box, one `margin` wide, are not copied.

    import math
    from kipy.board_types import Track, Via
    from kicad_agent.schematic import mm, vec

    def repeat(e, src, dst, at, angle, margin=1.0, same_nets=False):
        # `dst` take the places of `src` (same order, same pads), the group turned to `angle` (that of its first part) with its first part at `at`
        a = pcb.part(src[0]); da = math.radians(angle - a.angle)
        P = lambda p: (at[0] + (p[0] - a.at[0]) * math.cos(da) + (p[1] - a.at[1]) * math.sin(da),
                       at[1] - (p[0] - a.at[0]) * math.sin(da) + (p[1] - a.at[1]) * math.cos(da))
        nets, boxes = {}, []
        for s, d in zip(src, dst):
            ps, pd = pcb.part(s), pcb.part(d)
            boxes.append(ps.box())
            for x in ps.pads:
                y = next(q for q in pd.pads if q.number == x.number)
                if x.net: nets[x.net] = y.net
            e.move(d, to=P(ps.at), angle=(ps.angle + angle - a.angle) % 360)
        x1, y1, x2, y2 = min(b[0] for b in boxes) - margin, min(b[1] for b in boxes) - margin, max(b[2] for b in boxes) + margin, max(b[3] for b in boxes) + margin
        inside = lambda p: x1 <= p[0] <= x2 and y1 <= p[1] <= y2
        wanted = lambda n: n in nets and (same_nets or nets[n] != n)
        foreign = [f'{p} ({p.net})' for q in pcb.parts() if q.ref not in (*src, *dst) for p in q.pads if wanted(p.net) and inside(p.at)]
        made = 0
        for t in pcb.api.get_tracks():
            if wanted(t.net.name) and inside(mm(t.start)) and inside(mm(t.end)):
                c = Track(); c.proto.CopyFrom(t.proto); c.proto.ClearField('id')
                c.start, c.end = vec(P(mm(t.start))), vec(P(mm(t.end)))
                c.net = next(n for n in pcb.api.get_nets() if n.name == nets[t.net.name])
                e.create(c, say=False); made += 1
        for v in pcb.api.get_vias():
            if wanted(v.net.name) and inside(mm(v.position)):
                c = Via(); c.proto.CopyFrom(v.proto); c.proto.ClearField('id')
                c.position = vec(P(mm(v.position)))
                c.net = next(n for n in pcb.api.get_nets() if n.name == nets[v.net.name])
                e.create(c, say=False); made += 1
        e.changes.append(f'+ {made} tracks and vias of the group at {at[0]:g},{at[1]:g}, {angle:g} degrees')
        if foreign: e.changes.append(f'! pads of these nets that are not the group\'s, in its box: {", ".join(foreign[:9])}. Copper that leads to them is copied too')

    with pcb.edit('Channel 2') as e:
        repeat(e, ['U1', 'C1', 'C2'], ['U2', 'C3', 'C4'], at=(40, 30), angle=90)      # same_nets=True: with its ground and supply

What the copy comes too near to is told as for every new track (`!`). Look at it (`kc look`), then `kc drc`.

## Reading

    pcb.parts()                  # Footprint: ref, at, angle, side, lib, pads, text_at, box()
    pcb.pad('U1.3').at
    pcb.routing('/SCL')          # pads, groups (pads that copper joins), length, widths, layers, vias, zones, items
    pcb.outline()

## Good placement

A decoupling capacitor goes at the pin it serves, its ground pad with a via beside it. Turn parts so that joined pads face
each other. Look before (`kc look U2`) and after.
