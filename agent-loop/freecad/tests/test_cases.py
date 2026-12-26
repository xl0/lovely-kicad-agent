"""The example recipe on four more boards, each judged by the check as someone who has to plug a cable in would:
stickhub (the board is a USB-A plug, JST sockets on three sides, no mounting holes), cm5_minima (HDMI, a CM5 connector
without a 3D model, an M.2 standoff under a lid pillar), openair-max (no holes, no 3D models, a part without a
reference), royalblue54L_feather (USB-C). What each must say is written beside it. Pictures: /out/cases-*.png."""
import json, os, sys, time
from fcclient import *

EX = "exec(open(%r).read())\n" % os.path.join(SKILL, "references", "case_example.py")


def build(name, board, **kw):
    fresh(name)
    args = "".join(", %s=%r" % kv for kv in kw.items())
    r = edit("Case around %s" % board, EX + "out['said'] = build(doc, %r%s)" % (os.path.join(BOARDS, board, "v1"), args), new_doc=name)
    return r


def judge(name, flip=("Lid",)):
    r = read("out['v'] = checks.verdict(doc, ['Base', 'Lid'], flip=%r)" % (flip,), wait=600, limit=600)["out"]["v"]
    print("--- %s\n%s" % (name, r["text"]), flush=True)
    json.dump(r, open(os.path.join(OUT, "cases-%s.json" % name), "w"), indent=1)
    return r


def look(name):
    for v, objs, side, section in [("closed", "[doc.Base, doc.Lid, doc.BoardModel]", "iso", None),
                                   ("closed-back", "[doc.Base, doc.Lid, doc.BoardModel]", "iso2", None),
                                   ("open", "[doc.Base, doc.BoardModel]", "iso", None),
                                   ("section", "[doc.Base, doc.Lid, doc.BoardModel]", "top", ("z", float(read("out['z'] = float(doc.Board.thick) + 1")["out"]["z"])))]:
        read("pic.picture(%r, %s, side=%r, section=%r, size=(1300, 950), title=%r)" % (os.path.join(OUT, "cases-%s-%s.png" % (name, v)), objs, side, section, "%s: %s" % (name, v)), wait=300)


def has(lines, *words):
    return any(all(w in l for w in words) for l in lines)


only = sys.argv[1:] or ["stickhub", "cm5", "openair", "feather"]
if "stickhub" in only:
    r = build("Stickhub", "stickhub")
    check("stickhub: builds", r["status"] == "ok", r.get("error", ""))
    if r["status"] == "ok":
        print("\n".join("   said: " + s for s in r["out"]["said"]))
        check("stickhub: the build says the board is the plug", has(r["out"]["said"], "J1", "the board itself is the plug"))
        check("stickhub: and that it has no mounting holes", has(r["out"]["said"], "no mounting holes"))
        v = judge("stickhub")
        check("stickhub: the check speaks of J1, the board as a USB-A plug", has(v["problems"] + v["doubts"] + v["fine"], "J1", "USB-A"))
        check("stickhub: every JST socket has an opening or is named", all(has(v["problems"] + v["doubts"] + v["fine"], r_) for r_ in ("J2", "J3", "J4", "J5", "J6", "J7", "J8")))
        look("stickhub")
if "cm5" in only:
    r = build("Cm5", "cm5", openings=["J1"])
    check("cm5: asking for an opening for a part without a 3D model works, and is said", r["status"] == "ok" and has(r["out"]["said"], "J1", "no 3D model"), r.get("error") or r["out"]["said"])
    r = build("Cm5", "cm5", openings=["J9"])
    check("cm5: asking for a part that is not on the board is an error, and leaves no document", r["status"] == "failed" and "J9" in r["error"]
          and "Cm5" not in read("out['d'] = list(App.listDocuments())")["out"]["d"], r.get("error"))
    r = build("Cm5", "cm5")
    check("cm5: builds", r["status"] == "ok", r.get("error", ""))
    if r["status"] == "ok":
        print("\n".join("   said: " + s for s in r["out"]["said"]))
        check("cm5: no lid pillar through the M.2 standoff (the build says so)", has(r["out"]["said"], "no lid pillar", "M70"), r["out"]["said"])
        v = judge("cm5")
        check("cm5: nothing of the case cuts into a part", not has(v["problems"], "cuts into"), v["problems"])
        check("cm5: the HDMI socket J501 is judged with what plugs in", has(v["problems"] + v["doubts"] + v["fine"], "J501", "HDMI"))
        look("cm5")
if "openair" in only:
    r = build("Openair", "openair")
    check("openair: no mounting holes, a part without a reference: builds", r["status"] == "ok", r.get("error", ""))
    if r["status"] == "ok":
        v = judge("openair")
        check("openair: parts without a 3D model close to the case are doubts", has(v["doubts"], "no 3D model"))
        check("openair: it names the USB-C socket and the DC jack", has(v["problems"] + v["doubts"] + v["fine"], "USB1", "USB-C") and has(v["problems"] + v["doubts"] + v["fine"], "DC1"))
        check("openair: the button and the LED: whether they can be reached or seen", has(v["doubts"] + v["fine"], "SW1", "button") and has(v["doubts"] + v["fine"], "LED2", "led"))
        look("openair")
    r = build("OpenairW", "openair", windows=["SW1", "LED2"])
    lid = read("out['n'] = len(doc.Lid.Shape.Solids); out['v'] = doc.Lid.Shape.isValid()")["out"] if r["status"] == "ok" else {}
    check("openair: windows for SW1 and LED2, which overlap, become one: the lid stays one solid", r["status"] == "ok" and lid == {"n": 1, "v": True}
          and any("one window" in x for x in r["out"]["said"]), (r.get("error"), lid, [x for x in r.get("out", {}).get("said", []) if "window" in x]))
if "feather" in only:
    r = build("Feather", "feather", openings=["J3", "J4", "J5"])
    check("feather: builds", r["status"] == "ok", r.get("error", ""))
    if r["status"] == "ok":
        read(cells({"Params.gap": 2.5}))
        v = judge("feather")
        check("feather: the USB-C plug (12.85 x 7.0) passes the opening, said in words", has(v["fine"] + v["doubts"], "J3", "USB-C", "takes the plug"), v["problems"])
        look("feather")
raise SystemExit(summary())
