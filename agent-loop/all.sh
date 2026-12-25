#!/bin/bash
# Everything that tries out a built KiCad, before a merged branch is published: safety checks, an agent beside a person,
# files that change under it, /ide, the skill.
#   agent-loop/all.sh BUILD SOURCE [LOGS] [SUITE...]      dist/next and the tree it was built from; about 20 minutes
# The tests are those of the last commit: agents add checks to the working copy for what their own builds have and this one has not.
# Works on a copy of the build, so that the next one may replace it. Logs in LOGS (default: a new directory). Three suites at a time;
# ends with 1 if one failed. SUITE: only these of check, skill, edits, edits-window, ide, live, files.
set -u
root=$(cd "$(dirname "$0")/.." && pwd); build=$(realpath "$1") source=$(realpath "$2"); logs=${3:-$(mktemp -d)}; only=" ${*:4} "
mkdir -p "$logs"; logs=$(realpath "$logs"); copy=$root/dist/$(basename "$build")-test-$$; python=$root/skills/kicad/.venv/bin/python
tests=$(mktemp -d); trap 'rm -rf "$copy" "$tests"' EXIT
git -C "$root" archive HEAD | tar -x -C "$tests" && ln -s "$root"/{dist,kicad,kicad-python} "$tests" && ln -s "$root/skills/kicad/.venv" "$tests/skills/kicad/" || exit 1
cp -a --reflink=auto "$build" "$copy" && python3 "$root/build/ctl/finish.py" relocate "$copy" "$copy" > /dev/null || exit 1
echo "logs: $logs, tests of $(git -C "$root" log -1 --format='%h %s')"
suite() {   # NAME COMMAND...
  local name=$1 t=$SECONDS; shift
  [[ $only = "  " || $only = *" $name "* ]] || return 0
  "$@" > "$logs/$name.log" 2>&1; local r=$?
  echo "$([ $r = 0 ] && echo pass || echo FAIL)  $name  $((SECONDS - t)) s  $(tail -n 1 "$logs/$name.log" | cut -c 1-120)"
  [ $r = 0 ] || touch "$logs/failed"
}
rm -f "$logs/failed"; cd "$tests"; export KICAD_AGENT_PREFIX=$copy
{ suite check agent-loop/kicad/check.py --build "$copy" --jobs 2
  suite skill agent-loop/test_skill.py --out "$logs/skill"; } &
{ suite edits $python agent-loop/kicad/transactions.py
  suite edits-window $python agent-loop/kicad/transactions.py windows; } &
{ suite ide $python agent-loop/ide_client_test.py "$copy" "$source/demos/pic_programmer/pic_programmer.kicad_pro" --source "$source"
  suite live $python agent-loop/live_test.py "$copy" --source "$source"
  # The short ones and those that lost something once; README.md has the whole
  suite files bash -c '"$0" agent-loop/files_test.py "$1" --source "$2" --jobs 4 --only "$3" && agent-loop/files/random_runs.py "$1" --runs 4 --kicads 4' \
    $python "$copy" "$source" reload,keepproject,conflict,protected,autosave,close,convert,groups,boardsettings,leftover,older_copy,kill,revert,openeditor,openeditor_untitled,openeditor_closing,openeditor_repaired,openeditor_progress,openeditor_sheets,openeditor_old,openeditor_graphics; } &
wait
[ ! -e "$logs/failed" ]
