# Sharp edges

- **"busy" that does not end.** What it names is real: a dialog (title given), a sketch or feature in edit, a task panel,
  the person's open step, a recompute. Tell the person what you wait for. Two that need someone: a mouse button that
  the display thinks is still held, and FreeCAD's **Document Recovery** dialog after a FreeCAD was killed with
  documents open (the person decides what to recover).
- **Reads wait during a recompute.** FreeCAD 26.3 recomputes on a worker thread when the person presses F5; it stops
  at each signal for the GUI thread. Python run in between would see a half-made model and stall the recompute
  (back-to-back reads turned 3 s into 4 minutes before the bridge waited). So `fc read` waits too.
- **A dialog your code opens** (a GUI command that asks something) is closed at once and the edit fails: the GUI thread
  must not wait for the person inside your request. Use the scripting API, not GUI commands.
- **"the read changed the document"**: your read code changed something; it is not one undo step then. Use `fc edit`.
- **Undo is 20 steps deep** by default (Preferences > General > Document > "Maximum Undo/Redo steps"); each of your
  edits is one of them. Every edit, theirs or yours, empties the redo list.
- **Files changed on disk** (git, another program): FreeCAD keeps what it has open and does not reload. The bridge tells
  the person on the status bar and you as an event `file_changed` (who: disk); if they then save, the status bar and
  the report view say that the other version is now the `.FCBak` backup (no window: a message box would sit in front
  of their work). FreeCAD itself does not notice. Don't resolve it yourself: ask.
- **Valid is not right.** A feature that removes or adds nothing is no error. Look at pictures and run the checks.
- **Internal names stay, labels change.** Code goes by `Name` (`Pad001`); people see `Label`. `lib.selection()` gives both.
- **Selections carry toponaming names**: `Body.Hole.;#32:1;:M;CUT;:Hc9f:7,F.Face5` is `Body.Hole.Face5` plus the name
  FreeCAD tracks it by. `lib.selection()` splits them; a trailing dot (`Hole.HoleSketch.`) is an object, not an element.
- **Sketches made by a script stay visible**: `sk.Visibility = False` after using one for a feature, as the GUI does;
  a visible sketch's face is what a click hits first.
- **Spreadsheet aliases** become attributes (`doc.Params.wall`) only after the sheet recomputes (`case.sheet` does it),
  and they are not among the sheet's `PropertiesList`: ask `sheet.getCellFromAlias('h1x')`, or `checks.aliases(sheet)`.
- **STEP import**: `Import.insert` makes an App::Part per component (620 objects for a 60-part board, named by model, not
  reference); `Part.read` gives one compound, which is what `case.board` uses.
