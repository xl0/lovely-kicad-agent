"""Colours to materials: plain numbers, no Blender. Colours are sRGB 0..1 here; a GLB's are linear."""
import colorsys
import fnmatch

# name: (as KiCad writes it into the GLB, sRGB 0..255; what we paint over bare laminate; over copper)
MASKS = {
    'green': ((20, 51, 36), (2, 60, 29), (4, 98, 45)),
    'light green': ((91, 168, 12), (60, 130, 14), (96, 176, 30)),
    'saturated green': ((13, 104, 11), (6, 84, 14), (18, 126, 26)),
    'red': ((181, 19, 21), (134, 8, 10), (184, 22, 20)),
    'light red': ((210, 40, 14), (170, 26, 12), (216, 50, 24)),
    'red/orange': ((239, 53, 41), (196, 40, 26), (238, 66, 44)),
    'blue': ((2, 59, 162), (0, 38, 104), (2, 70, 160)),
    'light blue 1': ((54, 79, 116), (38, 60, 96), (62, 92, 136)),
    'light blue 2': ((61, 85, 130), (42, 64, 108), (68, 98, 150)),
    'green/blue': ((21, 70, 80), (8, 58, 68), (22, 92, 104)),
    'black': ((11, 11, 11), (17, 17, 19), (30, 30, 33)),
    'white': ((245, 245, 245), (226, 226, 222), (240, 240, 236)),
    'purple': ((32, 2, 53), (44, 8, 72), (74, 22, 112)),
    'light purple': ((119, 31, 91), (96, 22, 74), (134, 42, 106)),
    'yellow': ((194, 195, 0), (190, 164, 8), (222, 196, 28)),
}
# what lies on bare copper: colour, roughness
FINISHES = {
    'gold': ((250, 208, 128), .30),
    'tin': ((206, 208, 210), .34),
    'silver': ((226, 226, 224), .26),
    'copper': ((226, 146, 106), .34),
}
FINISH_OF = {  # KiCad's names in the stackup
    'enig': 'gold', 'enepig': 'gold', 'hard gold': 'gold', 'immersion gold': 'gold', 'hal snpb': 'tin', 'hal lead-free': 'tin',
    'immersion tin': 'tin', 'immersion nickel': 'silver', 'immersion silver': 'silver', 'ht_osp': 'copper', 'osp': 'copper'}

# The colours of KiCad's own 3D models (counted over the STEP files of its libraries; what they are on is certain): sRGB: kind
LIBRARY = {
    (.148, .145, .145): 'plastic', (.824, .820, .781): 'tin', (.859, .738, .496): 'gold', (.691, .664, .598): 'mark',
    (.895, .891, .813): 'plastic', (.337, .678, .443): 'plastic', (.137, .402, .727): 'plastic', (.273, .273, .273): 'plastic',
    (.700, .100, .050): 'plastic', (.809, .426, .148): 'plastic', (.883, .711, .492): 'plastic', (.250, .262, .281): 'plastic',
    (.379, .270, .215): 'ceramic', (.082, .086, .094): 'ceramic', (.704, .270, .083): 'copper', (.832, .680, .066): 'plastic',
}
METALS = ('tin', 'gold', 'copper', 'steel')
KINDS = METALS  # that a person can ask for by name; all else is a colour
NAMES = {'black': '#1c1c1e', 'grey': '#6a6c70', 'white': '#eceae4', 'red': '#b3201c', 'orange': '#d9691c', 'yellow': '#e0b21c', 'green': '#2f8f4a',
         'blue': '#2358a8', 'beige': '#d9ccaa', 'brown': '#5f4236'}


def to_srgb(linear):
    return tuple(12.92 * c if c <= .0031308 else 1.055 * c ** (1 / 2.4) - .055 for c in linear[:3])


def to_linear(srgb):
    return tuple(c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in srgb[:3])


def colour(text):
    """sRGB 0..1 of '#rrggbb', '#rgb' or 'r,g,b' (0..255)"""
    t = text.strip().lstrip('#')
    if ',' in t:
        found = [int(v) / 255 for v in t.split(',')]
    elif len(t) == 3:
        found = [int(c * 2, 16) / 255 for c in t]
    elif len(t) == 6:
        found = [int(t[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    else:
        raise ValueError(f'{text!r} is no colour: #rrggbb or r,g,b')
    if len(found) != 3 or not all(0 <= v <= 1 for v in found):
        raise ValueError(f'{text!r} is no colour: #rrggbb or r,g,b')
    return tuple(found)


def mask(asked, in_glb):
    """(over laminate, over copper) as sRGB, and in words where it is from. `asked`: a name, a colour or None; `in_glb`: the numbers the GLB has.
    KiCad puts sRGB numbers there as if they were linear, a colour from the stackup a fifth darker, its default as it is"""
    if asked and asked.lower() not in MASKS:
        c = colour(asked)
        return tuple(v * .72 for v in c), c, f'{asked}, as asked'
    if asked:
        name, why = asked.lower(), 'as asked'
    elif in_glb is None:
        name, why = 'green', 'as the GLB has no solder mask'
    elif near(in_glb, [v / 255 for v in MASKS['green'][0]], .004):
        name, why = 'green', 'as the stackup names no colour'
    else:
        own = [min(1., v / .8) for v in in_glb]
        name = next((n for n, (k, *_) in MASKS.items() if near(own, [v / 255 for v in k], .006)), None)
        if name is None:
            return tuple(v * .72 for v in own), tuple(own), "the stackup's own colour #" + ''.join(f'{round(v * 255):02x}' for v in own)
        why = 'from the stackup'
    return tuple(v / 255 for v in MASKS[name][1]), tuple(v / 255 for v in MASKS[name][2]), f'{name}, {why}'


def near(a, b, within):
    return all(abs(x - y) <= within for x, y in zip(a, b))


def kind_of(srgb, alpha=1., metallic=0., share=1.):
    """(kind, whether that is a guess) of a part's colour. `metallic`: KiCad says it only of the bodies it makes up for parts without a model.
    `share`: how much of the part's surface has it: brownish greys are pins if it is little, housings if it is much"""
    if metallic >= .5:
        return 'steel', False
    for known, kind in LIBRARY.items():
        if near(srgb, known, .006):
            return kind, False
    if alpha < .95:
        return 'clear', False
    h, s, v = colorsys.rgb_to_hsv(*srgb)
    h *= 360
    if v < .34:
        return 'plastic', False
    if s < .13 and share < .02 and v > .5:
        return 'mark', False  # the dot at pin 1
    if s < .13:
        return ('steel', True) if v < .93 else ('plastic', True)
    if s < .28 and .4 < v < .85 and share < .4:
        return 'tin', True
    if 42 <= h <= 62 and s > .8 and v > .6 and share < .3:  # plain yellow, on a few contacts
        return 'gold', True
    if 32 <= h <= 56 and .28 <= s <= .80 and v > .6:
        return 'gold', True
    if 12 <= h < 32 and .45 <= s <= .9 and .45 < v < .95:
        return 'copper', True
    return 'plastic', False


def override(ref, number, rules):
    """What the last of `rules` [(pattern, number of the colour, what)] says of this part's colour with this number (1: it covers most), or None"""
    found = [what for pattern, n, what in rules if n == number and fnmatch.fnmatchcase(ref, pattern)]
    return found[-1] if found else None


def hidden(ref, rules):
    return any(what == 'hide' and fnmatch.fnmatchcase(ref, pattern) for pattern, _, what in rules)
