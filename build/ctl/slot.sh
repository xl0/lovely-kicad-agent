#!/bin/bash
# slot.sh BASE NAME cmd... : run cmd once a job slot is free. SLOTS slots per host (remote: 2 x 40 jobs). With HALF=1 half of one is
# enough. cmd gets SLOT and PART, the half (0 or 1).
# Two queues, so that small ones need not wait behind one that needs a whole slot, and none for ever: the last slot goes to halves first,
# the others to whole ones first; each takes of the other's what nobody there waits for.
# The caller holds NAME (hold.sh), which stops this if build.sh goes away.
B=$1 N=$2; shift 2
echo $$ > "$B/waiter-$N"
own=queue other=queue.b last=$((SLOTS - 1))
[ "${HALF:-}" != 1 ] || { own=queue.b other=queue; }
exec 9>"$B/$own"   # only its holder looks for a slot: first come, first served
flock -n 9 || { echo "waiting in the queue"; flock 9; }
others_wait() { ! flock -n "$B/$other" true; }
take() {   # SLOT: whether it, or a half of it, is ours now (the locks stay open: 6 and 8)
  exec 6>"$B/slot$1" 8>"$B/slot$1.b"
  if [ "${HALF:-}" = 1 ]; then
    flock -n 8 && { part=1; exec 6>&-; return 0; }
    flock -n 6 && { part=0; exec 8>&-; return 0; }
  else
    flock -n 6 && flock -n 8 && { part=0; return 0; }
  fi
  exec 6>&- 8>&-; return 1
}
msg=0
while :; do
  if [ "${HALF:-}" = 1 ]; then
    take $last && { s=$last; break; }
    for ((s = 0; s < last; s++)); do ! others_wait && take $s && break 2; done
  else
    for ((s = 0; s < last; s++)); do take $s && break 2; done
    s=$last
    { [ $last = 0 ] || ! others_wait; } && take $last && break
  fi
  [ $msg = 1 ] || echo "all $SLOTS build slots busy; next in line"; msg=1
  sleep 1
done
exec 9>&-
echo "got ${HALF:+half of }slot $s"
SLOT=$s PART=$part "$@"
r=$?
rm -f "$B/waiter-$N"
exit $r
