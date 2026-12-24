"""One board and one schematic with everything KiCad's file format has, put together from KiCad's own test files; each of
their items sent back as it was read must leave the file as it is.

    everything.py board|schematic FILE    writes the file, says what is in it
"""
import glob
import os
import re
import sys
from collections import Counter

QA = f'{os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))}/kicad/qa/data'
KINDS = {
    # start, files to take from, what writes them
    'board': (f'{QA}/pcbnew/api_kitchen_sink.kicad_pcb', f'{QA}/pcbnew', '.kicad_pcb',
              ('pcbnew/pcb_io/kicad_sexpr/pcb_io_kicad_sexpr.cpp',)),
    'schematic': (f'{QA}/eeschema/api_kitchen_sink.kicad_sch', f'{QA}/eeschema', '.kicad_sch',
                  ('eeschema/sch_io/kicad_sexpr/sch_io_kicad_sexpr.cpp',
                   'eeschema/sch_io/kicad_sexpr/sch_io_kicad_sexpr_lib_cache.cpp')),
}
ITEMS = set('''footprint segment arc via zone generated group constraint image barcode dimension table drill_chart drill_map
stackup_table point target gr_line gr_rect gr_arc gr_circle gr_poly gr_curve gr_ellipse gr_ellipse_arc gr_text gr_text_box
wire bus polyline circle ellipse ellipse_arc bezier rectangle text text_box junction no_connect bus_entry label global_label
hierarchical_label rule_area netclass_flag directive_label symbol'''.split())
# What none of the test files has
OURS = {'board': '''
(target plus (at 300 10) (size 5) (width 0.15) (layer "Edge.Cuts") (uuid "00000000-0000-4000-8000-000000000001"))
(grid_item xy (at 300 30) (extent 10 20) (spacing 1 2) (angle 30) (priority 3) (tick_interval 5)
  (affects (cursor yes) (routing no) (placement yes)) (locked yes) (uuid "00000000-0000-4000-8000-000000000002"))
(grid_item polar (at 300 60) (extent 10 90) (spacing 1 15) (priority 4) (affects (cursor yes) (routing no) (placement yes))
  (uuid "00000000-0000-4000-8000-000000000003"))
(gr_ellipse (center 300 80) (major_radius 5) (minor_radius 3) (rotation_angle 20) (stroke (width 0.1) (type solid)) (fill no)
  (layer "F.SilkS") (uuid "00000000-0000-4000-8000-000000000004"))
(gr_ellipse_arc (center 300 90) (major_radius 5) (minor_radius 3) (rotation_angle 20) (start_angle 10) (end_angle 100)
  (stroke (width 0.1) (type solid)) (layer "F.SilkS") (uuid "00000000-0000-4000-8000-000000000005"))
(gr_text_box "turned" (pts (xy 300 100) (xy 308.660254 95) (xy 311.160254 99.330127) (xy 302.5 104.330127)) (margins 1 1 1 1)
  (angle 30) (layer "F.SilkS") (uuid "00000000-0000-4000-8000-000000000006") (effects (font (size 1 1) (thickness 0.15)))
  (border yes) (stroke (width 0.1) (type solid)) (knockout no))
(zone (net "") (locked yes) (layers "F.Cu" "B.Cu") (uuid "00000000-0000-4000-8000-000000000007") (name "area") (hatch edge 0.5)
  (connect_pads (clearance 0.3)) (min_thickness 0.21)
  (keepout (tracks allowed) (vias not_allowed) (pads allowed) (copperpour allowed) (footprints allowed))
  (placement (enabled yes) (sheetname "/a/") (link "00000000-0000-4000-8000-000000000008" (placement yes) (routing no)
    (connected_routing yes) (other_items no) (group_items yes) (locked_items no)))
  (fill (thermal_gap 0.31) (thermal_bridge_width 0.41)) (polygon (pts (xy 300 110) (xy 310 110) (xy 310 120) (xy 300 120))))
(zone (net "GND") (locked yes) (layer "F.Cu") (uuid "00000000-0000-4000-8000-000000000009") (hatch edge 0.5) (priority 77)
  (connect_pads (clearance 0.3)) (min_thickness 0.21)
  (fill yes (mode hatch) (thermal_gap 0.31) (thermal_bridge_width 0.41) (island_removal_mode 2) (island_area_min 12)
    (hatch_thickness 1) (hatch_gap 1.5) (hatch_orientation 30) (hatch_smoothing_level 2) (hatch_smoothing_value 0.2)
    (hatch_border_algorithm hatch_thickness) (hatch_min_hole_area 0.4))
  (polygon (pts (xy 300 130) (xy 320 130) (xy 320 140) (xy 300 140)))
  (filled_polygon (layer "F.Cu") (island yes) (pts (xy 301 131) (xy 305 131) (xy 305 139) (xy 301 139)))
  (filled_polygon (layer "F.Cu") (pts (xy 306 131) (xy 310 131) (xy 310 139) (xy 306 139))))
(footprint "ours:everything" (locked yes) (placed yes) (layer "B.Cu") (uuid "00000000-0000-4000-8000-000000000010") (at 300 150 33)
  (property "Reference" "X1" (at 0 0 0) (layer "B.SilkS") (uuid "00000000-0000-4000-8000-000000000011")
    (effects (font (size 1 1) (thickness 0.15)) (justify mirror)))
  (property "Value" "x" (at 1 1 33) (layer "B.Fab") (uuid "00000000-0000-4000-8000-000000000012")
    (effects (font (size 1 1) (thickness 0.15)) (justify mirror)))
  (component_classes (class "one") (class "two"))
  (attr smd) (stackup (layer "F.Cu") (layer "In1.Cu") (layer "In2.Cu") (layer "B.Cu")) (private_layers "Cmts.User")
  (fp_line (start 0 0) (end 5 0) (stroke (width 0.1) (type solid)) (layer "B.Fab") (uuid "00000000-0000-4000-8000-000000000013"))
  (fp_line (start 5 0) (end 5 5) (stroke (width 0.1) (type solid)) (layer "B.Fab") (uuid "00000000-0000-4000-8000-000000000014"))
  (fp_text_box "box" (start 0 0) (end 4 3) (margins 1 1 1 1) (angle 90) (layer "B.Fab")
    (uuid "00000000-0000-4000-8000-000000000015") (effects (font (size 0.5 0.5) (thickness 0.1)) (justify mirror)) (border yes)
    (stroke (width 0.1) (type solid)) (knockout no))
  (pad "1" thru_hole circle (at 1 -2 33) (size 2 2) (rect_delta 0.5 0) (drill 1) (sim_electrical_type source)
    (layers "*.Cu" "*.Mask") (remove_unused_layers no) (net "GND") (uuid "00000000-0000-4000-8000-000000000016")
    (padstack (mode front_inner_back)
      (layer "Inner" (shape rect) (size 2 3) (thermal_bridge_angle 45) (thermal_gap 0.3) (thermal_bridge_width 0.4)
        (clearance 0.5) (zone_connect 1))
      (layer "B.Cu" (shape circle) (size 1.5 1.5) (zone_connect 2))))
  (zone (net "") (locked yes) (layers "*.Cu") (uuid "00000000-0000-4000-8000-000000000017") (name "inside") (hatch edge 0.5)
    (connect_pads (clearance 0.3)) (min_thickness 0.21)
    (keepout (tracks not_allowed) (vias not_allowed) (pads allowed) (copperpour allowed) (footprints allowed))
    (placement (enabled no) (sheetname ""))
    (fill (thermal_gap 0.31) (thermal_bridge_width 0.41)) (polygon (pts (xy 300 150) (xy 303 150) (xy 303 153))))
  (dimension (type aligned) (layer "Dwgs.User") (uuid "00000000-0000-4000-8000-000000000021") (pts (xy 300 150) (xy 310 150))
    (height -5) (format (prefix "") (suffix "") (units 3) (units_format 1) (precision 2))
    (style (thickness 0.1) (arrow_length 1.27) (text_position_mode 2) (arrow_direction outward) (extension_height 0.5)
      (extension_offset 0.5) (keep_text_aligned yes))
    (gr_text "10.00 mm" (at 303 140 0) (layer "Dwgs.User") (uuid "00000000-0000-4000-8000-000000000021")
      (effects (font (size 1 1) (thickness 0.15)))))
  (group "outer" (uuid "00000000-0000-4000-8000-000000000018") (locked yes)
    (members "00000000-0000-4000-8000-000000000014" "00000000-0000-4000-8000-000000000019"))
  (group "inner" (uuid "00000000-0000-4000-8000-000000000019")
    (members "00000000-0000-4000-8000-000000000013" "00000000-0000-4000-8000-000000000016"))
  (constraint (type perpendicular) (uuid "00000000-0000-4000-8000-000000000020")
    (members (member "00000000-0000-4000-8000-000000000013" whole) (member "00000000-0000-4000-8000-000000000014" whole)))
  (embedded_fonts yes))
''', 'schematic': '''
(hierarchical_label "TWICE" (shape input) (at 299.72 299.72 0) (effects (font (size 1.27 1.27)) (justify left))
  (uuid "00000000-0000-4000-8000-000000000001"))
(hierarchical_label "TWICE" (shape output) (at 299.72 309.88 0) (effects (font (size 1.27 1.27)) (justify left))
  (uuid "00000000-0000-4000-8000-000000000002"))
'''}
ALTERNATES = 'issue22286/bugtest.kicad_sch'  # its symbols use alternate pins of another type than the pins
SUBSHEET = 'erc_test_dynamic_power_symbol_subsheet.kicad_sch'  # of the start schematic
MAX = 60000  # characters of an item, and what of the test files is too old or too large to bother
OLDEST = 20250000


def items(text):
    """The items of a file in KiCad's own layout: whole lines from `\\t(name` to `\\t)`"""
    return re.findall(r'^\t\((?:[^\n]*\)\n|[^\n]*\n(?:\t\t[^\n]*\n|[^\t\n][^\n]*\n)*\t\)\n)', text, re.M)


def name_of(item):
    return re.match(r'\t+\((\w+)', item)[1]


def tokens(item):
    """{path of names from the item down}, with yes, no and other bare words after them"""
    at, found = [], set()
    for depth, name, word in re.findall(r'^(\t+)\((\w+)(?: ([a-z_]+)\b)?', item, re.M):
        at[len(depth) - 1:] = [name]
        found.add('/'.join(at) + (f' {word}' if word else ''))
    return found


def uuids(item):
    return set(re.findall(r'\(uuid "([^"]+)"', item))


def make(kind):
    """(the file's text, what of the writer's tokens it lacks)"""
    start, directory, extension, writers = KINDS[kind]
    with open(start, encoding='utf8') as f:
        text = f.read()
    have, ids, more, symbols = set(), uuids(text), [], []
    for item in items(text):
        have |= tokens(item)
    root = re.search(r'^\t\(uuid "([^"]+)"', text, re.M)[1] if kind == 'schematic' else ''
    library = set(re.findall(r'^\t\t\(symbol "([^"]+)"', text, re.M))
    layers = set(re.findall(r'^\t\t\(\d+ "([^"]+)"', text, re.M))
    nets = 0

    for path in sorted(glob.glob(f'{directory}/**/*{extension}', recursive=True)):
        if os.path.getsize(path) > 3e6:
            continue
        with open(path, encoding='utf8', errors='replace') as f:
            other = f.read()
        version = re.search(r'\(version (\d+)\)', other)
        if not version or int(version[1]) < OLDEST:
            continue
        found = items(other)
        by_id = {i: item for item in found for i in uuids(item)}
        parts = {}
        if kind == 'schematic' and (lib := next((i for i in found if name_of(i) == 'lib_symbols'), None)):
            parts = {re.match(r'\t\t\(symbol "([^"]+)"', s)[1]: s
                     for s in re.findall(r'^\t\t\(symbol "[^\n]*\n(?:\t\t\t[^\n]*\n|[^\t\n][^\n]*\n)*\t\t\)\n', lib, re.M)}
        for item in found:
            new = tokens(item) - have or path.endswith(ALTERNATES) and '(alternate "' in item
            # KiCad makes teardrops anew when it likes
            if name_of(item) not in ITEMS or not new or len(item) > MAX or '(teardrop\n' in item:
                continue
            taken = [item]
            if name_of(item) in ('group', 'generated', 'constraint'):
                members = re.findall(r'"([0-9a-f-]{36})"', item)
                taken += [by_id[m] for m in members if m in by_id and by_id[m] != item]
                if len(taken) < 2 or any(name_of(t) in ('group', 'generated') for t in taken[1:]):
                    continue
            if kind == 'schematic' and name_of(item) == 'symbol':
                lib_name = (re.search(r'^\t\t\(lib_name "([^"]+)"', item, re.M) or re.search(r'^\t\t\(lib_id "([^"]+)"', item, re.M))[1]
                if lib_name not in parts or lib_name in library:
                    continue
                library.add(lib_name)
                symbols.append(parts[lib_name])
                item = taken[0] = re.sub(r'\(path "/[^"]*"', f'(path "/{root}"', item)
            if name_of(item) == 'label':  # a centred one, which KiCad no longer makes and turns into this
                taken = [item.replace('(justify bottom)', '(justify left bottom)')]
            taken = list(dict.fromkeys(taken))
            all_ids = [i for t in taken for i in re.findall(r'\(uuid "([^"]+)"', t)]
            if len(set(all_ids)) < len(all_ids) or ids & set(all_ids):
                continue
            if kind == 'board' and set(re.findall(r'"([\w.]+\.(?:Cu|User)|User\.\d+)"', ''.join(taken))) - layers - {'*.Cu', 'F&B.Cu'}:
                continue
            ids |= set(all_ids)
            for t in taken:
                have |= tokens(t)
            more += taken

    text = text[:text.rindex('\n)') + 1] + ''.join(more) + OURS[kind] + ')\n'
    if symbols:
        text = text.replace('\t(lib_symbols\n', '\t(lib_symbols\n' + ''.join(symbols), 1)
    written = set()
    for writer in writers:
        with open(f'{QA}/../../{writer}', encoding='utf8') as f:
            written |= set(re.findall(r'\((\w+)', ' '.join(re.findall(r'"((?:[^"\\]|\\.)*)"', f.read()))))
    names = set(re.findall(r'\((\w+)', text))
    return text, sorted(w for w in written - names if re.fullmatch(r'[a-z][a-z_]+', w))


def main():
    text, lacks = make(sys.argv[1])
    with open(sys.argv[2], 'w', encoding='utf8') as f:
        f.write(text)
    print(dict(Counter(name_of(i) for i in items(text))))
    print('not in it:', ' '.join(lacks))


if __name__ == '__main__':
    main()
