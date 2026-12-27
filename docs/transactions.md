# Transactions instead of open commits

Design. Steps 1 and 2 are built in branch `transact`; `editor_commands.proto` there has the messages as they became. Based on `next` b97515f374 and on `files` (auto-reload, autosave), which goes into `lovely-kicad` first.

Today a client's commit stays open over many requests, and a person's edits, undo, saving and reloads get in between.
Instead:

1. **Edits are one request**, applied in one turn of KiCad's event loop. The skill uses nothing else.
2. **No lock**: nothing is open between two requests. What the person did there is told to the client.
3. **Long work happens on a copy** without a window; its result comes back by 1.

"The person wins" then has nothing left to decide, and its code goes. (Put off, 25 December: nobody notices it, and it is only safe
together with the change to what an open commit shows; see 3 under the order of building.)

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
  the last ids and answers `ALREADY_APPLIED`, also after an undo. This also ends "not known whether the edit was made".
  A reload forgets the ids: the edit may be gone with it.
- **Nothing to change.** Updates to what the items are already make no undo step: it would cost the person their redo list.
- **Sheets.** A new sheet is there for the edits after it, by its path; a deleted one isn't any more.
- **Tuning patterns** are laid by the router, which takes the copper from the board's lists. While it works, these are as
  they will be after the push: several patterns in one request come out as if they were sent one after another. One limit: a
  pattern that an edit has changed can't be deleted by a later edit of the same request. Two more, not to be built:
  - A track that the client itself has put on a foreign net can keep a piece of it, 15 µm long, if the same request deletes a member of
    a pattern and changes the pattern.
  - Deleting a track that an earlier change of a pattern in the same request has replaced is accepted, though it is gone already.
- **Busy** (drag, routing, modal dialog): refused as now, the client waits and sends it again.
- **Zones** are refilled after the push and join its undo step, as now. A long fill shows its progress window, which
  handles events, so the fill is outside the "one turn". The edit itself is already complete then. If the person cancels
  the fill, the answer says `zones_stale`, and KiCad still knows which zones to fill the next time. The mark is kept in the zone
  (`ZONE::NeedRefill()`) and so in the images on the undo list: undoing the fill that made up for it brings it back. Undoing the
  edit whose fill was cancelled doesn't take it away: the next refilling fills these zones once more for nothing.
- **An error in the middle of the push** can't be taken back. The document counts as modified, and the answer says that a part
  of the changes may be in it.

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

**As an additional, stricter condition it is there, for boards**: `unchanged_since`. Comparing items can't tell that something
*new* is in the way, and a batch of routed tracks depends on everything near its paths. So:

- The client asks for `GetDocumentModifiedStateResponse.revision`, then reads the board, lays its tracks, and sends the
  revision along. Another one by now: refused as `DOCUMENT_CHANGED`, and the client reads and lays again.
- `BOARD` counts: items added, removed or changed (also by undo), nets, classes and rules set, and every `OnModify()`. Not
  through a listener: those aren't told when only the clearance of a class changes. The board's id is part of the revision,
  so one that was opened again is another.
- It errs on the safe side: a zone refill, a rule check or an edit at the other end of the board count, too. That is right for a
  batch that can be laid again, wrong for an agent's edit: `as_read` stays the test there.
- An area and layers "in which nothing may be new" would give fewer false alarms, but needs a second notion of what is in the way
  (nets, rules and zones have no place). Later, if the false alarms hurt.
- Missed: rules that another program writes to the `.kicad_dru` file, until KiCad reads it.

**Not caught** without that, as today: something new the person put in the way. Rule checks afterwards find it.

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

## 2. No lock

A lock with a banner and "Take over" was planned for the time a client's commit is open. It is dropped: the skill uses nothing
but single requests, each of which is one moment, so there is nothing to lock. What a person does *between* two of them is
told to the client instead.

Clients that keep a commit open (stock `kipy` plugins) get KiCad's plain behaviour.

### What happened meanwhile

`GetChangesSince`: the client gives the mark `now` of its last call, and gets what everyone did since, itself included, in order:
which undo step was made, undone, redone or added to (its id and name), by whom, and what became of which items, in words.

- **It only informs.** What refuses an edit stays the comparison of contents, so a gap here costs a message, not someone's work.
- **From the undo list**, through which everything goes that a person can take back: `DOCUMENT_CHANGES`, one for each editor window,
  is told by the frame's own functions for the undo and redo lists. No hooks in tools. What is only marked as a change, such as the
  board setup, is one entry without items.
- It keeps texts and ids, no pointers: the last 200 changes, 100 items of each, parts and sheets first.
- **`complete` is false** if the document was read from its files again, its undo list was cleared, or more has happened than is kept.
  What a reload has changed isn't worked out: the client reads again what it relies on.
- It answers during dialogs, moves and fills, too. Without a window it is refused: there is no undo list, and no person.

The skill asks when a command first touches a document, and prints what others did, once: "the person undid your 'Move C9'",
"the person did 'Rotate': changed Footprint R8". What came to nothing, made and undone again, is left out.

Each agent has a name (`kc --as`), which goes to KiCad with its requests, and a mark of its own: it hears what the person and the other
agents did since it looked itself. Those without a name go by their session. Without a window none of this is told.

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
  back. `ApplyEdits` refuses unknown nets, unless a field says that new ones are meant. Unknown is also a net that no item
  is on: undoing an edit takes back its items, but leaves the net they made.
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
- the board's half of the rule, which won't be merged.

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
2. **What others changed meanwhile**, told to the client. Tests, in both editors: made, undone and redone by the person and by the
   client; moves going on, dialogs, zone fills, settings; a commit that is dropped; a reload.
3. **Remove** the old rule. A step of its own, so that it can be reviewed as pure deletion.
   - `PutOnScreens()` only between the edits of `ApplyEdits`, not in open commits, goes with it. Not before: a new group that is not
     on the sheet is still reached through its members, and the old rule frees it while another client's request deletes one of them.
   - Not long after either: without the old rule, a person can delete what an open commit has put on the sheet, and dropping the
     commit would free it under the undo list.
4. **The copy**, in the skill. Tests: the person moves, deletes and renames a net meanwhile.

## Risks

- *A refused item passes as success* and half an edit is pushed. Hence one function per editor, tested for each status.
- *Something differs without an edit*, and a client is refused for ever. Known cases are above; the test loads each demo twice
  and compares.
- *Several edits to one item in one commit*, such as delete after change: undo must bring back the original.
- *Agents hold results longer* before sending them, so refusals become more visible. They must name items and be easy to redo.

## What I would not do

- Variables or placeholders between edits, or a dry run: the copy is the dry run.
- A lock, or a banner.
- Merging in the live window.
- Settings in transactions, as long as KiCad has no undo for them.
- Revisions as the only test for "changed".
