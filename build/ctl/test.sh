#!/bin/bash
# test.sh BASE ID IMAGE PARTS DOCKER-ARGS...: a round of tests of agent-loop/all.sh, each part in a container of its own.
# It lies in the round's directory, as other versions of it may run beside it, for other trees.
# PARTS: a file of lines "SUITE PART COMMAND", BASE/test/runs/ID/ the round's directory. Prints a line for each part as it
# ends: pass|FAIL SUITE PART START END LAST-LINE-OF-ITS-LOG; logs in runs/ID/logs/SUITE/PART.log, its files in .../PART/, what it
# left in /tmp in .../PART/tmp/.
# The round takes a build slot (slot.sh): its parts use at most 40 CPUs of $CPUS (default all), as a build does,
# or half of one, if they are ten at most. all.sh sends a
# line every 5 s: without one for two minutes (a lost connection), or when all.sh goes away, the round ends and its containers
# are removed.
set -u
B=$1 ID=$2 IMAGE=$3 PARTS=$4; shift 4
RUN=$B/test/runs/$ID CTL=$(dirname "$0") CPUS=${CPUS:-0-$(($(nproc --all) - 1))}
AT_ONCE=20 CPUS_EACH=2 HALF=   # parts at a time, CPUs of each: 40
[ "$(wc -l < "$PARTS")" -gt 10 ] || AT_ONCE=10 HALF=1   # a small round is content with half a slot

if [ "${IN_SLOT:-}" != 1 ]; then
  exec 7>"$RUN/lock"; flock 7   # the round is alive while this is held
  # Left by rounds that are gone (a lost connection, a reboot): their containers, and their directories after a day
  for c in $(docker ps -a --format '{{.Names}}' --filter name=^kicad-test-); do
    id=${c#kicad-test-}; id=${id%%_*}
    { [ ! -d "$B/test/runs/$id" ] || flock -n "$B/test/runs/$id/lock" true; } && docker rm -f "$c" >/dev/null
  done
  for d in $(find "$B/test/runs" -mindepth 1 -maxdepth 1 -mmin +1440); do flock -n "$d/lock" true && rm -rf "$d"; done
  find "$B/test/store" -mindepth 1 -maxdepth 1 -mtime +7 -exec rm -rf {} +   # all.sh touches what a round uses
  docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "building image $IMAGE"; docker build -q -t "$IMAGE" -f "$CTL/Dockerfile.test" "$CTL" >/dev/null; } || exit 1
  exec 3<&0   # a job in the background would read /dev/null
  { trap '' TERM; while read -r -t 120 -u 3 _; do :; done
    kill -TERM 0   # this round's processes; this one ignores it
    docker ps -aq --filter "name=^kicad-test-${ID}_" | xargs -r docker rm -f >/dev/null
    rm -f "$B/waiter-test-$ID"; } &
  watch=$!
  IN_SLOT=1 HALF=$HALF CPUS=$CPUS SLOTS=2 "$CTL/slot.sh" "$B" "test-$ID" "$0" "$B" "$ID" "$IMAGE" "$PARTS" "$@" < /dev/null; r=$?
  kill -KILL $watch; exit $r
fi

part() {   # SUITE PART CPUS COMMAND
  local d=$RUN/logs/$1/$2 t=$(date +%s); mkdir -p "$d/tmp"
  docker run --rm --init --name "kicad-test-${ID}_$1_$2" --cpuset-cpus "$3" "${docker_args[@]}" -v "$d:/logs" -v "$d/tmp:/tmp" "$IMAGE" \
    bash -c "mkdir -p \$HOME && cd /r && $4" > "$d.log" 2>&1 < /dev/null
  local r=$?
  [ $r != 0 ] || rm -rf "$d/tmp"   # what a failed one left, for all.sh to fetch
  echo "$1/$2 $(( $(date +%s) - t ))" >> "$B/test/times"
  echo "$([ $r = 0 ] && echo pass || echo FAIL) $1 $2 $t $(date +%s) $(grep -v '^left in ' "$d.log" | tail -n 1 | cut -c 1-120)"
}
docker_args=("$@"); touch "$B/test/times"
# Each part at a time has CPUs of its own, of the slot's share: a limit by time (--cpus) stalls KiCad, which starts as many
# threads as it sees CPUs
cpus=(); for r in ${CPUS//,/ }; do cpus+=($(seq ${r%-*} ${r#*-})); done
group=() pid=()
for ((g = 0; g < AT_ONCE; g++)); do
  group[g]=$(for ((i = 0; i < CPUS_EACH; i++)); do echo ${cpus[(SLOT * 40 + PART * 20 + g * CPUS_EACH + i) % ${#cpus[@]}]}; done | paste -sd ,)
done
free() { for g in "${!group[@]}"; do [ -n "${pid[g]:-}" ] && kill -0 "${pid[g]}" 2>/dev/null || { echo $g; return; }; done; return 1; }
# The longest first, by their last time; new ones count as long
while read -r suite name command; do
  until g=$(free); do wait -n; done
  part "$suite" "$name" "${group[g]}" "$command" & pid[g]=$!
done < <(awk 'FILENAME == ARGV[1] { t[$1] = $2; next } { print (($1 "/" $2) in t ? t[$1 "/" $2] : 100000), $0 }' "$B/test/times" "$PARTS" |
         sort -k1,1nr | cut -d ' ' -f 2-)
wait
