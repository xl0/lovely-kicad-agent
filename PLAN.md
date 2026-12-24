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
- [x] `/ide` in KiCad, branch `ide`: selection live, "send to agent", highlighted nets; DRC/ERC as
      diagnostics
- [x] Views as PNG, also on `ide`: the user's viewport, a crop, the whole board; from the live document; paths in the text
      with "send to agent" only, since a picture takes 75-225 ms
- [ ] Files, branch `files` (third review's findings being fixed, not merged): edits save themselves; an outside change (git checkout)
      reloads the document.
      No merging: with unsaved edits the user picks a side, the other goes to local history
- [x] Skill on `dist/next`: open, look, select, edit, undo, check, sync, export; only `kc save` writes files. Parts are dragged
      with their wires in the schematic
- [ ] Skill, after `files` and `route`: read-only and conversion as KiCad says (now told from the files' format); saving unasked
      once KiCad saves by itself; routing, dragging and wiring by KiCad
- [x] Virtual-display test bed in `agent-loop/`, which a person can watch and take part in
- [ ] One branch with everything, `next`: has `agent`, `ide`, `schedit`, `live` with the reviews' fixes, and the bug-fix
      project's first 156. Tested as a whole before each publication (`agent-loop/all.sh`). To come, in this order:
      `files` with `fastsave` and the last of the bug fixes, transactions (then `next` is for real boards). `route`
      stays on its branch until it no longer takes connections apart
- [ ] The API's gaps (`docs/api-wishlist.md`). The skill's wires between pins are KiCad's (`ConnectPins`); rip-up
      and shorter tracks are on `route`. Open: differential pairs and length tuning
- [ ] Transactions, instead of "the person wins" (in `next` for schematics, to be removed; the board's half on `agent` isn't merged):
      an agent's edit is one moment for the person. 1. A whole edit in one request, all or nothing, refused if the person changed
      one of its items meanwhile. 2. A lock while a client keeps a commit open: banner, Take over, ends by itself. 3. Long work,
      as routing, on a copy, applied by 1. Design in `docs/transactions.md`
- [ ] Routing by an agent: several ways compared on demos and on a made-up board (many slow nets into a BGA); short differential
      pairs (Ethernet, USB) and length matching of groups, branch `pairs`
- [ ] Findings of the independent reviews: `ide`, `agent`, `live`, `schedit`, `files` done. `route`: all answered, third look under way
- [ ] What an open commit has changed on a board is drawn, and can be clicked, where it is
- [ ] Cheaper saving, own branch `fastsave`: 90 % of an autosave's time on the main thread is making the text (about 140 ms for a
      3 MB board, 230 ms for 6 MB). Same bytes, faster numbers, UUIDs and line breaks. Writing in the background only if that
      isn't enough: each part of it is a new way to lose work
- [ ] After `files` is merged: `OpenEditor` opens unattended (no dialogs, refuses while there is something to recover)
- [ ] All of it together on a copy of a real board
- [x] Our KiCad on the fork, branch by branch as committed; the bindings at `xl0/kicad-python`, branch `agent`
- [x] The build puts the bindings, with the protocol of that very KiCad, into the install; the skill uses those
- [ ] Bugs of the bindings fixed in our fork of them; the skill's workarounds go
- [ ] Try it from a second harness (pi)
