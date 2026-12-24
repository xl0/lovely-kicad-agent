#!/bin/bash
# slot.sh BASE NAME cmd... : run cmd once NAME has no other build and a job slot is free.
# SLOTS slots per host (remote: 2 x 40 jobs). The shared lock on BASE/lock keeps a still-running
# old-style build (exclusive lock, 80 jobs) from overlapping with slot builds.
B=$1 N=$2; shift 2
exec 7>"$B/name-$N.lock"
flock -n 7 || { echo "waiting: another build of $N"; flock 7; }
exec 9>"$B/lock"
msg=0
while :; do
  for s in $(seq 0 $((SLOTS - 1))); do exec 8>"$B/slot$s"; flock -n 8 && break 2; done
  [ $msg = 1 ] || echo "all $SLOTS build slots busy; waiting"; msg=1
  sleep 3
done
flock -s 9
echo "got slot $s"
"$@"
