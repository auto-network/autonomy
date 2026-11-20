# The host service as a root container on an SJC Firecracker host.
# Build from a tree holding tools/ and deploy/requirements.txt:
#   git archive <commit> tools deploy/requirements.txt \
#     | docker build -f tools/fleet/hostsvc/Dockerfile -t autonomy-hostsvc:<commit> -
# Run with tools/fleet/hostsvc/run-container.
# Ubuntu 22.04 to match the hosts: its zfsutils (2.1.5) talks to the host's zfs
# module, and its iptables (1.8.7, nf_tables) writes the host's own ruleset.
FROM ubuntu:22.04
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-pip zfsutils-linux iproute2 \
        iptables util-linux procps \
 && rm -rf /var/lib/apt/lists/*
# The Python the host service imports (starlette for the routes, cryptography
# for idkit's grant and sealing, h11 for the session relay, websockets for the
# relay connections: the join channel's viewer and each organization's
# connector, pydantic for the graph database's Settings schemas every ledger
# append imports), at exactly the dashboard image's pins: they are read from
# deploy/requirements.txt, the one place those pins live.
COPY deploy/requirements.txt /tmp/dashboard-requirements.txt
RUN grep -E '^(starlette|cryptography|h11|websockets|pydantic)==' /tmp/dashboard-requirements.txt > /tmp/hostsvc-requirements.txt \
 && test "$(wc -l < /tmp/hostsvc-requirements.txt)" -eq 5 \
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
COPY tools/fleet/firecracker/bin/fc-net-up /usr/local/sbin/fc-net-up
COPY tools/fleet/firecracker/lib/private-ranges /usr/local/lib/private-ranges
WORKDIR /app
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
# The build fails if the session app does not import and answer on this
# Python (3.10): shared tools/ code must not need a newer one here.
RUN python3 -m tools.fleet.hostsvc.smoke
ENTRYPOINT ["python3", "-m", "tools.fleet.hostsvc"]
CMD ["serve"]
