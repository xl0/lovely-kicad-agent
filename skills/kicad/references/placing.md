# Placing parts: `kc place`

Finds places for the parts you name so that they can be routed: the netlist says what belongs where, the router lays the best tries as a proof. It works on a copy: the open
board is not touched. You get a plan: numbers, KiCad's rule check, a picture of before and after. Look at it, then show it to the person; what they agree to goes on the board:

    kc place --new                        # all that lies beside the board, as after `kc sync`
    kc place --at U3 U7                   # the parts that belong to these by the netlist, from wherever they lie: capacitors, feedback, inductor, crystal ...
    kc place 'C[0-9]*' 'R[0-9]*'          # quotes: the shell must not expand the *. 'C*' would take CAN_EN1 and CON2 too
    kc place 'C4*' --area 60,60,90,90     # these, and they go in there; --area alone: the parts that lie in there
    kc place '*' --fix 'MK*' 'J*' 'U1'    # all but these. Say what is where the case or the function wants it: the netlist can't
    kc place --at U3 --keep-free 50,20,58,70     # none of them in this strip: room for tracks
    kc place 'C*' 'R*' --unroute          # they have tracks already: those of the parts that move go. Then `kc route` lays them anew
    kc place 'C*' --anew                  # from nothing; else what lies there is mended

    kc place --apply 3                    # all of plan 3 as one undo step; --but R111 'C2*': without these
    kc place --back 3                     # the reverse, in a KiCad without a window, where there is no undo

One to four minutes, over ten on boards of more than a thousand parts. Name parts by groups, each at its place, rather than all at once.
Only the parts you name move; locked and grouped ones stay, and none changes its side. One part near a pin: `e.move(near=)` or `pcb.room_for` ([board.md](board.md)).

- Connectors, modules with an antenna, lights and switches are for the case and the hand: place them with the person first.
- It knows pins, not loops: a power stage (half bridge, its capacitor, gate resistors, shunt) you lay out yourself, from the data sheet's layout example (a cell, below).
- A board of nothing yet goes better in two passes: `kc place 'U*' 'Q*'`, look, `--apply`, then the small parts. Take the result as a start.
- The tracks in the picture are only the proof, they are not in the plan: `kc route --at C5 R7` after `--apply` ([routing.md](routing.md)).

## Read the roles

A line for each part that moves, `C106: load of Y101.2: 13.3 [15.4] -> 2.1 [2.4] mm`: what it was taken for, and how far its pad was and will be from that pin, straight and
in brackets along the copper. Go through them: the netlist doesn't know that C40 is meant for the sensor at the far end. Where it is wrong, say so and plan again:
`--near C12=U7.4 C40=MK3`. "no role found" is no error: such a part goes where its lines are short. `is it meant for that?` is a question: that part stays until you say `--near`.

- `AS IT LIES IS BETTER`, `NOTHING TO GAIN`: leave it, or name fewer parts.
- `LINES STAY OPEN`: don't apply it, `kc route` will hardly do better. More `--seconds`, a larger area, other parts named too, or another layer for tracks.
- `FAR FROM ITS PIN`, `FAR ALONG THE COPPER`: a capacitor or crystal that will not do its work there. Move what is in the way, or lay that line first.
- `zones of ... were drawn for the parts as they lay`: small pours don't follow. Draw them anew.

## Does a part stand badly for its lines?

Before a dense board is routed; it takes seconds and changes nothing:

    kc place --measure                    # length and crossings of all lines, and which chips and plugs would shorten them most elsewhere
    kc place --where J5                   # up to six places for it, and how to put it there

`BOUND, or a plug`: the person's decision, but tell them: after routing it is too late.

## The same group again

Chips of one footprint with the same parts round them are placed alike by `kc place`. By hand: a cell in the frame of its chip, routed once, then copied with its tracks:

    cell = {'C1': (3.2, -1.0, 90), 'C2': (3.2, 1.0, 90), 'R4': (-2.5, 0, 0)}    # mm from U3's origin, U3 unturned
    with pcb.edit('Cell of U3') as e:
        for ref, (x, y, angle) in cell.items(): e.move(ref, to=(x, y), angle=angle, of='U3')
    with pcb.edit('Channel 2', clean=True) as e:       # after the tracks: U2 where its place is at=; the parts are on the board already, on the same side
        e.repeat(['U3', 'C1', 'C2', 'R4'], ['U2', 'C3', 'C4', 'R5'], at=(40, 30), angle=90, margin=1.0)

Copied are tracks and vias of nets that have another name in the copy. One of the same name in both (GND, a supply) is left to a zone or `kc route`; `same_nets=True` copies it
too, with all that lies within `margin` of the group. Arcs and zones are not copied.
