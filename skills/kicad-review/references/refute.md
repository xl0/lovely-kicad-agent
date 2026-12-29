# Try to prove it wrong

You get candidates. For each one, in this order; stop at the first that ends it.

**If you do this alone** (you can't start a sub-agent, or were told not to): it is still a pass of its own, after all finding is done. Put your notes away; keep only the list of
places and claims. For each claim run `kr again` anew and open the source at its page anew, as if a stranger had made it and you were to show that they are wrong. Write the
verdict with the words you read this time. A claim whose source you don't open again can't end as a finding.

1. **Read the place again**: `kr again U3 R5 +5V`, not your notes. Are the pins, the net and the value as claimed? Is the part fitted (DNP)? Is another part on the
   same net that does the job (the pull-up on another sheet, the capacitor under another name)? Not so: drop.
2. **Open the source again**, at the page, and read the lines around it. Is it this part and this package? Is the number an absolute maximum, a recommendation or a
   typical value? Does a condition go with it ("when the internal LDO is off")? If you can't find it: not a finding. Without a source it is at best a question.
3. **Do the sum again** with the worst case the design allows, not the worst imaginable.
4. **Why might it be meant so?** Look for the reason in the design (the sheet's texts, the other channels, a part beside it) and among these:

   | Looks wrong | Often meant |
   |---|---|
   | no pull-up on I²C, reset, enable | inside the chip or module, or on the other board |
   | a pin open | the data sheet allows it: unused, or a pull inside |
   | two pull-ups on one line | harmless unless together under about 1 kΩ at 3.3 V |
   | TX net on a TX pin | named from the other side; at modules and debug plugs that is usual |
   | the pair crossed (USB, PCIe) | allowed where the standard or the chip lets it: PCIe polarity, some hubs |
   | value unlike the data sheet's example | works too: compute it before you object |
   | capacitor "missing" at a chip | another one within about 5 mm of **that pin** that is not already the one of another chip. "Within 8 mm", or on the same net somewhere, does not do |
   | thin track | a filled area beside it, or little current: compute it |
   | no protection at a plug | the plug stays inside the box, or the chip has it. A socket people plug things into (USB, network, an outside connector) with none at all is not dropped: one question for all of them together |
   | a write-protect, address or mode pin tied | a choice, unless it makes a clash |
   | a via in a pad | under a large heat pad, or filled and capped by the order. A note on the board or in the documents may say so |
   | the origin of a footprint off its middle | connectors, and parts set by hand. A script of the project's own may mend it, or an assembler who knows the part: look for the script, still tell it for a home-made footprint |
   | a rating close to the net's volts | fine by the maker if under it; only told if over it, or if its data sheet asks for more |

5. **What comes of it, and when?** Say it in one sentence with a mechanism ("the regulator gives 1.9 V, the chip needs 3.0 V") and the condition ("while J4 is shorted"; "always").
   No such sentence: drop.
6. **Would the person change the board for it?** If not even at the next revision: drop. This doesn't hold for what making.md calls a finding (paste, vias in pads, origins, screw
   heads, numbers for the assembler): it costs nothing before the order and can cost all boards after it. Such a one falls only by steps 1 to 5: not so, or meant so.

**An estimate is no finding.** Where a number can't be read or computed, only guessed within a range (edge times, temperatures, noise, current that nobody said), tell it **once**:
as a question if a word from the person settles it ("does more than 2 A flow to J4?"), else under "Not checked", with the range, the limit and where to measure on the first
board ("case of U5 at full load, estimated 60 to 95 °C, 85 °C at most: measure").

**One exception to all dropping: an odd value.** A value, a part or a wire that differs from its likes (R12 is 470 Ω, R13 in the same place of the next line 47 kΩ; 220 kΩ
beside a 2.2 kΩ pull-up) is most likely a slip, harmful or not. It is never dropped:
- harmless for a reason you can name and source (the module has pull-ups inside): **small thing**, one line with the reason;
- no such reason: **question**, "is this meant?". "It probably works all the same" is no reason;
- harmful: finding.

What is left:
- all of 1 to 5 hold, and no reason of 4 can be true: **finding**;
- one fact is missing that only the person has, and one of its answers makes it a fault: **question**, asked so that a word answers it ("Does more than 15 V
  ever come in at J2? C31 stands 16 V");
- true, harmless, and an odd value or a wrong text that will mislead somebody: **small thing**;
- else **drop**. When in doubt between finding and question: question. Between question and drop: drop.

Give back for each: the verdict, and for the kept ones place, what is wrong, when it happens, source with page and the words you read there,
and what must be true when it is solved. No fix, unless the source itself asks for one: then its words. A fix that a candidate proposes: strike it out.
