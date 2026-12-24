# Code

- `kicad/`: KiCad's source, a repository of its own (ignored here). `agent`: ours, 27 commits on
  `origin/master` a4429efdb0; the other branches start from it or join it. A review's findings are being fixed.
  Remote `fork`: github.com/xl0/kicad-source-mirror, a fork of KiCad's GitHub mirror, where
  each branch goes as it is committed. Published commits are not rewritten.
- `kicad-ide/`: worktree of the same repository for the `/ide` work, branch `ide`, on top of `agent`. `IDE_SERVER`
  (`common/api/ide_server.cpp`) belongs to `KICAD_API_SERVER`; each editor has an `IDE_TOOL` with its own text. Setting
  `api.enable_ide_server`, off by default; variables `KICAD_IDE_SERVER` and `KICAD_AGENT_DIR`. Clearing a selection takes an
  empty range: the client ignores `selection: null` and later sends the old one to the model.
- `kicad-files/`: likewise, branch `files`: reload on outside changes, autosave.
- `kicad-route/`, `kicad-schedit/`, `kicad-live/`: likewise, on top of `agent`, for the gaps in
  `docs/api-wishlist.md`: KiCad's own router and dragging; schematic edits that end as the
  editor's do; jobs, checks, showing and undo in an open KiCad.
- `kicad-next/`: likewise, branch `next`: all finished branches merged, and `fixes-tested` of the bug-fix project (remote `bugfix`).
  What is built from it is the KiCad to use. Merged into it only, nothing is written there directly.
- `kicad-python/`: the Python bindings, likewise ignored; branch `agent`.
- `build/`: container and scripts that build KiCad into `dist/` (ignored).
- `skills/kicad/`: the skill. `SKILL.md` and `references/` for the model; `scripts/kc` the command, `scripts/kicad_agent/` the
  library behind it: `session.py` (finding KiCad, the rules about files, the edit block), `schematic.py`, `board.py`, `facts.py`
  (what is told about parts, nets, a selection), `look.py`, `pointing.py`, `export.py`, `overlaps.py`.
  Edits are collected and sent when the block ends, so no commit stays open. The frame of a footprint's children is known to
  `board.in_board`/`from_board` only. Nets go by sheet and id (`schematic.sheet_key`): a sheet used twice has the same ids
  twice. A KiCad without a window gets library tables of its own if the person's settings have none.
  Python environment: `uv.lock` there; the bindings come from `kicad-python/` by path.
- `agent-loop/`: test beds and tests, with a README. `test_skill.py` is the skill's end-to-end test, on KiCad's demos.
- `docs/api-wishlist.md`: what the skill lacks in KiCad's API, by how much it would help.

`private/notes.md` (ignored): where the test boards and the build host are. This repository is public: nothing about
them goes into it.

## Facts established

- KiCad under Xvfb: `TMPDIR` gives an instance its own API socket
  (`$TMPDIR/kicad/api.sock`, path under about 100 characters), `KICAD_CONFIG_HOME` and
  `XDG_DATA_HOME` its own settings. Reading the selection takes 1.3 ms.
- `/ide`: Claude Code passes `selection_changed`'s `text` to the model as it is, whatever
  the file type, and shows "N lines selected" by the `selection` range. Of the server's
  tools the model sees only `getDiagnostics` and `executeCode`. `at_mentioned` puts
  `@file#L2` in the prompt and the client reads that from disk.
- This machine: Ubuntu 24.04, 16 threads, 62 GB (a full-width KiCad build with
  debug information ran out of memory), docker works.
- Xvnc: agent input through XTEST leaves the user's own pointer alone; the viewer can come and
  go. `tigervncconfig -set AcceptPointerEvents=0` / `AcceptKeyEvents=0` shuts the user out at
  run time (the second needs `-AllowOverride` at the start; a failure shows only on stderr).
- Current bindings give a footprint's children in the footprint's own frame. One sent back alone
  is read in board coordinates: update the whole footprint, or fetch the item by its id first.
- `kicad-python/kicad/{api,cmake}` are links to `../../kicad/`: the bindings are generated from
  our protocol files. git does not show them; a fresh clone needs them made again.
- File formats: a document in any older format than the build writes is either converted when
  it is opened or opened read-only: the user is asked, an API client passes the choice
  (default read-only; an agent converts only when the user said yes). Upstream raises the
  format several times a month. `SaveDocument` without edits writes nothing.
- `build/build.sh <tree> <name>` gives an install in `dist/<name>` (280 MB); on the remote host a one-file
  change takes about a minute, all of it 11. KiCad's settings directory is `11.0` now. The
  container builds wxWidgets 3.4 itself: upstream no longer compiles with Ubuntu's 3.2. GTK, GL
  and `libwebkit2gtk-4.1-0` come from the machine it runs on, all else is bundled.
