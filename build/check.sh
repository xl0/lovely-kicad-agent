#!/bin/bash
# Only parses C++ files of a KiCad source tree, with the compiler, options and generated headers of the last build of <name>:
# errors in seconds, without queueing for a build. See README.md.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)

HOST=$(cat "$HERE/host" 2>/dev/null || echo local) TESTS=
usage() { echo "usage: check.sh [--host <ssh host>|local] [--test] <source tree> <name> [file.cpp ...]" >&2; exit 2; }
while [ $# -gt 0 ]; do case $1 in
  --host) HOST=$2; shift 2;;
  --test) TESTS=-qa; shift;;
  -h|--help) usage;;
  *) break;;
esac; done
[ $# -ge 2 ] || usage
SRC=$(realpath "$1") NAME=$2; shift 2
[[ $NAME =~ ^[A-Za-z0-9._-]+$ ]] || { echo "bad name: $NAME" >&2; exit 2; }
case $HOST in
  local) Z= H=; on() { bash -c "$*"; };;
  *) Z=-z H=$HOST:; on() { ssh "$HOST" "$@"; };;
esac
CPUS=                                           # as in build.sh
if [ "$HOST" = local ]; then CPUS=$(awk '/^Cpus_allowed_list/ {print $2}' /proc/self/status)
elif [ "$HOST" = "$(cat "$HERE/host" 2>/dev/null)" ]; then CPUS=$(cat "$HERE/cpus" 2>/dev/null || true); fi
R=work/projects/lovely-kicad-agent-build        # as in build.sh
if [ "$HOST" = local ]; then B=${LOCAL_BASE:-$HOME/$R} RP=$B; else B='$HOME/'$R RP=$HOST:$R; fi

if [ $# -eq 0 ]; then
  mapfile -t FILES < <({ git -C "$SRC" diff --name-only --diff-filter=d HEAD; git -C "$SRC" ls-files -o --exclude-standard; } | grep '\.cpp$' || true)
  [ ${#FILES[@]} -gt 0 ] || { echo "no changed .cpp files"; exit 0; }
else
  FILES=(); for f in "$@"; do FILES+=("$(realpath --relative-base="$SRC" "$([ -e "$f" ] && echo "$f" || echo "$SRC/$f")")"); done
fi

on "[ -f $B/build/$NAME$TESTS/compile_commands.json ]" || { echo "no build of $NAME$TESTS on $HOST yet" >&2; exit 1; }
# A copy of its own, as a build may be reading the other: the last build's source, for the files generated into it, with this
# tree over it. Unchanged files are hard links.
on "mkdir -p $B/check/$NAME && rsync -a --delete --link-dest=$B/src/$NAME/ $B/src/$NAME/ $B/check/$NAME/"
rsync -a $Z --checksum --no-times --exclude=.git "$SRC/" "$RP/check/$NAME/"
rsync -a $Z "$HERE/ctl/check.py" "$RP/ctl/check.py"
TAG=lovely-kicad-build:$(sha256sum "$HERE/ctl/Dockerfile" | cut -c1-12)
on "docker run --rm --init --user \$(id -u):\$(id -g) --cpu-shares 512 ${CPUS:+--cpuset-cpus $CPUS} -v $B/check/$NAME:/work/src:ro \
  -v $B/build/$NAME$TESTS:/work/build:ro -v $B/ctl:/ctl:ro $TAG nice -n 10 python3 -I /ctl/check.py $(printf '%q ' "${FILES[@]}")"
