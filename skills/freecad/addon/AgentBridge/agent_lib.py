"""Helpers the agent's code gets as `lib`, inside FreeCAD's GUI thread. Reloaded at each request.
  selection()            the person's selection, one line each: path, what it is, which feature made it
  point(path, note)      select something for the person and put a labelled marker there (not in the document)
  attachments(doc)       sketches and datums that hang on faces or edges of solids: they lose their place when the
                         model's topology changes (topological naming); lines to tell the person
  to_plane(sketch, ...)  hang such a sketch on the body's origin plane instead, where it is now, optionally with a formula
  set_if(obj, prop, v)   set a property only if it differs: an equal set still opens a step and empties the redo list
  fingerprint, fpdiff    the document as {object: {property: value}}, and what differs: for tests
"""
import FreeCAD as App
import Part


def fingerprint(doc):
    """{object: {property: repr}} plus shape volume: equal fingerprints = same document for our purposes."""
    fp = {}
    for o in doc.Objects:
        props = {}
        for p in sorted(o.PropertiesList):
            if p in ("Shape", "_ElementMapVersion"):
                continue
            try:
                v = o.getPropertyByName(p)
            except Exception as e:
                props[p] = "!" + str(e)[:80]
                continue
            if isinstance(v, Part.Shape):          # a shape: what it is, not where it lives in memory
                props[p] = "shape" if v.isNull() else "shape %s v=%.4f a=%.4f" % (v.ShapeType, v.Volume, v.Area)
            else:
                r = repr(v)
                props[p] = type(v).__name__ if " at 0x" in r else r[:200]
        if hasattr(o, "Shape") and not o.Shape.isNull():
            props["volume"] = "%.6f" % o.Shape.Volume
        fp[o.Name] = props
    return fp


def fpdiff(a, b):
    """What differs between two fingerprints, as short strings."""
    d = ["+" + k for k in b if k not in a] + ["-" + k for k in a if k not in b]
    for k in a:
        if k in b:
            for p in set(a[k]) | set(b[k]):
                if a[k].get(p) != b[k].get(p):
                    d.append("%s.%s: %s -> %s" % (k, p, a[k].get(p, "")[:60], b[k].get(p, "")[:60]))
    return d


# ---------- where things are on the person's screen ----------

def gl_widget(view=None):
    from PySide6 import QtWidgets, QtOpenGLWidgets
    import FreeCADGui as Gui
    mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
    return mdi.activeSubWindow().findChild(QtOpenGLWidgets.QOpenGLWidget)


def screen(p):
    """Global screen pixel of a 3D point in the active view."""
    import FreeCADGui as Gui
    from PySide6 import QtCore
    x, y = Gui.ActiveDocument.ActiveView.getPointOnViewport(App.Vector(*p))
    w = gl_widget()
    g = w.mapToGlobal(QtCore.QPoint(int(x), int(w.height() - y)))
    return [g.x(), g.y()]


# ---------- what something is, in words ----------

def _v(v, n=2):
    return "(%s)" % ", ".join(("%." + str(n) + "f") % c for c in v)


def split_sub(sub):
    """'Hole.;#32:1;:M;CUT;:Hc9f:7,F.Face5' -> ('Hole.Face5', ';#32:1;:M;CUT;:Hc9f:7,F'): readable path, toponaming name."""
    parts, mapped = [], ""
    for c in sub.split("."):
        if c.startswith(";"):
            mapped = c
        elif c:
            parts.append(c)
    return ".".join(parts) + ("." if sub.endswith(".") else ""), mapped


def made_by(doc, mapped):
    """Objects named in a toponaming name (its H<hex id> tags), in order: which features made the element."""
    import re
    ids = {o.ID: o.Name for o in doc.Objects}
    names = []
    for tag in re.findall(r"H-?([0-9a-f]+)", mapped or ""):
        n = ids.get(int(tag, 16))
        if n and n not in names:
            names.append(n)
    return names


def element_words(shape, name):
    """One line about a face, edge or vertex: its kind, where it is, how big."""
    t = name.rstrip("0123456789")
    if t == "Face":
        s = shape.Surface
        k = type(s).__name__
        c = shape.CenterOfMass
        bb = shape.BoundBox
        if k == "Plane":
            u, v = shape.ParameterRange[0], shape.ParameterRange[2]
            n = shape.normalAt(u, v)
            return "flat face, normal %s, centre %s, %.1f mm2, box %.1f x %.1f x %.1f" % (_v(n), _v(c), shape.Area, bb.XLength, bb.YLength, bb.ZLength)
        if k == "Cylinder":
            u0, u1, v0, v1 = shape.ParameterRange
            u, v = (u0 + u1) / 2, (v0 + v1) / 2
            p, n = shape.valueAt(u, v), shape.normalAt(u, v)
            radial = p - s.Center - s.Axis * (p - s.Center).dot(s.Axis)
            inner = n.dot(radial) < 0          # normal towards the axis: material outside, a hole
            return "%scylinder d=%.2f (r %.2f), %.2f deep along %s, through %s" % (
                "hole: " if inner else "", 2 * s.Radius, s.Radius, v1 - v0, _v(s.Axis), _v(s.Center))
        return "%s face, centre %s, %.1f mm2" % (k, _v(c), shape.Area)
    if t == "Edge":
        c = shape.Curve
        k = type(c).__name__
        if k == "Line":
            return "straight edge %.2f long from %s to %s" % (shape.Length, _v(shape.Vertexes[0].Point), _v(shape.Vertexes[-1].Point))
        if k == "Circle":
            return "circular edge r=%.2f centre %s axis %s" % (c.Radius, _v(c.Center), _v(c.Axis))
        return "%s edge %.2f long" % (k, shape.Length)
    if t == "Vertex":
        return "point %s" % _v(shape.Point)
    return shape.ShapeType


def _formula(o, prop):
    for k, v in getattr(o, "ExpressionEngine", []):
        if k.lstrip(".") == prop:
            return v
    return None


def origin_words(last, face):
    """Which feature first made a face, and the numbers behind it: what "make this wall thicker" needs.
    The face's last feature (`last`, as the selection names it) is often a later cut; the first is found as the
    earliest feature of the body whose own solid (AddSubShape) has a face on the same surface."""
    if last.TypeId == "PartDesign::Body":          # selected on the body: its tip is the last feature
        body, last = last, last.Tip
    else:
        body = last.getParentGeoFeatureGroup() if hasattr(last, "getParentGeoFeatureGroup") else None
    if body is None or body.TypeId != "PartDesign::Body":
        return "made by %s" % last.Label
    u0, u1, v0, v1 = face.ParameterRange
    c = face.valueAt((u0 + u1) / 2, (v0 + v1) / 2)       # a point on it (a cylinder's centre of mass is on its axis)
    n = face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
    first = None
    for feat in body.Group:
        tool = getattr(feat, "AddSubShape", None)
        if tool is None or tool.isNull():
            continue
        for tf in tool.Faces:
            if type(tf.Surface) is type(face.Surface) and tf.distToShape(Part.Vertex(c))[0] < 1e-5:
                a0, a1, b0, b1 = tf.ParameterRange
                if abs(abs(tf.normalAt((a0 + a1) / 2, (b0 + b1) / 2).dot(n)) - 1) < 1e-6 or type(face.Surface).__name__ != "Plane":
                    first = (feat, tf)
                    break
        if first:
            break
    if first is None:
        return "made by %s" % last.Label
    feat = first[0]
    words = ["made by %s (%s)" % (feat.Label, feat.TypeId.split("::")[-1])]
    if feat.Name != last.Name:
        words[0] += ", last changed by %s" % last.Label
    dims = []
    sk = getattr(feat, "Profile", None)
    sk = sk[0] if isinstance(sk, tuple) else sk
    if sk is not None and sk.TypeId == "Sketcher::SketchObject":
        skn = sk.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1))
        if type(face.Surface).__name__ == "Plane" and abs(abs(skn.dot(n)) - 1) < 1e-6:
            for prop in ("Length", "Length2", "Offset"):
                if prop in feat.PropertiesList:
                    f = _formula(feat, prop)
                    if f or prop == "Length":
                        dims.append("%s.%s = %s%s" % (feat.Label, prop, feat.getPropertyByName(prop), " = " + f if f else ""))
            f = _formula(sk, "AttachmentOffset.Base.z")
            if f and f.strip() not in ("0", "0 mm"):
                dims.append("%s lies at %s" % (sk.Label, f))
        else:                      # a side: the sketch's edges that lie in it, and their constraints
            pl = sk.getGlobalPlacement()
            geos = []
            for gi, g in enumerate(sk.Geometry):
                e = g.toShape()
                e.Placement = pl.multiply(e.Placement)
                if face.distToShape(e)[0] < 1e-5:
                    geos.append(gi)
            for ci, con in enumerate(sk.Constraints):
                if con.Name and (getattr(con, "First", None) in geos or getattr(con, "Second", None) in geos):
                    f = _formula(sk, "Constraints." + con.Name)
                    dims.append("%s %s = %s%s" % (sk.Label, con.Name, con.Value, " = " + f if f else ""))
            if geos:
                words.append("edge %s of %s" % (",".join(str(g + 1) for g in geos), sk.Label))
            if "Length" in feat.PropertiesList and str(getattr(feat, "Type", "Length")) in ("Length", "Dimension"):
                f = _formula(feat, "Length")    # how far it goes: this face's other size
                dims.append("%s.Length = %s%s" % (feat.Label, feat.Length, " = " + f if f else ""))
    if dims:
        words.append("set by " + "; ".join(dims))
    return ", ".join(words)


def object_words(o):
    t = o.TypeId.split("::")[-1]
    w = "%s %s (%s)" % (t, o.Name, o.Label) if o.Label != o.Name else "%s %s" % (t, o.Name)
    if o.TypeId == "Sketcher::SketchObject":
        named = ["%s=%s" % (c.Name, c.Value) for c in o.Constraints if c.Name]
        w += ": %d elements, %d constraints, %s" % (len(o.Geometry), len(o.Constraints),
                                                    "fully constrained" if o.FullyConstrained else "NOT fully constrained")
        if named:
            w += ", named: " + ", ".join(named)
    for p in ("Length", "Length2", "Type", "Size", "Radius", "Diameter", "Depth"):
        if p in o.PropertiesList and p not in ("Type",):
            w += ", %s %s" % (p, o.getPropertyByName(p))
    ex = getattr(o, "ExpressionEngine", [])
    if ex:
        w += ", formulas: " + "; ".join("%s = %s" % (k, v) for k, v in ex)
    return w


def selection():
    """The person's selection as lines an agent can use: path, element, what it is, who made it."""
    import FreeCADGui as Gui
    lines = []
    for so in Gui.Selection.getSelectionEx("", 0):
        top = so.Object
        subs = so.SubElementNames or ("",)
        for i, raw in enumerate(subs):
            sub, mapped = split_sub(raw)
            leaf = top.getSubObject(sub, retType=1) if sub else top
            elt = sub.split(".")[-1]                   # '' for a path to an object ('Hole.HoleSketch.')
            path = "%s.%s" % (top.Name, sub.rstrip(".")) if sub else top.Name
            if elt and elt[0].isupper() and elt.rstrip("0123456789") in ("Face", "Edge", "Vertex"):
                shp = top.getSubObject(sub)
                pick = so.PickedPoints[i] if i < len(so.PickedPoints) else None
                origin = origin_words(leaf, shp) if elt.startswith("Face") else ""
                lines.append("%s: %s%s%s" % (path, element_words(shp, elt),
                                              "; " + origin if origin else "",
                                              "; clicked at " + _v(pick) if pick and pick.Length > 0 else ""))
            else:
                lines.append("%s: %s" % (path, object_words(leaf)))
    return lines


# ---------- pointing at things for the person ----------

_marks = []


class PointError(Exception):
    """A path that names nothing (an object that is gone, a face index from before an edit): told in one line."""


def point(path, note="", select=True):
    """Select `Obj.Sub.Element` (path as selection() prints it) and put a marker there, with `note` as a label on the
    screen beside it; neither is in the document. The label stays where it was put when the view moves."""
    import FreeCADGui as Gui
    from pivy import coin
    from PySide6 import QtWidgets, QtCore
    doc = App.ActiveDocument
    top, _, sub = path.partition(".")
    o = doc.getObject(top)
    if o is None:
        raise PointError("no object %r in %s" % (top, doc.Name))
    elt = sub.split(".")[-1] if sub else ""
    if elt:
        shape = o.getSubObject(sub.rsplit(".", 1)[0] + ".", retType=1).Shape if "." in sub else o.Shape
        kind = elt.rstrip("0123456789")
        count = {"Face": len(shape.Faces), "Edge": len(shape.Edges), "Vertex": len(shape.Vertexes)}.get(kind)
        if count is None or not elt[len(kind):].isdigit() or not 1 <= int(elt[len(kind):]) <= count:
            raise PointError("%s has no %s (it has %s %ss now): read the selection again" % (top, elt, count, kind.lower()))
    if select:
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(doc.Name, top, sub)
    shp = o.getSubObject(sub) if sub else o.Shape
    if hasattr(shp, "ParameterRange") and shp.ShapeType == "Face":
        u0, u1, v0, v1 = shp.ParameterRange
        c = shp.valueAt((u0 + u1) / 2, (v0 + v1) / 2)      # on the face (a hole's centre of mass is on its axis)
    else:
        c = shp.CenterOfMass if hasattr(shp, "CenterOfMass") else shp.BoundBox.Center
    sg = Gui.ActiveDocument.ActiveView.getSceneGraph()
    for m in _marks:
        if isinstance(m, QtWidgets.QWidget):
            m.deleteLater()
        else:
            sg.removeChild(m)
    _marks.clear()
    if not note:
        return
    m = coin.SoAnnotation()
    t = coin.SoTranslation(); t.translation = (c.x, c.y, c.z)
    col = coin.SoBaseColor(); col.rgb = (0.9, 0.1, 0.6)
    sph = coin.SoSphere(); sph.radius = max(0.6, min(3.0, shp.BoundBox.DiagonalLength * 0.03))
    for n in (t, col, sph):
        m.addChild(n)
    sg.addChild(m)
    _marks.append(m)
    host = gl_widget().parentWidget()          # a label on the screen: Coin's text came out mirrored in some views
    lab = QtWidgets.QLabel(note, host)
    lab.setStyleSheet("background: #fff7c0; color: black; border: 1px solid #c03080; padding: 2px 4px;")
    lab.adjustSize()
    x, y = screen((c.x, c.y, c.z))
    pos = host.mapFromGlobal(QtCore.QPoint(int(x) + 12, int(y) - lab.height() // 2))
    lab.move(pos)
    lab.show()
    lab.raise_()
    _marks.append(lab)


# ---------- what hangs on generated geometry ----------

ORIGIN_TYPES = ("App::Plane", "App::Line", "App::Point", "App::Origin", "App::LocalCoordinateSystem",
                "PartDesign::CoordinateSystem")


def attachments(doc):
    """[(object, line)] for every attached object whose support is a face, edge or vertex of a solid feature.
    Datum planes count only if they in turn hang on such geometry."""
    found = []
    for o in doc.Objects:
        sup = getattr(o, "AttachmentSupport", None)
        if not sup or getattr(o, "MapMode", "Deactivated") == "Deactivated":
            continue
        for feat, subs in sup:
            if feat.TypeId in ORIGIN_TYPES:
                continue
            elems = [s for s in subs if s and s.rstrip("0123456789") in ("Face", "Edge", "Vertex")]
            if not elems:
                continue
            words = []
            for e in elems:
                try:
                    words.append("%s (%s)" % (e, element_words(feat.Shape.getElement(e), e)))
                except Exception:
                    words.append("%s (no longer there)" % e)
            found.append((o.Name, "%s hangs on %s of %s: it moves with that element's name, which a change earlier "
                          "in the model can break. On a plane with a formula offset it holds." % (o.Label, ", ".join(words), feat.Label)))
    return found


def to_plane(sk, offset=None):
    """Hang `sk` on the body's origin plane parallel to it, keeping its place. offset: a formula for the distance along
    the plane's normal (e.g. 'Board.bt + Params.top_space'); without one the distance is a number. Only for sketches
    parallel to XY, XZ or YZ. Returns the plane's name."""
    body = sk.getParentGeoFeatureGroup()
    want = App.Placement(sk.Placement)
    n = want.Rotation.multVec(App.Vector(0, 0, 1))
    planes = {o.Role: o for o in body.Origin.OriginFeatures if o.TypeId == "App::Plane"}
    for role, axis in (("XY_Plane", App.Vector(0, 0, 1)), ("XZ_Plane", App.Vector(0, 1, 0)), ("YZ_Plane", App.Vector(1, 0, 0))):
        if abs(abs(n.dot(axis)) - 1) < 1e-9:
            plane = planes[role]
            break
    else:
        raise ValueError("%s is not parallel to an origin plane: it needs a datum plane" % sk.Label)
    sk.AttachmentSupport = [(plane, "")]
    sk.MapMode = "FlatFace"
    sk.AttachmentOffset = App.Placement()
    sk.recompute()
    sk.AttachmentOffset = sk.Placement.inverse().multiply(want)
    if offset:
        sk.setExpression(".AttachmentOffset.Base.z", offset)
    sk.recompute()
    return plane.Name


def set_if(obj, prop, v):
    """obj.prop = v unless it already is (Quantities by value). True if it changed."""
    cur = obj.getPropertyByName(prop)
    a = getattr(cur, "Value", cur)
    b = getattr(v, "Value", v)
    if a == b or (isinstance(a, float) and isinstance(b, (int, float)) and abs(a - b) < 1e-12):
        return False
    setattr(obj, prop, v)
    return True
