#!/bin/bash
# review.sh BASE ID IMAGE CPUS URL COMMIT FOLDER DOCKER-ARGS...: the host's part of agent-loop/remote_review.sh, one review at a time.
# BASE/review/ID/ is the round's directory: ctl/ (this), drops.txt, and out/, which goes back. A public repository is cloned in one container, with a
# network and nothing of this machine; what is computed runs in another, without a network, on the one folder. Nothing of the clone is ever run.
# remote_review.sh sends a line every 5 s: without one for two minutes, or when it goes away, containers and clone are removed.
set -u
B=$1 ID=$2 IMAGE=$3 CPUS=$4 URL=$5 COMMIT=$6 FOLDER=$7; shift 7
RUN=$B/review/$ID CTL=$(dirname "$0") me=$(id -u):$(id -g)
exec 7>"$RUN/lock"; flock 7   # the round is alive while this is held
gone() { docker ps -aq --filter "name=^kicad-review-$1" | xargs -r docker rm -f >/dev/null 2>&1; }
# Left by rounds that are gone (a lost connection, a reboot)
for d in "$B"/review/*/; do
  id=$(basename "$d"); [ "$id" != "$ID" ] || continue
  # without a lock it is just being made, or was never finished
  if [ -e "$d/lock" ]; then flock -n "$d/lock" true || continue; else [ -n "$(find "$d" -maxdepth 0 -mmin +60)" ] || continue; fi
  gone "$id-"; rm -rf "$d"
done
trap 'gone "$ID-"; rm -rf "$RUN/clone" "$RUN/project"' EXIT
trap 'exit 130' INT TERM HUP
exec 3<&0   # a job in the background would read /dev/null
{ exec 7>&-; while read -r -t 120 -u 3 _; do :; done; kill -TERM $$; sleep 5; gone "$ID-"; rm -rf "$RUN"; } &
watch=$!
exec 9>"$B/review/one"
flock -n 9 || { echo "waiting for another review"; until flock -w 2 9; do :; done; }
docker image inspect "$IMAGE" >/dev/null 2>&1 ||
  { echo "building image $IMAGE"; docker build -q -t "$IMAGE" -f "$CTL/Dockerfile.test" "$CTL" >/dev/null; } || exit 1

mkdir -p "$RUN"/{clone,project,out/log}
t=$(date +%s)
docker run --rm --init --name "kicad-review-$ID-clone" --user "$me" --cpus 2 --memory 4g --cap-drop ALL --security-opt no-new-privileges \
  -v "$RUN/clone:/clone" -v "$CTL/review_clone.sh:/clone.sh:ro" -v /etc/ssl/certs/ca-certificates.crt:/ca.crt:ro "$IMAGE" timeout 600 bash /clone.sh "$URL" "$COMMIT" "$FOLDER" \
  > "$RUN/out/log/clone.log" 2>&1 < /dev/null 7>&- 9>&- &
wait $! || { echo "FAILED clone: $(tail -n 1 "$RUN/out/log/clone.log")"; kill $watch; exit 1; }
mv "$RUN/clone/said" "$RUN/commit" && mkdir -p "$RUN/project/$FOLDER" && rmdir "$RUN/project/$FOLDER" &&
  mv "$RUN/clone/tree/$FOLDER" "$RUN/project/$FOLDER" && rm -rf "$RUN/clone" || { kill $watch; exit 1; }
echo "cloned in $(($(date +%s) - t)) s"
docker run --rm --init --name "kicad-review-$ID-steps" --network none --user "$me" --cpuset-cpus "$CPUS" --memory 96g \
  --cap-drop ALL --security-opt no-new-privileges "$@" -e REVIEW_URL="$URL" -e REVIEW_FOLDER="$FOLDER" \
  -v "$RUN/project:/project:ro" -v "$RUN/out:/out" -v "$RUN/drops.txt:/drops.txt:ro" -v "$RUN/commit:/commit:ro" "$IMAGE" \
  bash -c 'mkdir -p $HOME && exec python3 -I /r/agent-loop/review_steps.py' < /dev/null 7>&- 9>&- &
wait $!; r=$?
kill $watch
exit $r
