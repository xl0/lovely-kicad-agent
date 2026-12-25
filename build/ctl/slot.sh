#!/bin/bash
# slot.sh BASE NAME cmd... : run cmd once a job slot is free. SLOTS slots per host (remote: 2 x 40 jobs).
# The caller holds NAME (hold.sh), which stops this if build.sh goes away.
B=$1 N=$2; shift 2
echo $$ > "$B/waiter-$N"
exec 9>"$B/queue"   # only its holder looks for a slot: first come, first served
flock -n 9 || { echo "waiting in the queue"; flock 9; }
msg=0
while :; do
  for s in $(seq 0 $((SLOTS - 1))); do exec 8>"$B/slot$s"; flock -n 8 && break 2; done
  [ $msg = 1 ] || echo "all $SLOTS build slots busy; next in line"; msg=1
  sleep 1
done
exec 9>&-
echo "got slot $s"
SLOT=$s "$@"
r=$?
rm -f "$B/waiter-$N"
exit $r
