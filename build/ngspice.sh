#!/bin/bash
# Builds ngspice as a library with its code models into dist/ngspice, for skills/kicad-spice: build/ngspice.sh
# KiCad's own library does for circuits of plain parts. In our builds it has no code models beside it, and without them a
# quarter of makers' models (POLY sources, digital parts) doesn't load. On the build host if there is one, in the container
# that KiCad is built in: a minute. NGSPICE: a tar file fetched before.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd); version=47 sum=894e649651f1838a14095e5a5439e7d3aa63e87ede14d283173fda4fcdef675f
tar=${NGSPICE:-$HOME/.cache/ngspice-$version.tar.gz}
[ -f "$tar" ] || curl -fsSL -o "$tar" "https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/$version/ngspice-$version.tar.gz"
echo "$sum  $tar" | sha256sum -c --quiet
image=lovely-kicad-build:$(sha256sum "$root/build/ctl/Dockerfile" | cut -c 1-12)
work='set -e; d=$(mktemp -d); mkdir $d/src $d/out; tar xz -C $d/src --strip-components 1
docker run --rm --network none --user $(id -u):$(id -g) -e HOME=/tmp -v $d:/w -w /w/src '$image' bash -c "./configure --prefix=/w/out --with-ngshared --enable-xspice --enable-cider --enable-osdi --disable-debug --with-readline=no --with-x=no >/w/log 2>&1 && make -j\$(nproc) >>/w/log 2>&1 && make install >>/w/log 2>&1" || { tail -n 20 $d/log >&2; exit 1; }
tar c -C $d/out lib; rm -rf $d'
mkdir -p "$root/dist/ngspice.new"
if [ -f "$root/build/host" ]; then ssh -o BatchMode=yes "$(cat "$root/build/host")" "bash -c '$(printf %s "$work" | sed "s/'/'\\\\''/g")'" < "$tar"; else bash -c "$work" < "$tar"; fi | tar x -C "$root/dist/ngspice.new"
rm -rf "$root/dist/ngspice"; mv "$root/dist/ngspice.new" "$root/dist/ngspice"
"$root/skills/kicad-spice/scripts/ks" where
