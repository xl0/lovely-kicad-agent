# Placement by an agent: a lab

`router/placer.cpp` puts the parts of a board that may move where they can be routed from; `skills/kicad/scripts/kicad_agent/placeio.py`
writes the board for it, says what each part is for, and moves the parts. Here boards with good placements lose their small parts, get
them back from the placer, and both are laid by the same router (`routing/README.md`). A cost proves nothing, the router does.

    export ROUTING_LAB=$LAB KICAD_AGENT_PREFIX=.../dist/NAME PLACER=$LAB/kicad-placer
    P=skills/kicad/.venv/bin/python; B="$P agent-loop/placement/bench.py"
    g++ -O3 -fopenmp -std=c++20 -o $PLACER router/placer.cpp

    $B strip BOARD.kicad_pro OUT [--ics] [--fix 'J*' ...] [--free 'B*' ...]   # small parts, with --ics chips too, go; pours for places go
    $B place OUT a seeds=8 threads=8 [key=value ...]                         # OUT/a.1 is the best try, a.2 the next; figures
    $B judge OUT bare a.1 a.2 --seconds 40 --seeds 3 [--threads 2]           # `bare`: the person's. A line each, OUT/r-a.1.png
    $B judge OUT bare a.1 --quick                                            # the router alone: open/mm/vias of each seed, no rule check
    $B write OUT [--ics ...]                                                 # after a change to placeio.py
    $P agent-loop/placement/test_place.py [--source KICAD_TREE]              # `kc place`, what it promises: five minutes; in all.sh too, in parts

A board like none of the demos, many parts at fixed places and odd angles round one BGA: `routing/synth.py DIR --parts 32 --disc 30`, or
200 as it stands; `strip` with `--free 'B*' 'RC*' 'RD*' 'CU*' 'CB*'`.

    $P agent-loop/placement/blind.py PLAN_DIR OUT [PERSON.json]              # two neutral pictures of a plan, for a judge who is not to know which is which

    $P agent-loop/placement/bench_where.py ask|names|route ...               # `kc place --measure` and `--where`: is a part found that was put to a bad place, what does the router say

`tries` in a plan's directory says how each try was routed. A judge without a stake finds what no number shows: give a fresh agent the pictures of
`blind.py`, several boards at once, A and B by chance, and ask which it would take and why.

One seed of the router says little: on StickHub the same placement gives 0 or 2 open lines. Compare the three numbers.

## How it works

1. Straight lines: each net a tree, each line on the layer where it crosses least. Seconds, also for 600 parts.
2. The same moves again with real ways: every net is laid on a raster of half a track's pitch round the pads that are there, over others
   where it has no way of its own, at a price; pads on planes get a way to the next place for a via. After a move only what it touches is
   laid again, by joining what is left of the old way. Of lines over 15 mm only the way out of either end is laid.
   Some tries begin with the board as it lies, cooler, and there each part that leaves its place costs (`stay`), more in a row with its like (`row`).
   A part that has to be near its pin (`Role.within`) pays ten times as much for each mm beyond that, but not in a unit: there it would break up the copies.
   Ground that lines need is dear to parts (`dear_ground`): before the edges of dense chips, by lines per mm, and on the straight ways of differential pairs.
   Small parts at pins of one chip whose lines cross pay for it (`knots`): they come to lie in the order of the pins. From nothing, crossings of such lines in a try, on average
   without -> with: One-Air-Max 66 -> 7, coldfire 2.4 -> 0, feather 3.4 -> 0.9; routed about the same.
3. What still lies on something goes to the nearest free place (`settle`): units as a whole first, then the large parts, then the others.
4. What is still too far from its pin gets the best free place round the pin (`tighten`). If there is none for a crystal, its capacitors or the first capacitor of a supply
   (`Role.grave`), it takes one where only less grave parts are, keeps it, and they are settled anew (`claim`). For the others some have to go (`shove`): all that lie on something or are too far
   from their pins look, in random order and again and again, for a better place near; who finds none takes now and then the least bad other one, and so its neighbours look
   too. If more lie on something after that than before, it is taken back. When mending, only what was asked for with `--near` or `--at` has to be near.

Parts that belong alike to chips of one footprint share one place in the chip's frame (`Units`), from the first move on: a move of it moves
all copies. Half of the tries have one kind of unit, the others two or three, by the side where the lines leave.

`kc place` then routes the best three and compares net by net with the board as it lies: of a mended one the parts go back whose move was good for nothing
(`bound` says what goes back with them), and that is routed again, up to five times.

A few parts of a large board: only the window round what their lines can need stays on the copy. Six parts, before -> after: `vme-wren` (1508 parts, 12 layers) 736 -> 72 s,
`video` 56 -> 17 s, with the same verdict. Nearly all of the time had gone into filling zones (20 times), the router's raster and lists of all parts.

`test=1` prints how the sums go.

## What was learned

All figures: all copper of the nets concerned, open lines / mm / vias, laid by the same router; 60 s of search. "Blind": which of two neutral pictures (`blind.py`)
a fresh agent took that did not know which was which.

A board that somebody finished, small parts named, `--unroute`:

| board | as it lies | plan | parts moved | blind |
|---|---|---|---|---|
| openair-max | 0/3434/399 | 0/3405/399 | 5 of 159 | the plan, clearly |
| coldfire | 0/3185/141 | 0/3181/136 | 15 of 103 | the plan, clearly |
| pic_programmer | 0/1667/6 | 0/1662/6 | 2 of 41 | the plan, slightly |
| complex_hierarchy | 0/1282/0 | 0/1270/0 | 4 of 61 | the person's, slightly |
| multichannel | 0/441/29 | 0/439/29 | 1 of 7 | no difference |
| RoyalBlue54L-Feather | 0/619/123 | the same | 0 | the plan, slightly, over six moves that are no longer made |
| tiny_tapeout | 1/2596/221 | the same | 0 | the person's, clearly, over nine moves that are no longer made |
| StickHub | 0/729/86 | the same | 0 | |

The verdicts are on a state some rules older, when more was moved. Since then a part without a pin of its own, or far from it, stays, and so does one that would come to lie farther from
its pin; what a net gains is shared by those that move on it; and what only makes room for others is weighed together with them. Of each board one agent was asked once; earlier ones, on
earlier states, chose the person's far more often.

These boards are where the faults were found, over eight rounds. So here some that were never looked at before the end (measured before the last few rules came in); of the large ones the first piece of 40 x 40 mm
with 40 to 90 small parts. On those two, of 1100 and 1500 parts, a plan took 11 and 13 minutes: each round of putting back is a fill and two rule checks of the whole board.

| board | as it lies | plan | parts moved | blind |
|---|---|---|---|---|
| video, `--area 60,60,140,120` | 0/14799/433 | 0/14804/432 | 4 of 53 | the plan, clearly |
| cm5_minima | 0/1023/379 | 0/1025/379 | 1 of 46 | the plan, clearly |
| vme-wren, `--area 91,82,131,122` | 0/6167/2053 | 0/6135/2049 | 1 of 37 | no difference |
| jetson-agx-thor, `--area 60,54,100,94` | 0/5472/1872 | 0/5449/1873 | 3 of 90 | not asked |
| interf_u | 0/1071/8 | the same | 0 of 12 | |

Without `--anew` a placement from nothing is taken only if fewer lines stay open; the answer says what it would come to.

The same boards from nothing, small parts beside the board (complex: chips too), against the person's:

| board | open/mm/vias | blind |
|---|---|---|
| coldfire | 0/2360/126 | the person's |
| openair-max | 0/2861/149 | the person's |
| RoyalBlue54L-Feather | 1/617/48 | the person's |
| pic_programmer | 0/1290/1 | the person's |
| multichannel | 0/311/9 | the person's |
| complex_hierarchy | 0/1278/23 | the person's |

So it routes, and nobody would take it over the work of somebody who knows the board. What the judges named: lights away from their labels, power parts out of their chain,
crystals and what belongs to a plug put where there was room, no order that the eye finds. `synth.py`, 388 parts, 90 s: fixed angles 0/14442/897, `--turn` by 90 degrees 0/14236/911,
by 45 1/14824/928.

## `kc place --measure` and `--where`

`bench_where.py ask`, seven demos: one part at a time, with its small ones, put to a random free place where the lines are longer by 1.5 % of all or more. "First": in its own list, chips or plugs.

| moved | named | first | among three | its old place offered, or one as good |
|---|---|---|---|---|
| 100 chips | 96 | 90 | 96 | 100 |
| 46 plugs and modules | 42 | 9 | 34 | 43 |

Of both lists together only 56 of the 146 came first: finished boards have plugs that stand far from their chips for the case's sake, and these are named too, as the netlist can't tell. On the demos
as they are three chips are named, on two boards, and nine plugs, on four; on vme-wren and video nothing.

`bench_where.py route`, 40 to 90 s of the router, three seeds, all lines laid from nothing:

- Put to a bad place and from there to the first place offered: 17 of 18 times shorter tracks, by 2 to 7 %; fewer open lines 6 times, by up to 13, more twice, by about one.
- What is named or offered on the demos as they are, moved: 13 of 14 shorter, by up to 11 % (J503 of cm5_minima). So the names are right for the lines, whatever else speaks for the old place.
- A mm of half perimeter is a mm of track (0.95 to 1.1 laid). **Open lines it does not foretell**: they stay within the router's noise mostly; on cm5_minima a chip whose lines were only 51 mm longer
  left 19 open instead of 6.

What a judge without a stake found and no number had shown:

- Parts without a courtyard lay inside others; KiCad's check is blind there. Of openair's 210 parts 197 have none: 33 overlaps then, none now.
- Taking up all tracks of all nets concerned, and laying old and new places afresh, makes any new placement look good. What counts is all copper in the end, with what may stay.
- A part that moves for nothing is a fault. So each has to earn its move by the router's result.
- Carrying a capacitor 40 mm to the pin that the netlist speaks for is guessing at what the person meant: ask instead.
- Connectors have odd names (`MCU_PORT201`): go by the footprint.
- Chips placed before the resistors at their pins are blind: a buffer lay at the board's edge, 60 mm from its sensors, until nets were seen through such resistors.
- A pad on a via of its own net is no error to KiCad, but the solder runs into the hole.
- A line for each part, how far from its pin before and after, shows bad moves that every sum hides.

And before that:

- Fewer crossings and shorter lines alone route worse: StickHub had a third of the person's crossings and 7 to 20 lines open. What was
  missing is only seen by laying: gaps too narrow for a track, pins shut in by the parts of their neighbours.
- A model that allows what the router doesn't is exploited at once: vias in pads, solder mask art, a price for a line without a way
  that is less than the way.
- StickHub's cost is lower than the person's, and it routes far worse. So the router has to judge, never the cost.
- A capacitor's pin: shared out over the chips first, then over connectors. All at the nearest pin wall the chip in.
- A reward for lying alike gave half of the copies alike; one shared place gives all. On a crowded board no place fits every chip: then
  the search for it has to go round the whole chip, and may count only what can't step aside, or every copy ends up on its own.
- Teardrops are zones: whoever asks which nets are poured has to leave them out.
