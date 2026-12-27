"""`kc update`: placed symbols and footprints brought up to the version in their libraries, by KiCad's own exchange, each document one
undo step."""
import collections
import fnmatch
import os
import re
import shlex

from kipy.proto.board import board_commands_pb2 as board_commands
from kipy.proto.common.commands import library_commands_pb2 as library
from kipy.proto.common.types.enums_pb2 import PathType
from kipy.proto.common.types.library_types_pb2 import LibraryType
from kipy.proto.schematic import schematic_editing_pb2 as schematic_commands

from . import facts
from .schematic import natural
from .session import Problem

FEW = 8  # pins, differences, ... told of a part
LOCKED = 'locked. Name those that are to be updated all the same'


def update(session, patterns, every=False, symbols=True, footprints=True, dry=False, fields=(), texts=False, attributes=False, overrides=False,
           keep_models=False, anyway=False):
    """Updates the parts that fit `patterns`, or `every` one that differs from its library; `dry`, or if none are named, only tells what that
    would do. A locked part goes along only by its own name, not for a `*`. `fields` get the library's text also where it was changed here. Returns the lines to print, and whether all went through."""
    if not hasattr(schematic_commands, 'UpdateSymbolsFromLibrary'):
        raise Problem('this KiCad can\'t do that yet: it needs a newer build of the branch `lovely-kicad`. The person can: Tools > Update Symbols '
                      'from Library in the Schematic Editor, Tools > Update Footprints from Library in the PCB Editor')
    lines, good = [], True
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
        named = {p.item.id.value: p.item.id for p in fitting if p.ref not in locked}
        if locked:
            good = dry and good
            lines.append(f'{document.name}: {facts.names(sorted(locked, key=natural))} {"would not be" if dry else "not"} updated: {LOCKED}')
        if patterns and not named:
            continue
        request, answer_type = (symbol_request, schematic_commands.UpdateSymbolsFromLibraryResponse) if kind == 'symbol' else \
            (footprint_request, board_commands.UpdateFootprintsFromLibraryResponse)

        def ask(ids, dry_run, keep=keep_models):
            r = request(ids, fields, texts, attributes, overrides, keep)
            r.header.document.CopyFrom(document.api._doc)
            r.dry_run = dry_run
            if kind == 'symbol':
                r.allow_net_changes = anyway
            return r

        def trial(ids):
            return document.session.client._client.send(ask(ids, True), answer_type)

        found = trial(named.values())
        results = list(found.symbols if kind == 'symbol' else found.footprints)
        news = [r for r in results if r.status == library.LUS_UPDATED]
        if anyway:
            parting = set()
        else:
            parting = changing_nets(found, news, trial) if kind == 'symbol' else {r.reference for r in news if r.loose_ends or r.shorts}
        held = [r for r in news if r.reference in parting]  # all units of a part
        news = [r for r in news if r.reference not in parting]
        others = [r for r in results if r.status not in (library.LUS_UPDATED, library.LUS_UNCHANGED)]
        good &= not others and (dry or not held)

        ids = [r.symbol if kind == 'symbol' else r.footprint for r in news]
        # Footprints whose library names a 3D model that is not there: with the old one there, they keep it
        kept, warnings = [], []
        if kind == 'footprint' and not keep_models:
            updated = {i.value for i in ids}
            kept, warnings = missing_models(session, document, [p for p in parts[kind] if p.item.id.value in updated], dry)

        if news and not dry:
            def told(response, kind=kind):
                done = answer_type.FromString(response.value)
                if done := [r for r in (done.symbols if kind == 'symbol' else done.footprints) if r.status == library.LUS_UPDATED]:
                    edit.changes.append(f'CHANGED, this was no dry run: {count(done, kind)} as in the library now (`kc undo` takes it back)')
                    edit.changes += described(kind, done)
            # in the past tense, and said again below: whoever took this for a list of what would change is to see that it has
            with document.edit(f'Updated {" ".join(refs(news)) if len(refs(news)) < 4 else count(news, kind)} from library') as edit:
                edit.changes += warnings
                for keep, group in (keep_models, [i for i in ids if i.value not in kept]), (True, [i for i in ids if i.value in kept]):
                    if group:
                        edit.then(ask(group, False, keep), told=told)
        elif news:
            lines.append(f'{document.name}: {count(news, kind)} would be updated')
            lines += ['  ' + l for l in described(kind, news)] + warnings
        elif not others and not held:
            lines.append(f'{document.name}: ' + ('they are' if patterns else 'all symbols are' if kind == 'symbol' else 'all footprints are') + ' as in their libraries')
        if held:
            lines.append(f'{document.name}: {"would NOT be" if dry else "NOT"} updated without --anyway, as ' +
                         (f'nets change ({net_words(found)}): mend those after it' if kind == 'symbol' else 'tracks come off their pads, or pads come to touch copper of other nets: '
                                                                                            'route those again after it'))
            lines += ['  ' + l for l in described(kind, held)]
        reasons = collections.defaultdict(list)
        for r in others:
            reasons[LOCKED if r.status == library.LUS_LOCKED else r.message].append(r)
        fits = {r.reference for r in others if r.status == library.LUS_DOES_NOT_FIT and not r.message.startswith('another')}
        for why, rs in reasons.items():
            if left := refs(r for r in rs if not (why.startswith('another') and r.reference in fits)):
                lines.append(f'{document.name}: {facts.names(left)} {"would not be" if dry else "not"} updated: {why}')
        if maps := [r for r in results if kind == 'symbol' and r.kept and r.status in (library.LUS_UPDATED, library.LUS_UNCHANGED)]:
            lines.append(f'{document.name}: {facts.names(refs(maps))} keep their pin maps, which say what pad a pin goes to; the library has others '
                         'now. --overrides takes them')
        still = [r for r in results if kind == 'footprint' and r.still_differs]
        if still:
            lines.append(f'{document.name}: `kc drc` will go on to find these different from the library, for what they have of their own: '
                         f'{facts.names(r.reference for r in still)}. --overrides, --attributes take the library\'s')
            lines += [f'  {r.reference}: {"; ".join(l.rstrip(".") for l in r.kept)}' for r in still if r.status == library.LUS_UNCHANGED]
        if news and kind == 'symbol' and any(f.field == 'Footprint' for r in news for f in r.fields):
            lines.append('the footprint of some is another now: `kc sync` ' + ('would then put' if dry else 'puts') + ' that on the board')
        if news and kind == 'footprint' and any(p.kind in (library.PCHK_ADDED, library.PCHK_REMOVED) or 'number' in p.description for r in news for p in r.pads):
            lines.append('pads were added, removed or have other numbers: `kc sync` gives each the net of its pin')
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


def symbol_request(ids, fields, texts, attributes, overrides, keep_models):
    r = schematic_commands.UpdateSymbolsFromLibrary(symbols=ids)
    o = r.options
    o.reset_fields.extend(fields)
    o.reset_field_visibilities = o.reset_field_styles = o.reset_field_positions = o.reset_pin_text_visibility = texts
    o.reset_attributes, o.reset_pin_maps = attributes, overrides
    return r


def footprint_request(ids, fields, texts, attributes, overrides, keep_models):
    r = board_commands.UpdateFootprintsFromLibrary(footprints=ids)
    o = r.options
    o.reset_text_layers = o.reset_text_styles = o.reset_text_positions = texts
    o.reset_fabrication_attributes, o.reset_clearance_overrides, o.keep_3d_models = attributes, overrides, keep_models
    return r


def changing_nets(found, news, trial):
    """The references of those symbols among `news` whose update changes nets, by the pins that `found` tells of, or by trying."""
    parting, left = set(), news
    if found.net_changes:
        parting = {r.reference for r in news if nets_change(found, r)}
        left = [r for r in news if r.reference not in parting]
        if left and trial([r.symbol for r in left]).net_changes:  # a power symbol that isn't one any more, pins joined inside ...
            libs = collections.defaultdict(list)
            for r in left:
                libs[r.lib_id.library_nickname, r.lib_id.entry_name].append(r)
            for group in libs.values():
                if trial([r.symbol for r in group]).net_changes:
                    parting |= {r.reference for r in group}
            left = [r for r in left if r.reference not in parting]
            if left and trial([r.symbol for r in left]).net_changes:
                parting |= {r.reference for r in left}
    return parting


def nets_change(found, result):
    """Whether an update of this symbol has a part in the nets that change: a pin of it that moves, comes or goes and has a net before or after"""
    return bool(found.net_changes) and any(p.kind == library.PCHK_MOVED for p in result.pins) or \
        any(p.old_net or p.new_net for p in result.pins if p.kind in (library.PCHK_ADDED, library.PCHK_REMOVED))


def net_words(found):
    told = [f'{c.description}: {c.old_net or "nothing"} -> {c.new_net if c.new_net and not c.new_net.startswith("unconnected-") else "nothing"}' for c in found.net_changes]
    return '; '.join(told[:FEW]) + (f'; and {len(told) - FEW} more' if len(told) > FEW else '') or 'pins that come or go are on nets'


def described(kind, results):
    """Lines about what changes; parts of one library item with the same changes in one."""
    words = {}  # (library item, reference): its changes; the units of a symbol together
    for r in results:
        words.setdefault((f'{r.lib_id.library_nickname}:{r.lib_id.entry_name}', r.reference), {}).update(dict.fromkeys(changes(kind, r)))
    same = collections.defaultdict(list)
    for (lib, reference), what in words.items():
        same[lib, tuple(what)].extend(reference.split())
    lines = []
    for (lib, what), names in same.items():
        lines.append(f'{lib}  {facts.names(sorted(names, key=natural), 30)}')
        lines += ['  ' + w for w in what or ['only what is drawn, or something KiCad does not name']]
    return lines


def changes(kind, r):
    """What changes in one symbol or footprint, in words"""
    if kind == 'symbol':
        words = [f'{f.field} {f.old_text!r} -> {f.new_text!r}' for f in r.fields]
        words += [f'keeps its {f.field} {f.old_text!r}, the library has {f.new_text!r} now (`--fields {shlex.quote(f.field)}` takes it)' for f in r.kept_fields]
        pins = [f'pin {p.number} {PIN[p.kind]}{p.description}{net_of(p)}' for p in r.pins]
        # KiCad's words about what is told already
        others = [d for d in r.differences if not re.match(r"(Field '|Pin |Extra (pin|field)|Missing (pin|field))", d)]
        ends = kept = []
    else:
        words = ['the part itself moves, so that its pads stay ' + ('as near as they can' if r.pads else 'where they are')] * r.shifted
        pins = [f'pad {p.number} {PIN[p.kind]}{p.description}{net_of(p)}' for p in r.pads]
        others = [d for d in r.differences if not (r.pads and re.match(r'Pad \S* ?position differs|Pad count', d))]
        ends = [f'! track or via comes off pad {e.pad_number} ({e.net}) at {e.position.x_nm / 1e6:g},{e.position.y_nm / 1e6:g}' for e in r.loose_ends]
        ends += [f'! pad {e.pad_number} ({e.net or "no net"}) comes to touch {e.description} at {e.position.x_nm / 1e6:g},{e.position.y_nm / 1e6:g}' for e in r.shorts]
        kept = r.kept
    return words + few(pins, 'pins or pads') + few([d.rstrip('.') for d in others], 'differences') + few(ends, 'ends') + \
        ['keeps: ' + '; '.join(k.rstrip('.') for k in kept[:3]) + (' ...' if len(kept) > 3 else '')] * bool(kept)


def few(words, what):
    return words[:FEW] + [f'and {len(words) - FEW} more {what}'] * (len(words) > FEW)


PIN = {library.PCHK_ADDED: 'is new, ', library.PCHK_REMOVED: 'is gone, ', library.PCHK_MOVED: 'moves ', library.PCHK_CHANGED: ''} \
    if hasattr(library, 'PCHK_ADDED') else {}


def net_of(pin):
    if pin.kind == library.PCHK_REMOVED:
        return f' (was on {pin.old_net})' if pin.old_net else ''
    if pin.kind == library.PCHK_ADDED:
        return f' (on {pin.new_net})' if pin.new_net else ''
    return f' ({pin.old_net or "no net"} -> {pin.new_net or "no net"})' if pin.old_net != pin.new_net else ''
