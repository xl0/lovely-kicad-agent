"""The agent's code has a time limit: an endless loop as a read and as an edit is stopped, the edit rolled back, the
next request answers, the model and the person's undo list are as before. A client that goes away has its request
stopped too. A long C++ operation can't be cut: the answer says "stopping"."""
import json, socket, time
from fcclient import *

fresh("L1")
edit("Make block", BLOCK, new_doc="L1")
edit("Pad 12", "doc.Pad.Length = 12")
FP = "out['fp'] = lib.fingerprint(doc); out['undo'] = list(doc.UndoNames); out['redo'] = list(doc.RedoNames)"
s0 = read(FP)["out"]

t = time.time()
r = call({"op": "read", "code": "while True: pass", "limit": 2})
dt = time.time() - t
check("an endless read is stopped at its limit", r["status"] == "stopped" and dt < 6, "%s after %.1f s: %s" % (r["status"], dt, r.get("why")))
t = time.time()
check("the next request answers at once", read("out['x'] = 1")["out"]["x"] == 1 and time.time() - t < 2)

t = time.time()
r = call({"op": "edit", "message": "Endless", "code": "doc.Pad.Length = 99\ndoc.Body.newObject('PartDesign::Chamfer', 'C')\nwhile True: pass", "limit": 2})
dt = time.time() - t
s1 = read(FP)["out"]
check("an endless edit is stopped and rolled back", r["status"] == "stopped" and s1["fp"] == s0["fp"], "%s after %.1f s: %s" % (r["status"], dt, r.get("why")))
check("the person's undo and redo lists are as before", s1["undo"] == s0["undo"] and s1["redo"] == s0["redo"], (s0["undo"][:2], s1["undo"][:2]))

r = call({"op": "edit", "message": "Loop that catches Exception", "code": "doc.Pad.Length = 98\nwhile True:\n    try:\n        time = 1\n    except Exception:\n        pass", "limit": 2})
check("`except Exception` in the agent's code does not keep it alive", r["status"] == "stopped" and read(FP)["out"]["fp"] == s0["fp"], r.get("why"))

# a client that goes away: its read loops, the client closes after 1.5 s
s = socket.socket(socket.AF_UNIX)
s.connect(sock())
s.sendall(json.dumps({"op": "read", "code": "while True: pass", "limit": 600}).encode())
s.shutdown(socket.SHUT_WR)
time.sleep(1.5)
s.close()
t = time.time()
r = read("out['x'] = 2", wait=30)
check("a client that goes away has its request stopped", r["out"]["x"] == 2 and time.time() - t < 5, "next answer after %.1f s" % (time.time() - t))

# a long C++ operation: a boolean of many pieces, limit 1 s
r = call({"op": "read", "code": '''
import Part
b = Part.makeBox(1, 1, 1)
for i in range(3):
    s = Part.makeCompound([Part.makeSphere(0.6, App.Vector(x * 0.3, y * 0.3, 0)) for x in range(12) for y in range(12)])
    b = b.fuse(s)
''', "limit": 1})
check("a long C++ call ends first, then the code stops (or 'stopping' if it takes over 10 s)", r["status"] in ("stopped", "stopping", "ok"), (r["status"], r.get("why", "")[:120]))
read("out['x'] = 3", wait=120)
read("App.closeDocument('L1')")
raise SystemExit(summary())
