# build/

Containerised, incremental build of a KiCad source tree. The result runs on this machine
(Ubuntu 24.04) from `dist/<name>/`, not installed anywhere.

```
build/build.sh [--host <ssh host>|local] [--jobs N] <source tree> <name>   # -> dist/<name>/
build/build.sh [--host ...] --test qa_api,qa_common <source tree> <name>  # build + run QA tests
build/build.sh ... --python <tree> <source tree> <name>              # with the bindings of another tree than kicad-python
build/build.sh [--host ...] --shell <name> [command]                 # shell (gdb, ninja ...) in the build container
build/build.sh [--host ...] --remove <name>                          # delete all of <name> on the build host, not dist/<name>
build/smoke.sh dist/<name> [project.kicad_pro] [shot.png]            # kicad + pcbnew on a private Xvfb
build/check.sh [--host ...] [--test] <source tree> <name> [file.cpp ...] # compile errors in under a minute, without a slot
```

`check.sh` only parses the files, by default the changed ones, with the compile commands and generated headers of the last build
of `<name>` (`--test`: of its QA build), and with messages generated from the tree's own `api/proto`. It has its own copy of the
source, so it can run beside a build. It finds no link errors, and no changes to other generated headers.

Defaults: the host named in `build/host` (ignored by git; without it `local`), 40 jobs (local: 8).
`build/cpus`, likewise ignored, names the CPUs a build may use on that host, such as `0-7,16-119`; here it is those of the calling shell.
Several names build side by side; each has its own source copy, build dir and install, all share one ccache. A remote host has 2 slots of 40 jobs, others queue (`ctl/slot.sh`). Local: 1 slot. `CCACHE_DISABLE=1 build.sh ...` for a cold build.
Source trees may have uncommitted changes; `.git` is not sent (version shows as 11.0.0). `dist/<name>/SOURCE` says what was built:
the commit, the changed files, and the checksum of `git diff HEAD`.

## How it works

- `ctl/Dockerfile`: Ubuntu 24.04 (digest-pinned), cmake, ninja, ccache, mold, KiCad's dependencies,
  **wxWidgets 3.4.0 built from source** (master needs wx >= 3.3: it passes a `std::vector` to
  `wxJoin`; Ubuntu has 3.2.4 and the nightly PPA ships no wx dev packages), Xvfb, gdb.
  Image tag = hash of the Dockerfile; built on first use on each host.
- `build.sh` rsyncs `ctl/` and the source to `~/work/projects/lovely-kicad-agent-build/` (on the remote host;
  locally `$LOCAL_BASE`, default the same path under `$HOME`), runs `ctl/in-container.sh` there
  as the calling user, niced, then rsyncs the install back (compressed, delta: unchanged bytes
  don't cross the link).
- One build per name at a time, QA included, from the copying of the source to the fetching of the install
  (`ctl/hold.sh`); others wait. A build that is interrupted here is stopped on the host too. You may edit the source while a
  build runs: the next one takes the edit. It is copied by content and dated by the copy, not by the edit; else ninja
  would take objects of the running build for newer than the edit and leave them stale.
- `router/` of this repository goes along: `bin/kicad-router` of every install, compiled first (13 s). If it doesn't compile, the
  build ends there and nothing is installed or fetched. QA builds do without.
- Per name under that directory: `src/<n>` (the build writes generated files into it), `build/<n>`,
  `install/<n>`; shared `ccache/`. The container sees them as `/work/{src,build,stage,ccache}`
  whatever the name, so ccache hits across names.
- RelWithDebInfo with `-gsplit-dwarf` and mold: the install is stripped; debug info stays in
  `build/<n>` (`.dwo` files next to the objects, 7 GB instead of 21). To debug, on the host
  that built: `build.sh --shell <n>` then `gdb /work/build/pcbnew/pcbnew`.
  For a KiCad that runs here: the host's `build/<n>/eeschema/_eeschema.kiface` has the same build ID as the install's and has the symbols.
- Options: `ctl/in-container.sh` (RelWithDebInfo, no QA tests, no i18n, no demos).
- Stock libraries (symbols, footprints, 3D, templates): `KICAD_LIBRARY_DATA`, default
  `/usr/share/kicad-nightly`; set it in the environment of `build.sh`. It is baked into the build.

## The install

Relocatable: KiCad bakes absolute paths (`KICAD_DATA`, plugin dir) in its libraries, so the
install prefix is a long placeholder that `ctl/finish.py` rewrites in place to the real
`dist/<name>` path (padded with `/`). `finish.py relocate <dir> <new path>` redoes it
after moving a dist directory (the old path is stored in `<dir>/.prefix`).
Executables find libraries by RUNPATH (`$ORIGIN/../lib`).

Bundled in `lib/`: everything the container's binaries need except the runtime closure of
`libgtk-3-0t64 libgl1 libglx0 libegl1 libglu1-mesa libx11-6 libwebkit2gtk-4.1-0 libstdc++6 libc6`
(`/opt/base-pkgs.txt` in the image). Why: GTK, GL/drivers, X11 and WebKit are tied to the host's
desktop (modules, schemas, driver, WebKit helper processes) and any Ubuntu 24.04 desktop has them
(`libwebkit2gtk-4.1-0` comes with Yelp; wx's webview links it, so KiCad does not start without it).
Everything else is bundled (78 libs): wx 3.4, OCCT, protobuf, nng, libgit2, poppler, curl, ODBC,
spnav, and `libngspice.so.0` (Ubuntu's, loaded by name at run time, so listed in `finish.py`).
The build fails if any library stays unresolved.

## The Python bindings

`dist/<name>/python/kipy`: `kicad-python/kipy` as it is in the working copy, with the messages of the source tree that was built
(`ctl/bindings.py`, by the container's `protoc`). They always fit that KiCad. After a change to `kicad-python/` alone, or for an install
that has none, no build is needed; the directory is replaced in one step:

    python3 -I build/ctl/bindings.py <source tree> kicad-python dist/<name>/python

## QA tests

Off in normal builds. `--test t1,t2` turns them on, builds just those targets and runs them with
ctest under Xvfb in the container (e.g. `qa_api`, `qa_common`, `qa_pcbnew`, `qa_eeschema`, `qa_cli`), with `LC_ALL=C.UTF-8`, in
its own build dir `build/<name>-qa`. Nothing is installed or fetched back.
