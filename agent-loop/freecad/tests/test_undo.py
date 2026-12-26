"""One edit = one undo step, all or nothing; what the person did meanwhile is noticed; the agent's own undo."""
import time
from fcclient import *

fresh("T2")
r = edit("Make block", BLOCK, new_doc="T2")
check("setup", r["status"] == "ok", r.get("error", ""))
seq = r["seq"]
FP = "out['fp'] = lib.fingerprint(doc); out['undo'] = list(doc.UndoNames); out['redo'] = list(doc.RedoNames)"
s0 = read(FP)["out"]

r = edit("Wider, taller, chamfer", '''
doc.Sketch.setDatum('width', App.Units.Quantity('60 mm'))
doc.Pad.Length = 25
ch = doc.Body.newObject('PartDesign::Chamfer', 'Chamfer'); ch.Base = (doc.Pad, ['Edge1']); ch.Size = 2
''', since=seq)
s1 = read(FP)["out"]
check("several changes are one undo step", r["status"] == "ok" and s1["undo"][0] == "Wider, taller, chamfer" and len(s1["undo"]) == len(s0["undo"]) + 1, s1["undo"][:3])
read("doc.undo(); doc.recompute()")
s2 = read(FP)["out"]
check("one undo restores everything", s2["fp"] == s0["fp"], fpdiff(s0["fp"], s2["fp"]))
read("doc.redo(); doc.recompute()")
s3 = read(FP)["out"]
check("redo brings it back", s3["fp"] == s1["fp"], fpdiff(s1["fp"], s3["fp"]))

r = edit("Half and then fail", '''
doc.Pad.Length = 40
doc.Body.newObject('PartDesign::Fillet', 'Fillet').Base = (doc.Chamfer, ['Edge2'])
raise ValueError("agent's mistake")
''')
s4 = read(FP)["out"]
check("an exception halfway leaves the document as it was", r["status"] == "failed" and s4["fp"] == s3["fp"] and s4["undo"] == s3["undo"] and s4["redo"] == s3["redo"], r.get("error"))

r = edit("Pocket from nowhere", '''
s = doc.Body.newObject('Sketcher::SketchObject', 'Bad')
s.AttachmentSupport = [(doc.Body.Origin.OriginFeatures[3], '')]; s.MapMode = 'FlatFace'
s.AttachmentOffset = App.Placement(App.Vector(0, 0, 100), App.Rotation())
s.addGeometry(Part.Circle(App.Vector(500, 500, 0), App.Vector(0, 0, 1), 3))
p = doc.Body.newObject('PartDesign::Pocket', 'BadPocket'); p.Profile = s; p.Length = 5
''')
check("a pocket that removes nothing is no error to FreeCAD (checks must be geometric)", r["status"] == "ok")
read("doc.undo(); doc.recompute()")
r = edit("Pocket of zero depth", "p = doc.Body.newObject('PartDesign::Pocket', 'Pocket0'); p.Profile = doc.Pad.Profile; p.Length = 0")
s5 = read(FP)["out"]
check("an edit that breaks a feature is dropped", r["status"] == "failed" and s5["fp"] == s3["fp"] and s5["undo"] == s3["undo"], r.get("error"))
r = edit("Same, errors allowed", "p = doc.Body.newObject('PartDesign::Pocket', 'Pocket0'); p.Profile = doc.Pad.Profile; p.Length = 0", allow_errors=True)
check("with allow_errors the broken feature stays and is reported", r["status"] == "ok" and r["errors"], r.get("errors"))
read("doc.undo(); doc.recompute()")

r = edit("Sheet cell", "sh = doc.addObject('Spreadsheet::Sheet', 'Params'); sh.set('B1', '7'); sh.setAlias('B1', 'k')")
r = edit("Sheet cell changed", "doc.Params.set('B1', '9')")
check("a spreadsheet change is a step and stays", r["status"] == "ok" and read("doc.recompute(); out['k'] = float(doc.Params.k)")["out"]["k"] == 9)
read("doc.undo(); doc.undo(); doc.recompute()")

s6 = read(FP)["out"]
r = edit("Pad 25 with set_if", "out['changed'] = lib.set_if(doc.Pad, 'Length', 25)")
s7 = read(FP)["out"]
check("lib.set_if leaves an equal value alone: no step, the redo list stays", r["out"]["changed"] is False and s7["undo"] == s6["undo"] and s7["redo"] == s6["redo"], (s7["undo"][:1], s7["redo"][:1]))

r = read("out['len'] = doc.Pad.Length.Value")
seq = r["seq"]
person("doc.openTransaction('Pad length'); doc.Pad.Length = 33; doc.commitTransaction(); doc.recompute()")
time.sleep(0.5)
r = edit("Pad + 5", "doc.Pad.Length = %s + 5" % r["out"]["len"], since=seq, relies_on=["Pad"])
check("an edit relying on the Pad is refused after the person changed it", r["status"] == "changed", [(e["who"], e["kind"], e["obj"], e["detail"]) for e in r.get("events", [])][:5])
r = edit("Chamfer 1.5", "doc.Chamfer.Size = 1.5", since=seq, relies_on=["Chamfer"])
check("an edit of something else goes through and says what the person did", r["status"] == "ok" and r["others_since"],
      sorted({(e["kind"], e["obj"], e["detail"]) for e in r.get("others_since", [])}))
seq = r["seq"]
xdo("mousemove", 900, 500); xdo("click", 1); xdo("key", "ctrl+z")
time.sleep(1)
r = call({"op": "events", "since": seq})
check("the person's ctrl+z is their undo of the agent's step", any(e["kind"] == "undo" and e["who"] == "person" for e in r["events"]),
      [(e["who"], e["kind"], e["detail"]) for e in r["events"] if e["kind"] == "undo"])
r3 = edit("Pad 20", "doc.Pad.Length = 20", since=r["seq"])
r5 = call({"op": "undo", "message": "Pad 20", "since": r3["seq"]})
check("the agent undoes its own last step", r5["status"] == "ok", r5)
r6 = edit("Pad 21", "doc.Pad.Length = 21")
person("doc.openTransaction('Rename'); doc.Pad.Label = 'Base'; doc.commitTransaction()")
time.sleep(0.5)
r7 = call({"op": "undo", "message": "Pad 21", "since": r6["seq"]})
check("the agent's undo is refused once the person's step came after", r7["status"] == "refused", r7.get("why"))
read("App.closeDocument('T2')")
raise SystemExit(summary())
