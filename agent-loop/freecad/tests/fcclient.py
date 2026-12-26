"""What the tests use: the bridge's socket (as `fc` finds it), and the person: real X input through xdotool, or code
that FreeCAD's event loop runs later (op as_person, only with FC_AGENT_TESTS=1)."""
import glob, json, os, socket, subprocess, sys, time

OUT = os.environ.get("FC_TEST_OUT", "/out")
SKILL = os.environ.get("FC_SKILL", "/r/skills/freecad")
BOARDS = os.environ.get("FC_BOARDS", "/boards")


def sock():
    s = sorted(glob.glob(os.path.join(os.environ.get("TMPDIR", "/tmp"), "freecad-agent", "*.sock")))
    assert len(s) == 1, s
    return s[0]


def call(req, timeout=300):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(sock())
    s.sendall(json.dumps(req).encode())
    s.shutdown(socket.SHUT_WR)
    data = b""
    while chunk := s.recv(1 << 20):
        data += chunk
    s.close()
    return json.loads(data)


def waiting(req, wait=120):
    """As fc does: send again while the answer is busy."""
    t = time.time()
    while True:
        r = call(req, timeout=req.get("timeout", 120) + 60)
        if r.get("status") != "busy" or time.time() - t > wait:
            return r
        time.sleep(0.2)


def read(code, wait=120, **kw):
    r = waiting(dict(op="read", code=code, **kw), wait)
    if r.get("status") != "ok":
        raise RuntimeError(json.dumps(r, indent=1))
    return r


def edit(message, code, **kw):
    return call(dict(op="edit", message=message, code=code, **kw))


def person(code, delay_ms=0):
    return call(dict(op="as_person", code=code, delay_ms=delay_ms))


def xdo(*a):
    subprocess.run(["xdotool", *map(str, a)], check=True)


def shot(name):
    subprocess.run(["import", "-window", "root", os.path.join(OUT, name)], check=True)


def wait_until(code, timeout=20):
    t = time.time()
    while time.time() - t < timeout:
        if read(code)["out"].get("ok"):
            return
        time.sleep(0.2)
    raise TimeoutError(code)


def fresh(name):
    read("[App.closeDocument(n) for n in list(App.listDocuments())]")
    return name


results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("  -- " + str(detail) if detail != "" else ""), flush=True)


def summary():
    bad = [n for n, ok in results if not ok]
    print("%d/%d passed" % (len(results) - len(bad), len(results)) + ("; failed: " + ", ".join(bad) if bad else ""))
    return 1 if bad else 0


WIDGET_POS = '''
from PySide6 import QtWidgets, QtCore
def centre(w, rect=None):
    r = rect or w.rect()
    p = w.mapToGlobal(r.center())
    return [p.x(), p.y()]
'''


def tree_item(label):
    """Screen position of the model tree's row with this label; parents expanded first, one level per round (by model
    index: FreeCAD rebuilds the tree's items when it expands, and their Python wrappers die)."""
    for _ in range(8):
        r = read(WIDGET_POS + '''
for t in Gui.getMainWindow().findChildren(QtWidgets.QTreeWidget):
    if not t.isVisible(): continue
    m = t.model()
    hits = m.match(m.index(0, 0), QtCore.Qt.DisplayRole, %r, 1, QtCore.Qt.MatchExactly | QtCore.Qt.MatchRecursive)
    if not hits: continue
    ix = hits[0]
    p, shut = ix.parent(), []
    while p.isValid():
        if not t.isExpanded(p): shut.append(p)
        p = p.parent()
    if shut:
        t.expand(shut[-1]); break
    t.scrollTo(ix)
    out['pos'] = centre(t.viewport(), t.visualRect(ix))
''' % label)
        if "pos" in r["out"]:
            return r["out"]["pos"]
        time.sleep(0.3)
    raise LookupError(label)


def button(text):
    r = read(WIDGET_POS + '''
for b in QtWidgets.QApplication.instance().allWidgets():
    if isinstance(b, QtWidgets.QAbstractButton) and b.isVisible() and (b.text().replace('&','') == %r or b.toolTip() == %r):
        out['pos'] = centre(b)
''' % (text, text))
    return r["out"]["pos"]


def double_click(pos):
    xdo("mousemove", *pos); xdo("click", "--repeat", 2, "--delay", 80, 1)


def click(pos):
    xdo("mousemove", *pos); xdo("click", 1)


def fpdiff(a, b):
    d = ["+" + k for k in b if k not in a] + ["-" + k for k in a if k not in b]
    for k in a:
        if k in b:
            for p in sorted(set(a[k]) | set(b[k])):
                if a[k].get(p) != b[k].get(p):
                    d.append("%s.%s: %s -> %s" % (k, p, a[k].get(p, "")[:70], b[k].get(p, "")[:70]))
    return d


BLOCK = '''
body = doc.addObject("PartDesign::Body", "Body")
sk = body.newObject("Sketcher::SketchObject", "Sketch")
sk.AttachmentSupport = [(body.Origin.OriginFeatures[3], "")]
sk.MapMode = "FlatFace"
V = App.Vector
pts = [V(0,0,0), V(40,0,0), V(40,30,0), V(0,30,0)]
for i in range(4):
    sk.addGeometry(Part.LineSegment(pts[i], pts[(i+1)%4]))
for i in range(4):
    sk.addConstraint(Sketcher.Constraint("Coincident", i, 2, (i+1)%4, 1))
sk.addConstraint(Sketcher.Constraint("Horizontal", 0)); sk.addConstraint(Sketcher.Constraint("Horizontal", 2))
sk.addConstraint(Sketcher.Constraint("Vertical", 1)); sk.addConstraint(Sketcher.Constraint("Vertical", 3))
sk.addConstraint(Sketcher.Constraint("Coincident", 0, 1, -1, 1))
sk.addConstraint(Sketcher.Constraint("DistanceX", 0, 1, 0, 2, 40))
sk.addConstraint(Sketcher.Constraint("DistanceY", 1, 1, 1, 2, 30))
sk.renameConstraint(9, "width"); sk.renameConstraint(10, "depth")
pad = body.newObject("PartDesign::Pad", "Pad"); pad.Profile = sk; pad.Length = 10
Gui.SendMsgToActiveView("ViewFit"); Gui.activeDocument().activeView().viewIsometric()
'''
"""A 40 x 30 x 10 block: Body, a fully constrained Sketch (constraints `width`, `depth`), Pad."""

POCKETS = '''
b = doc.Body
for i in range(%d):
    s = b.newObject("Sketcher::SketchObject", "H%%d" %% i)
    s.AttachmentSupport = [(b.Origin.OriginFeatures[3], "")]; s.MapMode = "FlatFace"
    s.addGeometry(Part.Circle(App.Vector(3 + (i %% 10) * 3.5, 3 + (i // 10) * 4, 0), App.Vector(0,0,1), 1.2))
    h = b.newObject("PartDesign::Pocket", "P%%d" %% i); h.Profile = s; h.Type = "ThroughAll"; h.Reversed = True
'''
"""N through-all pockets, one sketch and one feature each (the slow way to model holes)."""


def cells(ch):
    """Code that sets spreadsheet cells by alias, {'Params.wall': 2.5}, and recomputes."""
    return "".join("doc.%s.set(doc.%s.getCellFromAlias(%r), %r)\n" % (k.split(".")[0], k.split(".")[0], k.split(".")[1], "%.4f" % v)
                   for k, v in ch.items()) + "doc.recompute()\n"


PLUG_BOXES = '''   # in a read: plugs = {ref: the plug's solid, where it goes} for the plan's openings with a known plug
import json, Part
V = App.Vector
pl = json.loads(doc.BoardModel.Plan); B = doc.Board
plugs = {}
for ref, e in pl.items():
    if not e.get("opening") or not e.get("plug") or not e["plug"].get("w") or e["kind"] == "board-plug":
        continue
    g = lambda k: float(B.get(ref + "_" + k))
    a0, a1, z0, z1, face = g("a0"), g("a1"), g("z0"), g("z1"), g("out")
    p = e["plug"]; w, h = p["w"], p["h"]
    if h > w and (z1 - z0) > (a1 - a0):
        w, h = h, w
    c, zc, side = (a0 + a1) / 2, (z0 + z1) / 2, e["side"]
    d = {"front": V(0, -1, 0), "back": V(0, 1, 0), "left": V(-1, 0, 0), "right": V(1, 0, 0)}[side]
    def box(wid, hei, s0, s1):
        if side in ("front", "back"):
            y0, y1 = face + d.y * s0, face + d.y * s1
            return Part.makeBox(wid, abs(y1 - y0), hei, V(c - wid / 2, min(y0, y1), zc - hei / 2))
        x0, x1 = face + d.x * s0, face + d.x * s1
        return Part.makeBox(abs(x1 - x0), wid, hei, V(min(x0, x1), c - wid / 2, zc - hei / 2))
    body = box(w, h, 0.05, 20)
    tongue = box(min(w, 8.4), min(h, 2.6), -6.65, 0) if "USB-C" in p["name"] else None
    plugs[ref] = body.fuse(tongue) if tongue else body
'''
