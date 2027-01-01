"""When the zones of the open board are filled, and how we know that they are: a fill takes seconds on a large board, and to look for one that is
needed takes a second KiCad.

Proven are fills if one request of ours filled all zones, or a fill of a copy changed nothing (`Board.outdated`), and all that a fill goes by (`basis`)
is what it was then. KiCad's own marks prove nothing: they miss a fill that was cancelled, and a zone that a part only comes near to.

Owed are they after an edit: a script's edits are filled once, before the first request whose answer hangs on fills or copper that could take its net
from one (`lands_on`), else when the command ends. Without a window a file says so before the first such edit is sent, so
that the next command makes up for one that was killed, and all zones are filled. With a window KiCad marks the zones that each edit touches
(`ApplyEdits.mark_zones`), as a part of its undo step: so it knows itself what is owed, also after an undo of some of the steps. The fill of those becomes a
part of the last step. As the window stands still during a fill, one that takes long is made in a copy, in a KiCad of its own, and only its result is put in,
for the zones that were not marked again meanwhile.

KiCad makes the teardrops round an edit anew with the edit, but only a fill of all zones settles which pads need none, as a zone joins them to their track. So
in the copy of a board that has some all zones are filled, and its teardrops come back, too. A window alone would leave others than a check of a copy finds."""
import atexit
import collections
import contextlib
import hashlib
import json
import os
import sys
import time

from google.protobuf.empty_pb2 import Empty
from kipy.board_types import BoardLayer
from kipy.errors import ApiError, ConnectionError
from kipy.proto.board import board_commands_pb2, board_types_pb2 as bt
from kipy.proto.common.commands import editor_commands_pb2 as ec
from kipy.proto.common.types.base_types_pb2 import DocumentType
from kipy.proto.common.types.enums_pb2 import KiCadObjectType

from . import session as sessions

LONG = 1800  # seconds that a fill may take
SHORT = 0.3  # and that the person's window may stand still for one
# Requests about a board that go the same way whatever its fills are. All others wait for them. GetItems and the like: see `hangs`
APART = {'ApplyEdits', 'RefillZones', 'Ping', 'GetVersion', 'GetOpenDocuments', 'GetDocumentModifiedState', 'GetUnsavedChanges', 'GetChangesSince', 'GetNets', 'GetNetClassForNets',
         'GetBoardEnabledLayers', 'GetBoardLayerByName', 'GetBoardLayerName', 'GetBoardDesignRules', 'GetCustomDesignRules', 'GetRoutingRules', 'GetTextAsShapes', 'GetTextExtents',
         'GetBoundingBox', 'GetPadShapeAsPolygon', 'GetBoardStackup', 'GetTextVariables', 'GetVariants', 'GetCurrentVariant', 'GetItemsById', 'GetEditorView', 'QuitServer',
         'SetClientActivity', 'UndoCommit', 'RedoCommit', 'AddToSelection', 'RemoveFromSelection', 'ClearSelection', 'FocusOnItems', 'SetActiveLayer', 'SetVisibleLayers'}
COPPER = [getattr(KiCadObjectType, f'KOT_PCB_{x}') for x in ('PAD', 'TRACE', 'ARC', 'VIA', 'ZONE', 'SHAPE', 'TEXT', 'TEXTBOX')]
READING = 'Get', 'Ping', 'Check', 'Expand'  # how the names of requests begin that change nothing
DRAWN = {f'type.googleapis.com/{m.DESCRIPTOR.full_name}': m for m in (bt.BoardText, bt.BoardTextBox, bt.BoardGraphicShape)}
WIRES = {f'type.googleapis.com/{m.DESCRIPTOR.full_name}': m for m in (bt.Track, bt.Arc, bt.Via)}
MATTERS = {x for x in BoardLayer.values() if BoardLayer.Name(x).endswith('_Cu')} | {BoardLayer.BL_Edge_Cuts, BoardLayer.BL_Margin}


class Fills:
    def __init__(self, board):
        self.board, self.session, self.client = board, board.session, board.session.client._client
        self.proof, self.debt = board.run_file('filled'), board.run_file('unfilled')
        self.outlines_only = False  # who reads zones now doesn't look at their fills
        self.ours = False  # with a window: whether this command did what fills may be owed for
        self.settling = False
        self.seconds = board.run_file('fill-seconds')  # what the last one took in a copy, without opening it
        self.marks = not self.session.headless and 'mark_zones' in ec.ApplyEdits.DESCRIPTOR.fields_by_name  # else an older KiCad, which fills after each edit
        if self.session.headless or self.marks:
            self.ask, self.client.send = self.client.send, self._send if self.session.headless else self._beside
            atexit.register(self._at_the_end)

    def basis(self):
        """All that a fill goes by: the board, the rules in KiCad (these two are its revision) and on disk, the texts that may stand in copper.
        The items are looked at besides: what the person is moving counts in no revision until they put it down."""
        project, digest = self.session.project, hashlib.sha1()
        with self.outlines():
            for kind in COPPER:  # one by one, for the person's window to go on in between. What changes meanwhile makes it a basis of nothing
                items = ec.GetItems(types=[kind])
                items.header.document.CopyFrom(self.board.api.document)
                for item in self.client.send(items, ec.GetItemsResponse).items:
                    digest.update(item.value)
        revision = self.board._ask(ec.GetDocumentModifiedState(), ec.GetDocumentModifiedStateResponse).revision
        return [revision, digest.hexdigest(), *(sessions.rules_digest(project + x) for x in sessions.RULE_FILES), self.board.variant(),
                self.board.api.get_project().get_text_variables().proto.SerializeToString(deterministic=True).hex()]

    def proven(self):
        if self.owed() or not os.path.exists(self.proof):
            return False
        with open(self.proof) as f:
            return json.load(f) == self.basis()

    def note(self, basis):
        """The zones are filled as this basis asks. None: nobody knows what they were filled by"""
        if basis:
            sessions.note(self.proof, basis)

    def after(self, do, step=None):
        """(what `do` returned, the basis right after it), None for the basis if somebody else has changed the board in the meantime.
        step: the id of the undo step that it makes, if it does"""
        if self.session.headless:
            with self.session.alone():
                return do(), self.basis()
        mark = self.board.api.get_changes_since('').now
        done, basis = do(), self.basis()
        since = self.board.api.get_changes_since(mark)
        return done, basis if since.complete and all(c.step.value == step for c in since.changes) else None

    def owed(self):
        if self.session.headless:
            return os.path.exists(self.debt)
        return self.marks and bool(self.state().stale_zones)

    def state(self):
        return self.ask(ec.GetDocumentModifiedState(document=self.board.api.document), ec.GetDocumentModifiedStateResponse)

    def _left(self):
        """Whether they are owed by a command that is no more"""
        with open(self.debt) as f:
            return not sessions.alive(json.load(f))

    def settle(self):
        """Fills all zones if that is owed"""
        if not self.owed():
            return
        if not self.session.headless:
            self.settling = True
            try:
                return self._settle_beside()
            finally:
                self.settling = False
        if self._left():
            print('(the zones were not filled after the last edits, as that command was ended before it: done now)', file=sys.stderr)
        self.note(self.after(lambda: self.board.api.refill_zones(poll_interval_seconds=0.01, max_poll_seconds=LONG))[1])

    def _settle_beside(self):
        """The same with a window"""
        for _ in range(2):  # twice, if something came in between
            state, all_of = self.state(), {}
            if not state.stale_zones or self._short():
                break

            def save(path):
                now = self.board.api.get_changes_since('').now
                self.board.api.save_as(path)
                with open(path) as f:
                    if '(teardrop\n' in f.read() and 'teardrops' in board_commands_pb2.RefillZones.DESCRIPTOR.fields_by_name:
                        all_of['unchanged_since'] = now
            with self.board.aside(save) as copy:
                was = [z._proto for z in copy.get_zones()] if all_of else []
                t = time.time()
                copy.refill_zones([] if all_of else state.stale_zones, poll_interval_seconds=0.01, max_poll_seconds=LONG)
                sessions.note(self.seconds, LONG if all_of else time.time() - t)
                if all_of:
                    zones = [z._proto for z in copy.get_zones()]
                    filled = [z for z in zones if z.id in state.stale_zones and z.type == bt.ZT_COPPER]
                    all_of['teardrops'], all_of['teardrops_gone'] = self._other_teardrops(was, zones)
                else:
                    filled = [z._proto for z in copy.get_items_by_id(state.stale_zones)]
            self.ask(board_commands_pb2.RefillZones(board=self.board.api.document, marked_only=True, filled=filled, marks=state.zone_marks, **all_of), Empty)
        if self.owed():
            self.ask(board_commands_pb2.RefillZones(board=self.board.api.document, marked_only=True), Empty)
            if self.owed():
                print('(the zones are not filled after the last edits: the person has cancelled that. `kc refill` does it)', file=sys.stderr)

    @staticmethod
    def _other_teardrops(was, now):
        """Of two lists of zones: the teardrops that are only in the second or have another fill there, those that are only in the first"""
        by, new = collections.defaultdict(list), []
        key = lambda z: (tuple(z.layers), z.copper_settings.net.name, z.outline.SerializeToString())
        for z in was:
            if z.type == bt.ZT_TEARDROP:
                by[key(z)].append(z)
        for z in now:
            if z.type == bt.ZT_TEARDROP:
                alike = by[key(z)]
                k = next((k for k, w in enumerate(alike) if w.filled_polygons == z.filled_polygons), None)
                if k is None:
                    new.append(z)
                if alike:
                    alike.pop(k or 0)
        return new, [z for alike in by.values() for z in alike]

    def _short(self):
        if not os.path.exists(self.seconds):
            return False
        with open(self.seconds) as f:
            return json.load(f) < SHORT

    @contextlib.contextmanager
    def outlines(self):
        """In here zones are read for their outlines: their fills may be out of date"""
        before, self.outlines_only = self.outlines_only, True
        try:
            yield
        finally:
            self.outlines_only = before

    # What goes to a KiCad without a window comes by here

    def _send(self, command, answer):
        name = type(command).__name__
        if name.startswith(READING):
            if self.owed() and self.hangs(command, name):
                self.settle()
            found = self.ask(command, answer)
            if name == 'GetItemsById' and not self.outlines_only and self.owed() and any(i.Is(bt.Zone.DESCRIPTOR) for i in found.items):
                self.settle()
                found = self.ask(command, answer)
            return found
        with self.session.alone():
            if name == 'ApplyEdits' and command.refill_zones and self.changes_copper(command):
                if self.owed() and self.lands_on(command):
                    self.settle()
                command.refill_zones, owed = False, self.owed()
                sessions.note(self.debt, os.getpid())
                found = self.ask(command, answer)
                if not owed and not found.changed:
                    os.remove(self.debt)
                return found
            if self.owed() and self.hangs(command, name):
                self.settle()
            found = self.ask(command, answer)
            if name == 'RefillZones' and not command.zones:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.debt)
            return found

    def _beside(self, command, answer):
        """And to one with a window"""
        if self.settling:
            return self.ask(command, answer)
        name = type(command).__name__
        if name == 'ApplyEdits' and command.refill_zones:
            if self.owed() and self.lands_on(command):
                self.settle()
            command.refill_zones, command.mark_zones = False, True
            found = self.ask(command, answer)
            self.ours |= found.zones_stale
            found.zones_stale = False  # not for good
            return found
        self.ours |= name in ('UndoCommit', 'RedoCommit')
        if self.hangs(command, name) and self.owed():
            self.settle()
        found = self.ask(command, answer)
        if name == 'GetItemsById' and not self.outlines_only and any(i.Is(bt.Zone.DESCRIPTOR) for i in found.items) and self.owed():
            self.settle()
            found = self.ask(command, answer)
        return found

    def hangs(self, command, name):
        """Whether what a request does or says may hang on fills"""
        asked = getattr(command, 'header', command)
        if getattr(getattr(asked, 'document', None), 'type', None) == DocumentType.DOCTYPE_SCHEMATIC or name in APART or command.DESCRIPTOR.full_name.startswith('kiapi.schematic'):
            return False
        if name in ('GetItems', 'GetItemsByNet', 'GetItemsByNetClass') and (self.outlines_only or command.types and KiCadObjectType.KOT_PCB_ZONE not in command.types):
            return False
        return True

    def lands_on(self, command):
        """Whether new tracks or vias lie where a zone of another net may be filled: KiCad gives one that hangs on nothing the net of the copper it
        lies on, and that is to be there still"""
        new = [WIRES[i.type_url].FromString(i.value) for edit in command.edits for kind in (ec.CreateItems, ec.UpdateItems) if edit.Is(kind.DESCRIPTOR)
               for i in kind.FromString(edit.value).items if i.type_url in WIRES]
        with self.outlines():
            zones = [z._proto for z in self.board.api.get_zones() if z._proto.type == bt.ZT_COPPER] if new else []  # teardrops are made with the tracks
        for z in zones:
            nodes = [n for q in z.outline.polygons for n in q.outline.nodes]
            points = [p for n in nodes for p in ([n.point] if n.HasField('point') else [n.arc.start, n.arc.mid, n.arc.end])]
            xs, ys = [p.x_nm for p in points], [p.y_nm for p in points]
            wide = 2_000_000 if all(n.HasField('point') for n in nodes) else max(max(xs) - min(xs), max(ys) - min(ys))  # a track has a width, an arc bulges
            for i in new:
                ends = [i.position] if isinstance(i, bt.Via) else [i.start, i.end]
                if i.net.name != z.copper_settings.net.name and (isinstance(i, bt.Via) or i.layer in z.layers) and max(p.x_nm for p in ends) > min(xs) - wide \
                        and min(p.x_nm for p in ends) < max(xs) + wide and max(p.y_nm for p in ends) > min(ys) - wide and min(p.y_nm for p in ends) < max(ys) + wide:
                    return True
        return False

    @staticmethod
    def changes_copper(command):
        """False if it only makes, changes or removes drawings and texts of the board itself that lie on no copper and are no edge"""
        items, removed = [i for r in command.as_read for i in r.items], set()
        for edit in command.edits:
            kind = next((k for k in (ec.CreateItems, ec.UpdateItems, ec.DeleteItems) if edit.Is(k.DESCRIPTOR)), None)
            if not kind:
                return True
            if kind is ec.DeleteItems:
                removed |= {i.value for i in kind.FromString(edit.value).item_ids}
            else:
                items += kind.FromString(edit.value).items
        if any(i.type_url not in DRAWN for i in items):
            return True
        items = [DRAWN[i.type_url].FromString(i.value) for i in items]
        return any(i.layer in MATTERS for i in items) or not removed <= {i.id.value for i in items}

    def _at_the_end(self):
        """Of the command: fills what it owes, or one that is no more"""
        if self.session.socket in sessions.STOPPED or not (self.session.headless or self.ours) or not sessions.is_there(self.session.client) or not self.owed():
            return
        if not self.session.headless:
            try:
                self.settle()
            except (ApiError, ConnectionError, sessions.Busy, KeyboardInterrupt) as e:  # the person is at something, or has closed the board
                print(f'(the zones are not filled after the last edits: {str(e) or "stopped"}. The next command that asks for them does it)', file=sys.stderr)
            return
        with open(self.debt) as f:
            ours = json.load(f) == os.getpid()
        if ours or self._left():
            self.settle()
