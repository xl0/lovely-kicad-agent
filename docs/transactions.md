# Transactions instead of open commits

Design, nothing built. Based on `next` b97515f374 and on `files` (auto-reload, autosave), which goes into `next` first.

Today a client's commit stays open over many requests, and a person's edits, undo, saving and reloads get in between.
Instead:

1. **Edits are one request**, applied in one turn of KiCad's event loop. The skill uses nothing else.
2. **A lock** with a banner, for clients that still leave a commit open (stock `kipy` plugins).
3. **Long work happens on a copy** without a window; its result comes back by 1.

"The person wins" then has nothing left to decide, and its code goes. Build in this order: the lock must be there before
that code goes.

## 1. One request

```proto
message ApplyEdits {
  ItemHeader header = 1;                    // the document
  string id = 2;                            // chosen by the client, also the id of the undo step
  string message = 3;                       // name of the undo step
  repeated ItemsAsRead as_read = 4;         // sheet and items, as the client got them
  repeated google.protobuf.Any edits = 5;   // CreateItems, UpdateItems, MoveItems, ConnectPins ...
}

message ApplyEditsResponse {
  ApplyEditsStatus status = 1;              // OK, ALREADY_APPLIED, ITEMS_CHANGED, EDIT_FAILED
  repeated google.protobuf.Any responses = 2;  // one per edit, up to the one that failed
  repeated KIID changed_items = 3;          // with ITEMS_CHANGED
  uint32 failed_edit = 4;                   // with EDIT_FAILED
}
```

**The existing handlers run unchanged.** Each already adds to the client's commit if one is open. `ApplyEdits` opens one,
calls the handler of each edit, then pushes or drops it. No second set of handlers.

- **Allowed inside** is a flag at registration, as `AllowedDuringTask` is. Yes: create, update, delete, move, connect,
  autoplace, flip, place from library, paste, route, shorten, drag. No: begin/end of a commit, save, revert, `RunAction`,
  netlist import and update from schematic (they push commits of their own), and settings, title block, page and stackup
  (no undo step).
- **All or nothing.** Handlers report a refused item *inside* an OK response, so each editor needs one function that tells
  whether a response is a full success. If not, everything is dropped.
- **Naming what an earlier edit made.** Items keep the ids the client gives them; only pins of new symbols get new ones.
  So `ConnectPins` learns to take "pin 3 of symbol X" beside a pin's id. Nothing more general is needed.
- **Repeated requests.** nng sends an unanswered request again after 60 s, and KiCad would run it twice. KiCad remembers
  the last ids and answers `ALREADY_APPLIED`. This also ends "not known whether the edit was made".
- **Busy** (drag, routing, modal dialog, another client's lock): refused as now, the client waits and sends it again.
- **Zones** are refilled after the push and join its undo step, as now. A long fill shows its progress window, which
  handles events, so the fill is outside the "one turn". The edit itself is already complete then.

### Has it changed since I read it?

The client sends the items back as it read them, including those it only relied on (a part whose pin position it used).
KiCad reads the same items with its own `GetItemsById` and compares. Different or missing: refused as a whole, with the ids.
The skill reads again, and tells the agent if its plan no longer fits.

Left out of the comparison, because they differ without an edit:

- a board item's `parent`: the board's id, new at each load;
- zone fills;
- ids and order inside a symbol's library definition. KiCad makes new ones at each load: two loads of the `video` demo
  differed in all 395 symbols, and in none once these were left out. The same held for `complex_hierarchy` (119 symbols).

**Why not a revision per document, raised by each change?** Considered, since "unsaved changes" is no measure once autosave
empties that list. It fails as the test for refusing:

- *There is no one place.* Commits and undo/redo tell `BOARD_LISTENER`/`SCHEMATIC_LISTENER`. But page settings, variants,
  origins and some dialogs record undo steps without a commit, and dozens of files call `OnModify()` directly. A missed
  change means overwriting someone's work without a word. Comparing contents can't miss one.
- *Reload.* All objects are new, and nothing says what differs. Either all items count as changed, so every file written by
  another program refuses the next transaction, or contents are compared after all. Ids do survive: they are in the file.
- *False alarms.* A change that was undone, or a cancelled drag, counts as a change. Compared, it is equal.

It would cost next to nothing, and could later answer "what changed since N, and by whom" as a hint for what to read again.
Nothing here needs it.

**Not caught**, as today: something new the person put in the way. Rule checks afterwards find it.

### How long the window stands still

`video` demo (board: 189 footprints, 7932 tracks; schematic: 395 symbols on 8 sheets). Wall times on a busy machine, with
today's separate requests; one request saves the round trips.

| Board edit | ms | | Schematic edit | ms |
|---|---|---|---|---|
| 1 footprint | 340 | | 1 value | 50 |
| 20 footprints | 470 | | 50 values | 80 |
| all 189 footprints | 920 | | R, C and a wire | 250 |
| 200 tracks changed | 270 | | 20 × R, C and a wire | 550 |
| 7932 tracks changed | 1010 | | a part dragged with its wires | 430 |
| 3000 tracks added | 910 | | | |
| 20 footprints, zones refilled | 3030 | | | |

The comparison costs about one read: 12 ms for 20 footprints, 145 ms for 7932 tracks. An 11.5 MB request went through.

So under half a second for ordinary edits, and about one for thousands of items. I'd accept 1 s, and set no limit in KiCad:
the skill splits larger edits where the parts make sense alone. Only zone filling takes longer.

## 2. The lock

`BeginCommit` takes it, the end of the commit releases it. There is no separate request.

- **Banner**: "*name* is editing" with **Take over**; Esc does the same. The name is a new optional field, else the client's
  name. It needs an infobar of its own, because messages replace each other in the shared one.
- **Take over** drops the commit. The client is told at its next request, as it is now for a dropped commit.
- **One holder.** Everyone else's edits, `ApplyEdits` included, are answered busy.
- **It ends** with the commit, when the connection closes, after 60 s of silence, or when the document is closed or loaded
  again (which is a take over first).

**The gate** is in `TOOL_MANAGER::dispatchInternal()`, where a tool is started. While locked, a tool starts only if it just
looks, or if the client's own request starts it; one already running goes on (a client's interactive move). Whether a tool
just looks is one virtual function in `TOOL_BASE`, overridden by the few that do: view, zoom, selection, navigation,
inspection, `/ide`. A tool nobody thought of is held back, which is the safe side. Pan and zoom by mouse don't pass here.

This gate covers what must be decided *before* a tool starts, when it hasn't yet filtered the selection or copied anything.
At lock start the point editors are cancelled, as they are armed already; afterwards the selection is announced again.

What doesn't pass it:

| Way in | Answer |
|---|---|
| Menus, toolbars | greyed by the list of editing actions that `files` made for read-only documents (`LimitActions`) |
| Side panels, open modeless dialogs | disabled during the lock, by one function per frame |
| Mail from other windows (update board, assign footprints, import) | held back in `KiwayMailIn` |
| Autosave, reload | `LIVE_FILES` already waits while a commit is open; KiCad's own backup must too (now forced after 60 s) |
| Save by the person | waits, like undo and redo |
| Whatever still gets through | `COMMIT::makeEntry()`: someone else's commit under a lock is a take over first, and is logged so that tests find the leak |

The last row also holds before anything frees items outside a commit (Board Setup removing layers, reloading a footprint).
Read-only's own last resort, taking an edit back by loading the files again, isn't usable: it would lose the client's work.

**Editors.** Schematic, board, symbol and footprint editor all pass the same gate. The library editors have no
`LimitActions` list yet, only conditions per action.

**`/ide`**: selecting goes on, so the selection is still reported. Requests that need a selection set and restore it within
one turn.

**Zones after a drop** are filled when the editor is idle, without an undo step; otherwise the redo list is emptied.

**Stock `kipy` plugins.** Single requests and "begin, change, push" work as before. Affected are those that:

- compute for more than 60 s inside a commit without a request: dropped;
- wait inside a commit for the person to edit something: they can't. Selecting still works;
- begin while another client holds the lock: a new error, busy.

## 3. Work on a copy, boards only

This needs no new KiCad code.

1. `SaveCopyOfDocument` writes the live board with its unsaved edits, project settings and rules (0.35 s).
   `kicad-cli api-server` opens it without a window (1 s). Checked: all 8970 items have the same ids and content in both.
2. The client works there, for as long as it takes. The person goes on.
3. To bring it back, take a **fresh copy** of the live board and apply the difference *there*, by `ApplyEdits`. Refill the
   zones, check rules and connections.
4. Results that no longer fit are named and redone: their items or end pads were changed, or they now collide.
5. One `ApplyEdits` to the window, with the items as read from the fresh copy. If refused, back to 3.

All merging happens in a copy, never in the window. The person's changes stay, because only the client's own difference is
applied. New tracks keep the ids they had in the copy.

- **Nets**: a track with an unknown net name *creates* that net. If the person renamed one meanwhile, the old one would come
  back. `ApplyEdits` must refuse unknown nets, unless a field says that new ones are meant.
- **Zones**: compared without fills, and filled again in the window.
- **Schematics** are left out: they have no long work, and `SaveCopyOfDocument` writes only the root sheet's file.
- Project library tables aren't copied, so nothing is placed from a library in the copy.

## What goes

In KiCad:

- `ReadyForUndo()`, `ReadyToEdit()`, `EndCommitsWith()`, `HandOver()`, `commitTouches()`, `SetOnNewEntry()`, and the 10 s rule
  of undo (`m_commitUsed`);
- their hooks: two in `SaveCopyInUndoList()`, two in undo and redo, one in the move tool;
- `RequestSelectionToEdit()` and its 25 or so calls in six tool files, back to `RequestSelection()`;
- saving while a commit is open: `noteSavedEdit()`, `onEditSavedEarly()`, `GetTimesUnmodified()` and what they feed;
- one commit per client becomes one commit;
- the board's half of the rule, which won't be merged. Its 200 ms redraw timer is worth taking if a client's open commit
  should be visible behind the lock.

In the skill: rounds, beginning again after a dropped commit, reading items again before a push, looking up new pins.

In the tests: most of `qa/schedit/test_person.py`, and the open commit part of `test_undo.py`.

**What stays**

- `BeginCommit`/`EndCommit`, dropping the commit of a failed request or a closed connection, telling the client why;
- in `SCH_COMMIT`: staged items on the sheet, `ApplyStaged()`, `Absorb()`, `RestoreItem()`. The handlers build on them;
- undo and redo of a client's step by id, and `GetUnsavedChanges` as information for people;
- the busy check. A tool or dialog at work holds raw pointers, and no transaction may run then.

## Steps and tests

1. **`ApplyEdits`**, then the skill's `edit()` on it. Tests, in both editors:
   - each kind of edit; a failure at each position leaves the document as it was, byte for byte;
   - refusals for an item changed, deleted, or changed and undone (not refused); after a reload; with autosave on;
   - the same id twice; busy during a drag; one undo step.
   - The random test on nested groups, with transactions in place of open commits, checking the document after each step.
     Group membership is stored in member and group, and a missing undo entry crashes only much later.
2. **The lock.** Tests:
   - every action of all four editors is run under a lock, and the document must not change;
   - Take over at any moment, also by Cut and with a filtered selection; silence; a killed client; closing and reloading;
   - some stock `kipy` examples.
3. **Remove** the old rule. A step of its own, so that it can be reviewed as pure deletion.
4. **The copy**, in the skill. Tests: the person moves, deletes and renames a net meanwhile.

## Risks

- *A refused item passes as success* and half an edit is pushed. Hence one function per editor, tested for each status.
- *Something differs without an edit*, and a client is refused for ever. Known cases are above; the test loads each demo twice
  and compares.
- *Several edits to one item in one commit*, such as delete after change: undo must bring back the original.
- *A way around the gate.* The check in `makeEntry()` turns it into a take over: the client loses, the document doesn't.
- *Agents hold results longer* before sending them, so refusals become more visible. They must name items and be easy to redo.

## What I would not do

- Variables or placeholders between edits, or a dry run: the copy is the dry run.
- Hooks for the lock in single tools.
- Merging in the live window.
- Settings in transactions, as long as KiCad has no undo for them.
- Revisions as the test for "changed".
