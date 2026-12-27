"""What a part on the board is, for a case: does it need an opening, a window, nothing; what plugs into it (`kind`, `PLUGS`), how tall it is (`height`).
The table is the kicad skill's, skills/kicad/scripts/kicad_agent/plugs.py, read by its path: the facts of a board come through that skill anyway
(`fc board`). Without it FreeCAD work that has no board goes on as ever; only who asks for a part's kind or height is told what is missing."""
import importlib.util
import os

PATH = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), "../../../kicad/scripts/kicad_agent/plugs.py"))

if os.path.isfile(PATH):
    _spec = importlib.util.spec_from_file_location("kicad_plugs", PATH)
    _plugs = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_plugs)
    PLUGS, kind, height = _plugs.PLUGS, _plugs.kind, _plugs.height
else:
    def kind(*_):
        raise RuntimeError("the sizes of plugs and parts are in the kicad skill, which belongs beside this one: no " + PATH)

    PLUGS, height = [], kind

NO_OPENING = {"passive": "a small part that needs no access", "ic": "a chip that needs no access",
              "testpoint": "a test point (reached with the case open)", "mechanical": "a mechanical part",
              "header": "vertical pins, reached from above (a lid window if needed)"}
