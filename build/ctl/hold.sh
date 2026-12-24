#!/bin/bash
# hold.sh BASE NAME: holds everything of NAME (source copy, both build dirs, install) until stdin closes, that is until
# build.sh is through, however it ends. Prints "locked" once it has it. An interrupted build is stopped here too.
B=$1 N=$2
exec 5>"$B/name-$N.lock" 6>"$B/name-$N-qa.lock"
flock -n 5 && flock -n 6 || { echo "waiting: another build of $N"; flock 5; flock 6; }
rm -f "$B/waiter-$N"
echo locked
cat >/dev/null
[ ! -f "$B/waiter-$N" ] || kill "$(cat "$B/waiter-$N")" 2>/dev/null
docker rm -f "kicad-build-$N" >/dev/null 2>&1
rm -f "$B/waiter-$N"
