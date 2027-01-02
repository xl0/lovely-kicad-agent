# Routing: `kc route`

(Parts not placed yet, or badly: [placing.md](placing.md).)

Lays the open lines of the nets you name, all at once, so that they make room for each other. It works on a copy: the open board,
the person's too, is not touched, and unsaved edits are in the copy. You get a plan: numbers, KiCad's rule check, a picture.
Show the person the picture and the numbers; what they agree to goes on the open board:

    kc route --apply 3                    # all of plan 3 as one undo step, `kc undo` takes it back

The person can go on working meanwhile. If the board has changed since the plan, it is first tried on a fresh copy: it goes on the board
only if it joins as much there as it did and the rule check finds nothing that it did not find then. Else nothing is done, and the answer
names what is in the way and the command to plan anew: do that, look at the new plan, apply it. Nothing of the person's is moved or
deleted but what the plan said it takes up, and that only if it is still as it was. Exit code 1: refused, or not as the plan said.
A plan that leaves lines open which are joined now is refused too, by name; `--anyway` only if the person wants just that.

    kc route 'SPI_*' CLK                  # quotes: the shell must not expand the *
    kc route --at U3 U4.7                 # the nets of these parts and pads
    kc route --area 80,50,120,80          # the nets with a pad in there; --inside: no new copper outside
    kc route --all --seconds 120          # all that is open
    kc route --from 26 --spare 5V         # go on from plan 26, applied or not: of its nets what still fits stays as it lay there; anew are only nets whose parts have
                                          # moved, that something is in the way of now, or that cut the copper --spare names. A minute, not twenty
    kc route SDA SCL --again              # take up what they have and lay it anew; locked and grouped tracks stay;
                                          # what finds no way again is left as it was ("NO BETTER WAY")
    kc route --at J1 --again --leave 20,30,35,60 'USB_*'     # but not what reaches into this box, nor these nets: a fan-out laid by hand
    kc route CLK --may-move 'GPIO*'       # these may be laid another way if CLK needs the room; none of them comes out of it torn
    kc route --all --pairs                # differential pairs too, side by side
    kc route --plans                      # they go after a day; --drop N, or all

`--seconds` (90 by default) is the most that searching takes, all rounds and KiCad's own router for the last lines together; the answer says `65 s, 41 of them searching`.
On top come reading the board, filling its zones and rule checks, more often with `--may-move` and where lines cut zones: 5 s on a small board, 10 to 30 on a dense one or with 8000
tracks. And about as long again as `--seconds`, at most, each: where ground that is still open has to keep room for its vias (`--no-keep-room` leaves that out), and with `--pairs`.
Give the command time to end. Lines whose turn did not come are told: `NOT LOOKED FOR to the end`, `not tried with KiCad's own router`.
Small boards get four tries side by side, of which the best is kept, so the same command can give another plan. Meant for some
hundred lines: a board with thousands does not get finished, lay it part by part.

## Wishes

What KiCad's rules say is kept to anyway: widths, distances, via sizes, keep-outs, rule areas. A few kinds are not, such as creepage
or assertions: the answer names those rules, and the rule check on the copy finds what breaks them. On top of that:

    --width '+5V=0.8'                     # mm; refused if a rule forbids it. Near tight pads down to half of it: the answer says how much
    --apart 'SW_*,ADC_*=1.0'              # mm between tracks of these, where there is room; the answer says where there was none
    --match 'DQ*,DQS=0.5'                 # nets of one length within 0.5 mm: laid first and apart, then drawn out by meanders
    --cost In2.Cu=3 via=2                 # so many times dearer than usual
    --prefer F.Cu=h B.Cu=v                # most tracks this way
    --planes In1.Cu,In2.Cu                # no tracks there; `none`: tracks everywhere
    --keep-off 80,50,95,60 10,10,30,20:In2.Cu     # no new tracks or vias in these boxes, or only not on this layer (no via there either: it goes
                                          # through all; 10,10,30,20:In2.Cu:tracks lets vias pass). The board gets no keep-out zone by it.
                                          # Zones fill the box as before, so what they join in there stays joined; a line that ends in it stays open
    --spare 12V MOTOR=8                   # filled copper of these nets carries current: a mm of others' track in it costs 4 mm, or as many as you say

No rule check minds a track across a 10 A area. The answer does: `CUTS FILLED COPPER OF SUPPLIES`, with nets, mm and layers. Who of them carries amperes you know from the schematic: name
those with `--spare`. 4 takes most tracks out at 1 to 8 % more length; from 10 on lines stay open on a full board. `kp drop` then says what is left of the copper.

On two layers with ground on the back, `--cost B.Cu=1.5` keeps the ground whole: about half the tracks there, some more vias.
Without `--planes` planes get no tracks: inner layers that the board declares as such, or that zones fill for more than half of the board, whatever their type.
A signal layer with a pour between its tracks is told from a plane by them: more than 10 mm of other nets' tracks per cm2, as no plane of KiCad's demos has. It is only five times
as dear. A plane that is cut that badly already passes for one, too: the answer says so (`is taken for a signal layer`), and `--planes In2.Cu` keeps off it.
The answer names them, also if lines stay open for it. A track in a plane cuts the way back of what runs over it: open one only if the person wants it,
`--cost In2.Cu=3` for that one, `--planes none` for all.

## A dense board: in which order

What a board of 700 parts taught; each step kept saves a round:

1. Place what carries current and the plugs first. Before anything is routed, `kc place --measure` ([placing.md](placing.md)):
   a plug far from its chip shows there in seconds, and in the router after twenty minutes. `kc place --where J5` has places for it.
2. Pins that may be exchanged (a controller's, an FPGA's): now, not when lines stay open.
3. Places that must stay free: rule areas on the board. `--keep-off` is forgotten by the next run.
4. Wide supplies first and alone, vias at their usual price. What each carries stands in `PROJECT.power.toml` (kicad-physics skill, `kp power`): begin that file
   with the schematic. `kc route` then spares the filled copper of these supplies by itself, lays a supply without a zone as wide as its amps want, if a track so wide gets to
   all its pads (`--width` goes before that), tells a line that is too thin for them, and names the
   `kp power` call that judges the plan, with the way back through ground, before it is applied. Without the file it knows of no current.
5. Short analogue and sense lines, with nothing beside them.
6. All signals together, the supplies spared: `--spare`.
7. Ground vias and stitching last, then `kp power` once more: signals have cut into planes meanwhile.

## A large board: go on, don't begin anew

The first run of some hundred nets takes many minutes. It is seldom right at once, and seldom wrong everywhere:

- Watch what `kc route` writes while it works, and say a word to it: next section.
- A plan that is nine tenths right: `--from N` with what was missing (`--spare`, `--keep-off`, moved parts), again and again. It need not be on the board, and never ends with more
  lines open than it began with. With `--may-move GPIO7` for what the board has in the way. Not with `--pairs`: for that, apply the plan first.
- On the board already: `e.unroute` or `--again` for the nets that are wrong, not for all. `--may-move` with the nets that the answer names (`other lines took the room: X`), a dozen at most.
- `--no-keep-room` in all runs but the last. Ground and supplies first, or last: a pad that loses its fill to a new line gets a via; where there is no room the answer names it.

## A word to a search that is at work: `kc steer`

The router weighs millimetres, vias and crossings. It does not know which copper carries 30 A, which net may go the long way, or that a part is about to move.
Run `kc route` in the background and read its progress every half minute or so. These lines ask for judgement; without any answer it goes on by itself:

- `AS IT LOOKS NOW it cuts filled copper of others: 5V 898 ... mm`: may it? `kc steer 'spare 5V=8'` makes that copper 8 times as dear for others, and lays anew what lies in it.
- `NO ROOM FOR ALL round 143,99: /SD_D1 /SD_D2 /VCCIO_FLASH`: they have wanted the same place for rounds. `kc steer 'first SD_D1'`: it goes as it likes best, the others give way.
  That is for a line that matters, not to get more lines laid: on full boards a tenth more stayed open for it. What helps the count is more time, a layer or a part that moves.
  `'leave VCCIO_FLASH'`: it is laid only if there is room in the end. Often the better answer is a part that moves or a pin that is swapped: `finish`, change that, `--from N`.
- `NO WAY AT ALL: /OFF_U (from 197,129)`: more time does not help. Look there: `kc look`. `leave` it, or `finish` and make room.
- `kc steer 'keep 80,50,95,60:B.Cu'`: nothing new in that box if there is any other way. For good, and strictly: a rule area on the board, or `--keep-off`.
- `kc steer finish`: goes on to clearing up at once. The plan is whole, only with less search behind it.

Several words go into one call, each in quotes. They are heard between two rounds, seconds on most boards. Once it says `bettering what is laid` only `finish` counts.
How many nets are in conflict foretells little of the end: don't break off a run for that. `bettering what is laid, 47 lines open as yet` does: it does not get worse from there; what
follows, KiCad's own router pushing lines aside too, may still lay a quarter to a third of them. If it is far more than your last plan left, `finish`, and change something.
The plan tells what was said (`STEERED while it searched`). `--from` does not take words over: say them again.

## Parts with fine pitch first: `kc fanout`

    kc fanout J3                                    # all open pins of J3 together: a short track and a via each; those of one net side by side share one
    kc fanout J3 --track 0.12 --via 0.45/0.25       # smaller than the net class says, as far as the rules allow
    kc fanout J3 --nets 'SD_*' --may-move GND       # ground vias near pins that find no way otherwise go elsewhere; the answer names stitching vias
                                                    # that found no other place and are gone, with where they were. Never
                                                    # taken: vias beside a pair's layer change. A ground pin never loses its via
    kc route --apply 4                              # a plan like the others; then `kc route` lays the lines from these vias on

Lines to a connector of 0.4 mm pitch or a QFN fail at its pins, not on the way: laid one group after the other, the first take the places for vias that
the next would need. So the order is: the pairs' own pins and the fan-out of fine-pitch parts, then the pairs, then the slow lines, then ground vias all
over (`stitching`). Where pairs and ground lie already, `--may-move GND` gets back what can be had.
Each pin that is led out has shown a way on to 3 mm outside the part, with all the others there. `on their own layer`: only a track, no via: look whether
it can go on. `NO WAY OUT` names the pin and what lies beside it. `with --track .. --via ..`: these sizes let more out. `NOT ALLOWED by the rules`: a smaller
distance would let more out, but takes a net class or a rule: the person decides, and nothing is laid so.
`what was found is taken back, as KiCad's rule check says`: so that the plan has no errors of its own; that pin is still to be led out, after the rule or the part has changed.

## A bus from one row of pads to another: `--bundle`

    kc route --bundle 'TX*'                         # these lines side by side on one layer, without a via; the rest of what is named after them
    kc route 'ETH_*' --bundle 'TXD?,TXCTL,TXC' 'RX*' --gap 0.3     # two bundles, 0.3 mm between their lines where there is room

For lines that stand in the same order at both ends. Laid one by one, each takes its shortest way, and that can close in the pin beside it: then
lines stay open or get vias though all would fit. The answer names such groups when that has happened (`stand in the same order at both ends`).
A bundle is laid before all else and stays where it is. `NOT among them`: those that found no place in it are laid with the rest, one by one;
often they stand out of order, or a place on the way is too narrow for all. `there would be a way if the bundle did not lie there`: name that line
in a plan before this one, or try a smaller `--gap`.
Default gap: twice the width of the lines, less where it is narrow, as between balls: the answer says how far apart they are for half of the way.
Lengths are told, not evened out. Not together with `--pairs`, `--match`, `--may-move` and `--swap`. With pads on the surface at both ends there
is only the layer they are on; between pins through the board the one that takes most of the lines, then the cheapest (`--cost`).

## Pads that may be exchanged: an FPGA's balls, a connector's pins

Lines to a dense part mostly fail by the order they arrive in, not for want of room. Where the nets may take other pads, say so:

    kc route 'D*' 'CLK*' --swap U3                     # those of them that are on U3 exchange their pads among each other
    kc route 'D*' 'CLK*' --swap 'U3:D*=A*,B*,C7'       # only D*, and among these pads: their own, and those of no net
    kc route 'D*' 'CLK*' --swap 'U3:D*' 'U3:CLK*' --fix D5 B12     # two groups, each for itself; D5 keeps its pad, B12 its net
    kc route 'D*' 'CLK*' --swap 'U3:D*' --series 'R6*'             # resistors between U3 and the lines: the plan puts them beside U3
    kc route 'D*' --swap 'U3:D*' --plug GND 1V2                    # nets whose pads on U3 get their vias first; default: those with a zone
                                                                   # on another layer. `share one`, `NO PLACE`: told

Which pads can take which signal the board does not know: ask, or read the data sheet (banks and their voltage, clock inputs, pairs,
configuration pins), and make each such set a group of its own. Pairs, `--match`, `--may-move`: not in the same plan.
Name all lines that have to come out from under the part, and give it time (`--seconds 300` for a hundred lines).

The plan has the list (`swap.csv`: pad, net, what it had) and the tracks for it. Nothing in the schematic changes: show the person the list. If they
agree, give the pads their nets there, `kc sync`, then `kc route --apply N`: until the board's pads have these nets it refuses and names them.

## When all is laid: wider tracks, `kc widen`

    kc widen                                        # all nets: tracks slide apart where there is room, then get wider where 0.1 mm more than the rules ask stays free
    kc widen '+5V' --apart 0                        # as far as the rules allow: for a supply, where volts and heat count
    kc widen '+5V' 'VBAT*' --width '+5V=0.5,0.8,1.2' 'VBAT*=1,2'   # these nets, or a net class by its name; and the widths to try
    kc widen --no-move --max 0.3                    # every track stays where it is; none gets wider than that
    kc widen --apply 5                              # the plan on the open board, one undo step

The router lays all lines as thin as the class says and as near as allowed. This is the last step, after all lines, pairs, meanders and stitching vias: lines that have
slid lie on no router's grid any more, so `kc route --may-move` can't move them. It is a plan as with `kc route`: a copy, KiCad's rule check, a picture; half a minute
for 8000 tracks, two minutes for 25 000.

- Without `--width`: usual widths up to twice what the net class says, or what the track has. Beside a pad no wider than the pad. A narrow place holds back only itself: there the track stays thin.
- Pieces between two bends slide, all angles stay. What ends at a pad, a via or a branch, and arcs, stay in place; so do tracks that the rule check had something against.
- `nearer to a neighbour than 0.1 mm more than the rules ask`: before and now. With `--apart 0` the wider tracks use up the room that sliding made: less resistance, but on most
  boards more lines at the smallest distance than before, which is worse for crosstalk and yield. So for supplies only, or if the person wants it.
- `left out`: differential pairs, net classes for an impedance (a number of ohms in the name, a tuning profile), nets that a rule for lengths names, that have meanders or are numbered like one
  that has (D0 to D7), antennas by their name. A width there is what it has to be. Wrongly taken for one: `--also NET`. **It knows them by names and rules only**: a clock or
  an RF line of 50 ohm in a class that does not say so gets wider, and loses its impedance: `--leave NET`. If in doubt, `kp impedance` first.
- `taken back`: what KiCad's check found, or what shut the way for a zone's fill to a pad, is as it was. `filled copper that gave way`: how much the fills have lost; if a supply is
  among them, `kp drop`.
- What sliding gains: 1 to 40 % more track gets wider than with `--no-move`, most on dense boards; with `--apart 0` it matters only where lines are packed (a VME board of
  12 layers: 38 m instead of 24). `--no-move` leaves the person's own drawing in place.

## Tracks in the gap between two pads: `kc exits`

    kc exits                                        # all pads; `kc exits U3 'SPI_*'`: of these parts and nets; --leave NET
    kc exits --apply 6                              # the plan on the open board, one undo step

Where a pad of another net stands within 0.6 mm beside a pad, a track that leaves sideways, or sticks out over the long edge, fits the rules, but lies where solder bridges. This
lays the first pieces of such tracks anew: out over the pad's end, then on to the old line; a track wider than its pad is as narrow as the pad for that long. `kc route` and
`kc fanout` do it themselves with what they lay (`tracks lay in the gap between their pad and the one beside it`), and `kc widen` makes nothing wider into such a gap: the command
is for tracks that lie already. A plan as with `kc route`. A preference: what would come nearer to anything than the rules ask, or cost a via, a sharp bend or more than 1 mm, stays
and is counted with the reason.

- Not looked at: pads with nothing beside them, round pads and those with a hole, the gap between the two pads of one small part.
- Off the middle is fine: a track within its pad's width is left alone.
- Locked and grouped tracks and arcs stay. The two lines of a pair move alike or not at all; nets with meanders or a rule for lengths keep theirs within 0.05 mm.
- Before `kc widen`. `kc route --may-move` and `--from` can still take such lines up: only the pieces next to a pad lie beside the router's grid.

## Teardrops: `kc teardrops`

    kc teardrops                                    # all vias and pads; `kc teardrops U3 J1.4 'SPI_*' 12.5,40`: of these parts, pads, nets, of the via at that place
    kc teardrops --area 80,50,120,80 --only vias holes    # only what lies in there; vias, pads with a hole, SMD pads (smd)
    kc teardrops --leave U7 'USB_*' 10,10,30,20     # not these parts, pads, nets, places, boxes
    kc teardrops --off U3                           # take them off
    kc teardrops --apply 7                          # the plan on the open board, one undo step

Copper that flares from the track to the pad: the joint holds if the drill is off, or the board bends. A plan as with `kc route`. KiCad shapes them, and anew whenever a track or pad
changes: they are a setting of each via and pad, and no work to redo. So they come last, after `kc widen`, and a pad that gets its track later gets its teardrop then.

- KiCad fits each to the clearance of its neighbours, but looks neither at keep-outs nor at the spokes that it takes from a pad beside it. What the rule check finds so that was not there
  before is `left as they were`, named with why; the rest is made.
- `get none`, by why: no track; a track nearly as wide as the pad (over 90 %); the fill of its zone joins the pad already; too little room.
- For good, and for the person to see and draw: a rule area named `no teardrops` that forbids nothing else (Place > Draw Rule Areas), or
  `e.zone(None, ['F.Cu'], corners, keepout='teardrops')`. What touches it on a layer of it gets none, and loses those it has. KiCad itself does not know the name:
  its own dialog (Edit > Edit Teardrops) puts them there all the same.
- Left out unless named itself: pads for solder balls (nine round SMD pads or more on a part), as the copper within the opening of the mask takes solder from the ball; antennas by the name.
  Not left out: pairs, lines of one length and pads of fine pitch. A teardrop is no wider than its pad and half as long, some 0.02 pF at a via, which no line below some GHz notices, and
  changes no length. At the vias of a pair one line's can come out smaller than the other's for want of room: `--leave` those nets if that matters.
- Sizes: the board setup's for round and other pads; `--size 50,100`: length and width in percent of the pad; `--curved`. What has teardrops already keeps its sizes without these two.
- Those where a track changes its width are a setting of the whole board, in KiCad's Board Setup > Teardrops: the person's, as no undo takes it back.

## Reading the answer

- `open:` a line that is left, and why. "other lines took the room" names them: let them move, make a layer cheaper, or move a part.
  "no way through, even across the other new lines": something fixed is in the way, more time won't help.
- `that no plan of the last day has laid`: with `--again`, how much of what goes was laid by a hand, or is older. Work of the person's hands is worth
  more than a plan's: ask, or spare it with `--leave`. KiCad does not know who laid a track, so nothing is spared by itself but what is locked or grouped.
- `U22 has 7 of the 9 open lines` (or `lines that go a long way round`: three times the straight way and 20 mm more): it may stand badly for its lines. Ask
  whether it may move, before you open a plane or give more time. A board's main chip has most lines of any kind: `it is on 80 of the 100 nets` says so.
- `within 2.5 mm of where these begin, end or got stuck lie ...: --may-move A B C`: whose tracks may close these pins in, nearest first. The next run, with these.
- `taken up, as they lay on something else`: a part was put on tracks. With their nets in `--may-move` the pieces under it go and the nets are joined round it.
- `TOO THIN FOR ITS CURRENT`: by heat alone (10 K), for the whole current of the net; a branch may do with less. `kp power` on the plan has the last word.
- `WIDE LINES THAT HOP over thin ones`: a supply that goes down and up again to step over signals. Vias are dearer for wide nets already, so there was no other
  way with the rest as it lies: lay it first and alone, the thin ones after it. `--cost via=1` for signals tempts it, too.
- `CUTS INTO THE PLANE of GND`: how much track lies in a plane you have opened, the longest slot and where, and whether the plane falls into pieces. Show the person.
- `it would have cost X a line that is joined now`: with `--may-move`, X found no way back, so it stays as it was, and what stood in its room went back.
  The rest of the plan holds. `NOTHING GAINED`: no line found a way; nothing is moved then.
- `left open, as the way found is a detour`: more than ten times as long as straight, and by 30 mm at least. Nobody wants such a line, and it takes others'
  room: make room where it starts (a part, a via, a track in the way), or `--far`.
- Differential pairs are left alone and named, unless you say `--pairs`. Nets that are only named like one (`VIN+`, `VIN-`): `--single 'VIN*'`.
  KiCad knows a pair only by P and N, or + and -, at the end of its names. For `USB_DP`/`USB_DM`, `CAN_H`/`CAN_L` and the like, with pads side by side,
  the answer gives the `kc rename` that makes them one: the person's names, so ask first.
- `--pairs`: the pairs first, side by side, then the rest around them. A pair that is in the way of other lines is taken up and laid again
  elsewhere, a few rounds at most; `NO WAY FOUND` names those that it did not work out for. Skew is told but not evened out. Takes some
  minutes on a board with dozens of pairs. Not with `--may-move` or `--inside`. KiCad knows a pair by names that differ in the last P
  and N, or + and -, only: others, such as `X_H` and `X_L`, are laid as single tracks, and the answer says so.
  `WIDER than the pitch`: with its width and gap it can't leave its pads side by side; a rule area at the part with smaller ones lets it out.
- A net with a zone is joined by it; it gets a via or a short track only where the zone does not reach.
- Nets that you did not name lose nothing, but for those of `--may-move`. Where new tracks cut a zone of theirs apart, `also new` names what joins the pieces again. What was open of them
  before stays open, and is told there: name the net to have it laid.
- Ground may come last: if the lines you name would close in open pads of a net with a zone, they are laid once more so that those keep
  room for their vias ("keep room"; the search takes its seconds again then), if that leaves fewer lines open all in all. `FOR THAT`:
  what it cost the lines you named. Those vias are not in the plan: lay that net next. `CLOSES IN`: no such way was found; then lay it
  first, or all together. Not looked at with `--pairs` or `--match`: lay ground first there.
  `--no-keep-room` leaves all of that out: for a quick look, or if ground lies already where it matters.
- The hole of a via stays 0.1 mm from any pad with solder paste, 0.15 where there is room, as with `e.via(near=)`; not at the price of a line that
  stays open. Those that are nearer are counted and the first ones named.
- Vias: how many of them the nets could do without as the other lines lie, and for how much more track.
- `takes up`: tracks and vias on the board that the plan replaces. `MORE THAN WAS THERE`: the old way was shorter or had fewer vias.
- `the grid is ...`: tracks and vias lie on a grid of 0.1 mm, 0.05 on small boards. Between the pads of a BGA a via has some 0.03 mm of play: if the part
  is turned by 45 degrees, or has an odd pitch, the grid is made to fit it. Parts that it does not fit are named: with `only 69 of 225 places`
  most of their inner pads can't be reached. Turn or move that part (square on, its pads at multiples of 0.05 mm), or lay its lines in a plan of their own (`--at`).
  What lies on such a grid only a plan with the same grid can move (`could not be moved, not on the router's grid`): name a net of that part too.
- `could not be moved, ...`: nets of `--may-move` that stay as they lie, a line for each reason, with the first place. `open themselves`, as after `kc fanout`: name them among the
  nets to lay. `not on the router's grid` (drawn by hand, or by another program: often most of a board), `an arc`, `too near to something there`: name those that matter among the nets
  to lay, with `--again`; that takes up what the others named have, too, so `--leave` what is to stay. `locked`, `in a group`: one such piece holds the whole net; ask.
- `run over one another`: two lines along each other on neighbouring copper layers couple through 0.1 mm of laminate as if they lay side by side without a gap, and no rule check
  finds it. Look who they are: a clock over a data line wants another way, two slow ones do not matter. Told from 3 mm on; supplies with a zone are left out.
  `--prefer F.Cu=v B.Cu=h`, neighbours across each other, takes most of it away and costs next to nothing (on one demo 120 mm left of 560); try both ways round.
- `ERRORS OF ITS OWN`, in the first line: the plan breaks rules. `NOT TO BE APPLIED` says how what lies there is laid elsewhere.
- `no way at all for a line of X`, with `--width`: too wide for its pads, even as narrow as it gets there. A smaller width, then `kc widen`.
- `DRC`: what was not there before, in full. Look at the picture too: legal is not yet good.
- "rules that ... were kept to everywhere": KiCad can't tell where they hold, so nothing was laid nearer anywhere.
- "rules that the router does not go by": errors by these are to be expected. Look at each: move a part, or lay that line by hand.
- `--match`: the length they came to, and `NOT MATCHED` with the reason. Meanders need room: some 1 mm between the nets. The longest sets
  the length, so a net with a detour, or with many pads, makes it hard for all: leave it out, or move its part.
- Arcs, blind vias, a match between pairs: not done. Rules for lengths are not looked at while laying; the DRC reports them.
