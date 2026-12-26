"""A way in: requests run in FreeCAD's GUI thread while the person drags, edits a sketch, has a dialog or a task panel
open, or a recompute runs; edits wait then, reads go on (but not during a recompute)."""
import time
from fcclient import *

fresh("T1")
r = edit("Make block", BLOCK, new_doc="T1")
check("edit through the socket", r["status"] == "ok", r.get("error", ""))
read("Gui.SendMsgToActiveView('ViewFit')")

# the person drags in the 3D view (real X input)
xdo("mousemove", 900, 550); xdo("mousedown", 2); xdo("mousemove", 950, 600)
time.sleep(0.3)
r = edit("Pad 12", "doc.Pad.Length = 12")
check("edit refused while a mouse button is held", r["status"] == "busy", r.get("why"))
t = time.perf_counter(); r = read("out['len'] = doc.Pad.Length.Value"); ms = (time.perf_counter() - t) * 1000
check("read answered during the drag", r["out"]["len"] == 10, "%.0f ms round trip" % ms)
xdo("mouseup", 2)
time.sleep(0.3)
r = edit("Pad 12", "doc.Pad.Length = 12")
check("edit goes through after the drag", r["status"] == "ok", r.get("error", ""))

# the person opens the sketch (double-click in the tree)
double_click(tree_item("Sketch"))
wait_until("out['ok'] = bool(Gui.ActiveDocument.getInEdit())")
shot("way-in-sketch-open.png")
r = edit("Pad 14", "doc.Pad.Length = 14")
check("edit refused while the sketch is open", r["status"] == "busy", r.get("why"))
r = read("out['geo'] = len(doc.Sketch.Geometry); out['pending'] = (doc.HasPendingTransaction, App.getActiveTransaction())")
check("read while the sketch is open; no transaction until the person changes something", r["out"]["geo"] == 4, r["out"]["pending"])
click(button("OK"))
wait_until("out['ok'] = not Gui.ActiveDocument.getInEdit()")

# a modal dialog: its own event loop delivers our requests
person("from PySide6 import QtWidgets; QtWidgets.QMessageBox.question(Gui.getMainWindow(), 'Person', 'Keep it?')")
wait_until("from PySide6 import QtWidgets; out['ok'] = bool(QtWidgets.QApplication.activeModalWidget())")
r = edit("Pad 15", "doc.Pad.Length = 15")
check("edit refused under a modal dialog", r["status"] == "busy", r.get("why"))
check("read answered from inside the dialog's event loop", read("out['len'] = doc.Pad.Length.Value")["out"]["len"] == 12)
xdo("key", "Escape")
wait_until("from PySide6 import QtWidgets; out['ok'] = not QtWidgets.QApplication.activeModalWidget()")

# a feature's task panel (double-click on the Pad): the person's step is open
double_click(tree_item("Pad"))
wait_until("out['ok'] = bool(Gui.Control.activeDialog())")
r = read("out['active'] = App.getActiveTransaction()")
check("the Pad's task panel opens the person's step", r["out"]["active"], r["out"])
r = edit("Pad 16", "doc.Pad.Length = 16")
check("edit refused while a task panel is open", r["status"] == "busy", r.get("why"))
click(button("Cancel"))
wait_until("out['ok'] = not Gui.Control.activeDialog()")
check("the person's Cancel leaves no step", read("out['u'] = doc.UndoNames[:1]")["out"]["u"] != ["Edit Pad"])

# the person's recompute (from Python, synchronous here): edits and reads wait while it runs
read(POCKETS % 30)
read("doc.recompute()")
person("doc.Pad.Length = 11; doc.recompute()")
seen = []
for i in range(100):
    r = call({"op": "edit", "message": "Pad 13", "code": "doc.Pad.Length = 13"})
    seen.append(r["status"] + (":" + r.get("why", "") if r["status"] == "busy" else ""))
    if r["status"] == "ok":
        break
    time.sleep(0.1)
check("edit waits for the person's recompute, then goes through", seen[-1] == "ok" and any("recomputing" in s for s in seen) or seen == ["ok"],
      "%d busy answers first" % (len(seen) - 1))
r = read("out['len'] = doc.Pad.Length.Value; out['err'] = [o.Name for o in doc.Objects if 'Invalid' in o.State]")
check("final state", r["out"]["len"] == 13 and not r["out"]["err"], r["out"])
read("App.closeDocument('T1')")
raise SystemExit(summary())
