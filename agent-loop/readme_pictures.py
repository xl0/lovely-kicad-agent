#!/usr/bin/env python3
"""A bed in dark colours, for the pictures of the README.  `readme_pictures.py up PROJECT NAME`, then bed.py for the rest."""
import json
import sys

import bed

COLORS = dict(
    background='rgb(30, 33, 39)', grid='rgb(52, 57, 66)', grid_axes='rgb(70, 76, 88)', worksheet='rgb(92, 99, 112)',
    page_limits='rgb(70, 76, 88)', wire='rgb(152, 195, 121)', bus='rgb(97, 175, 239)', junction='rgb(152, 195, 121)',
    bus_junction='rgb(97, 175, 239)', component_body='rgb(41, 45, 54)', component_outline='rgb(224, 128, 118)',
    pin='rgb(224, 128, 118)', pin_name='rgb(120, 190, 200)', pin_number='rgb(190, 110, 105)', reference='rgb(171, 178, 191)',
    value='rgb(171, 178, 191)', fields='rgb(198, 120, 221)', label_local='rgb(220, 223, 228)', label_global='rgb(229, 192, 123)',
    label_hier='rgb(229, 192, 123)', no_connect='rgb(97, 175, 239)', note='rgb(130, 150, 220)', note_background='rgba(0, 0, 0, 0.000)',
    private_note='rgb(130, 150, 220)', sheet='rgb(198, 120, 221)', sheet_background='rgba(41, 45, 54, 0.500)',
    sheet_fields='rgb(198, 120, 221)', sheet_filename='rgb(150, 140, 110)', sheet_label='rgb(120, 190, 200)',
    sheet_name='rgb(120, 190, 200)', cursor='rgb(220, 223, 228)', shadow='rgba(97, 175, 239, 0.550)',
    brightened='rgb(255, 120, 230)', anchor='rgb(97, 175, 239)', netclass_flag='rgb(150, 140, 110)', rule_area='rgb(224, 108, 117)')


class DarkBed(bed.Bed):
    def env(self):
        return dict(super().env(), GTK_THEME='Adwaita:dark')


def settings(directory, version, *others, plain=bed.settings):
    plain(directory, version, *others)
    bed.os.makedirs(f'{directory}/{version}/colors')
    with open(f'{directory}/{version}/colors/dark.json', 'w') as f:
        json.dump({'meta': {'name': 'Dark', 'version': 5}, 'schematic': COLORS}, f)
    with open(f'{directory}/{version}/eeschema.json', 'w') as f:
        json.dump({'appearance': {'color_theme': 'dark'},
                   'aui': dict.fromkeys(('show_schematic_hierarchy', 'show_properties', 'show_net_nav_panel'), False),
                   'selection_filter': {'show': False}}, f)
    with open(f'{directory}/{version}/pcbnew.json', 'w') as f:
        json.dump({'aui': dict.fromkeys(('show_layer_manager', 'show_properties'), False)}, f)


if __name__ == '__main__':
    if len(sys.argv) != 4 or sys.argv[1] != 'up':
        sys.exit(__doc__)
    bed.settings = settings
    bed.OPENBOX = bed.OPENBOX.replace('</openbox_config>', '<applications><application class="*"><decor>no</decor>'
                                      '</application></applications></openbox_config>')
    print(DarkBed.up(sys.argv[2], sys.argv[3], size='1800x1100').project)
