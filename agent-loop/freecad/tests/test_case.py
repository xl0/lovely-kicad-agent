"""A case for KiCad's pic_programmer demo from the example recipe and the case helpers; the checks; pictures; the
board changes in KiCad (J1 10 mm up, P102 10 mm right: boards.sh made v2) and one edit brings it in. Then the same
recipe on another board (royalblue54L_feather). Pictures in /out/case-*.png: look at them."""
import json, os, time
from fcclient import *

EX = "exec(open(%r).read())\n" % os.path.join(SKILL, "references", "case_example.py")
PIC = os.path.join(BOARDS, "pic")


def look(tag, doc="Case"):
    shots = [("iso-open", "[doc.Base, doc.BoardModel]", "iso", None, ()), ("closed-back", "[doc.Base, doc.Lid, doc.BoardModel]", "iso2", None, ()),
             ("left", "[doc.Base, doc.Lid, doc.BoardModel]", "left", None, ()), ("lid-below", "[doc.Lid]", (-1, 1, 1), None, ()),
             ("section-z", "[doc.Base, doc.Lid, doc.BoardModel]", "top", ("z", -1.0), ())]
    for name, objs, side, section, tr in shots:
        read("out['r'] = pic.picture(%r, %s, side=%r, section=%r, transparent=%r, size=(1300, 950), title=%r)"
             % (os.path.join(OUT, "case-%s-%s.png" % (tag, name)), objs, side, section, tr, "%s: %s" % (tag, name)), wait=300)


def verdict(tag, flip=("Lid",)):
    r = read("out['r'] = checks.report(doc, ['Base', 'Lid'], flip=%r)" % (flip,), wait=600, timeout=900, limit=600)["out"]["r"]
    json.dump(r, open(os.path.join(OUT, "case-%s-checks.json" % tag), "w"), indent=1)
    b = r["bodies"]
    check("%s: base and lid one valid solid each" % tag, all(v["valid"] and v["solids"] == 1 and not v["errors"] for v in b.values()), b)
    check("%s: no interference with the board's parts" % tag, not any(r["interference"].values()), r["interference"])
    check("%s: base and lid apart" % tag, not any(r["overlaps"].values()), r["overlaps"])
    check("%s: openings clear" % tag, not r["openings_blocked"], r["openings_blocked"])
    check("%s: walls nowhere thinner than 0.8 mm" % tag, not any(w["thin"] for w in r["walls"].values()), {k: w["thin"][:3] for k, w in r["walls"].items()})
    check("%s: no overhang over 45 degrees in print position" % tag, not any(r["overhangs"].values()), r["overhangs"])
    return r


fresh("Case")
t = time.time()
r = edit("Case around the board", EX + "build(doc, %r, windows=['P3'])" % os.path.join(PIC, "v1"), new_doc="Case")
check("the example builds a case for pic_programmer, one undo step", r["status"] == "ok", r.get("error") or "%.1f s" % (time.time() - t))
if r["status"] != "ok":
    raise SystemExit(summary())
read("Gui.ActiveDocument.ActiveView.viewIsometric(); Gui.SendMsgToActiveView('ViewFit')")
a = read("out['a'] = lib.attachments(doc)")["out"]["a"]
check("every sketch on a plane (audit clean)", not a, a)
verdict("pic")
look("pic")

# what an edit costs beside FreeCAD's own recompute
r1 = read("import time\ndoc.Params.set(doc.Params.getCellFromAlias('wall'), '2.5')\nt = time.perf_counter(); doc.recompute(); out['ms'] = (time.perf_counter() - t) * 1000")
r2 = edit("Wall 2.2", "doc.Params.set(doc.Params.getCellFromAlias('wall'), '2.2')")
check("an edit costs about its recompute (the trial's bridge: 4-8 s for a 0.6 s recompute)", r2["status"] == "ok" and r2["ms"] < r1["out"]["ms"] * 1.5 + 300,
      "recompute %.0f ms, edit %.0f ms" % (r1["out"]["ms"], r2["ms"]))

# the board changes in KiCad: one edit brings it in
t = time.time()
r = edit("Board from KiCad: J1 10 mm up, P102 10 mm right", "case.board(doc, %r, boxes=['P3'])" % os.path.join(PIC, "v2"))
check("one edit brings the changed board in", r["status"] == "ok", r.get("error") or "%.1f s" % (time.time() - t))
h = read('''
B = doc.Board
out['h2'] = (float(B.h2x), float(B.h2y))
out['screws'] = checks.screws(doc, 'Base', 'Lid', checks.facts(doc)[0])
''')["out"]
check("standoff, pilot and lid screw hole at the moved hole, all holes followed", h["h2"][0] == 168.75 and all(l == "fine" for l, _ in h["screws"]), h)
verdict("pic-v2")
look("pic-v2")
call({"op": "save", "path": os.path.join(OUT, "case-pic-v2.FCStd"), "asked": True})

# the same recipe on another board
fresh("Feather")
r = edit("Case around the board", EX + "build(doc, %r, openings=['J3', 'J4', 'J5'])" % os.path.join(BOARDS, "feather", "v1"), new_doc="Feather")
check("the example builds a case for royalblue54L_feather too", r["status"] == "ok", r.get("error"))
if r["status"] == "ok":
    rep = read("out['r'] = checks.report(doc, ['Base', 'Lid'], flip=('Lid',))", wait=600)["out"]["r"]
    check("feather, as built: the checks find the lip running into the corner standoffs (holes 2.5 mm from the edge)",
          rep["overlaps"]["Base/Lid"] > 0, rep["overlaps"])
    r = edit("Gap 2.5 mm: the lip clears the standoffs", cells({"Params.gap": 2.5}))
    verdict("feather")
    look("feather")
raise SystemExit(summary())
