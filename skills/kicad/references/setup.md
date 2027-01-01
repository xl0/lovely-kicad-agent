# Setup

    uv sync --locked --project <this skill's directory>

makes the Python environment (`.venv`, exact versions in `uv.lock`). Nothing else is installed. Pictures of another sheet, of
chosen layers and without a window also need `pdftoppm` (poppler-utils).

| Variable | Default | |
|---|---|---|
| `KICAD_AGENT_PREFIX` | `dist/lovely-kicad` of the repository this skill really lies in (links are followed) | KiCad's install directory, for `kc start` |
| `KICAD_AGENT_PYTHON` | `.venv/bin/python` | another Python with the packages of `uv.lock` |
| `KICAD_PROJECT` | the project in or above the working directory, else the only one open | as `-p` |
| `KICAD_API_SOCKET` | every socket in `$TMPDIR/kicad` | talk to this KiCad only |

## Their KiCad

It must be ours (build/build.sh of the repository), with Preferences > Plugins > KiCad API turned on. Each install brings the Python
bindings that fit it, in `python/`; `kc` takes those of the KiCad it talks to. "Nobody to answer": an editor is closed, or it is
an older build.

An agent that runs in a sandbox needs access to `$TMPDIR/kicad` and the same `TMPDIR` as the KiCad. "Locked" with a KiCad of the same user running
on this machine usually means that the two have different ones: the socket is where the KiCad's `TMPDIR` says.

A KiCad **with a window** hangs at the start if it can't write its settings and its data folder (`~/.config/kicad`, `~/.local/share/kicad`), as in a sandbox where these are
read-only. Start it, and the agent's `kc`, with folders of their own: `KICAD_CONFIG_HOME` and `KICAD_DOCUMENTS_HOME`, in the project's `.local/` for example. Without a window
`kc` sees to that itself.

## A KiCad that waits

"Waits: the dialog 'Recover Unsaved Changes' is open in KiCad": it stands at a question, mostly while it starts. Nothing goes on in that project until the person has
answered; other projects go on. Tell them the title and what it says (`kc` prints it: for this one each file that differs, by how many lines, and whether the file or the
unsaved version is the newer). Which to take is theirs to say. Then the same command again. `kc status` tells of such a KiCad, and of one that does not answer at all, by its
process number.

## Libraries

`kc start` without a window uses the person's library tables. If their KiCad never made any, it gives its own KiCad the stock
ones (from `$KICAD_LIBRARY_DATA`, else `/usr/share/kicad-nightly`) and says so; the person's settings stay as they are.
"No library tables configured" in their own KiCad: they set them up in Preferences > Manage Symbol Libraries.
