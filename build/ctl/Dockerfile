# Build environment for KiCad's development branch. See ../README.md.
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake ninja-build ccache mold patchelf pkg-config git rsync file gdb curl ca-certificates bzip2 \
    python3 python3-dev python3-numpy python3-pytest \
    xvfb xauth libgl1-mesa-dri \
    libgtk-3-dev libwebkit2gtk-4.1-dev libtiff-dev libexpat1-dev libsm-dev libnotify-dev \
    libglm-dev libcairo2-dev libpixman-1-dev libfreetype-dev libharfbuzz-dev libfontconfig-dev \
    libgl-dev libglu1-mesa-dev libglew-dev libx11-dev libwayland-dev libxkbcommon-dev libegl-dev \
    libpng-dev libjpeg-dev libbz2-dev libssl-dev libzstd-dev zlib1g-dev libcurl4-openssl-dev \
    libgit2-dev libsecret-1-dev libsqlite3-dev unixodbc-dev libspnav-dev libzint-dev \
    libpoppler-dev libpoppler-glib-dev \
    libboost-all-dev libprotobuf-dev protobuf-compiler libnng-dev libngspice0-dev \
    libocct-modeling-algorithms-dev libocct-modeling-data-dev libocct-data-exchange-dev \
    libocct-visualization-dev libocct-foundation-dev libocct-ocaf-dev \
    glslang-tools spirv-tools libvulkan-dev \
    libgtest-dev libgmock-dev gettext \
 && rm -rf /var/lib/apt/lists/*

# Upstream master needs wxWidgets 3.3+ (Ubuntu 24.04 has 3.2.4; the nightly PPA ships only the 3.4 runtime).
# Source tarball: checksum recorded when first fetched.
RUN curl -fsSL -o /tmp/wx.tar.bz2 https://github.com/wxWidgets/wxWidgets/releases/download/v3.4.0/wxWidgets-3.4.0.tar.bz2 \
 && echo 'e23668b201f7be4379db70006e307414657a1739300c3720f5915947533031f9  /tmp/wx.tar.bz2' | sha256sum -c - \
 && mkdir /tmp/wx && tar -xjf /tmp/wx.tar.bz2 -C /tmp/wx --strip-components=1 && cd /tmp/wx \
 && ./configure --prefix=/opt/wx --with-gtk=3 --with-opengl --enable-webview \
      --with-libpng=sys --with-libjpeg=sys --with-libtiff=sys --with-zlib=sys --with-expat=sys \
 && nice -n 15 make -j32 && make install && cd / && rm -rf /tmp/wx /tmp/wx.tar.bz2
ENV PATH=/opt/wx/bin:$PATH

# Libraries the host is expected to have are not bundled (finish.py): the runtime closure of these.
# GTK3 + GL + X11, and WebKitGTK (linked by wx's webview; its helper processes must match the host).
RUN apt-get update && apt-get install -y --no-install-recommends libgtk-3-0t64 libgl1 libglx0 libegl1 libglu1-mesa libx11-6 libwebkit2gtk-4.1-0 \
 && apt-cache depends --recurse --no-recommends --no-suggests --no-conflicts --no-breaks --no-replaces --no-enhances \
    libgtk-3-0t64 libgl1 libglx0 libegl1 libglu1-mesa libx11-6 libwebkit2gtk-4.1-0 libstdc++6 libgcc-s1 libc6 \
    | grep '^[a-z0-9]' | sort -u > /opt/base-pkgs.txt \
 && rm -rf /var/lib/apt/lists/*

# In wx 3.4.0 wxCHECK2( ptr, continue ) goes on with the null: its do-while takes the `continue`.  As it was in 3.2; KiCad has
# some 180 of these.
RUN sed -i '/^#define wxCHECK2_MSG(/,/wxSTATEMENT_MACRO_END/ { /wxSTATEMENT_MACRO_BEGIN/d; s/wxSTATEMENT_MACRO_END/struct wxDummyCheckStruct/ }' \
      /opt/wx/include/wx-3.4/wx/debug.h \
 && printf '%s\n' '#include <wx/debug.h>' 'int main() { int n = 0; wxDisableAsserts();' \
      'for( int i = 0; i < 2; ++i ) { wxCHECK2( i, continue ); n++; } return n != 1; }' > /tmp/check.cpp \
 && g++ /tmp/check.cpp -o /tmp/check $(wx-config --cxxflags --libs base) && LD_LIBRARY_PATH=/opt/wx/lib /tmp/check && rm /tmp/check*
