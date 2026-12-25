# kp drop: the model, how exact, what it can't see

## The model

- The net's copper on each layer (fills, tracks, pads, via rings; no copper in any drill) is cut into square cells of side h;
  only cells with copper are nodes, so a sparse net of long tracks costs what its copper does, not its bounding box.
- Two neighbouring cells are joined by the copper that crosses their common face: of 7 samples along the face on either side,
  the share where both are copper, × t / ρ. A slot on the face cuts the link however near the cells; a neck counts by its
  width. A cell that holds copper on both sides of a gap narrower than itself (copper, none, copper along a line of its samples,
  the two sides not joined within the cells round it) would join what is apart: it is flagged, and the cells are made finer
  until there is none, or the answer refuses.
- A via or plated hole: its drill wall is one node on each layer it spans (blind and buried vias by their span), joined to the
  cells around it by the conductance of a ring sector, and to the next layer's wall by its barrel, π((r + plating)² - r²) / (ρ dz),
  dz between the copper layers' middles.
- The source is one node at 0 V over all its pads; each load is one node over its pads and draws its current. A pad is a
  soldered lead, one potential: not a point, so the voltage at a pad doesn't grow as cells get finer (a point contact's does,
  by Rs / 2π ln 2 per halving). A second solve splits each load's current evenly over its pads: the worst pad of that is told
  too. A pad smaller than a cell is the cell under its centre.
- A sense pad draws nothing: its voltage is the mean over its copper.
- **Cells and the error.** The finest cell h0 comes from the finest copper: a quarter of the narrowest track, a third of a
  zone's thermal spokes, a sixth of the smallest drill, a third of the smallest pad (coarser if that would not fit 1.5 million
  cells, or three cell sizes would not fit two minutes). Solved on 4 h0, 2 h0, h0 and finer while needed: the error is 3 × the
  larger of the last change and half the one before. Once it is under 3 %, the same cells moved by half a cell across and a
  quarter down (not along a diagonal, which a 45° neck would not notice) are solved too; the value told is the mean of the two,
  and twice their difference is added to the error. Never below 0.5 %: three cell sizes can see a pad's edge alike by chance.
- **Gaps finer than the cells** (a sliver of a fill, a slit): solved twice, the cells that hold one joined as copper and cut
  out. Adding copper only lowers a resistance, taking it away only raises it (Rayleigh), so the truth lies between: told as the
  middle, half the range added to the error. If cutting them leaves a load with no copper to the source, the current must pass
  there: it refuses, names the place and asks for `--cell MM`.
- **Time.** It prints how long each finer step will take; it stops at two minutes, or where the next cells would need
  multigrid (over 1.5 million unknowns, minutes), with what it has and its error: "coarser cells than wanted, the ± holds it",
  or NOT RESOLVED where the ± is over 15 %. `--long` goes on.
- Solved directly (SuperLU) up to 1.5 million unknowns; above (only with `--long`), algebraic multigrid (pyamg, conjugate
  gradients, seeded, residual below 1e-9); if that doesn't settle, the cells before it stand. The same input gives the same
  numbers.
- **A via KiCad gives no drill a fab drills** (under 0.05 mm, or not inside its ring; the file says 0.00001 mm for some blind
  vias): drilled 0.1 mm, a microvia's, named under ASSUMED; `--drill MM` gives the real one.
- Copper: ρ 1.72e-5 Ω mm at 20 °C, +0.393 %/K.

Why cells and not triangles on the true outlines: no mesher among the allowed dependencies, and a mesher on board outlines (thousands of
abutting fills, spokes, drills) fails in ways that are hard to see. Cells fail in two known ways, gaps and necks narrower than a
cell, and both are found (the flag, the half-cell shift) and refined; the error then says what is left.

## How exact (agent-loop/test_physics.py)

| case | error |
|---|---|
| strip 50 x 2 mm, probes 30 mm apart (exact) | 0.0000 % |
| the same, pad to pad (2 mm pads at its ends) | +0.11 % at 0.1 mm cells, +0.05 % at 0.05, each within its own estimate (a pad as a point: +6 to +9 %) |
| L-bend, corner 0.5587 squares (conformal mapping) | +0.024 % |
| disc fed in its centre by a plated hole, drawn off at its rim: Rs / 2π ln(r2/r1) | -0.002 % |
| two discs joined by one via: barrel and spreading | -0.03 % |
| cm5_minima M2_3V3, 2.5 A: a first prototype (rasters from KiCad's plots), and padne (FEM, pads as points) | 28.7 mV; the prototype the same; padne 3-6 % higher, as its point pads read |

An independent review's cases (its own finite differences on 2.5-10 µm grids, or closed forms; part `review-drop-*` of the
tests). Each within its `±`:

| case | expected | before | now |
|---|---|---|---|
| plate with a slot and one 0.6 mm bridge; slot 0.5 / 0.2 / 0.1 / 0.06 mm | 2.662 / 2.368 / 2.265 / 2.222 (× Rs) | slots under ~1.2 cells leaked | within ± |
| neck between two plates, 0.4 / 0.12 / 0.04 mm wide | 4.649 / 13.80 / 39.21 (× Rs) | necks under ~2.5 cells wrong | within ± |
| track 150 mm on a 250 × 150 mm board | Rs l / w | cells coarsened silently past 3 M | exact (no cap: only copper is cells) |
| three loads on a strip | 6.34 / 11.49 / 13.15 mV | | within ± |
| one load of two pads 28 mm apart; split evenly | 1.811; far pad 5.096 mV | the far pad untold | 1.811; far pad within 5 % |
| plated hole with 4 spokes 0.25 / 0.15 mm in two planes | 0.594 / 0.719 (× Rs) | +9.8 % with ±5 | -1 %, within ± |
| 45° track | Rs l / w | +10 % | +0.3 % |
| squares meeting at a corner 13 µm apart | not joined | | not joined |

Its second round (part `review2-drop`, and its own cases on cm5_minima):

| case | expected | before | now |
|---|---|---|---|
| a 30 µm slit, 20 mm along the current, finer than the cells | 11.60 mV | refused | 11.72 ±0.28, bounded |
| cm5 +5V, U701.1 to TP102.1, 1 A (a 15 µm sliver at (88.77, 80.61)) | | refused after 58 s | answered, the sliver bounded |
| cm5 GND, H105.1 to H103.1, 1 A | | refused after 91 s | 1.07 mV ±0.04, NOT RESOLVED at the time limit |
| two discs, one via whose drill KiCad gives as 0.00001 mm | 0.1 mm drill: closed form | refused | +0.01 %, ASSUMED named |
| a 45° neck 0.07 mm | | refused after 216 s | within two minutes, NOT RESOLVED or within ± |
| a 45° neck 0.12 mm (its FD at 5 and 2.5 µm: 13.97, 13.59; to zero cell 13.21) | 13.21 | 13.25 ±0.22 | within ± |

## What it can't see

- A gap shorter than about three cells, narrower than a seventh of one, is not seen as a gap; the refining's error covers what
  it changes. Two fills of one net a few µm apart over a long way are seen (and solved both ways).

- Parts in parallel (a ferrite, a second regulator, current through other nets): only this net carries the current.
- Heat: the copper's temperature is given or 25 °C; the loss it causes is told, not fed back.
- Plating of outer layers beyond the stackup's copper, and the via plating, unless given.
- DC only: no inductance, no decoupling.
- Current density peaks are at corners and pad edges, where current crowds; they grow with finer cells. The 99th percentile
  per layer is the number to judge a width by.
