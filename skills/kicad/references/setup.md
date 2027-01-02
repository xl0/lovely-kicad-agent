# Setup

    uv sync --locked --project <this skill's directory>

makes the Python environment (`.venv`, exact versions in `uv.lock`). Some pictures also need `pdftoppm` (poppler-utils).

| Variable | Default | |
|---|---|---|
| `KICAD_AGENT_PREFIX` | `dist/lovely-kicad` of the repository this skill really lies in | KiCad's install directory, for `kc start` |
| `KICAD_AGENT_PYTHON` | `.venv/bin/python` | another Python with the packages of `uv.lock` |
| `KICAD_PROJECT` | the project in or above the working directory, else the only one open | as `-p` |
| `KICAD_API_SOCKET` | every socket in `$TMPDIR/kicad` | talk to this KiCad only |

Their KiCad must be ours (build/build.sh of the repository), with Preferences > Plugins > KiCad API turned on. "No library tables configured" in it: they set them up in
Preferences > Manage Symbol Libraries.

**In a sandbox** the agent needs access to `$TMPDIR/kicad` and the same `TMPDIR` as the KiCad. "Locked" though a KiCad of the same user runs here mostly means that the two differ.
A KiCad with a window hangs at the start if it can't write `~/.config/kicad` and `~/.local/share/kicad`: start it, and `kc`, with `KICAD_CONFIG_HOME` and `KICAD_DOCUMENTS_HOME`
set to folders of their own.

"Waits: the dialog '...' is open in KiCad": nothing goes on in that project until the person has answered. Tell them the title and what it says; which answer is theirs to say. Then the
same command again.
