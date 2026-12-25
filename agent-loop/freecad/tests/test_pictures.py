"""Pictures from the agent's own camera: sides, sections, faces named; the person's camera does not move."""
import os, time
from fcclient import *

fresh("T4")
r = edit("Block with a hole and a fillet", BLOCK + '''
s2 = body.newObject("Sketcher::SketchObject", "HoleSketch")
s2.AttachmentSupport = [(body.Origin.OriginFeatures[3], "")]; s2.MapMode = "FlatFace"
s2.addGeometry(Part.Circle(App.Vector(30, 15, 0), App.Vector(0, 0, 1), 4))
hole = body.newObject("PartDesign::Pocket", "Hole"); hole.Profile = s2; hole.Type = "ThroughAll"; hole.Reversed = True
fil = body.newObject("PartDesign::Fillet", "Fillet"); fil.Base = (hole, ["Edge1", "Edge3"]); fil.Radius = 2
''', new_doc="T4")
check("setup", r["status"] == "ok", r.get("error", ""))
read("Gui.ActiveDocument.ActiveView.viewIsometric(); Gui.SendMsgToActiveView('ViewFit')")
time.sleep(1.5)
CAM = "out['cam'] = Gui.ActiveDocument.ActiveView.getCamera()"
c0 = read(CAM)["out"]["cam"]
for name, side, labels, section in [("iso", "iso", "all", None), ("top", "top", "all", None), ("iso2", "iso2", "all", None),
                                    ("section-x30", "front", (), ("x", 30.0)), ("section-z5", "top", (), ("z", 5.0))]:
    path = os.path.join(OUT, "pictures-%s.png" % name)
    t = time.time()
    r = read("out['r'] = pic.picture(%r, [doc.Body], side=%r, labels=%r, section=%r)" % (path, side, labels, section))
    check("picture %s" % name, os.path.exists(path), "%.2f s, %d labels" % (time.time() - t, len(r["out"]["r"]["labels"])))
check("the person's camera did not move", c0 == read(CAM)["out"]["cam"])
read("App.closeDocument('T4')")
raise SystemExit(summary())
