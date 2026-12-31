#!/bin/bash
# KiCad's own command line suite (qa/tests/cli) against an install, on this machine, 3 to 4 minutes.
#   agent-loop/kicad_cli_tests.sh [INSTALL] [pytest arguments]      default dist/lovely-kicad
# SOURCE: the tree whose tests they are (default: kicad-lovely). Tests and data run from a copy (500 MB, in TMPDIR),
# so that nothing is written into that tree. Without cairosvg the tests that compare SVG pictures are skipped.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
main=$(dirname "$(git -C "$root" rev-parse --path-format=absolute --git-common-dir)")   # dist/ and KiCad's tree, also for a worktree
install=$main/dist/lovely-kicad
case ${1:-} in ''|-*) ;; *) install=$(realpath "$1"); shift;; esac
source=$(realpath "${SOURCE:-$main/kicad-lovely}")
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp"/{qa/tests,cfg,cache,data,docs,tmp,run}
cp -r "$source/qa/data" "$tmp/qa/"; cp -r "$source/qa/tests/cli" "$tmp/qa/tests/"

# The suite sets all this up itself only without KICAD_CONFIG_HOME, and then in the source tree
unset "${!KICAD@}" DISPLAY WAYLAND_DISPLAY
export KICAD_CLI=$install/bin/kicad-cli
version=$(XDG_DATA_HOME=$tmp/data KICAD_CONFIG_HOME=$tmp/cfg KICAD_CACHE_HOME=$tmp/cache "$KICAD_CLI" version)
cp -r "$tmp/qa/data/config/." "$tmp/cfg/"
export KICAD_CONFIG_HOME=$tmp/cfg KICAD_CACHE_HOME=$tmp/cache KICAD_DOCUMENTS_HOME=$tmp/docs XDG_DATA_HOME=$tmp/data
export KICAD${version%%.*}_SYMBOL_DIR=$tmp/qa/data/libraries KICAD${version%%.*}_FOOTPRINT_DIR=$tmp/qa/data/libraries
export TMPDIR=$tmp/tmp PYTHONPATH=$tmp PYTHONDONTWRITEBYTECODE=1

plugin=()
if ! python3 -c 'import cairosvg' 2>/dev/null; then
  echo "no cairosvg: the tests that compare SVG pictures are skipped"
  printf '%s\n' 'import sys, types, pytest' \
    'sys.modules["cairosvg"] = types.SimpleNamespace(svg2png=lambda **_: pytest.skip("no cairosvg to compare SVG pictures"))' > "$tmp/nocairosvg.py"
  plugin=(-p nocairosvg)
fi
cd "$tmp/run"
echo "$KICAD_CLI ($version), tests of $(git -C "$source" log -1 --format='%h %s' 2>/dev/null || echo "$source")"
python3 -m pytest "$tmp/qa/tests/cli" -p no:cacheprovider "${plugin[@]}" -o log_cli=false -rs "$@"
