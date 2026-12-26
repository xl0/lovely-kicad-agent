"""A box with a cavity and four standoffs, built as a person clicks: the cavity's sketch on the box's top face, the
standoffs' sketch on the cavity's floor. Params: wall, gap, corner_r, floor. Used by test_naming.py and naming_v2.py."""

MODEL = '''
case.sheet(doc, "Params", [("wall", 2.2, ""), ("gap", 2.0, ""), ("corner_r", 4.0, ""), ("floor", 2.0, "")])
OX0, OY0, OX1, OY1 = "-Params.gap - Params.wall", "-Params.gap - Params.wall", "60 + Params.gap + Params.wall", "40 + Params.gap + Params.wall"
body = doc.addObject("PartDesign::Body", "Base")
s = case.sketch(body, "Outline", "XY", "0")
case.rect(s, "outer", (OX0, OY0), (OX1, OY1))
shell = case.extrude(body, "Pad", "Shell", s, "12", toward=(0, 0, 1))
corners = [(case.value(doc, x), case.value(doc, y)) for x in (OX0, OX1) for y in (OY0, OY1)]
fil = case.fillet_edges(body, "Corners", shell, case.vertical_edges(shell.Shape, corners), "Params.corner_r")
def face(feat, z):
    return [("Face%d" % (i + 1)) for i, f in enumerate(feat.Shape.Faces)
            if type(f.Surface).__name__ == "Plane" and abs(f.normalAt(0, 0).z - 1) < 1e-9 and abs(f.CenterOfMass.z - z) < 1e-6][0]
s = body.newObject("Sketcher::SketchObject", "Cavity")
s.AttachmentSupport = [(fil, face(fil, 12))]; s.MapMode = "FlatFace"; doc.recompute()
case.rect(s, "inner", ("-Params.gap", "-Params.gap"), ("60 + Params.gap", "40 + Params.gap"))
cav = case.extrude(body, "Pocket", "CavityPocket", s, "12 - Params.floor", toward=(0, 0, -1))
s = body.newObject("Sketcher::SketchObject", "Standoffs")
s.AttachmentSupport = [(cav, face(cav, case.value(doc, "Params.floor")))]; s.MapMode = "FlatFace"; doc.recompute()
for i, (x, y) in enumerate(((4, 4), (56, 4), (56, 36), (4, 36))):
    case.circle(s, "so%d" % i, (str(x), str(y)), "6")
case.extrude(body, "Pad", "StandoffPads", s, "4", toward=(0, 0, 1))
'''
CHANGES = ({"Params.corner_r": 6.0}, {"Params.wall": 1.6})
"""corner_r 6 with wall 1.6: the cavity breaks through the rounded corners. The floor face is cut a little there, its
name goes from generated to modified (#..;:H..,F -> #..;:M;CUT;:H..:7,F), and FreeCAD 26.3 no longer finds it."""
