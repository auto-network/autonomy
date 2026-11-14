"""An organization founded with a version-1 credential gets a working
secured layer at its member's next unlock (auto-biqme, the recipient slice).

Every organization on Home was founded before credentials carried the ORG
persona class recipient (auto-j7zm6): the founder's PersonaKemCredential is
version 1, no ORG persona anchor exists, and the secured-layer state lists
the founder with ``"recipient": null``. A generation minted then wraps
nobody, and an empty wrap set used to pass ``generation_valid`` (it only
asked that members WITH a recipient be wrapped), so every secured secret
sealed to it opened for nobody.

Simulated end to end (operator rule: before anything live), on two stores:

- before: the zero-wrap generation Home holds does not count, and a secured
  seal into the organization or a private group is refused;
- the founder's unlock (the browser's own secured-layer module under node,
  against the real routes) creates their anchor, publishes a version-2
  credential with the same KEM key as a ``member.credential`` ledger event,
  and mints a generation wrapping them for each audience;
- a secured secret sealed into the organization AND into a private group
  opens for them, and the audited secret sealed before still opens with the
  unchanged KEM key, through the sign-in recovery path;
- a second store, holding Home's ledger by bundle and its settings by fleet
  snapshot, folds the same credential, judges the same generations valid,
  and refuses the zero-wrap one at ingest.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import closing

import pytest

from tools.graph import settings_ops
from tools.graph.schemas.vault_class_generation import (
    CLASS_GENERATION_REVISION,
    CLASS_GENERATION_SET_ID,
)
from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
)
from tools.network.idkit.sealing import derive_encapsulation_keypair
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.settingskit.envelope import sign_record
from tools.vault import org_secured_layer as layer
from tools.vault.db_content_store import vault_db_path_for
from tools.vault.key_sealer import VaultSealerNotReady
from tools.vault.tests.org_vault_harness import ORG, LifecycleOrg

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch, legacy_founder=True)
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


def _old_rule(row, author, fold_at):
    """generation_valid before this bead: an empty expected set passed."""
    fold = fold_at(list(row["frontier"]))
    members = layer._audience_members(fold, row["class_id"])
    if members is None or author not in members:
        return False
    expected = {(m.persona, layer._recipient(m)) for m in members.values() if layer._recipient(m)}
    actual = {(w.get("factor_id"), w.get("public_key")) for w in row["wraps"]}
    return expected <= actual


def _zero_wrap_generation(org, monkeypatch, audience, frontier):
    """What a member's browser minted for *audience* while nobody had a
    recipient: a generation with no wrap, stored under the old rule."""
    from tools.dashboard import vault_routes

    _private, public = derive_encapsulation_keypair(os.urandom(32), "test/zero-wrap")
    gen_id = os.urandom(12).hex()
    payload = {"frontier": list(frontier), "minted_at": "2026-11-01T00:00:00Z",
               "sealing_public_key": public, "wraps": []}
    with monkeypatch.context() as old:
        old.setattr(layer, "generation_valid", _old_rule)
        pending = settings_ops.prepare_persona_write(
            CLASS_GENERATION_SET_ID, CLASS_GENERATION_REVISION, f"{audience}:{gen_id}",
            payload, org=ORG)
        vault_routes._commit_generation(pending, sign_record(org.actor, pending.record))
    return gen_id


def _snapshot():
    from tools.network.fleet_sync.codec import decode_stream
    from tools.network.fleet_sync.snapshot import encode_snapshot

    with closing(sqlite3.connect(vault_db_path_for(ORG))) as conn:
        return list(decode_stream(encode_snapshot(conn)))


def _second_store(tmp_path):
    """A second machine's organization store: Home's ledger by bundle (how
    ledger events travel) and its settings by fleet snapshot."""
    from tools.graph.db import GraphDB
    from tools.network.fleet_sync.materialize import materialize

    with LedgerStore(org_ledger_db_path(ORG)) as home:
        events = list(home.events())
    ledger = tmp_path / "second-ledger.db"
    with LedgerStore(ledger) as store:
        store.append_bundle(events)
    replica = tmp_path / "second.db"
    GraphDB.create_org_db(ORG, path=replica).close()
    with closing(sqlite3.connect(replica)) as conn:
        report = materialize(conn, _snapshot())
        conn.commit()
    return ledger, replica, report


def _judged(ledger, replica, audience):
    """``{gen_id: valid}`` of *audience*'s generation rows as the second
    store judges them, at its own fold."""
    def fold_at(heads):
        with LedgerStore(ledger) as store:
            return store.fold(heads=heads)

    with closing(sqlite3.connect(replica)) as conn:
        rows = conn.execute(
            "SELECT key, payload, signing_key FROM settings WHERE set_id=? "
            "AND supersedes IS NULL AND excludes IS NULL", (CLASS_GENERATION_SET_ID,)).fetchall()
    out = {}
    for key, payload, signing_key in rows:
        class_id, gen_id = key.split(":", 1)
        if class_id == audience:
            row = {**json.loads(payload), "class_id": class_id, "gen_id": gen_id}
            out[gen_id] = layer.generation_valid(row, signing_key, fold_at)
    return out


def test_a_version_1_organization_gets_its_secured_layer_at_the_next_unlock(
        org, monkeypatch, tmp_path):
    founder = org.founder
    org.act_as(founder)
    me = org.fold().members[founder.public_hex]
    assert me.kem_credential["version"] == 1                     # as Home's orgs were
    v1 = dict(me.kem_credential)
    state = layer.audience_state(ORG, org.view, viewer=org._author)
    assert [m["recipient"] for m in state["audiences"][0]["members"]] == [None]

    # An audited secret sealed before: grants to the version-1 credential.
    org.write_audited("before.audited", "audited-value")
    group = org.charter_private(founder, "release", [founder])
    gid = group.group_id

    # Home's state: a zero-wrap generation of the organization. It does not count.
    zero = _zero_wrap_generation(org, monkeypatch, org.gen, org.fold().heads)
    assert layer.current_class(ORG, org.gen) is None
    for audience in (None, gid):
        with pytest.raises(VaultSealerNotReady):
            org.write_secured("refused", "never-sealed", group=audience)

    # The founder's unlock: recipient published, then a generation per audience.
    org.reconcile()
    me = org.fold().members[founder.public_hex]
    credential = me.kem_credential
    assert credential["version"] == 2
    assert credential["kem_public_key"] == v1["kem_public_key"]   # the KEM key is kept
    assert credential["kem_key_id"] != v1["kem_key_id"]
    [published] = [e for e in org.sim.ledger.events() if e.type == "member.credential"]
    assert published.author_key == founder.public_hex
    assert org.fold().valid[published.event_id]
    assert org.principals[founder.public_hex]["anchor"] is not None   # created, then stored
    assert org.wraps(org.gen) == {founder.public_hex}
    assert org.wraps(gid) == {founder.public_hex}
    assert zero not in {g for g, _m, _r in org._generations()[org.gen]}
    assert org.custody_violations() == []

    # Secured secrets into the organization and the private group open for them.
    org.write_secured("org.secured", "org-secret")
    org.write_secured("group.secured", "group-secret", group=gid)
    assert org.opens_secured(founder, org.locator(ORG_VAULT_SECURED_SET_ID, "org.secured")) \
        == "org-secret"
    assert org.reads_group(founder, "group.secured", secured=True) == "group-secret"

    # The audited secret sealed to the version-1 credential still opens at a
    # sign-in that hands over the CURRENT credential's id only.
    from tools.network.storagekit.keycontrol import KeyControlStore
    from tools.vault.key_holder import VaultKeyCache, _scoped_db
    from tools.vault.unlock import recover_organization_generations

    cache = VaultKeyCache()
    with KeyControlStore(_scoped_db(ORG_VAULT_AUDITED_SET_ID, ORG)) as kc:
        recovered = recover_organization_generations(
            org.gen, {credential["kem_key_id"]: org.principals[founder.public_hex]["kem_private"]},
            kc, cache, (lambda heads: org.fold(heads=heads), org.ancestry))
    assert recovered >= 1
    assert org.releases(cache, ORG_VAULT_AUDITED_SET_ID, "before.audited") == ("audited-value", None)

    # A second store agrees: the same current credential, the same judgement.
    ledger, replica, report = _second_store(tmp_path)
    with LedgerStore(ledger) as store:
        assert store.fold().members[founder.public_hex].kem_credential == credential
    judged = _judged(ledger, replica, org.gen)
    home = {g for g, _m, _r in org._generations()[org.gen]}
    assert {g for g, ok in judged.items() if ok} == home
    # The zero-wrap row never enters it: its ingest judges it by the same rule.
    from tools.network.settingskit.authority import REFUSED_INVALID_GENERATION

    assert zero not in judged
    assert {r for _t, _a, r in report.rejected_signatures} == {"settings_" + REFUSED_INVALID_GENERATION}


def test_a_seal_into_an_audience_with_only_a_zero_wrap_generation_is_refused(org, monkeypatch):
    org.act_as(org.founder)
    _zero_wrap_generation(org, monkeypatch, org.gen, org.fold().heads)
    assert org.fold().members[org.founder.public_hex].kem_credential["version"] == 1
    assert layer.current_generations(ORG) == {}
    with pytest.raises(VaultSealerNotReady):
        org.write_secured("refused", "never-sealed")


@pytest.fixture
def credential_free_org(tmp_path, monkeypatch):
    """Founded before claims carried a credential (autonomy, anchore and
    dynbench on Home): the founder's claim has none, and their counter-0
    credential is in key control only, as sign-in provisioning published it."""
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch, legacy_founder="none")
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


def test_a_credential_free_founder_publishes_at_the_next_unlock(credential_free_org):
    org = credential_free_org
    founder = org.founder
    org.act_as(founder)
    assert org.fold().members[founder.public_hex].kem_credential is None   # the claim's
    provisioned = org.principals[founder.public_hex]["credential"]           # key control's
    org.write_audited("before.audited", "audited-value")
    for audience in (None,):
        with pytest.raises(VaultSealerNotReady):
            org.write_secured("refused", "never-sealed", group=audience)

    org.reconcile()
    credential = org.fold().members[founder.public_hex].kem_credential
    assert credential["version"] == 2
    assert credential["kem_public_key"] == provisioned["kem_public_key"]
    assert org.wraps(org.gen) == {founder.public_hex}
    org.write_secured("org.secured", "org-secret")
    assert org.opens_secured(founder, org.locator(ORG_VAULT_SECURED_SET_ID, "org.secured")) \
        == "org-secret"


def test_a_credential_free_member_cannot_publish_another_kem_key(credential_free_org):
    """The fold holds no KEM key for a claim that carried none, so the route
    holds the publication to the member's key-control credential: another
    KEM key is refused and nothing is appended."""
    import httpx

    from tools.network.ledger import Event
    from tools.network.ledger.events import make_event
    from tools.network.ledger.hlc import HLC
    from tools.network.storagekit import credentials

    org = credential_free_org
    founder = org.founder
    org.act_as(founder)
    url = f"{org.base}/api/vault/secured-layer/{ORG}/recipient"
    context = httpx.post(url, json={}).json()
    floor = HLC(*context["hlc_floor"])
    hlc = floor.tick(floor.ts + 1_000)
    attacker, _ = credentials.build(founder, org.gen, os.urandom(32), context["parents"],
                                    tuple(hlc.to_list()),
                                    org_persona_class_recipient=os.urandom(32).hex())
    event = make_event(founder, {"type": "member.credential", "persona": founder.public_hex,
                                 "kem_credential": attacker.to_dict()},
                       context["parents"], hlc)
    refused = httpx.post(url, json={"event": event.to_json().decode()})
    assert refused.status_code == 403
    assert "credential-not-an-upgrade" in refused.json()["error"]
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        assert not any(e.type == "member.credential" for e in store.events())
    assert isinstance(event, Event)
