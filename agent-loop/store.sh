# Sourced by all.sh and remote_review.sh: what a round on the build host needs, in the host's store under names by its files' sizes and times. Sent only
# when changed, and then only what changed; compared by contents (-c), as relocating a build keeps the size and time of its files.
# Before: host, ssh, R (the folder there, from the home directory), B (the same for a shell there), id (of the round), lost() for a line that is gone.
# After: `put` fills mounts (arguments for docker) and used (names in $S, to be touched there: test.sh removes what nobody used for a week).
store=$($ssh "$host" "mkdir -p $B/test/store && ls -t $B/test/store") || lost "no answer"
S=$B/test/store mounts=() used=()
put() {   # WHERE KIND DIR [PATH...]: DIR, or the PATHs in it, mounted at WHERE; a single file as that file
  local where=$1 kind=$2 dir=$3; shift 3; local paths=("${@:-.}")
  local name=$kind-$(cd "$dir" && find "${paths[@]}" -name __pycache__ -prune -o ! -type d -printf '%p %s %T@ %l\n' | sort | sha256sum | cut -c 1-16)
  if ! grep -qx "$name" <<<"$store"; then
    local last=$(grep -m 1 "^$kind-" <<<"$store")
    echo "sending $kind: $dir $*" >&2
    rsync -azcR --delete --exclude=__pycache__ ${last:+--link-dest=../$last} "${paths[@]/#/$dir/./}" "$host:$R/test/store/.$id-$name/" &&
      $ssh "$host" "cd $B/test/store && { mv -T .$id-$name $name 2>/dev/null || rm -rf .$id-$name; }" || lost "sending $kind"
    store=$name$'\n'$store
  fi
  used+=("$name"); mounts+=("-v $S/$name$([ -f "$dir/${1:-}" ] && echo "/$1"):$where:ro")
}
