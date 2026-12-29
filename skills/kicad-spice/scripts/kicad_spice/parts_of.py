# Run by `ks cut` as `kc py parts_of.py`: the design's parts as JSON, from the schematic if there is one, else from the board. Reads only.
import json

try:
    source, parts = 'schematic', list(sch.parts())
except Exception:
    source, parts = 'board', []
if not parts:
    source, parts = 'board', list(pcb.parts())
out = {}
for p in parts:
    at = getattr(p.item, 'attributes', None)
    if p.ref.startswith('#') or getattr(at, 'do_not_populate', False):
        continue
    pins = p.pins if hasattr(p, 'pins') else p.pads
    of = out.setdefault(p.ref, dict(value=p.value, pins={}))
    for q in pins:
        of['pins'][str(q.number)] = [getattr(q, 'name', '') or '', q.net or '']
print('\n' + json.dumps(dict(source=source, parts=out)))
