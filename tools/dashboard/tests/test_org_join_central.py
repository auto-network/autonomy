"""A join request is heard: one item in Central for whoever may approve,
leading to the members page, gone once the request is settled."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from tools.dashboard import claim_service, org_join_central as central
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService, ApprovalServiceError, HumanApprovalActor, InMemoryApprovalStore,
)
from tools.dashboard.tests.test_join_requests_elsewhere import (  # noqa: F401
    _invite, _member_role, ledger,
)
from tools.dashboard.tests.test_org_membership_routes import (  # noqa: F401
    BEARER, NOW_MS, SAM_SEED, founded,
)
from tools.network.idkit.persona import derive_persona
from tools.network.ledger import approval_signing_input
from tools.network.ledger.events import HLC, make_event


@pytest.fixture
def approvals(monkeypatch):
    service = ApprovalService(
        registry=build_production_registry(runtimes={central.KIND: central.build_approval_runtime()}),
        store=InMemoryApprovalStore(), personal_root_resolver=lambda: "a" * 64)
    monkeypatch.setattr(central, "_runtime", lambda: SimpleNamespace(approvals=service))
    service.real_slug = central._local_slug
    monkeypatch.setattr(central, "_local_slug", lambda genesis: "testorg")
    monkeypatch.setattr("tools.dashboard.org_identity.resolve_org_identity",
                        lambda slug: {"name": "Test Club"})
    return service


def _ask(store, record, invite, name="Sam", hlc=6_000):
    sam = derive_persona(SAM_SEED, record.genesis_id)
    claim = make_event(sam, {
        "type": "member.claim", "invite_ref": invite, "persona_pub": sam.public_hex,
        "profile": {"display_name": name}, "approvals": [], "token": BEARER,
    }, list(store.heads()), HLC(NOW_MS + hlc, 0))
    assert claim_service.submit("testorg", claim.to_json())["status"] == "pending"
    return sam, claim


def _open(service):
    return [s for s in service.list_statuses() if s.resolution is None]


@pytest.fixture
def asked(ledger, approvals, monkeypatch):  # noqa: F811
    store, record, founder = ledger
    monkeypatch.setattr("tools.dashboard.org_membership_routes._member_profiles",
                        lambda slug: {founder.public_hex: {"display_name": "Alice"}})
    _member_role(store, founder)
    invite = _invite(store, founder, max_uses=5)
    sam, claim = _ask(store, record, invite)
    return SimpleNamespace(store=store, founder=founder, invite=invite, sam=sam, claim=claim,
                           approvals=approvals, real_slug=approvals.real_slug,
                           path=claim_service.org_ledger_db_path("testorg"))


def test_a_request_raises_one_item_that_says_who_and_by_whom(asked):
    [status] = _open(asked.approvals)
    review = status.request.payload["safe_review"]
    assert central.inbox_text(status) == ("Sam wants to join Test Club", "Invited by Alice.")
    assert review["role"] == "member"
    # Another computer may call it something else: only its identity travels.
    assert "testorg" not in str(status.request.payload)
    # The signed claim carries the invitation's secret: none of it travels.
    assert BEARER not in str(status.request.payload)
    # The same signed request again, after a lost answer, is the same item.
    assert claim_service.submit("testorg", asked.claim.to_json())["status"] == "pending"
    assert len(_open(asked.approvals)) == 1
    assert central.operator_result(status) == {"state": "waiting", "organization": "testorg"}


def test_nothing_is_decided_in_central(asked):
    [status] = _open(asked.approvals)
    for outcome in ("granted", "declined"):
        with pytest.raises(ApprovalServiceError):
            asked.approvals.decide(status.request.approval_id,
                                   HumanApprovalActor._verified(decider_ref="a" * 64),
                                   outcome=outcome, decision={})
    assert len(_open(asked.approvals)) == 1


def test_it_goes_when_the_person_is_in_whoever_let_them_in(asked):
    [status] = _open(asked.approvals)
    [row] = asked.store.list_pending_claims()
    approval = {"key": asked.founder.public_hex, "sig": asked.founder.sign_hex(
        approval_signing_input("member.claim", row["body"]))}
    # Another member's admission, arriving by sync: seen when it is opened.
    asked.store.append(make_event(asked.founder, {
        "type": "member.admission", "claim": row["wire"], "approvals": [approval],
    }, list(asked.store.heads()), HLC(NOW_MS + 7_000, 0)))
    assert central.operator_result(status) == {"state": "settled", "organization": "testorg"}
    assert _open(asked.approvals) == []


def test_it_goes_with_a_withdrawn_invitation_and_only_then(asked):
    central.settle("testorg")
    assert len(_open(asked.approvals)) == 1
    asked.store.append(make_event(asked.founder, {"type": "revoke", "target_event": asked.invite},
                                  list(asked.store.heads()), HLC(NOW_MS + 7_000, 0)))
    central.settle("testorg")
    [status] = asked.approvals.list_statuses()
    assert status.resolution.payload["outcome"] == "canceled"


def test_a_long_or_broken_name_is_one_short_line(ledger, approvals):  # noqa: F811
    store, record, founder = ledger
    _member_role(store, founder)
    _ask(store, record, _invite(store, founder), name="Sa\u202em\u0007\n\n" + "x" * 400)
    [status] = _open(approvals)
    name = status.request.payload["safe_review"]["name"]
    assert name.startswith("Sam x") and len(name) == 120


def test_a_request_stands_when_central_fails(ledger, monkeypatch, caplog):  # noqa: F811
    store, record, founder = ledger
    _member_role(store, founder)

    def broken():
        raise RuntimeError("no store")

    monkeypatch.setattr(central, "_runtime", broken)
    caplog.set_level(logging.WARNING)
    _ask(store, record, _invite(store, founder))
    assert len(store.list_pending_claims()) == 1
    assert "could not be announced" in caplog.text


def test_each_computer_opens_it_under_its_own_name(asked, monkeypatch):
    """One person's two computers hold one organization as "autonomy" and
    "autonomy-network": the item names neither."""
    import shutil

    [status] = _open(asked.approvals)
    genesis = asked.store.ledger.genesis_id
    shutil.copy(asked.path, asked.path.with_name("their-name.db"))
    monkeypatch.setattr(central, "_local_slug", asked.real_slug)
    stores = [SimpleNamespace(slug="followed-copy", type="followed"),
              SimpleNamespace(slug="another", type="shared"),
              SimpleNamespace(slug="their-name", type="shared")]
    monkeypatch.setattr("tools.graph.org_ops.list_orgs", lambda: stores)
    monkeypatch.setattr("tools.dashboard.member_message_client.genesis_of",
                        lambda slug: None if slug == "another" else genesis)
    assert central.operator_result(status) == {"state": "waiting", "organization": "their-name"}
    stores.pop()
    assert central.operator_result(status) == {"state": "not-here"}


def test_one_invitation_raises_three_items_at_most(asked):
    for n in range(5):
        persona = derive_persona(bytes([0x70 + n]) * 32, asked.store.ledger.genesis_id)
        claim = make_event(persona, {
            "type": "member.claim", "invite_ref": asked.invite, "persona_pub": persona.public_hex,
            "profile": {"display_name": f"Name {n}"}, "approvals": [], "token": BEARER,
        }, list(asked.store.heads()), HLC(NOW_MS + 6_100 + n, 0))
        assert claim_service.submit("testorg", claim.to_json())["status"] == "pending"
    assert len(_open(asked.approvals)) == central.MAX_WAITING == 3
    assert len(asked.store.list_pending_claims()) == 6      # all on the members page


def test_an_item_raised_by_another_process_reaches_the_open_page(tmp_path, monkeypatch):
    """Played on 23 December: the serving process raised it, and the page that
    was open on that computer heard of it only when it was loaded again."""
    import asyncio
    import os
    import subprocess
    import sys

    from tools.dashboard import attention_routes
    from tools.graph.db import GraphDB
    from tools.graph.schemas.central_attention import APPROVAL_REQUEST_SET_ID

    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    GraphDB.close_all_pooled()
    pushed = []
    monkeypatch.setattr(attention_routes, "_push_for_approval_row", lambda *row: pushed.append(row))
    monkeypatch.setattr(attention_routes, "OUTSIDE_WRITES_S", 0.05)
    write = ("import sys\nfrom tools.graph.db import GraphDB, _org_db_path\n"
             "GraphDB.create_org_db('personal', type_='personal', path=_org_db_path('personal')).close() if sys.argv[1] == 'make' else None\n"
             "import sqlite3; c = sqlite3.connect(_org_db_path('personal'))\n"
             "c.execute(\"INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state,created_at,updated_at)"
             " VALUES(?,?,1,?,'{}','raw','t','t')\", (sys.argv[3], sys.argv[2], sys.argv[3])); c.commit()")

    def other_process(verb, set_id, key):
        subprocess.run([sys.executable, "-c", write, verb, set_id, key], check=True, env=dict(os.environ))

    async def run():
        other_process("make", APPROVAL_REQUEST_SET_ID, "there-before")
        await attention_routes.start()
        try:
            page = attention_routes.approval_runtime().hub.subscribe()
            await asyncio.sleep(0.3)
            assert page.empty() and pushed == []            # what was there is no news
            await asyncio.to_thread(other_process, "add", "dashboard.something-else", "x")
            await asyncio.sleep(0.3)
            assert page.empty()
            await asyncio.to_thread(other_process, "add", APPROVAL_REQUEST_SET_ID, "asked-now")
            told = await asyncio.wait_for(page.get(), 5)
            assert "attention:refresh" in str(told) and pushed == [(APPROVAL_REQUEST_SET_ID, "asked-now")]
        finally:
            await attention_routes.stop()
            GraphDB.close_all_pooled()

    asyncio.run(run())
