"""How long each part of checks.report takes on the pic_programmer case (a tool, not a test)."""
import os, time
from fcclient import *
EX = "exec(open(%r).read())\n" % os.path.join(SKILL, "references", "case_example.py")
fresh("Case")
t = time.time()
r = edit("Case", EX + "build(doc, %r, windows=['P3'])" % os.path.join(BOARDS, "pic", "v1"), new_doc="Case")
print("build", r["status"], round(time.time() - t, 1), r.get("error", ""))
for part in ("bodies(doc, ['Base', 'Lid'])", "{n: interference(doc, n) for n in ['Base', 'Lid']}", "{n: nearest(doc, n) for n in ['Base', 'Lid']}",
             "openings(doc, ['Base', 'Lid'])", "walls('Base', 0.8, doc)", "walls('Lid', 0.8, doc)", "overhangs('Lid', True, doc)"):
    t = time.time()
    r = read("from agent_checks import *\nout['r'] = " + part, wait=900, timeout=900)
    print("%-60s %6.1f s  %s" % (part, time.time() - t, str(r["out"]["r"])[:150]), flush=True)
