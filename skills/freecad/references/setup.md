# Setup

`scripts/fc` needs Python 3 and nothing else. FreeCAD needs the add-on, once:

    fc install --freecad /path/to/FreeCAD_26.3-Linux-x86_64.AppImage     # or bin/freecad of an install; or set FREECAD

It asks that FreeCAD where it keeps user add-ons (26.3: `~/.local/share/FreeCAD/v26-3/Mod`, a directory per release)
and links `addon/AgentBridge` there. FreeCAD loads it at its next start; after a new FreeCAD release, `fc install`
again. To take it out: remove the link `AgentBridge` in that directory.

The add-on opens a Unix socket, `${TMPDIR:-/tmp}/freecad-agent/<pid>.sock` (mode 600; `FC_AGENT_SOCK` to choose
another). `fc` finds every FreeCAD that answers there; an agent in a sandbox needs that directory and the same `TMPDIR`
as the FreeCAD.

`fc start` (a FreeCAD nobody watches) needs `xvfb-run` (package `xvfb`): FreeCAD's renderer needs an X display, and
Qt's "offscreen" platform crashes it.

`fc board` needs the kicad skill beside this one (`../kicad`, or set `KC` to its `kc`).

FreeCAD itself: the official AppImage of the release, checked against the sha256 GitHub publishes for it. Or unpacked, all of it
in one directory, the add-on inside instead of `fc install`, nothing in the user's directories: in this skill's repository

    /path/to/FreeCAD_26.3-Linux-x86_64.AppImage --appimage-extract && mv squashfs-root dist/freecad
    ln -s ../../../../skills/freecad/addon/AgentBridge dist/freecad/usr/Mod/

The person starts `dist/freecad/AppRun`; `fc start` finds it there.

## When the next FreeCAD comes

`agent-loop/freecad/tests/naming_v2.py` tries in a minute whether that FreeCAD keeps a sketch on a face whose name
changes with the topology (26.3 does not; upstream's V2 topological naming, pull request 31040, is meant to). If it
passes, the rule "sketches on planes, not on faces" of SKILL.md and modelling.md may be relaxed to a recommendation.

## Settings for a person coming from Inventor

Recommend these, and set them only when the person agrees (Edit > Preferences, or in `fc read` with
`App.ParamGet(...)`; most take effect for new views or after a restart). Each was tried in FreeCAD 26.3
(`agent-loop/freecad/tests/test_settings.py`).

| What | Where (Preferences) | Parameter | Why |
|---|---|---|---|
| Navigation style **Revit** | Display > Navigation | `View/NavigationStyle = Gui::RevitNavigationStyle` | middle drag pans, Shift + middle drag orbits, wheel zooms: Inventor's mouse. (FreeCAD's "OpenInventor" style is Coin's viewer, not Autodesk's) |
| Orbit style Turntable | Display > Navigation | `View/OrbitStyle = 0` | close to Inventor's constrained orbit: z stays up |
| Wheel direction | Display > Navigation | `View/InvertZoom` | out of the box the wheel forward zooms in (tried); flip it if they are used to the other way. Zoom at the cursor is on |
| Undo steps 100 | General > Document | `Document/MaxUndoSize = 100` | 20 by default; agent edits use them up (tried: 31 edits, 31 steps kept) |

Parameters are under `User parameter:BaseApp/Preferences/`. Not recommended: "Activate overlay panels" off
(`DockWindows/ActivateOverlay`) does not move 26.3's task panel out of the 3D view (tried); it stays at the view's right.
Left as they are: units "Standard (mm, kg, s, degree)" (the default, as an Inventor mm template), auto-constraints and
"ask for value after creating a dimension" in the Sketcher (on by default, as in Inventor), the navigation cube (FreeCAD's
ViewCube).
