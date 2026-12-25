"""A case where READY is the right answer, so that READY means something: royalblue54L_feather with openings for its
USB-C and JST sockets (sizes from the standard and JST's sheets), windows over its LEDs, printed plungers for its two
buttons (a finger can't reach a button 8 mm down a 6 mm window), the gap that keeps the lip off the standoffs. Its pin
headers and Tag-Connect are "do not populate" in KiCad, so the case leaves them out; the lid is as high as the tallest
part needs (J4, by its 3D model), not 10 mm over a part without a model.
fc check must say READY, exit 0, and the plugs, modelled, must meet nothing. Pictures: ready-closed, -open, -plugs."""
import os, subprocess
from fcclient import *

EX = "exec(open(%r).read())\n" % os.path.join(SKILL, "references", "case_example.py")
fresh("Ready")
r = edit("Case", EX + "out['said'] = build(doc, %r, openings=['J3', 'J4', 'J5'], windows=['D1', 'D3'], plungers=['SW1', 'SW2'])\n"
         % os.path.join(BOARDS, "feather", "v1") + cells({"Params.gap": 2.5}), new_doc="Ready")
check("built", r["status"] == "ok", r.get("error", ""))
said = r.get("out", {}).get("said", [])
top = read("out['t'] = float(doc.Params.top_space)")["out"]["t"]
check("the build says which part sets the lid's height: J4 by its 3D model; the lid is lower than the 13 mm a 10 mm guess gave",
      any("lid's height is set by J4" in l and "3D model" in l for l in said) and top < 10, (top, [l for l in said if "height" in l]))
BODIES = ["Base", "Lid", "PlungerSW1", "PlungerSW2"]
p = subprocess.run([os.path.join(SKILL, "scripts", "fc"), "-d", "Ready", "check", *BODIES, "--flip", "Lid", "--verbose"],
                   capture_output=True, text=True, timeout=900)
print(p.stdout)
check("fc check says READY and ends with 0; the buttons are pressed through their plungers",
      p.returncode == 0 and p.stdout.startswith("READY") and "SW1 (button) is pressed through PlungerSW1" in p.stdout, p.stdout[:400])
SHOWN = "[doc.Base, doc.Lid, doc.PlungerSW1, doc.PlungerSW2, doc.BoardModel]"
for v, objs, side in (("closed", SHOWN, "iso2"), ("open", "[doc.Base, doc.PlungerSW1, doc.PlungerSW2, doc.BoardModel]", "iso2")):
    read("pic.picture(%r, %s, side=%r, size=(1300, 950), title=%r, colors={'PlungerSW1': (0.85, 0.3, 0.25), 'PlungerSW2': (0.85, 0.3, 0.25), 'Base': (0.62, 0.70, 0.80), 'Lid': (0.30, 0.55, 0.30), 'BoardModel': (0.20, 0.45, 0.25)})"
         % (os.path.join(OUT, "ready-%s.png" % v), objs, side, "feather case: %s (red: the printed button plungers)" % v))
r = read(PLUG_BOXES + "pic.picture(%r, dict([(o.Label, o.Shape) for o in %s] + "
         "[('plug ' + k, v) for k, v in plugs.items()]), side=(1, -0.9, -0.75), size=(1300, 950), "
         "colors={'plug J3': (0.15, 0.15, 0.18), 'plug J4': (0.95, 0.95, 0.9), 'plug J5': (0.95, 0.95, 0.9), "
         "'PlungerSW1': (0.85, 0.3, 0.25), 'PlungerSW2': (0.85, 0.3, 0.25), 'Base': (0.62, 0.70, 0.80), 'Lid': (0.30, 0.55, 0.30), 'BoardModel': (0.20, 0.45, 0.25)}, "
         "title='feather case: USB-C, JST PH and SH plugs in place (as big as the standard and JST allow)')\n"
         "out['clear'] = {k: round(sum(getattr(doc, n).Shape.common(v).Volume for n in %r), 3) for k, v in plugs.items()}"
         % (os.path.join(OUT, "ready-plugs.png"), SHOWN, BODIES))
check("the plugs in the picture meet nothing of the case", all(v == 0 for v in r["out"]["clear"].values()), r["out"]["clear"])
raise SystemExit(summary())
