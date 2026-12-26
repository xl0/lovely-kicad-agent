---
name: kicad-parts
description: >-
  Find and check the parts a KiCad design is to be built with, as JLCPCB can buy and assemble them: a part for a value,
  package and ratings; whether each order number (LCSC C...) buys what the value says and fits the footprint; stock and
  price for N boards; basic or cheaper equivalents. Use when the person asks to pick or find a part, to check or cost the
  BOM or parts list, for order numbers, or before ordering assembly. Reads only; `check` needs the kicad skill beside it.
---

# Parts to buy

`scripts/kb` in this directory (not on the PATH: write its absolute path); Python 3.11+. JLCPCB's assembly parts only.

**The database, first use.** `find`, `show` and `check` need a snapshot of JLCPCB's parts list. Without one they say so.
Ask the person before `kb fetch`: 516 MB into their cache directory (`~/.cache/kicad-parts`, with the index about 1 GB),
a community snapshot (github.com/CDFER/jlcpcb-parts-database) whose data has no licence, for their own use. The same
command gets a newer one: ask again. A copy the person already has: `KICAD_PARTS_DB=/path/to/jlcpcb-components.sqlite3`
(`KICAD_PARTS_CACHE`: where the index goes). Its first use builds the index: a minute or two.

    kb find "10uF 25V X5R 0805"          # value, ratings, package; --basic, --n 10, --qty 200 (price and stock for so many)
    kb find "10k 1% 0402"                # also "600R@100MHz bead 0603", "2.2uH 2A inductor", "32.768kHz 3215"
    kb find "LDO 3.3V SOT-23-5"          # other parts by words and package; a part number: kb find TPS62902
    kb show C15849 --footprint C_0603_1608Metric     # all the data have, price steps, data sheet link
    kb check --boards 5                  # the whole design as open in KiCad (`kc start` first; in the project, or -p; `KICAD_KC`: another kc)

## Reading the answers

- `find` lists what fits first: basic or preferred before extended (JLCPCB charges a one-time fee per order for each extended
  kind; its size is not in these data), then price. Numbers are compared as numbers: 25 V does for 16 V, X7R for X5R. A part
  whose data lack a rating you asked for is left out. Other than R, C, L, beads, LEDs and crystals, only words are matched.
- `check` puts faults first: WRONG (the number buys another thing than the design says, or rated under its net's volts), LOOK
  (not decided, or the design contradicts itself), SHORT OF STOCK, NO ORDER NUMBER, FITS. Go through LOOK with the person, or
  settle it from the data sheet; don't pass it on as a fault, and don't drop it.
- **FITS is not "right here"**: the number buys what the design says and goes on the footprint. Volts are checked only where
  nets' names say them (also through 0 Ohm parts, beads, fuses). `v` and "VOLTS NOT KNOWN": trace what feeds those nets with
  `kc` before the order (a charger's or switch's output, an input behind a diode).
- "As good by the data" (BASIC OR CHEAPER): same value and chip size; volts, tolerance, dielectric and power no worse; enough
  stock; basic or preferred, or at least 20 % and $1 cheaper.
- `?` and "probable" mean just that: an SOIC's width, a QFN's exposed pad, a connector the footprint is only named after.
  Say so. Compare pads with the data sheet before the order where it matters.
- **Stock is old**, often two to three months: say each figure's age too. `--live` (`find`, `show`) asks jlcpcb.com for the
  few parts picked, one every 3 s, 10 at most. Not for whole lists.
- On the web (data sheets too) go under an honest name, never as a browser; a refusal is an answer: tell the person.
- "Not in the snapshot" is no verdict: it lacks parts that are on sale. `kb show C.. --live` says stock and what it is.

## What the data cannot say (tell the person where it matters)

- Lifecycle: nothing on end of life or "not for new designs".
- A ceramic capacitor's value at its DC bias: only the maker's sheet. Near the rated volts, and in small packages, much less.
- Pinout, polarity, pin 1 rotation in the assembly, crystal load capacitance, LED current, diode and MOSFET ratings.
- Microphones and many other parts have few named properties (PDM or analog is mostly not said): pick by part number.
- The maker: a number may buy another maker's copy of the part the value names. FITS lines name the maker.

## Changing the design

`kb` writes nothing. Propose the numbers, and after the person's yes set them with the kicad skill, one undo step, as a
field: `e.set('C1', LCSC='C1525')` in `kc py`. A new value or footprint likewise. Then `kb check` again. The board's
footprints have fields of their own, which the assembly files may be made from: where `check` says they differ from the
schematic, settle with the person which is meant (`kc sync` carries the symbols' fields to the board).
