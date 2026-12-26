#!/bin/bash
# Runs inside the container as the calling user. Mounts: /work/{src,build,stage,ccache}, /ctl.
# Env: IMAGE, JOBS, DIST_PATH (final place of the install on the machine that runs it),
#      LIB_DATA (KICAD_LIBRARY_DATA), QA_TARGETS (comma list or empty), NAME, ASAN (1 or unset).
set -euo pipefail
export CCACHE_DIR=/work/ccache CCACHE_BASEDIR=/work CCACHE_COMPRESS=1 CCACHE_MAXSIZE=${CCACHE_MAXSIZE:-80G}
export CCACHE_SLOPPINESS=pch_defines,time_macros HOME=/tmp
cd /work

# KiCad bakes absolute paths (KICAD_DATA, plugin dir) into its libraries. The install prefix is a
# long placeholder that finish.py rewrites in place to the dist path (padded with '/').
PREFIX=/opt/kicad-placeholder-$(printf 'x%.0s' $(seq 200))

ARGS=(-G Ninja -S /work/src -B /work/build
  -DCMAKE_BUILD_TYPE=RelWithDebInfo
  "-DCMAKE_CXX_FLAGS_RELWITHDEBINFO=-O2 -g -gsplit-dwarf -DNDEBUG"
  "-DCMAKE_C_FLAGS_RELWITHDEBINFO=-O2 -g -gsplit-dwarf -DNDEBUG"
  -DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache
  -DCMAKE_EXE_LINKER_FLAGS=-fuse-ld=mold -DCMAKE_SHARED_LINKER_FLAGS=-fuse-ld=mold
  -DCMAKE_MODULE_LINKER_FLAGS=-fuse-ld=mold
  "-DCMAKE_INSTALL_PREFIX=$PREFIX" -DCMAKE_INSTALL_LIBDIR=lib '-DCMAKE_INSTALL_RPATH=$ORIGIN/../lib'
  "-DKICAD_LIBRARY_DATA=$LIB_DATA"
  -DKICAD_USE_CMAKE_FINDPROTOBUF=ON
  -DKICAD_BUILD_I18N=OFF -DKICAD_INSTALL_DEMOS=OFF -DKICAD_UPDATE_CHECK=OFF
  -DKICAD_SHOW_GTK_MESSAGES=OFF
  -DKICAD_BUILD_QA_TESTS=$([ -n "${QA_TARGETS:-}" ] && echo ON || echo OFF))
# Some programs link code that calls Kiface(), which only the kifaces have. The linker drops that code, with ASAN it doesn't
[ -z "${ASAN:-}" ] || ARGS+=(-DKICAD_SANITIZE_ADDRESS=ON "-DCMAKE_EXE_LINKER_FLAGS=-fuse-ld=mold -Wl,--unresolved-symbols=ignore-all")

T0=$SECONDS
# The router and the placer, programs of their own. Before KiCad: an error in it ends the build within seconds, and nothing is installed
if [ -z "${QA_TARGETS:-}" ]; then
  [ -f /router/router.cpp ] || { echo "ERROR: /router is missing: started by an older build.sh? Start this build again" >&2; exit 1; }
  g++ -O2 -fopenmp -std=c++20 -s '-Wl,-rpath,$ORIGIN/../lib' -o build/kicad-router /router/router.cpp ||
    { echo "ERROR: router/router.cpp does not compile, no install made" >&2; exit 1; }
  g++ -O3 -fopenmp -std=c++20 -s '-Wl,-rpath,$ORIGIN/../lib' -o build/kicad-placer /router/placer.cpp ||
    { echo "ERROR: router/placer.cpp does not compile, no install made" >&2; exit 1; }
fi

# Reconfigure only when the arguments change; ninja re-runs cmake itself when CMake files change.
H=$(printf '%s\n' "$IMAGE" "${ARGS[@]}" | md5sum)   # a new image (other wx, say) means reconfigure
if [ ! -f build/build.ninja ] || [ "$H" != "$(cat build/.args 2>/dev/null)" ]; then
  rm -f build/CMakeCache.txt   # stale cached finds (wx-config...) otherwise
  cmake "${ARGS[@]}"
  ninja -C build -t clean >/dev/null   # by time alone, objects newer than a header of the new image would stay
  echo "$H" > build/.args
fi

TARGETS=()
[ -n "${QA_TARGETS:-}" ] && IFS=, read -ra TARGETS <<<"$QA_TARGETS"
if [ "${#TARGETS[@]}" -eq 0 ]; then ninja -C build -j "$JOBS"; else ninja -C build -j "$JOBS" "${TARGETS[@]}"; fi

echo "== configure+compile+link: $((SECONDS - T0))s"; T1=$SECONDS
if [ "${#TARGETS[@]}" -gt 0 ]; then
  # Tests need a display only for some wx parts; Xvfb is cheap.
  LC_ALL=C.UTF-8 xvfb-run -a ctest --test-dir build --output-on-failure -R "^($(IFS='|'; echo "${TARGETS[*]}"))"
  exit
fi

# Install into the stage (stripped; debug info stays in /work/build), bundle libs, relocate.
rm -rf stage/usr   # template written into KICAD_LIBRARY_DATA; not ours
DESTDIR=/work/stage cmake --install build --strip >/dev/null
OUT=/work/stage$PREFIX
cp build/kicad-router build/kicad-placer "$OUT/bin/"
python3 -I /ctl/finish.py bundle "$OUT"
python3 -I /ctl/finish.py relocate "$OUT" "$DIST_PATH" "$PREFIX"
# A build that waits for its slot may have been started by an older build.sh, which mounts no bindings
[ ! -d /work/python ] || python3 -I /ctl/bindings.py /work/src /work/python "$OUT/python"
echo "== install+bundle+relocate: $((SECONDS - T1))s"
ln -sfn "${OUT#/work/stage/}" /work/stage/dist   # the host fetches stage/dist/
