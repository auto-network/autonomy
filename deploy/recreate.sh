#!/bin/sh
# Recreate the node's containers from the autonomy-code volume, the node's only
# Compose project directory (auto-87pkr). The node's own settings live beside
# the code in that volume, gitignored: .env and docker-compose.override.yml.
# Compose loads both from here, so every recreate uses the compose file the
# code it runs ships with, never a copy left on the host.
#
# From the host (no checkout needed; any node image carries the Docker CLI):
#
#   docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v autonomy-code:/app \
#     --entrypoint sh "$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)" \
#     /app/deploy/recreate.sh
#
# From the host terminal, where the volume is /workspace/repo:
#
#   sh /workspace/repo/deploy/recreate.sh
#
# Extra arguments go to `docker compose up`, e.g. --quiet-pull. The installers
# start the node with this same script.
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] || { echo "no .env in $(pwd): this is not a node's code volume" >&2; exit 1; }
exec docker compose up -d --no-build "$@"
