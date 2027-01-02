# A dense board

## The order of work

1. Place what carries current and the plugs first; `kc place --measure` ([placing.md](placing.md)) shows in seconds which parts stand badly for their lines.
2. Pins that may be exchanged (below): now, not when lines stay open.
3. Places that must stay free: rule areas on the board (`e.zone(None, ...)`).
4. Wide supplies alone. Then short analogue and sense lines, with nothing beside them.
5. Pairs' own pins and the fan-out of fine-pitch parts, then the pairs, then all other signals together, the supplies spared: `--spare`.
6. Ground vias and stitching last; then `kp power` or `kp drop` (kicad-physics skill): signals have cut into planes meanwhile.

The first run of some hundred nets takes many minutes, and is seldom right at once. Don't begin anew: `--from N` with what was missing (`--spare`, `--keep-off`,
moved parts), again and again; it never ends with more lines open than it began with. Not with `--pairs`: for that, apply the plan first. `--no-keep-room` in
all runs but the last is quicker.

## Fine pitch first: `kc fanout`

    kc fanout J3                                    # all open pins of J3 together: a short track and a via each, or a track on their own layer
    kc fanout J3 --track 0.12 --via 0.45/0.25       # smaller than the net class says, as far as the rules allow
    kc fanout J3 --nets 'SD_*' --may-move GND       # ground vias near pins that find no way otherwise go elsewhere
    kc route --apply 4                              # a plan like the others; then `kc route` lays the lines from there on

`NO WAY OUT` names the pin and what lies beside it. `NOT ALLOWED by the rules`: a smaller distance would let more out, but takes a net class or a rule: the
person decides.

## Pads that may be exchanged: an FPGA's balls, a connector's pins

    kc route 'D*' 'CLK*' --swap U3                                 # those of them that are on U3 exchange their pads among each other
    kc route 'D*' 'CLK*' --swap 'U3:D*=A*,B*,C7'                   # only D*, and among these pads: their own, and those of no net
    kc route 'D*' 'CLK*' --swap 'U3:D*' 'U3:CLK*' --fix D5 B12     # two groups, each for itself; D5 keeps its pad, B12 its net

Which pads can take which signal the board does not know: ask, or read the data sheet (banks and their voltage, clock inputs, pairs, configuration pins), and make each
such set a group of its own. Name all lines that come out from under the part, and give it time (`--seconds 300` for a hundred lines).
The plan has the list (`swap.csv`). Nothing in the schematic changes: show the person the list; if they agree, give the pads their nets there, `kc sync`, then
`kc route --apply N`.

## A word to a search that is at work: `kc steer`

The router does not know which copper carries 30 A, or which net may go the long way. Run `kc route` in the background and read its progress every half minute:

- `AS IT LOOKS NOW it cuts filled copper of others: 5V 898 ... mm`: if it may not, `kc steer 'spare 5V=8'`.
- `NO ROOM FOR ALL round 143,99: /SD_D1 /SD_D2 /VCCIO_FLASH`: `kc steer 'first SD_D1'` for a line that matters, `'leave VCCIO_FLASH'` for one that may stay open.
- `NO WAY AT ALL: /OFF_U (from 197,129)`: more time does not help. `leave` it, or `finish` and make room.
- `kc steer 'keep 80,50,95,60:B.Cu'`: nothing new in that box if there is any other way.
- `kc steer finish`: ends the search; the plan is whole. Good when `bettering what is laid, 47 lines open as yet` shows far more than your last plan left.

Several words go into one call, each in quotes. `--from` does not take them over.
