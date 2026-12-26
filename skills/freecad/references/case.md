# A case around a KiCad board

## The board, from KiCad

    fc board /abs/dir -p /path/to/project      # through kc (skills/kicad): the KiCad that has the board open

writes `board.step` (the board with its parts), one STEP per part at the board's edge, and `facts.json`: outline,
thickness, mounting holes, every part with its courtyard box and 3D models, the parts at each edge. All in one frame:
x as in KiCad, y = -KiCad y, z = 0 at the board's bottom face. It reads the board as it is open (unsaved changes too) and
never writes it. Its last line names the edge parts, and those without a 3D model: KiCad exports only STEP models,
so a part with a VRML model alone (or none) is missing from the 3D board. Say so: nothing checks the case against it.
Parts marked "do not populate" in KiCad are in `facts.json` (`dnp`) but not in the case: `case.board` leaves them out.

## Into FreeCAD

    fc edit "Case around the board" --new-doc Case <<'EOF'
    exec(open('<this skill>/references/case_example.py').read())
    out['said'] = build(doc, '/abs/dir', windows=['P3'])
    EOF

[case_example.py](case_example.py) builds a two-part case for any board `fc board` described, and returns what it
decided, in words: tell it to the person.
- **Base:** floor, and walls up to the board's top.
- **Lid:** top, walls, and a lip into the base.
- **Holding the board:** at the mounting holes, standoffs below and lid pillars above, with screws through. A board
  without holes is clamped at its corners, between posts below and pins above.
- **Openings and windows:** openings in the walls, and windows in the lid for the parts named (`windows=[...]`);
  windows that would overlap become one. `plungers=[...]`: a printed plunger for a button (a body `PlungerREF`
  through its window, 1 mm proud of the lid, a flange at its foot over the button keeps it in), put in before the lid.

It is a start: read it, then change what the board and the person need.

What it decides by itself, and says:

- **Openings.** Every part at an edge is looked at (`case.edge_plan`). Connectors whose plug is known get an opening.
  So does the board itself where it is the plug (a USB-A stick): there the wall stands at the plug's root, with a gap of
  0.3 mm, and the plug sticks out.
  - Small parts, chips, test points and vertical pin headers need none.
  - A connector the table does not know, a part it can't name, a button or an LED at an edge: no opening, and it says
    so. Ask the person, then `openings=[...]`.
  - A ref that is not on the board, or not at an edge, is an error, not a silent skip.
- **Size of an opening.** Big enough for what plugs in, not only for the socket. `agent_parts.PLUGS` gives the mating
  plug's body, each with its source; "sure" is a standard's or a maker's limit, the rest is typical:

  | plug | w x h, mm | source | sure |
  |---|---|---|---|
  | USB-C | 12.85 x 7.0 | USB Type-C R2.5, Fig. 3-3 (shell 6.65 +-0.10) | yes |
  | USB-A | 16.0 x 8.0 | USB 2.0, Fig. 6-9 | yes |
  | USB-B | 11.5 x 10.5 | USB 2.0 | yes |
  | Micro-USB | 10.6 x 8.5 | Micro-USB 1.01, Fig. 4-5 | yes |
  | board as a USB-A plug | 12 x 4.5, 9.3 deep | USB 2.0 Fig. 6-9: 12.0 mating length less the boot's 2.67 | no: no standard covers a bare board |
  | D-sub 9 with hood | 31 x 16 | ITT Cannon DE121073-154, Multicomp MP002016 | no: hoods differ |
  | JST SH / PH / XH | (n-1)+3.0 x 2.8 / (n-1)2+3.8 x 4.5 / (n-1)2.5+4.8 x 5.7 | JST sheets (SH flanged: (n-1)+5.0) | yes |
  | DC barrel | 10 x 10 | CUI PP3 series: bodies 8-8.2; 10 is safe | yes |
  | RJ45, HDMI A | 14 x 13, 21.2 x 11 | no standard limit found: typical, check with the cable | no |
  | HDMI mini, micro | none | not in the table: ask | no |
  | SD, microSD | 24 x 2.1, 11 x 1.0 | card makers' sheets (24 x 32 x 2.1, 11 x 15 x 1.0) | yes |

  - The opening is the union of the socket's crossing plus `conn_gap` and the plug's body plus `conn_gap`, centred on
    the socket.
  - It goes as deep as the socket's face, no deeper, so that it does not cut into standoffs behind.
  - Openings stay between the walls at their ends. Sockets close together share one.
- **Parts without a 3D model:** an opening follows the courtyard, with a height that is a guess.
- **Room above and below:** the tallest part on each side sets it, by its 3D model or, without one, by its kind
  (`agent_parts.height`: solder jumpers 0.1, small surface-mount parts 2, tantalum 3, surface-mount switches 5, all
  else 10, with the reasons). The build says which part sets the lid's height.
- **Standoffs and pillars:** none where they would cut into a part (by its 3D model, or by its courtyard without one).
  Holes outside the walls are not used. All of it is said.

The building blocks:

- `case.board(doc, dir, boxes=[...], openings=None)` writes the **Board** sheet and the **BoardModel**, and returns
  `(facts, plan)`.
  - Sheet aliases: `xmin ymin xmax ymax thick`; `wl wr wf wb` (where the walls go); per hole `h1x h1y h1d`; per edge
    part with an opening `REF_a0 REF_a1 REF_z0 REF_z1 REF_out REF_pw REF_ph`; `REF_box_*` for the parts in `boxes`.
  - The facts and the plan stay on BoardModel (`Facts`, `Plan`, JSON) for the check.
  - Nobody edits the Board sheet by hand: it is KiCad's.
- `case.sheet(doc, 'Params', rows)`: the case's own numbers, which the person changes. Per-side gaps `gap_l gap_r
  gap_f gap_b` follow `gap` (`=gap`) unless set.
- `case.sketch / rect / circle / extrude / fillet_edges / vertical_edges / wall_cut`: see `case.__doc__`.

## The check

    fc check Base Lid --flip Lid

It answers: can it be printed, put together and used? One line (READY; ready, with N doubts; NOT READY: N problems),
the problems, then the doubts grouped by kind ("3 LEDs hidden by the case: D605, D606, D702: a window or a light pipe
if they should be seen"). `--verbose`: each doubt on its own, and what is fine. Tell the person the first line and
the problems; the doubts are what they have to do or know. `checks.verdict` looks at:
- **Printing:** one valid solid per body; material thinner than 0.8 mm on horizontal and vertical sections (a cavity
  through a rounded corner, a sliver beside an opening, a floor or a top too thin); overhangs over 45 degrees in print
  position (`--flip`: upside down).
- **Putting together:** base and lid sharing volume. Any body cutting into a part, by name and place, e.g. "Lid cuts
  into M702 (103 mm3)".
- **Holding the board:** something under it, and at every hole the case uses a standoff, a pilot hole on the hole's
  axis and narrower than it (the screw bites), and the lid's screw hole on the same axis. Measured from where
  BoardModel is now: a board moved since the case was built is caught.
- **Use:**
  - For every part at an edge: its opening or why there is none.
  - Whether the plug's body passes the opening. If not, how far the socket's face sits behind the outer surface: more
    than 0.5 mm, and the plug won't seat. The remedies follow: opening as big as the plug, a smaller gap on that side,
    a thinner wall there.
  - For a board that is a plug: how much of it stands out against what a socket takes (a doubt if short).
  - Buttons and LEDs: can they be pressed or seen with the case closed. A button under a window: a finger reaches it
    if a fingertip (a 16 mm ball that gives 1 mm) sinks as deep as the button lies below the lid's top; else "only a
    pen", a doubt with the remedies (lower lid, wider window, plunger). A window meant for a part (`windows=`) that
    misses it is a problem.
- **Doubts:** parts without a 3D model that come close to the case (their courtyard, as high as their kind may be),
  plug sizes that are typical, a standoff left out, no mounting holes, slotted holes, connectors nobody said what
  plugs in. A part far from the case without a model is no doubt.

Exit 1 when there is a problem. `--json` gives `checks.report`'s measurements: interference, nearest, openings, walls,
overhangs, overlaps, and how long each took.

## When the board changes

The person moves a part or a hole in KiCad. Then:

    fc board /abs/dir2 -p /path/to/project
    fc edit "Board from KiCad: <what changed>" <<< "case.board(doc, '/abs/dir2', boxes=['P3'])"
    fc check Base Lid --flip Lid

The sheet's cells change, every formula follows, the board model is replaced; one undo step. A new hole or edge part
needs a new circle or rectangle: add it to the sketch (the cells are there, `h7x`). A hole or part that is gone leaves
cells behind that nothing uses until you remove its circle.

## Pictures for the person

    fc look Base Lid BoardModel --side iso2
    fc look Base BoardModel --side iso                 # the open base
    fc look Base Lid BoardModel --section z=-1         # the standoffs and the lip, from above
    fc look Base Lid BoardModel --section y=<through a connector> --side front
