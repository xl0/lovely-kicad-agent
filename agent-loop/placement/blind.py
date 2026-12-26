"""Pictures for somebody who is not to know which placement is which: blind.py PLAN_DIR OUT [PERSON.json]. Writes OUT/A.png and OUT/B.png, one with the parts
where they were, one where the plan has them: bodies, pads and straight lines, no tracks, as those would tell. OUT/key says which is which; chance
decides. PERSON.json, {reference: [x, y, angle]}: where they were, if the plan began with parts beside the board. With the skill's Python."""
import glob
import json
import os
import random
import shutil
import sys
import tempfile

sys.path[:0] = [f'{os.path.dirname(os.path.abspath(__file__))}/../../skills/kicad/scripts', f'{os.environ["KICAD_AGENT_PREFIX"]}/python']
from kicad_agent.boardio import ratsnest, refill  # noqa: E402
from kicad_agent.look import cut, widened  # noqa: E402
from kicad_agent.place import marked, on_board, put  # noqa: E402
from kicad_agent.placeio import Part, outline_area, planes_of  # noqa: E402
from kicad_agent.route import drawn, opened  # noqa: E402

plan, out = sys.argv[1:3]
other = json.load(open(sys.argv[3])) if len(sys.argv) > 3 else None
with open(f'{plan}/plan.json') as f:
    moved = {p['id']: p for p in json.load(f)['parts']}
project = glob.glob(f'{plan}/*.kicad_pro')[0][:-10]
letters, d = ['A', 'B'], tempfile.mkdtemp()
random.shuffle(letters)
with opened(project, d) as s:
    api, sides = s.pcb.api, {}
    poured = set(planes_of(api, outline_area(api, api.get_footprints())))
    api.remove_items([*api.get_tracks(), *api.get_vias()])
    for name in ('was', 'to'):
        parts = [Part(f) for f in api.get_footprints()]
        put(api, {i: other[p.ref] if other and name == 'was' else moved[p.id][name] for i, p in enumerate(parts) if p.id in moved}, parts)
        refill(api)
        parts = [Part(f) for f in api.get_footprints()]
        nets = {n for p in parts for n in p.nets if n} - poured
        drawn(s, [], ratsnest(api), nets, f'{d}/{name}', marked(parts, set(moved)))
        sides[name] = [b for p in parts if p.id in moved and (b := on_board(p, s.pcb.outline()))]
os.makedirs(out, exist_ok=True)
for letter, name in zip(letters, ('was', 'to')):
    cut(f'{d}/{name}.pdf', widened(sides['was'] + sides['to'], 4), 1500, f'{out}/{letter}.png')
with open(f'{out}/key', 'w') as f:
    f.write(f'{letters[0]} was there, {letters[1]} is the plan\n')
shutil.rmtree(d)
