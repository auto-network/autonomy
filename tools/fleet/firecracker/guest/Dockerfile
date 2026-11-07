# Root filesystems of Firecracker guests, one target per kind. Both build on the
# guest stage, which adds to BASE_IMAGE what every guest needs:
#   node     a complete Autonomy node (BASE_IMAGE: the node image, a release
#            lock's digest or a commit build) plus the static Docker engine, so
#            the guest runs the node's Compose stack. Built by bin/fc-golden-docker.
#   session  a session VM (BASE_IMAGE: a workspace's session image, e.g.
#            autonomy/autonomy-developer), whose init mounts the session and
#            scratch disks. Built by bin/fc-golden-session.
ARG BASE_IMAGE

FROM ${BASE_IMAGE} AS guest
USER root
# The guest agent and its idkit modules (sealing, canonical, errors, keys) flat
# in the directory it loads them from; it needs tmux and python3 with
# cryptography >= 44 (idkit's HPKE sealing). The init library both inits source.
# The guest kernel has the xtables tables but not nftables' inet and ipv6
# families: the guest's Docker uses the legacy iptables backend.
RUN command -v iptables-legacy >/dev/null || { apt-get update \
      && apt-get install -y --no-install-recommends iptables && rm -rf /var/lib/apt/lists/*; } \
 && update-alternatives --set iptables /usr/sbin/iptables-legacy \
 && update-alternatives --set ip6tables /usr/sbin/ip6tables-legacy \
 && command -v tmux >/dev/null \
 && python3 -c 'import cryptography, sys; v = tuple(map(int, cryptography.__version__.split(".")[:2])); sys.exit(v < (44, 0))'
COPY fc-guest-agent /usr/local/sbin/fc-guest-agent
COPY idkit /usr/local/lib/fc-guest-agent/idkit
COPY fc-init-common /usr/local/lib/fc-init/common.sh
RUN chmod 0755 /usr/local/sbin/fc-guest-agent

FROM guest AS node
# Static Docker engine (dockerd, containerd, runc), checksum-pinned. The node
# image already ships the docker CLI and the Compose plugin.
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
 && rm -rf /tmp/docker /tmp/docker.tgz
COPY fc-init-docker /sbin/fc-init
RUN chmod 0755 /sbin/fc-init \
 && mkdir -p /app/data /app/orgs /app/attachments /etc/autonomy-fc /opt/autonomy

FROM guest AS session
# e2fsprogs formats the disks at boot. Docker comes from the workspace image.
RUN command -v mkfs.ext4 >/dev/null || { apt-get update \
      && apt-get install -y --no-install-recommends e2fsprogs && rm -rf /var/lib/apt/lists/*; } \
 && command -v dockerd >/dev/null
COPY fc-init-session /sbin/fc-init
# No identity in the golden (design §11 P12): the hostname and the machine id
# are made at boot, and no host keys or session keys are carried over.
RUN chmod 0755 /sbin/fc-init \
 && rm -f /etc/ssh/ssh_host_* /var/lib/dbus/machine-id \
 && : > /etc/machine-id && : > /etc/hostname \
 && mkdir -p /workspace/output /workspace/repo /scratch /session
