#!/bin/bash
# Starts dist/<name>/bin/kicad (or the given install) on a private Xvfb with its own settings,
# opens a board, checks the window and the API socket, saves a screenshot. Never touches $DISPLAY.
#   smoke.sh <install dir> [project.kicad_pro] [screenshot.png]
set -euo pipefail
D=$(realpath "$1"); PRO=${2:-/usr/share/kicad-nightly/demos/pic_programmer/pic_programmer.kicad_pro}
SHOT=${3:-/dev/null}
W=$(mktemp -d /tmp/kicad-smoke.XXXXXX)   # short path: the API socket path is limited to ~100 chars
mkdir -p "$W/tmp" "$W/cfg" "$W/data" "$W/proj"
# Without these the first-run wizard blocks the window.
mkdir -p "$W/cfg/11.0"; echo '{"meta":{"version":7},"do_not_show_again":{"data_collection_prompt":true,"update_check_prompt":true},"api":{"enable_server":true}}' > "$W/cfg/11.0/kicad_common.json"
LIBDATA=$(strings "$D/lib/libkicommon.so.11.0.0" | grep -m1 -o '^/usr/share/[a-z-]*$' || true)
for t in sym-lib-table fp-lib-table; do cp "${LIBDATA:-/usr/share/kicad-nightly}/template/$t" "$W/cfg/11.0/"; done
printf '(design_block_lib_table\n\t(version 7)\n)\n' > "$W/cfg/11.0/design-block-lib-table"
cp -r "$(dirname "$PRO")"/. "$W/proj/"
trap 'kill $KP $XP 2>/dev/null || true; rm -rf "$W"' EXIT
exec 3< <(Xvfb -displayfd 1 -screen 0 1600x1000x24 +extension GLX 2>/dev/null & echo $! > "$W/xpid"; wait)
read -r -u 3 N; XP=$(cat "$W/xpid")
export DISPLAY=:$N KICAD_CONFIG_HOME=$W/cfg XDG_DATA_HOME=$W/data TMPDIR=$W/tmp LIBGL_ALWAYS_SOFTWARE=1
"$D/bin/kicad" "$W/proj/$(basename "$PRO")" >"$W/log" 2>&1 & KP=$!
sleep 8
"$D/bin/pcbnew" "$W/proj/$(basename "${PRO%.kicad_pro}").kicad_pcb" >"$W/log2" 2>&1 & KP="$KP $!"
for _ in $(seq 60); do xwininfo -root -tree | grep -q "PCB Editor\|Pcbnew" && break; sleep 1; done
sleep 5
for p in $KP; do kill -0 $p || { echo "process $p died"; cat "$W/log" "$W/log2" | tail -20; exit 1; }; done
echo "alive; windows:"; xwininfo -root -tree | grep -E '^ +0x[0-9a-f]+ "' | head -6
ls "$W/tmp/kicad/api.sock" && echo "api socket present"
[ "$SHOT" = /dev/null ] || import -window root "$SHOT"
cat "$W/log" "$W/log2" | grep -iE "error|warn" | head -5 || true
