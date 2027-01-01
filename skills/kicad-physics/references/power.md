# PROJECT.power.toml and `kp power`

One file beside the project says what carries current; `kp power` checks all of it, there and back. The person reads and edits it, so may
you; kp never writes it (`--draft` prints a first one).

## The file

An invented motor board: battery, fuse, shunt, half bridges, brake chopper, two converters, a linear regulator, a plug with a TVS.

```toml
[limits]                # for all paths; a path may have its own
drop = "3 %"            # or "100 mV": the copper of the way there and back together, at the peak
rise = 10               # K, by the continuous current
pulse = 100             # K, by the peak in its time
alone = 1               # A through a via with nothing beside it if it fails
# via = 2               # A for each via, instead of what `rise` gives for its hole

[path.motor]
case   = "drive"        # paths of one case flow together; one without a case flows in every case
way    = ["VBAT", "F1", "VBAT_F", "R1", "VM", "Q1", "PH_A"]     # net, part, net ...; parallel parts "Q1,Q2"
back   = ["PH_B", "Q4", "LS_B", "R12", "GND"]                   # default: the ground net of the source
source = "J1"           # its pads on the first net of the way; some of them: "J1.1,2"
loads  = { J2 = "15 A, 22 A for 2 s" }                          # all the time, and the peak
volts  = 24             # where the name of the last net doesn't say them

[path.brake]
case   = "brake"
way    = ["PH_A", "Q1", "VM"]
back   = ["CHOP", "Q9", "GND", "R12", "LS_B", "Q4", "PH_B"]
source = "J2"
loads  = { J4 = "2 A, 31 A for 200 ms" }
volts  = 24

[path.converters]
way    = ["VBAT", "F1", "VBAT_F"]
source = "J1"
loads  = { U2 = 0.8, U3 = 0.3, "D7@VBAT" = 0.01 }               # @NET: not on the last net of the way
volts  = 24

[path.12V]
way    = ["SW12", "L1", "+12V"]                                 # begins at the chip: an inductor has no ground pad
source = "U2"
[path.12V.loads]        # the same as { U5 = 0.6, J5 = 0.8 }, a line each
U5 = 0.6                # data sheet, table 7, maximum
J5 = 0.8                # measured

[path.3V3]
way    = ["SW5", "L2", "+5V", "U4", "+3V3"]                     # U4 is a linear regulator: a part of the way
source = "U3"
loads  = { U1 = "0.2 A, 0.6 A for 5 ms", J6 = "?" }             # "?": nobody has said yet

[protect]               # TVS diodes and fuses are found by themselves; here their surge, or a diode that was not found
D1 = "40 A 10/1000"     # or "5 A for 1 ms", "?"
F2 = "8 A for 0.15 s"   # a fuse or PTC before a plug: what it lets through in a short until it trips (data sheet: time to trip)

[skip]                  # looks like a supply, looked at, not worth a line
"+2V5_REF" = "reference, 2 mA"       # no question about it any more; a short behind a fuse is judged all the same
```

`returns = { Q4 = "R12" }`: where the current of a load (or of the source) goes on if the part itself has no pad on the way back.

## The three commonest mistakes

1. **A linear regulator, load switch or eFuse as a load.** It passes the current on; almost none goes by its ground pin. It belongs in the way
   (`"+5V", "U4", "+3V3"`), and the load is what it feeds. As a load it makes a false fault at its ground via and hides the true way back. kp asks
   when the pin names look like it. A switching converter does end a path: its input is a load, its output (from its switching pin on) a source.
2. **Cases left out.** All paths without a case flow at once, on the ground too: battery and charger, driving and braking. Peaks of one case count as
   simultaneous. If they can't be, they are two cases.
3. **Filling in a number.** A fuse's or converter's rating is not what flows. Leave `"?"`: kp solves with what is known, says "open", never "holds",
   and asks.

## What is judged

| what | by which current | limit | default, and why |
|---|---|---|---|
| drop, all nets of the way and of the way back added | peak | `drop` | 3 %. Processor makers ask 1.5 % without remote sense (TI, DRA744 data sheet, ground included): give such rails their own. Usual tolerance of a supply is ±5 % in all |
| tracks, necks, areas | continuous | `rise` | 10 K, the rise that design tables use (IPC-2152; TI SLVA959B, motor drivers). With 20 K a 0.3 mm track may carry 1.4 A |
| vias | continuous | `rise`, or `via` | as a track of the barrel's copper: 1.7 A for 0.3 mm at 10 K. Cautious as to heat ([calc.md](calc.md)); TI's table has 0.84 A |
| a via with nothing beside it | the larger | `alone` | 1 A. About one fault that opens the net, not about heat; our judgement, near the rule of thumb of 1 A for a via |
| copper in a peak | peak | `pulse` | 100 K: from 25 °C to 125, under the 130 °C that UL gives most FR4. Give less for a warm board |
| copper before and behind a fuse with a plug after it | what it lets through until it trips | `pulse` | as above: a short at the plug, whatever the load draws |
| ground of a protection diode | | | two vias, if it is in [protect] or on a supply (TI, SN65HVD888 data sheet: "at least two vias" for protection devices). For those of signals one is told, no fault: TI's ESD layout guide (SLVA680) asks for one right at the pad and more round it |

- **Nothing beside it**: without the via its current would find no other way under 50 times the via's own resistance (a 0.3 mm hole: some 55 mΩ,
  or 110 squares of 35 µm copper), or a path over that way would lose more than its `drop`. So two vias at different pads of one part count together, and a second
  via that is joined only by a long thin track doesn't. For protection diodes 10 times. Whether the copper of that other way would get too hot is not looked at.
- **At one place**: vias within 3 mm of each other that each carry a tenth of the largest or more; "4 more" is counted for them together.
- **A peak**: no heat leaves the copper (Onderdonk: ρ J² t against 3.45 J/(cm³ K), ρ growing with the heat), unless a neck's ends or the steady state give less. For
  different peaks on one net the longest time counts. Vias are left out: their ends cool them (31 A for good through one 0.3 mm via: some 20 K). A
  surge a/b counts as a square pulse of 0.72 b.
- **Who is to blame** on a shared net: the paths with a tenth or more of the current at that place, with their part. A path fails with any of them.
- **Parts of the way** count as nothing: their own drop (R of a shunt, a MOSFET) is not in the sum. Parallel ones share the current evenly.
  Drops before a linear regulator are counted too, though they only take its headroom: give that path a `drop` of its own.
- Ground that the currents of others lift counts as no drop, not as a gain.
- A part's holes of 0.5 mm and less under a pad that also has flat copper are vias; larger ones have a lead in them, which carries the current.

**Broken**: every net and pad of the file must still be what it says: "VM is gone; R1 and Q1 are on VMOT now". Such a path is not solved, and
its current is missing on the ground the others share. A MOSFET that is on a net by its gate only is refused.

**Looks like a supply**: a filled zone, a class at least twice as wide as the default one, two supply pins, or its name. Power symbols are not on
the board, so a net with none of these is not found. A draft from the schematic, as long as the board lacks parts, knows zones and classes only of the board that there is.

**In no path**: a net that a supply of the file reaches through a fuse, bead, coil, net tie, resistor of 0.1 Ω or less, MOSFET, diode, regulator or load switch. Each that
leads to a plug is a question with its thinnest copper on the way there: a cable can be shorted. Those that lead to chips only are one question together. Left out: what leads to
neither, and what is behind a load of the file without a plug (its amps are known). Not seen: diodes whose pins are not called A and K, switches, jumpers, a second plug on a net of the file.

**Fuses** (F, FU, PF, PTC): with `[protect]` too thin copper is a fault. Without, kp takes typical data, and too thin copper is a question that says so; copper that stands even that is named as
such. Typical is the slow end of the makers' "maximum time to trip" at 8 A (Littelfuse 0805L, 1206L, 1812L; Bourns MF-NSMF): 0.15 s up to 0.5 A of hold current, 0.2 s to
0.75 A, 0.5 s to 1.25 A, 1.5 s to 1.5 A, 2 s to 2 A, 5 s to 3 A. Of a fuse that melts: 2.5 times its amps for 5 s, the limit in Littelfuse's 437 series. More amps trip it sooner and heat the copper about as much; a
source that gives fewer, 2 A say, may heat it for many seconds: then put its amps and that time in `[protect]`. From a second on heat leaves the copper: IPC-2152's width for a
steady current is then enough, and the answer says "over +100 K", where the chart ends. Looked at: the net before the fuse and those behind it up to the plug; not the nets further up,
the way back, nor vias.

**Protection diodes**: parts whose value, description or footprint says TVS or ESD, with a connector on their line. The current is sent from the connector to the diode
and from its ground back to the connector's. Inductance, which decides for ESD, is not computed: place and number of vias only.

## Time and exactness

As [drop.md](drop.md), with these differences. A net is solved once for all paths and cases, nets side by side. It stops as soon as the error of
each drop is under a twentieth of what the path may lose, at half a million cells if that will do; else it goes on for a minute (`--long`: more).
Ground takes the longest and sets the time. On 4 CPUs of a laptop:

| board | paths | ground | all |
|---|---|---|---|
| 172 x 82 mm, 4 layers, 29 nets, 3 cases | 14 | 23 s | 33 s |
| KiCad's demo jetson-agx-thor-baseboard, 10 layers, 1266 ground pads, 107 nets, 39 diodes | 23 | 124 s, 3.7 GB | 126 s |

How good a coarse ground is (the first board, against 0.2 mm cells): with 0.4 mm all drops within 0.1 mV, the 40 largest via currents 4 % off at the median, one small
one 57 %; with 0.8 mm 0.4 mV and 9 %. So believe a verdict on ground that is clear, and look at a close one with `kp drop`.

## For programs

`kc route` and `kr` (kicad-review) go by the file too: what a supply carries is said here and nowhere else.
`powerfile.py` needs the standard library only: `read(path)`, `bind(power, pads)`, and `needs(bound, pads)`: for each net and each part on it the
amps, a first width and a number of vias. `power.json` has all of an answer.
