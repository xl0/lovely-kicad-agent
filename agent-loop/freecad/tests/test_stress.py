"""The agent and a person (real X input) at work on one part in random order for SECONDS (default 300). A crash shows
as a socket that no longer answers. python3 test_stress.py [SECONDS] [SEED]"""
import json, random, socket, sys, time
from fcclient import *

secs = float(sys.argv[1]) if len(sys.argv) > 1 else 300
rnd = random.Random(int(sys.argv[2]) if len(sys.argv) > 2 else 1)
fresh("T7")
edit("Make block", BLOCK + '''
s2 = body.newObject("Sketcher::SketchObject", "HoleSketch")
s2.AttachmentSupport = [(body.Origin.OriginFeatures[3], "")]; s2.MapMode = "FlatFace"
s2.addGeometry(Part.Circle(App.Vector(30, 15, 0), App.Vector(0, 0, 1), 4))
s2.addConstraint(Sketcher.Constraint("Diameter", 0, 8)); s2.renameConstraint(0, "d")
hole = body.newObject("PartDesign::Pocket", "Hole"); hole.Profile = s2; hole.Type = "ThroughAll"; hole.Reversed = True
s2.Visibility = False
fil = body.newObject("PartDesign::Fillet", "Fillet"); fil.Base = (hole, ["Edge1"]); fil.Radius = 1
''', new_doc="T7")
read("Gui.ActiveDocument.ActiveView.viewIsometric(); Gui.SendMsgToActiveView('ViewFit')")


def agent_edit():
    k = rnd.choice(["Pad", "d", "Fillet", "width"])
    v = {"Pad": rnd.uniform(6, 20), "d": rnd.uniform(3, 9), "Fillet": rnd.uniform(0.5, 2.5), "width": rnd.uniform(35, 60)}[k]
    code = {"Pad": "doc.Pad.Length = %f", "d": "doc.HoleSketch.setDatum('d', App.Units.Quantity('%f mm'))",
            "Fillet": "doc.Fillet.Radius = %f", "width": "doc.Sketch.setDatum('width', App.Units.Quantity('%f mm'))"}[k] % v
    return edit("agent %s" % k, code)["status"]


def person_undo():
    xdo("mousemove", 900, 520); xdo("key", rnd.choice(["ctrl+z", "ctrl+z", "ctrl+y"])); return "ok"


def person_drag():
    xdo("mousemove", 900, 550); xdo("mousedown", 2); xdo("mousemove", rnd.randint(700, 1100), rnd.randint(400, 700)); xdo("mouseup", 2); return "ok"


def person_sketch():
    double_click(tree_item("HoleSketch")); time.sleep(rnd.uniform(0.2, 1.0)); click(button("OK")); time.sleep(0.5); return "ok"


def person_panel():
    double_click(tree_item("Pad")); time.sleep(rnd.uniform(0.2, 1.0)); click(button(rnd.choice(["OK", "Cancel"]))); time.sleep(0.5); return "ok"


def person_f5():
    read("doc.Pad.touch()"); xdo("mousemove", 1400, 900); xdo("click", 1); xdo("key", "F5"); return "ok"


def picture():
    read("pic.picture('/tmp/t7.png', [doc.Body], side='iso', labels='all')"); return "ok"


def agent_read():
    read("out['s'] = lib.selection(); out['e'] = [o.Name for o in doc.Objects if 'Invalid' in o.State]"); return "ok"


acts = [agent_edit] * 4 + [agent_read] * 2 + [picture, person_undo, person_undo, person_drag, person_sketch, person_panel, person_f5]
counts, fails, lat = {}, [], []
t0, n = time.time(), 0
while time.time() - t0 < secs:
    a = rnd.choice(acts)
    t = time.perf_counter()
    try:
        st = a()
    except (ConnectionRefusedError, FileNotFoundError, AssertionError, socket.timeout) as e:
        fails.append((n, a.__name__, "FreeCAD gone: %r" % e))
        break
    except Exception as e:
        st = "exc " + repr(e)[:120]
        fails.append((n, a.__name__, st))
    if a is agent_edit:
        lat.append((time.perf_counter() - t) * 1000)
    counts.setdefault(a.__name__, {}).setdefault(st, 0)
    counts[a.__name__][st] += 1
    n += 1
s = read("out['err'] = [o.Name for o in doc.Objects if 'Invalid' in o.State]; out['valid'] = doc.Body.Shape.isValid()")["out"]
lat.sort()
print(json.dumps(dict(steps=n, seconds=round(time.time() - t0), counts=counts, failures=fails[:20], edit_ms_median=round(lat[len(lat) // 2]) if lat else None,
                      end=s), indent=1))
check("no crash, no failure, a valid part at the end", not fails and s["valid"] and not s["err"], fails[:3])
raise SystemExit(summary())
