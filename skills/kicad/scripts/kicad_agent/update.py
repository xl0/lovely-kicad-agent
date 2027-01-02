"""`kc update`: placed symbols and footprints brought up to the version in their libraries, by KiCad's own exchange, each document one
undo step."""
import collections
import fnmatch
import os

from kipy.proto.board import board_commands_pb2 as board_commands
from kipy.proto.common.commands import library_commands_pb2 as library
from kipy.proto.common.types.enums_pb2 import PathType
from kipy.proto.common.types.library_types_pb2 import LibraryType
from kipy.proto.schematic import schematic_editing_pb2 as schematic_commands

from . import facts
from .schematic import natural
from .session import Problem

FEW = 4  # of KiCad's lines about a part; the file has all
LOCKED = 'locked. Name those that are to be updated all the same'


def update(session, patterns, every=False, symbols=True, footprints=True, dry=False, anyway=False):
    """Updates the parts that fit `patterns`, or `every` one that differs from its library; `dry`, or if none are named, only tells what that
    would do. A locked part goes along only by its own name, not for a `*`. Returns the lines to print, and whether all went through."""
    lines, full, good = [], [], True
    dry = dry or not (patterns or every)
    there = {d.name: d for d in session.documents()}
    todo = [(kind, there[name]) for kind, name, asked in (('symbol', 'schematic', symbols), ('footprint', 'board', footprints)) if asked and name in there]
    if not todo:
        raise Problem('that document is not open')
    parts = {kind: document.parts(power=True) if kind == 'symbol' else document.parts() for kind, document in todo}
    if missing := [w for w in patterns if not any(fnmatch.fnmatch(p.ref, w) for ps in parts.values() for p in ps)]:
        raise Problem(f'no part {facts.names(missing)}: nothing done')
    for kind, document in todo:
        document.writable()
        if not session.headless:  # with a window KiCad loads them after its start, and would stand still until it is done
            session.client.wait_for_libraries(LibraryType.LT_SYMBOL if kind == 'symbol' else LibraryType.LT_FOOTPRINT, timeout_s=300)
        fitting = [p for p in parts[kind] if any(fnmatch.fnmatch(p.ref, w) for w in patterns)]
        locked = {p.ref for p in fitting if p.item.locked} - set(patterns)
        named = [p.item.id for p in fitting if p.ref not in locked]
        if locked:
            good = dry and good
            lines.append(f'{document.name}: {facts.names(sorted(locked, key=natural))} {"would not be" if dry else "not"} updated: {LOCKED}')
        if patterns and not named:
            continue

        def ask(ids, dry_run, keep_models=False):
            r = schematic_commands.UpdateSymbolsFromLibrary(symbols=ids, allow_net_changes=anyway) if kind == 'symbol' else board_commands.UpdateFootprintsFromLibrary(footprints=ids)
            r.header.document.CopyFrom(document.api._doc)
            r.dry_run = dry_run
            if keep_models:
                r.options.keep_3d_models = True
            return r
        found = session.client._client.send(ask(named, True), schematic_commands.UpdateSymbolsFromLibraryResponse if kind == 'symbol' else board_commands.UpdateFootprintsFromLibraryResponse)
        results = list(found.symbols if kind == 'symbol' else found.footprints)
        news = [r for r in results if r.status == library.LUS_UPDATED]
        nets = [f'{c.description}: {c.old_net or "nothing"} -> {c.new_net or "nothing"}' for c in found.net_changes] if kind == 'symbol' else []
        held = [] if anyway else [r for r in news if nets or kind == 'footprint' and (r.loose_ends or r.shorts)]
        news = [r for r in news if r not in held]
        others = [r for r in results if r.status not in (library.LUS_UPDATED, library.LUS_UNCHANGED)]
        good &= not others and (dry or not held)
        ids = [r.symbol if kind == 'symbol' else r.footprint for r in news]
        # Footprints whose library names a 3D model that is not there: with the old one there, they keep it
        updated = {i.value for i in ids}
        kept, warnings = missing_models(session, document, [p for p in parts[kind] if p.item.id.value in updated], dry) if kind == 'footprint' else ((), [])
        if news and not dry:
            # in the past tense: whoever took this for a list of what would change is to see that it has
            with document.edit(f'Updated {" ".join(refs(news)) if len(refs(news)) < 4 else count(news, kind)} from library') as edit:
                edit.changes += [*described(news, full), *warnings]
                for keep in False, True:
                    if group := [i for i in ids if (i.value in kept) == keep]:
                        edit.then(ask(group, False, keep))
        elif news:
            lines += [f'{document.name}: {count(news, kind)} would be updated', *('  ' + l for l in described(news, full)), *warnings]
        elif not others and not held:
            lines.append(f'{document.name}: ' + ('they are' if patterns else f'all {kind}s are') + ' as in their libraries')
        if held:
            lines.append(f'{document.name}: {"would NOT be" if dry else "NOT"} updated without --anyway, as ' +
                         (f'nets change ({facts.names(nets, FEW)}): name the others apart, and mend the nets after it' if nets else
                          'tracks come off their pads, or pads come to touch copper of other nets: route those again after it'))
            lines += ['  ' + l for l in described(held, full)]
        reasons = collections.defaultdict(list)
        for r in others:
            reasons[LOCKED if r.status == library.LUS_LOCKED else r.message].append(r)
        lines += [f'{document.name}: {facts.names(refs(rs))} {"would not be" if dry else "not"} updated: {why}' for why, rs in reasons.items()]
        if news and kind == 'footprint' and any(p.kind in (library.PCHK_ADDED, library.PCHK_REMOVED) or 'number' in p.description for r in news for p in r.pads):
            lines.append('pads were added, removed or have other numbers: `kc sync` gives each the net of its pin')
    if full:
        lines.append(f'all that KiCad says of the differences: {facts.in_file("update", full)}')
    if dry and not (patterns or every) and any(' would ' in l for l in lines):
        lines.append('nothing was changed: name parts, or --all')
    return lines, good


def missing_models(session, document, parts, dry):
    """What an update of these footprints would do to their 3D models where the library names a file that is not there: (ids of those that
    keep the models they have, as those files are there; lines that say it)."""
    stock = session.client.get_paths()[PathType.PATH_STOCK_3DMODELS]
    folder = os.path.dirname(document.session.project)

    def there(model):
        if model.filename.startswith('kicad-embed:'):
            return True
        path = document.api.expand_text_variables(model.filename, expand_env_vars=True)
        stem, ext = os.path.splitext(path)
        # for a .wrl that is not there KiCad shows the STEP file of that name: the stock libraries have no others
        names = [path, *(stem + e for e in ('.step', '.stp', '.stpz') if ext.lower() in ('.wrl', '.wrz'))]
        return any(os.path.exists(os.path.join(base, n)) for base in (folder, stock) for n in names)  # an absolute path stays itself

    found, library_models = {}, {}
    for p in parts:
        if p.lib not in library_models:
            library_models[p.lib] = session.client.get_library_footprint(p.lib, document.api._doc).models
        have = p.item.definition.models
        gone = [m.filename for m in library_models[p.lib] if not there(m) and m.filename not in [h.filename for h in have]]
        if gone:
            found.setdefault((tuple(gone), any(map(there, have))), []).append(p)
    kept, lines = set(), []
    for (gone, old), group in found.items():
        names = facts.names(sorted((p.ref for p in group), key=natural))
        kept |= {p.item.id.value for p in group} if old else set()
        lines.append(f'WARNING: the library\'s 3D model of {names} is not there: {", ".join(gone)}. ' +
                     (f'The old one {"would be" if dry else "is"} kept' if old else
                      f'There {"would be" if dry else "is"} none to see: the old one is not there either, or there was none'))
    return kept, lines


def refs(results):
    return sorted({w for r in results for w in r.reference.split()}, key=natural)


def count(results, kind):
    n = len(refs(results))
    return f'{n} {kind}{"s" * (n != 1)}'


def described(results, full):
    """KiCad's words about what changes, a line for all parts of one library item with the same changes; to `full` go those that are cut short here"""
    same, lines = collections.defaultdict(list), []
    for r in results:
        what, pins = ('pad', r.pads) if hasattr(r, 'pads') else ('pin', r.pins)
        pins = [f'{what} {p.number}{PIN.get(p.kind, "")} {p.description}'.rstrip() for p in pins]
        ends = [f'! track or via comes off pad {e.pad_number} at {e.position.x_nm / 1e6:g},{e.position.y_nm / 1e6:g}' for e in getattr(r, 'loose_ends', ())]
        ends += [f'! pad {e.pad_number} comes to touch {e.description} at {e.position.x_nm / 1e6:g},{e.position.y_nm / 1e6:g}' for e in getattr(r, 'shorts', ())]
        same[f'{r.lib_id.library_nickname}:{r.lib_id.entry_name}', tuple(dict.fromkeys(w.rstrip('.') for w in (*ends, *pins, *r.differences)))].append(r)
    for (lib, words), rs in same.items():
        lines.append(f'{lib}  {facts.names(refs(rs), 30)}: {"; ".join(words[:FEW]) or "KiCad names no difference"}' + f'; and {len(words) - FEW} more' * (len(words) > FEW))
        if len(words) > FEW:
            full += [f'{lib}  {" ".join(refs(rs))}', *('  ' + w for w in words)]
    return lines


PIN = {library.PCHK_ADDED: ' is new:', library.PCHK_REMOVED: ' is gone:', library.PCHK_MOVED: ' moves:'}
