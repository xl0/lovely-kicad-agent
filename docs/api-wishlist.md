# What the skill wants from KiCad's API

Ordered by how much it would help. Seen with `dist/next` of 24 December. What the skill does meanwhile is in brackets.

## 1. Boards: moving and routing

- **Route a connection** with KiCad's own router: from pad to pad or point, on given layers, shoving or not; returns what it
  laid or why not (coming on `route`). [Straight lines where the agent says, then DRC.]
- **Move a part with its tracks**, as the editor's Drag does and `MoveItems` does for schematics (coming on `route`).
  [The skill tells which track ends came off, and removes them on request.]
- **What is unrouted**: the ratsnest per net, as pairs of items. [Worked out from `GetConnectedItems` per net.]

## 2. Pictures

`RenderArea` draws what the person's window could show. It lacks:
- **Without a window** too, and of **a sheet that is not the open one**. An agent alone with a project has no other eyes.
- **Which layers** to draw, whatever the person has visible, and the board **from the back**.
  [For all of these `kc look` plots a PDF and cuts it with pdftoppm: no net names on pads.]
- **Coordinates in the picture**: a ruler or grid with numbers in mm along the edges. An agent places things by
  coordinates; now it converts from pixels by the printed area.
- Optional marks: a box or arrow at given items, for pictures that go into an answer.

## 3. Schematics

- **What a removed part leaves behind**: wires, labels and power symbols that serve nothing else. [`SchematicEdit._hanging`, by its
  own geometry; on the board `BoardEdit._hanging`.]
- **Units of a part kept alike**, as the editor's dialogs do (`SyncOtherUnits`): an update of one unit leaves the others' value, fields
  and DNP, and then the BOM has both values and an update of the board is refused. [`SchematicEdit.set` writes all units.]
- **Design variants**: a job refuses a name it does not know, instead of exporting the default one; without a name all jobs take the
  same one. [`kc export` compares with `GetVariants`, and always sends a name, `< Default >` too.]
- A variant's value for a field that the symbol has not is refused, not dropped in silence. [`SchematicEdit.set` looks first.]
- **The room to draw in**: a sheet's size in mm (`GetPageSettings` has it only as a name, as A4), the inside of its frame, the
  box of its title block. [`Schematic.free` has a table of sizes, and takes frame and title block to be as KiCad's default ones.]
- **Which wires, pins and bodies cover each other**, as `GetTextOverlaps` has it for texts.
  [`SchematicEdit._lying`, from the boxes of `GetItemBounds`, for what a block placed.]
- `GetItemBounds` of all items has the markers of a check, `GetItems` has not. [Asked for with the items.]
- The variant shown in `GetEditorView`, as in the selection's text. [Asked for with `GetCurrentVariant`.]

## 4. Undo

- **Without a window** there is none. [Reverse edits; `kc stop --discard`.]
- **Why** an undo was refused, as fields: whose the change on top is, and its id. [Read from the message's words.]

## 5. Zones

- **Whether fills are out of date**, readable without a check. [DRC with `require_zones_filled`, then one without if it fails.]
- `refill_zones` for `UpdateBoardFromSchematic`, as for a commit. [`kc drc` says that they are out of date, `kc refill`.]

## 6. Running KiCad

- **Library tables of a server without a window**: `kicad-cli api-server` on settings that never saw KiCad has none, silently.
  An option for the stock ones, or a message. [The skill writes tables for it, in settings of its own.]
- **Read-only documents** (coming on `files`): the skill wants the state readable at any time, not only from a refused write,
  and a request that converts a document that is already open. [It reads the format from the files; `Document.read_only`.]
- **The process id in lock files**, to tell a crashed KiCad from a running one.

## Bugs met

- `ConnectPins` never finds a way to a pin whose end lies in the box of its symbol's drawing: the cathode of `Device:LED`, whose
  arrows reach past it, and some 20 more stock symbols. ["there is no way between the bodies"; `wire` with an (x, y) goes there.]
- `ConnectPins` refuses each wire for itself: five from a connector to the far side of an IC go round it, with up to three
  crossings each. [`wire` tells the crossings, references/schematic.md says when to take labels.]
- `RefillZones` while another connection has a commit open on the board fills with that one's changes in place. If it is dropped, the
  fills are out of date. (DRC says so; refill again.)
- kicad-python: `flip_items` leaves the passed object's children stale; `bounding_box()` of a turned shape has negative sizes.
