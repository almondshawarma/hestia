# The slicer: OpenSCAD and ElegooSlicer, both without a window. Build from the REPO ROOT:
#   docker build -f slicer/Dockerfile -t hestia/slicer .
# About 1.2 GB. How it must be run (no network, capped) is in deploy/docker-compose.yml.
FROM ubuntu:24.04 AS unpack
# Pinned by checksum. A new version changes G-code: read slicer/README.md before moving it.
ADD --checksum=sha256:7b3b3f08e0d0d51bb472c85865d1be9b0c28385423daba1cb0c3b225d0101afc \
    https://github.com/ELEGOO-3D/ElegooSlicer/releases/download/v1.5.3.5/ElegooSlicer_Linux_V1.5.3.5.AppImage \
    /tmp/slicer.AppImage
RUN cd /tmp && chmod +x slicer.AppImage && ./slicer.AppImage --appimage-extract >/dev/null \
    && mv squashfs-root /opt/slicer && chmod -R a+rX /opt/slicer

FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends python3 openscad \
        libgtk-3-0t64 libwebkit2gtk-4.1-0 libglu1-mesa libgl1 libegl1 libopengl0 libsm6 libmspack0 \
        libgstreamer1.0-0 libgstreamer-plugins-base1.0-0 libsecret-1-0 libwayland-egl1 libdbus-1-3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=unpack /opt/slicer /opt/slicer
WORKDIR /app
COPY slicer/presets.py slicer/worker.py ./
COPY slicer/presets/ ./ours/
# Elegoo's profiles name parents that the command line never reads: write each preset out in full
RUN python3 presets.py /opt/slicer/resources/profiles/Elegoo ours presets
# the folder shared with the gateway, which runs as another user
RUN mkdir /slice && chmod 1777 /slice
USER 10001:10001
ENV HOME=/tmp PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "worker.py"]
