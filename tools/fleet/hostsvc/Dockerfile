# The host service as a root container on an SJC Firecracker host.
# Build from a tree holding tools/fleet (e.g. `git archive <commit> tools/fleet`):
#   docker build -f tools/fleet/hostsvc/Dockerfile -t autonomy-hostsvc:<commit> - < fleet.tar
# Run with tools/fleet/hostsvc/run-container.
# Ubuntu 22.04 to match the hosts: its zfsutils (2.1.5) talks to the host's zfs
# module, and its iptables (1.8.7, nf_tables) writes the host's own ruleset.
FROM ubuntu:22.04
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 zfsutils-linux iproute2 iptables util-linux procps \
 && rm -rf /var/lib/apt/lists/*
COPY tools/fleet/hostsvc /app/tools/fleet/hostsvc
COPY tools/fleet/firecracker/bin/fc-net-up /usr/local/sbin/fc-net-up
WORKDIR /app
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
ENTRYPOINT ["python3", "-m", "tools.fleet.hostsvc"]
CMD ["serve"]
