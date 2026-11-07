# Root filesystem of a Firecracker guest that runs a complete Autonomy node:
# the release node image plus the Docker daemon, so the guest runs the node's
# normal Compose stack and launches session containers itself.
# Built by bin/fc-golden-docker; NODE_IMAGE is the digest from a release lock.
ARG NODE_IMAGE
FROM ${NODE_IMAGE}
USER root
# Static Docker engine (dockerd, containerd, runc), checksum-pinned. The node
# image already ships the docker CLI and the Compose plugin.
ARG DOCKER_VERSION=29.9.2
ARG DOCKER_SHA256=9ac225999fd5e863f7694c728ef23d480616b1e5639328fa309befd4243d69eb
RUN apt-get update \
 && apt-get install -y --no-install-recommends iptables ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL -o /tmp/docker.tgz "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz" \
 && echo "${DOCKER_SHA256}  /tmp/docker.tgz" | sha256sum -c - \
 && tar -xzf /tmp/docker.tgz -C /tmp \
 && cd /tmp/docker \
 && install -m 0755 dockerd containerd containerd-shim-runc-v2 runc docker-init docker-proxy ctr /usr/local/bin/ \
 && rm -rf /tmp/docker /tmp/docker.tgz
# The legacy iptables backend: the guest Docker's rules go in the xtables tables
# (filter, nat, raw) the guest kernel provides (kernel/guest-6.1.fragment).
RUN update-alternatives --set iptables /usr/sbin/iptables-legacy \
 && update-alternatives --set ip6tables /usr/sbin/ip6tables-legacy
COPY fc-init-docker /sbin/fc-init
COPY fc-guest-agent /usr/local/sbin/fc-guest-agent
# The agent's idkit modules (sealing, canonical, errors, keys), flat in the
# directory it loads them from; the node image already has python3 and cryptography.
COPY idkit /usr/local/lib/fc-guest-agent/idkit
RUN chmod 0755 /sbin/fc-init /usr/local/sbin/fc-guest-agent \
 && mkdir -p /app/data /app/orgs /app/attachments /etc/autonomy-fc /opt/autonomy
