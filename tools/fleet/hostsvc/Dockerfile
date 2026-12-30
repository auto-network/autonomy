# The host service as a root container on an SJC Firecracker host.
# Build from a tree holding tools/, deploy/requirements.txt and the agents/
# modules software.py's AGENTS_INPUTS names:
#   git archive <commit> tools deploy/requirements.txt agents/__init__.py \
#     agents/env_sources.py agents/image_build_run.py agents/image_builder.py \
#     agents/organization_trust.py agents/workspace_settings.py \
#     | docker build -f tools/fleet/hostsvc/Dockerfile -t autonomy-hostsvc:<commit> -
# Run with tools/fleet/hostsvc/run-container.
# Ubuntu 22.04 to match the hosts: its zfsutils (2.1.5) talks to the host's zfs
# module, and its iptables (1.8.7, nf_tables) writes the host's own ruleset.
FROM ubuntu:22.04
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-pip zfsutils-linux iproute2 \
        iptables util-linux procps curl ca-certificates squashfs-tools \
 && rm -rf /var/lib/apt/lists/*
# desync (org-shared folders): the host verifies and applies each commit's
# candidate and builds the deltas other machines apply (graph://e76eed17-f80
# §8.1-8.2). Fetched and checksum-pinned exactly as deploy/Dockerfile and
# agents/Dockerfile do; version and checksum must match
# tools/network/folderkit/desync.py (VERSION, RELEASE_SHA256): holders produce
# identical bytes only on one version.
ARG DESYNC_VERSION=1.1.5
ARG DESYNC_SHA256=19da8689aff8e85b90c5cafd5999087e390bc5b12982a8a9cea79c9c72c8a412
RUN curl -fsSL -o /tmp/desync.tgz \
      "https://github.com/folbricht/desync/releases/download/v${DESYNC_VERSION}/desync_${DESYNC_VERSION}_linux_amd64.tar.gz" \
    && echo "${DESYNC_SHA256}  /tmp/desync.tgz" | sha256sum -c - \
    && tar xzf /tmp/desync.tgz -C /tmp desync \
    && install -m 0755 /tmp/desync /usr/local/bin/desync \
    && rm -f /tmp/desync.tgz /tmp/desync
# squashfs-tools: each shared-folder version's read-only image (mksquashfs,
# zstd; folder_volumes.py, graph://e76eed17-f80 §8.1.4).
# The Python the host service imports (starlette for the routes, cryptography
# for idkit's grant and sealing, h11 for the session relay, websockets for the
# relay connections: the join channel's viewer and each organization's
# connector, pydantic for the graph database's Settings schemas every ledger
# append imports, raptorq for fleet_transfer's fountain-coded shared-folder
# objects, tools/network/swarmkit/fountain.py), at exactly the dashboard
# image's pins: they are read from deploy/requirements.txt, the one place
# those pins live.
COPY deploy/requirements.txt /tmp/dashboard-requirements.txt
RUN grep -E '^(starlette|cryptography|h11|websockets|pydantic|raptorq)==' /tmp/dashboard-requirements.txt > /tmp/hostsvc-requirements.txt \
 && test "$(wc -l < /tmp/hostsvc-requirements.txt)" -eq 6 \
 && pip3 install --no-cache-dir -r /tmp/hostsvc-requirements.txt \
 && rm -f /tmp/*-requirements.txt
# The tools packages the host service imports: its own (tools/fleet), the
# remote API it serves its routes through (tools/dashboard), and the grant,
# idkit and peer-connection code (tools/network).
COPY tools/fleet /app/tools/fleet
COPY tools/dashboard /app/tools/dashboard
COPY tools/network /app/tools/network
# What 'hostsvc join' needs beyond those: the join channel's transport
# (tools/init/join.py), the graph database every ledger event is written
# through (LedgerStore -> settings_bridge -> tools.graph.db), and the path
# helpers the ledger store imports.
COPY tools/init /app/tools/init
COPY tools/graph /app/tools/graph
COPY tools/data_paths.py /app/tools/data_paths.py
# The golden refresh's base phase is the dashboard's own base-image decision
# and record (agents/image_builder.build_base, auto-ioidh): software.py
# AGENTS_INPUTS.
COPY agents/__init__.py agents/env_sources.py agents/image_build_run.py agents/image_builder.py \
     agents/organization_trust.py agents/workspace_settings.py /app/agents/
COPY tools/fleet/firecracker/bin/fc-net-up /usr/local/sbin/fc-net-up
COPY tools/fleet/firecracker/lib/private-ranges /usr/local/lib/private-ranges
WORKDIR /app
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
# The build fails if the session app does not import and answer on this
# Python (3.10): shared tools/ code must not need a newer one here.
RUN python3 -m tools.fleet.hostsvc.smoke
RUN python3 -c "import agents.image_builder"
# And it fails if the folder tools do not load: raptorq (installed above at
# deploy/requirements.txt's exact pin) imports, and desync answers at
# folderkit's VERSION.
RUN python3 -c "import importlib.metadata as m, raptorq; print('raptorq', m.version('raptorq'))" \
 && python3 -c "from tools.network.folderkit.desync import desync_path, VERSION; print('desync', VERSION, desync_path())"
# Where fleet sync keeps each organization's graph database (<genesis>.db),
# so the folder service's Settings reads resolve there: fleet_runtime.py
# FLEET_ORGS_DIR. Everything else the host service stores is opened by
# explicit path. Set after the build checks, which run as before.
ENV AUTONOMY_ORGS_DIR=/var/lib/autonomy-hostsvc/fleet/orgs
ENTRYPOINT ["python3", "-m", "tools.fleet.hostsvc"]
CMD ["serve"]
