#!/bin/bash
# many.sh N COMMAND...   runs COMMAND N times at once, for what fails now and then; for RUN= of all.sh. Each one's words are in /logs/run/K.txt,
# and $K in the command is its number. All share one container: tests that give their windows, files or ports a fixed name collide, so repeat those in a loop.
# Ends with the last lines of each, and fails if one of them does.
n=$1; shift
mkdir -p /logs/run
for k in $(seq "$n"); do ( "${@//\$K/$k}" > /logs/run/$k.txt 2>&1; echo "exit $?" >> /logs/run/$k.txt ) & done
wait
bad=0
for k in $(seq "$n"); do echo "== $k"; tail -n 4 /logs/run/$k.txt | cut -c1-300; tail -n 1 /logs/run/$k.txt | grep -qx 'exit 0' || bad=1; done
exit $bad
