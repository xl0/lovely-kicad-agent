#!/bin/bash
# Runs a command when no KiCad without a window runs on this machine, so that several agents use one at a time.
#   agent-loop/one_kicad.sh [-t MINUTES] COMMAND...      e.g. one_kicad.sh bash -c 'kc -p P start; kc -p P drc; kc -p P stop'
# It waits (at most MINUTES, default 60; then it ends with 75 and COMMAND has not run), tells on stderr whom for, and keeps its turn until COMMAND
# has ended: those who use this script queue at a lock, the KiCads of the others are waited for. Of KiCads that COMMAND started and left behind it
# ends those, and only those: they carry its mark in their environment. A person's KiCad with a window is no matter to it.
set -u
minutes=60
[ "${1:-}" = -t ] && { minutes=$2; shift 2; }
[ $# -gt 0 ] || { sed -n '2,6s/^# \?//p' "$0" >&2; exit 2; }
running() { pgrep -u "$(id -u)" -f '[k]icad-cli api-server'; }
end=$((SECONDS + minutes * 60)) told=-60
late() { echo "one_kicad: another KiCad is still at work after $minutes min, not run: $*" >&2; exit 75; }
exec 9> "/tmp/one-kicad-$(id -u).lock"
flock -n 9 || { echo "one_kicad: waiting for another that waits or works" >&2; flock -w $((minutes * 60)) 9 || late "$@"; }
while others=$(running); do
  [ $SECONDS -lt $end ] || late "$@"
  if [ $((SECONDS - told)) -ge 60 ]; then
    told=$SECONDS; echo "one_kicad: waiting for" >&2
    ps -o pid=,etime=,args= -p "${others//$'\n'/,}" | sed 's/^/  /; s/[^ ]*kicad-cli api-server //' >&2
  fi
  sleep 2
done
mark=ONE_KICAD=$$-$(date +%s)
left() { for p in $(running); do grep -qzxF "$mark" "/proc/$p/environ" 2>/dev/null && echo "$p"; done; }
tidy() {
  for p in $(left); do echo "one_kicad: ending the KiCad that was left behind, $p" >&2; kill "$p"; done
  for _ in $(seq 50); do [ -z "$(left)" ] && return; sleep 0.2; done
  for p in $(left); do kill -9 "$p"; done
}
trap tidy EXIT
env "$mark" "$@" 9>&- &     # in the background, so that a signal is heard at once; the lock is not for its KiCad to keep
command=$!; trap 'kill $command 2>/dev/null; exit 130' INT TERM
wait $command
