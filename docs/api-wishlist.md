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

- **Wires between pins** with KiCad's judgement (`ConnectPins`, being worked on). [The skill draws one corner at most.]
- **What a removed part leaves behind**: wires, labels and power symbols that serve nothing else. [`SchematicEdit._hanging`, by its
  own geometry; on the board `BoardEdit._hanging`.]

## 4. Undo

- **Without a window** there is none. [Reverse edits; `kc stop --discard`.]
- **Why** an undo was refused, as fields: whose the change on top is, and its id. [Read from the message's words.]
- An update from the schematic (`UpdateBoardFromSchematic`) and `RefillZones` return no commit id (coming on `live`: the
  update returns `commit_id`; to `RefillZones` the client gives one). [Taken from `GetUnsavedChanges`, newest first: wrong
  if the person changes something in between.]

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

- `DescribeSelection` (and what `/ide` tells) says "not connected" of a schematic part's pins after an undo that changed no
  net, such as of a text's place, by ctrl+z or `UndoCommit`, until something asks for the netlist.
  [`facts.selection` asks for it first; to go when fixed.]
- kicad-python: `flip_items` leaves the passed object's children stale; `bounding_box()` of a turned shape has negative sizes.
