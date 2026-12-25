"""What the person selected, in words; the agent points at things; sketches that hang on faces are found, and moved
to a plane only when asked (lib.to_plane keeps them where they are)."""
import time
from fcclient import *

fresh("T3")
r = edit("Block with a hole", BLOCK + '''
s2 = body.newObject("Sketcher::SketchObject", "HoleSketch")
s2.AttachmentSupport = [(pad, "Face6")]; s2.MapMode = "FlatFace"          # on the top face, as a person clicks it
s2.addGeometry(Part.Circle(App.Vector(30, 15, 0), App.Vector(0, 0, 1), 4))
s2.addConstraint(Sketcher.Constraint("Diameter", 0, 8)); s2.renameConstraint(0, "hole_d")
s2.addConstraint(Sketcher.Constraint("DistanceX", -1, 1, 0, 3, 30)); s2.addConstraint(Sketcher.Constraint("DistanceY", -1, 1, 0, 3, 15))
hole = body.newObject("PartDesign::Pocket", "Hole"); hole.Profile = s2; hole.Type = "ThroughAll"
s2.Visibility = False                                              # as the GUI command leaves it
''', new_doc="T3")
check("setup", r["status"] == "ok", r.get("error", ""))
read("v = Gui.ActiveDocument.ActiveView; v.viewIsometric(); v.fitAll(); Gui.Selection.clearSelection()")
time.sleep(0.5)
at = lambda p: read("out['p'] = lib.screen(%r)" % (p,))["out"]["p"]
click(at((10, 8, 10)))
time.sleep(0.4)
s = read("out['s'] = lib.selection()")["out"]["s"]
check("a click on the top face", any("flat face, normal (0.00, 0.00, 1.00)" in l for l in s), s)
xdo("keydown", "ctrl"); click(at((30 - 4 * 0.7071, 15 + 4 * 0.7071, 5))); click(at((0, 15, 10))); xdo("keyup", "ctrl")
time.sleep(0.4)
s = read("out['s'] = lib.selection()")["out"]["s"]
for l in s:
    print("   ", l)
check("the hole's wall, as a hole with its radius and the feature that made it", any("hole: cylinder d=8.00" in l and "10.00 deep" in l and "made by Hole" in l for l in s))
check("an edge", any("straight edge" in l for l in s))
read("Gui.Selection.clearSelection()")
click(tree_item("HoleSketch"))
time.sleep(0.3)
s = read("out['s'] = lib.selection()")["out"]["s"]
check("a sketch selected in the tree, with its named dimensions", any("hole_d=8.0" in l for l in s), s)
r = read("names = [f'Face{i+1}' for i, f in enumerate(doc.Body.Shape.Faces) if type(f.Surface).__name__ == 'Cylinder']\nlib.point('Body.' + names[0], 'this hole?')")
time.sleep(0.5)
shot("selection-agent-points.png")
s = read("out['s'] = lib.selection()")["out"]["s"]
check("the agent points: the face is selected for the person", s and "hole" in s[0], s)

a = read("out['a'] = lib.attachments(doc)")["out"]["a"]
check("audit: the hole's sketch hangs on a face of the Pad", any(n == "HoleSketch" and "Face6" in l for n, l in a), a)
v0 = read("out['v'] = doc.Body.Shape.Volume")["out"]["v"]
r = edit("HoleSketch on the XY plane, at the pad's top", "out['plane'] = lib.to_plane(doc.HoleSketch, 'Pad.Length')")
v1 = read("out['v'] = doc.Body.Shape.Volume; out['a'] = lib.attachments(doc)")["out"]
check("to_plane keeps it where it was (same volume), and the audit is clean", r["status"] == "ok" and abs(v1["v"] - v0) < 1e-6 and not v1["a"], (r.get("error"), v0, v1))
r = edit("Pad 20", "doc.Pad.Length = 20")
r2 = read("out['z'] = doc.HoleSketch.Placement.Base.z; out['v'] = doc.Body.Shape.Volume")["out"]
check("with the formula offset the sketch follows the pad's top", r["status"] == "ok" and abs(r2["z"] - 20) < 1e-6, r2)
read("App.closeDocument('T3')")
raise SystemExit(summary())
