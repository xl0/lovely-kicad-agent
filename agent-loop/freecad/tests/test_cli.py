"""The command itself: fc start (a FreeCAD without a window, on xvfb-run), status, edit, read, selection, audit, look,
check, events, undo, show, save, stop. In its own TMPDIR, so it is the only FreeCAD fc finds."""
import json, os, subprocess, tempfile
from fcclient import check, summary, OUT, SKILL, BOARDS, BLOCK

FC = os.path.join(SKILL, "scripts", "fc")
env = dict(os.environ, TMPDIR=tempfile.mkdtemp(prefix="fc-cli-"))
env.pop("DISPLAY", None)                               # xvfb-run brings its own


def fc(*a, stdin=None):
    p = subprocess.run([FC, *a], input=stdin, capture_output=True, text=True, env=env, timeout=600)
    return p.returncode, p.stdout + p.stderr


code, o = fc("start", "--freecad", "/fc/AppRun")
check("fc start: a FreeCAD without a window", code == 0, o.strip()[-200:])
code, o = fc("status")
check("fc status", code == 0 and "no document" in o, o.strip())
code, o = fc("edit", "Make block", "--new-doc", "Block", stdin=BLOCK.replace("Gui.SendMsgToActiveView", "#"))
check("fc edit --new-doc", code == 0 and '"status": "ok"' in o, o[-300:])
code, o = fc("read", stdin="out['len'] = doc.Pad.Length.Value")
check("fc read", code == 0 and '"len": 10.0' in o, o[-200:])
code, o = fc("edit", "Pad 12", stdin="doc.Pad.Length = 12")
code, o = fc("undo")
code2, o2 = fc("read", stdin="out['len'] = doc.Pad.Length.Value")
check("fc undo takes back the last edit", code == 0 and '"len": 10.0' in o2, o[-200:])
code, o = fc("look", "--side", "iso", "--labels", "all", "-o", os.path.join(OUT, "cli-look.png"))
check("fc look", code == 0 and os.path.exists(os.path.join(OUT, "cli-look.png")), o.strip())
code, o = fc("audit")
check("fc audit", code == 0 and "every sketch" in o, o.strip())
code, o = fc("events")
check("fc events (nothing since the last request: no person here)", code == 0 and "nothing happened" in o, o.strip()[-200:])
code, o = fc("show", "Body.Face99", "here")
check("fc show on a face that is not there (any more): one line, exit 2", code == 2 and len(o.strip().splitlines()) == 1 and "Face99" in o, o.strip())
code, o = fc("stop")
check("fc stop refuses with unsaved changes", code != 0 and "fc save" in o, o.strip())
saved = os.path.join(env["TMPDIR"], "block.FCStd")
code, o = fc("save")
check("fc save of a document never saved asks for a path", code != 0 and "path" in o, o.strip())
code, o = fc("save", saved)
check("fc save PATH", code == 0 and os.path.exists(saved), o.strip())
code, o = fc("edit", "Pad 11", stdin="doc.Pad.Length = 11")
code, o = fc("save")
check("fc save (where it was saved)", code == 0 and saved in o, o.strip())
code, o = fc("stop")
check("fc stop with everything saved", code == 0, o.strip())
code, o = fc("start", "--freecad", "/fc/AppRun")
code, o = fc("edit", "Make block", "--new-doc", "Block", stdin=BLOCK.replace("Gui.SendMsgToActiveView", "#"))
code, o = fc("stop", "--discard")
check("fc stop --discard", code == 0, o.strip())
raise SystemExit(summary())
