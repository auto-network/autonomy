# The guest kernel's build environment, pinned so that every host builds the
# same bytes: the base image by digest, and every package from one Debian
# snapshot date (not whatever the mirror serves today).
FROM debian:bookworm-slim@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc
ARG SNAPSHOT=20261101T000000Z
RUN printf 'deb [check-valid-until=no] http://snapshot.debian.org/archive/%s/%s %s main\n' \
        debian "$SNAPSHOT" bookworm debian "$SNAPSHOT" bookworm-updates \
        debian-security "$SNAPSHOT" bookworm-security > /etc/apt/sources.list \
 && rm -f /etc/apt/sources.list.d/* \
 && apt-get -o Acquire::Retries=5 update \
 && apt-get install -y --no-install-recommends -o Acquire::Retries=5 \
        gcc make flex bison bc libelf-dev libssl-dev xz-utils perl python3 cpio ca-certificates curl git \
 && rm -rf /var/lib/apt/lists/*
