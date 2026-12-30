---
name: kicad-spice
description: >-
  Simulate a circuit with SPICE (ngspice) to answer a question about it with numbers: does the supply survive while a neighbour is shorted, how far does an
  input overshoot when a long cable is cut off, how hot does a MOSFET get, does an op-amp or filter ring, has an ADC pin settled, does it still hold at the
  edges of the tolerances. Cuts pieces out of the open KiCad design, catches what ngspice misreads without a word, measures makers' models against their data
  sheets, and says how sure each number is. Use when the person asks to simulate something, to check a "what if", start-up, a short, stability, settling or a
  worst case, or when a review's finding hangs on a sum that is more than Ohm's law. `cut` needs the kicad skill beside it; the rest works alone.
---

# Questions to a circuit

`scripts/ks` here (not on the PATH: write its absolute path). It uses the ngspice that KiCad brings (`ks where` says which).

**A simulation answers what you drew, not what is on the board.** Before you run it write down what you expect, by a sum on one line: `Vsrc + I*sqrt(L/C)`, `V^2/4R`, `L/R`. If the two differ
by more than you can explain, one of them is wrong, and mostly it's the netlist. A result that you can't check by any sum is a guess with many digits: say so.

## 1. The question is a condition

    * a long cable at the input, the load is cut off at 20 A                  the first line is the title: always a comment
    Vsrc src 0 24
    Lcable src far 2u                                                         about 1 uH a metre, both wires
    Rcable far in 10m
    Cin in 0 10u
    Iload in 0 PWL(0 20 100u 20 100.1u 0)
    .tran 100n 400u
    *must v(in) < 36 : the converter behind it stands 36 V                    what has to be true, and why
    *vary Lcable 1u..6u                                                       what isn't known for sure: a range, or a share (1%, -50%..+20%)

    $ ks run cable.cir --png cable.png
    HOLDS with the values as given: v(in) < 36 (the converter behind it stands 36 V): at worst 32.79 at 107.1u
    tolerances: Lcable 1u..6u; 2 runs, all corners
      FAILS at 1 of 2: v(in) < 36: worst 39.33 with Lcable=6u
    ...

The sum beside it: 24 V + 20 A * sqrt(2 uH / 10 uF) = 32.9 V. It fits, and with 6 m of cable it doesn't hold.

- `*must EXPRESSION < > <= >= NUMBER [from T] [to T] : words`. Expressions: `v(out)`, `v(a,b)`, `i(V1)`, `v(in)*i(V1)`, `abs()`, or the name of a `.meas`. Exit 3 if one doesn't hold.
  Over a time: `avg(v(d)*i(Vd))` (watts), `rms(...)`, `integral(...)` (joules, coulombs), here and after the file name.
- `*vary NAME ...`: a part's value or a `.param`. Up to six: all corners. More: each alone, the worst of all together, and 60 by chance. A resonance can be worst *between* two corners: then try values.
- `*try R1 4.7 6.8 10`: which of these do? Several such lines: every combination, up to 200, each with all conditions at the corners of the tolerances, as a table.
- **Each circuit is run twice or more, with finer steps, until it settles.** `settled` says how much they differ, `+- ... by the steps` what a single number may be off; `NOT SETTLED`: don't use it.
  ngspice alone with a coarse step was 23 % off at a ringing circuit, without a word. That says nothing about wrong parts or models.
- **Look at the curve** (`--png`), not only at the number: ringing, a wrong start, a load that never switched show there at once.
- The current of a source counts from its plus through the source: a supply that delivers has a negative `i(V1)`. For the current of a wire put a `Vname a b 0` into it.

## 2. What it stops before it starts

ngspice says "done" whatever happened, and takes these without a word: `1M` is a milliohm (`1Meg`), `1k5` is 1000 (`1.5k`), `4R7` is 4, `1F` is a femtofarad, a decimal comma, `a/{b*c}` is a/b*c,
a circuit without a title loses its first part. `ks` refuses each and says what to write. `NODE x HAS ONE CONNECTION` is mostly a name misspelt.

- "has no way for direct current": 1G to ground, or `.ic v(x)=...` with `uic`.
- "Timestep too small": edges without a duration, ideal switches on coils, a constant-power load that switches off at once. Give edges ns, switches and coils some mOhm.
- Switching circuits that stop or crawl: `.options method=gear` (no ringing of the solver itself), `abstol=1n vntol=10u` (its own are 1 pA and 1 uV: far too fine for a converter).
- Start in the state you mean. Without `uic` the simulator first settles the circuit for ever: a converter's output is up already, a fuse has long blown.

## 3. Out of the design

    ks cut VBUS U3 --out x.cir       # R, C, L on these nets and at these parts, with their values, from the design as it is open in KiCad

What has no value for a simulator (chips, connectors, beads) is listed with its pins: **that is your part of the work.** Put there the simplest thing that asks the question: a supply is a source with resistance
and inductance, a load a resistor or `I=P/V(x)`, a regulator behind its output capacitor a source that sinks nothing. Don't model what the question doesn't ask for.

- **Ceramic capacitors lose half their value and more at their rated volts.** Where the volts stay about the same take what is left there, from the data sheet's curve. Where they swing
  (hot-plug, overshoot) no constant value is right: the loss drives the peak higher. Write the charge, `C1 a 0 Q='c0*v0*atan(V(a)/v0)'`; `hot-plug.cir` says how.
- Electrolytic and polymer ones need their series resistance, coils their saturation current: is the peak in the result below it?
- The board's copper isn't in it: some mOhm (`kp drop`) and about 1 nH a mm of track.

`ks run DESIGN.kicad_sch` runs a schematic whose symbols have simulation models (as saved, by KiCad's own export).

## 4. Makers' models

    ks model FILE.lib                                  # what is in it
    ks model FILE.lib AO3400 --as nmos:d,g,s --at 5     # cut out, translated, MEASURED: threshold, Rds(on), gate charge, Qgd
    ks model FILE.lib OPA333 --as opamp:in+,in-,v+,v-,out --out opa.lib      # writes it for .include

- **Hold the measured numbers against the data sheet before you use a model.** Models are often of the typical part, of 25 degrees, from another maker, or wrong. What the question hangs on
  has to fit: a model with the right Rds(on) can have three times the gate charge and no breakdown, an op-amp's model no limit of its output current.
  Doesn't it fit: build the part from the numbers of the sheet. No sheet at hand: say that the model is unchecked, and what of the answer hangs on it.
- The order of the pins is that of the `.subckt` line, not of the package: the words above it say which is which. `opamp`, `diode`, `npn`, `pnp`, `nmos`, `pmos`; only for these something is measured.
- Of 1500 sampled sub-circuits about five in six load this way. Encrypted ones never do. Makers' sites: by part number only, as with data sheets; the models belong to them, not into a public repository.
- No model? For most questions the few numbers of the data sheet do: a switch with Rds(on), a diode with Vf and Rs, a chain of thermal resistances. The examples do it that way.

## 5. Examples to start from

`examples/*.cir`, each with its condition, tolerances, and words on where the numbers come from. All are checked against sums done another way (`agent-loop/test_spice.py`).

| | |
|---|---|
| `hot-plug.cir` | a supply is plugged in: cable, ceramic capacitors that lose capacitance, an electrolytic to damp |
| `cable-cut.cir` | a long cable at an input, the load goes away at full current |
| `rail-short.cir` | several loads on a rail, one is shorted until its fuse opens |
| `short-off.cir` | a short at a cable's end is switched off: the output goes below ground |
| `slow-switch.cir` | a MOSFET turned on slowly into a short: degrees from the thermal impedance |
| `converter-chain.cir` | a converter behind a weak source: constant power, collapse |
| `adc-settling.cir` | a sample capacitor behind a filter |
| `load-step.cir` | an op-amp on a capacitive load: overshoot |

## 6. Tell

The answer first ("the 5 V rail falls to 1.8 V for 6 us while the fan output is shorted"), then what was assumed, what was left out, which numbers are typical ones, how it was checked. Give the picture. Keep the
netlist with the project (`.local/` for what isn't to go into git): the next one changes a number and asks again.
