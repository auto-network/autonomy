# Root filesystems of Firecracker guests, one target per kind. Both build on the
# guest stage, which adds to BASE_IMAGE what every guest needs:
#   node     a complete Autonomy node (BASE_IMAGE: the node image, a release
#            lock's digest or a commit build) plus the static Docker engine, so
#            the guest runs the node's Compose stack. Built by bin/fc-golden-docker.
#   session  a session VM (BASE_IMAGE: a workspace's session image, e.g.
#            autonomy/autonomy-developer). It carries only fc-init-stub (as the
#            builder does): the
#            guest agent, idkit and the session init come on the read-only
#            guest drive the host attaches at every start, so changing them
#            rebuilds no golden. Built inside a builder VM (fc-build-golden).
#   builder  the VM that builds a session golden from a workspace's recipe
#            (BASE_IMAGE: autonomy-session-platform). Built by bin/fc-golden-builder.
# The session target comes right after guest: a builder without buildx (the
# static engine's) builds every stage before --target, in file order.
ARG BASE_IMAGE

FROM ${BASE_IMAGE} AS guest
USER root
# What the guest agent needs to run: tmux and python3 with cryptography >= 44
# (idkit's HPKE sealing). The guest's Docker needs iptables; the guest kernel
# (kernel/) has the raw table and nftables, so the image's default backend
# serves.
RUN command -v iptables >/dev/null || { apt-get update \
      && apt-get install -y --no-install-recommends iptables && rm -rf /var/lib/apt/lists/*; } \
 && command -v tmux >/dev/null \
 && python3 -c 'import cryptography, sys; v = tuple(map(int, cryptography.__version__.split(".")[:2])); sys.exit(v < (44, 0))'

FROM guest AS session
# e2fsprogs formats the disks at boot. Docker, when the workspace has it,
# comes from the workspace image.
RUN command -v mkfs.ext4 >/dev/null || { apt-get update \
      && apt-get install -y --no-install-recommends e2fsprogs && rm -rf /var/lib/apt/lists/*; }
COPY fc-init-stub /sbin/fc-init
# No identity in the golden (design §11 P12): the hostname and the machine id
# are made at boot, and no host keys or session keys are carried over.
# /usr/local/lib/fc-guest is where fc-init-stub mounts the guest drive.
RUN chmod 0755 /sbin/fc-init \
 && rm -f /etc/ssh/ssh_host_* /var/lib/dbus/machine-id \
 && : > /etc/machine-id && : > /etc/hostname \
 && mkdir -p /workspace/output /workspace/repo /scratch /session /usr/local/lib/fc-guest

FROM guest AS engine
# Static Docker engine (dockerd, containerd, runc), checksum-pinned, for the
# guests whose base image has none: node and builder; and its docker CLI when
# the base image has none (the node image ships its own, with Compose).
ARG DOCKER_VERSION=29.9.2
ARG DOCKER_SHA256=9ac225999fd5e863f7694c728ef23d480616b1e5639328fa309befd4243d69eb
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL -o /tmp/docker.tgz "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz" \
 && echo "${DOCKER_SHA256}  /tmp/docker.tgz" | sha256sum -c - \
 && tar -xzf /tmp/docker.tgz -C /tmp \
 && cd /tmp/docker \
 && install -m 0755 dockerd containerd containerd-shim-runc-v2 runc docker-init docker-proxy ctr /usr/local/bin/ \
 && { command -v docker >/dev/null || install -m 0755 docker /usr/local/bin/; } \
 && rm -rf /tmp/docker /tmp/docker.tgz

FROM engine AS node
# The node image already ships the docker CLI and the Compose plugin. A node VM
# carries the guest agent, its idkit modules (sealing, canonical, errors,
# keys) flat in the directory it loads them from, and the init library its
# init sources; session and builder VMs get these from the guest drive.
COPY fc-guest-agent /usr/local/sbin/fc-guest-agent
COPY idkit /usr/local/lib/fc-guest-agent/idkit
COPY fc-init-common /usr/local/lib/fc-init/common.sh
COPY fc-init-docker /sbin/fc-init
RUN chmod 0755 /sbin/fc-init \
 && mkdir -p /app/data /app/orgs /app/attachments /etc/autonomy-fc /opt/autonomy

FROM engine AS builder
# Builds a workspace's session golden inside its own VM (design §6.7, register
# P17): its Docker holds the base session images (loaded at its bake boot) and
# builds the recipe; fc-build-golden writes the session root filesystem to the
# VM's second disk. The session target is built from this very file, copied in.
RUN command -v mkfs.ext4 >/dev/null || { apt-get update \
      && apt-get install -y --no-install-recommends e2fsprogs && rm -rf /var/lib/apt/lists/*; } \
 && command -v docker >/dev/null
# Its init is fc-init-stub, as a session's: the agent, fc-init-builder and
# fc-build-golden come on the guest drive. Only the bake boot, which runs
# without the drive (fc-golden-builder's stage VM), uses the baked
# fc-init-builder and fc-init-common.
COPY fc-init-stub /sbin/fc-init
COPY fc-init-builder fc-init-common /usr/local/lib/fc-init/
COPY Dockerfile fc-init-stub /usr/local/share/fc-guest/
RUN chmod 0755 /sbin/fc-init /usr/local/lib/fc-init/fc-init-builder \
 && mkdir -p /etc/autonomy-fc /build /usr/local/lib/fc-guest \
 && echo builder > /etc/autonomy-fc/kind
