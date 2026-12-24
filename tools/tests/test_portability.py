"""End-to-end acceptance for portable node-volume snapshot and restore."""

from __future__ import annotations
from tools.network.idkit.root_factor_policy import mint_password_armor, open_armor_with_password

import dataclasses
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tarfile
import time
from pathlib import Path

import pytest

from tools.data_paths import STORE_MANIFEST
from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.models import Source
from tools.network.idkit import (
    KeyPair,
    Subject,
    derive_persona,
    issue_cert,
    verify_signature,
)
from tools.network.ledger.found import found_org_ledger
from tools.network.ledger.store import LedgerStore
from tools.portability import (
    PortabilityError,
    SNAPSHOT_MANIFEST,
    VOLUME_SCHEMA_VERSION,
    VOLUME_STAMP,
    create_snapshot,
    migrate_on_mount,
    restore_snapshot,
)

PERSONAL_PASSPHRASE = "portable-personal-password"
ORG_PASSPHRASE = "portable-organization-password"
PORTABLE_ORG_UUID = "018f6b2a-7c4d-7e11-8a3b-9d5c1e2f4a6b"


@pytest.fixture(autouse=True)
def _clear_store_environment(monkeypatch):
    for store in STORE_MANIFEST:
        if store.env:
            monkeypatch.delenv(store.env, raising=False)
    monkeypatch.delenv("AUTONOMY_REFUSE_REAL_DATA_FALLBACK", raising=False)
    yield

    # Initializers intentionally keep process-lifetime connections. Tests
    # migrate several scratch volumes in one process, so close those pools.
    from tools.dashboard.dao import auth_db, dashboard_db, identity_sessions

    for module in (auth_db, dashboard_db):
        conn = getattr(module, "_conn", None)
        if conn is not None:
            conn.close()
            module._conn = None
    for conn, _lock in identity_sessions._connections.values():
        conn.close()
    identity_sessions._connections.clear()


def _seed_serving_credential(volume, *, personal_seed, delegate, cert,
                             persona_pub, org_root_pub) -> str:
    """Write one machine's serving credential into *volume* the way the
    product writes it, and return the vault row key.

    Three rows, through the real settings path with the volume as the data
    root: the registry binding (the serve-cert row is keyed by its org uuid),
    this machine's ``autonomy.machine.serve-cert`` row, and the sealed
    ``autonomy.machine.vault.audited`` row holding the key. The audited seal
    is a cold write to the operator's published delegate recipient, so no
    warm vault is needed here — only at the read, which is what the restored
    node has to do.
    """
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB
    from tools.graph.schemas.machine_serve_cert import (
        MACHINE_SERVE_CERT_REVISION,
        MACHINE_SERVE_CERT_SET_ID,
        serving_key_vault_key,
    )
    from tools.graph.schemas.machine_vault import (
        MACHINE_VAULT_AUDITED_REVISION,
        MACHINE_VAULT_AUDITED_SET_ID,
    )
    from tools.graph.schemas.network_identity import (
        NETWORK_BINDING_REVISION,
        NETWORK_BINDING_SET_ID,
    )
    from tools.graph.schemas.vault_policy_class import VAULT_POLICY_CLASS_SET_ID
    from tools.vault.key_holder import _scoped_db
    from tools.vault.personal_object import derive_delegate_audited_recipient
    from tools.vault.store import VaultStore

    previous = os.environ.get("AUTONOMY_DATA_ROOT")
    os.environ["AUTONOMY_DATA_ROOT"] = str(volume)
    try:
        GraphDB.close_all_pooled()
        settings_ops.upsert_by_key(
            NETWORK_BINDING_SET_ID,
            NETWORK_BINDING_REVISION,
            "registry.invalid",
            {
                "org_uuid": PORTABLE_ORG_UUID,
                "root_pub": org_root_pub,
                "registry_url": "https://registry.invalid",
                "recovery_policy": {"mode": "none"},
                "binding_expires_at": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86_400)
                ),
            },
            org="autonomy",
        )
        _, recipient_public = derive_delegate_audited_recipient(personal_seed)
        with VaultStore(_scoped_db(VAULT_POLICY_CLASS_SET_ID, None)) as store:
            store.put_delegate_audited_recipient(recipient_public)
        vault_key = serving_key_vault_key(PORTABLE_ORG_UUID, delegate.public_hex)
        settings_ops.write_by_key(
            MACHINE_VAULT_AUDITED_SET_ID,
            MACHINE_VAULT_AUDITED_REVISION,
            vault_key,
            {"value": delegate.private_hex},
            org="machine",
        )
        settings_ops.upsert_by_key(
            MACHINE_SERVE_CERT_SET_ID,
            MACHINE_SERVE_CERT_REVISION,
            PORTABLE_ORG_UUID,
            {
                "cert": cert.to_json().decode("ascii"),
                "persona_pub": persona_pub,
                "not_after": cert.not_after,
                "child_pub": delegate.public_hex,
                "vault_key": vault_key,
            },
            org="machine",
        )
        GraphDB.close_all_pooled()
    finally:
        if previous is None:
            os.environ.pop("AUTONOMY_DATA_ROOT", None)
        else:
            os.environ["AUTONOMY_DATA_ROOT"] = previous
        settings_ops.set_personal_delegate_audited_key(None)
    return vault_key


def _seed_node(volume: Path) -> dict:
    migrate_on_mount(volume, tls=False)

    # Personal root material: a real passphrase-encrypted root whose seed also
    # derives the founder persona below.  The round-trip therefore proves key
    # continuity, not merely preservation of an opaque fixture string.
    personal = volume / "personal.db"
    personal_seed = bytes.fromhex("34" * 32)
    personal_root = KeyPair.from_private_hex(personal_seed.hex())
    identity_payload = json.dumps({
        "root_pub": personal_root.public_hex,
        "armored_private_key": mint_password_armor(
            personal_root,
            PERSONAL_PASSPHRASE,
            iterations=10_000,
        ),
        "recovery": {"threshold": 2},
    }, sort_keys=True)
    with sqlite3.connect(personal) as conn:
        conn.execute(
            "INSERT INTO settings("
            "id,set_id,schema_revision,key,payload,created_at,updated_at,"
            "publication_state"
            ") VALUES(?,?,?,?,?,?,?,?)",
            (
                "portable-identity",
                "autonomy.identity.portability",
                1,
                "default",
                identity_payload,
                "2026-07-26T00:00:00Z",
                "2026-07-26T00:00:00Z",
            "canonical",
            ),
        )

    # A real founded org ledger proves memberships survive, not merely bytes.
    org_root = KeyPair.generate()
    with LedgerStore(volume / "orgs" / "autonomy.db") as store:
        founded = found_org_ledger(
            store,
            org_id=PORTABLE_ORG_UUID,
            org_root=org_root,
            personal_root_seed=personal_seed,
            now=1_720_000_000_000,
        )
        assert founded.founder_persona_pub in store.fold().members
    org_db = volume / "orgs" / "autonomy.db"
    GraphDB(org_db).close()
    org_key_payload = json.dumps({
        "root_pub": org_root.public_hex,
        "armored_private_key": mint_password_armor(
            org_root,
            ORG_PASSPHRASE,
            iterations=10_000,
        ),
    }, sort_keys=True)
    with sqlite3.connect(org_db) as conn:
        conn.execute(
            "INSERT INTO settings("
            "id,set_id,schema_revision,key,payload,created_at,updated_at,"
            "publication_state"
            ") VALUES(?,?,?,?,?,?,?,?)",
            (
                "portable-org-key",
                "autonomy.network.org-key",
                1,
                "default",
                org_key_payload,
                "2026-07-26T00:00:00Z",
                "2026-07-26T00:00:00Z",
            "canonical",
            ),
        )

    # The serving credential as the product has stored it since 2026-09-20
    # (graph://67d0aa5f-885): this machine's serve-cert row and a machine-vault
    # row holding the delegate key, both machine-homed, plus the registry
    # binding the serve-cert row is keyed by. No key file exists anywhere --
    # the key is released into ramfs at connector launch, which is tmpfs and
    # deliberately does NOT travel in a snapshot. Written through the product's
    # own settings path so the seal, the routing and the schema are real.
    delegate = KeyPair.generate()
    now = int(time.time())
    # The serving delegate is issued BY the org persona, directly (the schema
    # requires depth 1 from persona_pub), never by the org root.
    persona = derive_persona(personal_seed, founded.genesis_id)
    assert persona.public_hex == founded.founder_persona_pub
    cert = issue_cert(
        persona,
        delegate.public_hex,
        scope=("tunnel:serve",),
        org=PORTABLE_ORG_UUID,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 60,
        not_after=now + 86_400,
    )
    # No viewer certificate: it is retired (graph://807b4e11-3e9); a viewer
    # verifies the per-link channel key instead.
    vault_key = _seed_serving_credential(
        volume,
        personal_seed=personal_seed,
        delegate=delegate,
        cert=cert,
        persona_pub=persona.public_hex,
        org_root_pub=org_root.public_hex,
    )

    graph = GraphDB(volume / "personal.db")
    graph.insert_source(Source(
        id="portable-source",
        type="note",
        platform="local",
        title="Portable content",
        file_path="note:portable",
        metadata={},
    ))
    graph.close()

    with sqlite3.connect(volume / "dashboard.db") as conn:
        conn.execute(
            "INSERT INTO tmux_sessions("
            "tmux_name,type,project,state,created_at,last_activity"
            ") VALUES(?,?,?,?,?,?)",
            ("portable-session", "container", "autonomy", "ENDED", 1.0, 1.0),
        )

    (volume / "tls.key").write_bytes(b"same-private-tls-key")
    (volume / "tls.key").chmod(0o600)
    (volume / "tls.crt").write_bytes(b"same-public-tls-cert")
    (volume / "agent-runs" / "portable-run").mkdir()
    (volume / "agent-runs" / "portable-run" / "result.json").write_text(
        '{"status":"complete"}\n',
        encoding="utf-8",
    )
    (volume / "session-traces" / "portable.jsonl").write_text(
        '{"turn":1}\n',
        encoding="utf-8",
    )

    return {
        "identity_payload": identity_payload,
        "org_key_payload": org_key_payload,
        "founder": founded.founder_persona_pub,
        "genesis": founded.genesis_id,
        "serve_child_pub": delegate.public_hex,
        "serve_key_hex": delegate.private_hex,
        "serve_vault_key": vault_key,
    }


def _assert_same_node(volume: Path, expected: dict) -> None:
    with sqlite3.connect(volume / "personal.db") as conn:
        row = conn.execute(
            "SELECT payload FROM settings WHERE id='portable-identity'"
        ).fetchone()
    assert row == (expected["identity_payload"],)
    identity = json.loads(row[0])
    personal_root = open_armor_with_password(
        identity["armored_private_key"],
        PERSONAL_PASSPHRASE,
    )
    assert personal_root.public_hex == identity["root_pub"]
    restored_persona = derive_persona(
        bytes.fromhex(personal_root.private_hex),
        expected["genesis"],
    )
    assert restored_persona.public_hex == expected["founder"]

    with LedgerStore(volume / "orgs" / "autonomy.db") as store:
        state = store.fold()
        assert expected["founder"] in state.members
        genesis = next(
            event for event in store.events()
            if event.payload["type"] == "genesis"
        )
        assert genesis.event_id == expected["genesis"]
    with sqlite3.connect(volume / "orgs" / "autonomy.db") as conn:
        row = conn.execute(
            "SELECT payload FROM settings WHERE id='portable-org-key'"
        ).fetchone()
    assert row == (expected["org_key_payload"],)
    org_identity = json.loads(row[0])
    org_root = open_armor_with_password(
        org_identity["armored_private_key"],
        ORG_PASSPHRASE,
    )
    assert org_root.public_hex == org_identity["root_pub"] == state.root
    proof = b"portable-node-constitutional-proof"
    verify_signature(org_root.public_hex, org_root.sign_hex(proof), proof)

    with sqlite3.connect(volume / "personal.db") as conn:
        row = conn.execute(
            "SELECT title FROM sources WHERE id='portable-source'"
        ).fetchone()
    assert row == ("Portable content",)

    with sqlite3.connect(volume / "dashboard.db") as conn:
        row = conn.execute(
            "SELECT state FROM tmux_sessions WHERE tmux_name='portable-session'"
        ).fetchone()
    assert row == ("ENDED",)
    assert not (volume / "tls.key").exists() and not (volume / "tls.crt").exists()
    # The serving key is a sealed machine-vault row, not a file: nothing
    # under network/ carries key material on either node any more.
    assert not list((volume / "network").glob("*.key"))


def test_snapshot_restore_to_fresh_node_preserves_identity_membership_and_data(
    tmp_path,
    monkeypatch,
):
    node_a = tmp_path / "node-a"
    expected = _seed_node(node_a)
    artifact = tmp_path / "portable.tar.gz"

    manifest = create_snapshot(node_a, artifact, quiesced=True)
    assert manifest["consistency"] == "quiesced"
    assert manifest["volume_schema_version"] == VOLUME_SCHEMA_VERSION
    assert [row["key"] for row in manifest["stores"]] == [
        store.key for store in STORE_MANIFEST
    ]

    node_b = tmp_path / "node-b"
    restored = restore_snapshot(artifact, node_b)
    assert restored["snapshot_id"] == manifest["snapshot_id"]
    for row in manifest["files"]:
        path = node_b / row["path"]
        assert path.is_file()
        assert path.stat().st_size == row["size"]

    # Startup migration on the fresh node is idempotent and leaves its
    # cryptographic identity, ledger membership, graph, config, and keys intact.
    stamp_before = (node_b / VOLUME_STAMP).read_bytes()
    report = migrate_on_mount(node_b, tls=False)
    assert report["from_version"] == report["to_version"] == VOLUME_SCHEMA_VERSION
    assert (node_b / VOLUME_STAMP).read_bytes() == stamp_before
    _assert_same_node(node_b, expected)
    migrate_on_mount(node_b, tls=True)      # and makes the TLS pair the copy went without
    assert "PRIVATE KEY" in (node_b / "tls.key").read_text()

    # The row resolves under C, not A, and its inline cert still matches the
    # byte-identical restored delegate key.
    from tools.dashboard import link_serving_supervisor as supervisor

    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(node_b / "orgs"))
    monkeypatch.setenv("AUTONOMY_NETWORK_KEY_DIR", str(node_b / "network"))
    GraphDB.close_all_pooled()
    state = supervisor.serve_cert_state("autonomy")
    assert state["status"] == "ok"
    assert state["vault_key"] == expected["serve_vault_key"]
    assert state["child_pub"] == expected["serve_child_pub"]
    assert state["work_base"].startswith(str(node_b / "network"))
    assert not state["work_base"].startswith(str(node_a))

    # The key itself travels sealed inside the machine store, and opens on the
    # restored node once ITS vault is warm — byte-identical to A's. A cold
    # restored node holds the row and cannot open it, which is the design
    # (a reboot fails closed), so the warm step is explicit here.
    from tools.vault.personal_object import derive_delegate_audited_recipient
    recipient_private, _ = derive_delegate_audited_recipient(
        bytes.fromhex("34" * 32)
    )
    settings_ops.set_personal_delegate_audited_key(recipient_private)
    try:
        assert supervisor.serving_key_hex(state) == expected["serve_key_hex"]
    finally:
        settings_ops.set_personal_delegate_audited_key(None)

    materialized_cert = Path(supervisor._materialize_cert(
        state["work_base"], state["cert"]
    ))
    assert materialized_cert.parent == node_b / "network"
    assert materialized_cert.read_text() == state["cert"]


def test_snapshot_requires_explicit_quiescence_and_never_emits_partial_artifact(
    tmp_path,
):
    volume = tmp_path / "node"
    _seed_node(volume)
    artifact = tmp_path / "refused.tar.gz"
    with pytest.raises(PortabilityError, match="quiesced"):
        create_snapshot(volume, artifact, quiesced=False)
    assert not artifact.exists()


def test_snapshot_refuses_an_uninitialized_directory(tmp_path):
    volume = tmp_path / "empty"
    volume.mkdir()
    with pytest.raises(PortabilityError, match="not an initialized node"):
        create_snapshot(
            volume,
            tmp_path / "empty.tar.gz",
            quiesced=True,
        )


def _small_node(volume: Path) -> dict[str, bytes]:
    """The least a snapshot takes for a node, with attached files where the app puts them."""
    (volume / "orgs").mkdir(parents=True)
    for name in ("personal.db", "dashboard.db", "experiments.db", "orgs/shed.db"):
        db = sqlite3.connect(volume / name)
        db.execute("create table t (x)")
        db.commit()
        db.close()
    files = {name: os.urandom(300) for name in (
        "attachments/ab/ab12.png", "experiments/d1/screenshot.png", "uploads/fleet/cd/cd34.pdf", "uploads/pasted.png",
        "orgs/attachments/ef/ef56.png", "orgs/uploads/fleet/01/0123.png", "agent-runs/s/u.jsonl")}
    for name, data in files.items():
        path = volume / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (volume / "attachments/ab/ab12.png").chmod(0o600)
    return files


def _rewritten(artifact: Path, target: Path, change) -> Path:
    """The same copy as if another release had made it: its manifest changed, whole."""
    from tools.portability import _canonical_json, _snapshot_id

    with tarfile.open(artifact) as source, tarfile.open(target, "w:gz") as out:
        for member in source.getmembers():
            data = source.extractfile(member).read() if member.isfile() else None
            if member.name == SNAPSHOT_MANIFEST:
                manifest = json.loads(data)
                manifest.pop("snapshot_id")
                change(manifest)
                manifest["snapshot_id"] = _snapshot_id(manifest)
                data = _canonical_json(manifest)
                member.size = len(data)
            out.addfile(member, io.BytesIO(data) if data is not None else None)
    return target


def test_attached_files_come_back_and_what_is_left_out_is_named(tmp_path, capsys):
    """SEEN 2026-12-24: the personal store's attachments, those from another computer and
    pictures pasted to sessions were in no snapshot, and nothing said so."""
    from tools.portability import main

    files = _small_node(tmp_path / "old")
    (tmp_path / "old/logs").mkdir()
    (tmp_path / "old/logs/dashboard.log").write_bytes(b"x" * 2_500_000)
    (tmp_path / "old/personal.db-wal").write_bytes(b"")
    (tmp_path / "old/computer_boot.state").write_text("the old computer's\n")
    (tmp_path / "old/workspace-reach-waits.json").write_text('["shed:tools"]')
    artifact = tmp_path / "copy.tar.gz"
    command = ["snapshot", str(tmp_path / "old"), str(artifact), "--quiesced"]
    assert main(command) == 0
    assert capsys.readouterr().err == "Not in this copy: logs (2 MB)\n"
    assert main(["restore", str(artifact), str(tmp_path / "new")]) == 0
    assert not (tmp_path / "new/computer_boot.state").exists()          # it would call the new computer restarted
    assert not (tmp_path / "new/workspace-reach-waits.json").exists()
    assert capsys.readouterr().err == ""
    for name, data in files.items():
        assert (tmp_path / "new" / name).read_bytes() == data, name
    assert (tmp_path / "new/attachments/ab/ab12.png").stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "new/logs").exists()
    assert sqlite3.connect(tmp_path / "new/experiments.db").execute("select x from t").fetchall() == []


def test_a_node_that_takes_part_in_sync_is_restored(tmp_path):
    """SEEN 2026-12-24: every such copy was refused, "unknown function: fleet_sha256_text()",
    and only at the restore. A signed-in person's stores are in that state."""
    _small_node(tmp_path / "old")
    for name in ("personal.db", "orgs/shed.db"):
        (tmp_path / "old" / name).unlink()
        db = GraphDB(tmp_path / "old" / name)
        try:
            db.migrate_fleet_sync_catalog("ab" * 32)
            db.activate_fleet_sync_writers("ab" * 32)
        finally:
            db.close()
    GraphDB.close_all_pooled()
    create_snapshot(tmp_path / "old", tmp_path / "copy.tar.gz", quiesced=True)
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "new")
    for name in ("personal.db", "orgs/shed.db"):
        db = sqlite3.connect(tmp_path / "new" / name)
        assert db.execute("select count(*) from sqlite_master where type='trigger' and name like 'fleet_sync_%'").fetchone()[0]
        db.close()
    assert not list((tmp_path / "new").rglob("*.db-*"))


def test_a_link_in_a_sessions_folder_stops_no_copy(tmp_path, capsys):
    """SEEN 2026-12-24: one link anywhere among the sessions' files and there was no copy at all."""
    from tools.portability import main

    _small_node(tmp_path / "old")
    secret = tmp_path / "elsewhere"
    secret.write_text("not the node's")
    (tmp_path / "old/agent-runs/s/link").symlink_to(secret)
    (tmp_path / "old/agent-runs/s/folder").symlink_to(tmp_path, target_is_directory=True)
    os.mkfifo(tmp_path / "old/uploads/pipe")
    assert main(["snapshot", str(tmp_path / "old"), str(tmp_path / "copy.tar.gz"), "--quiesced"]) == 0
    assert capsys.readouterr().err == "Links are not copied: 2 in agent-runs, 1 in uploads\n"
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "new")
    assert sorted(p.name for p in (tmp_path / "new/agent-runs/s").iterdir()) == ["u.jsonl"]
    # Among the organizations' stores nothing may be missing without a refusal.
    (tmp_path / "old/orgs/garden.db").symlink_to(secret)
    with pytest.raises(PortabilityError, match="refusing symlink"):
        create_snapshot(tmp_path / "old", tmp_path / "second.tar.gz", quiesced=True)


def test_a_shared_folder_comes_back_with_its_links(tmp_path, capsys):
    """SEEN 2026-12-24: without them the next edit of the folder told the whole
    organization that somebody had deleted them."""
    from tools.portability import main

    _small_node(tmp_path / "old")
    folder = tmp_path / "old/shared-folders/shed/f1/current"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("a")
    (folder / "latest").symlink_to("a.txt")
    (folder / "gone").symlink_to("/nowhere/at/all")
    artifact = tmp_path / "copy.tar.gz"
    assert main(["snapshot", str(tmp_path / "old"), str(artifact), "--quiesced"]) == 0
    assert "Links" not in capsys.readouterr().err
    restore_snapshot(artifact, tmp_path / "new")
    restored = tmp_path / "new/shared-folders/shed/f1/current"
    assert {p.name: os.readlink(p) for p in restored.iterdir() if p.is_symlink()} == {
        "latest": "a.txt", "gone": "/nowhere/at/all"}

    for path in ("agent-runs/s/x", "shared-folders", "shared-folders/../x", "/x",
                 "shared-folders/shed/f1/current/a.txt", "shared-folders/none/x",
                 "shared-folders/shed/f1/current/latest"):
        wrong = _rewritten(artifact, tmp_path / "wrong.tar.gz",
                           lambda m, path=path: m["links"].append({"path": path, "target": "/etc"}))
        with pytest.raises(PortabilityError, match="link where none may be"):
            restore_snapshot(wrong, tmp_path / "other")
        assert not (tmp_path / "other").exists()
        wrong.unlink()


def test_what_a_finder_could_sign_in_with_is_in_no_copy(tmp_path, capsys, monkeypatch):
    """The cookie's signing key, the TLS key and signed-in browser
    profiles were in every copy."""
    from tools import portability

    old = tmp_path / "old"
    _small_node(old)
    sqlite3.connect(old / "dashboard_identity_sessions.db").close()
    kept = ("dashboard-session.secret", "tls.key", "tls.crt", "dashboard_identity_sessions.db",
            "browser-profiles/shed/w/Default/Cookies", "kept-work/s/x.tar.gz")
    for name in (*kept, "repos/shed/tool.git/HEAD"):
        path = old / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not name.endswith(".db"):
            path.write_text("planted: " + name)
    artifact = tmp_path / "copy.tar.gz"
    assert portability.main(["snapshot", str(old), str(artifact), "--quiesced"]) == 0
    said = capsys.readouterr().err
    assert "Left out on purpose: open sign-ins" in said and "signed-in websites" in said and "files sessions never saved" in said
    assert "browser-profiles" not in said and "repos" not in said        # a folder without commits is no code
    with tarfile.open(artifact) as archive:
        assert not [m.name for m in archive if any(m.name == f"volume/{k}" or k.startswith(m.name.removeprefix("volume/") + "/")
                                                   and m.name not in ("volume", SNAPSHOT_MANIFEST) for k in kept)]
        assert b"planted" not in b"".join(archive.extractfile(m).read() for m in archive if m.isfile())

    assert portability.main(["restore", str(artifact), str(tmp_path / "new")]) == 0
    assert capsys.readouterr().err.splitlines() == [
        "Sign in once on each device.",
        "Accept the new certificate once in each browser.",
        "Sign in again to the websites your assistants use."]

    # A copy from before that still has them: they are not taken over.
    monkeypatch.setattr(portability, "STORE_MANIFEST", tuple(
        dataclasses.replace(store, kept_out=None) for store in STORE_MANIFEST))
    create_snapshot(old, tmp_path / "before.tar.gz", quiesced=True)
    monkeypatch.undo()
    assert portability.main(["restore", str(tmp_path / "before.tar.gz"), str(tmp_path / "third")]) == 0
    assert "Sign in once on each device." in capsys.readouterr().err
    assert not [name for name in kept if (tmp_path / "third" / name).exists()]
    assert (tmp_path / "third/personal.db").is_file()


def test_a_file_that_goes_away_with_the_services_stopped_means_a_session_at_work(tmp_path, capsys, monkeypatch):
    from tools import portability

    assert "agent-runs/s/u.jsonl" in _small_node(tmp_path / "old")
    opened = portability.os.open

    def gone(path, *flags, **more):
        if str(path).endswith("u.jsonl"):
            Path(path).unlink()
        return opened(path, *flags, **more)

    monkeypatch.setattr(portability.os, "open", gone)
    assert portability.main(["snapshot", str(tmp_path / "old"), str(tmp_path / "copy.tar.gz"), "--quiesced"]) == 2
    assert "a session may still be at work" in capsys.readouterr().err
    assert not (tmp_path / "copy.tar.gz").exists() and not list(tmp_path.glob(".*"))


def test_an_older_copy_is_taken_and_a_newer_one_refused(tmp_path, capsys):
    from tools.portability import main

    _small_node(tmp_path / "old")
    for name in ("attachments", "uploads", "experiments"):
        shutil.rmtree(tmp_path / "old" / name)
    (tmp_path / "old/experiments.db").unlink()
    artifact = tmp_path / "copy.tar.gz"
    create_snapshot(tmp_path / "old", artifact, quiesced=True)

    def older(manifest):
        del manifest["attached"], manifest["left_out"]
        manifest["stores"] = [row for row in manifest["stores"] if row["key"] != "shared_folders"]

    assert main(["restore", str(_rewritten(artifact, tmp_path / "older.tar.gz", older)), str(tmp_path / "new")]) == 0
    said = capsys.readouterr().err
    assert "did not have designs, presentations, and pictures and files attached" in said and "start empty: shared_folders" in said
    assert (tmp_path / "new/personal.db").is_file()

    def newer(manifest):
        manifest["stores"].append({"key": "dreams", "relative": "dreams.db", "kind": "db", "present": False})

    with pytest.raises(PortabilityError, match="newer release than this node; it has dreams"):
        restore_snapshot(_rewritten(artifact, tmp_path / "newer.tar.gz", newer), tmp_path / "other")
    assert not (tmp_path / "other").exists()
    for wrong in (lambda m: m["stores"].append(m["stores"][0]),
                  lambda m: m["stores"].pop(0),
                  lambda m: m["stores"][0].update(relative="elsewhere"),
                  lambda m: m["attached"][0].update(relative="../out"),
                  lambda m: m["attached"][0].update(present=True)):
        with pytest.raises(PortabilityError):
            restore_snapshot(_rewritten(artifact, tmp_path / "wrong.tar.gz", wrong), tmp_path / "other")
        (tmp_path / "wrong.tar.gz").unlink()


def test_torn_snapshot_is_detected_before_restore(tmp_path):
    volume = tmp_path / "node"
    _seed_node(volume)
    artifact = tmp_path / "good.tar.gz"
    create_snapshot(volume, artifact, quiesced=True)

    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    with tarfile.open(artifact, "r:gz") as archive:
        archive.extractall(unpacked, filter="data")
    (unpacked / "volume" / "personal.db").write_bytes(b"torn")
    torn = tmp_path / "torn.tar.gz"
    with tarfile.open(torn, "w:gz") as archive:
        archive.add(unpacked / SNAPSHOT_MANIFEST, arcname=SNAPSHOT_MANIFEST)
        archive.add(unpacked / "volume", arcname="volume")

    target = tmp_path / "target"
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(artifact.read_bytes()[:900])
    with pytest.raises(PortabilityError, match="cut off or damaged"):
        restore_snapshot(cut, target)
    with pytest.raises(PortabilityError, match="hash mismatch"):
        restore_snapshot(torn, target)
    assert not target.exists()


def test_restore_rejects_traversal_member_and_existing_target(tmp_path):
    malicious = tmp_path / "malicious.tar.gz"
    with tarfile.open(malicious, "w:gz") as archive:
        info = tarfile.TarInfo("../escape")
        body = b"escape"
        info.size = len(body)
        archive.addfile(info, io.BytesIO(body))
    with pytest.raises(PortabilityError, match="unsafe path"):
        restore_snapshot(malicious, tmp_path / "target")
    assert not (tmp_path / "escape").exists()

    volume = tmp_path / "node"
    _seed_node(volume)
    artifact = tmp_path / "good.tar.gz"
    create_snapshot(volume, artifact, quiesced=True)
    populated = tmp_path / "populated"
    populated.mkdir()
    (populated / "already-here").write_text("do not clobber me")
    with pytest.raises(PortabilityError, match="fresh and empty"):
        restore_snapshot(artifact, populated)

    # An existing but EMPTY target is fresh: that is what a container's mounted
    # data volume always looks like (the runtime creates the mount point before
    # anything runs), so refusing on mere existence made restore impossible in
    # the one environment it exists for.
    mount_point = tmp_path / "mounted-volume"
    mount_point.mkdir()
    restore_snapshot(artifact, mount_point)
    assert (mount_point / VOLUME_STAMP).exists()


def test_beads_declaration_and_restore_are_fail_closed(tmp_path):
    volume = tmp_path / "node"
    _seed_node(volume)
    with pytest.raises(PortabilityError, match="no consistent --beads-dump"):
        create_snapshot(
            volume,
            tmp_path / "missing.tar.gz",
            quiesced=True,
            beads_present=True,
        )

    dump = tmp_path / "beads.sql"
    dump.write_text("CREATE DATABASE auto;\n", encoding="utf-8")
    artifact = tmp_path / "with-beads.tar.gz"
    create_snapshot(
        volume,
        artifact,
        quiesced=True,
        beads_present=True,
        beads_dump=dump,
    )
    with pytest.raises(PortabilityError, match="--beads-output"):
        restore_snapshot(artifact, tmp_path / "without-beads")

    target = tmp_path / "restored"
    restored_dump = tmp_path / "restored-beads.sql"
    restore_snapshot(artifact, target, beads_output=restored_dump)
    assert restored_dump.read_bytes() == dump.read_bytes()
    _assert_same_node(target, {
        **_seed_expected_from_volume(volume),
    })


def test_beads_publish_failure_rolls_back_the_node_restore(tmp_path, monkeypatch):
    volume = tmp_path / "node"
    _seed_node(volume)
    dump = tmp_path / "beads.sql"
    dump.write_text("CREATE DATABASE auto;\n", encoding="utf-8")
    artifact = tmp_path / "with-beads.tar.gz"
    create_snapshot(
        volume,
        artifact,
        quiesced=True,
        beads_present=True,
        beads_dump=dump,
    )

    def refuse_publish(_source, _target):
        raise OSError("simulated destination-volume failure")

    monkeypatch.setattr(os, "link", refuse_publish)
    target = tmp_path / "restored"
    restored_dump = tmp_path / "dolt-volume" / "beads.sql"
    with pytest.raises(PortabilityError, match="could not publish the beads dump"):
        restore_snapshot(artifact, target, beads_output=restored_dump)
    assert not target.exists()
    assert not restored_dump.exists()
    assert not list(restored_dump.parent.glob(".beads.sql.*.tmp"))


def _seed_expected_from_volume(volume: Path) -> dict:
    with sqlite3.connect(volume / "personal.db") as conn:
        identity_payload = conn.execute(
            "SELECT payload FROM settings WHERE id='portable-identity'"
        ).fetchone()[0]
    with LedgerStore(volume / "orgs" / "autonomy.db") as store:
        state = store.fold()
        founder = next(iter(state.members))
        genesis = next(
            event.event_id for event in store.events()
            if event.payload["type"] == "genesis"
        )
    with sqlite3.connect(volume / "orgs" / "autonomy.db") as conn:
        org_key_payload = conn.execute(
            "SELECT payload FROM settings WHERE id='portable-org-key'"
        ).fetchone()[0]
    with sqlite3.connect(volume / "machine.db") as conn:
        serve_payload = json.loads(conn.execute(
            "SELECT payload FROM settings WHERE set_id='autonomy.machine.serve-cert'"
        ).fetchone()[0])
    return {
        "identity_payload": identity_payload,
        "org_key_payload": org_key_payload,
        "founder": founder,
        "genesis": genesis,
        "serve_child_pub": serve_payload["child_pub"],
        "serve_vault_key": serve_payload["vault_key"],
    }


def test_migrate_on_mount_upgrades_legacy_volume_and_stamps_it(tmp_path):
    volume = tmp_path / "legacy"
    volume.mkdir()
    (volume / "orgs").mkdir()
    sessions = volume / "dashboard_identity_sessions.db"
    with sqlite3.connect(sessions) as conn:
        conn.executescript(
            """
            CREATE TABLE identity_sessions (
                sid TEXT PRIMARY KEY,
                method TEXT NOT NULL,
                credential_id TEXT,
                created_at INTEGER NOT NULL,
                last_activity REAL NOT NULL,
                user_agent TEXT,
                source_ip TEXT,
                status TEXT NOT NULL,
                end_reason TEXT,
                ended_at REAL,
                expires_at INTEGER NOT NULL,
                grantee TEXT,
                scope_json TEXT
            );
            PRAGMA user_version = 1;
            """
        )
    assert not (volume / VOLUME_STAMP).exists()

    report = migrate_on_mount(volume, tls=False)
    assert report["from_version"] == 0
    assert report["to_version"] == VOLUME_SCHEMA_VERSION
    stamp = json.loads((volume / VOLUME_STAMP).read_text(encoding="utf-8"))
    assert stamp["schema_version"] == VOLUME_SCHEMA_VERSION
    with sqlite3.connect(sessions) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='dashboard_access_grants'"
        ).fetchone()
    assert (volume / "personal.db").is_file()


def test_newer_volume_is_refused_before_any_mutation(tmp_path):
    volume = tmp_path / "future"
    volume.mkdir()
    sentinel = volume / "sentinel"
    sentinel.write_bytes(b"unchanged")
    stamp = volume / VOLUME_STAMP
    stamp.write_text(
        json.dumps({
            "format": "autonomy-volume",
            "schema_version": VOLUME_SCHEMA_VERSION + 1,
        }),
        encoding="utf-8",
    )
    before = {
        path.relative_to(volume).as_posix(): path.read_bytes()
        for path in volume.rglob("*")
        if path.is_file()
    }
    with pytest.raises(PortabilityError, match="newer"):
        migrate_on_mount(volume, tls=False)
    after = {
        path.relative_to(volume).as_posix(): path.read_bytes()
        for path in volume.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_snapshot_refuses_store_resolved_outside_selected_volume(
    tmp_path, monkeypatch,
):
    volume = tmp_path / "node"
    _seed_node(volume)
    monkeypatch.setenv("DASHBOARD_DB", str(tmp_path / "outside.db"))
    with pytest.raises(PortabilityError, match="outside the selected volume"):
        create_snapshot(
            volume,
            tmp_path / "refused.tar.gz",
            quiesced=True,
        )


def test_deploy_entrypoint_migrates_volume_before_dashboard_start():
    entrypoint = (
        Path(__file__).resolve().parents[2] / "deploy" / "serve.sh"
    ).read_text(encoding="utf-8")
    migrate = "python3 -m tools.portability migrate-on-mount /app/data"
    assert migrate in entrypoint
    # Match the exec line by its shape, not by the server module of the day:
    # this pinned "exec python3 -m uvicorn" and went red on 2026-09-12 when
    # the script began exec'ing the reload wrapper instead.
    start = re.search(r"^exec python3 -m \S+", entrypoint, re.MULTILINE)
    assert start is not None, "serve.sh no longer execs a python module"
    assert entrypoint.index(migrate) < start.start()


def test_a_fleet_sync_prepared_store_snapshots(tmp_path):
    """The node-volume snapshot copies org and personal stores with the same
    helper as Forget (tools/sqlite_snapshot): a store carrying the
    fleet_sha256_text() expression index must verify (Home, 2026-11-21:
    "unknown function: fleet_sha256_text()")."""
    from tools.portability import _sqlite_backup

    source = tmp_path / "org.db"
    db = GraphDB(source)
    try:
        db.migrate_fleet_sync_catalog("ab" * 32)
    finally:
        db.close()
    GraphDB.close_all_pooled()
    _sqlite_backup(source, tmp_path / "out" / "org.db")
    assert (tmp_path / "out" / "org.db").exists()


def test_an_attached_file_called_db_is_somebodys_file(tmp_path):
    """Not a store of ours: neither a reason to have no copy when it isn't a
    database, nor rewritten when it is one."""
    volume = tmp_path / "node"
    _seed_node(volume)
    attached = volume / "orgs" / "attachments" / "ab"
    attached.mkdir(parents=True)
    (attached / "notes.db").write_bytes(b"not a database")
    (attached / "sheet-wal").write_bytes(b"a file of that name")
    with sqlite3.connect(attached / "real.db") as conn:
        conn.execute("CREATE TABLE t (x)")
        conn.executemany("INSERT INTO t VALUES (?)", [("y" * 500,)] * 200)
        conn.execute("DELETE FROM t")
    before = {p.name: p.read_bytes() for p in attached.iterdir()}
    create_snapshot(volume, tmp_path / "copy.tar.gz", quiesced=True)
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")
    after = {p.name: p.read_bytes() for p in (tmp_path / "restored/orgs/attachments/ab").iterdir()}
    assert after == before
    assert (tmp_path / "restored/orgs/autonomy.db").is_file()


def _all_names(root: Path) -> dict[bytes, bytes]:
    """Every file, folder and link below *root*, by its raw name."""
    out = {}
    for base, dirs, files in os.walk(os.fsencode(root)):
        for name in dirs + files:
            path = os.path.join(base, name)
            rel = os.path.relpath(path, os.fsencode(root))
            out[rel] = (b"-> " + os.readlink(path)) if os.path.islink(path) else \
                b"/" if os.path.isdir(path) else open(path, "rb").read()
    return out


def _odd_names(folder: Path) -> None:
    raw = os.fsencode(folder)
    os.makedirs(os.path.join(raw, b"dir\xff"))
    for name in (b"caf\xe9.txt", "caf\u00e9 \u273f.txt".encode(), b"dir\xff/inside", b"new\nline"):
        with open(os.path.join(raw, name), "wb") as stream:
            stream.write(b"in " + name)


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS has only text as names")
def test_names_that_are_not_text_come_back_byte_for_byte(tmp_path):
    """They stopped the whole copy. Left out of a shared folder, one would
    reach the whole organization, at the next edit, as a deletion."""
    volume = tmp_path / "node"
    _seed_node(volume)
    shared = volume / "shared-folders" / "o" / "f1" / "current"
    for folder in (volume / "agent-runs" / "odd", shared):
        _odd_names(folder)
    os.symlink(b"caf\xe9.txt", os.path.join(os.fsencode(shared), b"li\xf1k"))
    os.mkdir(os.path.join(os.fsencode(volume), b"odd\xff"))
    create_snapshot(volume, tmp_path / "copy.tar.gz", quiesced=True)
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")
    for where in ("agent-runs/odd", "shared-folders"):
        assert _all_names(tmp_path / "restored" / where) == _all_names(volume / where) != {}


def test_the_list_of_a_copy_with_ordinary_names_is_unchanged():
    """A copy's name is made from its list: older ones have to stay valid."""
    from tools.portability import _canonical_json
    listed = {"files": [{"path": "caf\u00e9 \u273f.txt"}]}
    assert _canonical_json(listed) == json.dumps(
        listed, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


# ---- a copy of a node at work ----------------------------------------------

def _names(artifact: Path) -> list[str]:
    with tarfile.open(artifact, "r:gz") as archive:
        return archive.getnames()


def test_a_node_at_work_is_copied_and_restored(tmp_path):
    """Written to all the while: every database is whole, and one that was
    written before the copy began is in it."""
    import threading
    volume = tmp_path / "node"
    expected = _seed_node(volume)
    with sqlite3.connect(volume / "dashboard.db") as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE busy (n INTEGER)")
        conn.execute("INSERT INTO busy VALUES (-1)")
    stop = threading.Event()

    def write():
        conn, n = sqlite3.connect(volume / "dashboard.db", timeout=30), 0
        while not stop.is_set():
            conn.execute("INSERT INTO busy VALUES (?)", (n,))
            conn.commit()
            n += 1
        conn.close()
    writer = threading.Thread(target=write)
    writer.start()
    try:
        manifest = create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    finally:
        stop.set()
        writer.join()
    assert manifest["consistency"] == "running"
    node = tmp_path / "restored"
    restore_snapshot(tmp_path / "copy.tar.gz", node)
    assert not list(node.rglob("*-wal"))                    # looked at before anything opens one
    assert sqlite3.connect(node / "dashboard.db").execute("SELECT 1 FROM busy WHERE n=-1").fetchone()
    with sqlite3.connect(node / "personal.db") as conn:
        assert conn.execute("SELECT title FROM sources WHERE id='portable-source'").fetchone() == ("Portable content",)
    assert expected


def test_what_cannot_be_read_is_left_out_and_counted_not_a_reason_to_have_no_copy(tmp_path):
    """One unreadable folder must never keep everything else from being copied."""
    volume = tmp_path / "node"
    _seed_node(volume)
    runs = volume / "agent-runs" / "one"
    (runs / "closed").mkdir(parents=True)
    (runs / "closed" / "inside").write_text("x")
    (runs / "kept.txt").write_text("kept")
    (runs / "locked.txt").write_text("x")
    (runs / "link").symlink_to("/etc/hostname")
    os.mkfifo(runs / "pipe")
    (runs / "locked.txt").chmod(0)
    (runs / "closed").chmod(0)
    try:
        manifest = create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
        if os.getuid():                                     # with the services stopped it is a fault
            with pytest.raises(PortabilityError, match="can't be read"):
                create_snapshot(volume, tmp_path / "still.tar.gz", quiesced=True)
    finally:
        (runs / "closed").chmod(0o700)
    out = {"agent-runs/one/locked.txt", "agent-runs/one/closed"} if os.getuid() else set()     # root reads everything
    assert manifest["links_left_out"] == {"agent-runs": 2}
    assert set(manifest["skipped"]["first"]) == out and manifest["skipped"]["count"] == len(out)
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")
    assert (tmp_path / "restored/agent-runs/one/kept.txt").read_text() == "kept"
    assert not (tmp_path / "still.tar.gz").exists()


def test_files_that_vanish_or_shrink_while_they_are_copied(tmp_path, monkeypatch):
    from tools import portability
    volume = tmp_path / "node"
    _seed_node(volume)
    runs = volume / "agent-runs" / "one"
    runs.mkdir(parents=True)
    for name in ("a-gone", "b-short", "c-long"):
        (runs / name).write_bytes(b"0123456789")
    real = portability._Reader.__init__

    def meanwhile(self, stream, size):
        real(self, stream, size)
        if size == 10:
            (runs / "b-short").write_bytes(b"01")
            with (runs / "c-long").open("ab") as more:
                more.write(b"and more")
    monkeypatch.setattr(portability._Reader, "__init__", meanwhile)
    file = portability._Archive.file

    def gone(self, source, **kwargs):
        if source.name == "a-gone":
            source.unlink()
        return file(self, source, **kwargs)
    monkeypatch.setattr(portability._Archive, "file", gone)
    manifest = create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    assert {"agent-runs/one/a-gone", "agent-runs/one/b-short"} >= set(manifest["skipped"]["first"]) != set()
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")
    assert (tmp_path / "restored/agent-runs/one/c-long").read_bytes().startswith(b"0123456789")


@pytest.mark.parametrize("failing", ["reading", "writing"])
def test_a_bad_file_is_left_out_and_a_full_disk_is_a_failure(tmp_path, monkeypatch, failing):
    import errno
    from tools import portability
    volume = tmp_path / "node"
    _seed_node(volume)
    (volume / "agent-runs" / "bad.bin").write_bytes(b"0123456789")
    real = portability._Reader.read

    def read(self, count=-1):
        if self.stream.fileno() and os.fstat(self.stream.fileno()).st_size == 10:
            if failing == "writing":
                raise OSError(errno.ENOSPC, "No space left on device")
            self.stream = type("Bad", (), {"read": lambda _s, _n: (_ for _ in ()).throw(OSError(errno.EIO, "bad spot"))})()
            return real(self, count)
        return real(self, count)
    monkeypatch.setattr(portability._Reader, "read", read)
    if failing == "writing":
        with pytest.raises(OSError):
            create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
        assert not list(tmp_path.glob("*copy*"))
    else:
        manifest = create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
        assert manifest["skipped"]["first"] == ["agent-runs/bad.bin"]


def test_a_database_is_never_left_out(tmp_path):
    volume = tmp_path / "node"
    _seed_node(volume)
    (volume / "dispatch.db").write_bytes(b"not a database at all" * 100)
    with pytest.raises(PortabilityError):
        create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    assert list(tmp_path.glob("*copy*")) == []              # no half copy stays


@pytest.mark.parametrize("how", ["running", "quiesced"])
def test_attached_files_and_odd_names_in_the_new_copy_too(tmp_path, how):
    volume = tmp_path / "node"
    _seed_node(volume)
    attached = volume / "orgs" / "attachments"
    attached.mkdir()
    (attached / "notes.db").write_bytes(b"not a database")
    (attached / "sheet-wal").write_bytes(b"w")
    shared = _share(volume) / "current"
    for folder in (volume / "agent-runs" / "odd", shared):
        _odd_names(folder)
    (volume / "computer_boot.state").write_text("the old computer's\n")
    os.symlink(b"caf\xe9.txt", os.path.join(os.fsencode(shared), b"li\xf1k"))
    manifest = create_snapshot(volume, tmp_path / "copy.tar.gz", **{how: True})
    assert manifest["skipped"]["count"] == 0
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")
    assert (tmp_path / "restored/orgs/attachments/notes.db").read_bytes() == b"not a database"
    assert (tmp_path / "restored/orgs/attachments/sheet-wal").exists()
    for where in ("agent-runs/odd", "shared-folders"):
        assert _all_names(tmp_path / "restored" / where) == _all_names(volume / where) != {}
    assert "computer_boot.state" not in str(manifest) and not (tmp_path / "restored/computer_boot.state").exists()


def test_a_shared_folder_and_the_generation_its_database_names_belong_together(tmp_path, monkeypatch):
    """An edit that lands between the two would leave a node that says it has
    what it hasn't."""
    from tools import portability
    volume = tmp_path / "node"
    _seed_node(volume)
    folder = _share(volume)
    database = portability._Archive.database

    def edited(self, source):
        (folder / "current" / "sub" / "a.txt").write_text("generation two")
        database(self, source)
    monkeypatch.setattr(portability._Archive, "database", edited)
    with pytest.raises(portability.SnapshotBusy) as said:
        create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    assert said.value.folders == {"shared-folders/o/f1"}


def test_the_databases_come_before_the_files(tmp_path):
    volume = tmp_path / "node"
    _seed_node(volume)
    (volume / "attachments" / "ab").mkdir(parents=True)
    (volume / "attachments" / "ab" / "abc.png").write_bytes(b"p")
    (volume / "orgs" / "attachments").mkdir()
    (volume / "orgs" / "attachments" / "def.png").write_bytes(b"p")
    create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    names = _names(tmp_path / "copy.tar.gz")
    databases = [i for i, n in enumerate(names) if n.endswith(".db")]
    assert databases and max(databases) < min(i for i, n in enumerate(names) if n.endswith(".png"))
    assert len(names) == len(set(names))


@pytest.mark.parametrize("how", ["running", "quiesced"])
def test_push_and_chatgpt_are_made_anew(tmp_path, how):
    """Their keys belong to the old address and to ended chats."""
    volume = tmp_path / "node"
    _seed_node(volume)
    (volume / "web-push-keys").mkdir(exist_ok=True)
    (volume / "web-push-keys" / "k").write_text("push-canary")
    for name in ("web-push.db", "mcp_relay.db"):
        with sqlite3.connect(volume / name) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS canary (x)")
    (volume / ".beads").mkdir(exist_ok=True)
    (volume / ".beads" / "credentials.env").write_text("tracker-canary")
    (volume / ".beads" / ".beads-credential-key").write_text("tracker-key-canary")
    manifest = create_snapshot(volume, tmp_path / "copy.tar.gz", **{how: True})
    names = " ".join(_names(tmp_path / "copy.tar.gz"))
    for word in ("web-push", "mcp_relay", ".beads", "dashboard-session.secret", "browser-profiles", "tls.key"):
        assert word not in names
    assert {r["key"] for r in manifest["stores"] if r.get("kept_out")} >= {"web_push", "web_push_keys", "mcp_relay", "beads"}
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")
    from tools.tests.vault_canaries import found_in
    assert found_in(tmp_path / "restored", {"tracker": "tracker-canary", "tracker key": "tracker-key-canary",
                                            "push": "push-canary"}) == []


@pytest.mark.parametrize("code", ["EPERM", "EOPNOTSUPP", "ENOSYS"])
def test_a_disk_without_hard_links(tmp_path, monkeypatch, code):
    import errno
    volume = tmp_path / "node"
    _seed_node(volume)

    def none(*_a, **_k):
        raise OSError(getattr(errno, code), "no links here")
    monkeypatch.setattr(os, "link", none)
    create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    assert (tmp_path / "copy.tar.gz").stat().st_mode & 0o777 == 0o600
    with pytest.raises(PortabilityError, match="overwrite"):
        create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    assert [p.name for p in tmp_path.glob("*copy*")] == ["copy.tar.gz"]


def test_nothing_is_built_on_the_destination_but_the_copy(tmp_path, monkeypatch):
    from tools import portability
    volume, to = tmp_path / "node", tmp_path / "disk"
    _seed_node(volume)
    to.mkdir()
    seen = []
    database = portability._Archive.database
    monkeypatch.setattr(portability._Archive, "database",
                        lambda self, source: (seen.append(len(list(to.iterdir()))), database(self, source))[1])
    create_snapshot(volume, to / "copy.tar.gz", running=True)
    assert set(seen) == {1} and [p.name for p in to.iterdir()] == ["copy.tar.gz"]


@pytest.mark.parametrize("harm", ["flipped", "cut"])
def test_a_copy_that_the_disk_spoiled_is_noticed(tmp_path, harm):
    from tools.portability import verify_snapshot
    volume, artifact = tmp_path / "node", tmp_path / "copy.tar.gz"
    _seed_node(volume)
    create_snapshot(volume, artifact, running=True)
    assert verify_snapshot(artifact)["consistency"] == "running"
    body = bytearray(artifact.read_bytes())
    if harm == "cut":
        body = body[: len(body) // 2]
    else:
        body[len(body) // 2] ^= 0xFF
    artifact.write_bytes(body)
    with pytest.raises(PortabilityError):
        verify_snapshot(artifact)


def test_quiesced_or_running_has_to_be_said(tmp_path):
    volume = tmp_path / "node"
    _seed_node(volume)
    for both in (True, False):
        with pytest.raises(PortabilityError, match="quiesced"):
            create_snapshot(volume, tmp_path / "copy.tar.gz", quiesced=both, running=both)


def _share(volume: Path) -> Path:
    folder = volume / "shared-folders" / "o" / "f1"
    (folder / "current" / "sub").mkdir(parents=True)
    (folder / "work" / "s1").mkdir(parents=True)
    (folder / "current" / "sub" / "a.txt").write_text("a")
    (folder / "current" / "latest").symlink_to("sub/a.txt")
    return folder


def test_a_shared_folder_of_a_node_at_work_comes_back_with_its_links(tmp_path):
    volume = tmp_path / "node"
    _seed_node(volume)
    _share(volume)
    for part in ("deltas", "staging", "incoming"):
        (volume / "shared-folders/o/f1" / part).mkdir()
        (volume / "shared-folders/o/f1" / part / "half").write_bytes(b"half of it")
    create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")
    assert not list((tmp_path / "restored").rglob("half"))
    back = tmp_path / "restored/shared-folders/o/f1/current"
    assert os.readlink(back / "latest") == "sub/a.txt" and (back / "latest").read_text() == "a"


@pytest.mark.parametrize("where,busy", [("current/sub", True), ("work/s1", False)])
def test_a_shared_folder_that_changes_meanwhile_gives_no_copy(tmp_path, monkeypatch, where, busy):
    """Half of it would reach the organization as deletions. What a session
    does in its own working copy is no reason."""
    from tools import portability
    volume = tmp_path / "node"
    _seed_node(volume)
    folder = _share(volume)
    directory = portability._Archive.directory

    def meanwhile(self, path, **kwargs):
        directory(self, path, **kwargs)
        if path.name == "shared-folders":
            (folder / where / "new.txt").write_text("n")
    monkeypatch.setattr(portability._Archive, "directory", meanwhile)
    if busy:
        with pytest.raises(portability.SnapshotBusy):
            create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
        assert not list(tmp_path.glob("*copy*"))
    else:
        create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)


@pytest.mark.skipif(os.getuid() == 0, reason="root reads everything")
def test_a_shared_folder_that_cannot_be_read_stays_out_whole(tmp_path):
    volume = tmp_path / "node"
    _seed_node(volume)
    folder = _share(volume)
    (folder / "current" / "sub" / "a.txt").chmod(0)
    manifest = create_snapshot(volume, tmp_path / "copy.tar.gz", running=True)
    assert manifest["skipped"]["first"] == ["shared-folders/o/f1"] and manifest["links"] == []
    assert not any("f1" in n for n in _names(tmp_path / "copy.tar.gz"))
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")


@pytest.mark.parametrize("how", ["running", "quiesced"])
def test_every_locked_kind_is_locked_in_the_copy(tmp_path, how):
    """The sentence on the backup page rests on this: one known secret of each
    kind, searched for in every raw byte, a database's free pages too."""
    from tools.portability import _safe_extract
    from tools.tests import vault_canaries
    volume = tmp_path / "node"
    node = _seed_node(volume)
    secrets = {**vault_canaries.plant(volume), "personal key": "34" * 32, "serving key": node["serve_key_hex"],
               "personal password": PERSONAL_PASSPHRASE, "organization password": ORG_PASSPHRASE}
    typed = "open-canary-somebody-typed-to-a-session"
    (volume / "agent-runs" / "portable-run" / "talk.jsonl").write_text(json.dumps({"text": typed}))
    create_snapshot(volume, tmp_path / "copy.tar.gz", **{how: True})
    tree = tmp_path / "unpacked"
    tree.mkdir()
    _safe_extract(tmp_path / "copy.tar.gz", tree)
    with sqlite3.connect(tree / "volume" / "personal.db") as conn:
        kept = {row[0] for row in conn.execute("SELECT key FROM settings WHERE key LIKE '%canary%'")}
    assert kept == {"canary.one", "canary.two", "claude:canary"}            # they are in the copy, sealed
    assert vault_canaries.found_in(tree, secrets) == []
    assert vault_canaries.found_in(tree, {"typed": typed})                  # and the search does find


@pytest.mark.parametrize("how", ["running", "quiesced"])
def test_files_given_to_workspaces_go_back_into_their_own_volume(tmp_path, how):
    volume, given = tmp_path / "node", tmp_path / "orgs-volume"
    _seed_node(volume)
    (given / "orgs" / "tools").mkdir(parents=True)              # an organization may be called that
    (given / "orgs" / "tools" / "run.sh").write_text("#!/bin/sh")
    (given / "orgs" / "tools" / "run.sh").chmod(0o750)
    (given / "orgs" / "tools" / "link").symlink_to("run.sh")
    manifest = create_snapshot(volume, tmp_path / "copy.tar.gz", org_files=given, **{how: True})
    assert manifest["links_left_out"] == {"workspace-files": 1}
    with pytest.raises(PortabilityError, match="--orgs-output"):
        restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "refused")
    assert not (tmp_path / "refused").exists()
    full = tmp_path / "full"
    full.mkdir()
    (full / "mine").write_text("x")
    with pytest.raises(PortabilityError, match="must be empty"):
        restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "refused", orgs_output=full)
    back = tmp_path / "back"
    back.mkdir()
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored", orgs_output=back)
    assert (back / "orgs" / "tools" / "run.sh").stat().st_mode & 0o777 == 0o750
    assert not (tmp_path / "restored" / "workspace-files").exists()


def test_an_empty_volume_for_workspace_files_asks_for_nothing(tmp_path):
    volume, given = tmp_path / "node", tmp_path / "orgs-volume"
    _seed_node(volume)
    given.mkdir()
    create_snapshot(volume, tmp_path / "copy.tar.gz", running=True, org_files=given)
    restore_snapshot(tmp_path / "copy.tar.gz", tmp_path / "restored")


def test_the_file_a_copy_leaves_out_is_the_one_the_dispatcher_writes():
    from agents import dispatcher
    from tools.dashboard import workspace_reach_central
    from tools.portability import OF_THIS_COMPUTER

    assert dispatcher.REACH_WAITS_PATH.name == workspace_reach_central.WAITS_FILE and workspace_reach_central.WAITS_FILE in OF_THIS_COMPUTER
