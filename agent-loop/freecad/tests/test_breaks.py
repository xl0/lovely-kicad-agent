"""Breaks the check must catch. On the cm5_minima case (screws at six holes, HDMI at the front), each break is one edit,
checked with `fc check`, then undone: each must make it NOT READY (exit 1) with the problem named.
  pilot      a pilot hole 1.4 mm off its board hole          nostand  the standoffs suppressed: the board floats
  moved      the board moved 4 mm                            bite     pilot holes as wide as the screw: nothing to bite
  lidhole    a lid screw hole 1.4 mm off                     floor    floor and lid top 0.3 mm
  lidtop     the lid's top alone 0.3 mm                      narrow   the HDMI opening narrower than the plug
Run first on the code before the fixes: they failed there (see the report)."""
import json, os, subprocess, sys
from fcclient import *

FC = [os.path.join(SKILL, "scripts", "fc")]
EX = "exec(open(%r).read())\n" % os.path.join(SKILL, "references", "case_example.py")


def fc(*a, stdin=None):
    p = subprocess.run(FC + list(a), input=stdin, capture_output=True, text=True, timeout=900)
    return p.returncode, p.stdout + p.stderr


def shift(sketch, name, by):
    return ("s = doc.%s\nk, e = [kv for kv in s.ExpressionEngine if kv[0].endswith('Constraints.%s')][0]\n"
            "s.setExpression(k, '(%%s) + %s' %% e)\n" % (sketch, name, by))


BREAKS = {
    "pilot": (shift("Pilots", "pilot1_u", 1.4), ["pilot", "off"]),
    "nostand": ("doc.StandoffPads.Suppressed = True\n", ["nothing holds the board"]),
    "moved": ("p = doc.BoardModel.Placement; p.Base.x += 4; doc.BoardModel.Placement = p\n", ["off"]),
    "bite": (cells({"Params.pilot_ratio": 1.0}), ["bite"]),
    "lidhole": (shift("ScrewHoles", "screw1_u", 1.4), ["screw hole", "off"]),
    "floor": (cells({"Params.floor": 0.3}), ["thinner"]),
    "lidtop": ("doc.LidShell.setExpression('Length', 'Params.top_space + 0.3')\n", ["thinner"]),
    "narrow": (cells({"Board.J501_pw": 12}), ["J501", "does not pass"]),
}

fresh("CM")
r = edit("Case", EX + "build(doc, %r)" % os.path.join(BOARDS, "cm5", "v1"), new_doc="CM")
check("cm5 case built", r["status"] == "ok", r.get("error", ""))
code, o = fc("-d", "CM", "check", "Base", "Lid", "--flip", "Lid")
check("before any break: no problem", code == 0, o[:300])
for name in (sys.argv[1:] or BREAKS):
    code_s, words = BREAKS[name]
    r = edit("BREAK " + name, code_s, allow_errors=True)
    if r["status"] != "ok":
        check("break %s applied" % name, False, r.get("error"))
        continue
    code, o = fc("-d", "CM", "check", "Base", "Lid", "--flip", "Lid")
    probs = [l for l in o.splitlines() if l.strip().startswith("problem")]
    check("break %s is caught" % name, code == 1 and any(all(w in l for w in words) for l in probs), (o.splitlines()[:1] + probs)[:4])
    read("doc.undo(); doc.recompute()")
raise SystemExit(summary())
