#!/bin/bash
# The boards the tests build cases for, from KiCad's own demos, through `fc board` (which asks kc's KiCad): OUTDIR/NAME/vN.
#   agent-loop/freecad/boards.sh OUTDIR
# pic_programmer v1 as it is; v2 with J1 10 mm up and mounting hole P102 10 mm right (a mechanical what-if: kc says what
# that breaks electrically). royalblue54L_feather (USB-C), stickhub (the board is a USB-A plug; JST sockets), cm5_minima
# (HDMI, an M.2 standoff), openair-max (no mounting holes, a part without a reference), ecc83 (terminal blocks, no 3D
# models KiCad exports): v1 each. The feather's
# pin headers and Tag-Connect are "do not populate" in the demo: the case leaves them out.
# Works on copies in OUTDIR/src; KiCad without a window, stopped again.
set -eu
here=$(cd "$(dirname "$0")/../.." && pwd)
out=$(mkdir -p "$1" && cd "$1" && pwd)
kc=$here/skills/kicad/scripts/kc
fc=$here/skills/freecad/scripts/fc
demos=${KICAD_DEMOS:-$here/kicad/demos}
board() {   # NAME DEMO_DIR [-p PROJECT]
    rm -rf "$out/src/$1" && mkdir -p "$out/src" && cp -r "$demos/$2" "$out/src/$1"
    cd "$out/src/$1"
    "$kc" start --convert "${@:3}" >/dev/null    # a scratch copy: converting it to this KiCad's format is ours to decide
}
board pic pic_programmer
KC="$kc" "$fc" board "$out/pic/v1"
"$kc" py <<'PY'
with pcb.edit('J1 10 mm up, P102 10 mm right') as e:
    e.move('J1', by=(0, -10))
    e.move('P102', by=(10, 0))
PY
KC="$kc" "$fc" board "$out/pic/v2"
"$kc" stop --discard >/dev/null
board feather royalblue54L_feather
KC="$kc" "$fc" board "$out/feather/v1"
"$kc" stop --discard >/dev/null
for b in stickhub:stickhub cm5:cm5_minima openair:openair-max; do
    board "${b%%:*}" "${b#*:}"
    KC="$kc" "$fc" board "$out/${b%%:*}/v1"
    "$kc" stop --discard >/dev/null
done
board ecc83 ecc83 -p ecc83-pp.kicad_pro
KC="$kc" "$fc" board "$out/ecc83/v1" -p "$out/src/ecc83/ecc83-pp.kicad_pro"
"$kc" stop --discard -p ecc83-pp.kicad_pro >/dev/null
