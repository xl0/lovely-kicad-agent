"""Twenty changes of parameters in a row on the example case of pic_programmer, each one undo step. After each: errors,
one solid per body, walls not breached, base and lid apart, openings clear; and is the model what a fresh build with
the same values gives? A problem the fresh build has too is the values' (a design conflict), not FreeCAD's."""
import json, os, time
from fcclient import *

EX = "exec(open(%r).read())\n" % os.path.join(SKILL, "references", "case_example.py")
V1 = os.path.join(BOARDS, "pic", "v1")
CHANGES = [
    ("wall 3", {"Params.wall": 3.0}), ("standoffs 8 high", {"Params.standoff_h": 8.0}), ("more room above", {"Params.top_space": 20.0}),
    ("gap 3", {"Params.gap": 3.0}), ("corners r6", {"Params.corner_r": 6.0}), ("floor 2.5", {"Params.floor": 2.5}),
    ("board 10 mm wider", {"Board.xmax": 243.68, "Board.h3x": 239.87, "Board.h4x": 239.87}), ("hole 2 moves 6 mm right", {"Board.h2x": 164.75}),
    ("J1 moves 8 mm down", {"Board.J1_a0": None, "Board.J1_a1": None}), ("bosses 2.5 wall", {"Params.boss_wall": 2.5}),
    ("wall 1.6", {"Params.wall": 1.6}), ("lip 1.6 wide", {"Params.lip_w": 1.6}), ("standoffs 7 high", {"Params.standoff_h": 7.0}),
    ("corners r2", {"Params.corner_r": 2.0}), ("board 15 mm shorter", {"Board.ymax": -55.64, "Board.h4y": -59.45, "Board.h5y": -59.45, "Board.h6y": -59.45}),
    ("ZIF window bigger", {"Params.window_gap": 3.0}), ("connector gap 1.5", {"Params.conn_gap": 1.5}), ("less room above", {"Params.top_space": 15.0}),
    ("gap 1.5", {"Params.gap": 1.5}), ("wall 2.2 again", {"Params.wall": 2.2})]
QUICK = '''
r = {"errors": [o.Name for o in doc.Objects if "Invalid" in o.State or "Error" in o.State]}
for b in ("Base", "Lid"):
    sh = doc.getObject(b).Shape
    r[b] = dict(solids=len(sh.Solids), valid=sh.isValid(), volume=round(sh.Volume, 2), faces=len(sh.Faces), thin=len(checks.walls(b, 0.8, doc)["thin"]))
r["overlap"] = checks.overlap(doc, "Base", "Lid")
r["blocked"] = sorted(checks.openings(doc, ["Base", "Lid"]))
out["q"] = r
'''


def problems(q):
    p = ["errors " + ",".join(q["errors"])] if q["errors"] else []
    for b in ("Base", "Lid"):
        if q[b]["solids"] != 1 or not q[b]["valid"]:
            p.append("%s: %d solids, valid %s" % (b, q[b]["solids"], q[b]["valid"]))
        if q[b]["thin"]:
            p.append("%s: walls under 0.8 mm" % b)
    if q["overlap"] > 0:
        p.append("base and lid overlap %.2f mm3" % q["overlap"])
    if q["blocked"]:
        p.append("openings blocked %s" % q["blocked"])
    return p


fresh("P")
r = edit("Case", EX + "build(doc, %r, windows=['P3'])" % V1, new_doc="P")
check("built", r["status"] == "ok", r.get("error", ""))
cells_now, rows = {}, []
for i, (desc, ch) in enumerate(CHANGES, 1):
    if desc.startswith("J1"):
        a = read("out['a'] = [float(doc.Board.J1_a0), float(doc.Board.J1_a1)]")["out"]["a"]
        ch = {"Board.J1_a0": a[0] - 8, "Board.J1_a1": a[1] - 8}
    cells_now.update(ch)
    t = time.time()
    r = edit(desc, cells(ch), allow_errors=True)
    dt = time.time() - t
    q = read(QUICK, wait=300)["out"]["q"]
    read("App.setActiveDocument('P')")
    rr = edit("fresh", EX + "build(doc, %r, windows=['P3'])\n" % V1 + cells(cells_now), new_doc="Fresh", allow_errors=True)
    qr = read(QUICK, wait=300)["out"]["q"]
    read("App.closeDocument('Fresh'); App.setActiveDocument('P')")
    same = all(abs(q[b]["volume"] - qr[b]["volume"]) < 0.01 and q[b]["faces"] == qr[b]["faces"] for b in ("Base", "Lid"))
    mine, theirs = problems(q), problems(qr)
    broke = [p for p in mine if p not in theirs] + ([] if same else ["differs from a fresh build: base %.0f/%.0f lid %.0f/%.0f mm3" % (
        q["Base"]["volume"], qr["Base"]["volume"], q["Lid"]["volume"], qr["Lid"]["volume"])])
    design = [p for p in mine if p in theirs]
    rows.append(dict(step=i, change=desc, s=round(dt, 1), broke=broke, design=design))
    print("%2d %-28s %5.1f s  %s%s" % (i, desc, dt, ("BROKE: " + "; ".join(broke)) if broke else "followed",
                                       ("   design conflict: " + "; ".join(design)) if design else ""), flush=True)
json.dump(rows, open(os.path.join(OUT, "params.json"), "w"), indent=1)
n = sum(1 for r in rows if r["broke"])
check("the model followed all 20 changes", n == 0, "%d broke; %d with design conflicts the checks found" % (n, sum(1 for r in rows if r["design"])))
raise SystemExit(summary())
