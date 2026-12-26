"""One check for each fault a reviewer found; each failed on the code before it was fixed (round 3: the old answers had
no such words, by reading, not run).
B1 an edit that loses much of a body says so; B2 fc check on a document that is no case, and with a wrong name;
B3 the selection of a hole says its true depth, and which feature made a face and the formula behind it (on a side
face also the pad's Length); B4 status
marks the active document, the agent's undo after the person's own undo says what happened, "touched" leaves out the
bookkeeping. A2 an opening that fits the socket but not the plug is a problem; A3 a lid pillar through a part is
named and fc check ends with 1. R3 buttons a finger can't reach through their windows are one doubt with the remedies,
a window that misses its button is a problem, a thin wall says which opening it is at."""
import json, os, subprocess, time
from fcclient import *

FC = [os.path.join(SKILL, "scripts", "fc")]


def fc(*a, stdin=None):
    p = subprocess.run(FC + list(a), input=stdin, capture_output=True, text=True, timeout=600)
    return p.returncode, p.stdout + p.stderr


BRACKET = '''
case.sheet(doc, "Params", [("thick", 5.0, "plate"), ("leg_h", 30.0, ""), ("leg_w", 5.0, ""), ("hole_d", 6.0, "")])
body = doc.addObject("PartDesign::Body", "Bracket")
s = case.sketch(body, "Plate", "XY", "0")
case.rect(s, "plate", ("0", "0"), ("60", "40"))
case.extrude(body, "Pad", "PlatePad", s, "Params.thick", toward=(0, 0, 1))
s = case.sketch(body, "LegV", "YZ", "0")
case.rect(s, "leg", ("0", "Params.thick"), ("40", "Params.leg_h"))
leg = case.extrude(body, "Pad", "LegVPad", s, "Params.leg_w", toward=(1, 0, 0))
s = case.sketch(body, "HolesH", "XY", "Params.thick")
case.circle(s, "h1", ("30", "20"), "Params.hole_d")
case.circle(s, "h2", ("50", "20"), "Params.hole_d")
case.extrude(body, "Pocket", "HolesHCut", s, None, toward=(0, 0, -1), through=True)
for o in (doc.Plate, doc.LegV, doc.HolesH):
    o.Visibility = False
'''

fresh("Bracket")
r = edit("Bracket", BRACKET, new_doc="Bracket")
check("bracket built", r["status"] == "ok", r.get("error", ""))
check("B4: 'touched' leaves out origins, planes and axes", r["status"] == "ok" and not any(x.startswith(("XY_", "X_Axis", "Origin")) for x in r["touched"].get("made", [])), r.get("touched"))

r = edit("hole_d 500", cells({"Params.hole_d": 500}))
check("B1: an edit that loses most of a body says so", r["status"] == "ok" and any("lost" in w and "Bracket" in w for w in r.get("warnings", [])), (r.get("bodies"), r.get("warnings")))
read("doc.undo(); doc.recompute()")

code, o = fc("check", "Bracket", "--verbose")
check("B2: fc check on a document that is no case: the general checks, and what needs a board; not READY outright",
      code in (0, 1) and "prints" in o and "not checked" in o and "no board" in o and not o.startswith("READY"), o[-400:])
code, o = fc("check", "Brakcet")
check("B2: a wrong body name: one line", code == 2 and o.strip().count("\n") == 0 and "Bracket" in o, o)

read("v = Gui.ActiveDocument.ActiveView; v.viewIsometric(); v.fitAll(); Gui.Selection.clearSelection()")
r = read('''
names = [i + 1 for i, f in enumerate(doc.Bracket.Shape.Faces) if type(f.Surface).__name__ == "Cylinder" and abs(f.Surface.Center.x - 30) < 1e-6]
Gui.Selection.addSelection(doc.Name, "Bracket", "Face%d" % names[0])
legface = [i + 1 for i, f in enumerate(doc.Bracket.Shape.Faces) if type(f.Surface).__name__ == "Plane" and abs(f.normalAt(0, 0).x - 1) < 1e-6 and abs(f.CenterOfMass.x - 5) < 1e-6]
Gui.Selection.addSelection(doc.Name, "Bracket", "Face%d" % legface[0])
out["s"] = lib.selection()
''')["out"]["s"]
for l in r:
    print("   ", l)
check("B3: a hole's true depth (the plate, 5 mm), not its box's diagonal", any("hole" in l and "5.00 deep" in l for l in r), r)
check("B3: the leg's face: made by LegVPad, last changed by HolesHCut, and the formula behind it", any("made by LegVPad" in l and "Params.leg_w" in l for l in r), r)
r = read('''
Gui.Selection.clearSelection()
side = [i + 1 for i, f in enumerate(doc.Bracket.Shape.Faces) if type(f.Surface).__name__ == "Plane" and abs(f.normalAt(0, 0).x - 1) < 1e-6 and abs(f.CenterOfMass.x - 60) < 1e-6]
Gui.Selection.addSelection(doc.Name, "Bracket", "Face%d" % side[0])
out["s"] = lib.selection()
''')["out"]["s"]
check("D: a side face whose height the pad's Length sets: PlatePad.Length = Params.thick is named", any("PlatePad.Length" in l and "Params.thick" in l for l in r), r)

code, o = fc("status")
check("B4: status marks the active document", "Bracket [active]" in o, o)
r = edit("thick 6", cells({"Params.thick": 6}))
seq = r["seq"]
xdo("mousemove", 900, 520); xdo("click", 1); xdo("key", "ctrl+z")
time.sleep(1)
r = call({"op": "undo", "message": "thick 6", "since": seq})
check("B4: after the person's own undo the agent is told it is already undone", r["status"] == "refused" and "already undone" in r.get("why", ""), r)

# A2 and A3 on the feather and cm5 cases
EX = "exec(open(%r).read())\n" % os.path.join(SKILL, "references", "case_example.py")
fresh("Feather")
edit("Case", EX + "build(doc, %r, openings=['J3', 'J4', 'J5'])\n" % os.path.join(BOARDS, "feather", "v1") + cells({"Params.gap": 2.5}), new_doc="Feather")
read(cells({"Board.J3_pw": 0, "Board.J3_ph": 0}))         # the opening as it was before: as big as the socket only
v = read("out['v'] = checks.verdict(doc, ['Base', 'Lid'], flip=('Lid',))", limit=600)["out"]["v"]
check("A2: an opening that fits the socket but not the USB-C plug, its face inside the wall: a problem, in words",
      any("J3" in p and "does not pass" in p for p in v["problems"]), v["problems"])
fresh("Cm5")
edit("Case", EX + "build(doc, %r)" % os.path.join(BOARDS, "cm5", "v1"), new_doc="Cm5")
r = edit("A pillar at M702 anyway", '''
s = case.sketch(doc.Lid, "Forced", "XY", "Board.thick + Params.top_space")
x, y = [(h["x"], h["y"]) for h in __import__("json").loads(doc.BoardModel.Facts)["holes"] if h["ref"] == "M702"][0]
case.circle(s, "forced", (str(x), str(y)), "6.9")
case.extrude(doc.Lid, "Pad", "ForcedPillar", s, "Params.top_space", toward=(0, 0, -1))
''')
code, o = fc("check", "Base", "Lid", "--flip", "Lid")
check("A3: a lid pillar through the M.2 standoff is named, with the place, and fc check ends with 1",
      code == 1 and any("Lid cuts into" in l and "M702" in l for l in o.splitlines()), o[:600])

# round 3: buttons behind windows, a window that misses, a thin skin named by its opening
fresh("Buttons")
edit("Case", EX + "build(doc, %r, openings=['J3', 'J4', 'J5'], windows=['D1', 'D3', 'SW1', 'SW2'])\n" % os.path.join(BOARDS, "feather", "v1")
     + cells({"Params.gap": 2.5}), new_doc="Buttons")
code, o = fc("check", "Base", "Lid", "--flip", "Lid")
check("R3: buttons 8 mm down a 6 mm window: one doubt for both, only a pen, with the remedies; no problem",
      code == 0 and any("2 buttons a finger can't reach" in l and "pen" in l and "plunger" in l for l in o.splitlines()), o[:600])
code, o = fc("check", "Base", "Lid", "--flip", "Lid", "--verbose")
check("R3: --verbose says how deep and through what, and the reasoning", any("SW1 (button):" in l and "mm below the lid's top" in l
      and "16 mm ball" in l for l in o.splitlines()), o[:800])
read(cells({"Board.SW1_box_x0": read("out['v'] = float(doc.Board.SW1_box_x0)")["out"]["v"] + 8,
            "Board.SW1_box_x1": read("out['v'] = float(doc.Board.SW1_box_x1)")["out"]["v"] + 8}))
code, o = fc("check", "Base", "Lid", "--flip", "Lid")
check("R3: a window that misses its button: a problem, with by how much", code == 1 and any("problem" in l and "SW1" in l and "misses it by" in l
      for l in o.splitlines()), o[:600])
fresh("Ecc83")
edit("Case", EX + "build(doc, %r)" % os.path.join(BOARDS, "ecc83", "v1"), new_doc="Ecc83")
code, o = fc("check", "Base", "Lid", "--flip", "Lid")
check("R3: ecc83's thin skin is named by the opening it is at", any("problem" in l and "thinner" in l and "at P4's opening" in l
      for l in o.splitlines()), o[:600])
raise SystemExit(summary())
