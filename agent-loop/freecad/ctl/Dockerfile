# What the tests of agent-loop/freecad need around FreeCAD 26.3, which is mounted at /fc (the official AppImage, extracted).
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglx0 libegl1 libglu1-mesa libgl1-mesa-dri libx11-6 libx11-xcb1 libxkbcommon-x11-0 libxcb-cursor0 \
    libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxcb-xkb1 \
    libfontconfig1 libdbus-1-3 fonts-dejavu-core \
    xvfb xauth openbox xdotool x11-utils imagemagick python3 squashfs-tools procps strace gdb file \
 && rm -rf /var/lib/apt/lists/*
