# Can it be made

A circuit without a fault can still come back as scrap. Rows as in way.md: each has a number, so compute it. ERC and DRC know nothing of these. The script
gives the lines named here (`kr read`, `numbers.txt`); what they mean for this part stands in its data sheet, on the pages "land pattern", "stencil", "handling". Limits given here without a source are usual practice: the sheet and the fab go before them.

First: **what is each special pad for?** Heat, shield, a seal, a spring, an opening in the board, holding the part down. The project's documents or the data sheet say it, and
it decides which failure counts: a gap in the solder is harmless under a heat pad and is the end of a seal.

| | Look at | Compare with |
|---|---|---|
| 1 | **Where the machine sets the part**: `origin:` lines. The position file gives the footprint's origin, the machine sets the middle of the part there | off by more than a fourth of the smallest pad's width: the part misses its pads. Before you call it wrong, look whether the project mends it: a script or table of its own for the assembly files (names with fab, cpl, pos, assembly, rotation). None seen: say "in KiCad's own export". Some assemblers correct parts they know; a home-made footprint they don't |
| 2 | **Paste**: `paste:` lines in `numbers.txt`: mm² of paste and of copper, for pads that differ from their likes | the maker's stencil drawing: work out its area. More than 20 % off is a finding, with both numbers, unless the project's documents say that it was changed on purpose. No drawing there: 50 to 80 % under a heat pad |
| 3 | **Vias at pads**: `wick:` lines. A hole in the opening of a pad drinks its solder; one close beside it does when the mask between fails | in a small pad: filled and capped, and the order must say so (it costs). Beside a pad: 0.1 mm of mask is the least that most fabs hold; 0.15 mm or more where solder must stay |
| 4 | **Ground of regulators and power stages**: `return:` lines; the way is that through the copper on the part's own side | the layout page of its data sheet; a via within 1 to 2 mm of the ground pad, several under a heat pad |
| 5 | **Home-made footprints** (not from KiCad's library): pitch, size of the pads, which corner is pin 1, seen from above (`kc look REF`, `kr again REF`) | the land pattern drawing; watch for drawings "bottom view" |
| 6 | **Plugs side by side**: distance between the middles of the two (`kr again J1 J2` gives the places) | the width of the housing or cable that goes on, from its data sheet, not that of the part on the board |
| 7 | **Boards that plug into each other**: each connector's place, side and direction on both: same distance between them, pin 1 at the same end once one board is turned over, height of the pair against the tallest part between | the other board's file or drawing. A pinout may be right and the plug still turned by 180° |
| 8 | **Under the screws**: `head:` lines, for metric mounting holes and the smallest usual head. Hold the real one against them: spacer, washer, nut on the other side | M2.5: head about 4.5 mm across, M3 5.5 to 6 mm, M4 7 to 8 mm, washers more. Tracks and planes of other nets stay outside; copper of the hole's own net may be there. Self-tapping screws and plastic pegs have no line: compute them |
| 9 | **What the assembler gets**: `fiducials:`, `no_order:` and `listed:` lines | marks on the board or on the panel; every part to be fitted has a number or is marked as not to be fitted. One item for all of it, with the count |

Rows 1 to 4 are worth telling only for parts that are fitted by machine or in a reflow oven: somebody who solders three boards by hand needs 5 to 8.
Who fits it isn't said: assume a machine if the parts have order numbers, and say so under "Assumed".
