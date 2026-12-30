# The way through a design

In this order; what the script worked out stands in `numbers.txt`. A row is done when each place it names has been looked at, not when one was found.

| | Look at | Compare with |
|---|---|---|
| 1 | **Supplies.** From each input to each load: connector, fuse, protection, switch, regulator. For each regulator: output volts from its divider (`divider:` lines) or setting pin. A converter behind a converter: can the first one feed it in the worst fault, not only in normal operation? The second draws **more** current when its input falls | the reference volts in its data sheet; the volts the net's name, the sheet's texts and the loads want |
| 2 | Input volts, all of them: the most the source gives (USB-C may give 20 V if asked for; a car, a solar panel, a charger). What **disconnects** a source with too many volts or a wrong plug? A fuse doesn't when the source limits its current: then the clamp behind it goes on heating | absolute maximum of **every** pin on that net, pins behind a resistor or an LED too |
| 3 | Capacitors: volts written, or by the part number; nets whose volts are not known have a `net_volts:` line. Kinds and values at regulators | the most volts on the net; least input and output capacitance of the data sheet |
| 4 | **Each chip** (`kr pins`), then pin by pin: supply pins all joined, also those that the symbol leaves out (`pads:` lines); **each supply pin the sheet wants a capacitor at has one of its own, within some mm**: the pin's line in `design.txt` has the nearest with their distances. Up to 3 mm is near, over 5 mm is too far for 100 nF, and one that stands at another chip is that chip's (`far:` lines). What counts is the way **along the copper**: "9.2mm (copper: 31.0mm, 1 via)" is far, thin track and all; "(copper: 2.3mm, 2 vias and the area on In1.Cu)" is near, a plane does the rest. The other end counts as much: from its ground pad to the next ground via (`ground_end:` line); pins that must not float, must be pulled, must not be tied; resistors that set something (`setting:` lines); the pad below (`heat:` lines): on which net does the sheet want it? Its watts: row 12 of making.md | pin description and application circuit |
| 5 | **Enable, reset, boot and address pins, gates** (`held:` lines): what is the level while the processor is in reset? Outputs of a chip that is set up over SPI or I²C first: what is the line before that, and if it never comes? Two chips with one I²C address? | logic thresholds, what is inside (pull-ups), the straps' table |
| 6 | **Power-up**: how fast each supply rises (regulator: its soft-start, from the capacitor and the current at that pin; a switch: its own; else the capacitors on the net against the current limit), and in which order the supplies come. **Each supply that can be off while others are on**: can current reach it backwards, through a converter that is off, from a signal line through a protection diode, through a diode that leaks when warm? | for **every** chip on that supply, and every regulator behind it: slowest and fastest rise it stands, order of its supplies, how long reset must last after the last one; what a pin stands while its chip has no supply. These stand in "recommended operation", "timing" or a footnote, seldom in the pin table |
| 7 | **Transistors and diodes**: kind (N or P), pins by the data sheet of the part number, which way the body diode points, gate volts in both states | its pinout for that package, most gate volts, threshold. SOT-23: the `leads:` lines say what sits at leads 1, 2, 3 by place; footprints that number their pads by function ("SOT23EBC", "_ANK") are no fault if that fits. For leaded parts (TO-92) makers count the same leads from either end: compare where a lead sits, seen from the flat side, with the footprint's pads (`kc look Q2`), never number with number |
| 8 | **Polarised parts**: LEDs, electrolytics, TVS: way round in the circuit, and pin number against pad | the script sees the footprints named as KiCad's; others have a `mark:` line, where the print is longer (mostly the cathode's band, or the plus): hold it against the part's drawing, `kc look REF` (`--side back`) shows it |
| 9 | **Clocks**: frequency the chip wants; load capacitors (`crystal:` lines) | its data sheet; the crystal's load capacitance |
| 10 | **Buses**: I²C pull-ups on both lines, once, to a supply that both sides stand; UART TX to RX; SPI in and out; USB D+ to D+; chip selects; signals between supplies (`levels:` lines) | input high level and most input volts of the receiver |
| 11 | **Connectors**: pinout against what is plugged in; the same connector twice: the same pins? Two side by side, or a second board on top: rows 6, 7 and 13 of making.md. **The far end of a cable too**: does its key fit there, is there room for the housing, what stands beside it? What leaves the box: protection from static on data lines, a fuse or limit on a supply | the standard's or the other device's pinout, drawing and photos; pin 1 and key at both ends |
| 12 | **Likes against each other**: every row of parts that do the same for several lines (series resistors, pull-ups, filters, dividers, protection): one value among them that is another? A line that lacks one? | its likes: the script only sees them in fours |
| 13 | **LEDs, drivers, loads**: current by the resistor | what the pin or the transistor may carry |
| 14 | **Copper, every supply.** Is there a `PROJECT.power.toml`, `kp power` has the answer for every path in it. For the rest, amperes: said, or added up from the data sheets (most output of the regulator, a USB port's 0.5 A each, a radio's peak); that nobody said them is no reason to skip. Hold them against `copper:` lines; a filled area counts only if the current can use it. Where it is near or over: `kp drop NET --source J1 --load U3=2 J2=0.5 --dt 20` (kicad-physics) tells the place. `thin:` and `single:` lines are the places where all the current of a part goes through one narrow track or one via; they don't look at narrow necks of filled areas, `kp` does. **Copper for nothing**: `ring:` lines, and the DRC's `dangling_track` and `dangling_via` (stubs that hold a connector's pads down are meant): small things | 10 to 20 K of rise. Amperes that you estimated make it a question, with the number: "0.25 mm carries 1.3 A; does more than that flow to U7?" |
| 15 | **What is ordered**: part number, value, footprint and package of the chips; variants with another pinout or other volts (last letters!) | the ordering table of the data sheet; whether its body fits too: row 5 of making.md |
| 16 | **When something goes wrong outside**: each output that has a plug is shorted, each input's cable is cut and plugged in under load. The four sums below, for each | what the parts stand: absolute maximum, safe operating area (SOA), thermal impedance, the fuse's curve |

**The sums of row 16.** Where one is close or not clear, simulate it: the kicad-spice skill, if it is there, has an example for each. Curves: from the page as a picture (`kr page`). A number nobody has said (length of a cable, what the source can give) makes it a question.

- **Shorted while it turns on.** A switch or electronic fuse that turns on slowly has a half-open MOSFET with nearly all the volts across it. Amperes: from its transfer curve, or the limit.
  How long until it is too hot (SOA, or watts times thermal impedance for that time), against how long the fuse or the limit takes?
- **A long cable at an input.** Its inductance (about 1 µH for each metre, both wires) keeps the current going when the load is cut off, and lets the volts overshoot when it is plugged in. Is there
  a capacitor that takes that energy (½·L·I²), or only a clamp? At how many volts does that clamp **at this current**, against what the parts behind it stand?
- **One load shorted, the others on the same rail.** How far does the rail fall, and for how long, until the fuse or limit of that load reacts? Does the processor's supply survive it, or does everything restart?
- **The short is switched off.** The current in the output's cable goes on and pulls the output below ground. How far below ground may the pins of the switch go, and what carries that current instead?

**A schematic without a board yet**: rows 1 to 13, 15 and 16 in full, that is where most is found. Of row 4 leave out how far the capacitors are, not whether there are enough. Of row 14
only the amperes of each supply. Of making.md: row 5 by the footprints' names, 7 by the pinouts, 10 for the order numbers, 11. What the layout has to keep because a data sheet asks for
it (a capacitor at a pin, a via under a pad, an impedance) is no finding: at most five of them, under "For the layout".

Large designs: rows 1 and 2 over all sheets first (the supplies in `design.txt`), then rows 3 to 13 sheet by sheet, then 14 to 16, then making.md over the whole board. With sub-agents: one for
each few sheets, each with this file and the list of supplies with their volts; the refuting is done over all at the end.

## Asking the board itself

When neither `kr` nor `kc describe` says it. In the copy from section 1 of SKILL.md; it reads only what you ask, mm, y down:

    kc -p $C/p py - <<'E'
    from kicad_agent.schematic import mm
    from kicad_agent.board import layer_name
    u = next(p for p in pcb.parts() if p.ref == 'U1')          # each part: ref, value, lib, at, angle, side, pads
    print([(q.number, q.net, q.at) for q in u.pads])
    print([(mm(t.start), mm(t.end), t.width / 1e6, layer_name(t.layer)) for t in pcb.api.get_tracks() if t.net.name == '+3V3'])
    print([(mm(v.position), v.diameter / 1e6, v.drill_diameter / 1e6) for v in pcb.api.get_vias() if v.net.name == '+3V3'])
    print([(z.net.name, layer_name(l), len(f)) for z in pcb.api.get_zones() if z.net for l, f in z.filled_polygons.items()])   # f: the pieces, each with its outline
    E

`sch.parts()` has the schematic's parts with their `pins` and `fields()`; more in the kicad skill's references/board.md.
