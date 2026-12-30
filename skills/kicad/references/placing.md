# Placing parts: `kc place`

Finds places for the parts you name so that they can be routed. It works on a copy: the open board, the person's too, is not touched. The
netlist says what belongs where, a search tries some hundred thousand moves, the router lays the best three tries, and the one that routes
best is the plan: numbers, KiCad's rule check, a picture. Some tries begin from nothing, some mend what lies there: then only parts whose move gains
something leave their place, and the tracks of the others stay. Look at the picture yourself, then show it to the person with the numbers: before and after
side by side, what moves in green, on the back violet, with its reference. What they agree to goes on the board:

    kc place --apply 3                    # all of plan 3 as one undo step: `kc undo` takes it back
    kc place --apply 3 --but R111 'C2*'   # without these: tried on a copy first, as the others may now lie in their way
    kc place --apply 3 --steps --follow   # for a person who watches: a chip with its small parts at a time, their view goes along. `--steps 3`: 3 s between, not 1
    kc place --back 3                     # the reverse of --apply 3 where there is no undo, in a KiCad without a window: parts, texts and the tracks it took up
    kc place --show 3                     # its places as text, and what each move is good for

    kc place 'C[0-9]*' 'R[0-9]*'          # quotes: the shell must not expand the *. 'C*' would take CAN_EN1 and CON2 too
    kc place --new                        # all that lies beside the board, as after `kc sync`
    kc place --at U3 U7                   # the parts that belong to these by the netlist: capacitors, feedback, inductor, crystal ...
    kc place --area 60,60,140,120         # the parts wholly in there, but for connectors, switches and test points; they stay in there
    kc place 'C4*' --area 60,60,90,90     # these, and they go in there
    kc place --at U3 --keep-free 50,20,58,70   # none of them in this strip, on either side, also not those that lie there now: room for a run of tracks
    kc place '*' --fix 'MK*' 'J*' 'U1'    # all but these. Say what is where the case or the function wants it: the netlist can't
    kc place '*' --turn 'MK*'             # all, but the MK* keep their points and may only turn, by 90 degrees; 'MK*=45', 'MK*.3=15': about pad 3
    kc place 'C[0-9]*' --unroute --anew   # from nothing, without regard to how they lie; the lines of their nets round them all go. Else what lies there is mended
    kc place 'C*' 'R*' --unroute          # they have tracks already: of those that move the plan takes up what serves nothing else. Then `kc route` lays them anew
    kc place --plans                      # they go after a day; --drop N, or all

It takes `--seconds` (60) for the search, up to `--routing` (30) for the router, and that several times over with rule checks between: one to four minutes, on boards of
more than a thousand parts over ten. More of both helps on full boards. For a few parts it cuts the piece of the board out that their lines can need (`looked at x ..`): half a
minute, one and a half on the largest boards. Name parts by groups, each at its place, rather than all at once.
`--area` round a chip: leave out what belongs elsewhere, or it fights for the room at the pins. Crystals with their capacitors come first there, then the first capacitor of each
supply. `THEIR PIN LIES OUTSIDE --area`: these can't get where they belong; place them apart. Any `FAR FROM ITS PIN` of a crystal: a larger area, or fewer parts.
One part, and only the question where near a pin it fits: `pcb.room_for('C12', near='U3.4')`, a second, nothing routed ([board.md](board.md)).
Stopped (a signal, or the shell that started it is gone) it leaves nothing running; with `&` or `nohup` it goes on without the shell.
Locked parts, parts in a group and what `--fix` names stay, and lights that lie on the board, unless you name them in full. The same holds for a part whose body hangs over the board's edge.
No part changes its side.
Connectors, modules with an antenna, lights and switches are for the case and the hand: place them with the person first.

**Before you route a dense board: does a part stand badly for its lines?** Seconds, on the open board, and nothing is changed:

    kc place --measure                    # length and crossings of all lines, and which chips and plugs would shorten them most if they alone stood elsewhere, with their small parts
    kc place --measure --fix J503 'P1*'   # these have to stay: told as such
    kc place --where J5                   # up to six places for it that really differ, the shortest lines first, and how to put it there. `--picture`: the places numbered

Half perimeters, supplies and ground left out. `STANDS BADLY` are chips: look at `--where`, and move them if nothing speaks against it. `BOUND, or a plug` is the person's decision, for the case, the
cable or a module that sits on two connectors, but tell them: that is where most is to be gained, and after routing it is too late. A plug at the edge is looked for along the edge only. A finished board has
such plugs too, so a name there is a question, not a fault. What it doesn't know: loops, heat, noise, height, tracks that lie there. A mm less there is a mm less track, but whether lines stay
open it does not foretell: that says only `kc route`.

**A board of nothing yet** goes better in two passes, as a person does it: `kc place 'U*' 'Q*'`, look and `--apply`, then the small parts. Leave these beside the
board meanwhile: where a chip's line goes on through a resistor that isn't placed yet, what lies behind it draws the chip too (`lines go on through R9 R10`). Of three
boards two routed better so, the crowded one with a third fewer lines open and a fifth fewer vias; a sparse one of two equal channels was better all at once.
What comes out of nothing routes, but a person who knows the board makes a better one: in a blind comparison the person's was chosen each time. Take it as a start,
move what looks wrong, and let `kc place` mend from there.

Parts that you name are the only ones that move. `--at U3` finds out itself what belongs to U3, and brings all of that there, from wherever it lies.

## Read the roles

Under the numbers stands a line for each part that moves, `C106: load of Y101.2: 13.3 [15.4] -> 2.1 [2.4] mm`: what it was taken for, and how far its pad was and will be from
that pin, straight and in brackets along the copper (tracks by their length, vias by their depth, filled areas nothing; `-`: no copper joins them; after: as the proof lays it); without a pin of its own, how its nets change. That is what one decides by. Then what the parts that stay were taken for. Go through it: the netlist doesn't know that C40 is meant for
the sensor at the far end. Where it is wrong, say so and plan again: `--near C12=U7.4 C40=MK3` (a part alone will do). "no role found" is not an
error: such a part goes where its lines are short. `C213: lies 28 mm from VR201.5 ..., is it meant for that?` is a question: on a board that somebody placed, a part so far
from its pin stays, until you or the person say `--near C213=VR201.5`.

A capacitor from a supply to ground goes to a supply pin, the smallest first, one for each pin; one that lies at a chip already stays with that chip.
Large ones (from 47 uF, or 30 mm2) are for all of the net and go to what feeds it: the regulator, its coil, a plug. One between two pins of the same chip goes to
both. What hangs on a line between a plug and a chip goes to the plug, unless it lies at the chip already. Where the schematic has several sheets, the parts of one
are drawn to its largest chip. An inductor goes to its switching pin, feedback parts to the pin that is sensitive, a series resistor to the pin that drives it, a crystal's
capacitors to it, protection to the connector. Pulls on lines between chips are straps of the chip that has the most of them, from three on (`strap of`).
What hangs on neighbouring pins of a chip lies in the order of the pins, so that no line crosses another, and a crystal comes before the rest: the way to its pins stays free.

## What repeats

Chips of one footprint with the same parts round them are units: `unit: C1 R1 round MK1, the same round 207 more`. The parts lie the same
to each chip, turned with it, so tracks can be laid once and copied ("The same group again" in [board.md](board.md)). Two or three kinds of unit
are tried too, by the side where the lines leave, and taken only if that routes better. Where a copy meets something it is placed on its own, and named.
The same holds for equal sheets, as the channels of a mixer: each becomes the same block.

`kc place` knows pins, not loops: a power stage (half bridge, its capacitor, gate resistors, shunt) and all else whose loops matter you lay out yourself, as a cell in the frame of
its chip, from the data sheet's layout example. Then `kc look`, `kc route` for its lines, and `e.repeat` for the next ones:

    cell = {'C1': (3.2, -1.0, 90), 'C2': (3.2, 1.0, 90), 'R4': (-2.5, 0, 0)}    # mm from U3's origin, U3 unturned (`kc describe U3`: where its pads lie)
    with pcb.edit('Cell of U3') as e:
        for ref, (x, y, angle) in cell.items(): e.move(ref, to=(x, y), angle=angle, of='U3')
Chips that are to be alike need the same netlist round them: the same values and footprints at the same pins.

## Fixed points, free angles

Sensors at given points: `--turn 'MK*'` if their angles are free, `--fix 'MK*'` if they are given too. The point that stays is the footprint's origin or
the pad you name (a port in the middle of a ring, say): to the nanometre. What belongs to them turns along. The angles serve the lines, with a slight liking
for few different ones; the answer lists them by angle. Don't expect much of it: on a board of 200 sensors free angles in steps of 90 degrees saved 1 % of the
track, and steps of 45 routed worse than fixed ones, as the search has more to try. A new angle changes the case and the assembly drawing: show the person.

## Reading the answer

- `LIES ON COPPER OF OTHERS NOW OR TOO NEAR TO IT` comes first: errors that are there already, by one of the parts you named. That is reason enough to move it, whatever its
  lines gain. `NO FREE PLACE FOUND for it`: none where its lines need it; `pcb.room_for` ([board.md](board.md)) looks farther.
- `NOTHING TO GAIN`: no try found a better place and no line stays open. There is no picture then, and the answer comes in some ten seconds.
- `AS IT LIES IS BETTER`: leave it, or name fewer parts. `FOR THE ROUTER IT IS AS GOOD AS IT LIES`: what may still speak for the plan are the loops and
  the picture. `placed from nothing ... it came to`: a rebuild would route better, if the person wants to give up what lies there.
- `routed as a proof`: all the copper of these nets in the end, what stays and what the router laid, beside the same as the parts lie now. `LINES STAY OPEN`:
  the placement isn't good enough yet. More `--seconds`, a larger area, other parts named too, or another layer for tracks. **Two layers with parts packed on
  both sides, and ground only poured between the tracks, is what it does worst**: use it for single groups (`--at`) there.
- `takes up ...`: how many tracks and vias of which nets go, and where. Those that others use too stay.
- `FAR FROM ITS PIN`: of parts placed from nothing the first capacitor of a chip's supply should be within 3 mm of its pin, a crystal, a resistor in series and what
  hangs on one pin alone within 5, a crystal's capacitors within 3 of it, or as near as the bodies let it; others are pushed aside for it. So this is rare, and mostly a thing for the person: a part that covers
  the pin on that side of the board. It says what lies there. Straight, but what the copper of the proof joins within twice that length is near enough, also by a plane if it
  is no farther than 20 mm.
- `FAR ALONG THE COPPER`: more than twice as far that way as is allowed straight, though it may stand beside its pin. `of the proof`: the router joined it to another end of the net;
  `kc route` may do so too, so lay that line first. `and they stay where they are`: parts that you or the plan leave, `--fix` too: move them, or lay a short way.
- `IN THE WAY OF A PAIR`: a part lies on the straight way of a differential pair that is not laid yet, between two parts that stay: no other place was found. The pair can go
  round it, or the part elsewhere (`--keep-free`).
- `the ground was left to lines`: before an edge of a dense chip that many lines leave by, parts cost by lines per mm, so they go to its other edges or further off.
- `loops`: straight, from the nearest supply pin over the capacitor and back to that chip's ground, on average and the longest, of all small capacitors named, whatever
  they were taken for.
- `SOLDER WOULD RUN INTO VIAS`: a pad with paste would lie on or beside the hole of a via that stays. KiCad's check is silent if both are of one net.
- `DRC: no new error`: courtyards, distances to pads, holes, edges and keep-outs hold. The silkscreen is told apart: references move to free places beside their parts, not all find one.
- `... have no courtyard`: KiCad's check sees nothing that lies on those. Their room was taken from the body drawn on Fab, else the silkscreen, else the pads.
- `zones of ... were drawn for the parts as they lay`: small pours don't follow. Look, and draw them anew.
- `the texts of C5 go aside`: references of parts that stay, where a part comes to lie on them.
- `NO FREE PLACE FOUND`: too little room for these parts.
- The tracks in the picture are only the proof, they are not in the plan: `kc route` after `--apply`.
- `--steps`: only if the person wants to watch or take part; else one undo step for all is easier to take back. Each group is an undo step by its name ("Place U7 and its 9
  parts"); `kc undo` takes back the last, `--back N` all. It `STOPPED` (exit code 1) when they undo or change something, begin a track, a move or a dialog: ask what they want.
  Called again it goes on, and leaves alone what they undid or moved and what was to go where that lies; without `--steps` it places all that is left, what they undid too. While it
  runs parts may lie on each other for a moment: the plan was checked for the end, so no rule check in between, and don't run `kc drc` then.
  KiCad fills the zones at each step: under a second on most boards, ten on one of 1500 parts, where all at once is better.
- `--apply` refuses if one of its parts was moved, locked or deleted meanwhile, or if something new lies where one is to go; then plan again.
