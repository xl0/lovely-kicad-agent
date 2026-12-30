# Setting up

Python 3.10 or newer, nothing to install for it. Blender is looked for in this order; nothing is downloaded:

| | |
|---|---|
| `KICAD_RENDER_BLENDER` | the program, or the folder it is in. If it is set and wrong, that is an error: no other one is taken |
| `PATH` | `blender` |

**Getting it**, once the person agreed: https://www.blender.org/download/, 400 MB. Linux: unpack the archive anywhere, no root needed, then
`export KICAD_RENDER_BLENDER=/that/folder/blender`. macOS: the app, `/Applications/Blender.app/Contents/MacOS/Blender`. A Blender in a sandbox (snap, flatpak) may not be allowed to read
the temporary folder and this skill's: set `TMPDIR` to a folder in your home, or take the archive.
Tried with Blender 5.3; an older one than 5 gets a warning. It runs without a window and with factory settings: the person's own Blender settings are neither read nor changed.

**Graphics card**: what Cycles offers, the first of OptiX, CUDA (NVIDIA), HIP (AMD), oneAPI (Intel), Metal (Apple). Tried on NVIDIA only. The very first run on a machine can take minutes:
Blender compiles its programs for the card. Without a card it stops and says so. `--cpu` renders on all processors: minutes for a trial, far longer for a final. Ask before you do that to
somebody's machine. A laptop gets hot: one `kv` at a time.

| | |
|---|---|
| `KICAD_KC` | the kicad skill's `kc`, if that skill is not beside this one |
| `KICAD_RENDER_PYTHON` | another Python |

Pictures without `-o`, and the GLB of the board as it was last, are in `kicad-render/` in the temporary folder.

**A ready GLB** (`-p FILE.glb`): from `kc export glb`, or from any KiCad 9 or later:

    kicad-cli pcb export glb --subst-models --include-tracks --include-pads --include-zones --include-silkscreen --include-soldermask -o board.glb board.kicad_pcb

A stock KiCad writes every face on its own, some 100 000 of them, which Blender takes minutes to load. `kv` joins them first, by itself.
From a file it can't know the finish, what isn't populated, or which 3D models were missing. If the board beside it was written after it, it warns: OLD GLB.
