"""Checks of a case against its board, for the agent's code as `checks`. Each answers a question a person would ask.
  verdict(doc, bodies, flip=(), verbose=False)   can it be printed, put together and used: {ready, problems, doubts,
                                  fine, not_checked, text}; text: one line, the problems, the doubts grouped by kind
                                  (verbose: one by one, and what is fine). A doubt is something the person has to do or know
  report(doc, bodies, flip=())    the raw measurements below, for the bodies (names); flip: bodies printed upside down
  bodies(doc, names)              valid, one solid each, volume, objects in error
  interference(doc, body)         board parts (solids of BoardModel, not the board itself) the body cuts into
  nearest(doc, body)              the nearest board part, mm
  overlap(doc, a, b)              volume two bodies share
  openings(doc, names)            for each edge part of the Board sheet: case material where it passes the wall
  walls(body, min_wall)           how thin the material gets, on horizontal and vertical sections (walls, floors, tops)
  screws(doc, base, lid, facts)   is the board held, and at each hole the case uses: standoff, pilot hole, lid screw
                                  hole on the hole's axis (where BoardModel now is), something for the screw to bite
  overhangs(body, flip)           faces facing down by more than 45 deg in print position, not on the bed
"""
import FreeCAD as App
import Part

V = App.Vector


def _sheet(doc):
    return doc.getObject("Board")


def aliases(sheet):
    """The aliases a spreadsheet has (they are not among its PropertiesList)."""
    return [a for a in (sheet.getAlias(c) for c in sheet.getUsedCells()) if a]


def holes_of(B):
    """Numbers of the mounting holes in the Board sheet (h1x, h2x, ...)."""
    i = 1
    while B.getCellFromAlias("h%dx" % i):
        i += 1
    return list(range(1, i))


def parts(doc):
    """The board's part solids, without the board itself (which standoffs and pillars touch on purpose)."""
    B = _sheet(doc)
    w, h = float(B.xmax) - float(B.xmin), float(B.ymax) - float(B.ymin)
    return [s for s in doc.BoardModel.Shape.Solids
            if not (abs(s.BoundBox.XLength - w) < 0.5 and abs(s.BoundBox.YLength - h) < 0.5)]


def part_top(doc, f, ref):
    """How high a part reaches on its side: (z of its top, or bottom for a part underneath; how it is known)."""
    import agent_parts
    p = f["parts"][ref]
    sols = [s for s in parts(doc) if part_of(doc, s, f) == ref]
    t = float(_sheet(doc).thick)
    top = p["layer"] == "top"
    if sols:
        return (max(s.BoundBox.ZMax for s in sols) if top else min(s.BoundBox.ZMin for s in sols)), "its 3D model"
    h, why = agent_parts.height(agent_parts.kind(p.get("ref", ref), p["lib"], p["value"])[0], p["lib"])
    return (t + h if top else -h), "no 3D model, %s: %g mm" % (why, h)


def tallest(doc, f):
    """The part that stands highest on each side of the board: {'top' | 'bottom': (mm from the board's face, ref, how
    known)}; by 3D model, or without one by its kind (agent_parts.height)."""
    import agent_parts
    t = float(_sheet(doc).thick)
    tall = {"top": (0.0, None, ""), "bottom": (0.0, None, "")}
    for sol in parts(doc):
        ref = part_of(doc, sol, f)
        if sol.BoundBox.ZMax - t > tall["top"][0]:
            tall["top"] = (sol.BoundBox.ZMax - t, ref, "its 3D model")
        if -sol.BoundBox.ZMin > tall["bottom"][0]:
            tall["bottom"] = (-sol.BoundBox.ZMin, ref, "its 3D model")
    for ref, p in f["parts"].items():
        if p["models"] and not all(m.lower().endswith((".wrl", ".vrml")) for m in p["models"]):
            continue
        k = agent_parts.kind(p.get("ref", ref), p["lib"], p["value"])[0]
        if k == "mechanical" or p["box"][2] - p["box"][0] < 0.01:
            continue
        h, why = agent_parts.height(k, p["lib"])
        if h > tall[p["layer"]][0]:
            tall[p["layer"]] = (h, ref, "no 3D model: " + why)
    return tall


def _at(s):
    c = s.BoundBox.Center
    return [round(c.x, 1), round(c.y, 1), round(c.z, 1)]


class CheckError(Exception):
    pass


def _body(doc, n):
    b = doc.getObject(n)
    if b is None or not hasattr(b, "Shape"):
        shapes = [o.Name for o in doc.Objects if o.TypeId == "PartDesign::Body" or (o.isDerivedFrom("Part::Feature") and not o.InList)]
        raise CheckError("no body %r in %s; there are: %s" % (n, doc.Name, ", ".join(shapes) or "none"))
    return b


def bodies(doc, names):
    r = {}
    for n in names:
        b = _body(doc, n)
        r[n] = dict(valid=b.Shape.isValid(), solids=len(b.Shape.Solids), volume=round(b.Shape.Volume, 1),
                    errors=[o.Name for o in b.Group if "Invalid" in o.State or "Error" in o.State])
    return r


def interference(doc, name):
    sh = doc.getObject(name).Shape
    hits = []
    for s in parts(doc):
        if sh.BoundBox.intersect(s.BoundBox):
            v = sh.common(s).Volume
            if v > 1e-3:
                hits.append(dict(at=_at(s), volume=round(v, 3)))
    return hits


def nearest(doc, name):
    sh = doc.getObject(name).Shape
    bb = sh.BoundBox
    bb.enlarge(3)
    best = None
    for s in parts(doc):
        if bb.intersect(s.BoundBox):
            d = sh.distToShape(s)[0]
            if best is None or d < best[0]:
                best = (d, _at(s))
    return dict(mm=round(best[0], 3), at=best[1]) if best else None


def overlap(doc, a, b):
    return round(doc.getObject(a).Shape.common(doc.getObject(b).Shape).Volume, 3)


def openings(doc, names):
    """Edge parts (REF_a0 .. REF_out in the Board sheet) blocked by case material where they pass the wall: {ref: mm3}."""
    B = _sheet(doc)
    refs = sorted({a[:-4] for a in aliases(B) if a.endswith("_out")})
    blocked = {}
    for ref in refs:
        g = lambda k: float(B.get("%s_%s" % (ref, k)))
        a0, a1, z0, z1, out = g("a0"), g("a1"), g("z0"), g("z1"), g("out")
        x0, x1, y0, y1 = float(B.xmin), float(B.xmax), float(B.ymin), float(B.ymax)
        # from the part's outermost point to 1 mm inside the board's edge (a part set back: its front 3 mm)
        side = min((("left", abs(out - x0) if out <= x0 + 3 else 1e9), ("right", abs(out - x1) if out >= x1 - 3 else 1e9),
                    ("front", abs(out - y0) if out <= y0 + 3 else 1e9), ("back", abs(out - y1) if out >= y1 - 3 else 1e9)),
                   key=lambda t: t[1])[0]
        if side in ("left", "right"):
            lo, hi = (out, max(x0 + 1, out + 3)) if side == "left" else (min(x1 - 1, out - 3), out)   # as case.crossing
            probe = Part.makeBox(max(hi - lo, 0.1), a1 - a0, z1 - z0, V(lo, a0, z0))
        else:
            lo, hi = (out, max(y0 + 1, out + 3)) if side == "front" else (min(y1 - 1, out - 3), out)
            probe = Part.makeBox(a1 - a0, max(hi - lo, 0.1), z1 - z0, V(a0, lo, z0))
        v = sum(doc.getObject(n).Shape.common(probe).Volume for n in names)
        if v > 1e-3:
            blocked[ref] = round(v, 3)
    return blocked


def _grow(wire, d):
    """The face inside a closed wire, grown by d (shrunk if d < 0); None if nothing is left. Which way makeOffset2D
    goes depends on the wire's direction (a hole's runs the other way), so the result is checked by its area; and it
    gets faces with holes wrong, so holes are grown and shrunk on their own."""
    f = Part.Face(wire)

    def off(x):
        try:
            return f.makeOffset2D(x, join=0)
        except (Part.OCCError, App.Base.CADKernelError):   # shrunk past its middle: "offset result has no wires"
            return None
    r = off(d)
    if r is None or (r.Area - f.Area) * d < 0:
        r = off(-d)
        if r is not None and (r.Area - f.Area) * d < 0:
            r = None
    return r


def _union(faces):
    faces = [f for f in faces if f is not None and not f.isNull()]
    return faces[0].multiFuse(faces[1:]).removeSplitter() if len(faces) > 1 else faces[0] if faces else None


def _thin(face, w):
    """Where `face` (planar, maybe with holes) is narrower than w: what an opening (shrink by w/2, grow back) takes
    away. [(area, centre)]"""
    r = w / 2
    holes = [h for h in face.Wires if not h.isSame(face.OuterWire)]
    eroded = _grow(face.OuterWire, -r)
    if eroded is not None and holes:
        grown = _union([_grow(h, r) for h in holes])
        eroded = eroded.cut(grown) if grown is not None else eroded
    back = []
    for e in (eroded.Faces if eroded is not None else []):
        g = _grow(e.OuterWire, r)
        inner = _union([_grow(h, -r) for h in e.Wires if not h.isSame(e.OuterWire)])
        back.append(g.cut(inner) if inner is not None else g)
    opened = _union(back)
    lost = face.cut(opened) if opened is not None else face
    corners = _square_corners(face)
    return [(f.Area, f.CenterOfMass) for f in lost.Faces
            if f.Area > 0.01 and not any((f.CenterOfMass - v).Length < r for v in corners)]   # smaller: offset noise


def _square_corners(face, least=80):
    """Vertices where two straight edges meet at `least` degrees or more: an opening rounds them off a little, which
    is no thin wall (an acute wedge, or a line running into an arc as at a breach, is)."""
    out = []
    for v in face.Vertexes:
        es = [e for e in face.Edges if type(e.Curve).__name__ == "Line"
              and any((x.Point - v.Point).Length < 1e-7 for x in e.Vertexes)]
        if len(es) != 2:
            continue
        d = []
        for e in es:
            a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
            d.append((b - a) if (a - v.Point).Length < 1e-7 else (a - b))
        if d[0].getAngle(d[1]) * 57.2958 >= least:
            out.append(v.Point)
    return out


def walls(name_or_shape, min_wall=0.8, doc=None, step=1.0, across=7):
    """How thin the material gets: on horizontal sections every `step` mm (walls), and on `across` vertical sections
    each way (floors, lid tops). Material narrower than `min_wall` (a cavity breaking through a rounded corner, a floor
    or a top too thin) shows as area lost to an opening by min_wall. {thin: [[x, y, z, mm2, 'wall' or 'floor']], the
    biggest first; 'floor': found on vertical sections only (a floor or a top)}."""
    sh = name_or_shape if isinstance(name_or_shape, Part.Shape) else doc.getObject(name_or_shape).Shape
    bb = sh.BoundBox
    cuts = []
    z = bb.ZMin + step / 2 + 0.0137              # off round heights, where faces of the model lie
    while z < bb.ZMax:
        cuts.append((V(0, 0, 1), z))
        z += step
    for k in range(across):
        cuts.append((V(1, 0, 0), bb.XMin + bb.XLength * (k + 0.5) / across + 0.0131))
        cuts.append((V(0, 1, 0), bb.YMin + bb.YLength * (k + 0.5) / across + 0.0129))
    thin = []
    for n, d in cuts:
        wires = [w for w in sh.slice(n, d) if w.isClosed()]
        if not wires:
            continue
        for f in Part.makeFace(wires, "Part::FaceMakerBullseye").Faces:
            thin += [[round(c.x, 1), round(c.y, 1), round(c.z, 1), round(a, 2), "wall" if n.z else "floor"] for a, c in _thin(f, min_wall)]
    if any(t[4] == "wall" for t in thin):          # a wall's thin spot shows on vertical sections too: it is a wall
        thin = [t for t in thin if t[4] == "wall"]
    return dict(thin=sorted(thin, key=lambda t: -t[3])[:12])


def overhangs(name_or_shape, flip=False, doc=None, limit=0.7071):
    sh = name_or_shape if isinstance(name_or_shape, Part.Shape) else doc.getObject(name_or_shape).Shape
    bed = sh.BoundBox.ZMax if flip else sh.BoundBox.ZMin
    out = []
    for i, f in enumerate(sh.Faces):
        u0, u1, v0, v1 = f.ParameterRange
        n = f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        nz = -n.z if flip else n.z
        if nz < -limit and abs(f.CenterOfMass.z - bed) > 1e-3:
            c = f.CenterOfMass
            out.append(dict(face="Face%d" % (i + 1), area=round(f.Area, 1), at=[round(c.x, 1), round(c.y, 1), round(c.z, 1)],
                            size=[round(f.BoundBox.XLength, 1), round(f.BoundBox.YLength, 1)]))
    return sorted(out, key=lambda o: -o["area"])


def facts(doc):
    """(facts, plan) that case.board kept on BoardModel, or (None, None) for a document that is no case."""
    import json
    m = doc.getObject("BoardModel")
    if m is None or doc.getObject("Board") is None or "Facts" not in m.PropertiesList:
        return None, None
    return json.loads(m.Facts), json.loads(m.Plan)


def part_of(doc, solid, f=None):
    """The reference of the part a solid of BoardModel belongs to: the part whose courtyard holds the solid's middle,
    on the board's side the solid is on (the smallest such box); else 'a part at x, y'."""
    f = f or facts(doc)[0]
    c = solid.BoundBox.Center
    side = "top" if c.z > float(_sheet(doc).thick) / 2 else "bottom"
    best = None
    for ref, p in (f or {}).get("parts", {}).items():
        x0, y0, x1, y1 = p["box"]
        if x0 - 0.3 <= c.x <= x1 + 0.3 and y0 - 0.3 <= c.y <= y1 + 0.3 and p["layer"] == side:
            area = (x1 - x0) * (y1 - y0)
            if best is None or area < best[0]:
                best = (area, ref)
    return best[1] if best else "a part at %.1f, %.1f" % (c.x, c.y)


def _where(doc, f, p):
    """Words for a place in the case: near which mounting hole, or wall."""
    B = _sheet(doc)
    i = 1
    while B.getCellFromAlias("h%dx" % i):
        x, y, d = float(B.get("h%dx" % i)), float(B.get("h%dy" % i)), float(B.get("h%dd" % i))
        if (V(x, y, p.z) - p).Length < d / 2 + 4:
            return "at %s" % _hole_ref(B, i)
        i += 1
    return "at %.1f, %.1f, z %.1f" % (p.x, p.y, p.z)


def _hole_ref(B, i):
    """The KiCad reference noted beside a hole's cells."""
    cell = B.getCellFromAlias("h%dx" % i)
    note = B.getContents("C" + cell[1:]).lstrip("'")
    return note.split(" ")[0] or "hole %d" % i


def collisions(doc, name, f=None):
    """Board parts body `name` cuts into, grouped by place: [(where, [refs], mm3)]."""
    f = f or facts(doc)[0]
    sh = _body(doc, name).Shape
    found = {}
    for s in parts(doc):
        if sh.BoundBox.intersect(s.BoundBox):
            c = sh.common(s)
            if c.Volume > 1e-3:
                w = _where(doc, f, c.BoundBox.Center)
                refs, vol = found.get(w, (set(), 0.0))
                refs.add(part_of(doc, s, f))
                found[w] = (refs, vol + c.Volume)
    return [(w, sorted(r), round(v, 1)) for w, (r, v) in found.items()]


def _outer(doc, side, names):
    """The coordinate of the case's outer surface on a side (from the bodies' boxes)."""
    bbs = [_body(doc, n).Shape.BoundBox for n in names]
    return {"left": min(b.XMin for b in bbs), "right": max(b.XMax for b in bbs),
            "front": min(b.YMin for b in bbs), "back": max(b.YMax for b in bbs)}[side]


def _face_words(depth):
    return "its face %.1f mm inside the outer surface" % depth if depth >= 0 else "it sticks out %.1f mm" % -depth


def plugs(doc, names, f, plan):
    """For every edge part: does the wall let it through, does what plugs in fit and reach.
    [(level, text, group, ref)]; level problem, doubt or fine; group: of doubts said together (verdict's GROUPS)."""
    from agent_case import SIDES
    B = _sheet(doc)
    shapes = [_body(doc, n).Shape for n in names]
    out, quiet = [], []
    for ref, e in sorted(plan.items()):
        side = e["side"]
        axis, sign = SIDES[side]
        what = "%s (%s)" % (ref, e["plug"]["name"] if e["plug"] else e["kind"])
        if not e["opening"]:
            if e["kind"] in ("button", "led"):
                continue                          # said by reach(): can it be pressed or seen
            if e["kind"] in ("passive", "ic", "testpoint", "mechanical") or e["why"] == "not asked for":
                quiet.append(ref)
            elif e["kind"] == "header":
                out.append(("fine", "%s at the %s edge: no opening, %s" % (what, side, e["why"]), None, ref))
            else:
                out.append(("doubt", "%s at the %s edge has no opening: %s" % (what, side, e["why"]),
                            "unknown" if e["kind"] == "unknown" else "ask_plug", ref))
            continue
        g = lambda k: float(B.get("%s_%s" % (ref, k)))
        a0, a1, z0, z1, face = g("a0"), g("a1"), g("z0"), g("z1"), g("out")
        outer = _outer(doc, side, names)
        depth = (face - outer) * -sign            # > 0: the part's face lies inside the outer surface

        def free(w, h, ac, zc):
            """Case material in a box w x h around (ac, zc) from the outer surface to the part's face."""
            lo, hi = sorted((outer, face))
            if hi - lo < 0.05 or w < 0.05 or h < 0.05:     # nothing between, or a part without extent (no courtyard)
                return 0.0
            if axis == 0:
                box = Part.makeBox(hi - lo, w, h, V(lo, ac - w / 2, zc - h / 2))
            else:
                box = Part.makeBox(w, hi - lo, h, V(ac - w / 2, lo, zc - h / 2))
            return sum(s.common(box).Volume for s in shapes)
        ac, zc = (a0 + a1) / 2, (z0 + z1) / 2
        if e["kind"] == "board-plug":
            need = e["plug"]["depth"]
            beyond = -depth                       # how far the board stands out of the case
            if free(a1 - a0 + 0.2, z1 - z0 + 0.2, ac, zc) > 1e-3:
                out.append(("problem", "%s: the %s wall closes the board where it should stick out" % (what, side), None, ref))
            elif beyond < need - 0.05:
                out.append(("doubt" if beyond > need / 2 else "problem",
                            "%s: %.1f mm of the board stands out; %s takes about %.1f: short by %.1f mm (no standard covers a bare "
                            "board as a plug); a thinner %s wall there gains it" % (what, beyond, e["plug"].get("socket", "a socket"),
                                                                                  need, need - beyond, side), None, ref))
            else:
                out.append(("fine", "%s: %.1f mm of the board stands out, a socket takes about %.1f" % (what, beyond, need), None, ref))
            continue
        blocked = free(a1 - a0, z1 - z0, ac, zc)
        if blocked > 1e-3 and depth > 0:
            out.append(("problem", "%s at the %s edge: the wall is closed in front of it (%.1f mm3 of case in the way)" % (what, side, blocked), None, ref))
            continue
        if not e["model"]:
            out.append(("doubt", "%s: no 3D model, its opening comes from the courtyard with a height of %.1f mm (a guess)"
                        % (ref, e.get("guessed_height", 0)), "guessed", ref))
        p = e["plug"]
        if p and p.get("w"):
            pw, ph = p["w"], p["h"]               # the plug as the table has it, whatever the build made
            if ph > pw and (z1 - z0) > (a1 - a0):
                pw, ph = ph, pw
            if depth <= 0.5:
                out.append(("fine", "%s at the %s: %s: the plug stays outside the case" % (what, side, _face_words(depth)), None, ref))
            elif free(max(pw - 0.1, 0.1), max(ph - 0.1, 0.1), ac, zc) < 1e-3:
                txt = "%s at the %s: the opening takes the plug (%g x %g); %s" % (what, side, pw, ph, _face_words(depth))
                out.append(("fine", txt, None, ref) if p["sure"] else ("doubt", txt + "; a typical size", "typical", ref))
            else:
                out.append(("problem", "%s at the %s: the plug's body (%g x %g) does not pass the opening, and %s: the plug will "
                            "not seat. Make the opening as big as the plug, the gap on that side smaller (Params.%s), or the wall "
                            "thinner around the opening" % (what, side, pw, ph, _face_words(depth),
                                                            {"left": "gap_l", "right": "gap_r", "front": "gap_f", "back": "gap_b"}[side]),
                            None, ref))
        elif p and p.get("w") == 0:
            out.append(("fine", "%s at the %s: %s; %s" % (what, side, p["name"], _face_words(depth)), None, ref))
        else:
            out.append(("doubt", "%s at the %s: what plugs into it is not known (%s): the opening fits the part only, %s"
                        % (what, side, e["lib"].split(":")[-1], _face_words(depth)), "ask_plug", ref))
    if quiet:
        out.append(("fine", "no opening at the edges, and none needed or asked for: %s" % ", ".join(quiet), None, None))
    return out


FINGER_R, FINGER_GIVE = 8.0, 1.0      # a fingertip as a ball 16 mm across (an adult index finger is about 16-20 mm
                                     # wide at its tip), and 1 mm its pad gives


def _windows(lid, near, z, reach_mm=10):
    """Openings of the lid's top (not round: screw holes are) at height z within reach_mm of point `near`:
    [(distance mm, width, height, holds the point)]."""
    out = []
    for w in lid.slice(V(0, 0, 1), z):
        if not w.isClosed() or (len(w.Edges) == 1 and type(w.Edges[0].Curve).__name__ == "Circle"):
            continue
        bb = w.BoundBox
        dx, dy = max(bb.XMin - near.x, 0, near.x - bb.XMax), max(bb.YMin - near.y, 0, near.y - bb.YMax)
        d = (dx * dx + dy * dy) ** 0.5
        if d <= reach_mm and bb.XLength < lid.BoundBox.XLength - 1:      # not the lid's outline
            out.append((d, bb.XLength, bb.YLength, d == 0))
    return sorted(out)


def reach(doc, names, f):
    """Buttons and LEDs: can they be pressed or seen with the case closed? Straight above a part (below one underneath):
    nothing of the case (a window: seen; pressed by a finger if a fingertip sinks as deep as the button lies, else only
    with a pen), or a body that reaches out of the lid (a plunger). [(level, text, group, ref)]"""
    import agent_parts
    bodies_ = {n: _body(doc, n).Shape for n in names}
    lid = bodies_[names[1]] if len(names) > 1 else None
    out = []
    for ref, p in sorted(f["parts"].items()):
        k, _ = agent_parts.kind(p.get("ref", ref), p["lib"], p["value"])
        if k not in ("button", "led"):
            continue
        x0, y0, x1, y1 = p["box"]
        top = p["layer"] == "top"
        ztop, how = part_top(doc, f, ref)
        c = V((x0 + x1) / 2, (y0 + y1) / 2, ztop)
        line = Part.LineSegment(c + V(0, 0, 0.05 if top else -0.05), V(c.x, c.y, 500 if top else -500)).toShape()
        hits = sorted(((min(v.Point.z for v in seg.Vertexes) if top else -max(v.Point.z for v in seg.Vertexes), n)
                       for n, sh in bodies_.items() for seg in sh.common(line).Edges if seg.Length > 1e-3))
        verb = "pressed" if k == "button" else "seen"
        if hits and lid is not None and hits[0][1] not in names[:2] and top and \
                bodies_[hits[0][1]].BoundBox.ZMax > lid.BoundBox.ZMax + 0.1:
            out.append(("fine", "%s (button) is pressed through %s, which stands out of the lid" % (ref, hits[0][1]), None, ref))
            continue
        if hits:
            asked = _sheet(doc).getCellFromAlias("%s_box_x0" % ref)     # case.board(boxes=...): a window was meant for it
            if asked and lid is not None and top:
                near = _windows(lid, c, lid.BoundBox.ZMax - 0.3)
                out.append(("problem", "%s (%s): %s: it can't be %s" % (
                    ref, k, "the lid's nearest window misses it by %.1f mm" % near[0][0] if near else "no window over it", verb), None, ref))
            else:
                out.append(("doubt", "%s (%s) is under the %s: it can't be %s with the case closed; a window%s if it should be"
                            % (ref, k, "lid" if top else "floor", verb, " and a plunger" if k == "button" else " or a light pipe"),
                            "hidden_" + k, ref))
            continue
        if k == "led" or lid is None or not top:
            out.append(("fine", "%s (%s) can be %s through an opening" % (ref, k, verb), None, ref))
            continue
        win = _windows(lid, c, lid.BoundBox.ZMax - 0.3)
        w = min(win[0][1], win[0][2]) if win else 2 * FINGER_R
        depth = lid.BoundBox.ZMax - ztop
        sink = (FINGER_R - (FINGER_R ** 2 - (w / 2) ** 2) ** 0.5 if w < 2 * FINGER_R else 99) + FINGER_GIVE
        size = "the window %.1f x %.1f" % win[0][1:3] if win else "an opening"
        if sink >= depth:
            out.append(("fine", "%s (button): a finger reaches it, %.1f mm below the lid's top through %s" % (ref, depth, size), None, ref))
        else:
            out.append(("doubt", "%s (button): %.1f mm below the lid's top (its top: %s), through %s: a fingertip sinks only %.1f mm "
                        "into it (taken as a 16 mm ball that gives 1 mm), so only %s. A lower lid (Params.top_space), a wider "
                        "window (Params.window_gap) or a printed plunger (plungers=[...] in case_example) makes it a finger's" % (
                            ref, depth, how, size, sink, "a pen or a pin presses it" if w >= 2 else "nothing presses it"),
                        "pen_button", ref))
    return out


def outline_room(doc):
    """How much of the outline's box the board fills (cut-outs and odd shapes leave room the case does not use)."""
    B = _sheet(doc)
    w, h = float(B.xmax) - float(B.xmin), float(B.ymax) - float(B.ymin)
    pcb = [s for s in doc.BoardModel.Shape.Solids if abs(s.BoundBox.XLength - w) < 0.5 and abs(s.BoundBox.YLength - h) < 0.5]
    if not pcb:
        return None
    top = max((fc for fc in pcb[0].Faces if abs(fc.normalAt(0, 0).z - 1) < 1e-6), key=lambda fc: fc.Area, default=None)
    if top is None:
        return None
    outer = Part.Face(top.OuterWire).Area
    return round(outer / (w * h), 2)


def _pcb(doc):
    """The board's own solid in BoardModel, where it is now (BoardModel may have been moved)."""
    B = _sheet(doc)
    w, h = float(B.xmax) - float(B.xmin), float(B.ymax) - float(B.ymin)
    for s in doc.BoardModel.Shape.Solids:
        if abs(s.BoundBox.XLength - w) < 0.5 and abs(s.BoundBox.YLength - h) < 0.5:
            return s
    return None


def _bore(shape, x, y, below):
    """The vertical cylindrical hole in `shape` nearest to axis (x, y), below z=0 or above: (offset mm, diameter)."""
    best = None
    for f in shape.Faces:
        srf = f.Surface
        if type(srf).__name__ != "Cylinder" or abs(abs(srf.Axis.z) - 1) > 1e-6:
            continue
        u0, u1, v0, v1 = f.ParameterRange
        p, n = f.valueAt((u0 + u1) / 2, (v0 + v1) / 2), f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        radial = V(p.x - srf.Center.x, p.y - srf.Center.y, 0)
        if n.dot(radial) >= 0:                    # a boss's outside, not a hole
            continue
        if (f.BoundBox.ZMax <= 0.05) != below:
            continue
        off = ((srf.Center.x - x) ** 2 + (srf.Center.y - y) ** 2) ** 0.5
        if off < 4 and (best is None or off < best[0]):
            best = (off, 2 * srf.Radius)
    return best


def _opening_at(doc, x, y, z, near=2.0):
    """The edge part whose wall opening lies within `near` mm of a point (Board REF_a0.. cells), or None."""
    from agent_case import SIDES
    f, plan = facts(doc)
    if not plan:
        return None
    B = _sheet(doc)
    for ref, e in sorted(plan.items()):
        if not e.get("opening") or not B.getCellFromAlias("%s_a0" % ref):
            continue
        g = lambda k: float(B.get("%s_%s" % (ref, k)))
        axis = SIDES[e["side"]][0]
        along = y if axis == 0 else x
        pw, ph = (e["plug"] or {}).get("w") or 0, (e["plug"] or {}).get("h") or 0
        c, zc = (g("a0") + g("a1")) / 2, (g("z0") + g("z1")) / 2
        half_a, half_z = max(g("a1") - g("a0"), pw) / 2 + near, max(g("z1") - g("z0"), ph) / 2 + near + 2   # the lid's cut reaches below
        perp = x if axis == 0 else y
        if abs(along - c) <= half_a and abs(z - zc) <= half_z and abs(perp - g("out")) <= 8:   # the wall: in front of the part's face
            return ref
    return None


def screws(doc, base, lid, f):
    """Is the board held, and does each screw line up: board hole, standoff, pilot hole, lid pillar and screw hole on
    one axis, and something for the screw to bite into. [(level, text)]"""
    out = []
    B = _sheet(doc)
    pl = doc.BoardModel.Placement
    bsh, lsh = _body(doc, base).Shape, _body(doc, lid).Shape
    pcb = _pcb(doc)
    above = False
    if pcb is not None:            # held: something touches the board from below, and something from above (or screws)
        below = bsh.common(pcb.translated(V(0, 0, -0.3))).Volume > 1e-3
        above = lsh.common(pcb.translated(V(0, 0, 0.3))).Volume > 1e-3
        if not below:
            out.append(("problem", "nothing of the %s touches the board from below: it floats" % base))
    screwed = 0
    missing = []
    used = []
    for h in f["holes"]:
        k = [k for k in holes_of(B) if abs(float(B.get("h%dx" % k)) - h["x"]) < 1e-3 and abs(float(B.get("h%dy" % k)) - h["y"]) < 1e-3]
        if k:                                     # holes the case uses (those outside its walls it does not)
            used.append(h)
    shifts = [pl.multVec(V(h["x"], h["y"], 0)) - V(h["x"], h["y"], 0) for h in used]
    if used and all(sh.Length > 0.3 for sh in shifts):
        sh = shifts[0]
        out.append(("problem", "the board sits %.1f mm off where the case expects it (BoardModel moved, or the Board sheet is "
                    "not the board's): no screw meets its hole" % sh.Length))
        return out
    for h in used:
        x, y = pl.multVec(V(h["x"], h["y"], 0)).x, pl.multVec(V(h["x"], h["y"], 0)).y
        r = h["d"] / 2 + 0.8
        ring = lambda shp, z: sum(shp.isInside(V(x + r * c, y + r * s_, z), 1e-4, True) for c, s_ in ((1, 0), (0, 1), (-1, 0), (0, -1)))
        name = h["ref"]
        under = ring(bsh, -0.2)
        if under == 0 and not bsh.isInside(V(x, y, -0.2), 1e-4, True):
            missing.append(name)
            continue
        pilot = _bore(bsh, x, y, below=True)
        if pilot is None:
            out.append(("problem", "%s: no pilot hole in the standoff: the screw has nothing to go into" % name))
            continue
        if pilot[0] > 0.3:
            out.append(("problem", "%s: the pilot hole is %.1f mm off the board's hole: the screw won't go in" % (name, pilot[0])))
            continue
        if pilot[1] >= h["d"] - 0.3:
            out.append(("problem", "%s: the pilot hole (%.1f mm) is as wide as the board's hole (%.1f): the screw has nothing "
                        "to bite into" % (name, pilot[1], h["d"])))
            continue
        if under < 4:
            out.append(("problem", "%s: the standoff is off the board's hole (under one side of it only)" % name))
            continue
        top = _bore(lsh, x, y, below=False)
        if top is not None and top[0] > 0.3:
            out.append(("problem", "%s: the lid's screw hole is %.1f mm off the board's hole: the screw won't go through"
                        % (name, top[0])))
            continue
        if top is not None:
            screwed += 1
    if missing:                    # one standoff left out (a part under it) is a choice; the board held at too few is not
        held = len(used) - len(missing)
        out.append(("problem" if held < 2 else "doubt",
                    "no standoff under %s: %s" % (", ".join(missing), "nothing holds the board" if held == 0 else
                                                  "the board is held at 1 hole only: it can tilt" if held == 1 else
                                                  "the board is held at %d holes" % held)))
    if f["holes"] and pcb is not None and not screwed and not above:
        out.append(("problem", "no screw goes through and nothing of the %s presses on the board: it can lift" % lid))
    if not out:
        out.append(("fine", "the board rests on %d standoffs; board hole, pilot%s on one axis at each, with material for the "
                    "screw" % (len(used), " and lid screw hole" if screwed else "") if used else
                    "the board is held from below and above (no screws)"))
    return out


def _blind(doc, names, f):
    """Parts without a 3D model that lie within reach of the case (their courtyard, 1 mm around, as high as a part of
    their kind may be): only those are a doubt."""
    import agent_parts
    t = float(_sheet(doc).thick)
    shapes = [_body(doc, n).Shape for n in names]
    near = []
    for ref, p in f["parts"].items():
        if p["models"] and not all(m.lower().endswith((".wrl", ".vrml")) for m in p["models"]):
            continue
        k = agent_parts.kind(p.get("ref", ref), p["lib"], p["value"])[0]
        if k in ("mechanical", "testpoint") or "logo" in p["lib"].lower():
            continue                              # flat, or no part at all
        hgt = agent_parts.height(k, p["lib"])[0]
        x0, y0, x1, y1 = p["box"]
        if x1 - x0 < 0.01 or y1 - y0 < 0.01:
            continue
        z0 = t if p["layer"] == "top" else -hgt
        prism = Part.makeBox(x1 - x0 + 2, y1 - y0 + 2, hgt, V(x0 - 1, y0 - 1, z0))
        if any(s.common(prism).Volume > 1e-3 for s in shapes):
            near.append(ref)
    return sorted(near)


_group_of = {}

GROUPS = {   # doubts of one kind, said once: title(count, refs) and what to do
    "hidden_led": ("LED%s hidden by the case", "a window or a light pipe if they should be seen"),
    "hidden_button": ("button%s that can't be pressed with the case closed", "a window and a plunger if they should be"),
    "pen_button": ("button%s a finger can't reach through the lid's window, only a pen",
                   "a lower lid (Params.top_space), a wider window (Params.window_gap), or a printed plunger "
                   "(plungers=[...] in case_example)"),
    "ask_plug": ("connector%s at the edge the table does not know", "ask what plugs in, then openings=[...]"),
    "unknown": ("part%s at the edge that the build can't name", "ask what they are"),
    "typical": ("plug%s of a typical size, not a standard's", "check with the cables that will be used"),
    "guess_room": ("side%s of the board whose room rests on a part without a 3D model", "measure the tallest part"),
    "blind": ("part%s without a 3D model close to the case", "not checked against it: measure or add a model"),
    "guessed": ("opening%s whose height comes from a courtyard (no 3D model)", "check against the part"),
}


def verdict(doc, names, flip=(), min_wall=0.8, verbose=False):
    """Can it be printed, put together and used? One line, then the problems, then the doubts grouped by kind; what is
    fine only with verbose. {ready, problems, doubts, fine, text}."""
    problems, doubts, fine, skipped = [], [], [], []
    groups = {}

    _group_of.clear()

    def add(level, text, group=None, ref=None):
        if level == "doubt" and group:
            groups.setdefault(group, []).append(ref or text.split(" ")[0])
            _group_of.setdefault(text, set()).add(group)
        {"problem": problems, "doubt": doubts, "fine": fine}[level].append(text)

    for n, v in bodies(doc, names).items():
        if not v["valid"] or v["solids"] != 1 or v["errors"]:
            add("problem", "%s: %d solids%s%s" % (n, v["solids"], "" if v["valid"] else ", not a valid shape",
                                                 ", in error: " + ", ".join(v["errors"]) if v["errors"] else ""))
        w = walls(n, min_wall, doc)
        if w["thin"]:
            x, y, z, a, flat = w["thin"][0]
            bb = _body(doc, n).Shape.BoundBox
            r = float(doc.Params.corner_r) if doc.getObject("Params") and doc.Params.getCellFromAlias("corner_r") else 0
            at_corner = r and min(abs(x - cx) for cx in (bb.XMin, bb.XMax)) < r + 1 and min(abs(y - cy) for cy in (bb.YMin, bb.YMax)) < r + 1
            at = _opening_at(doc, x, y, z)
            add("problem", "%s: thinner than %g mm in %d places, e.g. at %.1f, %.1f, z %.1f (%.2f mm2 of section)%s%s" % (
                n, min_wall, len(w["thin"]), x, y, z, a, ", at %s's opening" % at if at else "",
                ": a floor or top too thin" if flat == "floor" else
                ": at a rounded corner, an opening close to it leaves a sliver; a smaller Params.corner_r helps" if at_corner
                else ": broken through, or too thin to print"))
        oh = overhangs(n, n in flip, doc)
        if oh:
            add("doubt", "%s: %d faces hang over more than 45 degrees when printed%s, the largest %s mm2 at %s: supports, or turn it"
                % (n, len(oh), " upside down" if n in flip else "", oh[0]["area"], oh[0]["at"]))
        if not w["thin"] and not oh and v["solids"] == 1 and v["valid"]:
            add("fine", "%s prints: nothing thinner than %g mm, no overhang over 45 degrees%s" % (n, min_wall, " upside down" if n in flip else ""))
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            o = overlap(doc, a, b)
            if o > 1e-3:
                add("problem", "%s and %s share %.1f mm3: they won't go together" % (a, b, o))
    f, plan = facts(doc)
    if f is None:
        skipped.append("this document has no board (Board sheet and BoardModel from case.board): parts in the way, "
                       "openings, plugs, mounting holes, buttons and LEDs are not checked")
    else:
        for n in names:
            for where, refs, vol in collisions(doc, n, f):
                add("problem", "%s cuts into %s%s (%.1f mm3)" % (n, " and ".join(refs), "" if where == "at " + refs[0] else " " + where, vol))
        if len(names) >= 2:
            for level, text in screws(doc, names[0], names[1], f):
                add(level, text)
        for level, text, group, ref in plugs(doc, names, f, plan) + reach(doc, names, f):
            add(level, text, group, ref)
        for side, (h, ref, how) in tallest(doc, f).items():
            if ref and "no 3D model" in how and h >= 5:
                add("doubt", "the room %s the board rests on a guess: %s, the tallest there, has %s: measure it" % (
                    "above" if side == "top" else "below", ref, how.replace("no 3D model: ", "no 3D model, ")), "guess_room", ref)
        for ref in _blind(doc, names, f):
            add("doubt", "%s has no 3D model and lies close to the case" % ref, "blind", ref)
        room = outline_room(doc)
        if room is not None and room < 0.9:
            add("fine", "the board fills %d %% of its outline's box: the case follows the box and leaves the rest empty" % (room * 100))
        if not f["holes"]:
            add("doubt", "no mounting holes: the board is held only by the case (clamps); check that it can't rattle")
        if any(h.get("slot") for h in f["holes"]):
            add("doubt", "slotted holes (%s): the standoffs sit at their middle" % ", ".join(h["ref"] for h in f["holes"] if h.get("slot")))
    ready = not problems
    head = "ready as far as checked (see what is not)" if ready and skipped else "READY" if ready and not doubts else ("ready, with %d doubt%s" % (len(doubts), "" if len(doubts) == 1 else "s")) if ready \
        else "NOT READY: %d problem%s%s" % (len(problems), "" if len(problems) == 1 else "s",
                                            ", %d doubt%s" % (len(doubts), "" if len(doubts) == 1 else "s") if doubts else "")
    lines = [head] + ["  problem: " + p for p in problems]
    if verbose:
        lines += ["  doubt:   " + d for d in doubts] + ["  fine:    " + x for x in fine]
    else:
        for g, refs in groups.items():
            title, todo = GROUPS[g]
            if len(refs) > 1:
                lines.append("  doubt:   %d %s: %s: %s" % (len(refs), title % "s", ", ".join(refs[:12]) + (" ..." if len(refs) > 12 else ""), todo))
        lines += ["  doubt:   " + d for d in doubts if not any(len(groups[g]) > 1 for g in _group_of.get(d, ()))]
        if doubts:
            lines.append("  (fc check --verbose: each doubt on its own, and what is fine)")
    lines += ["  not checked: " + x for x in skipped]
    return dict(ready=ready, problems=problems, doubts=doubts, fine=fine, not_checked=skipped, text="\n".join(lines))


def report(doc, names, flip=(), min_wall=0.8):
    import time
    r, took = {}, {}
    for key, f in (("bodies", lambda: bodies(doc, names)), ("interference", lambda: {n: interference(doc, n) for n in names}),
                   ("nearest", lambda: {n: nearest(doc, n) for n in names}), ("openings_blocked", lambda: openings(doc, names)),
                   ("walls", lambda: {n: walls(n, min_wall, doc) for n in names}),
                   ("overhangs", lambda: {n: overhangs(n, n in flip, doc)[:8] for n in names}),
                   ("overlaps", lambda: {"%s/%s" % (a, b): overlap(doc, a, b) for i, a in enumerate(names) for b in names[i + 1:]})):
        t = time.perf_counter()
        r[key] = f()
        took[key] = round(time.perf_counter() - t, 1)
    r["seconds"] = took
    return r
