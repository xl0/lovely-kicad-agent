"""The settings references/setup.md recommends to a person from Inventor, tried: Revit navigation (middle pan,
Shift+middle orbit, wheel zoom), turntable orbit, undo depth, and where the task panel goes with overlay panels on and
off. MODE=set writes the settings (then restart FreeCAD: fcbox restart), MODE=check (default) tries them."""
import os, time
from fcclient import *

P = {"View": [("NavigationStyle", "String", "Gui::RevitNavigationStyle"), ("OrbitStyle", "Int", 0)],
     "Document": [("MaxUndoSize", "Int", 100)], "DockWindows": [("ActivateOverlay", "Bool", False)]}
# ActivateOverlay is written to show that it does not move the task panel (the last line printed)
if os.environ.get("MODE") == "set":
    for grp, items in P.items():
        for k, t, v in items:
            read("App.ParamGet('User parameter:BaseApp/Preferences/%s').Set%s(%r, %r)" % (grp, t, k, v))
    read("App.saveParameter()")
    print("written; restart FreeCAD")
    raise SystemExit(0)

fresh("S1")
edit("Make block", BLOCK, new_doc="S1")
read("v = Gui.ActiveDocument.ActiveView; v.viewIsometric(); v.fitAll()")
time.sleep(1)
nav = read("out['n'] = Gui.ActiveDocument.ActiveView.getNavigationType()")["out"]["n"]
if nav != "Gui::RevitNavigationStyle":
    check("the settings are in place (MODE=set, then fcbox restart)", False, nav)
    raise SystemExit(summary())
CAM = "c = Gui.ActiveDocument.ActiveView.getCameraNode(); out['pos'] = list(c.position.getValue()); out['rot'] = list(c.orientation.getValue().getValue()); out['h'] = c.height.getValue() if hasattr(c, 'height') else None"
def cam():
    time.sleep(0.6)
    return read(CAM)["out"]
def moved(a, b, k):
    return max(abs(x - y) for x, y in zip(a[k], b[k])) > 1e-4 if k != "h" else abs((a[k] or 0) - (b[k] or 0)) > 1e-4
c0 = cam()
xdo("mousemove", 800, 500); xdo("mousedown", 2); xdo("mousemove", 850, 520); xdo("mousemove", 900, 540); xdo("mouseup", 2)
c1 = cam()
xdo("mousemove", 1450, 900); xdo("click", 1)          # keyboard focus into the 3D view (empty background)
xdo("mousemove", 800, 500); xdo("keydown", "shift"); xdo("mousedown", 2)
for i in range(1, 11):
    xdo("mousemove", 800 + 10 * i, 500 + 4 * i); time.sleep(0.03)
xdo("mouseup", 2); xdo("keyup", "shift")
c2 = cam()
xdo("mousemove", 800, 500); xdo("click", 4)
c3 = cam()
print("navigation style:", nav)
check("middle drag pans (camera moves, does not turn)", moved(c0, c1, "pos") and not moved(c0, c1, "rot"), (c0["pos"], c1["pos"]))
check("Shift + middle drag orbits (camera turns)", moved(c1, c2, "rot"), (c1["rot"], c2["rot"]))
check("the wheel zooms", moved(c2, c3, "h") or moved(c2, c3, "pos"), "wheel forward: %s" % ("zoom in" if (c3["h"] or 0) < (c2["h"] or 0) else "zoom out"))
for i in range(30):
    edit("step %d" % i, "doc.Pad.Length = %d" % (10 + i))
n = read("out['n'] = doc.UndoCount")["out"]["n"]
print("undo steps kept after 31 edits:", n)

double_click(tree_item("Pad"))
wait_until("out['ok'] = bool(Gui.Control.activeDialog())")
r = read('''
from PySide6 import QtWidgets, QtCore
mw = Gui.getMainWindow()
def rect(w):
    return QtCore.QRect(w.mapToGlobal(QtCore.QPoint(0, 0)), w.size())
gl = lib.gl_widget()
tv = [w for w in mw.findChildren(QtWidgets.QWidget) if w.metaObject().className() == "Gui::TaskView::TaskView" and w.isVisible()]
out['over_view'] = bool(tv) and rect(tv[0]).intersects(rect(gl))
out['overlay'] = App.ParamGet('User parameter:BaseApp/Preferences/DockWindows').GetBool('ActivateOverlay', True)
''')["out"]
shot("settings-task-panel-overlay-%s.png" % ("on" if r["overlay"] else "off"))
print("overlay panels %s: the task panel %s the 3D view" % ("on" if r["overlay"] else "off", "lies over" if r["over_view"] else "sits beside"))
click(button("Cancel"))
read("App.closeDocument('S1')")
raise SystemExit(summary())
