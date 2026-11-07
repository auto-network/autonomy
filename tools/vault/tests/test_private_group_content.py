"""A private group's rows: sealed Settings records inside the group (L2).

Bead B4 (auto-no904), design of record graph://912cc9da-fb3 §2b, §2c, D3.
A private group's row is its whole signed Settings record sealed by the
group's storage generation into a content object in the envelope pool: no
row of the organization's store names it. The write API judges a write at
the member's augmented fold. Every row also gets an entry in its group's
chain (auto-9wy3r.1), and each member counts a row only through its entry:
valid at the entry's own ancestry and not beside a removal of its signer.
The causally newest counted revision per name wins. Each test drives the
real write API (``write_by_key`` / the persona prepare and commit) and the
real views, as each member's own dashboard.
"""

from __future__ import annotations

import shutil
import sqlite3

import pytest

from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID
from tools.graph.schemas.vault_definition import SET_ID as DEFINITION_SET_ID, read_definition
from tools.network.ledger.store import org_ledger_db_path
from tools.network.settingskit.envelope import build_record, sign_record
from tools.vault import private_domain
from tools.vault.private_domain import row_plaintext, stored_form
from tools.vault.tests.org_vault_harness import ORG, LifecycleOrg

@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch)
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


def _pair(org):
    """O founds; A charters private {A, B}; C is in the organization only."""
    a, b, c = org.admit(), org.admit(), org.admit()
    org.act_as(a)
    charter = org.charter_private(a, "quokka-crew", [a, b])
    return a, b, c, charter


def _live(org, key, set_id=ORG_VAULT_AUDITED_SET_ID):
    """The acting dashboard's live revision of *key*, or None."""
    return org.view.get(org.cache, set_id, key)


def test_a_private_row_is_no_row_of_the_organization(org):
    """§2b: neither the name, the value nor a locator naming the group's
    domain reaches the organization's store; the pool grows."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    a, b, _c, charter = _pair(org)
    rows, replicated = org.org_vault_rows(), org.replicated_counts()
    org.ensure_generation(charter.group_id)
    org.write_audited("zebra-token", "zebra-value", group=charter.group_id)
    org.write_secured("okapi-key", "okapi-value", group=charter.group_id)

    assert org.org_vault_rows() == rows
    assert org.replicated_counts() == replicated
    with open(org_ledger_db_path(ORG), "rb") as handle:
        raw = handle.read()
    for text in ("zebra-token", "zebra-value", "okapi-key", "okapi-value", "quokka-crew"):
        assert text.encode() not in raw, text
    assert org.reads_group(b, "zebra-token") == "zebra-value"
    assert org.reads_group(b, "okapi-key", secured=True) == "okapi-value"


def test_a_member_writes_on_the_augmented_fold_and_a_non_member_cannot(org):
    """The write API judges a private write at the member's augmented fold
    (decision 7): B, a member who is not the group's admin, writes; C, who is
    not in the group, cannot."""
    from tools.vault.key_sealer import VaultSealerNotReady

    a, b, c, charter = _pair(org)
    org.act_as(b)
    org.write_audited("by-b", "b-1", group=charter.group_id)
    assert org.reads_group(a, "by-b") == "b-1"
    org.act_as(c)
    with pytest.raises(VaultSealerNotReady):
        org.write_audited("by-c", "c-1", group=charter.group_id)
    assert org.reads_group(a, "by-c") is None


def test_a_forged_or_outsider_row_is_ignored(org):
    """§2c, members on read: a row sealed into the group under a valid epoch
    and generation counts only if its signature verifies and its signer is a
    current member of the group."""
    a, b, c, charter = _pair(org)
    org.write_audited("t", "real", group=charter.group_id)
    writer, view = settings_ops._private_writer, org.view
    genesis = view.seams()[0].genesis_id

    def smuggle(key, value, signer, *, tamper=False, signed_at=None):
        record = build_record(
            org=genesis, set_id=ORG_VAULT_AUDITED_SET_ID, key=key, schema_revision=1,
            publication_state="raw", deprecated=False, successor_id=None,
            payload=stored_form("audited", {"value": value}),
            signed_at=signed_at or 9_000_000_000_000, signing_key=signer.public_hex, witness=None)
        signature = sign_record(signer, record)
        if tamper:
            record = {**record, "payload": stored_form("audited", {"value": "tampered"})}
        _sid, object_id, revision_id = writer._ids(view, charter.group_id,
                                                   ORG_VAULT_AUDITED_SET_ID, key)
        writer._seal(ORG, view, charter.group_id, object_id=object_id, revision_id=revision_id,
                     plaintext=row_plaintext(record, signature), signer=record["signing_key"])

    smuggle("t", "from-c", org.principals[c.public_hex]["delegate"])     # an outsider
    smuggle("t", "from-a", org.principals[a.public_hex]["delegate"], tamper=True)
    smuggle("only-c", "from-c", org.principals[c.public_hex]["delegate"])
    for persona in (a, b):
        assert org.reads_group(persona, "t") == "real"
        assert org.reads_group(persona, "only-c") is None


def _removal(org, charter, remover, subject):
    """*remover*'s dashboard removes *subject* from the group; returns the
    removal event."""
    org.act_as(remover)
    org.group_change(remover, charter, "remove", subject)
    org.view.refresh()
    return next(e for e in org.view.events.values()
                if e.type == "group.remove" and e.payload["record"]["subject"] == subject.public_hex)


def test_a_departed_signers_earlier_row_stays_valid_on_a_fresh_reader(org):
    """B writes while a member; A removes B and nothing is rewritten. A reader
    with no local state at all (a member added after the removal, and A on a
    fresh machine) counts B's row through its entry in the chain."""
    a, b, c, charter = _pair(org)
    org.act_as(b)
    org.write_audited("k", "v1", group=charter.group_id)
    b_revision = _live(org, "k").revision_id
    _removal(org, charter, a, b)

    org.group_change(a, charter, "add", c)
    org.provision()
    assert org.reads_group(c, "k") == "v1", "a newcomer after the removal counts it"
    fresh = org.private_view_of(a)                      # A's fresh machine: a new view
    fresh_cache = org.unlock(a)
    fresh.recover(fresh_cache)
    assert fresh.get(fresh_cache, ORG_VAULT_AUDITED_SET_ID, "k").revision_id == b_revision


def test_a_removed_members_write_beside_its_removal_is_refused(org):
    """B, removed from the group but still in the organization, writes through
    its own dashboard, whose view never opens its removal: its entries cite
    the heads before the removal, beside it. No reader counts them."""
    a, b, c, charter = _pair(org)
    org.act_as(b)
    org.write_audited("k", "v1", group=charter.group_id)
    _removal(org, charter, a, b)

    org.act_as(b, unlock=False)          # B's running dashboard, stale
    org.write_audited("k", "evil", group=charter.group_id)
    org.write_audited("fresh", "evil", group=charter.group_id)

    assert org.reads_group(a, "k") == "v1"
    assert org.reads_group(a, "fresh") is None
    org.act_as(a)
    org.group_change(a, charter, "add", c)
    org.provision()
    assert org.reads_group(c, "k") == "v1"
    assert org.reads_group(c, "fresh") is None


def test_a_removed_members_write_citing_its_removal_is_refused(org):
    """B's software learns its removal (from a colluder) and cites it: B is no
    member at the entry's own ancestry, so no reader counts the row."""
    a, b, _c, charter = _pair(org)
    org.act_as(b)
    org.write_audited("k", "v1", group=charter.group_id)
    removal = _removal(org, charter, a, b)

    org.act_as(b, unlock=False)          # B's running dashboard, stale
    b_view = org.view

    def citing_removal(group_id, digest, signer, author, object_id):
        # B's own software: the entry cites the removal (and B's heads),
        # past every parent's HLC; nothing else about the write changes.
        from tools.network.ledger import HLC
        from tools.network.ledger.events import make_event
        from tools.network.storagekit import private_envelope as pe
        from tools.network.storagekit.private_log import content_entry_payload

        parents = sorted({*b_view.event_parents(group_id), removal.event_id})
        event = make_event(author, content_entry_payload(group_id, digest, signer, object_id),
                           parents,
                           HLC(removal.hlc.ts + 10**9))
        return pe.LOG_EVENT, event.to_json()

    b_view.content_entry = citing_removal
    try:
        org.write_audited("cites", "evil", group=charter.group_id)
    finally:
        del b_view.content_entry
    assert org.reads_group(a, "cites") is None
    assert org.reads_group(a, "k") == "v1"


def test_a_private_deposit_is_validated_against_the_row_really_deposited(org):
    """Central's proof of a deposit to a private group: the setting id the
    deposit's write returned is accepted while that row is the group's live
    revision, as an independent member's fresh sign-in reads it from the
    pool; another deposit's id, a made-up id, and the id of a revision since
    replaced are refused."""
    from uuid import uuid4

    from tools.dashboard.vault_seal_central import row_matches_destination

    a, b, _c, charter = _pair(org)
    destination = {"org": ORG, "group_id": charter.group_id,
                   "set_id": ORG_VAULT_AUDITED_SET_ID, "key": "ghcr-token"}
    deposited = settings_ops.write_by_key(ORG_VAULT_AUDITED_SET_ID, 1, "ghcr-token",
                                          {"value": "ghcr-1"}, org=ORG,
                                          vault_group_id=charter.group_id)
    other = settings_ops.write_by_key(ORG_VAULT_AUDITED_SET_ID, 1, "other-token",
                                      {"value": "o-1"}, org=ORG, vault_group_id=charter.group_id)
    # The pool holds the deposit: B's own sign-in opens it.
    assert org.reads_group(b, "ghcr-token") == "ghcr-1"
    org.act_as(a)
    assert row_matches_destination(deposited, destination)
    assert not row_matches_destination(other, destination)
    assert not row_matches_destination(str(uuid4()), destination)

    org.act_as(b)
    replaced_by = settings_ops.write_by_key(ORG_VAULT_AUDITED_SET_ID, 1, "ghcr-token",
                                            {"value": "ghcr-2"}, org=ORG,
                                            vault_group_id=charter.group_id)
    assert org.reads_group(a, "ghcr-token") == "ghcr-2"
    org.act_as(a)
    assert not row_matches_destination(deposited, destination)
    assert row_matches_destination(replaced_by, destination)


def test_the_newest_valid_revision_wins_and_a_tombstone_deletes(org):
    """R-b and R-c: the newest valid revision by signed_at; a tombstone (a
    signed revision with payload None) removes the name from reads."""
    a, b, _c, charter = _pair(org)
    org.write_audited("k", "v1", group=charter.group_id)
    org.act_as(b)
    org.write_audited("k", "v2", group=charter.group_id)
    assert org.reads_group(a, "k") == "v2"
    settings_ops.write_by_key(ORG_VAULT_AUDITED_SET_ID, 1, "k", None, org=ORG,
                              vault_group_id=charter.group_id)
    assert org.reads_group(a, "k") is None
    org.act_as(a)
    assert "k" not in {r.key for r in org.view.list(org.cache, ORG_VAULT_AUDITED_SET_ID)}


_DEFINITION = {"title": "Release signing key", "description": "The cosign key.",
               "kind": "file", "scope": "organization", "tier": "audited",
               "audience": "organization", "access": "session"}


def test_a_definition_lives_inside_the_group_and_names_it_as_its_audience(org):
    """§2b: a registry definition written with --to lives in the group; its
    audience is the group it lives in. Members find it; others do not."""
    a, b, c, charter = _pair(org)
    settings_ops.write_by_key(DEFINITION_SET_ID, 1, "cosign-release-key", _DEFINITION,
                              org=ORG, vault_group_id=charter.group_id)
    assert settings_ops.list_private(ORG, DEFINITION_SET_ID)
    defined = read_definition(ORG, "cosign-release-key")
    assert defined["audience"] == charter.group_id and defined["title"] == "Release signing key"
    org.act_as(b)
    assert read_definition(ORG, "cosign-release-key")["audience"] == charter.group_id
    org.act_as(c)
    assert read_definition(ORG, "cosign-release-key") is None


def test_a_definition_naming_a_retired_public_group_is_moved_into_its_private_group(org):
    """An organization definition whose audience names a retired public group
    (Blindhash's, chartered before D1) is read as before and names no group,
    so a deposit for it resolves nothing. Once a private group of that name
    is chartered the name resolves to it, and the definition moves into it
    with a plain remove and add."""
    from tools.dashboard.vault_seal_central import member_fold
    from tools.network.storagekit.errors import StorageError
    from tools.network.storagekit.groups import resolve_group

    a, b = org.admit(), org.admit()
    org.act_as(a)
    org.charter_retired(a, [a, b])
    settings_ops.write_by_key(DEFINITION_SET_ID, 1, "fleet-ssh-key",
                              {**_DEFINITION, "audience": "legacy-public"}, org=ORG)
    assert read_definition(ORG, "fleet-ssh-key")["audience"] == "legacy-public"
    with pytest.raises(StorageError, match="no secret group"):
        resolve_group(member_fold(ORG), "legacy-public")

    charter = org.charter_private(a, "legacy-public", [a, b])
    assert resolve_group(member_fold(ORG), "legacy-public") == charter.group_id
    [held] = settings_ops.read_set(DEFINITION_SET_ID, org=ORG, peers=[],
                                   key_equals="fleet-ssh-key").members
    settings_ops.remove_setting(held.id, org=ORG)
    settings_ops.write_by_key(DEFINITION_SET_ID, 1, "fleet-ssh-key", _DEFINITION, org=ORG,
                              vault_group_id=charter.group_id)
    assert read_definition(ORG, "fleet-ssh-key")["audience"] == charter.group_id


def test_a_name_defined_in_the_organization_and_a_group_is_ambiguous(org):
    """R-d: the same definition name in the organization and a private group
    is refused, as --to refuses an ambiguous group name."""
    _a, _b, _c, charter = _pair(org)
    settings_ops.write_by_key(DEFINITION_SET_ID, 1, "ghcr-token", _DEFINITION, org=ORG)
    assert read_definition(ORG, "ghcr-token")["audience"] == "organization"
    settings_ops.write_by_key(DEFINITION_SET_ID, 1, "ghcr-token", _DEFINITION, org=ORG,
                              vault_group_id=charter.group_id)
    with pytest.raises(ValueError, match="ambiguous|defined in the organization"):
        read_definition(ORG, "ghcr-token")


def test_a_private_secured_secret_opens_through_central_open(org):
    """R-e: the Central open of a private group's secured secret freezes the
    row and its class from the member's view and opens it with the content
    key the member's browser unwrapped."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    from tools.dashboard import vault_open_approvals as opening
    from tools.vault.policy_class import ORGANIZATION_POLICY, open_cek

    a, _b, _c, charter = _pair(org)
    org.ensure_generation(charter.group_id)
    org.write_secured("okapi-key", "okapi-value", group=charter.group_id)
    from tools.graph.schemas.vault_credential import ORG_VAULT_SECURED_SET_ID

    row, sealed, _body = opening._private_secured(ORG, ORG_VAULT_SECURED_SET_ID, "okapi-key")
    snapshot, record = opening._class_snapshot(sealed["policy_class_id"], ORG,
                                               gen_id=sealed["sealed_cek"]["gen_id"])
    assert snapshot["class_id"] == charter.group_id
    request = {"setting": {"set_id": ORG_VAULT_SECURED_SET_ID, "key": "okapi-key"}}
    staged = {"org": ORG, "group_id": row.group_id, "setting_id": row.revision_id,
              "sealed_digest": opening._digest(sealed)}
    cek = open_cek(record, {a.public_hex: org.principals[a.public_hex]["anchor_seed"]},
                   sealed["sealed_cek"], genesis_id=row.header.genesis_id,
                   setting_name=row.header.object_id, required_policy=ORGANIZATION_POLICY)
    assert opening._open_frozen(request, staged, bytearray(cek)) == {"value": "okapi-value"}

    # A revision written after the request froze is refused, not opened.
    org.write_secured("okapi-key", "okapi-v2", group=charter.group_id)
    from tools.vault.errors import VaultError

    with pytest.raises(VaultError, match="changed"):
        opening._open_frozen(request, staged, bytearray(cek))


def test_a_direct_add_setting_into_a_private_group_is_refused(org):
    """Only write_by_key's private path writes a group's row: the plain
    Settings write path, handed a private group, refuses with the value
    unwritten rather than storing or deferring anything."""
    from tools.vault.key_sealer import VaultSealerNotReady

    _a, _b, _c, charter = _pair(org)
    rows = org.org_vault_rows()
    with pytest.raises(VaultSealerNotReady):
        settings_ops.add_setting(ORG_VAULT_AUDITED_SET_ID, 1, "direct", {"value": "d"},
                                 org=ORG, vault_group_id=charter.group_id)
    assert org.org_vault_rows() == rows
    assert org.reads_group(_a, "direct") is None


def test_a_secured_commit_after_a_removal_fails_closed(org):
    """R-i: a secured row's inner body binds the storage state chosen when
    it was prepared; a removal landing before the member signs makes that
    state unsafe, and the commit's own state selection refuses
    (StateAdvanceRequired) rather than sealing it under another state."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    from tools.graph.schemas.vault_credential import ORG_VAULT_SECURED_SET_ID
    from tools.network.storagekit.lifecycle import StateAdvanceRequired

    a, b, _c, charter = _pair(org)
    org.ensure_generation(charter.group_id)
    org.write_secured("okapi-key", "v1", group=charter.group_id)
    pending = settings_ops.prepare_persona_write(
        ORG_VAULT_SECURED_SET_ID, 1, "okapi-key", {"value": "v2"}, org=ORG,
        vault_group_id=charter.group_id)
    org.group_change(a, charter, "remove", b)
    with pytest.raises(StateAdvanceRequired):
        settings_ops.commit_persona_write(pending, sign_record(a, pending.record))
    assert org.reads_group(a, "okapi-key", secured=True) == "v1"


# ── the one-time migration into the chain (auto-9wy3r.1) ─────────────────


def _legacy(monkeypatch):
    """Rows written as before content entries existed: the content object
    goes into the pool with no entry in the group's chain."""
    def publish_row(self, group_id, advance, header, body, author, seams, *, digest, signer):
        items = list(private_domain._advance_items(advance))
        items.append((private_domain.pe.CONTENT_OBJECT,
                      private_domain.content_object_body(header, body)))
        self.emit(group_id, items, author, seams)
        self.refresh()
    monkeypatch.setattr(private_domain.PrivateView, "publish_row", publish_row)


def _migrate(org, persona, *, apply):
    org.act_as(persona)
    author = org.principals[persona.public_hex]["delegate"]
    return org.view.chain_migration(org.cache, author, apply=apply)


def test_legacy_rows_count_only_once_their_signers_dashboard_migrates_them(org, monkeypatch):
    """Rows with no entry do not count. The dry run writes nothing and names,
    per row, what it would do; applying writes an entry for each live row
    this member signed, and another member's rows wait for their dashboard."""
    a, b, _c, charter = _pair(org)
    with monkeypatch.context() as before:
        _legacy(before)
        org.act_as(a)
        org.write_audited("ka", "v1", group=charter.group_id)
        org.write_audited("ka", "v2", group=charter.group_id)
        org.act_as(b)
        org.write_audited("kb", "b1", group=charter.group_id)
    assert org.reads_group(a, "ka") is None, "a row with no entry does not count"

    pool = _pool_rows(org)
    dry = _migrate(org, a, apply=False)
    assert _pool_rows(org) == pool, "the dry run writes nothing"
    actions = sorted((r["name"].split("/")[-1], r["action"]) for r in dry["rows"])
    assert actions == [("ka", "superseded"), ("ka", "write"), ("kb", "other_member")]

    _migrate(org, a, apply=True)
    assert org.reads_group(a, "ka") == "v2"
    assert org.reads_group(a, "kb") is None
    _migrate(org, b, apply=True)
    assert org.reads_group(a, "kb") == "b1"
    assert _migrate(org, a, apply=False)["rows"] == [r for r in dry["rows"] if r["action"] == "superseded"]


def test_a_legacy_row_whose_signer_left_is_named_and_gets_no_entry(org, monkeypatch):
    a, b, _c, charter = _pair(org)
    with monkeypatch.context() as before:
        _legacy(before)
        org.act_as(b)
        org.write_audited("kb", "b1", group=charter.group_id)
    _removal(org, charter, a, b)
    dry = _migrate(org, a, apply=True)
    assert [(r["name"].split("/")[-1], r["action"], r["signer_persona"]) for r in dry["rows"]] == \
        [("kb", "signer_not_member", b.public_hex)]
    assert org.reads_group(a, "kb") is None


def _pool_rows(org):
    import sqlite3 as _sql
    from contextlib import closing

    from tools.network.storagekit import private_pool
    from tools.vault.db_content_store import vault_db_path_for

    with closing(_sql.connect(vault_db_path_for(ORG))) as conn:
        return len(private_pool.rows(conn))


def test_a_row_this_dashboard_cannot_open_is_named_and_blocks_the_migration(org, monkeypatch):
    """A dashboard whose storage generations are not back in its key cache
    (a hot reload before recovery) cannot open a legacy row: the dry run
    names it unopened, apply writes nothing, and once the generations are
    recovered the row is migrated as usual."""
    a, _b, _c, charter = _pair(org)
    with monkeypatch.context() as before:
        _legacy(before)
        org.act_as(a)
        org.write_audited("ka", "v1", group=charter.group_id)
    view, cache = org.private_view_of(a), org.unlock(a)    # nothing recovered yet
    delegate = org.principals[a.public_hex]["delegate"]

    plan = view.chain_migration(cache, delegate)
    assert [(r["kind"], r["action"]) for r in plan["rows"]] == [("content", "unopened")]
    pool = _pool_rows(org)
    with pytest.raises(private_domain.ChainMigrationIncomplete):
        view.chain_migration(cache, delegate, apply=True)
    assert _pool_rows(org) == pool, "nothing was written"

    diagnosis = plan["rows"][0]["diagnosis"]
    view.recover(cache)
    state_id = view.rows(cache)[0].header.storage_state_id
    # The diagnosis names the row's real storage state and why it did not
    # open here: the descriptor is accepted and a grant to a key this
    # dashboard holds is admitted, but the secret was not in the cache.
    assert diagnosis["storage_state_id"] == state_id
    assert diagnosis["domain_id"] == view.rows(cache)[0].header.domain_id
    assert diagnosis["descriptor"] == "accepted"
    assert diagnosis["secret_held"] is False
    held = [g for g in diagnosis["grants"] if g["recipient_held"]]
    assert held and all(g["status"] == "accepted" and g["admission"] == "admitted" for g in held)
    assert set(diagnosis["held_kem_key_ids"]) == set(view.kem_keys)
    import json as _json
    assert cache.secrets[state_id].hex() not in _json.dumps(plan), "nothing secret in the output"
    assert [r["action"] for r in view.chain_migration(cache, delegate)["rows"]] == ["write"]
    view.chain_migration(cache, delegate, apply=True)
    assert view.get(cache, ORG_VAULT_AUDITED_SET_ID, "ka").value() == {"value": "v1"}
