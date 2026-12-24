# Plan

A person and a coding agent work in the same open KiCad: the agent edits schematic and
board live, points at things, and sees what the person has selected. Usable from any
board repository and any agent harness.

Two deliverables:
- **Our KiCad**: upstream's development branch plus our changes. We change it freely:
  a missing or bad API is fixed in KiCad, not worked around in scripts. No plan to
  submit upstream.
- **A skill** (`skills/kicad`: SKILL.md and scripts), harness-independent. It assumes our
  KiCad. No separate bridge process and no MCP server of ours.

Decisions (user, 2026-12-23):
- KiCad itself serves `/ide` (Claude Code's IDE protocol). Without it everything still
  works: a script asks KiCad for the selection.
- Python, on KiCad's own bindings (kicad-python), in a fork rebased often: edits are short scripts, so a real language is
  needed, and faults are fixed at the source.
- KiCad is built in a container, never against a host's packages; big builds on a remote host.
- Demonstrations and tests run on a virtual display (TigerVNC's Xvnc). No windows on the
  user's desktop, but for a viewer they ask for: they can watch, take part, or be locked
  out while the agent drives.
- The open KiCad document is the one source of truth. Agents edit through KiCad's API,
  never the files of an open project; each edit is one undo step. An edit the API can't
  make is a gap to fix in KiCad.
  No scripts that redraw a whole schematic over the user's edits.
- The layout harness and benchmark is a separate project, later a test case for this one.

## TODO

- [x] Build: container, runs remotely or here, result runs on this machine
- [x] Port what is still needed of the November patches onto upstream; bindings alike
- [x] `/ide` in KiCad, branch `ide` (reviewed, findings being fixed): selection live, "send to agent", highlighted nets; DRC/ERC as
      diagnostics
- [x] Views as PNG, also on `ide`: the user's viewport, a crop, the whole board; from the live document; paths in the text
      with "send to agent" only, since a picture takes 75-225 ms
- [ ] Files, branch `files` (first state recorded, being reviewed): edits save themselves; an outside change (git checkout)
      reloads the document.
      No merging: with unsaved edits the user picks a side, the other goes to local history
- [x] Skill: open, look, select, edit, check, sync, export; now on `dist/agent`
- [ ] Skill: `DescribeSelection`, `CaptureView`/`RenderArea`; `kc undo` and jobs on the open document from `live`, so that only
      `kc save` writes the file;
      read-only and conversion as KiCad says (now told from the files' format);
      saving unasked once KiCad saves by itself
- [x] Virtual-display test bed in `agent-loop/`, which a person can watch and take part in
- [ ] One branch with everything, `next`: has `agent`, `ide`, `schedit`, `live`, the bug-fix project's `fixes-tested`; to come:
      the reviews' fixes, `files`, `route`
- [ ] The API's gaps (`docs/api-wishlist.md`), three branches, all recorded: `route`, `schedit`, `live`. Open: automatic wiring in
      schematics (`ConnectPins`), shorter tracks, rip-up inside the API, differential pairs and length tuning
- [ ] Findings of the independent reviews fixed: `agent`, `ide` and `live` fixed, a last look at the fixes under
      way; `schedit` fixed, to be reviewed again; `files` (seven open, two of them lose work) and `route` (ten open; its "OK" can't be
      trusted yet) with their authors. Until then `next` (published) is not for real projects. Random runs mix API edits
      with a person's
- [ ] After `files` is merged: `OpenEditor` opens unattended (no dialogs, refuses while there is something to recover)
- [ ] With `next` as the default build: test_skill.py expects copper to be lost on a rename, `next` keeps it
- [ ] All of it together on a copy of a real board
- [x] Our KiCad on the fork, branch by branch as committed; the bindings at `xl0/kicad-python`, branch `agent`
- [ ] In work: the build puts the bindings, with the protocol of that very KiCad, into the install; the skill uses those
- [ ] Bugs of the bindings fixed in our fork of them; the skill's workarounds go
- [ ] Try it from a second harness (pi)
