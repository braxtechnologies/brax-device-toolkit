# Build image for the Linux package of Brax Device Toolkit.
# Debian 12 (glibc 2.36): the package starts on Debian 12, Ubuntu 24.04, Linux Mint 22 and newer.
# Debian 11 is out of support and its package archive no longer serves updates.
# The libraries are the ones Qt WebEngine links to; PyInstaller copies them into the package.
FROM python:3.12-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
        desktop-file-utils file binutils curl \
        libnss3 libnspr4 libdbus-1-3 libasound2 libgbm1 libdrm2 libegl1 libgl1 libopengl0 \
        libfontconfig1 libfreetype6 libglib2.0-0 libcups2 libpulse0 libatk1.0-0 \
        libxkbcommon0 libxkbcommon-x11-0 libxkbfile1 libxshmfence1 \
        libx11-6 libx11-xcb1 libxext6 libxrender1 libxi6 libxfixes3 libxdamage1 libxrandr2 \
        libxcomposite1 libxcursor1 libxtst6 libsm6 libice6 \
        libxcb1 libxcb-cursor0 libxcb-glx0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
        libxcb-randr0 libxcb-render0 libxcb-render-util0 libxcb-shape0 libxcb-shm0 libxcb-sync1 \
        libxcb-xfixes0 libxcb-xinerama0 libxcb-xkb1 libxcb-util1 \
        libwayland-client0 libwayland-cursor0 libwayland-egl1 libwayland-server0 \
    && rm -rf /var/lib/apt/lists/*
