---
name: kicad-render
description: >-
  Professional pictures of a KiCad board, rendered in Blender: the whole board at an angle, from straight above, from below, and close-ups around parts, on a studio
  background, with real materials, light and shadow. For a README, a product page, a data sheet, a manual, a talk or a client. Use when the person asks for a render, a
  product shot, a hero image, a nice or realistic picture of the board, or another solder mask colour or background in one. To check a board, `kc look` and `kc look --3d`
  of the kicad skill are quicker. Needs Blender 5 and a graphics card, and the kicad skill beside it, or a .glb that KiCad wrote.
---

# Pictures of a board

`scripts/kv` here (not on the PATH: write its absolute path). Run it in the project's folder, or name the project with `-p`. It takes the board as it is open in KiCad,
unsaved edits included (none open: `kc start` first), and changes nothing. `-p BOARD.glb` takes a file instead.

    kv                          # trials of all four: angle, top, bottom, close (the busiest place). A minute or two, on a large board more
    kv angle                    # one of them
    kv U1 J3                    # a close-up around these parts, from the side they are on
    kv --area 100,40,130,60     # a close-up of a place: mm, as `kc look` tells them
    kv angle U1 J3 --area 100,40,130,60         # all in one call: the whole board and close-ups beside it
    kv angle top --final -o docs/images      # large and clean, into a folder of the project
    kv U1 -o docs/images/hero.png               # a single picture by its file name; or --name hero, without the folder
    kv where                    # which Blender it takes

Blender is taken from `$KICAD_RENDER_BLENDER` or the PATH. "Blender is not here": it says how to get it; ask the person first (400 MB). More: [references/setup.md](references/setup.md).

## The way to good pictures

1. **Trials first**, and read what it prints: which parts have no 3D model, which it left out, what it guessed.
2. **Look at each picture yourself, large, and be hard on it**: would it go on the front page of a product? What to look for is below.
3. **Show the person one or two trials early**, before any fine work. What makes a picture good comes from their eye. Ask about colour, background, angle.
4. Change one thing at a time, `kv angle` with the same options. The board is exported again only if it has changed.
5. **`--final` once they like it**: 200 samples, 2800 pixels, 40 to 60 s for each picture on a good card. Look at these too.

## What to look for

- **Parts that are missing.** "NOT IN THE PICTURE": parts without a 3D model, or with one that KiCad doesn't find or can't export. A bare footprint in the middle of a product shot is the
  first thing one sees. Tell the person which; the board's author has to correct the model or its path in the footprint's properties. Don't do it for them, and put nothing in its place.
- **A large bare block**: a module or board whose model has no texture (a compute module) dominates the whole picture like a placeholder. Ask the person whether to leave it out:
  `--part XA1=hide`.
- **Metal that isn't, plastic that is.** KiCad's file only has colours. Those of KiCad's own library are known, others are guessed and named ("GUESSED"). A USB, HDMI or RJ45 shell has to
  be steel, its housing not. `kv colours J1` lists a part's colours, largest first; `--part J1=steel` sets the largest, `--part J1.2=black` the second. For many: `--part 'J*=white'`.
- **A thing can look right in one picture and wrong in the next**: look at a changed part in every shot.
- **Colour of the solder mask and finish**: from the stackup. If none is set there it says so: ask what will be ordered, and pass `--mask`, `--finish`.
- Texts hidden by parts, a close-up with nothing in its middle: another `--turn`, or other parts.

## Options that people ask for

| | |
|---|---|
| `--mask black`, `--mask '#203060'` | solder mask, by KiCad's names or any colour |
| `--silk black`, `--finish gold\|tin\|silver\|copper` | |
| `--part REF=steel\|tin\|gold\|copper\|black\|white\|#rrggbb\|hide` | how a part looks; REF may be a pattern |
| `--dnp` | also the parts marked "do not populate" |
| `--background white\|black\|#rrggbb\|none` | `none`: transparent, the shadow with it, for a page of any colour |
| `--turn -28 --tilt 42` | from where: degrees round the board and above it |
| `--fill 0.86` | how much of the picture the board takes, or in a close-up the parts named (0.62 by itself: smaller shows more round them) |
| `--size 1920x1080` | without a height it fits the board |
| `--light 1.2`, `--shadow 0.6`, `--blur 0` | brightness; how dark the shadow is; a close-up sharp all through |
| `--blend` | keeps the scene as a .blend, for somebody who knows Blender |

Dark boards on dark backgrounds lose their edge: a light background, or `--light 1.4`. How it is done and why: [references/look.md](references/look.md), before you change the scripts.

## Tell

The pictures with their paths, then what in them isn't as the real board will be: parts without models, guessed materials, a mask colour that nobody has set. Chips have no
markings, solder joints aren't shown. A render is not a photo: where it is published, the person should not call it one.
