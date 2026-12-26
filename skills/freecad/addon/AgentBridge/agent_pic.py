"""Pictures of a model for the agent, from its own camera: the person's view is not touched. Works in the GUI and in
freecadcmd (needs an X display for the GL context: Xvfb will do).

picture(path, objects, side="iso", size=(1000, 750), labels=(), section=None, transparent=(), colors={}, title="")
  objects      shapes to draw: {name: Part.Shape} or a list of document objects
  side         front back left right top bottom iso iso2 (from the back-left), or a view direction (x, y, z)
  labels       names of faces to label, "Obj:Face7", or "all": every face big enough on screen and visible
  section      ("x"|"y"|"z", offset): cut away what is on the + side of the plane, cut faces in red, looking at the cut
Returns {"path", "mm_per_px", "labels": {label: [x, y]}}.
"""
import math
import FreeCAD as App
import Part
from pivy import coin

SIDES = {"front": (0, 1, 0), "back": (0, -1, 0), "left": (1, 0, 0), "right": (-1, 0, 0), "top": (0, 0, -1),
         "bottom": (0, 0, 1), "iso": (-1, 1, -1), "iso2": (1, -1, -1)}
PALETTE = [(0.62, 0.70, 0.80), (0.30, 0.55, 0.30), (0.85, 0.70, 0.35), (0.70, 0.45, 0.65), (0.45, 0.65, 0.70),
           (0.80, 0.50, 0.40), (0.55, 0.55, 0.55)]
CUTS = [(0.85, 0.12, 0.12), (0.70, 0.15, 0.75), (0.95, 0.80, 0.10), (0.10, 0.60, 0.20)]   # cut faces, per object


def _shapes(objects):
    if isinstance(objects, dict):
        return list(objects.items())
    return [(o.Label, o.Shape) for o in objects if hasattr(o, "Shape") and not o.Shape.isNull()]


def _cut(shape, axis, off):
    bb = shape.BoundBox
    if bb.isValid() is False:
        return shape
    big = bb.DiagonalLength * 2 + 10
    i = "xyz".index(axis)
    lo = [bb.XMin - 5, bb.YMin - 5, bb.ZMin - 5]
    size = [bb.XLength + 10, bb.YLength + 10, bb.ZLength + 10]
    lo[i] = off
    size[i] = big
    box = Part.makeBox(size[0], size[1], size[2], App.Vector(*lo))
    return shape.cut(box)


def _face_node(face, color, transp, name):
    pts, tris = face.tessellate(0.05 + face.BoundBox.DiagonalLength * 0.002)
    if not tris:
        return None
    sep = coin.SoSeparator()
    mat = coin.SoMaterial()
    mat.diffuseColor = color
    mat.ambientColor = tuple(c * 0.45 for c in color)
    mat.specularColor = (0.15, 0.15, 0.15)
    mat.transparency = transp
    co = coin.SoCoordinate3()
    co.point.setValues(0, len(pts), [(p.x, p.y, p.z) for p in pts])
    fs = coin.SoIndexedFaceSet()
    idx = []
    for t in tris:
        idx += [t[0], t[1], t[2], -1]
    fs.coordIndex.setValues(0, len(idx), idx)
    fs.setName(name)
    sep.addChild(mat)
    sep.addChild(co)
    sep.addChild(fs)
    return sep, pts, tris


def _edges_node(shape, dark):
    sep = coin.SoSeparator()
    ds = coin.SoDrawStyle()
    ds.lineWidth = 1.4
    col = coin.SoBaseColor()
    col.rgb = dark
    lm = coin.SoLightModel()
    lm.model = coin.SoLightModel.BASE_COLOR
    sep.addChild(lm)
    sep.addChild(ds)
    sep.addChild(col)
    pts, counts = [], []
    for e in shape.Edges:
        try:
            d = e.discretize(Deflection=0.05)
        except Exception:
            continue
        if len(d) < 2:
            continue
        pts += [(p.x, p.y, p.z) for p in d]
        counts.append(len(d))
    if pts:
        co = coin.SoCoordinate3()
        co.point.setValues(0, len(pts), pts)
        ls = coin.SoLineSet()
        ls.numVertices.setValues(0, len(counts), counts)
        sep.addChild(co)
        sep.addChild(ls)
    return sep


def picture(path, objects, side="iso", size=(1000, 750), labels=(), section=None, transparent=(), colors=None, title=""):
    from PIL import Image, ImageDraw, ImageFont
    colors = colors or {}
    w, h = size
    d = App.Vector(*(SIDES[side] if isinstance(side, str) else side))
    d.normalize()
    if section:
        axis, off = section
        d = App.Vector(*[(-1 if a == axis else 0) for a in "xyz"])
    up = App.Vector(0, 0, 1) if abs(d.z) < 0.9 else App.Vector(0, 1, 0)

    root = coin.SoSeparator()
    cam = coin.SoOrthographicCamera()
    root.addChild(cam)
    light = coin.SoDirectionalLight()
    light.direction = (d.x + 0.3 * up.x, d.y + 0.3 * up.y, d.z - 0.3)
    root.addChild(light)
    hints = coin.SoShapeHints()
    hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
    hints.shapeType = coin.SoShapeHints.UNKNOWN_SHAPE_TYPE
    hints.creaseAngle = 0.5
    root.addChild(hints)
    geo = coin.SoSeparator()
    root.addChild(geo)
    po = coin.SoPolygonOffset()
    faces = {}          # coin name -> (label, pts, tris)
    want_all = labels == "all"
    want = set(labels) if not want_all else set()
    drawn = _shapes(objects)
    for k, (name, shp) in enumerate(drawn):
        if section:
            shp = _cut(shp, axis, off)
        col = colors.get(name, PALETTE[k % len(PALETTE)])
        tr = 0.65 if name in transparent else 0.0
        fsep = coin.SoSeparator()
        fsep.addChild(po)
        for i, f in enumerate(shp.Faces):
            fc = col
            if section and type(f.Surface).__name__ == "Plane":
                n = f.normalAt(0, 0)
                c = f.CenterOfMass
                if abs(abs(getattr(n, axis)) - 1) < 1e-6 and abs(getattr(c, axis) - off) < 1e-4:
                    fc = CUTS[k % len(CUTS)]
            r = _face_node(f, fc, tr, "f%d_%d" % (k, i + 1))
            if r:
                fsep.addChild(r[0])
                faces["f%d_%d" % (k, i + 1)] = ("%s:Face%d" % (name, i + 1) if len(drawn) > 1 else "Face%d" % (i + 1), r[1], r[2])
        geo.addChild(fsep)
        geo.addChild(_edges_node(shp, (0.1, 0.1, 0.1) if tr == 0 else (0.45, 0.45, 0.5)))

    vp = coin.SbViewportRegion(w, h)
    cam.position = (-d.x * 1000, -d.y * 1000, -d.z * 1000)
    cam.pointAt(coin.SbVec3f(0, 0, 0), coin.SbVec3f(up.x, up.y, up.z))
    cam.viewAll(geo, vp, 1.08)
    # FreeCAD's renderer (Qt's offscreen GL surface); Coin's own fails on Xvfb ("Couldn't create GLX context")
    import FreeCADGui as Gui
    rr = Gui.SoQtOffscreenRenderer(w, h)
    rr.setBackgroundColor(1, 1, 1)
    if not rr.render(root):
        raise RuntimeError("offscreen rendering failed")
    rr.writeToImage(path)
    img = Image.open(path).convert("RGB")

    # labels: on a visible point of each face, found by picking our own scene
    vv = cam.getViewVolume(w / h)
    placed = {}
    pick = coin.SoRayPickAction(vp)
    for key, (label, pts, tris) in faces.items():
        if not want_all and label not in want and label.split(":")[-1] not in want:
            continue
        cands = sorted(tris, key=lambda t: -((pts[t[1]] - pts[t[0]]).cross(pts[t[2]] - pts[t[0]])).Length)[:12]
        if want_all:
            area = sum(((pts[t[1]] - pts[t[0]]).cross(pts[t[2]] - pts[t[0]])).Length / 2 for t in tris)
            px_area = area / (cam.height.getValue() / h) ** 2
            if px_area < 900:
                continue
        for t in cands:
            c = (pts[t[0]] + pts[t[1]] + pts[t[2]]) / 3
            s = vv.projectToScreen(coin.SbVec3f(c.x, c.y, c.z))
            x, y = s[0], s[1]
            if not (0.02 < x < 0.98 and 0.02 < y < 0.98):
                continue
            pick.setNormalizedPoint(coin.SbVec2f(x, y))
            pick.apply(root)
            pp = pick.getPickedPoint()
            if pp and pp.getPath().getTail().getName().getString() == key:
                placed[label] = [int(x * w), int((1 - y) * h)]
                break
    dr = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 13)
    except OSError:
        font = ImageFont.load_default()
    for label, (x, y) in placed.items():
        tw = dr.textlength(label, font=font)
        dr.ellipse((x - 3, y - 3, x + 3, y + 3), fill=(200, 0, 120))
        dr.rectangle((x + 5, y - 9, x + 9 + tw, y + 8), fill=(255, 255, 230), outline=(120, 120, 120))
        dr.text((x + 7, y - 8), label, fill=(0, 0, 0), font=font)
    mm_per_px = cam.height.getValue() / h
    # scale bar and caption
    bar = 10 ** math.floor(math.log10(mm_per_px * w / 4))
    bpx = bar / mm_per_px
    dr.line((20, h - 20, 20 + bpx, h - 20), fill=(0, 0, 0), width=3)
    dr.text((20, h - 40), "%g mm" % bar, fill=(0, 0, 0), font=font)
    right = d.cross(up)
    def axis_name(v):
        k = max(range(3), key=lambda i: abs(v[i]))
        return ("+" if v[k] > 0 else "-") + "XYZ"[k] if abs(v[k]) > 0.99 else ""
    axes = "   (right %s, up %s)" % (axis_name(right), axis_name(up)) if axis_name(right) and axis_name(up) else ""
    cap = (title or ("%s" % (side if not section else "section %s=%g, looking at the cut" % section))) + axes
    dr.text((20, 12), cap, fill=(0, 0, 0), font=font)
    img.save(path)
    return {"path": path, "mm_per_px": round(mm_per_px, 4), "labels": placed}
