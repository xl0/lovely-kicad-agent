# Routing: `kc route`

(Parts not placed yet, or badly: [placing.md](placing.md).)

Lays the open lines of the nets you name, all at once, so that they make room for each other. It works on a copy: the open board is not touched, and the person can go
on working. You get a plan: numbers, KiCad's rule check, a picture. Look at it, show the person both; what they agree to goes on the open board:

    kc route 'SPI_*' CLK                  # quotes: the shell must not expand the *
    kc route --at U3 U4.7                 # the nets of these parts and pads; nets by name go before it: kc route CLK --at U3
    kc route --area 80,50,120,80          # the nets with a pad in there; --inside: no new copper outside
    kc route --all --seconds 120          # all that is open
    kc route --apply 3                    # all of plan 3 as one undo step; refused if the board has changed so that it doesn't fit: plan anew

    kc route SDA SCL --again              # take up all they have, everywhere, and lay it anew; --leave NET or X1,Y1,X2,Y2: but not this
    kc route CLK --may-move 'GPIO*'       # these may be laid another way if CLK needs the room
    kc route --from 26 --spare 5V         # go on from plan 26, applied or not: what still fits stays, the rest is laid anew

`--seconds` (90) is for the search; reading the board, fills and rule checks come on top, some 10 to 30 s on a dense board: give the command time to end.
For boards of some hundred lines; a larger one part by part.

## Wishes

KiCad's rules are kept to anyway: widths, distances, via sizes, keep-outs. On top of that:

    --width '+5V=0.8'                     # mm. Near tight pads down to half of it
    --cost In2.Cu=3 via=2                 # so many times dearer than usual
    --prefer F.Cu=h B.Cu=v                # most tracks this way; also keeps lines on neighbouring layers from running along each other
    --planes In1.Cu,In2.Cu                # no tracks there; `none`: tracks everywhere. Default: inner layers that are planes already
    --keep-off 80,50,95,60                # no new tracks or vias in this box; 80,50,95,60:In2.Cu on this layer only. Forgotten by the next run
    --spare 12V MOTOR=8                   # filled copper of these nets carries current: others' tracks in it are dearer

**What no rule check minds:**
- A track across the copper of a supply: the answer says so (`CUTS FILLED COPPER OF SUPPLIES`). Which of them carry amperes you know from the schematic: name those with
  `--spare`, or write them into `PROJECT.power.toml` (kicad-physics skill), which `kc route` reads.
- A track in a plane cuts the way back of what runs over it. Open a plane only if the person wants it. On two layers with ground on the back: `--cost B.Cu=1.5`.
- Differential pairs are left alone and named; `--pairs` lays them: [pairs.md](pairs.md), also for lines of one length and buses.

## Lines that stay open

`open:` names each, and why:
- `other lines took the room: X`: `--may-move X`, a cheaper layer, or more `--seconds`. Lines drawn by hand mostly can't be moved so (the answer names them): lay them anew with yours,
  `kc route MINE X --again`.
- `no way through, even across the other new lines`: something fixed is in the way. More time won't help: `kc look` there; move a part, a via, a track.
- Most of them at one part: it stands badly for its lines. Ask whether it may move, before you open a plane.
- Pins of fine pitch, BGAs: lead them out first, [dense.md](dense.md). It also has the order of work on a full board.

With `--again`, work of the person's hands may go: KiCad doesn't know who laid a track. Ask, or `--leave` it; locked and grouped tracks stay.
A net with a zone is joined by it, and gets a via or a short track only where the zone does not reach. New lines may shut in such a pad: then lay that net first, or all
together.

Don't apply a plan with new DRC errors as it is. Legal is not yet good: look at the picture.

Last of all, if wanted: wider tracks, teardrops: [finishing.md](finishing.md).
