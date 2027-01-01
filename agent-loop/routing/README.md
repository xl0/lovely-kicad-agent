# Routing by an agent: a lab

What works best was found by trying: an own router outside KiCad (`router/router.cpp`) that lays all lines at once and lets them
compete for room, told by the agent which layers cost what, and set to work again on what the checks show. `kc route` of the skill is
built on it; here it is measured, on whole boards and with rules made for that. Nothing here opens a window.

    export ROUTING_LAB=$LAB KICAD_AGENT_PREFIX=.../dist/NAME     # its bin/kicad-router; BATCH=... takes another one
    P=skills/kicad/.venv/bin/python
    g++ -O2 -fopenmp -std=c++20 -o $LAB/router router/router.cpp # no libraries, 13 s; -O3 and -march=native gain nothing

    $P test_route.py [--source KICAD_TREE] [--part steering]  # `kc route`, what it promises; one part takes a minute
    $P test_fanout.py [--source KICAD_TREE]                # `kc fanout` at a 100-pin connector of 0.4 mm pitch: two minutes
    test_apply.py [CASE ...]                               # `kc route --apply` beside a person, in a bed of its own: 7 minutes. all.sh's suite `route`
                                                           # has both, a part for each case (`CASES`).
                                                           # A case is a function's name: person_is_busy, pairs_and_meanders ...
    test_apply.py --large PROJECT.kicad_pro                # how long KiCad stands still; minutes
    $P test_widen.py [--part lines]                        # `kc widen`, `kc exits` (--part exits), `kc teardrops` (--part teardrops, pads_stay), on small boards made for it: four minutes. Undo: `test_apply.py gets_wider teardrops`
    $P bench_widen.py --exits [BOARD ...]                  # what `kc exits` finds and mends on them, KiCad's rule check before and after; --teardrops: the same for `kc teardrops`
    $P bench_widen.py [--routed] [BOARD ...] [-- --apart 0.1]   # what `kc widen` gains with and without sliding, on the demos as they are or laid anew by `kc route`:
                                                           # mm, resistance, how much lies near others, time, KiCad's rule check before and after
    $P torn_router.py NET -- ARGUMENTS OF kc               # `kc` with a router that does not know of NET at first and brings it back open: what then?
    $P route_times.py -p PROJECT route ...                 # `kc route`, and where its time went: searches, rule checks, fills, the rest. $KICAD_AGENT_PREFIX has to be the
                                                           # KiCad that has the project open: else `kc` starts itself anew with that one, and nothing is told
    film.py router SNAPSHOT OUT.png --at 1 5 tidy --window X0,Y0,X1,Y1   # the rounds of a search as pictures, or the placer's states: why does it not come to its end?
    $P test_router.py [ROUTER]                             # the router alone, no KiCad, seconds: a pad outside the outline, does it keep its time.
                                                           # After every change to router.cpp
    $P bench.py [--seconds 40] ROUTER ROUTER -- SNAPSHOT ...   # two of them on the same text: `kc route` leaves `snapshot0` with each plan
    $P test_legal.py [--source KICAD_TREE] [BOARD ...]     # KiCad judges what the router lays, demos and seeds: a minute. After every
                                                           # change to the router or boardio.py: they are content with their own mistakes
    $P test_rules.py [--demo NAME] [FILE.kicad_dru ...]    # custom rules of all kinds, on a demo: does `kc route` lay it, does the DRC agree?
                                                           # Ten seconds a file. After every change to `Rules` or to GetRoutingRules
    $P test_room.py [--boards BOARD ...] [--rules F.kicad_dru ...] [--show]   # what e.track, e.via and e.via(near=) say against KiCad's DRC, at
                                                           # random places of the demos: after every change to room.py or `Rules`. 20 s a board, vme-wren minutes
                                                           # --upset 15: also new keep-outs, outlines and moved parts against what was there
                                                           # --places 40: parts put where `pcb.room_for` finds a place, and a little nearer
    $P test_clean.py [--boards BOARD ...] [--edits 40] [--rules F.kicad_dru ...]   # random `pcb.edit(clean=True)`, then the whole DRC: errors in what was kept,
                                                           # false alarms in what was refused; 1 to 5 minutes a board. After every change to what `!` tells
    $P test_pairs.py [--source KICAD_TREE] [PROJECT ...]   # differential pairs and the rest from nothing, what the way back gains
    $P lab.py strip BOARD.kicad_pro OUT                    # OUT/original, and OUT/bare without tracks
    $P lab.py batch OUT/bare OUT/B --costs In1:4,In2:3 seconds=60 tidy=15 threads=6
    $P lab.py judge OUT/B --original OUT/original --picture
    $P lab.py distance OUT/B OUT/C CLASS1 CLASS2 0.3 20 tidy=20  # what of CLASS2 runs under 0.3 mm beside CLASS1 for over 20 mm: again
    $P walled.py OUT_DIR [--parts 48] [--gap 1.0]           # another: small parts whose supply tracks can close in their ground pads
    $P stages.py [--skill OTHER/scripts/kc] BOARD [STAGE ...]   # `kc route` in steps on a bare board, by default the signals, then the nets with
                                                           # zones: what is open after each, vias, length; --skill: with another kc, to compare
    $P synth.py OUT_DIR [--shuffle]                        # a board that no demo is like: many easy nets into a dense BGA
    $P areas.py OUT/bare                                   # rule areas on interf_u, to route and judge with
    $P test_job.py OUT/B OUT/J 'NET*,NET'                  # a person edits during a job; exit code 0 if all is well

- `router/router.cpp`: text in, text out; the format is in its first lines, its first line a version. Options are `key=value`, the
  defaults stand in `P`. A round lays every net in conflict again, dearer each time where others are; then what still clashes is laid
  last (`legal`), each net once more (`polish`), and one net through others that give way, if all together gain by it
  (`tidy=SECONDS`). `seconds` ends the rounds. It uses half of the CPUs it is allowed, unless `threads` says otherwise.
- `skills/kicad/scripts/kicad_agent/boardio.py`: a board as that text (`snapshot`), the result on the board as one commit (`lay`).
- `skills/kicad/scripts/kicad_agent/apply.py`: a plan onto the open board. What the tests found, and the rule check does not see: a loose
  track of the person's takes the net of a planned one that crosses it, so nets are compared before and after. KiCad stands still for the
  filling of the zones more than for the tracks (`video`, 8 700 tracks and vias: 0.3 to 2 s without it; with it 2.3 to 5.6 s. `vme-wren`: 5 to
  8 s for 100, 13 to 19 s for more). So a plan is one step: in several, the zones would be filled as often. What is told before is made of the
  shortest filling on the copy: the first one there takes longest. KiCad's revision says nothing of custom rules that were changed on disk while
  there are unsaved edits: KiCad asks the person then, and goes by the old ones. So the plan keeps the rules it was made with.
- The router joins again what new tracks cut off from a zone, whether that net was asked for or not. On its coarser grid it takes more for cut
  off than KiCad's filling: on `vme-wren` 866 tracks and vias in 35 nets beside the six asked for, none of them needed. So `route.py` takes
  them away again where the net holds without, and names the others (`also new`). `lab.py` and `job.py` don't.
- `job.py`: some nets of an open board. Kinds of net: to lay, `movable` (stay unless the room is needed), all others fixed. Before
  anything goes on the board it is read again; what no longer fits is laid again. Locked and grouped tracks are never taken up.
- `skills/kicad/scripts/kicad_agent/pairs.py`: differential pairs (KiCad lays them) and the rest, with a way back. Pairs' copper is `soft`
  for the router: crossed only where nothing else helps, and the result names it (`crossed`). StickHub from nothing, 8 pairs and 128
  lines, 6 seeds, one try of the router a round: 4 to 10 open with the pairs first and fixed, 0 to 4 after the rounds. cm5_minima:
  16 of the 18 pairs that `kc route` had to lay, 4 lines open, 4 minutes. It took 13 while pairs were tried at length between the zones first:
  now 2 s, and who finds no way there goes on without heed to them. On a finished StickHub only 3 of 8 pairs, taken up alone, find a way again.
  What made it work: pairs in order of name; the nets that needed the room stay, then the pair, then the rest; no heed to the zones
  when a pair is laid again (`ignore_zones`: by itself RouteDiffPair refuses to cut one, but here the router joins the pieces).
- Nets of one length (`--match`): the group is laid first, 1 mm apart, and drawn out at once. Laid with all the others, one net with a
  detour set the length for all (interf_u, `/MD*`: 105 mm instead of 49), and 3 to 6 of 8 matched. Laid first: 6 of 8 and `/D?` 8 of 8. The
  two left run between two rows of pads. Moving the neighbours away for the meanders gained nothing.
- Runs side by side slow each other: the search is bound by memory. Compare several seeds, one run says little.

## Rules

KiCad resolves them itself (`GetRoutingRules`): sizes and distances by groups of nets that no rule tells apart, spokes, and rule areas,
each with what holds inside, for what touches it, or on some layers only. On a border the strictest of all holds. What KiCad could not
resolve so (`unresolved`) is taken to hold everywhere if it is a distance. No rule ends a plan: those the router can't go by (lengths,
creepage, assertions, sizes that hold somewhere only, copper of one net) are left to the rule check, and `kc route` names them. Layers
where a rule allows a net no tracks, or no vias at all, are a keep-out for its class. The DRC of the filled board has the last word.

The rule sets that people publish for board makers are what most boards have. They are not in here, some have no licence; as data
for `test_rules.py`, on github.com: labtroll/KiCad-DesignRules, Cimos/kicad-druid, EddyBeaupre/KiCad-JLCPCB-Design-Rules,
MartinKist/kicad-dru-jlcpcb, tinfever/KiCAD-Custom-DRC-Rules-for-JLCPCB-with-Unit-Tests. Nearly all say `A.Net != B.Net`; some ask for more
room than the demos have, and leave lines open for that: StickHub as it is breaks these same rules a hundred times.

## Tried and dropped

- Freerouting (`lab.py freerouting --jar`): slower, more open lines, and the export lacks the board's minimums. 2.1.0, GPL-3.0, from
  github.com/freerouting/freerouting/releases/download/v2.1.0/freerouting-2.1.0.jar, SHA-256
  `2c07d58f75dac03782664081e7a58b41c25400d871a9fcf166a2ea6fe60d5def` (computed here, none is published). Later ones need Java 25.
  Analytics and telemetry are switched off by argument, but its settings file doesn't show it, and the look for updates has no
  switch: so it runs without a network (`unshare -rn`). It heeds `--router.job_timeout`, not `-mp`.
- A plan on coarse tiles first, then the tracks in it: no better where room is short, worse elsewhere.
- Corridors for each line from an agent (`guide`): 14 open instead of 5. Costs for layers and a distance for a pair are what helps.
- A distance between two classes from the start: costs the last lines. Lay freely, look what is too close, lay these again.
- Negotiating again over a finished board to fit two nets in: 2800 pieces moved. Hence `movable` with `gentle`.

- A dear via from the start: the rounds don't settle (interf_u with `via=8`: 1 open, 64 s instead of 13). So a via and a bend cost
  four times as much (`neat`, `calm`) only once all is legal. coldfire: 298 vias and 1412 bends became 256 and 1302, for 4 % more
  length and 15 s; multichannel 28 vias became 18; interf_u stays at 65, nearly all of them needed.
- Seeds: of six on StickHub four lay all, with 45 to 55 vias. `kc route` takes four side by side on small boards.
- Grid 0.05 mm instead of 0.1 on StickHub: 43 vias instead of 53.

## Too much for it

vme-wren, 5024 connections on 12 layers: 921 open after 45 minutes with 24 threads, 21 of them for the first round.

## Missing

A way for a net of a group that keeps off pads, for its meanders. Laying arcs, blind vias,
a rule with `fromTo`, lengths and uncoupled lengths. Teardrops are not looked at.
