"""Does a part go on a footprint? From two names: the distributor's `package` text and the footprint's name (KiCad's, EasyEDA's
and the usual own ones). `fits` answers yes, probable, unsure or no, with why. A name that says too little is never a yes."""
import math
import re

# other names of one outline: (pattern of the name's start, family, leads or None: the digits that follow)
OUTLINES = [
    (r'SC-?70-?5|SOT-?353|SC-?88A', 'SC70', 5), (r'SC-?70-?6|SOT-?363|SC-?88', 'SC70', 6), (r'SC-?70-?4|SC-?82', 'SC82', 4),
    (r'SOT-?323(?:-3L?)?|SC-?70(?:-3)?(?!-?\d)', 'SC70', 3),
    (r'SC-?74A|SOT-?753|T?SOT-?25(?![0-9])', 'SOT23', 5), (r'SC-?74(?!\w)|T?SOT-?26(?![0-9])', 'SOT23', 6),
    (r'T?SOT-?23(?:-THIN)?-(\d+)', 'SOT23', None), (r'T?SOT-?23|TO-?236|SC-?59', 'SOT23', 3),
    (r'SOT-?523|SOT-?416|SC-?75', 'SOT523', 3), (r'SOT-?553', 'SOT563', 5), (r'SOT-?563|SOT-?666', 'SOT563', 6),
    (r'SOT-?583', 'SOT583', 8), (r'SOT-?5X3-(\d)', 'SOT563', None), (r'SOT-?723', 'SOT723', 3), (r'SOT-?143', 'SOT143', 4),
    (r'SOT-?89-(\d)', 'SOT89', None), (r'SOT-?89', 'SOT89', 3), (r'SOT-?223-(\d)', 'SOT223', None), (r'SOT-?223', 'SOT223', None),
    (r'SOD-?123', 'SOD123', 2), (r'SOD-?323|SC-?76|SC-?90', 'SOD323', 2), (r'SOD-?523|SC-?79', 'SOD523', 2), (r'SOD-?723', 'SOD723', 2),
    (r'SOD-?923', 'SOD923', 2), (r'SOD-?128', 'SOD128', 2), (r'SOD-?882', 'SOD882', 2),
    (r'SMA|DO-?214AC', 'SMA', 2), (r'SMB|DO-?214AA', 'SMB', 2), (r'SMC|DO-?214AB', 'SMC', 2),
    (r'TO-?252|DPAK', 'TO252', None), (r'TO-?263|D2PAK', 'TO263', None),
]
FAMILIES = {'SOIC': 'SO', 'SOP': 'SO', 'SO': 'SO', 'HSOP': 'SO', 'HSOIC': 'SO', 'SOL': 'SO', 'TSSOP': 'TSSOP', 'HTSSOP': 'TSSOP', 'ETSSOP': 'TSSOP',
            'SSOP': 'SSOP', 'QSOP': 'QSOP', 'MSOP': 'MSOP', 'HMSOP': 'MSOP', 'VSSOP': 'VSSOP', 'TSOP': 'TSOP',
            'QFN': 'QFN', 'VQFN': 'QFN', 'WQFN': 'QFN', 'UQFN': 'QFN', 'HVQFN': 'QFN', 'LQFN': 'QFN', 'TQFN': 'QFN', 'DHVQFN': 'QFN',
            'UFQFPN': 'QFN', 'VFQFPN': 'QFN', 'MLF': 'QFN', 'VQFN-HR': 'QFN', 'VQFNHR': 'QFN', 'PQFN': 'PQFN',
            'DFN': 'DFN', 'WDFN': 'DFN', 'UDFN': 'DFN', 'VDFN': 'DFN', 'TDFN': 'DFN', 'SON': 'DFN', 'WSON': 'DFN', 'VSON': 'DFN', 'USON': 'DFN',
            'X2SON': 'DFN', 'X1SON': 'DFN',
            'LQFP': 'QFP', 'TQFP': 'QFP', 'QFP': 'QFP', 'HTQFP': 'QFP', 'PQFP': 'QFP',
            'BGA': 'BGA', 'DSBGA': 'WLCSP', 'WLCSP': 'WLCSP', 'LGA': 'LGA'}    # and every other ...BGA: caBGA, FBGA, LFBGA, ...
METRIC = {'0402': '01005', '0603': '0201', '1005': '0402', '1608': '0603', '2012': '0805', '3216': '1206', '3225': '1210', '4532': '1812',
          '5025': '2010', '6332': '2512'}
IMPERIAL = ('01005', '0201', '0402', '0603', '0805', '1206', '1210', '1812', '2010', '2512')
CHIP_MM = {'0201': (0.3, 0.6), '0402': (0.5, 1.0), '0603': (0.8, 1.6), '0805': (1.25, 2.0)}
# footprint libraries' words before the outline
PREFIX = r'^(?:(?:R|C|L|D|LED|F|FB|Fuse|Diode|Ferrite|CP|Winbond|Texas|ST|Analog|Diodes|Nexperia|NXP|Maxim|Microchip|Infineon|OnSemi|onsemi|Rohm|Vishay|Bosch)(?:_Small)?_|(?:R|C|L|FB|F|LED)(?=\d{4}(?!\d)))'


def chip_of(name):
    """(the imperial chip code a footprint or package name says, sure): 'C_0402_1005Metric', 'R0402', '1608_C', '0402'."""
    m = re.match(r'(?:\w+?_)??(\d{4,5})_(\d{4})Metric', name)
    if m:
        return m[1], True
    m = re.fullmatch(r'(?:(?:R|C|L|FB|F|D|LED)_?)?(\d{4,5})(?:_(?:R|C|L|FB|F|D|LED))?(?:[-_](?:RD|HandSolder|S|Pad\w*)(?:_\w+)?)?(?:\([^)]*\))?', name, re.I)
    if not m:
        return None, False
    code = m[1]
    if code in IMPERIAL:
        return code, code not in ('0402', '0603') or bool(re.match(r'\d|(R|C|L|LED|FB|F)\d', name))  # else: inch or metric?
    if code in METRIC:
        return METRIC[code], True
    return None, False


def parse_can(u, footprint):
    """Crystals, oscillators, inductors and the like, which go by their body: 'SMD3215-2P', 'SMD,7.1x6.5mm', 'Crystal_SMD_2016-4Pin_2.0x1.6mm',
    'IND-SMD_L7.1-W6.5-P5.60'."""
    if footprint and not re.match(r'(CRYSTAL|OSCILLATOR|OSC|XTAL|IND)[-_]|SMD\d{4}$', u):
        return None
    if not footprint and not u.startswith('SMD'):
        return None
    size = re.search(r'(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)MM', u) or re.search(r'[-_]L(\d+(?:\.\d+)?)-W(\d+(?:\.\d+)?)', u)
    code = re.search(r'SMD[-_]?(\d\d)(\d\d)(?!\d)', u)
    if size:
        body = (float(size[1]), float(size[2]))
    elif code:
        body = (int(code[1]) / 10, int(code[2]) / 10)
    else:
        return None
    n = re.search(r'-(\d+)P(?:IN)?(?![\d.])', u)
    return {'fam': 'body', 'body': tuple(sorted(body)), 'n': int(n[1]) if n else None, 'ep': False}


def parse(name, footprint=False):
    """What a name says of the package: {chip} or {fam, n: leads without the exposed pad, body: (small, large) mm, width: of
    an SO body, pitch, ep, thin}. {} if nothing is understood."""
    name = (name or '').split(':')[-1].strip()
    if re.search(r'x[248](?!\d)', name) and re.match(r'\d{4}x', name):
        return {'array': name}
    chip, sure = chip_of(name)
    if chip:
        return {'chip': chip, 'sure': sure}
    if footprint:
        if ball := re.search(r'(?<![A-Za-z])[A-Za-z]{0,5}BGA(?=[-_]?\d)', name):    # after any maker: 'Lattice_caBGA-381_...'
            name = name[ball.start():]
        name = re.sub(PREFIX, '', name)
    u = name.upper()
    if can := parse_can(u, footprint):
        return can
    out = {}
    for pattern, fam, n in OUTLINES:
        m = re.match(f'(?:{pattern})', u)
        if m and not (fam in ('SMA', 'SMB', 'SMC') and re.match(r'SMD|SM[ABC]-?(?:CON|JACK|[0-9])', u)):
            digits = next((g for g in m.groups() if g), None)
            out = {'fam': fam, 'n': int(digits) if digits else n}
            rest = u[m.end():]
            if fam in ('SOT23', 'SOD123', 'SOD323', 'SOD523', 'SOD923', 'SMA', 'SMB', 'SMC'):
                flat = re.match(r'(FL|F|W|HE|T)(?![A-Z0-9])', rest) or u.startswith('TSOT') and ['', 'T']
                if flat:
                    out['variant'] = flat[1]
            break
    else:
        m = re.match(r'(VQFN-HR|VQFNHR|[A-Z0-9]*?(?:QFN|QFPN|QFP|DFN|SON|BGA|LGA|SOIC|SSOP|MSOP|SOP|TSOP|SOL|SO|MLF|WLCSP))(?=[-_\d(]|$)', u)
        if not m or m[1] not in FAMILIES and not m[1].endswith('BGA'):
            return {}
        out = {'fam': FAMILIES.get(m[1], 'BGA')}
        rest = u[m.end():]
        # DFN1006-2, DFN2510A-10, DFN3x3-8: the size stands before the leads
        size = re.match(r'[-_]?(\d{2})(\d{2})[A-Z]?-(\d+)', rest) or re.match(r'[-_]?(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)(?:MM)?-(\d+)', rest)
        if size:
            a, b = float(size[1]), float(size[2])
            if 'X' not in size[0]:
                a, b = a / 10, b / 10
            out.update(n=int(size[3]), body=tuple(sorted((a, b))))
        else:
            n = re.match(r'[-_]?(\d+)(?![.\dX])', rest)
            if n:
                out['n'] = int(n[1])
    body = re.search(r'(?<![EP\d.])(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)(?:MM)?(?![\d.]*-\d)', u.split('_EP')[0].split('-EP')[-1] if 'fam' in out else '')
    easy = re.search(r'[_-]L(\d+(?:\.\d+)?)-W(\d+(?:\.\d+)?)', u)
    if body or easy:
        g = body or easy
        out.setdefault('body', tuple(sorted((float(g[1]), float(g[2])))))
    pitch = re.search(r'(?:_P|-P|P=)(\d+(?:\.\d+)?)(?:MM)?', u)
    if pitch:
        out['pitch'] = float(pitch[1])
    out['ep'] = bool(re.search(r'[-_]\d*EP(?![A-Z])|EXPOSED|POWERPAD|THERMALVIAS', u))
    if out.get('fam') == 'SO':
        mil = re.search(r'(\d{3})\s?MIL', u)
        width = {'150': 3.9, '208': 5.3, '300': 7.5}.get(mil[1]) if mil else None
        if not width and 'body' in out:
            width = out['body'][0]
        if not width:
            width = 7.5 if re.search(r'-WB|\d+W(?![A-Z])', u) else 3.9 if '-NB' in u else None
        if width:
            out['width'] = width
    return out


def by_pads(package, land, fab=None):
    """(probable | unsure, why) by the footprint's pads and Fab outline, against a leadless package's pin count and size in the
    text; `land` [[number, x, y, width, height]], `fab` [width, height] or None. None where that says nothing: another kind of
    package, or one without a size (balls are counted without one)."""
    a = parse(package)
    balls = a.get('fam') in ('BGA', 'WLCSP')
    if not land or a.get('fam') not in ('QFN', 'DFN', 'PQFN', 'LGA', 'BGA', 'WLCSP') or not a.get('n') or not (balls or a.get('body')):
        return None
    bodies = (a['body'], a['body'][::-1]) if 'body' in a else ()
    drawn = fab and any(all(abs(e - s) <= 0.15 for e, s in zip(fab, body)) for body in bodies)
    # some libraries draw only a pin 1 mark on the Fab layer: no outline
    outline = f', Fab outline {fab[0]:.3g}x{fab[1]:.3g} mm' if fab and min(fab) > 0.5 else ''
    pads = {}    # number: its box, of all pads that carry it
    for number, x, y, w, h in land:
        x0, y0, x1, y1 = pads.get(number, (x, y, x, y))
        pads[number] = min(x0, x - w / 2), min(y0, y - h / 2), max(x1, x + w / 2), max(y1, y + h / 2)

    def extent(boxes):
        return [max(b[i + 2] for b in boxes) - min(b[i] for b in boxes) for i in (0, 1)]
    mid = [(min(b[i] for b in pads.values()) + max(b[i + 2] for b in pads.values())) / 2 for i in (0, 1)]
    half = [e / 2 for e in extent(pads.values())]
    middle = [n for n, b in pads.items() if all(abs((b[i] + b[i + 2]) / 2 - mid[i]) < 0.25 * half[i] for i in (0, 1))]
    if balls:
        centres = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in pads.values()]
        if len(centres) < 4:
            return None
        pitch = min(math.dist(p, q) for i, p in enumerate(centres) for q in centres[i + 1:])
        across = extent(pads.values())
        size = f', {a["body"][0]:g}x{a["body"][1]:g} mm' if bodies else ', no size'
        text = f'{len(pads)} balls, pitch {pitch:.3g}{outline}; the part ({package}) has {a["n"]}{size}'
        # the balls stay inside the body, a few pitches from its edge at most
        fits_body = not bodies or drawn or any(all(s - 4 * pitch <= e <= s + 0.1 for e, s in zip(across, body)) for body in bodies)
        if len(pads) == a['n'] and fits_body and not (a.get('pitch') and abs(a['pitch'] - pitch) > 0.02):
            return 'probable', f'by the pads: {text}: compare with the data sheet'
        return 'unsure', f'the footprint has {text}'
    if a['fam'] == 'LGA':    # pads under the body in any arrangement: their numbers are counted, and only the outline has a size
        text = f'{len(pads)} pad numbers{outline or ", no Fab outline"}; the part ({package}) has {a["n"]}, {a["body"][0]:g}x{a["body"][1]:g} mm'
        if len(pads) == a['n'] and drawn:
            return 'probable', f'by the pads: {text}: compare with the data sheet'
        return 'unsure', f'the footprint has {text}'
    signal = [b for n, b in pads.items() if n not in middle]
    if len(signal) < 2:
        return None
    across = extent(signal)
    centres = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in signal]
    pitch = min(math.dist(p, q) for i, p in enumerate(centres) for q in centres[i + 1:])
    text = (f'{len(signal)} pads{" and one in the middle" if middle else ""}, pitch {pitch:.3g}, {across[0]:.3g}x{across[1]:.3g} mm across{outline}; '
            f'the part ({package}) has {a["n"]}, {a["body"][0]:g}x{a["body"][1]:g} mm')
    # the size: the pads end at the body's edge or a little outside, on the sides that have them; or the Fab outline has it
    # (a Fab layer that says otherwise is no proof: libraries draw other things there)
    within = [body for body in bodies if all(e <= s + 1.0 for e, s in zip(across, body))]
    size = within and (drawn or any(any(e >= s - 0.1 for e, s in zip(across, body)) for body in within))
    count = len(signal) == a['n'] or not a['ep'] and bool(middle) and len(pads) == a['n']
    if count and size and not (a['ep'] and not middle) and not (a.get('pitch') and abs(a['pitch'] - pitch) > 0.02):
        return 'probable', f'by the pads: {text}: compare with the data sheet'
    return 'unsure', f'the footprint has {text}'


# footprint names of pin headers: what the data call the part
HEADERS = {'pinheader': 'Pin Headers', 'pinsocket': 'Female Headers', 'idcheader': 'IDC Connectors'}


def header(about, footprint, land=None):
    """(probable | unsure | no, why) for a pin header, socket or boxed (IDC) header: by rows, pins and pitch, of the footprint's
    name or else its pads, against `about` (the data's words on the part: kind, structure '2x5P', 'P=2.54mm'). None for others."""
    name = footprint.split(':')[-1]
    plain = re.sub(r'[-_ ]', '', name).lower()
    kind = next((sub for word, sub in HEADERS.items() if word in plain), None)
    pins = re.search(r'(?<!\d)([1-4])[x*×]0*(\d+)\s?P', about)
    pitch = re.search(r'P=(\d+(?:\.\d+)?)mm', about)
    if not kind or kind not in about or not pins or not pitch:
        return None
    centres = {number: (x, y) for number, x, y, *_ in land or [] if number.isdigit()}
    named = re.search(r'(?<!\d)([1-4])x0*(\d+)(?![\d.])', name)
    count = int(named[1]) * int(named[2]) if named else len(centres)
    spaced = re.search(r'P(\d+(?:\.\d+)?)mm', name) or re.search(r'(?<![\d.])([12]\.\d+)(?!\d)', name)
    spacing = float(spaced[1]) if spaced else min((math.dist(p, q) for i, p in enumerate(centres.values()) for q in list(centres.values())[i + 1:]), default=None)
    if not count or not spacing:
        return None
    k, at = int(pins[1]) * int(pins[2]), float(pitch[1])
    if k != count or abs(at - spacing) > 0.02:
        return 'no', f'the part has {k} pins at {at:g} mm, footprint {name} {count} at {spacing:.3g}'
    right = '弯插' in about or 'Right Angle' in about
    if 'Horizontal' in name and not right or 'Vertical' in name and right:
        return 'unsure', f'one of part and footprint {name} is right-angled, the other straight'
    return 'probable', f'{count} pins at {at:g} mm: body and height not compared'


def said(p):
    if 'chip' in p:
        return p['chip']
    if 'array' in p:
        return f'array {p["array"]}'
    return f'{p["fam"]}-{p.get("n", "?")}' if 'fam' in p else 'unknown'


def fits(package, footprint):
    """(yes | probable | unsure | no, why): the distributor's `package` on the footprint of that name."""
    a, b = parse(package), parse(footprint, footprint=True)
    name = footprint.split(':')[-1]
    if not a or not b:
        return 'unsure', f'cannot compare package "{package}" with footprint {name}'
    if 'array' in a or 'array' in b:
        return ('unsure', f'an array ({package}): compare with the data sheet') if ('array' in a) == ('array' in b) else ('no', f'part is {package}, footprint {name}')
    if 'chip' in b and a.get('n') == 2 and a.get('fam') in ('DFN', 'SOD882'):    # leadless, often on a chip's footprint
        size = CHIP_MM.get(b['chip'])
        if a.get('body') and size:
            if max(abs(x - y) for x, y in zip(a['body'], size)) <= 0.15:
                return 'probable', f'{package} is the size of {b["chip"]}: compare the pads with the data sheet'
            return 'no', f'part is {package}, footprint {name}'
        return 'unsure', f'{package}, size not stated, on {name}'
    if 'chip' in a or 'chip' in b:
        if 'chip' in a and 'chip' in b:
            if a['chip'] != b['chip']:
                return 'no', f'part is {a["chip"]}, footprint {b["chip"]}'
            return ('yes', '') if b['sure'] else ('probable', f'footprint {name}: inch or metric not said')
        return 'no', f'part is {said(a)}, footprint {said(b)}'
    if 'body' in (a['fam'], b['fam']):
        if a['fam'] != b['fam']:
            return 'unsure', f'cannot compare package "{package}" with footprint {name}'
        if max(abs(x - y) for x, y in zip(a['body'], b['body'])) > 0.25:
            return 'unsure', f'body {a["body"][1]}x{a["body"][0]} mm, footprint {name}'
        if a['n'] and b['n'] and a['n'] != b['n']:
            return 'no', f'part has {a["n"]} pads, footprint {name} {b["n"]}'
        return 'probable', 'same body size: compare the pads with the data sheet'
    fams = {a['fam'], b['fam']}
    alike = fams <= {'MSOP', 'VSSOP'} or fams <= {'QFN', 'DFN', 'PQFN'} or fams <= {'BGA', 'WLCSP'}
    if len(fams) > 1 and not alike:
        return 'no', f'part is {package}, footprint {name}'
    fam, why = a['fam'], []
    na, nb = a.get('n'), b.get('n')
    if na and nb and na != nb:
        ep = a['ep'] or b['ep'] or fam in ('TO252', 'TO263', 'SOT223', 'SOT89')  # a pad or tab counted by one side
        if abs(na - nb) != 1 or not ep:
            return 'no', f'part is {package} ({na} leads), footprint {name} ({nb})'
        why.append(f'{na} leads against {nb}: a tab or pad counted?')
    elif not (na and nb) and fam not in ('SOT223',):
        why.append('leads not said')
    for key, what in (('width', 'body width'), ('pitch', 'pitch')):
        if a.get(key) and b.get(key) and abs(a[key] - b[key]) > (0.35 if key == 'width' else 0.02):
            return 'no', f'{what} {a[key]} mm, footprint {b[key]} mm'
    if fam != 'SO' and a.get('body') and b.get('body') and max(abs(x - y) for x, y in zip(a['body'], b['body'])) > (0.45 if fam in ('QFP', 'SOT23') else 0.25):
        return 'no', f'body {a["body"][0]}x{a["body"][1]} mm, footprint {b["body"][0]}x{b["body"][1]} mm'
    if why:
        return 'unsure', f'{package} on {name}: ' + ', '.join(why)
    if a['ep'] and not b['ep'] and fam not in ('QFN', 'DFN'):
        return 'unsure', f'part has an exposed pad ({package}), footprint {name} none'
    if fam == 'SO' and not (a.get('width') and b.get('width')):
        return 'probable', 'width of the SO body not stated'
    if fam in ('BGA', 'WLCSP') and na and na == nb and not a.get('body'):
        of = [f'{b["body"][0]:g}x{b["body"][1]:g} mm'] * ('body' in b) + [f'pitch {b["pitch"]:g}'] * ('pitch' in b)
        return 'probable', f'{na} balls; the part\'s text says no size: check the footprint\'s {", ".join(of) or "size and pitch"} against the data sheet'
    if fam in ('QFN', 'DFN', 'PQFN', 'BGA', 'LGA', 'WLCSP'):
        if not (a.get('body') and b.get('body')):
            return 'unsure', f'body size not stated ({package} on {name})'
        return 'probable', 'pads, pitch and exposed pad: see the data sheet'
    if fam == 'QFP' and not (a.get('body') and b.get('body')):
        return 'probable', 'body size not stated'
    if fam in ('TSSOP', 'SSOP', 'MSOP', 'VSSOP', 'QSOP', 'TSOP') and not (a.get('body') and b.get('body') or a.get('pitch') and b.get('pitch')):
        return ('yes', '') if fam == 'QSOP' else ('probable', f'{fam} body width and pitch not stated')
    if alike:
        return 'probable', f'{a["fam"]} against {b["fam"]}'
    if b['ep'] and not a['ep']:
        return 'probable', 'exposed pad in the footprint, none said of the part'
    if a.get('variant') != b.get('variant') and {a.get('variant'), b.get('variant')} != {None, 'T'}:
        return 'probable', f'{package} on {name}: another form of the outline (flat or wide leads)'
    if fam == 'SOT23' and (na or 0) >= 8:
        return 'probable', 'SOT-23-8 and larger come with several body widths'
    return 'yes', ''
