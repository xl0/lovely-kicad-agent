# Setup

    uv sync --locked --project <this skill's directory>

makes the Python environment (`.venv`, exact versions in `uv.lock`). Nothing else is installed.
`kc look` also needs `pdftoppm` (poppler-utils).

| Variable | Default | |
|---|---|---|
| `KICAD_AGENT_PREFIX` | `dist/agent` of the repository this skill really lies in (links are followed) | KiCad's install directory, for `kc start` |
| `KICAD_AGENT_PYTHON` | `.venv/bin/python`, with the repository's `kicad-python` on its path | a Python that has kicad-python itself |
| `KICAD_PROJECT` | the project in or above the working directory, else the only one open | as `-p` |
| `KICAD_API_SOCKET` | every socket in `$TMPDIR/kicad` | talk to this KiCad only |

## Libraries

`kc start` without a window uses the person's library tables. If their KiCad never made any, it gives its own KiCad the stock
ones (from `$KICAD_LIBRARY_DATA`, else `/usr/share/kicad-nightly`) and says so; the person's settings stay as they are.
"No library tables configured" in their own KiCad: they set them up in Preferences > Manage Symbol Libraries.

## Their KiCad

The person's KiCad must be of the same build as the bindings, with Preferences > Plugins > KiCad API turned on, and the
schematic or board editor open: a project manager alone does not tell which project it has.

An agent that runs in a sandbox needs access to `$TMPDIR/kicad` and the same `TMPDIR` as the KiCad.
