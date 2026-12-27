"""What a part on a board is, what plugs into it, and how tall it is. Plain Python that needs neither KiCad nor FreeCAD: the freecad skill reads this file too
(its agent_parts.py), so it stays without imports from the package.

kind(ref, lib, value) -> (kind, plug or None)
  kinds: connector, board-plug (the board itself is the plug, as a USB-A stick), button, led, testpoint, header
         (vertical pins: reached from above), passive, ic, mechanical, unknown
  plug:  {name, w, h, source, sure}: the mating plug's body (mm, across and up, as it faces the socket; 0: nothing bigger
         than the part itself, as wires; None: not known, ask) that must pass the case's opening, where the numbers come
         from, and whether they are a standard's or maker's limit (sure) or a typical cable's (check with the cable).
         depth only for the board as a plug: how much of it a socket takes
The table is small on purpose: what is not in it is asked of the person, never guessed.
"""
import functools
import math
import os
import re

# (pattern on "lib:footprint value ref", plug) -- first match wins
PLUGS = [
    (r"USB[_ -]?A[_ -]?PCB|USB_A_PCB", "board-plug",
     dict(name="USB-A plug made of the board", w=12.0, h=4.5, depth=9.3, sure=False, socket="a USB-A socket",
          source="USB 2.0 Fig. 6-9: 12.0 mm mating length, the cable's boot stays at least 2.67 mm from the receptacle's "
                 "face, so about 9.3 mm go in; no standard covers a bare board as a plug")),
    (r"USB[_ -]?C|TYPE-?C|USB-C|GT-USB-7010|GCT_USB4\d{3}", "connector",
     dict(name="USB-C plug", w=12.85, h=7.0, sure=True,
          source="USB Type-C Cable and Connector Specification R2.5, Fig. 3-3: overmold at most 12.85 x 7.0, shell 6.65 +-0.10")),
    (r"USB[_ -]?Micro|Micro[_ -]?USB|MICRO-USB|USB_MICRO", "connector",
     dict(name="Micro-USB plug", w=10.6, h=8.5, sure=True,
          source="Micro-USB Cables and Connectors Specification 1.01, Fig. 4-5: overmold at most 10.6 x 8.5")),
    (r"USB[_ -]?B\b|USB_B_|USB-B", "connector",
     dict(name="USB-B plug", w=11.5, h=10.5, sure=True, source="USB 2.0 specification: Standard-B overmold at most 11.5 x 10.5")),
    (r"USB[_ -]?A\b|USB_A_|USB-A", "connector",
     dict(name="USB-A plug", w=16.0, h=8.0, sure=True, source="USB 2.0 specification, Fig. 6-9: overmold at most 16.0 x 8.0")),
    (r"RJ45|8P8C|RJ-45", "connector",
     dict(name="RJ45 plug with boot", w=14.0, h=13.0, sure=False,
          source="no standard limit found; plug body 11.7 x 8 (ISO/IEC 8877), boots of common cables about 14 x 13: typical")),
    (r"HDMI[_ -]?(Mini|Micro|C\b|D\b)", "connector",
     dict(name="HDMI mini or micro plug", w=None, h=None, sure=False, source="not in the table: ask what cable")),
    (r"HDMI|690-019", "connector",
     dict(name="HDMI type A plug", w=21.2, h=11.0, sure=False,
          source="no standard limit found; common cables about 21 x 11: typical, check with the cable")),
    (r"BarrelJack|DC[-_ ]?IN|DC-0\d\d|PJ-0\d\d|DCJ", "connector",
     dict(name="DC barrel plug", w=10.0, h=10.0, sure=True,
          source="CUI PP3 series plugs: body about 8-8.2 mm, barrel 9.5 or 14 long; 10 is a safe size")),
    (r"\bDSUB-9|\bDE-?9\b|\bDB-?9\b|D-?Sub[_ -]?9", "connector",
     dict(name="D-sub 9 plug with its hood", w=31.0, h=16.0, sure=False,
          source="ITT Cannon DE121073-154, Multicomp MP002016 hoods: 31 x 16; other hoods differ")),
    (r"TerminalBlock|Terminal_Block|AK300|KF301|DG30", "connector",
     dict(name="wires into a screw terminal", w=0.0, h=0.0, sure=False,
          source="no plug: the wires go in from the side, the screws are turned from above")),
    (r"JST_SH|SRSS|SHR-", "connector",
     dict(name="JST SH plug (SHR)", w=None, h=2.8, sure=True, pitch=1.0, add=3.0,
          source="JST SH datasheet: SHR housing (n-1) x 1.0 + 3.0 wide (flanged (n-1) + 5.0), 2.8 high")),
    (r"JST_PH|-PH-|PHR-", "connector",
     dict(name="JST PH plug (PHR)", w=None, h=4.5, sure=True, pitch=2.0, add=3.8,
          source="JST PH datasheet: PHR housing (n-1) x 2.0 + 3.8 wide, 4.5 high")),
    (r"JST_XH|-XH-|XHP-", "connector",
     dict(name="JST XH plug (XHP)", w=None, h=5.7, sure=True, pitch=2.5, add=4.8,
          source="JST XH datasheet: XHP housing (n-1) x 2.5 + 4.8 wide, 5.7 high")),
    (r"micro[_ -]?SD|TF[-_ ]?CARD|MicroSD", "connector",
     dict(name="microSD card", w=11.0, h=1.0, sure=True, finger=True,
          source="card makers' data sheets: microSD 11 x 15 x 1.0; a finger or nail must reach it")),
    (r"SD[_ -]?Card|SDCARD", "connector",
     dict(name="SD card", w=24.0, h=2.1, sure=True, source="card makers' data sheets: SD 24 x 32 x 2.1")),
]


def kind(ref, lib, value):
    text = "%s %s %s" % (lib, value, ref)
    foot = lib.split(":")[-1]
    for pat, k, plug in PLUGS:
        if re.search(pat, text, re.I):
            p = dict(plug)
            if p.get("w") is None and "pitch" in p:   # width from the number of pins
                n = re.search(r"1x0?(\d+)|(\d+)P\b|_(\d+)P|SM0?(\d+)B|S(\d+)B", foot + " " + value, re.I)
                pins = int(next(g for g in n.groups() if g)) if n else None
                p["w"] = round((pins - 1) * p["pitch"] + p["add"], 2) if pins else None
            return k, p
    if re.search(r"TestPoint|^TP\d", foot + " " + ref, re.I):
        return "testpoint", None
    if re.search(r"SolderJumper|Jumper|NetTie", foot, re.I):
        return "passive", None
    if re.search(r"SW_|Button|Switch|KEY-|TACT|TS-\d", text, re.I) or re.match(r"SW\d", ref):
        return "button", None
    if re.search(r"\bLED|LED[_-]", text, re.I) or re.match(r"LED", ref):
        return "led", None
    if re.search(r"PinHeader|PinSocket|HDR-|Header", text, re.I) and re.search(r"Vertical|-V-|_V\b", foot, re.I):
        return "header", None
    if re.search(r"MountingHole|Standoff|Fiducial|StitchingVia|Logo", foot, re.I) or re.match(r"(M|H|FID|STITCH)\d", ref):
        return "mechanical", None
    if re.match(r"(R|C|L|FB|D|F|Y|X|Q)\d", ref) and not re.match(r"(CN|CON)", ref):
        return "passive", None
    if re.match(r"U\d|IC\d", ref):
        return "ic", None
    if re.match(r"(J|P|CN|CON|X|USB|DC|I2C|CE)\w*", ref, re.I):
        return "connector", None              # a connector the table does not know: ask what plugs in
    return "unknown", None


SMD = r"SMD|SOIC|SOP|SSOP|TSSOP|MSOP|QFN|QFP|DFN|SON|SOT|SOD|BGA|LGA|PLCC|_0[0-9]{3}_|\b0[0-9]{3}\b|1206|1210|2512|LED_0|CP_EIA"


def height(kind, lib):
    """How tall a part without a 3D model may be, mm, and why. Solder jumpers and net ties are copper only; small
    surface-mount parts stay under 2 mm (chip resistors and capacitors to 1206 under 1.8, SOT-23 1.12, SOIC 1.75 max by
    JEDEC MS-012, QFN about 1, PLCC LEDs 1.9), tantalum cases to D 2.8; surface-mount tact switches 2.5 to 5; anything
    else (through-hole, connectors, modules) is taken as 10."""
    foot = lib.split(":")[-1]
    if re.search(r"SolderJumper|NetTie", foot, re.I):
        return 0.1, "copper only"
    if kind in ("passive", "ic", "led", "testpoint") and re.search(r"CP_EIA|Tantal", foot, re.I):
        return 3.0, "a tantalum capacitor, up to 2.8 mm"
    if kind in ("passive", "ic", "led", "testpoint") and re.search(SMD, foot, re.I):
        return 2.0, "a small surface-mount part, under 2 mm"
    if kind == "button" and re.search(SMD + r"|SKQG|TL3342|PTS\d|EVQ", foot, re.I):
        return 5.0, "a surface-mount switch"
    return 10.0, "taken as 10 mm (not a small surface-mount part)"


# ---- heights from 3D models ----

POINT = re.compile(rb"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*([-\d.Ee+]+)\s*,\s*([-\d.Ee+]+)\s*,\s*([-\d.Ee+]+)\s*\)")
LARGEST = 12_000_000  # bytes of a model that are read; larger ones are whole assemblies, and slow


@functools.lru_cache(maxsize=None)
def model_box(path):
    """((x, y, z) least, (x, y, z) most) of the points in a STEP file, mm; None if it can't be had cheaply. Not a CAD reader: a model put together from
    parts that are turned in it comes out wrong, which the height of a part seldom shows."""
    if not os.path.isfile(path) or os.path.getsize(path) > LARGEST:
        return None
    with open(path, 'rb') as f:
        data = f.read()
    found = [tuple(map(float, m)) for m in POINT.findall(data)]
    if not found or b'.MILLI.,.METRE.' not in data.replace(b' ', b''):
        return None
    return tuple(map(min, zip(*found))), tuple(map(max, zip(*found)))


def model_height(path, offset=(0, 0, 0), rotation=(0, 0, 0), scale=(1, 1, 1)):
    """mm that a footprint's 3D model rises above the board, placed as the footprint says (degrees, KiCad's sense); None if not known"""
    box = model_box(path)
    if not box:
        return None
    top = -math.inf
    for corner in ((box[i][0], box[j][1], box[k][2]) for i in (0, 1) for j in (0, 1) for k in (0, 1)):
        x, y, z = (c * s for c, s in zip(corner, scale))
        a, b = (-math.radians(r) for r in rotation[:2])  # about z changes no height
        y, z = y * math.cos(a) - z * math.sin(a), y * math.sin(a) + z * math.cos(a)
        top = max(top, -x * math.sin(b) + z * math.cos(b))
    top += offset[2]
    return round(top, 2) if 0 < top < 100 else None


CHIPS = {'0201': 0.35, '0402': 0.55, '0603': 0.95, '0805': 1.35, '1206': 1.8, '1210': 2.7}  # capacitors, the tallest usual ones; resistors are flatter


def about(kind, lib):
    """(mm, why) without a model, as near as the package says it, for what may stand in the way: `height` above is the safe side for a case. None: not known"""
    foot = lib.split(':')[-1]
    if m := re.search(r'(?:^|[RCL]_|LED_|FB_)(0201|0402|0603|0805|1206|1210)(?=_|$)', foot):
        return CHIPS[m[1]], f'the most of a {m[1]}'
    if kind == 'testpoint' or re.search(r'Fiducial|StitchingVia|Logo|NetTie|SolderJumper', foot, re.I):
        return 0.0, 'copper only'
    if m := re.search(r'CP?_Elec_[\d.]+x([\d.]+)|_H(\d+(?:\.\d+)?)mm', foot):
        return float(m[1] or m[2]), 'by the name of its footprint'
    mm, why = height(kind, lib)
    return (None, 'not known') if mm >= 10 else (mm, why)
