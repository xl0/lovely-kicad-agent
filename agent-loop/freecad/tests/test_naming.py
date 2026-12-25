"""Faces that lose their names: the model of naming_model.py, built as a person clicks. The breach that changes the
names is caught by the checks; the audit names the sketches that hang on faces; moved to planes (lib.to_plane, with
formula offsets) the same changes no longer break anything."""
from fcclient import *
from naming_model import MODEL, CHANGES

fresh("N1")
r = edit("model", MODEL, new_doc="N1")
check("setup", r["status"] == "ok", r.get("error", ""))
a = read("out['a'] = [n for n, _ in lib.attachments(doc)]")["out"]["a"]
check("the audit names both sketches that hang on faces", sorted(a) == ["Cavity", "Standoffs"], a)

r = edit("corner r6", cells(CHANGES[0]))
r = edit("wall 1.6", cells(CHANGES[1]))
check("26.3: the edit that loses the floor's name is refused as a whole", r["status"] == "failed" and "subshape not found" in r["error"], r.get("error", "")[:200])
r = edit("wall 1.6, errors allowed", cells(CHANGES[1]), allow_errors=True)
w = read("out['w'] = checks.walls('Base', 0.8, doc)")["out"]["w"]
check("the checks see the breached corners (walls thinner than 0.8 mm)", w and w["thin"], w)
read("doc.undo(); doc.undo(); doc.recompute()")

r = edit("Sketches onto planes", "out['p'] = [lib.to_plane(doc.Cavity, '12'), lib.to_plane(doc.Standoffs, 'Params.floor')]")
check("to_plane, asked for", r["status"] == "ok" and not read("out['a'] = lib.attachments(doc)")["out"]["a"], r.get("error", ""))
r = edit("corner r6", cells(CHANGES[0]))
r = edit("wall 1.6", cells(CHANGES[1]))
check("on planes the same changes break nothing", r["status"] == "ok", r.get("error", "")[:200])
w = read("out['w'] = checks.walls('Base', 0.8, doc)")["out"]["w"]
check("the breach is still a breach, and the checks say so", w and w["thin"], w["thin"][:2])
read("App.closeDocument('N1')")
raise SystemExit(summary())
