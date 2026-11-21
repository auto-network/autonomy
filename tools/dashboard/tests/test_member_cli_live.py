"""member.mjs against the whole dashboard app, sign-in gate enforcing (auto-d6z4b).

The older Node drivers were only ever run against a bare
``Starlette(routes=network_routes.ROUTES)`` with no identity middleware, so
they never had to authenticate. This test serves the real assembled app (the
``test_app`` fixture) over HTTPS with an enrolled password identity, proves an
anonymous call is refused, and then drives ``member.mjs`` with the operator
cookie it obtains the way ``tools/vault/warm_client.py`` does: define a role,
mint a two-use invitation, and admit a second persona's claim.

``found`` is not driven here: its set-up phases register at the registry and
mint a serve certificate, which this process cannot host. It is proven on a
real test node (auto-laqyb).
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tools.dashboard import org_authority
from tools.graph import org_ops
from tools.graph.db import GraphDB
from tools.network.idkit import KeyPair
from tools.network.idkit.persona import derive_persona
from tools.network.idkit.root_factor_policy import mint_password_armor
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger
from tools.vault.personal_object import derive_delegate_audited_recipient

REPO_ROOT = Path(__file__).resolve().parents[3]
MEMBER = REPO_ROOT / "tools/dashboard/static/js/ceremony/node/member.mjs"
OPERATOR_SEED = bytes(reversed(range(32)))
JOINER_SEED = bytes((i * 7 + 3) % 251 for i in range(32))
PASSWORD = "member-cli-test-password"
SLUG = "member-cli-live"
ORG_ID = "019c0000-0000-7000-8000-000000000404"

# The joiner's claim, submitted with the operator's cookie: on a live node the
# claim routes are not public (route_policy), because a real joiner arrives over
# the relay's org:join channel instead. The event is persona-signed either way.
CLAIM_HELPER = """
import { webcrypto } from 'node:crypto';
if (!globalThis.crypto) globalThis.crypto = webcrypto;
const { signIn } = await import(process.env.MEMBER_URL);
const { getClaimContext, mintMemberClaim, submitClaim } = await import(process.env.CLAIM_URL);
const server = process.env.SERVER;
const { fetchImpl } = await signIn(server, process.env.AUTONOMY_PERSONAL_PASSPHRASE);
const seed = Uint8Array.from(process.env.JOINER_SEED_HEX.match(/../g).map((b) => parseInt(b, 16)));
const transport = { fetch: fetchImpl, serverUrl: server };
const org = process.env.ORG;
const inviteRef = process.env.INVITE_REF;
const ctx = await getClaimContext({ transport, orgSlug: org, inviteRef });
const context = { transport, orgSlug: org, genesisId: process.env.GENESIS, heads: ctx.heads,
                  maxHlc: ctx.max_hlc || [Date.now(), 0] };
const minted = await mintMemberClaim({ context, personalRootSeed: seed, inviteRef,
  token: process.env.BEARER, profile: { display_name: 'Joiner' }, kemSeed: seed });
const submitted = await submitClaim({ context, event: minted.event });
process.stdout.write(JSON.stringify({ status: submitted && submitted.status }) + '\\n');
process.exit(0);
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _self_signed(tmp_path: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "server.crt", tmp_path / "server.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    return cert_path, key_path


@contextmanager
def _live_tls_server(app, tmp_path: Path):
    cert_path, key_path = _self_signed(tmp_path)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error", lifespan="off",
        ssl_certfile=str(cert_path), ssl_keyfile=str(key_path)))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and thread.is_alive() and time.time() < deadline:
        time.sleep(0.02)
    assert server.started
    try:
        # The unlock binds to a host name, never an IP (unlock_routes), as on a
        # node where member.mjs runs against https://localhost:8080.
        yield f"https://localhost:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _get_status(url: str) -> int:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        return urllib.request.urlopen(url, context=ctx, timeout=10).status
    except urllib.error.HTTPError as error:
        return error.code


def _node(args: list[str], env: dict) -> dict:
    proc = subprocess.run(["node", *args], cwd=REPO_ROOT, env=env,
                          capture_output=True, text=True, timeout=120)
    lines = [line for line in proc.stdout.splitlines() if line.startswith("{")]
    assert lines, proc.stderr or proc.stdout
    result = json.loads(lines[-1])
    assert proc.returncode == 0 and result.get("ok", True), (result, proc.stderr)
    return result


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_member_cli_signs_in_and_drives_invite_and_admit(test_app, tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    org_authority._fold_cache.clear()
    orgs_dir = Path(os.environ["AUTONOMY_ORGS_DIR"])
    monkeypatch.setenv("GRAPH_ORG", SLUG)
    monkeypatch.delenv("DASHBOARD_AUTH", raising=False)

    # The node's operator: a password identity whose root is OPERATOR_SEED.
    root = KeyPair.from_private_hex(OPERATOR_SEED.hex())
    with TestClient(test_app, base_url="https://localhost") as client:
        enrolled = client.post("/api/identity/personal", json={
            "display_name": "Operator",
            "delegate_audited_public_key": derive_delegate_audited_recipient(OPERATOR_SEED)[1],
            "armored_private_key": mint_password_armor(root, PASSWORD, iterations=10_000),
        })
        assert enrolled.status_code == 200, enrolled.text

    # A founded organization this operator owns, as lesser-role-join does it.
    GraphDB.create_org_db(SLUG, root=orgs_dir, org_id=ORG_ID).close()
    org_root = KeyPair.generate()
    with LedgerStore(org_ledger_db_path(SLUG)) as store:
        founded = found_org_ledger(
            store, org_id=ORG_ID, org_root=org_root, personal_root_seed=OPERATOR_SEED,
            now=int(time.time() * 1000) - 10_000)
    org_ops._seal_org_root_setting(SLUG, org_root, OPERATOR_SEED)
    GraphDB.close_all_pooled()
    joiner = derive_persona(JOINER_SEED, founded.genesis_id)

    env = {**os.environ, "AUTONOMY_PERSONAL_PASSPHRASE": PASSWORD,
           "NODE_TLS_REJECT_UNAUTHORIZED": "0"}
    with _live_tls_server(test_app, tmp_path) as server:
        # Anonymous: refused. The gate is really enforcing.
        assert _get_status(f"{server}/api/network/ledger/heads?org={SLUG}") == 401

        common = ["--server", server, "--insecure"]
        _node([str(MEMBER), "define-role", *common, "--org", SLUG,
               "--name", "member", "--threshold", "1"], env)
        invite = _node([str(MEMBER), "invite", *common, "--org", SLUG, "--role", "member",
                        "--max-uses", "2", "--ttl-seconds", "3600"], env)
        assert invite["genesis_id"] == founded.genesis_id
        assert len(invite["invite_ref"]) == 64 and invite["bearer"]

        claim_env = {
            **env, "SERVER": server, "ORG": SLUG, "GENESIS": founded.genesis_id,
            "INVITE_REF": invite["invite_ref"], "BEARER": invite["bearer"],
            "JOINER_SEED_HEX": JOINER_SEED.hex(), "MEMBER_URL": MEMBER.as_uri(),
            "CLAIM_URL": (MEMBER.parent.parent / "claim.js").as_uri(),
        }
        _node(["--input-type=module", "-e", CLAIM_HELPER], claim_env)
        admitted = _node([str(MEMBER), "admit", *common, "--org", SLUG,
                          "--invite-ref", invite["invite_ref"],
                          "--persona", joiner.public_hex], env)
        assert admitted["persona_pub"] == joiner.public_hex

    GraphDB.close_all_pooled()
    with LedgerStore(org_ledger_db_path(SLUG)) as store:
        state = store.fold(now=int(time.time() * 1000))
    assert joiner.public_hex in state.members, sorted(state.members)
    assert state.invite_uses[invite["invite_ref"]]["max_uses"] == 2
