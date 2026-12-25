#!/usr/bin/env python3 -I
"""Overlapping zones of one net with different priority: the lower fills what the higher leaves open (as upstream does).

    agent-loop/kicad/zone_priority.py dist/NAME          (check.py runs it as 'zone-priority')

A board of a zone "Lower" (priority 0) and three zones of the same net and priority 1 inside it, which leave copper open
by a thermal gap of 2 mm, a clearance of 3 mm around a pad of another net, and by having no room at all. kicad-cli fills
the zones; the lower one must pour into all three. The same board is the test of issue 25366 (a fix that is NOT wanted:
it keeps the lower zone out of the higher one's outline), so a build that has that fix fails here.
Ends with 1 if a point that must be copper is not.
"""
import os, re, subprocess, sys, tempfile

PAD = '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "%s") (uuid "25366000-0000-4000-8000-0000000000%02d"))'
BOARD = '''(kicad_pcb (version 20261031) (generator "pcbnew") (generator_version "10.99")
 (general (thickness 1.6) (legacy_teardrops no)) (paper "A4")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
 (setup (pad_to_mask_clearance 0))
 (footprint "SameNet" (layer "F.Cu") (uuid "25366000-0000-4000-8000-000000000001") (at 60 60) (attr smd) %s)
 (footprint "OtherNet" (layer "F.Cu") (uuid "25366000-0000-4000-8000-000000000003") (at 80 60) (attr smd) %s)
 (footprint "OtherNetSmall" (layer "F.Cu") (uuid "25366000-0000-4000-8000-000000000005") (at 95 60) (attr smd) %s)
''' % (PAD % ("A", 2), PAD % ("B", 4), PAD % ("B", 6))

def zone(n, name, prio, box, clearance, gap):
    x0, y0, x1, y1 = box
    return f'''(zone (net "A") (layer "F.Cu") (uuid "25366000-0000-4000-8000-0000000000{n:02d}") (name "{name}")
 (hatch edge 0.5) (priority {prio}) (connect_pads (clearance {clearance})) (min_thickness 0.25)
 (fill yes (thermal_gap {gap}) (thermal_bridge_width 0.5))
 (polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))
'''

BOARD += zone(7, "Lower", 0, (50, 50, 100, 70), 0.2, 0.2)
BOARD += zone(8, "Thermal", 1, (52, 52, 68, 68), 0.2, 2)
BOARD += zone(9, "Clearance", 1, (72, 52, 88, 68), 3, 0.2)
BOARD += zone(10, "No room", 1, (93, 58, 97, 62), 3, 0.2) + ")\n"

# Where the lower zone must have copper: inside each higher zone, where that has none, clear of the pad
CHECKS = {"Thermal": (58.5, 58.5), "Clearance": (80, 62.5), "No room": (93.6, 58.6)}


def inside(polys, x, y):
    """Even-odd over all outline and hole rings of the filled polygons (kicad_pcb text) of one zone."""
    n = 0
    for ring in polys:
        for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                n += 1
    return n % 2 == 1


def fills(text):
    """{zone name: [rings]} of the F.Cu fills; a zone's text is (zone ... (filled_polygon ...)...)"""
    out = {}
    for z in text.split("(zone")[1:]:
        name = re.search(r'\(name "([^"]*)"\)', z).group(1)
        out[name] = [[(float(a), float(b)) for a, b in re.findall(r"\(xy ([-\d.]+) ([-\d.]+)\)", p)]
                     for p in re.findall(r"\(filled_polygon.*?\(pts(.*?)\)\s*\)", z, re.S)]
    return out


def run(prefix, ok):
    """Fill the board with kicad-cli of the install at prefix; ok(what, good, info='') hears each finding."""
    with tempfile.TemporaryDirectory() as tmp:
        board = f"{tmp}/zones.kicad_pcb"
        open(board, "w").write(BOARD)
        env = dict(os.environ, HOME=tmp, KICAD_CONFIG_HOME=f"{tmp}/cfg", XDG_DATA_HOME=f"{tmp}/data", XDG_CONFIG_HOME=f"{tmp}/xdg")
        r = subprocess.run([f"{prefix}/bin/kicad-cli", "pcb", "drc", "--refill-zones", "--save-board", "-o", f"{tmp}/drc.rpt", board],
                           env=env, capture_output=True, text=True)
        ok("kicad-cli fills the zones", r.returncode == 0, r.stdout + r.stderr)
        if r.returncode:
            return
        z = fills(open(board).read())
    for name, (x, y) in CHECKS.items():
        ok(f"lower zone has copper at ({x}, {y}) inside zone '{name}'", inside(z["Lower"], x, y))
    ok("zone 'No room' has no copper", not z["No room"])


def zones(path):
    """Overlapping zones of one net: the lower one fills what the higher leaves open (25366 must not be in)."""
    import support
    run(os.path.realpath(os.environ["KICAD_AGENT_PREFIX"]), support.ok)


if __name__ == "__main__":
    failed = []

    def report(what, good, info=""):
        print(("ok    " if good else "FAIL  ") + what + (f"  [{str(info)[:300]}]" if info and not good else ""))
        failed.extend([] if good else [what])

    run(os.path.realpath(sys.argv[1]), report)
    sys.exit(1 if failed else 0)
