"""The add-on's rules beyond the way in: reads wait while 26.3 recomputes on its worker thread (and so don't slow it
down), a dialog the agent's code opens is closed and fails the edit, a file changed on disk is told (status bar, event; no window)."""
import os, time
from fcclient import *


def f5_seconds(reads):
    """The person presses F5 (Std_Refresh: on the worker thread). Seconds from the press until the recompute is over,
    seen through cheap `busy` calls; with reads=True the agent meanwhile sends heavy reads back to back, as a client that
    does not wait would. None if F5 started no recompute (pressed again up to three times)."""
    read("doc.Pad.Length = doc.Pad.Length.Value + 1")
    for attempt in range(3):
        xdo("mousemove", 1400, 900); xdo("click", 1)
        t0 = time.time()
        xdo("key", "F5")
        seen = False
        while time.time() - t0 < 120:
            if reads:
                call({"op": "read", "code": "out['n'] = len(lib.fingerprint(doc))"})
            if "recomputing" in (call({"op": "busy"})["busy"] or ""):
                seen = True
            elif seen or time.time() - t0 > 1.5:
                break
            time.sleep(0.02)
        if seen:
            return round(time.time() - t0, 2)
    return None


fresh("R1")
edit("block", BLOCK, new_doc="R1")
read(POCKETS % 40)
read("doc.recompute(); Gui.SendMsgToActiveView('ViewFit')", wait=300)
quiet = [f5_seconds(False) for _ in range(2)]
loud = [f5_seconds(True) for _ in range(2)]
check("F5 on 40 pockets runs on the worker thread (seen as recomputing)", None not in quiet + loud, (quiet, loud))
q, l = min(x for x in quiet if x) if any(quiet) else None, max(x for x in loud if x) if any(loud) else None
check("reads sent during it wait instead of stalling it (about as fast as without)", q and l and l < q * 1.5 + 0.5,
      "without reads %.1f s, with reads %.1f s (the trial's bridge: 3.2 s became 245 s)" % (q or -1, l or -1))

# a dialog the agent's code opens
r = edit("Ask the person", "doc.Pad.Length = 50\nfrom PySide6 import QtWidgets\nQtWidgets.QMessageBox.question(Gui.getMainWindow(), 'Agent', 'Really?')")
r2 = read("from PySide6 import QtWidgets; out['modal'] = bool(QtWidgets.QApplication.activeModalWidget()); out['len'] = doc.Pad.Length.Value")
check("a dialog opened by the agent's code is closed and the edit dropped", r["status"] == "failed" and "dialog" in r["error"] and not r2["out"]["modal"] and r2["out"]["len"] != 50,
      r.get("error"))

# the file changes on disk
path = "/tmp/rules.FCStd"
if os.path.exists(path):
    os.remove(path)
r = call({"op": "save", "path": path})
check("op save in the person's FreeCAD, not asked: refused, nothing written", r["status"] == "refused" and "--asked" in r["why"] and not os.path.exists(path), r)
check("op save asked (fc save --asked PATH) saves as", call({"op": "save", "path": path, "asked": True})["status"] == "ok" and os.path.exists(path))
seq = read("pass")["seq"]
time.sleep(2.5)
with open(path, "ab") as f:
    f.write(b"\0" * 10)                       # another program writes the file
time.sleep(3)
ev = call({"op": "events", "since": seq})["events"]
told = [e for e in ev if e["kind"] == "file_changed"]
r = read("out['bar'] = Gui.getMainWindow().statusBar().currentMessage()")
check("a file changed on disk is told to the agent and on the person's status bar", told and told[0]["who"] == "disk" and "changed on disk" in r["out"]["bar"],
      (told, r["out"]["bar"][:80]))
edit("Pad 22", "doc.Pad.Length = 22")
xdo("mousemove", 1400, 900); xdo("click", 1); xdo("key", "ctrl+s")
time.sleep(2)
shot("rules-save-over-changed-file.png")
r = read('''
from PySide6 import QtWidgets
out['boxes'] = [w.text()[:120] for w in QtWidgets.QApplication.topLevelWidgets() if isinstance(w, QtWidgets.QMessageBox) and w.isVisible()]
out['modal'] = bool(QtWidgets.QApplication.activeModalWidget())
out['bar'] = Gui.getMainWindow().statusBar().currentMessage()
''')
baks = [f for f in os.listdir("/tmp") if f.startswith("rules.") and f.endswith(".FCBak")]
check("saving over it is told on the status bar, with no window in the person's way; the other version is kept as .FCBak",
      not r["out"]["boxes"] and not r["out"]["modal"] and "replaces" in r["out"]["bar"] and baks and call({"op": "busy"})["busy"] is None,
      (r["out"], baks))
read("App.closeDocument(doc.Name)")
raise SystemExit(summary())
