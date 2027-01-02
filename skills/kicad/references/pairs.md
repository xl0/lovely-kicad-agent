# Pairs, lines of one length, buses

    kc route --all --pairs                          # differential pairs first, side by side, then the rest round them
    kc route 'DQ*' DQS --match 'DQ*,DQS=0.5'        # nets of one length within 0.5 mm: drawn out by meanders
    kc route --bundle 'TX*'                         # these lines side by side on one layer, without a via

- KiCad knows a pair only by P and N, or + and -, at the end of its names. Others (`USB_DP`/`USB_DM`, `CAN_H`/`CAN_L`) are laid as single tracks: the answer gives the
  `kc rename` that makes them a pair. The names are the person's: ask first. Nets that are only named like one (`VIN+`, `VIN-`): `--single 'VIN*'`.
- `--pairs` not with `--may-move`, `--inside` or `--from`. Lay ground first. Width and gap are the net class's: [rules.md](rules.md). Skew is told, not evened out.
  `WIDER than the pitch`: the pair can't leave its pads side by side: a rule area at the part with smaller ones lets it out.
- `--match`: meanders need room, some 1 mm between the nets. The longest sets the length: leave out a net with a detour. Not done: a match between pairs.
- `--bundle`: for lines that stand in the same order at both ends. `NOT among them`: these are laid one by one. Not with `--pairs`, `--match`, `--may-move`, `--swap`.
- Impedance, return paths, coupling: the kicad-physics skill. Vias beside the layer changes of fast nets: `e.return_vias`, [board.md](board.md).
