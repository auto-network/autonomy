#!/bin/bash
# Host-side helpers for the shared-folder 20-member demo on SJC-4 (auto-laqyb).
# Sourced as root on the host. Test node n is fc-vm 1000+n; its state is in
# /opt/firecracker/testnodes/t<n>/ (password), as fc-testnode up leaves it.
FC=/opt/firecracker; export PATH=$FC/bin:$PATH
STATE=$FC/testnodes; DASH=autonomy-dashboard-1
MEMBER=tools/dashboard/static/js/ceremony/node/member.mjs
idx() { echo $((1000 + $1)); }
ip_of() { fc-vm ip "$(idx "$1")"; }

# member <n> <subcommand> [args...]: member.mjs as node n's operator, inside
# node n's guest. The node image carries no Node.js, so it runs in the session
# image (which does) on the node's compose network, against the dashboard by
# its service name: the unlock refuses an IP-address origin. The code is the
# node's own (the autonomy-code volume, read-only). The password goes in on
# stdin, never on a command line.
member() {
  local n=$1; shift
  python3 -c 'import json,sys; print(json.dumps({"AUTONOMY_PERSONAL_PASSPHRASE": open(sys.argv[1]).read().rstrip("\n")}))' \
      "$STATE/t$n/password" \
    | fc-exec "$(idx "$n")" --timeout 1200 --env-stdin -- \
        docker run --rm -e AUTONOMY_PERSONAL_PASSPHRASE --network autonomy_default \
          -v autonomy_autonomy-code:/app:ro -w /app --entrypoint node autonomy-session-platform \
          "$MEMBER" "$@" --server https://dashboard:8080 --insecure
}

# direct <n>: the direct fleet-sync tier, which a node leaves off by default
# (fleet_direct_config: port 0 on 127.0.0.1; compose publishes only 8080).
# Listen on 9410 in the dashboard container, publish it on the guest, and
# advertise the guest's own address, as deploy/harness/onboarding.compose.yaml
# does for its two members.
direct() {
  local n=$1 ip; ip=$(ip_of "$n")
  fc-exec "$(idx "$n")" --timeout 600 -- sh -c "cat > /opt/autonomy/docker-compose.override.yml <<YML
services:
  dashboard:
    ports:
      - \"9410:9410\"
    environment:
      AUTONOMY_FLEET_DIRECT_LISTEN: 0.0.0.0:9410
      AUTONOMY_FLEET_ADVERTISE_ADDRS: ws://$ip:9410
YML
cd /opt/autonomy && docker compose up -d --no-build dashboard >/dev/null 2>&1; echo t$n override written"
}

# healthy <n>: the dashboard answers.
healthy() { curl -sk --max-time 3 -o /dev/null -w '%{http_code}' "https://$(ip_of "$1"):8080/healthz"; }

# warm <n>: the product's headless unlock (tools/vault/warm_client) inside the
# dashboard container, as fc-testnode's onboarding does: needed again after a
# dashboard restart, which drops the vault keys held in memory.
warm() {
  local n=$1
  python3 -c 'import json,sys; print(json.dumps({"PW": open(sys.argv[1]).read().rstrip("\n")}))' \
      "$STATE/t$n/password" \
    | fc-exec "$(idx "$n")" --timeout 600 --env-stdin -- \
        docker exec -u autonomy -w /app -e PYTHONPATH=/app -e PW -e DASHBOARD_API=https://localhost:8080 "$DASH" \
        python3 -m tools.vault.warm_client
}

# dash_py <n> <code> [args...]: Python in node n's dashboard container.
dash_py() { local n=$1 code=$2; shift 2; fc-exec "$(idx "$n")" --timeout 600 -- docker exec -u autonomy -w /app -e PYTHONPATH=/app "$DASH" python3 -c "$code" "$@"; }
