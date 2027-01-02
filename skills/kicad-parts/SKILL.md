---
name: kicad-parts
description: >-
  Find and check the parts a KiCad design is to be built with, as JLCPCB can buy and assemble them: a part for a value,
  package and ratings; whether each order number (LCSC C...) buys what the value says and fits the footprint; stock and
  price for N boards; basic or cheaper equivalents. Use when the person asks to pick or find a part, to check or cost the
  BOM or parts list, for order numbers, or before ordering assembly. Reads only; `check` and `cost` need the kicad skill beside it.
---

# Parts to buy

`scripts/kb` here (not on the PATH: write its absolute path); Python 3.11+. JLCPCB's assembly parts only.

**The database, first use.** All but `fetch` need a snapshot of JLCPCB's parts list. Without one they say so.
Ask the person before `kb fetch`: 516 MB into their cache directory (`~/.cache/kicad-parts`, with the index about 1 GB),
a community snapshot (github.com/CDFER/jlcpcb-parts-database) whose data has no licence, for their own use. The same
command gets a newer one: ask again. A copy the person already has: `KICAD_PARTS_DB=/path/to/jlcpcb-components.sqlite3`
(`KICAD_PARTS_CACHE`: where the index goes). Its first use builds the index: a minute or two.

    kb find "10uF 25V X5R 0805"          # value, ratings, package; --basic, --n 10, --qty 200 (price and stock for so many)
    kb find "10k 1% 0402"                # also "600R@100MHz bead 0603", "2.2uH 2A inductor", "32.768kHz 3215", "24MHz oscillator"
    kb find "LDO 3.3V SOT-23-5"          # other parts by words and package; a part number: kb find TPS62902
    kb show C15849 --footprint C_0603_1608Metric     # all the data have, price steps, data sheet link
    kb check --boards 5                  # the whole design as open in KiCad (`kc start` first; in the project, or -p; `KICAD_KC`: another kc)
    kb check --boards 5 --live --volts VMIC=3.3 SYS=4.5       # today's stock of the 10 most in doubt; volts you know
    kb cost --boards 5 50 500            # what the parts cost at each number of boards, the dearest first; reads the design as `check` does

## Reading the answers

- `find` lists what fits first: basic or preferred before extended (JLCPCB charges a one-time fee per order for each extended
  kind; its size is not in these data), then price. Numbers are compared as numbers: 25 V does for 16 V, X7R for X5R. A part
  whose data lack a rating you asked for is left out. Other than R, C, L, beads, LEDs and crystals, only words are matched.
- `check` puts faults first: WRONG (the number buys another thing than the design says, or rated under its net's volts), LOOK
  (not decided, or the design contradicts itself), SHORT OF STOCK, NO ORDER NUMBER, FITS. Go through LOOK with the person, or
  settle it from the data sheet; don't pass it on as a fault, and don't drop it.
- **FITS is not "right here"**: the number buys what the design says and goes on the footprint. Volts are checked only where
  nets' names say them (also through 0 Ohm parts, beads, fuses). `v` and "VOLTS NOT KNOWN": trace with `kc` what feeds those
  nets (a charger's or switch's output, an input behind a diode) and run again with `--volts NET=V`: only what you are sure of.
- `cost` takes the numbers as they stand in the design: `check` first. A number on several lines is bought together and gets the price step of the whole count. Tell with
  the sum what is not in it: the parts it names as without a price, board, assembly, fees, shipping, and how old the prices are.
- "As good by the data" (BASIC OR CHEAPER): same value and chip size; volts, tolerance, dielectric and power no worse; enough
  stock; basic or preferred, or at least 20 % and $1 cheaper.
- `?` and "probable" mean just that: an SOIC's width, a QFN's exposed pad, a connector the footprint is only named after.
  Say so (also "by the pads", headers, BGAs: counts and pitch). Compare pads with the data sheet where it matters.
- **Stock is old**, often two to three months, and may be far off either way: say each figure's age. `--live` asks jlcpcb.com,
  one part every 3 s, 10 at most: those `find` and `show` list; in `check` the numbers not in the snapshot, the short ones, then the lowest in stock.
  It names those **not asked**: parts with thousands in the snapshot had none two months later. Before an order, and only then or if the person asks:
  `kb check --boards N --live-all`, all numbers, about 4 minutes for 60. It stops at the first request that is not answered, and says what was not asked.
- "Not in the snapshot" is no verdict. `--live` says stock and what it is: read that text, it is not compared with the design.
- On the web (data sheets too) go under an honest name, never as a browser; a refusal is an answer: tell the person.

## What the data cannot say (tell the person where it matters)

- Lifecycle (end of life); a ceramic's value at its DC bias (much less near the rated volts and in small packages).
- Pinout, polarity, pin 1 rotation in the assembly, crystal load capacitance, LED current, diode and MOSFET ratings.
- Much of a microphone and the like: few named properties (PDM or analog mostly not said), so pick by part number.
- The maker: a number may buy another maker's copy. `find PARTNUMBER` puts that number's first listing first, mostly the
  original; the data don't say which it is. FITS lines name the maker.

## Changing the design

`kb` writes nothing. Propose the numbers; after the person's yes set them with the kicad skill, one undo step, as a field:
`e.set('C1', LCSC='C1525')` in `kc py` (a value or footprint likewise), then `kb check` again. Board footprints have fields
of their own, which assembly files may be made from: where `check` says they differ, settle which is meant (`kc sync`).
