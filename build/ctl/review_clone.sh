#!/bin/bash
# review_clone.sh URL COMMIT FOLDER, in the container of review.sh that has a network: only that folder of a public repository, into /clone/tree, and in
# /clone/said the commit, its date and its title. No credentials, no hooks, no filters, no submodules; symbolic links become plain text files.
set -eu
export HOME=/tmp GIT_TERMINAL_PROMPT=0 GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_LFS_SKIP_SMUDGE=1 GIT_SSL_CAINFO=/ca.crt
g() {
  git -C /clone/tree -c core.hooksPath=/dev/null -c core.symlinks=false -c core.fsmonitor=false -c credential.helper= \
    -c protocol.allow=never -c protocol.https.allow=always "$@"
}
mkdir /clone/tree
g init -q
g remote add origin "$1"
g config remote.origin.promisor true
g config remote.origin.partialclonefilter blob:none
g fetch -q --depth 1 --filter=blob:none origin "$2"
[ "$(g cat-file -t "FETCH_HEAD:$3" 2>/dev/null)" = tree ] || { echo "no folder $3 at $2 of $1"; exit 1; }
g sparse-checkout set --no-cone "/$3/"
g checkout -q --detach FETCH_HEAD
g log -1 --format='%H%n%cI%n%s' > /clone/said
