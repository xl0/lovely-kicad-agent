#!/bin/bash
# Builds a KiCad source tree in a container (on a remote host or here) and brings the install to dist/<name>/.
# See README.md.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); ROOT=$(dirname "$HERE")

HOST=$(cat "$HERE/host" 2>/dev/null || echo local) JOBS= TESTS= PYTHON=$ROOT/kicad-python SHELL_ONLY=0 REMOVE=0 ASAN=
# The one setting for the stock symbol/footprint/3D/template libraries (baked into the build).
LIB_DATA=${KICAD_LIBRARY_DATA:-/usr/share/kicad-nightly}
usage() { echo "usage: build.sh [--host <ssh host>|local] [--jobs N] [--test t1,t2] [--asan] [--python <bindings>] <source tree> <name> | --shell <name> [command] | --remove <name>" >&2; exit 2; }
while [ $# -gt 0 ]; do case $1 in
  --host) HOST=$2; shift 2;;
  --jobs) JOBS=$2; shift 2;;
  --test) TESTS=$2; shift 2;;
  --python) PYTHON=$(realpath "$2"); shift 2;;
  --shell) SHELL_ONLY=1; shift;;
  --asan) ASAN=1; shift;;
  --remove) REMOVE=1; shift;;
  -h|--help) usage;;
  *) break;;
esac; done
if [ $SHELL_ONLY = 1 ]; then [ $# -ge 1 ] || usage; NAME=$1; shift; CMD=$*; SRC=
elif [ $REMOVE = 1 ]; then [ $# -eq 1 ] || usage; NAME=$1; else [ $# -eq 2 ] || usage; SRC=$(realpath "$1"); NAME=$2; fi
# Apart from the plain build in every place, here and on the host
NAME=$NAME${ASAN:+-asan}
[[ $NAME =~ ^[A-Za-z0-9_][A-Za-z0-9._-]*$ ]] || { echo "bad name: $NAME" >&2; exit 2; }
case $HOST in
  local) Z= H= SLOTS=1 JOBS=${JOBS:-8}; on() { bash -c "$*"; }; ontty() { bash -c "$*"; };;
  *) Z=-z H=$HOST: SLOTS=2 JOBS=${JOBS:-40}; on() { $RSYNC_RSH "$HOST" "$@"; }; ontty() { $RSYNC_RSH -t "$HOST" "$@"; };;
esac
# A lost connection is an error after two minutes, not a hang
export RSYNC_RSH="ssh -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=8"
# The CPUs to use: build/cpus for the host in build/host; here those this shell may use. Empty: all.
CPUS=
if [ $HOST = local ]; then CPUS=$(awk '/^Cpus_allowed_list/ {print $2}' /proc/self/status)
elif [ "$HOST" = "$(cat "$HERE/host" 2>/dev/null)" ]; then CPUS=$(cat "$HERE/cpus" 2>/dev/null || true); fi
R=work/projects/lovely-kicad-agent-build        # relative to $HOME on the build host
DIST=$ROOT/dist/$NAME
if [ $HOST = local ]; then B=${LOCAL_BASE:-$HOME/$R} RP=$B; else B='$HOME/'$R RP=$HOST:$R; fi   # B: path in the host's shell; RP: for rsync
t0=$(date +%s); step() { echo "[$(( $(date +%s) - t0 ))s] $*"; }
# rsync with a one-line summary of what moved
sync() { local o; o=$(rsync -a $Z --info=stats2 "$@") || return; echo "$o" | grep -E "^(Number of regular files transferred|Total transferred file size|Total bytes (sent|received))" | tr '\n' ' '; echo; }

if [ $REMOVE = 1 ]; then   # Everything of the name on the build host.  dist/<name> stays.  Not while it is being built.
  on "cd $B && exec 5>name-$NAME.lock 6>name-$NAME-qa.lock && { flock -n 5 && flock -n 6 || { echo '$NAME is being built' >&2; exit 1; }; } &&
      rm -rf src/$NAME python/$NAME build/$NAME build/$NAME-qa install/$NAME install/$NAME-qa"
  step "removed $NAME from $HOST"; exit
fi

BN=$NAME${TESTS:+-qa}   # QA builds get their own build dir: the options differ
on "mkdir -p $B/{ctl,src,ccache} $B/build/$BN $B/install/$BN"

step "sync ctl"
rsync -a --delete "$HERE/ctl/" "$RP/ctl/"
rsync -a --delete "$ROOT/router/" "$RP/router/"
# The build writes generated files into the source tree, so each name has a private copy.
if [ $SHELL_ONLY = 0 ]; then
  # From here to the end nobody else touches this name: a source that changes under a running compile gives a mixed install.
  # A sign of life every 5 s: without it for two minutes the host lets go of the name.
  coproc HOLD { while kill -0 $$ && echo && sleep 5; do :; done 2>/dev/null | on "$B/ctl/hold.sh $B $NAME"; }
  while read -r line <&"${HOLD[0]}" || { echo "lost the lock on $NAME" >&2; exit 1; }; do
    [ "$line" = locked ] && break; step "$line"
  done
  step "sync source $SRC"
  # What exactly is built, for dist/<name>/SOURCE
  SOURCE=$(git -C "$SRC" log -1 --format='%H %s' && git -C "$SRC" status --short && git -C "$SRC" diff HEAD | sha256sum) || SOURCE="not in git"
  # By content, and a changed file gets the time of the copy: with its own time, a file edited while a build ran would look
  # older than what that build compiled from its previous state, and ninja would skip it.
  sync --checksum --no-times --delete --exclude=.git "$SRC/" "$RP/src/$NAME/"
  # The Python bindings, or those of a branch (--python); the build adds this KiCad's messages (ctl/bindings.py).
  [ -n "$TESTS" ] || { on "mkdir -p $B/python/$NAME"
    sync --delete --exclude='*_pb2*' --exclude=__pycache__ "$PYTHON/"{kipy,tools} "$RP/python/$NAME/"
    PYMNT="-v $B/python/$NAME:/work/python:ro"; }
fi
SRCMNT=$B/src/$NAME

# Image tag follows the Dockerfile; built on first use per host.
TAG=lovely-kicad-build:$(sha256sum "$HERE/ctl/Dockerfile" | cut -c1-12)
on "docker image inspect $TAG >/dev/null 2>&1 || { echo 'building image $TAG'; docker build -t $TAG $B/ctl; }"

RUN="docker run --rm --init ${CPUS:+--cpuset-cpus $CPUS} --user \$(id -u):\$(id -g) -e IMAGE=$TAG -e JOBS=$JOBS -e DIST_PATH=$DIST -e LIB_DATA=$LIB_DATA -e QA_TARGETS=$TESTS -e NAME=$NAME ${ASAN:+-e ASAN=1} ${CCACHE_DISABLE:+-e CCACHE_DISABLE=1} \
  -v $SRCMNT:/work/src -v $B/build/$BN:/work/build -v $B/install/$BN:/work/stage -v $B/ccache:/work/ccache -v $B/ctl:/ctl:ro -v $B/router:/router:ro ${PYMNT:-}"
if [ $SHELL_ONLY = 1 ]; then
  if [ -n "$CMD" ]; then on "$RUN -w /work/build $TAG bash -c '$CMD'"; else ontty "$RUN -it -w /work/build $TAG bash"; fi
  exit
fi

step "build ($HOST, $JOBS jobs)"
# Per host: SLOTS builds at once (remote: 2 x 40 jobs), see ctl/slot.sh.
# --cpu-shares: gives way to other containers and users (1024 each); nice counts only inside the container.
on "SLOTS=$SLOTS $B/ctl/slot.sh $B $NAME $RUN --cpu-shares 512 --name kicad-build-$NAME $TAG nice -n 15 /ctl/in-container.sh"
[ -z "$TESTS" ] || exit 0

step "fetch install"
mkdir -p "$DIST"
sync --delete "$RP/install/$NAME/dist/" "$DIST/"
echo "$SOURCE" > "$DIST/SOURCE"
step "done: $DIST/bin/kicad"
