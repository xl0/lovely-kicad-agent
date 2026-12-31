# Lovely KiCad agent

Design a board together with a coding agent, in the same KiCad window. You click a wire and ask "is this one all right?",
and the agent knows which net you mean. It moves a part, and you see it move. You don't like it? Ctrl+Z.

![A USB net selected in the schematic, its pair highlighted on the board, and below it what the agent reads about the selection](docs/images/select-net.png)

*Top: the person has clicked a wire, and the agent has highlighted the USB pair on the board. Bottom: what the agent gets to
know about the selection. That it is half of a differential pair, and which three pins it joins, comes from KiCad, not from
guessing at a picture.*

## Why

Agents can already edit KiCad's files: they are text. But that isn't working together:

- The agent doesn't see what you see. You end up typing "the 100n next to U3, no, the other one".
- While the file is open in KiCad, there are two versions of the truth. Whoever saves last wins, and the other's work is gone.
- Writing a schematic as text goes wrong quietly. A wire that ends 0.01 mm beside a pin looks fine and connects nothing.

So here the agent doesn't touch the files. **It works inside the KiCad you have open**, through KiCad's API, on the same
document, with KiCad's own rules for what is connected. There is one version, and both of you see it.

## How it works

There are two parts:

1. **A patched KiCad.** KiCad 11 (in development) has an API for other programs. It was missing a lot of what this needs: telling what is
   selected, undo that fits in with yours, drawing wires the way the editor does, taking pictures. We added that, on
   [a branch of our own](https://github.com/xl0/kicad-source-mirror/tree/lovely-kicad-2026-12-31-83bc97c545). A stock KiCad won't do.
2. **A skill for the agent**, in [`skills/kicad`](skills/kicad/SKILL.md): instructions, and one command, `kc`. Any agent that can
   read a file and run a command can use it. It was made with Claude Code.
3. **A second skill for the physics**, in [`skills/kicad-physics`](skills/kicad-physics/SKILL.md): the impedance of tracks and pairs,
   crosstalk, and the voltage drop in supply nets, calculated from the copper that is really on the board. And a small calculator
   for the sums that agents get wrong from memory. Optional.
4. **A third one for FreeCAD**, in [`skills/freecad`](skills/freecad/SKILL.md): the same way of working together, in the model you have
   open, and cases that fit your board, its connectors and their plugs, and follow when the board changes. It takes the ordinary
   FreeCAD 26.3; a small add-on comes with it. Optional.
5. **One for the review before you order**, in [`skills/kicad-review`](skills/kicad-review/SKILL.md): a script checks what a script can
   (a value against its part number, a diode against its footprint, the one of seven ports without protection, vias that would drink a pad's solder), the agent compares each
   chip with its data sheet, then tries to prove its own findings wrong. You get what is left: a short list with sources. Part numbers go to
   search engines for that. Optional.

6. **One that simulates**, in [`skills/kicad-spice`](skills/kicad-spice/SKILL.md): questions to a circuit, with SPICE. Does the 5 V rail survive while a fan's output is
   shorted? How far does an input overshoot when a long cable is cut off? The condition and the tolerances stand in the netlist, and each circuit is run until finer
   steps change nothing. Optional.

7. **One for pictures**, in [`skills/kicad-render`](skills/kicad-render/SKILL.md): the board as a product shot for a README, a data sheet or a client, rendered in Blender from
   the board as it is open: at an angle, from above, from below, close-ups around parts. You say the colour, the background, the angle. Needs Blender 5 and a graphics card. Optional.

   ![Three switching converters on a black board with gold pads, rendered](docs/images/render.jpg)

A further skill, [`skills/kicad-parts`](skills/kicad-parts/SKILL.md), finds parts that JLCPCB can buy and assemble and
checks a design's order numbers against what it says. Optional. It uses a community snapshot of JLCPCB's parts list that you
download yourself on first use.

What you can count on:

- **Each edit is one step in your undo list**, with a name that says what it did. If any part of it fails, none of it happens.
- **Your work isn't overwritten.** If you changed something since the agent last looked at it, its edit is refused and it has to
  look again.
- **Saving is up to you.** The agent asks before it saves in a KiCad you have open.
- **Nothing is converted behind your back.** A project from an older KiCad opens read-only for the agent, until you agree.

![The Edit menu of the schematic editor offers "Undo Decouple U2.1", after the agent has added a capacitor](docs/images/edit-undo.png)

*The agent has added a decoupling capacitor, C39. Bottom: the code it ran, and what it was told: what is new, and which net each
pin ended up on. Top: the same edit in your Edit menu.*

**[Inside](docs/internals/README.md)**, for people who build agent harnesses: what the agent sees and decides, how routing and placement work, with whole runs step by step.

## What to ask for

In the project's directory, with the project open in KiCad:

> What is this net for? *(with a wire selected)*
>
> Show me everything that hangs on the 3.3 V rail.
>
> Add a 100n at every supply pin of U4, and place them on the board next to it.
>
> Rename SDA to I2C_SDA, on the board as well.
>
> Run ERC and DRC and explain what is left.
>
> Do the USB lines have 90 ohms all along? *(with the second skill)*
>
> How much voltage does the 3.3 V rail lose on the way to the processor, at 2 A? Is it too narrow anywhere? *(alike)*
>
> How wide must a 50 ohm track be on this stackup? *(alike)*
>
> Make a case for this board, with four screws, and buttons I can press. *(with the third skill)*
>
> Export Gerbers, drill files, positions and the BOM.

You can go on clicking and drawing meanwhile. It works without an open KiCad, too: the agent then starts one without a window. That
one has no undo, but nothing is written until it saves.

## Setup

You need Linux on x86-64 (it is tried on Ubuntu 24.04 only), `docker`, `git`, [`uv`](https://docs.astral.sh/uv/), and KiCad's
symbol and footprint libraries. There are no ready-made packages, so KiCad is built from source, in a container.

**1. Get it and build KiCad**

```bash
git clone https://github.com/xl0/lovely-kicad-agent
cd lovely-kicad-agent
git clone --depth 1 --branch lovely-kicad-2026-12-31-83bc97c545 https://github.com/xl0/kicad-source-mirror kicad-lovely
git clone --branch agent https://github.com/xl0/kicad-python

# where your libraries are: the directory that has symbols/ and footprints/
export KICAD_LIBRARY_DATA=/usr/share/kicad

build/build.sh kicad-lovely lovely-kicad          # --jobs N; the default is 8
```

The first build is long: 11 minutes on a server with 40 jobs, so expect much more on a laptop. Later ones only build what changed. The
result is in `dist/lovely-kicad`; nothing is installed on your system. More in [`build/README.md`](build/README.md).

**2. Set up the skill**

```bash
uv sync --locked --project skills/kicad
ln -s "$PWD/skills/kicad" ~/.claude/skills/kicad     # Claude Code; for another agent, wherever it looks for skills

# optional: impedance, crosstalk, voltage drop
uv sync --locked --project skills/kicad-physics
ln -s "$PWD/skills/kicad-physics" ~/.claude/skills/kicad-physics
uv sync --locked --project skills/kicad-spice
ln -s "$PWD/skills/kicad-spice" ~/.claude/skills/kicad-spice

# optional: pictures; needs Blender 5, in the PATH or named by KICAD_RENDER_BLENDER
ln -s "$PWD/skills/kicad-render" ~/.claude/skills/kicad-render

# optional: FreeCAD 26.3, unpacked from its AppImage into dist/freecad, with the add-on inside. Start dist/freecad/AppRun
/path/to/FreeCAD_26.3-Linux-x86_64.AppImage --appimage-extract && mv squashfs-root dist/freecad
ln -s ../../../../skills/freecad/addon/AgentBridge dist/freecad/usr/Mod/
ln -s "$PWD/skills/freecad" ~/.claude/skills/freecad

# optional: the review; it uses the Python of the first one, and pdftotext (poppler-utils) for data sheets
ln -s "$PWD/skills/kicad-review" ~/.claude/skills/kicad-review
```

**3. Switch it on in KiCad**

Start `dist/lovely-kicad/bin/kicad`, open *Preferences > Plugins* and tick:

- **Enable KiCad API**: needed for everything here.
- **Connect coding agents**: optional, for Claude Code. Type `/ide` there and pick KiCad. Your selection then reaches the agent with each
  message, like the selected lines in a code editor. Without it, the agent has to look (`kc selection`).

This KiCad is a development version: **once it has saved a project, older versions can't open it any more.** Work on a copy, or
commit your project to git first. For a project in an older format KiCad asks whether to convert it or to open it read-only.

## Using `kc` yourself

It is made for agents, but it is a plain command:

```bash
kc status                  # what is open, what is unsaved
kc selection               # what is selected
kc describe U1 SCL         # facts about a part or a net
kc show U1                 # zoom to it in your editors
kc look --all              # a picture of the board
kc drc
kc route 'SPI_*'           # plans tracks on a copy: picture and rule check; --apply N puts the plan on the board
kc undo                    # takes back the agent's last edit
```

It lives in `skills/kicad/scripts/kc`. The full list is in [`SKILL.md`](skills/kicad/SKILL.md).

## Where it stands

This is an experiment that works, not a product. Keep your projects in git.

- **Schematics and boards**: looking, editing, undo and checks work, also while you edit yourself. An edit of the agent arrives as a
  single step, or not at all if you have changed the same thing meanwhile ([design](docs/transactions.md)). It hears what you did
  between its edits.
- **Files**: KiCad saves by itself, and loads files again that another program has changed. If you have unsaved edits then, it asks.
- **Routing**: the agent plans on a copy, shows a picture with the result of the rule check, and puts the plan on your board when you agree.
  Single nets and small groups come out well. Differential pairs and equal lengths work, but not always. Many nets laid anew at once can come
  out legal and ugly: look at the picture.
- **Impedance and voltage drop**: checked against exact formulas and independent calculations, on whole boards too. Each number comes with
  its error, typically 2 to 4 %, and with what was assumed. On multilayer boards with a plane under the tracks you can go by them. At
  tight bends, meanders and the edges of planes they are only a rough idea. They are worth no more than the layer data in your board
  file: put in your manufacturer's.
- **Track widths for a current** follow published approximations of the standard's charts, not the standard itself. Leave a margin.
- **Cases**: a check says in words whether a case can be printed, put together and used, plugs and buttons included. It was tried on KiCad's
  demo boards, in the computer only: make a test print, and hold your own cables to the openings.
- **What the agent sees goes to its model.** With a hosted model, that includes your design.

None of this is part of the KiCad project, nor endorsed by it. Please report faults of this version here, not to KiCad.

## What is where

| | |
|---|---|
| [`skills/kicad/`](skills/kicad) | the skill: instructions, references, `kc` |
| [`skills/kicad-physics/`](skills/kicad-physics) | the second one: impedance, crosstalk, voltage drop, a calculator, `kp` |
| [`skills/kicad-spice/`](skills/kicad-spice) | questions to a circuit: simulation with ngspice, `ks` |
| [`skills/kicad-render/`](skills/kicad-render) | pictures of a board, rendered in Blender, `kv` |
| [`skills/freecad/`](skills/freecad) | the third: FreeCAD models and cases around boards, `fc` |
| [`skills/kicad-review/`](skills/kicad-review) | a design review before ordering, `kr` |
| [`build/`](build/README.md) | builds KiCad in a container |
| [`agent-loop/`](agent-loop/README.md) | tests, and KiCad on an invisible display for them |
| [`docs/internals/`](docs/internals/README.md) | how it works inside, for harness builders |
| [`docs/`](docs) | what the API still lacks, designs, how to work on this KiCad |
| [`CODE.md`](CODE.md), [`PLAN.md`](PLAN.md) | how it is made, what comes next |

## License

This repository is under the [MIT license](LICENSE). KiCad and our changes to it are under the GPL, version 3 or later. The board in the pictures is
[StickHub](https://github.com/xl0/kicad-source-mirror/tree/lovely-kicad-2026-12-31-83bc97c545/demos/stickhub) by [Stefan Hamminga](https://rbts.co), one of KiCad's demo projects, under CC BY-NC-SA 4.0; so are
the pictures.
