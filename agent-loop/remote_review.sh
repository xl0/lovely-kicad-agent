#!/bin/bash
# What can be computed for the review of a board, on the build host, of a public repository.
#   agent-loop/remote_review.sh URL COMMIT FOLDER OUT [--drops FILE]
# URL: https://..., public; COMMIT: a whole hash or a branch; FOLDER: the one with the .kicad_pro, from the repository's top; OUT: a new directory here.
# FILE: a line for each `kp drop`: NET --source PAD --load PAD=AMPS ...   # what is wanted, as < 50 mV
# OUT/index.md is the first to read. README.md has the rest. SKILLS=<tree-ish>: other skills than master's. REVIEW_CPUS: the host's CPUs (16 at most).
# Ends with 0 if every step ran, 1 if one failed, 2 if nothing was computed.
set -u
[ $# -ge 4 ] || { sed -n '2,7s/^# \?//p' "$0" >&2; exit 2; }
url=$1 commit=$2 folder=${3%/} out=$4; shift 4; drops=/dev/null
while [ $# -gt 0 ]; do case $1 in --drops) drops=$2; shift 2;; *) echo "unknown: $1" >&2; exit 2;; esac; done
no() { echo "remote_review: $*" >&2; exit 2; }
[[ $url =~ ^https://[A-Za-z0-9./_-]+$ ]] || no "a public https address, without a name or password in it: $url"
[[ $commit =~ ^[A-Za-z0-9][A-Za-z0-9./_-]*$ ]] || no "no hash or branch: $commit"
[[ $folder =~ ^[A-Za-z0-9_][A-Za-z0-9./_-]*$ && ! $folder =~ (^|/)\.\.(/|$) ]] || no "a folder from the repository's top, of letters, digits, ./_-: $folder"
[ -r "$drops" ] || no "no file $drops"
[ ! -e "$out" ] || [ -z "$(ls -A "$out")" ] || no "$out is there already"
root=$(cd "$(dirname "$0")/.." && pwd); main=$(dirname "$(git -C "$root" rev-parse --path-format=absolute --git-common-dir)")
[ -f "$main/build/host" ] || no "no build/host: this runs on the build host only"
mkdir -p "$out" && out=$(realpath "$out") || exit 2

host=$(cat "$main/build/host") R=work/projects/lovely-kicad-agent-build id=$(date +%s)-$$; B="\$HOME/$R"
ssh="ssh -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=8"; export RSYNC_RSH=$ssh
lost() { echo "lost the server: $*" >&2; exit 2; }
# 16 CPUs behind those that the two slots for tests take (test.sh: 80 of the ones allowed)
cpus=${REVIEW_CPUS:-$(python3 -c '
import sys
some = [c for r in sys.argv[1].split(",") for a, _, b in [r.partition("-")] for c in range(int(a), int(b or a) + 1)]
print(",".join(map(str, some[80:96] or some[-16:])))' "$(cat "$main/build/cpus" 2>/dev/null || echo 0-15)")}
tree=$(mktemp -d); trap 'rm -rf "$tree"' EXIT
skills=${SKILLS:-master}
git -C "$root" archive "$skills" skills | tar -x -C "$tree" || exit 2
mkdir -p "$tree/agent-loop" "$tree"/skills/{kicad,kicad-physics}/.venv && cp -p "$root/agent-loop/review_steps.py" "$tree/agent-loop/"
. "$root/agent-loop/store.sh"
build=$main/dist/lovely-kicad
prefix=$(sed 's:/*$::' "$build/.prefix") venv=$main/skills/kicad/.venv libraries=${KICAD_LIBRARY_DATA:-/usr/share/kicad-nightly}
uv=$(dirname "$(dirname "$(readlink "$venv/bin/python")")")
put /r rtree "$tree"; put /r/skills/kicad/.venv venv "$venv"; put "$uv" python "$(realpath "$uv")"
put /r/skills/kicad-physics/.venv pvenv "$main/skills/kicad-physics/.venv"
put "$prefix" build "$build"; put "$libraries" libraries "$libraries"
tag=lovely-kicad-test:$(sha256sum "$root/build/ctl/Dockerfile.test" | cut -c 1-12)
says=$(git -C "$root" rev-parse --short "$skills")
args=(--shm-size 1g -e HOME=/tmp/home -e LANG=C.UTF-8 -e KICAD_AGENT_PREFIX="$prefix" -e REVIEW_SKILLS="$says" "${mounts[@]}")
$ssh "$host" "mkdir -p $B/review/$id" && rsync -a "$root/build/ctl/" "$host:$R/review/$id/ctl/" && cat "$drops" | $ssh "$host" "cat > $B/review/$id/drops.txt" || lost "sending the task"
clean() { rm -rf "$tree"; $ssh "$host" "sleep 1; rm -rf $B/review/$id" 2>/dev/null; }
line=; trap clean EXIT; trap '[ -z "$line" ] || kill $line; exit 130' INT TERM   # without the line the host cleans up too
# A sign of life every 5 s: without it the host ends the round and removes what it made (build/ctl/review.sh)
while echo && sleep 5; do :; done 2>/dev/null |
  $ssh "$host" "cd $S && touch ${used[*]} && $B/review/$id/ctl/review.sh $B $id $tag $cpus $url $commit $folder ${args[*]}" &
line=$!; wait $line; r=$?   # in the background, so that a signal is heard at once
rsync -az "$host:$R/review/$id/out/" "$out/" || lost "fetching the results"
if [ -f "$out/index.md" ]; then
  echo; sed -n '1,/^- Repository/p' "$out/index.md"; echo "$out/index.md   ($SECONDS s in all)"
  [ "$r" = 0 ] || r=1
else
  echo "nothing was computed (exit $r); $out/log" >&2; r=2
fi
exit $r
