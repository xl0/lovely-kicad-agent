# kp impedance: what it checks, how exact, what it can't see

## The checks

| finding | how | limit named |
|---|---|---|
| impedance off target | 2D field solver on the cross-section of each cut, every 0.5 mm | `--tol`, default ±10 % (assumed) |
| a whole layer off target | the most common section of a net on a layer; the mend is the width that gives the target there (gap of a pair kept), and Z at the width the rules ask on that layer | as above |
| pair runs apart | cuts where the partner is not beside | ≥ 1 mm |
| no plane, or another plane | the nearest fill above and below the track at each cut, against the usual one of that layer | any |
| layer change without a return path | planes before and after a via of the net; if they differ: distance to the nearest via of the plane net (both plane layers), or to the nearest capacitor between two plane nets | 1 mm (a rule of thumb: assumed) |
| width or gap not as the rules ask | the usual width and gap on a layer against what KiCad's rules ask of new tracks there (GetRoutingRules: net class, custom rules per layer) | 2 µm, 5 µm |
| crosstalk | the nearest track of another net on the same layer, within 5 × the height over the plane, and the nearest one on another layer with no plane between (running along, not crossing), are conductors of the section: backward (near-end) and forward (far-end) coefficients from the capacitance and inductance matrices; near-end over the coupled length at the rise time | near-end 5 % (assumed) |
| far-end crosstalk | Kf × length / rise, while the two modes drift apart by less than the rise (2 Kf length < rise); beyond, "beyond what the estimate can tell" and no number | told, no limit |
| no plane under the track | how far a checked track runs with no fill of any net on the layer its plane is on: the layer above or below that more than half of the net's samples on that track layer have, else the one most have (the seams KiCad cuts fills along are no gap; the antipads of its own vias aside; a plane that changes its net shows as the split between the two). The fill's end, a gap between foreign fills: "Gaps in the plane a track runs along", the longest first, each with that layer and what the other layers have there, all nets in one line. A clearance hole of another net's via or pad (under 1 mm), weighed as a mismatch of 3 tolerances over its length at the rise time: below 1 one summary line ("no fault"), else in the gaps' line | gaps: any; holes: as off target |
| split plane, slot | a gap with fills of two nets on its sides (of the plane's layer, straight on within 2 mm; a foreign fill left again within 2 mm is none), or of the same net on both: a slot in its plane. Told by border, not by line: crossings of the same nets on a layer within 8 mm of each other are one finding, with the lines and the one farthest from a way across (`--all`: each). The way across: the nearest two-pad part between the two nets; over a slot, a track of the net over a gap in its fill, or a via on each side down to its plane on another layer | split: no capacitor within 5 mm: as a fault; slot: as a gap |

**Supplies are no aggressors**: a net with a zone, with a pad whose symbol pin is a power input or output, or named as supplies
are (`GND`, `AGND`, `VSS`, `VDD`, `VCC`, `VBUS`, `VBAT`, `VIN`, `VSYS`, or beginning with `+` or `-`). Like all other copper they
are AC ground in the sections.

**In proportion to the rise time.** A stretch whose delay there and back is shorter than the rise time reflects only that share
of its mismatch. For each net off target the answer says whether it matters: the reflection of each piece, |Γ| =
|Z − Z0| / (Z + Z0), over that of the tolerance's limit on the same side, times its length, added up and divided by the length
that a rise sees whole (rise / 2 × delay per mm; never more than the worst piece). Above 1 it matters, and is first. Against
a line simulation (an independent review) this is within about 10 % on the low side. The same share weighs short stretches without a plane, and near-end crosstalk over a
short coupled run. The rise time is `--rise` if the person gave it, else assumed from the net's or class's name and said so:

| names | rise |
|---|---|
| PCIE, USB…SS/TX/RX | 50 ps |
| SFP, SGMII, XAUI, MGT, GTX… | 30 ps |
| HDMI, TMDS, DVI; DDR | 100 ps |
| DPHY, DSI, CSI, MIPI | 150 ps |
| RGMII, RXD0…, TXD0…, RX_CTL, TX_CTL, RXC, TXC, GTX_CLK | 500 ps |
| USB, D+/D-, DP/DN (USB 2.0 high speed) | 500 ps |
| ETH, MDI, TRD (1000BASE-T line side) | 1 ns |
| PDM, MIC | 3 ns |

Otherwise "rise time unknown": everything is judged as if long. Ask the person.

**A mend is only told when it is checked**: the width (gap kept) is searched in the net's own most common section on that
layer, between the track's width and the widest that fits (0.1 mm from the copper beside, at most 3 mm) or 0.075 mm, then solved
again on three grids. Then that width is solved at the net's other sections there, the longest first, until 90 % of its length
(at most 40): the answer says what the net gets ("49.9 to 51.2 Ω along 15.5 of 16 mm checked") and how to lay it with
`kc route`. If less than 80 % lands on target and the rest has no whole plane beneath (or a farther one), it proposes no width:
the plane is the mend. Each width the net has on the layer is told with its length. Else the answer says that width alone
can't, and why (at the widest that fits it is still so much; no plane spans under it; the plane so far below; the gap).

Targets, in this order: `--target` (given), a tuning profile of the net's class (target impedance and type), a number with
`ohm` or `r` in the class name, or for pairs a usual value alone (80 to 120: `USB_90`) (assumed: to confirm). A net in several
classes has them all, as `ETH_100+FAST`; `--target` may name any one. A pair is two routed nets named as KiCad names pairs (`_P`/`_N`, `P`/`N`,
`+`/`-`) and is walked along its positive net. Of unequal widths it is checked all the same: the differential impedance is
that seen by a differential current (Z11 + Z22 − 2 Z12 of the modal impedance matrix), equal to 2 × Zodd when the widths
are equal.
A pair named like a clock (`CLK`, `CK_`) that is held to less than 95 Ω with other pairs gets a hint: it has their class's figure, and a
PCIe reference clock, for one, is often wanted at 100 Ω. What the chip's guide says holds.

## How exact

The solver (`scripts/kicad_physics/field2d.py`): Laplace's equation by finite volumes on a graded grid, charges from the flux
out of each conductor, every value on two grids (cell d and d/2) or three (d/4) and extrapolated.

**The window.** A section is a box with grounded walls and lid: copper that the cut finds further out is not in it, and the
walls pull the impedance down if they are near. Its half width is at least 2 mm and 10 × the distance to the plane + 2 × the
span of the conductors (cut again until the window holds the whole track); the air above and below, likewise; 25 mm where no
plane spans the cut (a strip of plane, the board's edge): there the field reaches far. The laminate and mask end at the board's
outline (Edge.Cuts). The most common section of each net and layer is solved again in a window twice as wide and high; twice
the difference is added to the `±` of every cut of that net and layer (what the walls take falls as 1 / their distance).

**Along the track.** A cut whose neighbour 0.5 mm along the same piece differs from it lies where the copper changes (a bend,
a pad, a plane's edge, a pour coming near): the 2D section is off there by up to that change, and half of it is added to the
`±` of both.

The reported `±` is the difference of the grids, plus the windows', plus the change along the track. Tests in `agent-loop/test_physics.py`:

| case | result |
|---|---|
| zero-thickness stripline, single and coupled, against the exact conformal mapping (Cohn) | +0.01 … +0.20 %, always within its own estimate |
| backward crosstalk against the same exact formulas | −0.25 %; forward 0.002 ps/mm where it is 0 exactly |
| microstrip 0.18 mm on 0.0994 mm, 35 µm copper, against Hammerstad–Jensen 1980 | −0.36 % |
| the board check on synthetic boards (dump format) against the same section built by hand | 0.00 % (plane; plane and pour) |
| mends for 85 and 115 Ω (from 101), checked by hand; 20 and 200 Ω, which no width reaches | 85.2, 117.1 Ω; both said unreachable, with why |
| a supply beside a clock; 100 Ω where 80 is wanted at 30 ps and 1 ns | not an aggressor; matters, no fault |
| a slot under a pair, return vias at 0.5 / 2 mm / none, width against rules, crosstalk on the board, pads on a cut's edge | found as built |

An independent review's cases (its own open-region FEM; expected values in the tests, part `review-z`):

| case | expected | kp |
|---|---|---|
| microstrip 1.5 mm on a 1.6 mm two-layer board | 71.29 | 71.26 ±0.37 (a 3 mm window read 54.5) |
| the same, 2.9 mm | 50.50 | 50.49 ±0.29 |
| its mend to 50 Ω from 1.5 mm | 2.944 mm | 2.942 mm |
| a 0.08 / 0.14 mm slot in the plane under a 0.1 mm track | 66.39 / 69.80 | within ± |
| pairs of widths 0.1 / 0.2 and 0.08 / 0.25 mm | 96.91 / 97.71 | within ± |
| far-end crosstalk, 100 mm at 150 ps; 300 mm at 50 ps | 23 %; 50 % (saturated) | 22.5 %; "beyond what the estimate can tell" |

Its second round (part `review2-z`; its FEM with the board in free space):

| case | expected | before | now |
|---|---|---|---|
| a plane strip 0.5 / 1 mm wide under a 0.35 mm track | 56.77 / 52.38 | 54.79 ±1.22 / 51.67 | 56.76 ±1.71 / 52.38 ±0.80 |
| microstrip 8 / 20 mm wide on 1.6 mm | 25.47 / 12.01 | 25.31 ±0.14 / 11.85 ±0.14 | 25.37 ±0.23 / 11.97 ±0.09 |
| the board's edge 0.2 / 0.5 mm beside a 2.9 mm track | 54.87 / 53.51 | 50.48 ±0.26 | 54.51 ±0.79 / 53.21 ±0.70 |
| a pair 1 / 2 mm apart: Zdiff | 106.83 / 107.41 | none (53.7 single) | 107 ±3.2 both |
| the last 3 mm off at 100 ps, 30 mm at 1 ns (line simulation: matters) | 1.23 / 1.18 | 0.94 / 0.94: no fault | 1.03 / 1.03: matters |
| a mend where the plane under 6 of 16 mm is missing | no width | 0.524 told | "mend that first, not the width" |

On a real board the two-grid values are within about 2 % of the three-grid ones; the section that is most common for a net and
layer, and every one whose error could put it across the tolerance, get the third grid.
KiCad's own transmission-line formulas (the calculator, tuning profiles) are not used: on thin prepregs with outer copper they
read 3 % (microstrip) to 14 % (edge-coupled pairs) high, as this solver, Hammerstad–Jensen and openEMS agree.

## What it can't see

- Bends, pads, vias and breakouts are 3D: cuts there are left out or short; a spot under a few mm long is weighed by its length.
- The drawing, not the fab's copper: etch shape, plating on outer layers, pressed prepreg thickness, resin content and εr at your
  frequency are not in the file. Together ±5–10 %, about what fabs promise. Ask for the fab's stackup.
- All other copper is AC ground; neighbours quiet. For crosstalk only the nearest neighbour on the same layer and the nearest
  on another layer count, each by itself.
- Mask over the copper is taken as conformal with the stackup's thickness; a mask without εr in the stackup gets 3.5 (named).
  Real mask fills the gap of an edge-coupled pair: about 3.7 % lower differential impedance on a 0.1 / 0.1 mm pair under
  20 µm mask (εr 3.8). Narrow gaps lose most; the fab's stackup tool knows their mask.
- A slot in the plane narrower than the grid near it (about 0.01 mm) is closed.
- Return paths: a via is looked for where the net changes layer, a capacitor where the plane under it changes net (a split).
  Which two-pad part is a capacitor is not asked, and the way the current goes round a split is not worked out.
- Far-end crosstalk into a tight pair (gap under 0.15 mm) runs up to 20 % below a full simulation; the answer gives the higher
  figure beside it. A pair 0.75 mm apart or more is told as two lines: 2 × Z, ±2 % for what they still couple.

## What the numbers can't tell (a second look is due)

- **A plane strip, the board's edge, a pour that ends near the track**: the section is right, but it depends on what lies
  beyond the window (a chassis, a cable, the next board) that the file doesn't know. The board is taken as in free space. Where
  the answer's `±` is large there, say so, and for a line that must be right, have a 3D field solver or the fab check it.
- **Bends, pads, vias, breakouts, plane edges crossed**: 3D. Cuts there are left out or carry the change along the track in
  their `±`; the impedance of the transition itself is not told. A gap in the plane under the track is always worth a look.
- **Tight pairs under mask, broadside neighbours, a stackup that is KiCad's default**: the model's limits, named in the answer.
- **Many distinct sections**: a mend is checked at the 40 longest; the rest is in "of N mm".

## Speed

cm5_minima (KiCad demo, 18 pairs): 2828 cuts, 1693 sections, 17 s on 24 CPUs, 45 s on 8. vme-wren (68 MB, 64 nets): 5332 cuts,
94 s on 24 CPUs, of which the cuts (one process, Python) are 52 s. Before solving it prints how long the rest will take; above two
minutes it stops and says so, unless `--long`. Sections that differ by less than the solver can tell are solved once.
