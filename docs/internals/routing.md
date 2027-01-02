# Routing

`kc route` is a batch search that the model steers. The agent says which nets, on what terms, for how long. It gets a plan: numbers, reasons, a picture. Then it changes the terms.
There is no "draw a track from here to there and see": for one line the agent uses `e.track` in a normal edit.

- [The router](#the-router)
- [What `kc route` puts round it](#what-kc-route-puts-round-it)
- [What the agent gets to decide with](#what-the-agent-gets-to-decide-with)
- [A run: a board in six decisions](#a-run-a-board-in-six-decisions)
- [The experiment: same nets, four orders](#the-experiment-same-nets-four-orders)
- [Patterns that work](#patterns-that-work), and [what does not](#limits)

## The router

`router/router.cpp`, 1600 lines of C++ without libraries. Text in, text out; it knows nothing of KiCad.

![Stages: snapshot, first round, rounds with rising prices, legal, polish, tidy, result](images/router.svg)

It is negotiated congestion, as in PathFinder for FPGAs. **Nets may overlap at first, and overlapping gets dearer until nobody wants it.** That avoids the main weakness of routing one net after the other, where the first ones
take the room and don't know that others needed it more.

**The map.** The board becomes a grid of 0.05 mm, or 0.1 mm if that would be over 3 million cells. For each net class and layer there is a map: may the *middle* of such a track be in this cell? All clearances are worked into the maps
beforehand, so the search only asks one cell. Custom rules that hold in regions have maps of their own.

**One net** is laid by A\* over (x, y, layer), from what is joined already to the nearest pad that is not, until all are. How far it still is, it
asks a second search over blocks of 4 x 4 cells that comes from the goal and sees walls, prices and vias: so it looks at some 20 000 cells and blocks for a line, not at 270 000. In the rounds
it trusts that a little more than it should (`greed`), later it doesn't. A step costs its length times the layer's cost, and on top:

| Term | Default | Purpose |
|---|---|---|
| filled copper of a supply | 4 a mm instead of 1, a via 3 more; from `--spare 5V` | the agent's say: this area carries current. Else a track runs across it, and no rule check minds |
| layer cost | 1; from `--cost` | the agent's say: B.Cu=2 means "only if it saves half the way" |
| `via` | 4 mm of track | later, in the last stages, 4 times that |
| bends | 0.15 for 45°, 4 times that for 90° | sharper ones are not allowed |
| **width** | a via costs up to 4 times as much for a net at least twice as wide as most; it is laid first | a line that carries current should not hop over thin ones |
| **history** | +2 for each round in which the cell was contested | the memory: such a place stays dear even when free again |
| **presence** | nets that are there now × `pres`, from 0.1, × 1.5 a round, up to 4 | the pressure: at first nearly free, in the end nearly a wall |

**A round** takes up each net that overlaps another and lays it again at the new prices, in random order; its lines that nobody contests stay. From 40 nets in conflict on, several are laid at once; they don't see each other, and the next
round sorts that out. Who is at work beside whom is then a matter of time: only with one thread does a seed give the same result again.

This is one search from the run below, all 151 nets at once. Orange: contested. The dumps were made by [`agent-loop/routing/film.py`](../../agent-loop/routing/film.py), which builds a copy of the router that writes its state down:

![Six moments: 112 nets clash at 5050 places in round 1, 6 nets at 22 places in round 20, then none](images/router-film.png)

Round 1 is what every net would like. The long orange bars are channels that several nets want. By round 10 most have spread out.

**Legal.** When the time is up or nothing clashes, whoever still overlaps is lifted, the worst first, and laid once more with all others as walls. What finds nothing is open. *Who* was in its way in the last round is kept: this is what the answer calls
"other lines took the room".

**Polish, tidy.** Each net is laid once more among the others, with dear vias and bends. Then, until the time is up: a net takes a better way *across* others, these are laid anew, and so on for up to ten nets. If the sum is better it stands, else all goes back.
Open lines are tried this way first. So the last seconds work on what is still open, then on beauty.

**Failure has a kind.** An open line is `no-way` (none exists even across the other new lines), `no-room` (there is one, but others have it) or `no-time`. This small distinction matters most for the agent, as you will see.
A search that takes long also looks backwards from the goal: a pad that is walled in is found after some thousand cells, not after all of the board's.

## What `kc route` puts round it

A route call is a program of several searches, on a copy of the board in a KiCad without a window:

1. **Copy** the open document, unsaved edits included, and note its revision.
2. **Snapshot**: rules asked from KiCad (`GetRoutingRules`), pads, copper, zones, the open lines. Inner layers that are mostly filled count as planes and get no tracks unless the agent says so.
3. **What needs order goes first**: bundles (`--bundle`), nets of one length with room between them for meanders (`--match`), pairs (`--pairs`, laid by KiCad's own pair router: if one can't pass, the router names what is in its way, that is lifted, and
   both are laid again).
4. **The search**, with up to four seeds side by side on small boards. As soon as one has no open line, the others get half as long again to do better.
5. **On to the copy, zones filled anew.** What new tracks cut off from a zone is joined in a further round.
6. **A second look for others' sake:** did the new lines wall in ground pads that still need a via? Then all is laid once more with them taking part.
7. **What was joined stays joined.** Compared with the board before: where a line is open that was whole, the old copper goes back, and with it only what can't lie beside it. Then one more search in the room that is left.
8. **KiCad's rule check** on the copy, before and after. Only new errors are told.
9. **Picture, reasons, files.** The plan is `edits.pb`: exactly the edit that `--apply` will send.

Over 127 real plans of the whisper-cam work, 39 % of the time went into step 4, 36 % into copying, filling, checking and drawing, 19 % into step 6.

`--apply 5` sends the edit as one undo step. If the board changed meanwhile it is tried on a fresh copy first. It refuses if the plan leaves a joined line open; `--anyway` overrules that.

## What the agent gets to decide with

| The answer says | What it means | What an agent does |
|---|---|---|
| `no way through, even across the other new lines` | What was there *before* is in the way. More time is useless | Look at the place. Move a part or a via, free a neighbour, open a layer |
| `other lines took the room: A B C` | A way exists, others have it | Lay them together, or let them move (`--may-move A B C`) |
| `stuck at 145.30,96.40 near pad ..., track [X] B.Cu` | The end of the line that can't get out, and what stands round it | Look there: `kc look --area ...` |
| `NO BETTER WAY, so left as they were` | A new way was found but would have torn a joined line | Take these nets up first, or leave it |
| `CUTS FILLED COPPER OF SUPPLIES` | Tracks make a slot in a plane or a zone | Weigh it: what runs over the slot? |
| `U601 has 19 of the 24 open lines` | It is about one part, not about routing | Move it, or lay its lines first |
| `also new, where the tracks cut zones apart` | A filled area was cut and joined again by tracks | If it carries current: `kp drop` |

The levers: which nets go into one call, `--from PLAN`, `--may-move`, `--again`, `--cost LAYER=`, `--planes`, `--spare NET`, `--width`, `--keep-off BOX`, `--leave`, `--seconds`. The most effective one is not an option: **what goes together into one call.**

## A run: a board in six decisions

The carrier board of whisper-cam: 172 × 82 mm, 4 layers, 310 parts, inner layers ground. Power, fast pairs and ground stay as they are. All 151 slow nets are taken up: 285 lines. As made they have 5554 mm and 307 vias.

### 1. The easy ones first

**Intent:** the obvious order. 124 nets without the 27 of the microcontroller U601, whose corner is crowded. That can be done afterwards, in peace.

    $ kc route $(cat slow) --threads 8 --seconds 60
    plan 2: 124 nets, 209 lines: 208 laid, 1 open. 3741 mm (straight 3191), 138 vias, 59 s
    open: /SD_CMD from 82.60,113.50 to XA1.62: no way through, even across the other new lines; stuck at 145.30,96.40
          near pad XA1.64 [-], pad XA1.60 [GND], new track [/UART_MOD_TX] B.Cu, pad XA1.66 [GND]

![New tracks in red and blue, one open line in pink](images/route-easy.png)

**Reading:** 208 of 209. The one that is left is not a matter of time.

### 2. Let the neighbours move

**Intent:** the cheapest next step. Name the nets round the pin and let the router push them.

    $ kc route /SD_CMD --may-move '/SD_*' /UART_MOD_TX /UART_MOD_RX /DBG0 /TMS --threads 8 --seconds 30
    plan 3: 1 net, 1 lines: 0 laid, 1 open. ...
    open: /SD_CMD ...: other lines took the room; stuck at 145.30,96.40 ...
    NOTHING GAINED, so nothing is moved

**Reading:** the kind has changed, from "no way" to "others took the room". With these five out of the way there is one. The search only can't get it to work out for all of them. So look:

![The pin row of the connector; two ground vias close to the pin on either side](images/sd-cmd.png)

`kc look --area 138,90,156,104`. The pin (circled) has a ground via on either side, and a differential pair below. Between the two vias there is room for exactly one via. The numbers of the vias: at (144.53, 95.85) and (145.73, 95.65), 1.22 mm apart; a via of
0.45 mm with 0.127 mm clearance on both sides needs 1.15 mm. It fits, but only with a tolerance of some hundredths of a millimetre.

### 3. One via by hand, the rest by search

**Intent:** decide the one thing that the search does not find, and leave it everything else. The net that runs under this spot goes up and is laid again together with it.

    with pcb.edit('SD_CMD: its way out first', clean=True) as e:
        e.unroute('/UART_MOD_TX')
        v = e.via((145.12, 95.72), net='/SD_CMD', diameter=.45, drill=.25); e.track('XA1.62', v, width=.127)

    $ kc route /SD_CMD /UART_MOD_TX --threads 8 --seconds 30
    plan 5: 2 nets, 2 lines: 2 laid, 0 open. 175 mm (straight 125), 5 vias, 17 s
    DRC, zones filled anew: 0 errors and 0 warnings that were not there before

(The first try at this edit had a wrong argument. It was refused as a whole, and the route call after it ran on the board as it was: 17 s lost, nothing to clean up.)

**Reading:** this is the division of labour. The model saw a constraint in a picture, did a sum, and put 1 via and 1 track. The search did the 175 mm.

### 4. The crowded corner last

**Intent:** now the 27 nets of U601.

    $ kc route $(cat nets) --threads 6 --seconds 60
    plan 7: 27 nets, 76 lines: 52 laid, 24 open. 1136 mm (straight 1193), 81 vias, 79 s
    open: /PowerMCU/NRST from C603.1 to U601.5: other lines took the room: /CLK_OEn /EN5 /IMA ... (13); stuck at 164.00,122.80
          near track [/UART_MOD_RX] F.Cu, track [/UART_MOD_TX] B.Cu, pad C603.2 [GND], new track [3V3_MCU] B.Cu
    ...
    U601 has 19 of the 24 open lines, 18 mm as the crow flies on average; it is on 27 of the 27 nets of this plan. If it can stand
    elsewhere, moving it (`kc place --at U601`) may do more than more time or tracks through a plane
    WORSE, new open lines in: Net-(U204-SW) (1)

![Pink lines radiate from the microcontroller](images/route-late.png)

**Reading:** a failure, and the plan is not applied. Moving U601 is suggested, but the agent knows something that the tool does not: with the *other* nets as they were made, the same 27 went in without a single open line (76 of 76, 1688 mm, 97 vias, 51 s). So there is room.
The 124 easy nets have taken it: they were asked first, and nobody told them.

The router's log says the same. Compare the negotiation of these 27 with that of all nets together (step 6):

![Clashes by round: the late 27 nets stay above 1000 after 12 rounds, all nets at once fall below 100 after 10](images/rounds.png)

A curve that lies flat above 1000 will not come down with more seconds: the walls are other nets that don't take part. The other one starts with twice as many clashes and gets below 100 in ten rounds, since everybody can give way.

### 5. All together, with what lies there

**Intent:** let all 151 negotiate. `--again` lays anew what is there already.

    $ kc route $(cat nets) $(cat slow) --again --threads 7 --seconds 60
    plan 8: 151 nets, 76 lines: 9 laid, 67 open. ...
    22 of these nets stay open, as they would have cost others a line that is joined now: ...
    open: /RAIL_FLT from TP29.1 to U202.3: laid, but it went back: it would have cost /SCL_PD a line that is joined now
    ...

**Reading:** worse than ever, but not because of the search. Its log ends with `polished: 6 open`. Then came the rule "what was joined stays joined": six open lines were lines that had been whole. Their old copper went back, the new lines
in its way had to go, whose old copper went back in turn ... until 67 were open.

The rule is right on a person's board, where nobody wants a plan that tears something. For a new beginning it is wrong. The agent has to say that it means a new beginning, by taking the lines up itself. Then nothing is joined, and there is nothing to defend.

### 6. All together, from nothing, with what was learned

    for x in nets: e.unroute(x)
    $ kc route $(cat nets) $(cat slow) --threads 8 --seconds 75
    plan 1: 151 nets, 285 lines: 284 laid, 1 open. 5175 mm (straight 4385), 249 vias, 86 s
    open: /PowerMCU/PWRKEY from U601.24 to 134.50,119.00: other lines took the room: /SCL; ...

One line. Three small attempts at it failed: twice `--may-move` with different neighbours, once a second layer. A way out by hand with the neighbours laid again only moved the problem to one of them. So the lesson of step 3 was used at the *beginning* instead:
both pins that turned out to be walled in get their via before the search, and then everything negotiates round them.

    with pcb.edit('Two pins get their way out first', clean=True) as e:
        v = e.via((145.12, 95.72), net='/SD_CMD', diameter=.45, drill=.25); e.track('XA1.62', v, width=.127)
        e.via(near='U601.24')          # finds the place itself: 168.5,120.78, 0.72 mm from the pin

    $ kc route $(cat nets) $(cat slow) --threads 14 --seconds 80
    plan 1: 151 nets, 285 lines: 285 laid, 0 open. 5360 mm (straight 4385), 255 vias, 91 s
    also new, where the tracks cut zones apart: 5V (21 tracks and vias) Net-(U204-SW) (16 tracks and vias)
    $ kc drc
    DRC: 0 errors, 6 warnings

![All 285 lines laid](images/route-joint.png)

5310 mm and 244 vias on the board, against 5554 and 307. **That is not a better board, only a routed one:** the tracks cut the 5 V area and the switching node of a converter, and nobody checked return paths or the drop. The next round would begin there: `kp drop 5V`, then
`--spare` or `--keep-off` for the areas that carry current. The original keeps to such constraints, and they cost length; this comparison leaves that out.

## The experiment: same nets, four orders

Steps 1 to 6 as a table. The same 151 nets, 285 lines, about the same time, the same via at `XA1.62` in all of them:

| Order | Open in the end |
|---|---:|
| 124 easy nets, then the 27 of the crowded corner | 24 |
| the crowded corner first, then the easy ones | 10, and one filled area cut in two |
| all at once, `--again` over what lay there | 67 (6 before the rule that defends joined lines) |
| all at once, taken up before | 1 |
| the same, with a second pin's way out fixed before | **0** |

One run each, and chance decides about the last few lines. The differences between 0 and 1 mean little, those between 1 and 24 a lot. "Crowded corner first" is what a person is taught, and it is better than the other way round. But any order
throws away what makes the router good.

## Patterns that work

- **Everything that competes goes into one call.** Split by what does *not* compete: power, then pairs, then ground vias, then all slow signals.
- **Read the kind before adding seconds.** `no way`: change the board. `others took the room`: change the set. `no time`: now add seconds.
- **Fix the bottleneck by hand, search the rest.** Two vias turned 1 open into 0. Forty tracks by hand would have been walls.
- **Throw a plan away without regret.** Of thirteen plans in this run, without those of the experiment, five were applied. A plan costs a minute, and nobody sees it.
- **Bring what you learned to the start.** Mending the last line in a full board failed four times; the same knowledge as a constraint for a new search worked at once.
- **Have something else judge.** Rule check, picture, voltage drop. "0 open" says nothing about any of them.

The recorded sessions of whisper-cam show the same from the other side. There the last open line of this board (`/OFF_U`) took sixteen plans in half an hour: `--may-move` with ever other neighbours, a resistor moved and moved back, single vias by hand. What ended it was opening an inner layer (`--cost In2.Cu=3`),
then `--keep-off` over the supply areas that the first way through had cut. Taking up everything and searching again was not tried.

## Limits

- The router does not know what a net is for. It treats a clock and a button alike, unless the agent sets widths, layers, boxes, or lays one before the other.
- It lays tracks at 45° on a grid. Odd angles and pitches get a grid that fits them, but nothing is as smooth as by hand.
- `--match` is weak on a dense board: six SD lines within 3 mm of each other found no way here at all. The lines are 78 to 120 mm long as laid; the difference is some 0.3 ns, and whether that matters is the agent's question, not the router's.
- Two filled areas of one net on different layers misled it: 26 ground pads were reported open though they could be joined. This turned up while making these pages, and is mended.
