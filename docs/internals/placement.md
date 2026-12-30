# Placement

`kc place` finds places for parts so that they can be *routed*, and it proves it: the best tries are laid by the real router, and the one that routes best is the plan. As with routing, everything happens on a copy.

- [What each part is for](#what-each-part-is-for)
- [The placer](#the-placer)
- [The router as judge](#the-router-as-judge)
- [A run: 94 parts from nothing](#a-run-94-parts-from-nothing)
- [Patterns, and what it can't do](#patterns-and-what-it-cant-do)

![Stages: roles, straight lines, laid lines, settle, best three, router, rule check, plan](images/placer.svg)

## What each part is for

A placer that only wants short lines puts a decoupling capacitor anywhere on the supply net. All its pins are "connected" there; it is still useless. So before any search `placeio.roles` reads the netlist as an engineer would, and says for each small part which *pin* it belongs to:

| It sees | It concludes | Pull towards the pin | At most |
|---|---|---:|---:|
| capacitor from a supply to ground | decouples one supply pin; the smallest first, one a pin | 3 (its ground pad 1) | 3 mm |
| ≥ 47 µF, or larger than 30 mm² | for all of the net: at the regulator, coil or plug that feeds it | 1 | |
| crystal | at the oscillator pins, before all else that hangs there | 10 | 5 mm |
| inductor | at the switching pin | 4 | |
| divider at a feedback pin | at that pin | 3 | |
| resistor in series | at the pin that drives the line | 1 to 2 | 5 mm |
| protection | at the plug | 3 | |

These are rules, not a model. They are right most of the time, and wrong in ways that a reader notices. So the answer says for every part what it was taken for, and the agent corrects it: `--near C22=MK22.5`. **The netlist gives the default, the model gives the judgement.**

Parts that belong alike to several chips of one kind form a **unit**: one place in the chip's own frame for all of them. A move of the capacitor at one microphone moves it at all of them. The copies are exact by construction, and the search has far fewer variables.

## The placer

`router/placer.cpp`, 1500 lines: simulated annealing, in two phases with the same moves and a different idea of what a line is.

**Moves:** shift a little; turn; jump beside something it is joined to; swap two parts; move a chip with all that belongs to it; line up with a neighbour. Worse is accepted with probability exp(-Δ/T), and T falls from 4 to 0.02 (in mm of track).

**Phase 1, straight lines.** Each net is a tree of straight lines, each on the layer where it crosses least. The cost is a sum in "mm of track":

| | |
|---|---|
| length of the lines | 1 a mm |
| crossing | 3 |
| via | 3 |
| line over a foreign pad | 1.5 |
| overlap of two courtyards | 20 a mm, times 0.15 at first and 5 at the end |
| pad with no place for its via to a plane | 6 |
| more track in a cell of the board than has room there | 3 a mm |
| part farther from its pin than its role allows | 10 a mm |

Seconds, even for 600 parts. But straight lines say nothing about whether a line gets *between* two parts.

**Phase 2, laid lines.** Now each net is laid on a coarse raster, over others where it has no way, at a price. After a move only what it touches is laid again. This is where the search sees that a gap is too narrow or a pin walled in.

**Settle.** What still overlaps goes to the nearest free place. Whoever is too far from its pin gets the best free place round it, or pushes others away. If a crystal or the first capacitor of a supply is still too far then, it takes the best place at its pin, and the less important parts there have to find another (`claim`).

![Start, end of phase 1, end: overlap falls from 220 to 20 to 0 mm](images/placer-film.png)

*First try of the run below. Green moves, grey is fixed. The start is not random: each part begins at the pin it belongs to, all on top of each other. Phase 1 halves the crossings. In the end there are more straight crossings again: phase 2 no longer counts them, since it knows the real ways.*

Some eight tries run side by side, with different seeds and numbers of unit kinds. If the parts lie on the board already, some tries begin with that state, cool, and with a price for each part that leaves its place. They *mend* instead of placing.

## The router as judge

The placer's cost has been wrong too often. On one demo it found a placement with a third of the crossings and shorter lines, and 7 to 20 lines could not be routed. So:

1. The best three tries, and the board as it lies, are routed with the real router.
2. They are ranked, in this order: nothing overlaps; no new rule error; fewest open lines; what mends before what begins anew; then track + 4 mm a via + what is too far from its pin.
3. **Each move has to earn its place.** Of the best mended try, every part whose move gained less than 3 mm by the router's result goes back, with what belongs to it. Then it is routed again, up to five times.

The third rule came from asking agents who did not know which picture was whose. They disliked nothing more than parts that had moved for no reason.

## A run: 94 parts from nothing

The microphone test board of whisper-cam: 153 parts, 4 layers, round with a tab. 32 microphones, plug, test points and screws are fixed by their function. The three chips and 91 small parts lie beside the board, no track is laid.

### Step 1. Chips first

**Intent:** a chip decides where a dozen small parts go, so it needs the choice first. The small ones stay outside.

    $ kc place 'U*' --seconds 20 --routing 10 --threads 8
    plan 1: 3 parts placed, the best of 8 tries, 3 of them routed, 12 s
    left out of account, as they lie beside the board and stay there: C1 C2 C3 ... (91)
    but lines go on through C38 R1 R2 ... of these: what lies behind them draws too.

**Reading:** the second line matters. Without it a clock buffer would see only resistors that aren't placed yet, and no microphones. The placer looks *through* the parts beside the board. In an early version it did not, and a buffer ended 60 mm from its sensors.

### Step 2. Everything else

    $ kc place --apply 1
    $ kc place 'C*' 'R*' --seconds 30 --routing 15 --threads 8
    plan 2: 91 parts placed, the best of 8 tries, 3 of them routed, 48 s
    routed as a proof, all copper of 66 nets: 0 open, 1810 mm, 109 vias
    FAR FROM ITS PIN, no room nearer was found: C22, decouples MK22.5 (/VMIC_6), 6.3 mm in a straight line, 22.3 along the copper;
    it should be within 3. Round that pin lie MK21 R111
      C5: decouples MK5.5 (/VMIC_2): 1.9 [2.0] mm; 9 more lie the same way: C6 C7 C8 C16 C21 C27 ...
      R9: in series at U1.3: 2.7 [2.4] mm; 1 more lie the same way: R13
      ...
    unit: C2 round MK2, the same round 11 more: MK3 MK4 MK11 MK12 ...
    no room for the unit, so placed on their own: C1 (MK1) C9 (MK9) ... C22 (MK22) ...

![Left the board before, right with 91 parts placed and routed as a proof](images/place-2.png)

The three routed tries were 0 open / 1792 mm / 123 vias, 0 / 1850 / 119 and 0 / 1810 / 109. The third won: 14 vias fewer count for more than 18 mm.

**Reading:** the list has a line for each role; that is what the agent reads, not the sum. One of 91 is wrong. `C22` is 6.3 mm away, and the current takes 22 mm round. It names what lies round the pin.

### Step 3. The verdict says no, the agent applies it anyway

**Intent:** mend only this corner. `TP8`, a test point that stands beside the microphone, was fixed: free it, as nobody needs it exactly there. And say what counts: this pin.

    $ kc place --apply 2
    $ kc place C22 TP8 R111 --near C22=MK22.5 --seconds 10 --routing 8 --threads 8
    plan 3: AS IT LIES IS BETTER by what the router says. 1 parts placed, 2 best left where they are ... 14 s
    routed as a proof, all copper of 5 nets: 0 open, 142 mm, 3 vias; as the parts lie now: 0 open, 143 mm, 2 vias
      C22: near MK22.5, as you said: 6.3 [21.8] -> 4.1 [3.8] mm

<img src="images/place-3.png" width="330" alt="C22 has moved half a millimetre and turned round; its supply pad now faces the microphone">

**Reading:** the headline says "leave it": one more via for 1 mm of track. The last line says something else. The part hardly moved, it *turned round*. Its supply pad now faces the pin, and the way along the copper falls from 21.8 to 3.8 mm. That is why the capacitor
is there at all. The router can't value that. The agent can, and applies the plan.

The number in brackets exists because of such cases. For a long time the answer had only the straight distance, and this move would have looked pointless.

### Step 4. Route, and find a bug

    $ kc place --apply 3
    $ kc route --all --threads 8 --seconds 40
    plan 1: 67 nets, 269 lines: 243 laid, 26 open. ...
    open: GND from MK22.3 to 135.17,100.99: laid, but KiCad does not take it for joined: the zone does not reach it
    ...

**Reading:** 26 open lines, all ground, all at microphones, and the proof had found none. "Laid, but KiCad does not take it for joined" means that the router and KiCad disagree about the same copper. That is no routing problem. It is a wrong assumption in the tool.

It was: the pad round the sound hole must not be joined by the filled area. KiCad says so correctly, but the board has two ground areas, and `kc` asked for the wrong one. Four lines in `boardio.py` and a test, then the same command:

    plan 2: 67 nets, 269 lines: 269 laid, 0 open. 1886 mm (straight 1662), 110 vias, 21 s
    $ kc drc
    DRC: 0 errors, 39 warnings

This is why KiCad checks each plan and not the router. A tool that checks itself would have reported 0 open and been wrong.

<img src="images/tile-routed.png" width="560" alt="All 269 lines laid: front red, back blue">

1886 mm and 110 vias; the board as made has 2103 and 186. Again this compares less than it seems to: the original has wider supply tracks and extra ground vias beside layer changes, on purpose. What the run shows is that from 94 loose parts to a board without rule errors it took four searches, about
two minutes of computing, and one correction by the model.

## Patterns, and what it can't do

- **Large to small.** Chips, look, apply, then what belongs to them. On a large board by regions: `--area`, groups of 10 to 50 parts, several plans at once.
- **Place by hand what has a reason that the netlist doesn't know**, then let the search work round it. When whisper-cam's FPGA board was placed, the agent set capacitors along the edge of the FPGA with a loop in Python, kept the way of the network bus free, and gave the remaining 30 parts to `kc place`. Of 14 plans
  four were applied, two of them with `--but`.
- **Read the roles, not the sum.** The sum hides a single bad part; a line like that of `C22` names it.
- **Mend rather than place.** On boards that a person had finished, `kc place` changes little (0 to 15 parts), and a judge who didn't know which was which preferred its version or saw no difference in most cases.
- **From nothing, people are better.** On six boards out of six the judge took the person's. What it named: lights away from their labels, power parts out of their chain, no order that the eye finds. None of that is in the cost.
- No part changes its side, and connectors, lights and switches are never moved unless named: that is for the case and the hand.
