# Editing the board

A point is `'U2.1'` (a pad) or `(x, y)` in mm as KiCad's status bar shows it.

    with pcb.edit('What it does') as e:
        e.move('C5', to=(120, 80), angle=90)        # or by=(dx, dy), or near='U2.1': the closest free place (below)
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
        v = e.via(near='C5.1')                      # at the nearest place where one fits, and a straight track from that pad to it; or near=(x, y), net=: the via alone; within=5 mm
        e.track('C5.1', v)                          # a via is a point as well
        e.vias_in('U26.6')                          # in an exposed pad: a grid pitch=1 mm apart, or at most count=; diameter=, drill=. Each wholly
                                                    # in the pad, its hole off the paste windows, clear of what is on the other side; says what has no room.
                                                    # in_paste=True: under the paste too, for a small QFN with no room between its windows; told: how much of the solder the holes can take
        e.return_vias('CLK*', 'USB_*')              # vias between the planes where these change layers and have none within=1 mm; '*': all but supplies
        e.unroute('SCL')                            # its tracks and vias
        e.remove_double()                          # tracks that lie wholly in another of their net, vias on vias: no rule check tells of them; nets, area=, dry=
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
- Where is room for a part? `room_for` asks and changes nothing, under a second on most boards, 4 s with 1500 parts:

      print(*pcb.room_for('C12', near='U3.4', within=10), sep='\n')     # near: a pad or (x, y); angle=90: that one only, else four; side='back' or 'both'; pad='2'; few=5
      # C12 at 344.6,92.9 180°: pad 1 1.45 mm from U3.4, its middle 2.11, no straight track
      # C12 at 350,93.75 180°, then flipped to the front: pad 1 3.26 mm from U3.4, its middle 4.50, a straight track fits
      p = pcb.room_for('C12', near='U3.4')[0]
      with pcb.edit('C12 to U3') as e: e.move('C12', to=p, angle=p.angle)     # and e.flip('C12') if p.spot.flip

  Free means: courtyards of that side (their corners), tracks, vias, others' pads, holes, keep-outs and the edge, by the board's rules, and no via under or beside its
  solder paste. Tracks of its own nets are in nobody's way, zones neither. It is that pad of its own that is to be near that has the net of `near` (else its middle),
  straight; whether a line gets there round corners `kc route` knows. No room: it says what lies on the nearest place that courtyards leave.
- `e.move('C12', near='U3.4')` goes to the first of these places, at the angle it has or is given, and says how far that is: 11 mm on a full board, and from 3 mm on
  which copper a nearer place would cost.
- `track` and `via` go where told. What they come too near to is told when the block ends, by the rules that hold there (net classes, custom
  rules, holes, edge, keep-outs), and for a via the nearest place with room:
  `! via /CC2 at 110,50: touches via GND; 0.05 mm from via /D3_N (0.2 asked); room at 109.78,49.49`. No `!` means that `kc drc` finds nothing too
  near either. Zones of other nets are no hit: they are filled anew round it. `kc drc` keeps the last word, on what is not looked at: what a custom
  `physical_clearance` asks to silkscreen, creepage, solder mask that is open over two nets, lengths, pairs, and pads of one part near those of another.
  Rules that KiCad can't tell the place of are taken to hold everywhere, and named.
- The other way round too: a new or changed keep-out or outline, and a part that you moved or turned, name what was there and does not go with them:
  `! in a keep-out 'antenna': track /SCL F.Cu at 89.55,76.5 and 11 more; via GND at 85.02,78.16; 7 pads of U1`, `! too near to C503 where it is now: ...`,
  `! beyond the board's edge or too near to it: ...`. Zones are not named: they are filled anew round a keep-out.
- `! via /CC1 at 85.45,73.98 is of GND now`: KiCad gives a track or via that joins no pad of its net the net of the copper it lies on (a zone will do), and
  no rule check says so. Draw a via and the track that joins it in one block.
- `e.via(near=)` a pad sets the via and draws its track, or refuses: for a through-hole pad, or with `net=` another than the pad's, give a point. A via with no
  net (a pad that has none, `net=''`) is refused: KiCad would give it that of copper it lies on, a zone filled later too. A net taken from a pad is told.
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

## Net classes, limits, stackup

Not edits: no undo, so keep what you read, and put it back if it came out wrong. Lengths in mm. Net classes live in the project's `.kicad_pro`,
which is written with the board: a change marks it unsaved. `e.track` and `e.via` take the width and size of the net's class as it is then.

    pcb.net_classes()                       # {name: {'track', 'clearance', 'via', 'drill', 'pair', 'priority', 'nets'}}; None: as the Default class
    pcb.net_class('POWER', track=0.6)       # changes it, or makes it: clearance=, via=, drill=, pair=(width, gap), priority= (the lower wins)
    pcb.net_class('CLOCK', track=0.3, nets=['/CLK*', '/SCK'])    # and gives it the nets of these patterns; net_class('', nets='/CLK*') takes one away
    pcb.limits(track=0.15, via=0.5, drill=0.3, clearance=0.15)   # the least the check lets through; none given: what they are
    pcb.stackup()                           # a line for each copper layer and dielectric, top to bottom
    pcb.stackup([0.21, 1.02, 0.21], er=4.5) # the dielectrics' thicknesses: 1.6 mm of four layers; the copper layers are enabled to match

A pattern holds for a net's whole name, as a regular expression or with `*` and `?`. A net that is renamed or moves to another sheet may
fall out of it: edits and `kc sync` say `net class lost`. `kc rename` adds the pattern of the old name for the new one, if it is literally the
name; wildcards it leaves. Classes that the schematic gives by a directive label are in neither list:
`pcb.api.get_netclass_for_nets(pcb.api.get_nets())` says what applies to each net after all of it (`constituents[0]`, the class that won).
KiCad's default limits (0.2 mm track, 0.5 / 0.3 mm via) may be above what a class asks for: lower them, or the check complains of every such track.
A layer with items on it cannot be taken away, and no change of the stackup can be undone.

## Own footprints

`session.footprint` saves one into a library of the project, made if need be; no reload, no undo. Then `mine:MIC` is a footprint like the
others: `e.set('MK1', footprint='mine:MIC')` in the schematic, `kc sync`, move it, `kc look MK1`, `kc drc`. In the person's KiCad a new library
makes their DRC say "library not enabled" for the board's other libraries (a fault of KiCad's): do it in a KiCad without a window if you can.

    session.footprint('mine:HDR2_1.2', like='Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical', drill=1.2, size=2.0)
    from kicad_agent.boardsetup import pad   # pad(number, x, y, diameter or (w, h), drill=, shape=); no number and drill=size: a bare hole
    mic = session.footprint('mine:MIC', [pad('', 0, 0, 0.6, drill=0.6), pad(1, -1.5, -1.5, 0.8), pad(2, 1.5, -1.5, 0.8), pad(3, 0, 1.7, 0.8)])

It refuses to replace one (`overwrite=True`), and two pads of one number at one place. What else a footprint needs is added to the returned
object with kicad-python (`fp.add_item(shape)`, then `session.client.save_library_footprint(fp, overwrite=True)`): shapes are `BoardCircle`,
`BoardArc` (start, mid, end) on their `layer`, `attributes.stroke.width` in nm (a shape on copper has no net); a keep-out is a `Zone` with
`proto.type = ZT_RULE_AREA`, `proto.ClearField('copper_settings')`, `proto.rule_area_settings.keepout_tracks = True`, an `outline` and `layers`.
A 3D model (`fp.models`): set whole vectors, `m.offset = Vector3D.from_xyz(0, 0.77, 0)` (mm); `m.offset.y = 0.77` changes a copy and is lost.
`fp.items = []` empties a read one. A footprint that the footprint editor holds unsaved is refused.

## The same group again, elsewhere

A group of parts placed and routed once, then at other places and angles (KiCad's API has no multi-channel tool). The copies are parts that are
on the board already (`kc sync`) on the same side, their pads numbered as the group's.

    with pcb.edit('Channel 2') as e:
        e.repeat(['U1', 'C1', 'C2'], ['U2', 'C3', 'C4'], at=(40, 30), angle=90)   # U2 where U1's place is at=; margin=1.0

The tracks and vias of the group's own nets are copied, those whose name is another in the copy (`MIC1_CLK` to `MIC2_CLK`). A net of one name
in both (GND, a shared supply) is left to a zone or `kc route`; `same_nets=True` copies it too, which round a sensor is most of the copper. All
of these nets inside the group's box, `margin` wide, is taken then: so nothing of theirs may lie there that is not the group's. Pads of other
parts there are named; for tracks and vias of a neighbour look yourself, and make `margin` smaller. Arcs and zones are not copied. What the copy
comes too near to is told as for every new track (`!`). Look at it (`kc look`), then `kc drc`.

## Reading

    pcb.parts()                  # Footprint: ref, at, angle, side, lib, pads, text_at, box()
    pcb.pad('U1.3').at
    pcb.routing('/SCL')          # pads, groups (pads that copper joins), length, widths, layers, vias, zones, items
    pcb.outline()

## Good placement

A decoupling capacitor goes at the pin it serves, its ground pad with a via beside it. Turn parts so that joined pads face
each other. Look before (`kc look U2`) and after.
