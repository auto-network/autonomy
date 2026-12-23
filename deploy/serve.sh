#!/bin/sh
# The serving half of the entrypoint, run as the non-root "autonomy" user
# (uid 1000) after deploy/entrypoint.sh has prepared the volumes and dropped
# privileges with gosu. Runs as the SAME uid the session agents run as, so the
# worktrees, artifacts, and clones this process prepares are already owned by the
# identity the sessions use — no root-vs-agent permission gap.
set -e
cd /app
python3 -m tools.dashboard.voice_service_config

INIT_ARGS=""
if [ "${DASHBOARD_TLS:-}" = "off" ]; then
    INIT_ARGS="--no-tls"
fi

# Refuse a volume written by a newer node, then run every idempotent forward
# schema migration against the mounted volume (subsumes first-run init). Runs as
# autonomy, so the DBs and TLS keypair it creates are autonomy-owned.
python3 -m tools.portability migrate-on-mount /app/data $INIT_ARGS

SSL_ARGS=""
if [ -f "${AUTONOMY_TLS_CERT:-/app/data/tls.crt}" ] && [ -f "${AUTONOMY_TLS_KEY:-/app/data/tls.key}" ] && [ "${DASHBOARD_TLS:-}" != "off" ]; then
    SSL_ARGS="--ssl-certfile ${AUTONOMY_TLS_CERT:-/app/data/tls.crt} --ssl-keyfile ${AUTONOMY_TLS_KEY:-/app/data/tls.key}"
fi

# Provision once in the supervisor, not in each reloaded dashboard worker.
if [ "${VOICE_SIDECAR_ENABLED:-false}" = true ]; then
    python3 -m tools.dashboard.voice_service_token
fi

# Rebuild CSS on template edits (best-effort, backgrounded, never fatal).
if [ -x /usr/local/bin/tailwindcss ] && [ "${DASHBOARD_CSS_WATCH:-on}" != off ]; then
    /usr/local/bin/tailwindcss --cwd /app/tools/dashboard \
        -i tailwind.input.css -o static/tailwind.css --watch=always \
        >/app/data/tailwind.log 2>&1 &
fi

# The relay note viewer page is a generated asset like the CSS: one HTML
# file generated from its template and three vendored libraries, produced
# here once at start. Serving reads it and never generates or writes it.
python3 -m tools.dashboard.scripts.build_relay_note_viewer >/app/data/note-viewer.log 2>&1 \
    || echo "note viewer page was not generated; shared notes will not serve (see /app/data/note-viewer.log)" >&2

# The plain-HTTP listener beside the TLS one (tools/dashboard/plain_listener.py):
# the first onboarding screen opens on http://localhost without a certificate
# interstitial, and the service gateway proxies the published dashboard route to
# it. docker-compose.yml publishes it as ${DASHBOARD_HTTP_PORT:-80}. "off" disables.
export DASHBOARD_PLAIN_PORT="${DASHBOARD_PLAIN_PORT:-8081}"

# Hot-reload the code from the autonomy-code volume, same as the dev box.
# tools/graph/cli.py is the graph command-line tool; the dashboard worker never
# imports it (only the CLI's own entry point, plugin_cli and mission_cmd do), so
# a change to it alone must not restart the dashboard (5 of 41 landings in the
# 24 hours to 2026-10-01 05:55Z did).
export DASHBOARD_RESTART_TOKEN="${DASHBOARD_RESTART_TOKEN:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')}"
set --
if [ "${DASHBOARD_RELOAD:-on}" != off ]; then
    set -- --reload \
    --reload-dir tools/dashboard \
    --reload-dir tools/graph \
    --reload-dir tools/network \
    --reload-dir tools/vault \
    --reload-dir agents \
    --reload-dir tools/summaryview \
    --reload-dir tools/disclosure \
    --reload-dir tools/landing \
    --reload-exclude 'tools/dashboard/tests/*' \
    --reload-exclude 'tools/graph/tests/*' \
    --reload-exclude 'tools/vault/tests/*' \
    --reload-exclude 'tools/summaryview/tests/*' \
    --reload-exclude 'tools/disclosure/tests/*' \
    --reload-exclude 'tools/landing/tests/*' \
    --reload-exclude 'agents/tests/*' \
    --reload-exclude 'tools/graph/cli.py' \
    --reload-exclude '**/__pycache__/*'
fi
exec python3 -m tools.dashboard.reload_with_notice tools.dashboard.server:app \
    --host "${DASHBOARD_HOST:-0.0.0.0}" \
    --port "${DASHBOARD_PORT:-8080}" \
    "$@" \
    --timeout-graceful-shutdown 5 \
    --no-access-log \
    $SSL_ARGS
