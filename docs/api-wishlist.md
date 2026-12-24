# What the skill wants from KiCad's API

Ordered by how much it would help. Seen with `dist/agent` of 23 December, unless it says "source": then read, not run.
What the skill does meanwhile is in brackets. "Done on `live`": in that branch and in `dist/live`, not in `agent` yet; the skill
can drop what is in brackets there once it is.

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

Done on `live`: plots, placement, gerbers, netlist, BOM and the board's update from the schematic see unsaved edits, with a
window and without. Before, they read the file once and kept that copy until the document was closed.
[`Document.for_jobs` saves, closes and opens the document before every job. So a mere look writes the person's file; once jobs
take the open document, only `kc save` should.]

## 3. ctrl+z after a job

Done on `live`. After a plot or DRC through the API, ctrl+z and other keys did nothing in that editor until the person clicked
the canvas. Two causes: GTK forgets which widget had the keyboard while the window is disabled for the job, and the job's
progress dialog took the keyboard from the window the person was typing in.

## 4. An update from the schematic that leaves no copper without a net

Done on `live`, for `ImportNetlist`, `UpdateBoardFromSchematic` and the editor's own command. A net that none of its pads stays
on was renamed: its tracks, shapes, vias and zones follow its pads, in the update's one undo step, whether they touch a pad or
not, and also if another net has the old name now. If the pads went to several nets, each piece of copper goes with the pads it
touches, else with the zone it touches, else with most pads. Copper inside a part goes with that part's pads. A zone on a net
without any pad keeps it, with a warning. All three warn of copper that is left without a net, and the responses count the
copper that changed its net and that lost it (`copper_net_changed_count`, `copper_net_lost_count`).
It was KiCad's own fault: a plain rename worked for connected copper, but when pads changed nets in the same update, all copper
of the net could end without one (https://gitlab.com/kicad/code/kicad/-/work_items/15825 and
https://gitlab.com/kicad/code/kicad/-/work_items/25980).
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

Done on `live`:
- `SetHighlightedNets`, with a document or for every open editor. A schematic can show one net only.
- `GetEditorView`, what the person sees: open sheet, visible area, active layer, zoom, tool; as fields and as text.
- `FocusOnItems` puts the items' bodies in the middle.

## 8. Undo

Done on `live`:
- `UndoCommit` and `RedoCommit` take back a commit of ours by id or message, if it is still the last. Only with a window, and
  not while a commit is open. [`kc undo` says that the agent has to construct the reverse edit.]
- `GetUnsavedChanges`: which unsaved changes came through the API and which by hand, so that an agent can tell whether saving
  is safe. What is entered in a dialog is the person's, also if a request opened it. If nothing tells who changed the document,
  it says the person. Without a window it only says whether there are any.
- `EndCommit.refill_zones`: zones refilled in the edit's own undo step.

## 9. Bugs met

- kicad-python: `flip_items` leaves the passed object's children stale; `bounding_box()` of a turned shape has negative sizes.

## 10. Running KiCad

- **The sheet a selection is on**. In a sheet used twice the ids of wires and labels are the same in both uses, so what is
  selected belongs to two nets. On `live`, `GetEditorView` tells the open sheet. [`kc selection` tells both.]
- **Library tables of a server without a window**: `kicad-cli api-server` on settings that never saw KiCad has none, silently.
  An option for the stock ones, or a message. [The skill writes tables for it, in settings of its own.]
- **Read-only documents** (coming on `files`): the skill wants the state readable at any time, not only from a refused write,
  and a request that converts a document that is already open. [It reads the format from the files; `Document.read_only`.]
- **The process id in lock files**, to tell a crashed KiCad from a running one.

Done on `live`:
- `QuitServer` ends a server without a window; refused with unsaved changes, unless `force` is set.
  [Found by its command line and sent a signal.]
- `GetOpenDocuments` with `DOCTYPE_PROJECT` tells which project is loaded, with no editor open too.
  [An editor is opened to find out.]
- A commit is dropped when the connection that began it closes. kicad-python reconnects after a timeout: its commit is lost then.
  If the person saved in between, the file has the edit, so the document counts as modified after the drop.
  [One client name for all, and the next one drops what it finds after 10 s.]
- `SaveDocumentToString.include_subsheets`: the whole hierarchy.
