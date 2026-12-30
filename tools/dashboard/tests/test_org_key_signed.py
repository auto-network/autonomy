"""The key row of an organization, signed by the computer that founded it:
the owner's second computer gets it in whichever order things arrive, a
member never does, and the founding doesn't depend on it."""
from __future__ import annotations

import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import org_key_signed, unlock_routes
from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.network_identity import NETWORK_ORG_KEY_SET_ID, ORG_ROOT_ARMOR_PURPOSE
from tools.network.fleet_sync.tests.test_org_channel_routing import Member
from tools.network.fleet_sync.tests.test_own_entries_from_members import persons_two, pull
from tools.network.fleet_sync.tests.test_signed_settings_boundary import _event_rows
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import record_from_row, verify_record
from tools.network.storagekit import storage_delegate_scopes

ORG = "alpha"
COLUMNS = "id,set_id,schema_revision,key,payload,publication_state"


class Founding:
    """An organization of *ann*'s, founded on *home* step by step."""

    def __init__(self, home, ann: KeyPair):
        self.home, self.ann, self.sim = home, ann, Sim()
        scopes = storage_delegate_scopes(organization_content_domain_id(self.sim.genesis_id))
        self.sim.role_define(self.sim.root, "member", scope_set=scopes, requires="self")
        self.sim.claim(self.sim.invite(self.sim.root, "member", invite_key=ann), ann, ann)
        self.delegate = KeyPair.generate()
        self.sim.delegate(ann, self.delegate, scopes, ttl=60_000)
        self.payload = {"root_pub": self.sim.root.public_hex, "sealed_root_key": "02" + "ab" * 80,
                        "owner_kem_pub": "cd" * 32, "seal_purpose": ORG_ROOT_ARMOR_PURPOSE}

    def _write(self, rows):
        db = GraphDB(self.home.alpha)
        try:
            db.conn.executemany(f"INSERT INTO settings({COLUMNS},created_at) VALUES(?,?,?,?,?,?,'2026-12-29T00:00:00Z')", rows)
            db.conn.commit()
        finally:
            db.close()

    def key(self, **other):
        self._write([("the-key", NETWORK_ORG_KEY_SET_ID, 2, "default", json.dumps({**self.payload, **other}), "raw")])

    def ledger(self):
        self._write(list(_event_rows(self.sim, None)))

    def unlock(self):
        """This computer holds its key for the organization from now on."""
        context = settings_ops.SigningContext(
            key=self.delegate, terminal_persona=self.ann.public_hex, genesis_id=self.sim.genesis_id)
        settings_ops.install_signer_provider(lambda org: context if org == ORG else None)


@pytest.fixture
def people(tmp_path, monkeypatch, request):
    seeded = getattr(request, "param", True)
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members, second_seeded=seeded)
    friend = Member(tmp_path, "friend", bob, members, seeded=seeded)
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_UNSIGNED_WARNED", set())
    monkeypatch.setattr(org_key_signed.org_ops, "list_orgs",
                        lambda: [SimpleNamespace(slug=slug, type="shared") for slug in ("personal", ORG)])
    on(monkeypatch, home)
    yield home, second, friend, Founding(home, ann)
    authority.forget()
    GraphDB.close_all_pooled()


def on(monkeypatch, member):
    """What runs next runs on *member*'s computer."""
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(member.orgs_dir))
    GraphDB.close_all_pooled()
    authority.forget()


def rows(member) -> list[dict]:
    with sqlite3.connect(member.alpha) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM settings WHERE set_id=?", (NETWORK_ORG_KEY_SET_ID,))]


def anywhere(member) -> bool:
    """Whether the sealed key stands in any table, refused rows included."""
    with sqlite3.connect(member.alpha) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            try:
                found = conn.execute(f'SELECT * FROM "{table}"').fetchall()
            except sqlite3.OperationalError:
                continue
            if any(("ab" * 40) in (c.decode("utf-8", "replace") if isinstance(c, bytes) else str(c)) for r in found for c in r):
                return True
    return False


def test_it_is_signed_once_and_verifies(people):
    home, _second, _friend, founding = people
    founding.key(); founding.ledger()
    assert org_key_signed.sign(ORG) is False and rows(home)[0]["signature"] is None     # no key here yet
    founding.unlock()
    assert org_key_signed.sign(ORG) is True
    (row,) = rows(home)
    verify_record(record_from_row(row, founding.sim.genesis_id), row["signature"])
    assert row["id"] == "the-key" and json.loads(row["payload"]) == founding.payload
    assert org_key_signed.sign(ORG) is False and rows(home) == [row]                     # and not again


@pytest.mark.parametrize("people", [True, False], indirect=True, ids=["changes", "the first, whole one"])
@pytest.mark.parametrize("steps", ["key ledger pull sign pull", "key pull ledger pull sign pull", "ledger key pull sign pull",
                                   "key ledger sign pull", "ledger pull key pull sign pull"])
def test_the_owners_second_computer_has_it_and_a_member_never(people, steps):
    home, second, friend, founding = people
    for step in steps.split():
        if step == "pull":
            pull(second, home, as_member=False)
            pull(friend, home)
            pull(friend, second)
        elif step == "sign":
            founding.unlock()
            assert org_key_signed.sign(ORG)
        else:
            getattr(founding, step)()
    pull(second, home, as_member=False)
    (row,) = rows(second)
    assert row["signature"] == rows(home)[0]["signature"] and json.loads(row["payload"]) == founding.payload
    assert rows(friend) == [] and not anywhere(friend)


def test_the_second_computer_signs_nothing_of_its_own(people, monkeypatch):
    home, second, _friend, founding = people
    founding.key(); pull(second, home, as_member=False)
    founding.ledger(); pull(second, home, as_member=False)
    assert len(rows(second)) == 1                       # it came before the ledger, so it was let in
    founding.unlock(); on(monkeypatch, second)
    assert org_key_signed.sign(ORG) is False and rows(second)[0]["signature"] is None
    on(monkeypatch, home)
    assert org_key_signed.sign(ORG) is True
    pull(second, home, as_member=False)
    assert [r["signature"] for r in rows(second)] == [rows(home)[0]["signature"]]


def test_a_founding_cut_off_before_the_signing_goes_on_at_the_next_sign_in(people):
    home, _second, _friend, founding = people
    founding.key(); founding.ledger()
    org_key_signed.sign_all()
    assert rows(home)[0]["signature"] is None
    founding.unlock()
    org_key_signed.sign_all()
    assert rows(home)[0]["signature"]


def test_a_key_the_ledger_does_not_name_is_not_signed(people):
    home, _second, _friend, founding = people
    founding.key(root_pub="ef" * 32); founding.ledger(); founding.unlock()
    assert org_key_signed.sign(ORG) is False and rows(home)[0]["signature"] is None


def test_a_failure_is_said_and_stops_nobody(people, monkeypatch, caplog):
    _home, _second, _friend, founding = people
    founding.key(); founding.ledger(); founding.unlock()

    def broken(*_a, **_kw):
        raise RuntimeError("no")
    monkeypatch.setattr(settings_ops, "_envelope_columns", broken)
    unlock_routes._schedule_org_key_signing()
    deadline = time.monotonic() + 10
    while "was not signed" not in caplog.text and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "the next sign-in tries again" in caplog.text
    monkeypatch.setattr(org_key_signed.org_ops, "list_orgs", broken)
    org_key_signed.sign_all()
