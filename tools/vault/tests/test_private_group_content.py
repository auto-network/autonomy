"""A private group's rows: sealed Settings records inside the group (L2).

Bead B4 (auto-no904), design of record graph://912cc9da-fb3 §2b, §2c, D3.
A private group's row is its whole signed Settings record sealed by the
group's storage generation into a content object in the envelope pool: no
row of the organization's store names it. The write API judges a write at
the member's augmented fold; each member judges every row on read (its
signer a current member of the group), keeps the newest valid revision per
name, and adopts by reseal the live revisions it accepted before their
signer left. Each test drives the real write API (``write_by_key`` /
the persona prepare and commit), the real views and the real sign-in
adoption call, as each member's own dashboard.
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

#: Production's accepted-rows destination, kept before the harness replaces
#: it with one store per simulated dashboard.
_PRODUCTION_ACCEPTED_CONN = private_domain._accepted_conn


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


def _adopt(org, persona) -> int:
    """*persona*'s dashboard at sign-in: the production adoption call."""
    from tools.dashboard import unlock_routes

    org.act_as(persona)
    return unlock_routes.adopt_private_rows(ORG)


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
        _sid, object_id, revision_id = writer._ids(genesis)
        writer._seal(ORG, view, charter.group_id, object_id=object_id, revision_id=revision_id,
                     plaintext=row_plaintext(record, signature))

    smuggle("t", "from-c", org.principals[c.public_hex]["delegate"])     # an outsider
    smuggle("t", "from-a", org.principals[a.public_hex]["delegate"], tamper=True)
    smuggle("only-c", "from-c", org.principals[c.public_hex]["delegate"])
    for persona in (a, b):
        assert org.reads_group(persona, "t") == "real"
        assert org.reads_group(persona, "only-c") is None
    assert _adopt(org, a) == 0, "an outsider's row is never adopted"


def test_a_departed_signers_revision_survives_through_adopt_by_reseal(org):
    """§2c: B writes; A's dashboard accepts it; A removes B from the group.
    The revision no longer counts (its signer left) until A's dashboard
    reseals it under its own delegate, closed to B and open to a newcomer."""
    a, b, c, charter = _pair(org)
    org.act_as(b)
    org.write_audited("k", "v1", group=charter.group_id)
    b_revision = _live(org, "k").revision_id
    assert _adopt(org, a) == 0                          # A's sign-in: accepted, nothing to adopt
    assert _live(org, "k").revision_id == b_revision

    org.group_change(a, charter, "remove", b)
    org.act_as(a)
    assert _live(org, "k") is None, "a departed signer's row no longer counts"
    assert _adopt(org, a) == 1
    adopted = _live(org, "k")
    assert adopted.value() == {"value": "v1"}
    assert adopted.revision_id != b_revision
    assert adopted.signing_key == org.principals[a.public_hex]["delegate"].public_hex
    # The reseal is a write after the removal: a new generation B never holds.
    b_view, b_cache = org.private_view_of(b), org.unlock(b)
    b_view.recover(b_cache)
    assert adopted.revision_id not in {r.revision_id for r in b_view.rows(b_cache)}
    assert _adopt(org, a) == 0, "adopted once"

    org.group_change(a, charter, "add", c)
    org.provision()
    assert org.reads_group(c, "k") == "v1"


def test_a_backdated_row_after_removal_is_refused(org, monkeypatch):
    """§2c: B, removed but still holding the old epoch and generation, writes
    a revision dated before its removal. No member counts it or adopts it."""
    from tools.network import clock

    a, b, _c, charter = _pair(org)
    org.act_as(b)
    org.write_audited("k", "v1", group=charter.group_id)
    signed_v1 = _live(org, "k").record["signed_at"]
    assert _adopt(org, a) == 0
    org.group_change(a, charter, "remove", b)
    assert _adopt(org, a) == 1                          # v1 adopted

    org.act_as(b)                                       # B's view never opens its removal
    with monkeypatch.context() as backdate:
        backdate.setattr(clock, "now_ms", lambda: signed_v1 + 1)
        org.write_audited("k", "evil", group=charter.group_id)
        org.write_audited("fresh", "evil", group=charter.group_id)

    assert _adopt(org, a) == 0
    assert org.reads_group(a, "k") == "v1"
    assert org.reads_group(a, "fresh") is None


def test_a_row_first_seen_with_its_signers_removal_is_not_adopted(org):
    """Adoption is only for revisions accepted BEFORE the removal was seen:
    one A's dashboard never judged before it removed B is not adopted. What
    A accepted survives A's restart (the machine-store record)."""
    a, b, _c, charter = _pair(org)
    org.act_as(b)
    org.write_audited("seen", "s1", group=charter.group_id)
    assert _adopt(org, a) == 0                          # A accepts "seen"
    org.act_as(b)
    org.write_audited("unseen", "u1", group=charter.group_id)
    org.act_as(a)                                       # a restart: a fresh view
    org.group_change(a, charter, "remove", b)
    assert _adopt(org, a) == 1
    assert org.reads_group(a, "seen") == "s1"
    assert org.reads_group(a, "unseen") is None


def test_the_accepted_record_is_a_local_machine_table(org, monkeypatch, tmp_path):
    """R-a: production resolves where the accepted rows go. After a real
    judgement, the row is in the private_accepted table of the machine-homed
    store (found on disk by its file name, not through the resolver) and the
    organization's replicated store has no such table."""
    a, _b, _c, charter = _pair(org)
    org.write_audited("k", "v1", group=charter.group_id)
    # This test only: production's own destination, not the harness's
    # per-dashboard stand-in.
    monkeypatch.setattr(private_domain, "_accepted_conn", _PRODUCTION_ACCEPTED_CONN)
    assert _adopt(org, a) == 0                          # the sign-in judgement
    row_key = _live(org, "k").row_key

    [machine] = list(tmp_path.rglob("machine.db"))
    assert machine != org_ledger_db_path(ORG)
    conn = sqlite3.connect(machine)
    try:
        assert conn.execute("SELECT 1 FROM private_accepted WHERE row_key = ?",
                            (row_key,)).fetchone() is not None
    finally:
        conn.close()
    conn = sqlite3.connect(org_ledger_db_path(ORG))
    try:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name = 'private_accepted'"
                                ).fetchall()
    finally:
        conn.close()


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
