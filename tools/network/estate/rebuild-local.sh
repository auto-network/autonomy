#!/usr/bin/env bash
set -euo pipefail
umask 077
export APP_DIR=/repo PYTHON=/venv/bin/python PYTHONPATH=/repo PYTHONDONTWRITEBYTECODE=1
deploy=/repo/tools/network/registry/deploy
work=$(mktemp -d)
export CREDENTIALS_DIRECTORY="$work/credentials"
export REGISTRY_DB_PATH="$work/source.db" REGISTRY_BACKUP_STATUS_DIR="$work/backup-status"
mkdir "$CREDENTIALS_DIRECTORY"
pids=()
cleanup() {
    if ((${#pids[@]})); then
        kill "${pids[@]}" 2>/dev/null || true
        wait "${pids[@]}" 2>/dev/null || true
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT

seed() {
    printf '%s\n' "$work/restic" >"$CREDENTIALS_DIRECTORY/repository"
    for key in restic-password access-key-id secret-access-key; do
        printf '%s\n' synthetic-rebuild >"$CREDENTIALS_DIRECTORY/$key"
    done
    restic -r "$work/restic" -p "$CREDENTIALS_DIRECTORY/restic-password" init
    "$PYTHON" - "$work" <<'PY'
import sys
import time
from pathlib import Path
from uuid import uuid4

from tools.network.idkit import KeyPair
from tools.network.registry.store import RegistryStore
from tools.network.registry.testkit import mint_store_link

work = Path(sys.argv[1])
store = RegistryStore(str(work / "source.db"))
org = str(uuid4())
now = int(time.time())
root = KeyPair.generate()
store.create_org(org, root.public_hex, "none", None, now=now, expires_at=now + 3600)
(work / "org").write_text(org)
(work / "root").write_text(root.private_hex)
(work / "link").write_text(mint_store_link(store, org, str(uuid4())))
(work / "expired").write_text(mint_store_link(store, org, str(uuid4()), expires_at=now - 1))
store.close()
PY
    bash "$deploy/backup-registry.sh"
}

restore() {
    local scratch database
    scratch=$(mktemp -d "$work/restore.XXXXXX")
    bash "$deploy/restore-registry.sh" "$scratch" "$1" >&2 || return
    database=$(find "$scratch" -name registry.db -type f -print -quit)
    install "$database" "$work/registry.next" || return
    mv -f "$work/registry.next" "$work/registry.db"
}

check_registry() {
    "$PYTHON" -m tools.network.registry --db "$work/registry.db" --host 127.0.0.1 --port 8477 &
    pids+=("$!")
    for attempt in {1..50}; do
        if curl -fsS http://127.0.0.1:8477/healthz >/dev/null 2>&1; then break; fi
        sleep 0.1
    done
    if ! curl -fsS --max-time 2 http://127.0.0.1:8477/healthz >/dev/null; then
        echo "Registry did not answer on port 8477" >&2
        return 1
    fi
    "$PYTHON" "$deploy/smoke.py" http://127.0.0.1:8477
    curl -fsS "http://127.0.0.1:8477/v1/links/$(<"$work/link")/envelope" >/dev/null
    [[ $(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8477/v1/links/$(<"$work/expired")/envelope") == 404 ]]
}

check_tunnel() {
    "$PYTHON" - "$work" <<'PYTHON'
import asyncio
import sys
import time
from pathlib import Path
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.relaykit.connector import TunnelConnector
from tools.network.registry.deploy.smoke import channel_rungs

async def main():
    work = Path(sys.argv[1])
    org = (work / "org").read_text()
    root = KeyPair.from_private_hex((work / "root").read_text())
    serving = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(root, serving.public_hex, scope=("tunnel:serve",), org=org,
                      subject=Subject("persona", "ab" * 32),
                      not_before=now - 1, not_after=now + 300)
    link_key = KeyPair.generate()
    token = (work / "link").read_text()

    async def artifact_header(request_token, message):
        if request_token != token or message != b'{"v": 1, "op": "head"}':
            raise ValueError("Unexpected synthetic viewer request")
        return b'{"status":"ok","serialized_size":1}'

    def authorize(request_token):
        if request_token != token:
            raise PermissionError("Unexpected synthetic link")
        return {"protocol": "public-link", "key": link_key}

    connector = TunnelConnector("ws://127.0.0.1:8477", org, serving, cert,
                                handler=artifact_header, machine_key=KeyPair.generate(),
                                channel_authorization_for=authorize)
    task = asyncio.create_task(connector.run())
    try:
        await asyncio.wait_for(connector.connected.wait(), timeout=10)
        print("RelayKit tunnel authenticated against the restored binding")
        await asyncio.wait_for(
            channel_rungs("http://127.0.0.1:8477", token, link_key.public_hex), timeout=10)

    finally:
        connector.stop()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

asyncio.run(main())
PYTHON
}

check_edge() {
    mkdir "$work/pages"
    cp tools/network/registry/bootloader/landing.html "$work/pages/index.html"
    cat >"$work/Caddyfile" <<CADDY
{
    admin off
    skip_install_trust
    auto_https disable_redirects
}
https://localhost:8443 {
    tls internal
    root * $work/pages
    file_server
}
CADDY
    XDG_DATA_HOME="$work/caddy-data" caddy run --config "$work/Caddyfile" --adapter caddyfile &
    pids+=("$!")
    "$PYTHON" -m tools.network.registry.dns_server --bind 127.0.0.1 --port 8053 \
        --relay-ip 192.0.2.1 --registry-url http://127.0.0.1:8477 &
    pids+=("$!")
    local ca="$work/caddy-data/caddy/pki/authorities/local/root.crt"
    for attempt in {1..50}; do
        if curl -fsS --cacert "$ca" https://localhost:8443/ -o "$work/page" 2>/dev/null; then break; fi
        sleep 0.1
    done
    if [[ ! -s "$work/page" ]]; then
        echo "Caddy did not serve the landing page over test TLS" >&2
        return 1
    fi
    cmp tools/network/registry/bootloader/landing.html "$work/page"
    local answer
    for attempt in {1..50}; do
        answer=$(dig +notcp +short +time=1 +tries=1 @127.0.0.1 -p 8053 serve.auto.network A || true)
        if [[ $answer == 192.0.2.1 ]]; then break; fi
        sleep 0.1
    done
    if [[ $answer != 192.0.2.1 ]]; then
        echo "Authoritative DNS did not answer on UDP port 8053" >&2
        return 1
    fi
    for transport in +notcp +tcp; do
        if [[ $(dig "$transport" +short +time=2 +tries=1 @127.0.0.1 -p 8053 serve.auto.network A) != 192.0.2.1 ]]; then
            echo "Unexpected authoritative DNS response ($transport)" >&2
            return 1
        fi
    done
}


check_turn() {
    turnserver -n --listening-ip=127.0.0.1 --relay-ip=127.0.0.1 \
        --listening-port=3478 --min-port=49160 --max-port=49200 \
        --realm=rebuild.test --lt-cred-mech --user=rebuild:synthetic \
        --relay-threads=1 --allow-loopback-peers --no-tls --no-dtls --no-cli \
        --pidfile="$work/turn.pid" --log-file=stdout >"$work/turn.log" 2>&1 &
    pids+=("$!")
    for attempt in {1..50}; do
        if timeout 1 turnutils_stunclient -p 3478 127.0.0.1 >/dev/null 2>&1; then break; fi
        sleep 0.1
    done
    timeout 15 turnutils_uclient -y -c -m 1 -n 4 -u rebuild -w synthetic 127.0.0.1 \
        >"$work/turn-client.log" 2>&1 || {
        cat "$work/turn.log" "$work/turn-client.log"
        return 1
    }
    cat "$work/turn-client.log"
    grep -Eq 'Total lost packets 0 ' "$work/turn-client.log"
}

reject_damage() {
    local scratch database before snapshot
    scratch=$(mktemp -d "$work/damage.XXXXXX")
    bash "$deploy/restore-registry.sh" "$scratch" "$good"
    database=$(find "$scratch" -name registry.db -type f -print -quit)
    printf 'damage' >>"$database"
    restic -r "$work/restic" -p "$CREDENTIALS_DIRECTORY/restic-password" backup \
        --host auto-network-registry --tag service=auto-network-registry "$scratch"
    snapshot=$(restic -r "$work/restic" -p "$CREDENTIALS_DIRECTORY/restic-password" \
        snapshots --latest 1 --json --path "$scratch" | "$PYTHON" -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')
    before=$(sha256sum "$work/registry.db")
    if restore "$snapshot" >"$work/damage.log" 2>&1; then
        echo "Damaged snapshot was accepted" >&2
        return 1
    fi
    cat "$work/damage.log"
    grep -q "snapshot metadata mismatch for sha256" "$work/damage.log"
    [[ $(sha256sum "$work/registry.db") == "$before" ]]
}

echo "Create synthetic backup"
time seed
read -r timestamp good <"$REGISTRY_BACKUP_STATUS_DIR/last-success"
echo "Snapshot time $timestamp"
for run in first repeat; do
    echo "Restore ($run)"
    time restore "$good"
    echo "Registry and restored link checks ($run)"
    time check_registry
    echo "RelayKit connection ($run)"
    time check_tunnel
    echo "DNS, TLS and landing page checks ($run)"
    time check_edge
    echo "TURN UDP traffic ($run)"
    time check_turn
    kill "${pids[@]}"
    wait "${pids[@]}" 2>/dev/null || true
    pids=()
    rm -f "$work/registry.db-wal" "$work/registry.db-shm" "$work/turn.pid"
    rm -rf "$work/pages" "$work/page"
done
echo "Refuse a damaged snapshot"
time reject_damage
echo "Local checks passed. Dashboard application and policy pages require separate verification."
