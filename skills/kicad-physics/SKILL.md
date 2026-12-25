---
name: kicad-physics
description: >-
  Check the copper of a KiCad board by its physics: do the tracks have the impedance they should (pairs and single-ended
  lines), do they run over a plane all along, is there a return via where they change layers, how much do neighbours
  couple in; and how much voltage a supply net loses between its source and its loads, how dense the current runs. Use
  when the person asks about impedance, differential pairs (USB, Ethernet, MIPI, HDMI, PCIe), fast clocks, return paths,
  crosstalk, voltage drop, IR drop, current density or whether a supply trace or plane is wide enough. Reads only; needs
  the kicad skill beside it.
---

# Board physics

One command, `scripts/kp` in this directory (not on the PATH: write its absolute path). It reads the board as it is open in
KiCad, through the kicad skill's `kc`, and changes nothing. Run it in the project's directory or name it with `-p`, as `kc`;
elsewhere it reads the only project open and its answer starts with that project's path: check it is the one meant.
First time: `uv sync --locked --project <this skill's directory>`. Pictures need `pdftoppm` (poppler-utils), as `kc look`.

    kc status                          # is the board open somewhere? Else `kc start` (the kicad skill's rules hold)
    kp impedance                       # every net whose class, rules or tuning profile says an impedance
    kp impedance '*USB*' 'MIC_*'       # only these nets, measured even without a target
    kp impedance --target '*USB*=90d' --target 'MIC_CLK=50s' --tol 10 --rise 0.5

Names and targets match whole net or class names, `*` and `?` as wildcards: `USB` is no `USB_D+`; a name as KiCad prints it
(`/CLKIN/EXTAL`, `CLKIN/EXTAL`) is found too. A name or `--target` that matches nothing stops it with that said. It cuts across
every checked track every 0.5 mm and solves each cross-section with a field solver: the real neighbours, pours, planes, mask,
dielectrics and the board's edge at that spot. It prints how long the cutting and then the solving will take (cm5_minima's 18
pairs: under a minute on 8 CPUs; a board of 100 nets several). When it would take more than two minutes it stops and says so:
name fewer nets, or `--long` if the person wants them all.

**Which nets are the pair.** By its connector or chip: `kc describe J1` lists the pins with their nets (D+/D- of a USB
connector, TX/RX of a PHY); or by the class the pair is in. The answer names pairs it found but was not asked about
("Pairs not checked: ..."): "0 pairs" for '*USB*' may only mean the nets are called D+/D-.

## What to ask the person

kp names everything nobody told it in its `ASSUMED` line. Pass that line on, and ask about what is in it:

- **Targets.** A class named `100ohm` or `zse_50r` gives a target "from the name: confirm". Ask: "class 100ohm: 100 Ω
  differential ±10 %?" Then give their answer with `--target CLASS=100d` (d differential, s single-ended), and `--tol`.
  Nets of a differential class that are no pair are named and left out. A single-ended target on two nets that are a pair
  is done as asked, and their differential value told beside it.
- **Stackup.** "Is the stackup in the board the fab's?" If they say yes: `--fab-stackup`. KiCad's default stackup (FR4 4.5)
  is said to be surely not the fab's: ask for theirs. They enter it in Board Setup; kp never changes the board.
- **Rise time** of the fastest edge on these nets (`--rise NS`). It decides whether a deviation matters: a line much shorter than
  the rise reflects little of its mismatch. Without it kp assumes one from the interface the names suggest (USB 2.0: 500 ps,
  PCIe: 50 ps, ...) and says so; for unknown names it judges everything as if long.

## Reading the answer

- First every net that is off target somewhere, three short lines each: the verdict ("matters at a 100 ps rise", or "too
  short to matter ...: no fault"; don't mend those); where and how far off; what to do. That is a width per layer, found in the
  net's usual section and solved at its other sections ("on F.Cu 0.357 mm (49.9 Ω)"), with the `kc route` that lays it if one
  width is right for the whole net; if its layers want different things it says no command does it. Where width would put
  only part of the net on target because the plane under the rest is missing or far, it proposes no width: the plane is the
  mend. `--all` adds a fourth line: the widths the net has, the length checked, what the rules ask. Then the other problems,
  worst first (planes, layer changes without a return via, pairs apart, widths against the rules, crosstalk). Coordinates as
  KiCad's status bar:
  `kc show` or `kc look --area` there before talking about one.
- `±` is the solver's own error estimate. Say it along with the number.
- A mend is a proposal. Ask before changing the board; then the `kc route` it gives (kc tells the stretches that stayed
  narrower, at tight pads), and `kp impedance` again.
- Problems many nets share are one line ("FP_IO0, FP_IO1 and 29 more on L5 ...").
- The picture shows each cut coloured by how far its impedance is off, numbered as the answer. View it.
- `--all`: every problem, the crosstalk table and each net's impedance per layer.

[references/impedance.md](references/impedance.md): what is checked and how, how exact it is, what it can't see.

## Voltage drop

    kp drop +3V3 --source U5.2 --load U1=0.35 'U3.VDD,U3.AVDD=0.12' --sense R12.1

The net's copper on every layer, its vias and plated holes, solved for DC from the source (one potential over its pads) to the
loads (each one potential over its pads, drawing its current). It tells the drop to each load with its error, how much of it
lies after the sense point (what regulation does not take back), the current density per layer, the vias with the most current,
the loss. Seconds for most nets; it prints how long each finer step will take and stops at two minutes with what it has
(`NOT RESOLVED`, and a ± that says how good that is; `--long` goes on).

Ask the person, never fill in yourself:
- **the source**: the regulator's output pad, or the inductor's after a buck; for a connector, its pins;
- **the loads and their currents**: which parts draw from this net and how much at most (datasheet maximum, or what they
  measured). A part name takes all its pads on the net; pads of one load joined with a comma;
- **the sense point**, if the regulator has remote sense or a feedback divider far from its output: its top pad.

If the source's pin is an input by its symbol (VDDIO of a chip, say), the answer starts with `QUESTION for the person` and the
pads that are likelier sources (regulator outputs, inductors on the net). Ask; don't pick one yourself.

A load of several pads is one potential (they are soldered to one part). The answer adds the worst pad if the current split
evenly among them: say both when they differ. `NOT RESOLVED` means the ± is over 15 %, and says why; "coarser cells than
wanted" means it stopped early but the ± holds it. Pass the number on with its ±. A sliver of copper or a gap finer than the
cells (a fill's 15 µm neck) is solved both ways, joined and cut, and the ± covers both; if the current must pass there, it names the place and asks for `--cell MM`. Vias whose drill KiCad gives as
nothing a fab drills (0.00001 mm: some microvia footprints) are taken as 0.1 mm, named under ASSUMED; ask for the real drill
(`--drill MM`).

The answer names what it assumed: copper at 25 °C (`--temp`), 25 µm plating in the vias (`--plating`), the copper thickness of
the stackup. The picture shows only the layers that carry current, drop above and density below. [references/drop.md](references/drop.md): the model, how exact, what it can't see.
