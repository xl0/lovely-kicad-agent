"""Does this FreeCAD keep a sketch on a face whose name changes with the topology? Exit 0: it does (the rule "sketches
on planes, not on faces" of references/modelling.md may be relaxed); exit 1: it loses it, as 26.3 does
("AttachEngine3D: subshape not found CavityPocket.?Face..."). Meant for a FreeCAD with the V2 topological naming
(upstream pull request 31040) once it is released."""
from fcclient import *
from naming_model import MODEL, CHANGES

fresh("V2")
r = edit("model", MODEL, new_doc="V2")
assert r["status"] == "ok", r
for ch in CHANGES:
    read(cells(ch))
err = read("out['e'] = {o.Name: o.getStatusString() for o in doc.Objects if 'Invalid' in o.State}; out['v'] = '.'.join(App.Version()[:3])")["out"]
print("FreeCAD %s: %s" % (err["v"], err["e"] or "the standoffs' sketch kept its face"))
raise SystemExit(1 if err["e"] else 0)
