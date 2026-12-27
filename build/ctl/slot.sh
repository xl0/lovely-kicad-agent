#!/bin/bash
# slot.sh BASE NAME cmd... : run cmd once a job slot is free. SLOTS slots per host (remote: 2 x 40 jobs). With HALF=1 half of one is
# enough. cmd gets SLOT and PART, the half (0 or 1).
# The caller holds NAME (hold.sh), which stops this if build.sh goes away.
B=$1 N=$2; shift 2
echo $$ > "$B/waiter-$N"
exec 9>"$B/queue"   # only its holder looks for a slot: first come, first served
flock -n 9 || { echo "waiting in the queue"; flock 9; }
msg=0
while :; do
  for s in $(seq 0 $((SLOTS - 1))); do
    exec 6>"$B/slot$s" 8>"$B/slot$s.b"
    if [ "${HALF:-}" = 1 ]; then
      flock -n 8 && { part=1; exec 6>&-; break 2; }
      flock -n 6 && { part=0; exec 8>&-; break 2; }
    else
      flock -n 6 && flock -n 8 && { part=0; break 2; }
    fi
    exec 6>&- 8>&-
  done
  [ $msg = 1 ] || echo "all $SLOTS build slots busy; next in line"; msg=1
  sleep 1
done
exec 9>&-
echo "got ${HALF:+half of }slot $s"
SLOT=$s PART=$part "$@"
r=$?
rm -f "$B/waiter-$N"
exit $r
