#!/bin/bash
# Everything that tries out a built KiCad, before a merged branch is published: safety checks, an agent beside a person,
# files that change under it, /ide, the skill.
#   agent-loop/all.sh [--here] BUILD SOURCE [LOGS] [SUITE...]      dist/lovely-kicad and the tree it was built from
# The tests are those of the last commit: agents add checks to the working copy for what their own builds have and this one has not.
# TREE=<tree-ish>: those of another tree, as `git write-tree` with a scratch index makes of a working copy (nothing committed).
# Logs in LOGS (default: a new directory); ends with 1 if one failed. SUITE: only these of check, skill, edits, edits-window, ide,
# live, files, physics, parts, review, place, route, sheets.
# With build/host: on that host, each check, scenario or test in a container of its own, 4 to 10 minutes, more while two builds
# run there (build/README.md).
# --here, or without build/host: here, on a copy of the build, so that the next one may replace it; three suites at a time,
# about 20 minutes.
set -u
root=$(cd "$(dirname "$0")/.." && pwd)
# What git does not have (Python environments, KiCad's trees, the server's name) is in the main folder, also for a worktree
main=$(dirname "$(git -C "$root" rev-parse --path-format=absolute --git-common-dir)"); here=0; [ "${1:-}" = --here ] && { here=1; shift; }; [ -f "$main/build/host" ] || here=1
build=$(realpath "$1") source=$(realpath "$2"); logs=${3:-$(mktemp -d)}; only=" ${*:4} "
mkdir -p "$logs"; logs=$(realpath "$logs"); python=$main/skills/kicad/.venv/bin/python
# The short ones and those that lost something once; README.md has the whole
files=reload,keepproject,conflict,protected,autosave,close,convert,groups,boardsettings,leftover,older_copy,kill,revert,openeditor,openeditor_untitled,openeditor_closing,openeditor_repaired,openeditor_progress,openeditor_sheets,openeditor_old,openeditor_graphics
tests=$(mktemp -d); trap 'rm -rf "$tests" "$tests.parts"' EXIT
git -C "$root" archive "${TREE:-HEAD}" | tar -x -C "$tests" || exit 1
echo "logs: $logs, tests of ${TREE:-$(git -C "$root" log -1 --format='%h %s')}"
rm -f "$logs/failed"

if [ $here = 0 ]; then
  host=$(cat "$main/build/host") cpus=$(cat "$main/build/cpus" 2>/dev/null) R=work/projects/lovely-kicad-agent-build id=$(date +%s)-$$
  B="\$HOME/$R" ssh="ssh -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=8"; export RSYNC_RSH=$ssh
  lost() { echo "lost the server: $*" >&2; exit 1; }
  # What the tests need, in the host's store under names by their files' sizes and times: sent only when changed, and then only what changed;
  # compared by contents (-c), as relocating a build keeps the size and time of its files
  store=$($ssh "$host" "mkdir -p $B/test/store $B/test/runs/$id && ls -t $B/test/store") || lost "no answer"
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
  mkdir -p "$tests"/{skills/kicad/.venv,skills/kicad-physics/.venv,kicad,kicad-python}   # where the others are mounted
  prefix=$(sed 's:/*$::' "$build/.prefix") venv=$main/skills/kicad/.venv claude=$(realpath "$(command -v claude)")
  uv=$(dirname "$(dirname "$(readlink "$venv/bin/python")")") libraries=${KICAD_LIBRARY_DATA:-/usr/share/kicad-nightly}
  put /r tests "$tests"; put /r/skills/kicad/.venv venv "$venv"; put "$uv" python "$(realpath "$uv")"
  put /r/skills/kicad-physics/.venv pvenv "$main/skills/kicad-physics/.venv"   # its Python is the same uv one
  tree=(demos qa/data api/proto pcbnew/pcb_io/kicad_sexpr eeschema/sch_io/kicad_sexpr)   # the last two for check every-item-everything
  put /r/kicad tree "$main/kicad" "${tree[@]}"; put /src tree "$source" "${tree[@]}"
  put /r/kicad-python kipy "$main/kicad-python" kipy; put "$prefix" build "$build"; put "$libraries" libraries "$libraries"
  put /usr/local/bin/claude claude "$(dirname "$claude")" "$(basename "$claude")"   # for ide; its API is a mock
  args=(--shm-size 1g --user '$(id -u):$(id -g)' -e HOME=/tmp/home -e LANG=C.UTF-8 -e PYTHONPYCACHEPREFIX=/dev/shm/pyc  # all it runs lies read-only: else each `kc` compiles its modules, 0.5 s
    -e KICAD_AGENT_PREFIX=$prefix -e build=$prefix -e source=/src -e logs=/logs -e python=/r/skills/kicad/.venv/bin/python "${mounts[@]}")
  # A part for each check, test or scenario; those of which one's name is in another's go together, as --only takes parts of names
  python3 -I - "$tests" "$files" "$only" "$main/kicad/demos" > "$tests.parts" <<'EOF' || exit 1
import ast, glob, re, shlex, sys
tests, files, only, demos = sys.argv[1], sys.argv[2].split(','), sys.argv[3].split(), sys.argv[4]

def names(path, variable):
    """the keys of a dict, or the functions named in it"""
    body = ast.parse(open(f'{tests}/{path}').read()).body
    value = next(n.value for n in body if isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == variable for t in n.targets))
    if isinstance(value, ast.Dict):
        return [k.value for k in value.keys]
    functions = {f.name for f in body if isinstance(f, ast.FunctionDef)}
    return list(dict.fromkeys(n.id for n in ast.walk(value) if isinstance(n, ast.Name) and n.id in functions))

def choices(path):
    """those of its --only"""
    call = next(n for n in ast.walk(ast.parse(open(f'{tests}/{path}').read()))
                if isinstance(n, ast.Call) and n.args and getattr(n.args[0], 'value', None) == '--only')
    return ast.literal_eval(next(k.value for k in call.keywords if k.arg == 'choices'))

def literal(path, variable):
    """the value of a module-level assignment"""
    body = ast.parse(open(f'{tests}/{path}').read()).body
    return ast.literal_eval(next(n.value for n in body if isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == variable for t in n.targets)))

def together(found):
    groups = []
    for n in found:
        joined = [g for g in groups if any(a in n or n in a for a in g)]
        groups = [g for g in groups if g not in joined] + [sum(joined, []) + [n]]
    return groups

parts = {
    'check': [(g[0], f'agent-loop/kicad/check.py --build "$build" --jobs 3 --only {" ".join(g)}')
              for g in together(names('agent-loop/kicad/check.py', 'CHECKS'))],
    'skill': [(k, f'agent-loop/test_skill.py --{k} --out "$logs"') for k in ('gui', 'headless')]
             + [('room', '$python agent-loop/routing/test_room.py --jobs 1 --tracks 150 --free 50 --upset 15 --places 12 --show --boards stickhub/StickHub cm5_minima/CM5_MINIMA_3'),
                ('router', '$python agent-loop/routing/test_router.py')]
             + [(f'fills-{k}', f'KICAD_DEMOS=/r/kicad/demos python3 agent-loop/test_fills.py {k} --seeds 1:2') for k in ('headless', 'window', 'random')],
    # loads: a part for each demo it takes
    'edits': [(n, f'agent-loop/kicad/transactions.py {n}') for n in names('agent-loop/kicad/transactions.py', 'CHECKS') if n != 'loads']
             + [('loads-' + re.sub(r'[^\w.-]', '_', p.split('/')[-1][:-10]), f'agent-loop/kicad/transactions.py loads --project /r/kicad/demos/{shlex.quote(p)}')
                for p in sorted(glob.glob('**/*.kicad_pro', root_dir=demos, recursive=True)) if glob.glob(f'{demos}/{glob.escape(p[:-3])}[ps]c[bh]')],
    'edits-window': [(n, f'agent-loop/kicad/transactions.py {n}') for n in names('agent-loop/kicad/transactions_window.py', 'CHECKS')],
    'ide': [(n, f'$python agent-loop/ide_client_test.py "$build" "$source/demos/pic_programmer/pic_programmer.kicad_pro" --source "$source" --only {n}')
            for n in choices('agent-loop/ide_client_test.py')],
    # --keep: a part's /tmp comes back if it failed (test.sh)
    'live': [(g[0], f'$python agent-loop/live_test.py "$build" --source "$source" --keep --only {",".join(g)}')
             for g in together(names('agent-loop/live_test.py', 'TESTS'))],
    'files': [(n, f'$python agent-loop/files_test.py "$build" --source "$source" --jobs 1 --keep --only {n}') for n in files]
             + [(f'random{s}', f'agent-loop/files/random_runs.py "$build" --seed {s} --runs 1') for s in range(1, 5)],
    # kicad-physics: its known answers in parts, and both commands through kc on a demo
    'physics': [(n.replace(':', '-'), f'KP_JOBS=2 /r/skills/kicad-physics/.venv/bin/python agent-loop/test_physics.py --part {n}')
                for n in literal('agent-loop/test_physics.py', 'SIDE_BY_SIDE') + ['demo']],
    # kicad-parts: on invented parts, without KiCad
    'parts': [('known', '$python agent-loop/test_parts.py')],
    # kicad-review: what its script decides, and what it says of the demos
    'review': [('known', '$python agent-loop/test_review.py')]
              + [('-and-'.join(n.split('/')[0].replace(' ', '-') for n in ns), f'$python agent-loop/test_review.py --keep "$logs" --demo {shlex.join(ns)}')
                 for joined in [literal('agent-loop/test_review.py', 'TOGETHER')]
                 for ns in joined + [[n] for n in literal('agent-loop/test_review.py', 'FOUND') if n not in sum(joined, [])]],
    # kc route: what it promises, and --apply beside a person, a part for each case
    'route': [('promises', '$python agent-loop/routing/test_route.py'), ('fanout', '$python agent-loop/routing/test_fanout.py')]
             + [(n, f'agent-loop/routing/test_apply.py {n}') for n in (*literal('agent-loop/routing/test_apply.py', 'CASES'), 'pairs_and_meanders')],
    'sheets': [(n, f'agent-loop/test_sheets.py --only {n} --out "$logs"') for n in choices('agent-loop/test_sheets.py')],
    'place': [(n, f'$python agent-loop/placement/test_place.py --only {n}') for n in choices('agent-loop/placement/test_place.py')],
}
for suite, ps in parts.items():
    for name, command in ps if not only or suite in only else ():
        print(suite, name, command)
EOF
  [ -s "$tests.parts" ] || { echo "no suite:$only" >&2; exit 2; }
  echo "$(wc -l < "$tests.parts") parts"
  rsync -a "$root/build/ctl/" "$host:$R/test/runs/$id/ctl/" && rsync -a "$tests.parts" "$host:$R/test/runs/$id/parts" || lost "sending the parts"
  tag=lovely-kicad-test:$(sha256sum "$root/build/ctl/Dockerfile.test" | cut -c 1-12)
  : > "$logs/results"
  # A sign of life every 5 s: without it the host ends the round (test.sh)
  while echo && sleep 5; do :; done 2>/dev/null |
    $ssh "$host" "cd $S && touch ${used[*]} && CPUS=$cpus $B/test/runs/$id/ctl/test.sh $B $id $tag $B/test/runs/$id/parts ${args[*]}" |
    while read -r line; do
      read -r status suite name t0 t1 last <<<"$line"
      case $status in
        pass|FAIL) echo "$line" >> "$logs/results"; [ $status = pass ] || echo "FAIL  $suite $name  $((t1 - t0)) s  $last";;
        *) echo "$line";;
      esac
    done
  r=${PIPESTATUS[1]} done=$(wc -l < "$logs/results") all=$(wc -l < "$tests.parts")
  [ $done = $all ] || lost "$done of $all parts done (ssh: $r)"
  rsync -az "$host:$R/test/runs/$id/logs/" "$logs/" && $ssh "$host" "rm -rf $B/test/runs/$id" || lost "fetching the logs"
  # A line for each suite: its time from the start of its first part to the end of its last, and the sum of its parts' times
  awk '
    { s = $2; n[s]++; a = $4; b = $5; if (!(s in t0) || a < t0[s]) t0[s] = a; if (b > t1[s]) t1[s] = b; sum[s] += b - a
      if ($1 != "pass") bad[s] = bad[s] " " $3 }
    END { for (s in n) printf "%s  %s  %d s  %d parts, %d s in all%s\n", (s in bad ? "FAIL" : "pass"), s, t1[s] - t0[s], n[s], sum[s],
                                 (s in bad ? ", failed:" bad[s] : "") }' "$logs/results" | sort -k2,2
  echo "$(awk 'NR == 1 || $4 < a { a = $4 } $5 > b { b = $5 } END { print b - a }' "$logs/results") s the round, $SECONDS s with sending and waiting"
  ! grep -q '^FAIL' "$logs/results"
  exit
fi

copy=$main/dist/$(basename "$build")-test-$$; trap 'rm -rf "$copy" "$tests"' EXIT
ln -s "$main"/{dist,kicad,kicad-python} "$tests" && ln -s "$main/skills/kicad/.venv" "$tests/skills/kicad/" &&
  ln -s "$main/skills/kicad-physics/.venv" "$tests/skills/kicad-physics/" || exit 1
cp -a --reflink=auto "$build" "$copy" && python3 "$root/build/ctl/finish.py" relocate "$copy" "$copy" > /dev/null || exit 1
suite() {   # NAME COMMAND...
  local name=$1 t=$SECONDS; shift
  [[ $only = "  " || $only = *" $name "* ]] || return 0
  "$@" > "$logs/$name.log" 2>&1; local r=$?
  echo "$([ $r = 0 ] && echo pass || echo FAIL)  $name  $((SECONDS - t)) s  $(tail -n 1 "$logs/$name.log" | cut -c 1-120)"
  [ $r = 0 ] || touch "$logs/failed"
}
cd "$tests"; export KICAD_AGENT_PREFIX=$copy
{ suite check agent-loop/kicad/check.py --build "$copy" --jobs 2
  suite skill bash -c 'agent-loop/test_skill.py --out "$1" && "$0" agent-loop/routing/test_router.py && "$0" agent-loop/routing/test_room.py --jobs 1 --tracks 150 --free 50 --upset 15 --places 12 --boards stickhub/StickHub' \
    $python "$logs/skill"; } &
{ suite edits agent-loop/kicad/transactions.py
  suite edits-window agent-loop/kicad/transactions.py windows; } &
{ suite ide $python agent-loop/ide_client_test.py "$copy" "$source/demos/pic_programmer/pic_programmer.kicad_pro" --source "$source"
  suite live $python agent-loop/live_test.py "$copy" --source "$source"
  suite files bash -c '"$0" agent-loop/files_test.py "$1" --source "$2" --jobs 4 --only "$3" && agent-loop/files/random_runs.py "$1" --runs 4 --kicads 4' \
    $python "$copy" "$source" "$files"
  suite physics "$main/skills/kicad-physics/.venv/bin/python" agent-loop/test_physics.py --demo --jobs 4
  suite parts $python agent-loop/test_parts.py
  suite review bash -c '"$0" agent-loop/test_review.py && "$0" agent-loop/test_review.py --demo' $python
  suite place $python agent-loop/placement/test_place.py
  suite sheets agent-loop/test_sheets.py --out "$logs/sheets"
  suite route bash -c '"$0" agent-loop/routing/test_route.py && "$0" agent-loop/routing/test_fanout.py && agent-loop/routing/test_apply.py' $python; } &
wait
[ ! -e "$logs/failed" ]
