"""Building blocks for a parametric case around a board; the agent's code gets them as `case`. No case is built here:
the agent puts one together from these, for the board at hand (references/case.md has a worked example).

Every dimension is a formula over spreadsheet aliases, e.g. "Board.x0 - Params.gap - Params.wall": the person changes a
cell and the case follows. Sketches go on the body's origin planes with formula offsets, never on faces.

  sheet(doc, name, rows)                     a spreadsheet of aliases: rows [(alias, value, note)]; values updated
  board(doc, facts_dir, boxes, openings)     the Board sheet and the BoardModel (the board's 3D model) from `fc board`;
                                             returns (facts, plan): every edge part, what it is, opening or why not
  value(doc, formula)                        a formula's value now
  sketch(body, name, plane, offset)          a sketch on the origin plane XY, XZ or YZ, moved along its normal by a formula
  rect(sk, name, (x0, y0), (x1, y1))         a fully constrained rectangle, corners as global formulas; dimensions named
  circle(sk, name, (x, y), d)                a circle likewise
  extrude(body, kind, name, sk, length, toward)   Pad or Pocket of `length` (formula) toward a global direction (x, y, z)
  fillet_edges(body, name, base, edges, r)   a fillet; edges: names now, e.g. from vertical_edges()
  vertical_edges(shape, xy)                  names of the vertical edges at points (x, y), e.g. the outer corners
  wall_cut(body, name, side, at, refs, gap, depth, zmin=None)   openings in a wall for parts at the board's edge
Board sheet aliases: xmin ymin xmax ymax (outline box; "x1" would be a cell's address), thick ("t" is a unit);
wl wr wf wb: where the walls go (the outline box, or the root of a plug made of the board, which sticks out);
h1x h1y h1d ... per mounting hole inside the walls; per edge part REF that gets an opening: REF_a0 REF_a1 (along its wall),
REF_z0 REF_z1, REF_out (how far it reaches out), REF_pw REF_ph (what plugs in, across and up; 0: not known);
REF_box_x0 .. _y1 for parts asked for (boxes=). BoardModel keeps the facts and the edge plan (Facts, Plan: JSON).
"""
import json, os
import FreeCAD as App
import Part, Sketcher

V = App.Vector
SIDES = {"left": (0, -1), "right": (0, 1), "front": (1, -1), "back": (1, 1)}   # (axis of the wall's normal, sign outwards)


def sheet(doc, name, rows):
    sh = doc.getObject(name) or doc.addObject("Spreadsheet::Sheet", name)
    for i, (alias, v, note) in enumerate(rows, start=1):
        sh.set("A%d" % i, alias)
        sh.set("B%d" % i, "%.4f" % v if isinstance(v, (int, float)) else str(v))
        if sh.getAlias("B%d" % i) != alias:
            sh.setAlias("B%d" % i, alias)
        sh.set("C%d" % i, note)
    sh.recompute()                     # the aliases become properties (Board.xmax) only then
    return sh


def crossing(shape, side, edge_at, inside=1.0, front=3.0):
    """The part of a part's shape that a wall on `side` must let through: what lies beyond the board's edge `edge_at`
    plus `inside` mm, or, for a part set back from the edge, its outer `front` mm (where cables plug in)."""
    axis, sign = SIDES[side]
    bb = shape.BoundBox
    lo, hi = (bb.XMin, bb.XMax) if axis == 0 else (bb.YMin, bb.YMax)
    big = 1e4
    if sign < 0:
        limit = max(edge_at + inside, lo + front)
        a, b = lo - 1, limit
    else:
        limit = min(edge_at - inside, hi - front)
        a, b = limit, hi + 1
    if axis == 0:
        slab = Part.makeBox(b - a, big, big, V(a, -big / 2, -big / 2))
    else:
        slab = Part.makeBox(big, b - a, big, V(-big / 2, a, -big / 2))
    return shape.common(slab).BoundBox


class CaseError(Exception):
    """Something asked of the case that the board does not have: told, never skipped."""


def edge_plan(f, openings=None):
    """For every part at the board's edge: what it is, whether the walls let it through, and why.
    {ref: {side, kind, plug, opening: bool, why, model: bool}}. openings: refs that get one (None: connectors and the
    board itself as a plug); a ref that is not on the board or not at an edge is an error."""
    import agent_parts
    if openings is not None:
        for r in openings:
            if r not in f["parts"]:
                raise CaseError("%s is not on the board (its parts: %s ...)" % (r, ", ".join(sorted(f["parts"])[:12])))
            if r not in f["edge"]:
                raise CaseError("%s is not at the board's edge: an opening in a wall would not reach it" % r)
    plan = {}
    for ref, e in sorted(f["edge"].items()):
        p = f["parts"][ref]
        k, plug = agent_parts.kind(p.get("ref", ref), p["lib"], p["value"])
        if openings is not None:
            want, why = ref in openings, "asked for" if ref in openings else "not asked for"
        elif k == "board-plug" or (k == "connector" and plug):
            want, why = True, "a connector"
        elif k == "connector":
            want, why = False, "a connector the table does not know (%s): ask what plugs in, then openings=[...]" % p["lib"].split(":")[-1]
        else:
            want = False
            why = agent_parts.NO_OPENING.get(k) or {"button": "a button: reached from above, or say if it is pressed from the side",
                                                    "led": "an LED: seen from above, or say if it shines out of the side",
                                                    "unknown": "not known what it is: ask"}[k]
        plan[ref] = dict(side=e["side"], kind=k, plug=plug, opening=want, why=why, model=bool(e["step"]),
                         lib=p["lib"], value=p["value"])
    return plan


def board(doc, facts_dir, name="Board", boxes=(), openings=None):
    """Board sheet and BoardModel from a directory `fc board` wrote. boxes: refs whose courtyard boxes go in too;
    openings: see edge_plan. Returns (facts, plan); both are also kept on BoardModel (Facts, Plan) for the checks."""
    f = json.load(open(os.path.join(facts_dir, "facts.json")))
    dnp = sorted(r for r, p in f["parts"].items() if p.get("dnp"))
    for r in dnp:                       # not fitted: not there for the case (KiCad's "do not populate")
        del f["parts"][r]
        f["edge"].pop(r, None)
    f["not_fitted"] = dnp
    plan = edge_plan(f, openings)
    b = f["board"]
    walls = {"left": b["x0"], "right": b["x1"], "front": b["y0"], "back": b["y1"]}
    for ref, e in plan.items():         # the board is the plug there: the wall stands at the plug's root, it sticks out
        if e["kind"] == "board-plug":
            x0, y0, x1, y1 = f["parts"][ref]["box"]
            walls[e["side"]] = {"left": x1, "right": x0, "front": y1, "back": y0}[e["side"]]
    rows = [("xmin", b["x0"], "board outline box"), ("ymin", b["y0"], ""), ("xmax", b["x1"], ""), ("ymax", b["y1"], ""),
            ("thick", b["thickness"], "board thickness"),
            ("wl", walls["left"], "where the walls go: the outline, or the root of a plug made of the board"),
            ("wr", walls["right"], ""), ("wf", walls["front"], ""), ("wb", walls["back"], "")]
    inside = [h for h in f["holes"] if walls["left"] < h["x"] < walls["right"] and walls["front"] < h["y"] < walls["back"]]
    for i, h in enumerate(inside, start=1):
        rows += [("h%dx" % i, h["x"], h["ref"] + (" (a slot %g long)" % h["slot"][0] if h.get("slot") else "")),
                 ("h%dy" % i, h["y"], ""), ("h%dd" % i, h["d"], "")]
    for ref, e in plan.items():
        if not e["opening"]:
            continue
        side = e["side"]
        axis, sign = SIDES[side]
        plug = e["plug"] or {}
        x0, y0, x1, y1 = f["parts"][ref]["box"]
        if e["kind"] == "board-plug":   # the board's own tongue
            a0, a1 = (y0, y1) if axis == 0 else (x0, x1)
            z0, z1 = 0.0, b["thickness"]
            out = {"left": x0, "right": x1, "front": y0, "back": y1}[side]
        elif e["model"]:
            edge_at = {"left": b["x0"], "right": b["x1"], "front": b["y0"], "back": b["y1"]}[side]
            bb = crossing(Part.read(os.path.join(facts_dir, f["edge"][ref]["step"])), side, edge_at)
            a0, a1 = (bb.YMin, bb.YMax) if axis == 0 else (bb.XMin, bb.XMax)
            z0, z1 = bb.ZMin, bb.ZMax
            out = (bb.XMin if sign < 0 else bb.XMax) if axis == 0 else (bb.YMin if sign < 0 else bb.YMax)
        else:                           # no 3D model: its courtyard, and a height that is a guess (told by the checks)
            a0, a1 = (y0, y1) if axis == 0 else (x0, x1)
            hgt = plug.get("h") or 3.0
            top = f["parts"][ref]["layer"] == "top"
            z0, z1 = (b["thickness"], b["thickness"] + hgt) if top else (-hgt, 0.0)
            out = {"left": x0, "right": x1, "front": y0, "back": y1}[side]
            e["guessed_height"] = hgt
        pw, ph = (plug.get("w") or 0.0), (plug.get("h") or 0.0)
        if e["kind"] == "board-plug":
            pw, ph = 0.0, 0.0           # nothing passes but the board itself
        if ph > pw and (z1 - z0) > (a1 - a0):
            pw, ph = ph, pw             # a socket standing upright
        rows += [("%s_a0" % ref, a0, "%s (%s) at the %s edge: where it crosses the wall" % (ref, e["kind"], side)),
                 ("%s_a1" % ref, a1, ""), ("%s_z0" % ref, z0, ""), ("%s_z1" % ref, z1, ""),
                 ("%s_out" % ref, out, "its outermost point"),
                 ("%s_pw" % ref, pw, "what plugs in: %s, across (0: not known)" % (plug.get("name") or "?")),
                 ("%s_ph" % ref, ph, "and up")]
    for ref in boxes:
        if ref not in f["parts"]:
            raise CaseError("%s is not on the board" % ref)
        x0, y0, x1, y1 = f["parts"][ref]["box"]
        rows += [("%s_box_x0" % ref, x0, ref + " courtyard"), ("%s_box_y0" % ref, y0, ""), ("%s_box_x1" % ref, x1, ""),
                 ("%s_box_y1" % ref, y1, "")]
    sheet(doc, name, rows)
    m = doc.getObject("BoardModel") or doc.addObject("Part::Feature", "BoardModel")
    m.Shape = Part.read(os.path.join(facts_dir, "board.step"))
    for prop in ("Facts", "Plan"):
        if prop not in m.PropertiesList:
            m.addProperty("App::PropertyString", prop, "Board", "kept by case.board for the checks")
    m.Facts = json.dumps(f)
    m.Plan = json.dumps(plan)
    return f, plan


def value(doc, formula):
    """A formula's value now, by FreeCAD's own expression engine (as the sketches will see it)."""
    sheets = [o for o in doc.Objects if o.TypeId == "Spreadsheet::Sheet"]
    v = (sheets[0] if sheets else doc.Objects[0]).evalExpression(formula)
    return float(getattr(v, "Value", v))


class Frame:
    """Sketch-local coordinates of global ones: each sketch axis is +- one global axis."""

    def __init__(self, sk):
        r = sk.getGlobalPlacement().Rotation
        self.axes = []
        for loc in (V(1, 0, 0), V(0, 1, 0)):
            g = r.multVec(loc)
            k = max(range(3), key=lambda i: abs(g[i]))
            if abs(abs(g[k]) - 1) > 1e-9:
                raise ValueError("%s is not parallel to an origin plane" % sk.Label)
            self.axes.append((k, 1 if g[k] > 0 else -1))
        self.span = sorted(k for k, _ in self.axes)
        self.offset = sk.getGlobalPlacement().Base

    def local(self, a, b):
        """Formulas along the two global axes the sketch spans (in x, y, z order) -> local formulas.
        The sketch's own origin lies on the projection of the global origin (origin planes do)."""
        g = {self.span[0]: a, self.span[1]: b}
        out = []
        for k, s in self.axes:
            e = g[k]
            off = getattr(self.offset, "xyz"[k])
            if abs(off) > 1e-9:
                e = "(%s) - %r" % (e, off)
            out.append(e if s > 0 else "-(%s)" % e)
        return out


def _named(sk, c, name, formula):
    i = sk.addConstraint(c)
    sk.renameConstraint(i, name)
    sk.setExpression("Constraints." + name, formula)


def sketch(body, name, plane="XY", offset="0"):
    """A sketch on the body's origin plane, moved along the plane's normal by `offset` (a formula)."""
    roles = {o.Role: o for o in body.Origin.OriginFeatures if o.TypeId == "App::Plane"}
    sk = body.newObject("Sketcher::SketchObject", name)
    sk.AttachmentSupport = [(roles[plane + "_Plane"], "")]
    sk.MapMode = "FlatFace"
    sk.setExpression(".AttachmentOffset.Base.z", offset)
    body.Document.recompute()
    return sk


def rect(sk, name, p0, p1):
    """Rectangle between global corners p0, p1 = (formula, formula) along the two global axes the sketch spans."""
    doc = sk.Document
    fr = Frame(sk)
    ua, va = fr.local(*p0)
    ub, vb = fr.local(*p1)
    n0 = [value(doc, e) for e in (ua, va, ub, vb)]
    n = len(sk.Geometry)
    pts = [V(n0[0], n0[1], 0), V(n0[2], n0[1], 0), V(n0[2], n0[3], 0), V(n0[0], n0[3], 0)]
    for i in range(4):
        sk.addGeometry(Part.LineSegment(pts[i], pts[(i + 1) % 4]))
    for i in range(4):
        sk.addConstraint(Sketcher.Constraint("Coincident", n + i, 2, n + (i + 1) % 4, 1))
    sk.addConstraint(Sketcher.Constraint("Horizontal", n)); sk.addConstraint(Sketcher.Constraint("Horizontal", n + 2))
    sk.addConstraint(Sketcher.Constraint("Vertical", n + 1)); sk.addConstraint(Sketcher.Constraint("Vertical", n + 3))
    _named(sk, Sketcher.Constraint("DistanceX", -1, 1, n, 1, n0[0]), name + "_u", ua)
    _named(sk, Sketcher.Constraint("DistanceY", -1, 1, n, 1, n0[1]), name + "_v", va)
    _named(sk, Sketcher.Constraint("DistanceX", n, 1, n, 2, n0[2] - n0[0]), name + "_du", "(%s) - (%s)" % (ub, ua))
    _named(sk, Sketcher.Constraint("DistanceY", n + 1, 1, n + 1, 2, n0[3] - n0[1]), name + "_dv", "(%s) - (%s)" % (vb, va))


def circle(sk, name, c, d):
    """Circle at global c = (formula, formula), diameter d (formula)."""
    doc = sk.Document
    u, v = Frame(sk).local(*c)
    uu, vv, dd = value(doc, u), value(doc, v), value(doc, d)
    i = sk.addGeometry(Part.Circle(V(uu, vv, 0), V(0, 0, 1), dd / 2))
    _named(sk, Sketcher.Constraint("DistanceX", -1, 1, i, 3, uu), name + "_u", u)
    _named(sk, Sketcher.Constraint("DistanceY", -1, 1, i, 3, vv), name + "_v", v)
    _named(sk, Sketcher.Constraint("Diameter", i, dd), name + "_d", d)


def extrude(body, kind, name, sk, length, toward=None, through=False):
    """kind 'Pad' or 'Pocket'; length a formula; toward: global direction (x, y, z) to extrude in (a Pad goes along the
    sketch's normal and a Pocket against it unless reversed); through: a Pocket through all."""
    f = body.newObject("PartDesign::" + kind, name)
    f.Profile = sk
    if through:
        f.Type = "ThroughAll"
    else:
        f.setExpression("Length", length)
    if toward is not None:
        n = sk.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
        goes = n if kind == "Pad" else n * -1
        f.Reversed = goes.dot(V(*toward)) < 0
    body.Document.recompute()
    return f


def vertical_edges(shape, xy, tol=1e-4):
    names = []
    for i, e in enumerate(shape.Edges):
        if type(e.Curve).__name__ != "Line":
            continue
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        if abs(a.x - b.x) < tol and abs(a.y - b.y) < tol and any(abs(a.x - x) < tol and abs(a.y - y) < tol for x, y in xy):
            names.append("Edge%d" % (i + 1))
    return names


def fillet_edges(body, name, base, edges, r):
    f = body.newObject("PartDesign::Fillet", name)
    f.Base = (base, edges)
    f.setExpression("Radius", r)
    body.Document.recompute()
    return f


def wall_cut(body, name, side, at, refs, gap="Params.conn_gap", depth="10", zmin=None, sheet="Board", within=None):
    """Openings in the wall on `side` (left right front back) for the edge parts `refs` (a tuple of refs: one opening
    around them all, for parts so close that the wall between would be too thin): a sketch on the wall's outer
    plane (`at`: a formula for its coordinate), one rectangle per part around where it crosses the wall plus `gap`,
    pocketed `depth` inwards. zmin: a formula for the openings' lower edge instead of the part's own. within: formulas
    (lo, hi) the openings stay between along the wall (the inner faces of the walls at its ends: else an opening at a
    corner eats into the next wall). The pocket goes as deep as the farthest part's face + 0.5 mm, at least `depth`:
    no deeper, so that it does not cut into standoffs behind."""
    axis, sign = SIDES[side]
    plane = "YZ" if axis == 0 else "XZ"
    sk = sketch(body, name, plane, at if _normal(body, plane)[axis] > 0 else "-(%s)" % at)
    for group in refs:
        g = [group] if isinstance(group, str) else list(group)      # parts side by side: one opening for all
        c = lambda r, k: "%s.%s_%s" % (sheet, r, k)
        # what plugs in counts where the part's face lies more than 0.5 mm inside the outer wall (else the part
        # itself reaches out and the plug stays outside)
        pw = lambda r: "((((%s) - (%s)) * %d) > 0.5 ? %s : 0)" % (c(r, "out"), at, -sign, c(r, "pw"))
        ph = lambda r: "((((%s) - (%s)) * %d) > 0.5 ? %s : 0)" % (c(r, "out"), at, -sign, c(r, "ph"))
        # each part: around where it crosses the wall + gap, and around what plugs in (centred on it) + gap
        a0s = ["(%s - %s)" % (c(r, "a0"), gap) for r in g] + \
              ["((%s + %s) / 2 - %s / 2 - %s)" % (c(r, "a0"), c(r, "a1"), pw(r), gap) for r in g]
        a1s = ["(%s + %s)" % (c(r, "a1"), gap) for r in g] + \
              ["((%s + %s) / 2 + %s / 2 + %s)" % (c(r, "a0"), c(r, "a1"), pw(r), gap) for r in g]
        z0s = ["(%s - %s)" % (c(r, "z0"), gap) for r in g] + \
              ["((%s + %s) / 2 - %s / 2 - %s)" % (c(r, "z0"), c(r, "z1"), ph(r), gap) for r in g]
        z1s = ["(%s + %s)" % (c(r, "z1"), gap) for r in g] + \
              ["((%s + %s) / 2 + %s / 2 + %s)" % (c(r, "z0"), c(r, "z1"), ph(r), gap) for r in g]
        z0 = "min(%s, %s)" % (zmin, ", ".join(z0s)) if zmin else "min(%s)" % ", ".join(z0s)
        lo, hi = "min(%s)" % ", ".join(a0s), "max(%s)" % ", ".join(a1s)
        if within:
            lo, hi = "max(%s, %s)" % (within[0], lo), "min(%s, %s)" % (within[1], hi)
        rect(sk, "_".join(g).lower(), (lo, z0), (hi, "max(%s)" % ", ".join(z1s)))
    # as deep as the farthest part's face lies behind the outer wall, + 0.5 mm, and at least `depth`
    flat = [r for grp in refs for r in ([grp] if isinstance(grp, str) else grp)]
    dist = ["((%s.%s_out) - (%s)) * %d" % (sheet, r, at, -sign) for r in flat]
    inward = [0, 0, 0]
    inward[axis] = -sign
    return extrude(body, "Pocket", name + "Cut", sk, "max(%s, %s + 0.5)" % (depth, "max(%s)" % ", ".join(dist) if len(dist) > 1 else dist[0]),
                   toward=inward)


def _normal(body, plane):
    """The global normal of the body's origin plane XY, XZ or YZ (FreeCAD's XZ plane faces -Y)."""
    p = [o for o in body.Origin.OriginFeatures if getattr(o, "Role", "") == plane + "_Plane"][0]
    return p.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
