# kp calc: sources, where they disagree, where the formulas end

The IPC standards are sold, not free: their text was not read. Tables and formulas here are those that independent makers print
alike. All lengths in mm; the formulas' own units are mils (0.0254 mm) and square mils.

## Current: IPC-2152 (2009), IPC-2221

IPC-2152 is charts, no formula. Measured on 0.07 in (1.8 mm) polyimide boards without planes, hanging in still air. Two fits, both
told; the wider width is the answer:

- **the universal chart**, for all copper weights, the cautious one: A = (117.555 ΔT^-0.913 + 1.15) I^(0.84 ΔT^-0.108 + 1.159),
  sq mil, for 2-100 K, currents to 30 A (smps.us/pcb-calculator.html, whose example gives 513.1 sq mil at 10 A and 20 K; the chart: 500);
- **the charts of outer tracks**: ΔT = 215.3 I² W^-1.15 Th^-1 (D. Brooks, J. Adam: pcdandf.com/pcdesign/index.php/magazine/10122-thermal; the same in KiCad's
  calculator). Their simulations: 2 oz, 5 mm, 12 A: 24.9 K (the fit 25.9); 1 oz, 0.127 mm, 1 A: 25 K, 2 A: 100 K (the same).

Inner tracks run no hotter than outer ones (IPC-2152, both authors): one width for both. KiCad has a separate fit for inner tracks;
found in no second source, so left out.

IPC-2221's formula, I = k ΔT^0.44 A^0.725 with k 0.048 outer, 0.024 inner (smps.us, Circuit Digest, Digi-Key, KiCad until 2026),
is told for comparison. Its inner value is the outer one halved, by guess. 5 A, 10 K, 1 oz, in sq mil:

| | outer | inner |
|---|---|---|
| IPC-2221 | 150 | 390 |
| IPC-2152, the two fits | 246-287 | the same |
| IPC-2152, its 1 oz chart, as M. Jouppi (chair of its task group) reads it | | 225; 86 with a plane |

(resources.altium.com, "IPC-2221 vs. 2152".) So IPC-2221 makes wide outer tracks too narrow, inner ones too wide.

What moves the rise more than the choice of fit (Brooks and Adam, simulated, same articles and signalintegrityjournal.com 1406):

- a plane on the board's far side: 95 K becomes 48; 10 mil below the track: 34;
- length: a 6 in track +49 K; 2 in +41; 1 in +29 (its pads cool it);
- a cold track 0.2 mm beside: 10 % less; a hot one adds;
- FR4 instead of polyimide: they have 123 K for 95, smps.us says 2 %. Not settled: keep a margin on a board without planes.

Ends: refused outside 2-100 K and above 30 A; "EXTRAPOLATED" for widths over 10 mm or under 0.125 mm, copper outside 0.5-3 oz.

## Vias

- **Resistance**: ρ l / (π (hole + plating) plating), copper 1.72e-8 Ωm at 20 °C, as `kp drop`. The drill is the finished hole.
  If it is the tool's size, there is about 15 % less copper in a 0.3 mm hole.
- **Current**: a long track with the barrel's copper, the usual rule (Sierra Circuits: same cross-section as the track). It is
  cautious. Brooks and Adam measured one 0.26 mm via with 30 µm plating (signalintegrityjournal.com 1459): between 5 mm tracks at
  8.55 A it was at 44.5 °C, the track at 40.5; between 0.69 mm tracks at 6.65 A 109 and 114 °C. The tracks set the temperature.
  Several vias still share the current unevenly, and one alone is one fault from an open net.
- **Inductance**: two round wires, one bringing the current back: μ0/π · h · acosh(s / d), h between the planes that carry the
  return, s between the centres, d the barrel's outside. H. Johnson's measurements (sigcon.com, newsletter 6-08): 0.25 mm via, planes 1 mm
  apart, s 0.43 to 3.05 mm: 0.46 to 1.41 nH; this formula 0.8 to 8.5 % less, the farther the less (his planes were small). The usual
  5.08 h (ln(4h/d) + 1) knows no return path: it stands for a coaxial return about 5.4 h away (Johnson, newsletter 6-04).
  More return vias: less.
- **Capacitance**: 1.41 εr T D1 / (D2 - D1) (Johnson and Graham). Against field simulations (B. LaMeres, thesis, University of Colorado
  2000, figure 8: 44 mil via through one plane, εr 4.3) it reads 0.9 times the simulated value where the pad is 0.43 of the hole
  in the plane, 1.6-1.9 times at 0.56-0.65, 3.5-6 times at 0.71-0.87. Hence the range told, 0.15 to 1.15 of the formula; it is an
  order of magnitude. For a multi-gigabit via: a 3D field solver.

## Spacing: IPC-2221, table 6-1

By revision B (2012, the same as A) and C (December 2023), DC or AC peak. B: help.altair.com (Pollex, "IPC Material") and
resources.altium.com ("IPC-2221 PCB clearance calculator") print the same table, as KiCad had until 2026 (Altair's last row is moved one
column to the left). C: Altium and KiCad's calculator print the same. Where C differs: B2 and B3 0.64 for 0.6; B4 (permanent
coating) about double, 0.3 for 0.13 at 31-100 V; conformal coating is B5 and 0.075 up to 30 V; a new column for uncoated leads
above 3050 m; and A6 and A7 have changed places. Name the revision with the column.

Between two rows (15.5 V) the higher one is taken. The table is for function: no fault current, no person. Mains and
what a person must be kept safe from go by IEC 62368-1 or 60664-1; KiCad's calculator has 60664's tables (a page beside the
2221 one). Not done here: they ask for pollution degree, material group, overvoltage category and kind of insulation.

## Impedance and delay

`field2d`, the solver of `kp impedance`, on a stackup with whole planes and nothing beside the track; three grids, for a pair at least
four cells in the gap, a window twice as wide. The width is searched from 0.075 to 5 mm. Checked: 50 Ω on 1.6 mm, εr 4.5: 2.96 mm (an
open-region FEM: 2.944); stripline pair against Cohn's exact formula: width -0.8 %; delays against √εr / c and Hammerstad-Jensen: 0.1 %.
`±` is the solver alone; the range beside it is the laminate 10 % and its εr 5 % off, both the bad way.

From which length impedance matters: a line reflects its whole mismatch once its delay there and back is the rise time (one way: half
of it), below that in proportion: the rule of `kp impedance`. "A sixth of the rise" is the cautious rule of thumb; others use
a third (Siemens, "Fundamentals of SI, part 2", names both).

## `kp drop --dt K`

Takes the current that `kp drop` finds, and looks across it: at the densest spot of every 0.2 mm square a cut at right angles to
the current, to the copper's edges on that layer; its width (exact, from the board) and current against the width IPC-2152 wants.

- **Short necks**: the charts are for long tracks. Copper that loses heat only through its ends gets √(T0² + U²/4L) - T0 hotter than
  they are, U the drop along it, L = 2.45e-8 V²/K², whatever its shape (Kohlrausch; E. Falcon and B. Castaing,
  arxiv.org/abs/cond-mat/0407773, eq. 3: 0.4 V gives 1320 K). 35 mV is 20 K. U is taken with the copper as warm as it gets. The ends are
  warm themselves: the copper within 2 mm of them (through vias too), its rise by the chart from its own width and current, the hotter
  end. Both parts are told; a fault if their sum is over K and the neck's own part more than a tenth of K. Else it is a "short neck,
  no fault of its own": thermal spokes, pad entries.
- **The width a neck needs** follows from the same: less than the chart's, often much. Copper that varies in width gets the chart's only.
- Each layer's conductor is judged alone, without planes: cautious if planes are near; not if tracks of the net run hot above each other.
- Copper farther than 25 mm across is not counted; copper that merely lies beside the current's way is (it does cool).
- Heat of parts is not in it.

Checked on a strip 1 × 30 mm between plates, straight and turned: width to 0.2 %, length to 0.7 %, current to 3 %, its own heat
to 4 % of the bar's equation solved by hand; a neck of 0.3 × 6 mm behind a 2.2 mm track at 3 A: 9.4 + 16.9 K (by the chart 9.5, by hand 16.9).
