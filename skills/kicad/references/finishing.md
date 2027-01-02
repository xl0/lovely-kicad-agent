# When all is laid: `kc widen`, `kc teardrops`

In this order, after all lines, pairs, meanders and stitching vias. Both make a plan like `kc route`: a copy, a rule check, a picture; `--apply N` puts it on the open board.

    kc widen                                        # tracks slide apart where there is room, then get wider
    kc widen '+5V' --apart 0                        # as far as the rules allow: for supplies only, elsewhere it costs distance
    kc widen '+5V' --width '+5V=0.5,0.8,1.2'        # the widths to try
    kc widen --no-move                              # every track stays where it is: for the person's own drawing

    kc teardrops                                    # on all vias and pads; of some: U3 J1.4 'SPI_*' 12.5,40, or a box 80,50,120,80
    kc teardrops --off U3                           # take them off

- Old tracks that leave a pad through the gap to the one beside it, where solder bridges: lay them anew before, `kc route NET --again`; new ones go out over the pad's end.
- **`kc widen` knows lines of an impedance by names and rules only** (pairs, a class with ohms in its name, rules for lengths): a clock or an RF line of 50 ohm in a class that
  does not say so gets wider and loses its impedance: `--leave NET`. After it `kc route --may-move` can't move these lines any more.
- Teardrops are a setting of each via and pad; KiCad shapes them anew when a track changes. A pad that gets its track later gets its teardrop then: run it again.
  Where there are to be none for good: a rule area named `no teardrops`, `e.zone(None, ['F.Cu'], corners, keepout='teardrops')`. KiCad's own dialog ignores it.
  Left out unless named: pads for solder balls. Not antennas: `--leave` them.
