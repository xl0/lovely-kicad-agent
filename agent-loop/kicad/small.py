"""Small projects written as text, for checks that need a schematic or board just so: symbols and footprints with their library, sheets, wires."""
import os
import uuid

LOOK = '(effects (font (size 1.27 1.27)))'
HIDDEN = '(effects (font (size 1.27 1.27)) (hide yes))'
LAYERS = ('(0 "F.Cu" signal) (2 "B.Cu" signal) (1 "F.Mask" user) (3 "B.Mask" user) (13 "F.Paste" user) (15 "B.Paste" user) (5 "F.SilkS" user) '
          '(7 "B.SilkS" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user) (35 "F.Fab" user) (33 "B.Fab" user)')


def uid(name):
    """The same for the same name, so that a file is the same each time"""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, name))


ROOT = uid('root')


def pin(number, name, x, y, turn=0, type='passive', extra=''):
    return f'(pin {type} line (at {x} {y} {turn}) (length 2.54) {"" if extra != "hide" else "hide"} (name "{name}" {LOOK}) (number "{number}" {LOOK}) {extra if extra != "hide" else ""})'


def prop(name, value, x=0, y=0, private=False, look=HIDDEN):
    return f'(property {"private" * private} "{name}" "{value}" (at {x} {y} 0) {look})'


def symbol(name, units, ref='U', footprint='', datasheet='', extra='', props='', tail=''):
    """A library symbol: `units` {number: its pins}, `extra` behind its name, `tail` at its end. Named `my:X` it is the copy of a schematic"""
    short = name.split(':')[-1]
    body = ''.join(f'(symbol "{short}_{n}_1" (rectangle (start -2.54 7.62) (end 2.54 -7.62) (stroke (width 0) (type default)) (fill (type none))) {" ".join(pins)})\n'
                   for n, pins in units.items())
    return (f'(symbol "{name}" {extra} (exclude_from_sim no) (in_bom yes) (on_board yes)\n{prop("Reference", ref, 0, 10, look=LOOK)} {prop("Value", short, 0, -10, look=LOOK)}\n'
            f'{prop("Footprint", footprint)} {prop("Datasheet", datasheet)} {prop("Description", "")} {props}\n{body} {tail}(embedded_fonts no))\n')


def placed(name, lib, x, y, uses, value=None, footprint='', datasheet='', props='', pins=(1, 2), extra='', variants=''):
    """A symbol on a sheet; `uses` [(path of the sheet, reference, unit)]"""
    inside = ''.join(f'(path "{path}" (reference "{ref}") (unit {unit}) {variants})' for path, ref, unit in uses)
    return (f'(symbol (lib_id "{lib}") (at {x} {y} 0) (unit {uses[0][2]}) (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) {extra} (uuid "{uid(name)}")\n'
            f'{prop("Reference", uses[0][1], x, y - 10, look=LOOK)} {prop("Value", value or lib.split(":")[1], x, y + 10, look=LOOK)} {prop("Footprint", footprint, x, y)} '
            f'{prop("Datasheet", datasheet, x, y)} {prop("Description", "", x, y)} {props}\n' + ''.join(f'(pin "{n}" (uuid "{uid(f"{name} pin {n}")}"))' for n in pins) +
            f'\n(instances (project "small" {inside})))\n')


def wire(x, y, to_x, to_y):
    return f'(wire (pts (xy {x} {y}) (xy {to_x} {to_y})) (stroke (width 0) (type default)) (uuid "{uid(f"wire {x} {y} {to_x} {to_y}")}"))\n'


def label(text, x, y):
    return f'(label "{text}" (at {x} {y} 0) {LOOK} (uuid "{uid(f"label {text} {x} {y}")}"))\n'


def sheet(name, file, x, y, page):
    return (f'(sheet (at {x} {y}) (size 20 20) (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) (stroke (width 0.1) (type solid)) (fill (color 0 0 0 0)) (uuid "{uid(name)}")\n'
            f'{prop("Sheetname", name, x, y - 1, look=LOOK)} {prop("Sheetfile", file, x, y + 21, look=LOOK)}\n(instances (project "small" (path "/{ROOT}" (page "{page}")))))\n')


def schematic(copies, items, id=ROOT):
    pages = '(sheet_instances (path "/" (page "1")))' if id == ROOT else ''
    return f'(kicad_sch (version 20250114) (generator "eeschema") (generator_version "9.0") (uuid "{id}") (paper "A3") (lib_symbols {"".join(copies)})\n{"".join(items)}{pages} (embedded_fonts no))\n'


def symbols_file(symbols):
    return '(kicad_symbol_lib (version 20241209) (generator "x") (generator_version "9.0")\n' + ''.join(s.replace('(symbol "my:', '(symbol "') for s in symbols) + ')\n'


def pad(number, x, y, kind='smd', net=None, owner='', size=1):
    layers = '"F.Cu" "F.Mask" "F.Paste"' if kind == 'smd' else '"*.Cu" "*.Mask"'
    return (f'(pad "{number}" {kind} rect (at {x} {y}) (size {size} {size}) {"" if kind == "smd" else "(drill 0.5)"} (layers {layers}) '
            f'{f"""(net {net[0]} "{net[1]}")""" if net else ""} (uuid "{uid(f"{owner} pad {number} {x} {y}")}"))\n')


def footprint(name, pads, type='smd', placed=None, at=(100, 100)):
    """Of the library, or on the board as `placed`, its reference"""
    head = f'(uuid "{uid(placed)}") (at {at[0]} {at[1]})' if placed else '(version 20241229) (generator "pcbnew") (generator_version "9.0")'
    look = '(effects (font (size 1 1) (thickness 0.15)))'
    return (f'(footprint "{name}" (layer "F.Cu") {head}\n(property "Reference" "{placed or "REF**"}" (at 0 -4 0) (layer "F.SilkS") (uuid "{uid(f"{placed} ref")}") {look})\n'
            f'(property "Value" "{name.split(":")[-1]}" (at 0 4 0) (layer "F.Fab") (uuid "{uid(f"{placed} value")}") {look})\n{f"(attr {type})" if type else ""}\n{"".join(pads)} (embedded_fonts no))\n')


def track(x, y, to_x, to_y, net, layer='F.Cu'):
    return f'(segment (start {x} {y}) (end {to_x} {to_y}) (width 0.25) (layer "{layer}") (net {net}) (uuid "{uid(f"track {x} {y} {to_x} {to_y}")}"))\n'


def project(d, library=(), copies=None, items=(), sub=None, footprints=None, board=(), nets=()):
    """Writes small.kicad_pro into `d` with the library `my` of symbols and footprints ({name: text}), and returns its path. `sub` are the items of sub.kicad_sch"""
    os.makedirs(f'{d}/my.pretty')
    texts = {'small.kicad_pro': '{"meta":{"filename":"small.kicad_pro","version":3}}', 'my.kicad_sym': symbols_file(library),
             'small.kicad_sch': schematic(library if copies is None else copies, items)}
    if sub is not None:
        texts['sub.kicad_sch'] = schematic(library if copies is None else copies, sub, uid('sub'))
    for table, file in ('sym', 'my.kicad_sym'), ('fp', 'my.pretty'):
        texts[f'{table}-lib-table'] = f'({table}_lib_table (version 7) (lib (name "my")(type "KiCad")(uri "${{KIPRJMOD}}/{file}")(options "")(descr "")))\n'
    for name, text in (footprints or {}).items():
        texts[f'my.pretty/{name}.kicad_mod'] = text
    texts['small.kicad_pcb'] = ('(kicad_pcb (version 20241229) (generator "pcbnew") (generator_version "9.0") (general (thickness 1.6)) (paper "A4") '
                                f'(layers {LAYERS}) (setup (pad_to_mask_clearance 0)) (net 0 "") ' + ' '.join(f'(net {i} "{n}")' for i, n in enumerate(nets, 1)) + '\n' + ''.join(board) + ')\n')
    for file, text in texts.items():
        with open(f'{d}/{file}', 'w') as f:
            f.write(text)
    return f'{d}/small.kicad_pro'
