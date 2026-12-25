"""A plug, modelled as a box the size the table gives (and for USB-C its tongue into the socket), put where it goes:
from each socket's face outward. It must meet nothing of the case. Negative control: the same openings made as narrow
as the socket (REF_pw = REF_ph = 0) must stop the plug. After the reviewer's plugtest.py."""
import os
from fcclient import *

EX = "exec(open(%r).read())\n" % os.path.join(SKILL, "references", "case_example.py")
PLUG = PLUG_BOXES + '''
out["plugs"] = {r: round(sum(getattr(doc, n).Shape.common(b).Volume for n in ("Base", "Lid")), 2) for r, b in plugs.items()}
'''
for board, kw in (("feather", dict(openings=["J3", "J4", "J5"])), ("cm5", {}), ("openair", {})):
    fresh("P")
    r = edit("Case", EX + "build(doc, %r%s)" % (os.path.join(BOARDS, board, "v1"), "".join(", %s=%r" % i for i in kw.items())), new_doc="P")
    if board == "feather":
        read(cells({"Params.gap": 2.5}))
    res = read(PLUG)["out"]["plugs"]
    check("%s: every modelled plug reaches its socket through its opening" % board, res and all(v == 0 for v in res.values()), res)
    refs = list(res)
    read(cells({"Board.%s_%s" % (r_, k): 0 for r_ in refs for k in ("pw", "ph")}))
    neg = read(PLUG)["out"]["plugs"]
    check("%s, negative control: openings as narrow as the socket stop the plugs" % board, any(v > 0 for v in neg.values()), neg)
raise SystemExit(summary())
