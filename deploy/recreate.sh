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
# start the node with this same script. With a service's name it does just that:
#
#   sh deploy/recreate.sh tmux      renews the terminals, and ends every session
#
# THE TERMINALS STAY WHILE SOMEBODY IS AT WORK. The `tmux` service holds every
# session's terminal; when its container goes, each session's container gets the
# hang-up and is gone (seen on an update, 2026-12-23). So while it holds a
# session, or cannot say, every other service is recreated by name and this one
# is left as it is. It catches up at the next recreate with nobody at work.
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] || { echo "no .env in $(pwd): this is not a node's code volume" >&2; exit 1; }
for arg in "$@"; do
    case "$arg" in -*) ;; *) exec docker compose up -d --no-build "$@" ;; esac
done

# Asked of Compose, not by a fixed project name: a node may have another one.
terminals="$(docker compose ps -q tmux)"
if [ -n "$terminals" ]; then
    if sessions="$(docker exec -u 1000:1000 "$terminals" tmux list-sessions -F '#{session_name}' 2>/dev/null)"; then
        count="$(printf '%s' "$sessions" | grep -c . || true)"
    else
        count="an unknown number of"
    fi
    if [ "$count" != 0 ]; then
        # First into a variable: an empty list would mean every service to `up`.
        others="$(docker compose config --services)"
        others="$(printf '%s\n' "$others" | grep -vx tmux || true)"
        [ -n "$others" ] || { echo "Compose names no other service; nothing was recreated" >&2; exit 1; }
        echo "The terminals stay as they are: $count session(s) at work. They are renewed at the next update with none at work."
        # --no-deps: the dashboard depends on tmux, and Compose would renew it along.
        # shellcheck disable=SC2086
        exec docker compose up -d --no-build --no-deps "$@" $others
    fi
fi
exec docker compose up -d --no-build "$@"
