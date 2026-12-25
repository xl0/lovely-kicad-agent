"""An example case for any board that `fc board` described: a base and a lid; the board held at its mounting holes
(standoffs below, lid pillars above, screws through) or, without holes, clamped at its corners (posts below, pins
above, a lid that holds by its lip); an opening in the walls for every part that needs one, sized for what plugs in;
windows in the lid for parts named. A starting point to adapt, not the case: read references/case.md first.

    fc edit "Case around the board" --new-doc Case <<EOF
    exec(open('/abs/path/references/case_example.py').read())
    out['said'] = build(doc, '/abs/path/facts-dir', windows=['P3'])
    EOF

build() returns what it decided, in words: read it to the person; `fc check` then says whether the case is usable.
"""

PARAMS = [("wall", 2.2, "wall thickness"), ("floor", 2.0, "floor and lid top"), ("gap", 2.0, "board edge to inner wall"),
          ("gap_l", "=gap", "gap on the left (a side of its own: a plug that must reach out)"), ("gap_r", "=gap", ""),
          ("gap_f", "=gap", ""), ("gap_b", "=gap", ""),
          ("standoff_h", 6.0, "floor top to board bottom"), ("boss_wall", 2.0, "around a screw"),
          ("pilot_ratio", 0.8, "pilot hole / board hole, thread-forming screws"), ("screw_clear", 0.2, "screw hole - board hole"),
          ("clamp_in", 2.5, "boards without holes: clamp points this far in from the corners"), ("clamp_d", 5.0, ""),
          ("top_space", 15.0, "board top to lid ceiling"), ("lip_h", 3.0, ""), ("lip_w", 1.2, ""), ("lip_gap", 0.2, ""),
          ("conn_gap", 0.6, "around an opening, beyond what plugs in"), ("corner_r", 4.0, "outer corners"),
          ("window_gap", 1.0, "")]

OX0, OY0 = "Board.wl - Params.gap_l - Params.wall", "Board.wf - Params.gap_f - Params.wall"
OX1, OY1 = "Board.wr + Params.gap_r + Params.wall", "Board.wb + Params.gap_b + Params.wall"
IX0, IY0, IX1, IY1 = "Board.wl - Params.gap_l", "Board.wf - Params.gap_f", "Board.wr + Params.gap_r", "Board.wb + Params.gap_b"
LIP = "(Params.lip_gap + Params.lip_w)"
WALL_AT = {"left": OX0, "right": OX1, "front": OY0, "back": OY1}
ALONG = {"left": (IY0, IY1), "right": (IY0, IY1), "front": (IX0, IX1), "back": (IX0, IX1)}   # openings stay between the other walls
GAP_OF = {"left": "gap_l", "right": "gap_r", "front": "gap_f", "back": "gap_b"}


def build(doc, facts_dir, windows=(), openings=None, plungers=()):
    """windows: parts the lid leaves open (their courtyard). openings: edge parts the walls let through (default: every
    connector, and the board itself where it is a plug). plungers: buttons pressed through the lid by a printed plunger
    (a body PlungerREF in its window, held under the lid by a flange). Returns lines saying what was decided and why."""
    windows = list(windows) + [r for r in plungers if r not in windows]
    import Part
    said = []
    case.sheet(doc, "Params", PARAMS)
    f, plan = case.board(doc, facts_dir, boxes=windows, openings=openings)
    tops = {r: checks.part_top(doc, f, r) for r in plungers}
    if tops:
        case.sheet(doc, "Params", PARAMS + [("%s_top" % r, round(z, 2), "top of %s (%s): where its plunger starts" % (r, how))
                                            for r, (z, how) in tops.items()])
    solids = checks.parts(doc)
    t = f["board"]["thickness"]
    tall = checks.tallest(doc, f)
    above, below = tall["top"][0], tall["bottom"][0]
    if tall["top"][1]:
        said.append("the lid's height is set by %s, %.1f mm above the board (%s); Params.top_space leaves 3 mm over it"
                    % (tall["top"][1], above, tall["top"][2]))
    if tall["bottom"][1] and below + 2 > 6:
        said.append("room below the board set by %s, %.1f mm (%s); check Params.standoff_h" % (tall["bottom"][1], below, tall["bottom"][2]))
    doc.Params.set(doc.Params.getCellFromAlias("top_space"), "%.1f" % (above + 3))
    doc.Params.set(doc.Params.getCellFromAlias("standoff_h"), "%.1f" % max(6, below + 2))
    for ref, e in plan.items():
        if e["kind"] == "board-plug":   # tight to the plug's root on that side, so that as much of it as can sticks out
            doc.Params.set(doc.Params.getCellFromAlias(GAP_OF[e["side"]]), "0.3")
            said.append("%s: the board itself is the plug (%s): the %s wall stands at its root, gap 0.3 mm there"
                        % (ref, e["plug"]["name"], e["side"]))
    doc.recompute()
    lip = not any(e["kind"] == "board-plug" for e in plan.values())
    if not lip:
        said.append("no lip on the lid: on the side where the board is the plug it reaches the wall, a lip would sit on it")
    for ref, e in plan.items():
        if e["kind"] == "board-plug":
            continue                                  # said above
        if e["opening"]:
            if not e["model"]:
                said.append("%s (%s) has no 3D model: its opening follows its courtyard, %.1f mm high (a guess)"
                            % (ref, e["kind"], e.get("guessed_height", 0)))
            if not e["plug"] or not e["plug"].get("w"):
                said.append("%s (%s, %s): %s; its opening fits the part only" % (ref, e["kind"], e["lib"].split(":")[-1],
                            e["plug"]["name"] if e["plug"] else "what plugs into it is not known: ask"))
        else:
            said.append("%s at the %s edge: no opening, %s" % (ref, e["side"], e["why"]))

    holes = checks.holes_of(doc.Board)
    outside = [h["ref"] for h in f["holes"] if not any(abs(float(doc.Board.get("h%dx" % i)) - h["x"]) < 1e-6
                                                         and abs(float(doc.Board.get("h%dy" % i)) - h["y"]) < 1e-6 for i in holes)]
    if outside:
        said.append("holes outside the walls, not used: %s" % ", ".join(outside))
    if holes:   # (x, y, diameter, what to call it): formulas
        refs = {(h["x"], h["y"]): h["ref"] for h in f["holes"]}
        pts = [("Board.h%dx" % i, "Board.h%dy" % i, "Board.h%dd + 2 * Params.boss_wall" % i,
                refs[(float(doc.Board.get("h%dx" % i)), float(doc.Board.get("h%dy" % i)))]) for i in holes]
    else:
        said.append("no mounting holes: the board is clamped at its corners, between posts in the base and pins in the lid")
        pts = [(x, y, "Params.clamp_d", "corner %d" % (2 * i + j + 1))      # inside the walls: a plug of the board sticks out
               for i, x in enumerate(("Board.wl + Params.clamp_in", "Board.wr - Params.clamp_in"))
               for j, y in enumerate(("Board.wf + Params.clamp_in", "Board.wb - Params.clamp_in"))]

    def clear_of_parts(x, y, d, z0, z1):
        """The parts a cylinder there would cut into: by their 3D models, and by their courtyards (3 mm high) for parts
        that have none."""
        cyl = Part.makeCylinder(case.value(doc, d) / 2, z1 - z0, App.Vector(case.value(doc, x), case.value(doc, y), z0))
        hit = {checks.part_of(doc, s) for s in solids if s.BoundBox.intersect(cyl.BoundBox) and cyl.common(s).Volume > 1e-3}
        for ref, p in f["parts"].items():
            if p["models"] and not all(m.lower().endswith((".wrl", ".vrml")) for m in p["models"]):
                continue
            if "MountingHole" in p["lib"]:
                continue                              # the hole itself
            bx0, by0, bx1, by1 = p["box"]
            zb = t if p["layer"] == "top" else -3.0
            if bx1 - bx0 > 0.01 and by1 - by0 > 0.01:
                prism = Part.makeBox(bx1 - bx0, by1 - by0, 3.0, App.Vector(bx0, by0, zb))
                if cyl.common(prism).Volume > 1e-3:
                    hit.add(ref + " (no 3D model: by its courtyard)")
        return sorted(hit)
    under, over = [], []
    for k, (x, y, d, label) in enumerate(pts):
        hit = clear_of_parts(x, y, d, -case.value(doc, "Params.standoff_h"), 0)
        if hit:
            said.append("%s: no standoff, it would cut into %s under the board" % (label, ", ".join(hit)))
        else:
            under.append(k)
        hit = clear_of_parts(x, y, d, t, t + case.value(doc, "Params.top_space"))
        if hit:
            said.append("%s: no lid pillar, it would cut into %s: the board is held there from below only" % (label, ", ".join(hit)))
        else:
            over.append(k)
    corners = lambda: [(case.value(doc, a), case.value(doc, b)) for a in (OX0, OX1) for b in (OY0, OY1)]

    # Base: floor and walls up to the board's top, standoffs (or corner posts) with pilot holes, openings
    base = doc.addObject("PartDesign::Body", "Base")
    s = case.sketch(base, "BaseOutline", "XY", "-(Params.standoff_h + Params.floor)")
    case.rect(s, "outer", (OX0, OY0), (OX1, OY1))
    shell = case.extrude(base, "Pad", "BaseShell", s, "Params.standoff_h + Params.floor + Board.thick", toward=(0, 0, 1))
    case.fillet_edges(base, "BaseCorners", shell, case.vertical_edges(shell.Shape, corners()), "Params.corner_r")
    s = case.sketch(base, "Cavity", "XY", "Board.thick")
    case.rect(s, "inner", (IX0, IY0), (IX1, IY1))
    case.extrude(base, "Pocket", "CavityPocket", s, "Board.thick + Params.standoff_h", toward=(0, 0, -1))
    if under:
        s = case.sketch(base, "Standoffs", "XY", "-Params.standoff_h")
        for k in under:
            case.circle(s, "so%d" % (k + 1), pts[k][:2], pts[k][2])
        case.extrude(base, "Pad", "StandoffPads", s, "Params.standoff_h", toward=(0, 0, 1))
        if holes:
            s = case.sketch(base, "Pilots", "XY", "0")
            for k in under:
                case.circle(s, "pilot%d" % (k + 1), pts[k][:2], "Board.h%dd * Params.pilot_ratio" % holes[k])
            case.extrude(base, "Pocket", "PilotHoles", s, "Params.standoff_h + Params.floor - 1.2", toward=(0, 0, -1))
    sides = {}
    for ref, e in plan.items():
        if e["opening"]:
            sides.setdefault(e["side"], []).append(ref)
    groups = {}
    gap = case.value(doc, "Params.conn_gap")
    for side, refs in sides.items():   # parts side by side whose openings would leave less than 1.5 mm of wall share one
        refs.sort(key=lambda r: float(doc.Board.get(r + "_a0")))
        gs = [[refs[0]]]
        for r in refs[1:]:
            if float(doc.Board.get(r + "_a0")) - max(float(doc.Board.get(x + "_a1")) for x in gs[-1]) < 2 * gap + 1.5:
                gs[-1].append(r)
            else:
                gs.append([r])
        groups[side] = [tuple(g) if len(g) > 1 else g[0] for g in gs]
    plug_sides = {e["side"] for e in plan.values() if e["kind"] == "board-plug"}
    depth = lambda side: "Params.wall + 0.2"       # at least through the wall; wall_cut goes on to the parts' faces
    for side, refs in sorted(groups.items()):
        case.wall_cut(base, "Base%sOpenings" % side.title(), side, WALL_AT[side], refs, depth=depth(side), within=ALONG[side])

    # Lid: top and walls from the board's top up, a lip into the base, pillars (or pins) down to the board, openings
    lid = doc.addObject("PartDesign::Body", "Lid")
    s = case.sketch(lid, "LidOutline", "XY", "Board.thick")
    case.rect(s, "outer", (OX0, OY0), (OX1, OY1))
    shell = case.extrude(lid, "Pad", "LidShell", s, "Params.top_space + Params.floor", toward=(0, 0, 1))
    case.fillet_edges(lid, "LidCorners", shell, case.vertical_edges(shell.Shape, corners()), "Params.corner_r")
    s = case.sketch(lid, "LidCavity", "XY", "Board.thick")
    if lip:     # the lid's wall as thick as the base's plus the lip, which hangs from it
        case.rect(s, "inner", ("%s + %s" % (IX0, LIP), "%s + %s" % (IY0, LIP)), ("%s - %s" % (IX1, LIP), "%s - %s" % (IY1, LIP)))
    else:
        case.rect(s, "inner", (IX0, IY0), (IX1, IY1))
    case.extrude(lid, "Pocket", "LidCavityPocket", s, "Params.top_space", toward=(0, 0, 1))
    if lip:
        s = case.sketch(lid, "Lip", "XY", "Board.thick")
        a = "Params.lip_gap"
        case.rect(s, "lipout", ("%s + %s" % (IX0, a), "%s + %s" % (IY0, a)), ("%s - %s" % (IX1, a), "%s - %s" % (IY1, a)))
        case.rect(s, "lipin", ("%s + %s" % (IX0, LIP), "%s + %s" % (IY0, LIP)), ("%s - %s" % (IX1, LIP), "%s - %s" % (IY1, LIP)))
        case.extrude(lid, "Pad", "LipPad", s, "Params.lip_h", toward=(0, 0, -1))
    if over:
        s = case.sketch(lid, "Pillars", "XY", "Board.thick + Params.top_space")
        for k in over:
            case.circle(s, "pil%d" % (k + 1), pts[k][:2], pts[k][2])
        case.extrude(lid, "Pad", "PillarPads", s, "Params.top_space", toward=(0, 0, -1))
        if holes:
            s = case.sketch(lid, "ScrewHoles", "XY", "Board.thick + Params.top_space + Params.floor")
            for k in over:
                case.circle(s, "screw%d" % (k + 1), pts[k][:2], "Board.h%dd + Params.screw_clear" % holes[k])
            case.extrude(lid, "Pocket", "ScrewCut", s, None, toward=(0, 0, -1), through=True)
    if windows:   # windows that would overlap or touch become one (overlapping profiles would split the lid)
        g = "Params.window_gap"
        gap_w = case.value(doc, g)
        box = lambda r: [f["parts"][r]["box"][0] - gap_w, f["parts"][r]["box"][1] - gap_w,
                         f["parts"][r]["box"][2] + gap_w, f["parts"][r]["box"][3] + gap_w]
        groups_w = []
        for ref in windows:
            b = box(ref)
            hit = [grp for grp in groups_w if any(b[0] <= box(o)[2] + 0.5 and box(o)[0] <= b[2] + 0.5 and
                                                     b[1] <= box(o)[3] + 0.5 and box(o)[1] <= b[3] + 0.5 for o in grp)]
            merged = [ref] + [o for grp in hit for o in grp]
            groups_w = [grp for grp in groups_w if grp not in hit] + [merged]
        s = case.sketch(lid, "Windows", "XY", "Board.thick + Params.top_space + Params.floor")
        for grp in groups_w:
            ext = lambda k, fn: "%s(%s)" % (fn, ", ".join("Board.%s_box_%s" % (r, k) for r in grp)) if len(grp) > 1 else "Board.%s_box_%s" % (grp[0], k)
            case.rect(s, "_".join(grp).lower(), ("%s - %s" % (ext("x0", "min"), g), "%s - %s" % (ext("y0", "min"), g)),
                      ("%s + %s" % (ext("x1", "max"), g), "%s + %s" % (ext("y1", "max"), g)))
            if len(grp) > 1:
                said.append("windows for %s overlap: one window for them" % " and ".join(grp))
        case.extrude(lid, "Pocket", "WindowsCut", s, None, toward=(0, 0, -1), through=True)
    for side, refs in sorted(groups.items()):
        case.wall_cut(lid, "Lid%sOpenings" % side.title(), side, WALL_AT[side], refs, depth=depth(side),
                      zmin="Board.thick - Params.lip_h - 1" if lip else None, within=ALONG[side])
    doc.recompute()
    for ref in plungers:    # a rod through the window, 0.3 mm clear of it, 1 mm out of the lid; a flange at its foot, 0.3 mm
                            # over the button, keeps it in (printed flange down: no overhang)
        b = lambda k: "Board.%s_box_%s" % (ref, k)
        g = "Params.window_gap"
        body = doc.addObject("PartDesign::Body", "Plunger%s" % ref)
        sk = case.sketch(body, "Rod%s" % ref, "XY", "Params.%s_top + 0.3" % ref)
        case.rect(sk, "rod", ("%s - %s + 0.3" % (b("x0"), g), "%s - %s + 0.3" % (b("y0"), g)),
                  ("%s + %s - 0.3" % (b("x1"), g), "%s + %s - 0.3" % (b("y1"), g)))
        case.extrude(body, "Pad", "Rod%sPad" % ref, sk, "Board.thick + Params.top_space + Params.floor + 1 - Params.%s_top - 0.3" % ref,
                     toward=(0, 0, 1))
        sk = case.sketch(body, "Flange%s" % ref, "XY", "Params.%s_top + 0.3" % ref)
        case.rect(sk, "flange", ("%s - %s - 1.5" % (b("x0"), g), "%s - %s - 1.5" % (b("y0"), g)),
                  ("%s + %s + 1.5" % (b("x1"), g), "%s + %s + 1.5" % (b("y1"), g)))
        case.extrude(body, "Pad", "Flange%sPad" % ref, sk, "1.2", toward=(0, 0, 1))
        said.append("%s: a printed plunger (Plunger%s), put in from inside before the lid goes on; check it with fc check "
                    "Base Lid Plunger%s" % (ref, ref, ref))
    doc.recompute()
    return said
