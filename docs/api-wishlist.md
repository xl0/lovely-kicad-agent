# What the skill wants from KiCad's API

Ordered by how much it would help. Seen with `dist/agent` of 23 December, unless it says "source": then read, not run.
What the skill does meanwhile is in brackets.

## 1. Drawings from the live document

In work on `ide` (`CaptureView`, `RenderArea`). For `kc look` it lacks:
- **Without a window** too, and of **a sheet that is not the open one**. An agent alone with a project has no other eyes.
- **Which layers** to draw, whatever the person has visible, and the board **from the back**.
- **Coordinates in the picture**: a ruler or grid with numbers in mm along the edges. An agent places things by
  coordinates; now it converts from pixels by the printed area.
- **References and net names** readable at the size asked for: on pads, as the editor does when zoomed in. Without them the
  model guesses which rectangle is `C5`.
- Optional marks: a box or arrow at given items, for pictures that go into an answer.

[`kc look` plots a PDF and cuts it with pdftoppm: 0.5 s, no net names, no selection, not the person's view.]

## 2. Jobs without a window work on the open document

Plots, netlist, BOM, gerbers read the file once and keep that copy until the document is closed: neither edits nor even a
save reach them. `EESCHEMA_JOBS_HANDLER::getSchematic` (source: still so) and `PCBNEW_JOBS_HANDLER::getBoard`.
`ImportNetlist` from the schematic is hit too: a sync after an edit finds nothing new.
[`Document.for_jobs` saves, closes and opens the document before every job. So a mere look writes the person's file; once jobs
take the open document, only `kc save` should.]

## 3. ctrl+z after a job

After a plot or DRC through the API in a KiCad with a window, ctrl+z and other keys do nothing in that board editor, though the
button and the Edit menu work. Clicking the canvas does not help. Reproduce with the pic_programmer demo: move R8 through the
API, ctrl+z takes it back; plot the board through the API, move R8 again, ctrl+z does nothing. A person would think undo is
broken.

## 4. An update from the schematic that leaves no copper without a net

When a net gets another name, `ImportNetlist` (and the editor's own command) gives it to the copper that touches a pad. Copper
that touches none keeps the old net, which is then removed as unused: the copper has no net, and nothing in the report says
so. Reproduce: a track of a net away from its other copper, rename the net's labels, update. Wanted: a net all of whose pins
moved to one new net takes all its copper along; else a warning with the items.
[`kc sync` compares every track, via and zone before and after, and warns. `kc rename` assigns the new net.]

## 5. Moving things with what hangs on them

- `MoveItems(items, by, drag)`: a part with its wires (schematic) or tracks (board), as the editor's Drag does. Now a moved
  part loses its connections and the agent redraws them.
- **Route a connection** with KiCad's own router: from pad to pad or point, on given layers, shoving or not; returns what it
  laid or why not. The best thing an API could offer for boards; no script comes near the push-and-shove router.
- **What is unrouted**: the ratsnest per net, as pairs of items. [Worked out from `GetConnectedItems` per net.]

## 6. Schematic edits that end as the editor's do

When a commit ends:
- **junctions** where wires and pins meet, those no longer needed gone [the skill adds them, by its own geometry];
- **fields autoplaced** for a symbol that was created or turned, if its fields were not placed by hand;
- **bounding boxes** of symbols, fields, labels, texts: `GetBoundingBox` exists for the board only.
  [`kc overlaps` measures texts in an SVG plot.]
- The **net name** in the message of a wire or label. [`GetNetlist`, then a table of ids.]

## 7. Highlighting and showing

- `HighlightNets` with a document, or for every open editor. It has none, so with both open the schematic takes it and the
  board shows nothing. It now lies in `internal/` (source): the skill needs it in the public API, with `FocusOnItems`.
- **What the person sees**: open sheet, viewport, active layer, as text. "Here" and "this corner" mean that.
- `FocusOnItems` ends some 50 pixels off the middle.

## 8. Undo

- **Take back a commit of ours** by name or id, if it is still the last (in work on `live`). "No, not like that" is the commonest thing a person
  says; now the agent has to construct the reverse edit.
  [`kc undo` says that.]
- **Who made the unsaved edits**: a count of changes, split into through the API and by hand. Without it "unsaved" can't tell
  whether saving is safe.
- **Zones refilled as part of the edit's undo step** (an option of `EndCommit`). With the preference off, which is the default,
  a moved part sits in the old fill until `RefillZones`, an undo step of its own.

## 9. Bugs met

- kicad-python: `flip_items` leaves the passed object's children stale; `bounding_box()` of a turned shape has negative sizes.

## 10. Running KiCad

- **The sheet the person is on**, in a selection too. In a sheet used twice the ids of wires and labels are the same in both
  uses, so what is selected belongs to two nets. [`kc selection` tells both.]
- **Library tables of a server without a window**: `kicad-cli api-server` on settings that never saw KiCad has none, silently.
  An option for the stock ones, or a message. [The skill writes tables for it, in settings of its own.]
- **Read-only documents** (coming on `files`): the skill wants the state readable at any time, not only from a refused write,
  and a request that converts a document that is already open. [It reads the format from the files; `Document.read_only`.]
- **End a server without a window** by request. [Found by its command line and sent a signal.]
- **Which project the manager has** while no editor is open. [An editor is opened to find out.]
- **A commit ends with its client**: dropped when the connection that began it closes. [One client name for all, and the next
  one drops what it finds after 10 s.]
- **The process id in lock files**, to tell a crashed KiCad from a running one.
- `GetDocumentAsString` for the whole hierarchy; now the root sheet only.
