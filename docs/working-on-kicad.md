# Working on a KiCad branch

For an agent that changes KiCad in one of the worktrees `kicad-<name>/`. Read `PLAN.md`, `CODE.md` and
`build/README.md` too, and `private/notes.md`: where the test boards are.

This repository is public. Nothing about the test boards goes into it or into KiCad's branches: no project, board, part or
net names, no pictures. Examples and tests that stay use KiCad's demos.

- You own your worktree and nothing else. Others change KiCad at the same time in theirs: put new code in new files,
  keep hooks into existing ones small, so that merging stays easy. Changes stay uncommitted.
- Upstream first: see whether KiCad already has it, and use its own code paths (tools, commits, undo) instead of
  imitating them. Follow the style of the file you are in.
- New API requests go into `api/proto`, next to their kind, both editors where it makes sense. Say in the message's
  comment what it returns and when it fails. Python wrappers: write them as you'd want them in your report or in a file in
  your worktree; `kicad-python/` belongs to the port's agent. The bindings with your tree's messages are in your install,
  `dist/<name>/python` (`build/README.md`).
- An issue is named by its full link, in comments and tests too: https://gitlab.com/kicad/code/kicad/-/work_items/26358.
- Never touch editor objects off the main thread; nothing may dangle when a document or window closes; a failed request
  changes nothing. A document must never be lost or damaged: that outranks every feature.
- Build: `build/build.sh kicad-<name> <name>` (on the build host, result in `dist/<name>`; `--test qa_...` runs unit tests).
  Builds queue: prepare well, compile few times.
- Try it: `agent-loop/bed.py` gives a KiCad on a hidden screen with a scratch copy, `kicad-cli api-server` one without a
  window. Never open a window on the user's display :0, never touch their settings, their KiCad or
  the test boards' repository (read-only; copy from it). Always set `KICAD_CONFIG_HOME` and
  `XDG_DATA_HOME`.
- This machine is shared by many agents: at most three KiCads of yours at once, take down what you started, keep test runs
  to about a minute, independent ones side by side. Disk is short (73 GB): remove your scratch copies.
- KiCad's repository is a partial clone: `git log -S` or `-G` fetches old files one by one. Set `GIT_NO_LAZY_FETCH=1`, or limit it to a path and
  a range.
- The scratch folder is shared too: write only into a directory of your own there (`mktemp -d`), never into one you found.
- Add tests: unit tests where the logic allows, else a script that can be run again.
- A hook refuses shell commands with the words for recording and sending changes in git, also in heredocs: use the file
  tools for such text. Don't work around it, a script file included.
  If a test needs commits: write a script that makes them in a new throwaway repository in the scratch folder, without a
  remote, and ask the main agent to run it. The user has allowed that (2026-12-23), to the main agent.
- Question the brief. If it is unclear, contradicts what you find, or two attempts have failed: stop and report the
  problem, what you tried and the options.
- Report briefly: what works and the evidence, message names, decisions, what is left out, where merging will hurt,
  friction.
