"""C3 share-link publish/revoke: planning, review and local verification.

A publish or revoke is planned (validated and frozen) before anyone reviews
it, shown to the operator from trusted local stores, and verified against
the frozen request when the signed envelope arrives (link_operations.plan /
signing_view / verify, auto-fkhq0.10a). Execution rides the org tunnel
(D19/auto-qol1v) and is covered in test_link_publish_tunnel.py; here the
refusal seams short of the tunnel are what's under test, and the binding is
a real Settings row in a tmp per-org tree.

Invariant coverage: I6 (root-direct envelopes refused — a grant must trace
to a named subject), staged-request freezing (the operator always signs the
frozen destination, with drift flagged), review trust (titles and previews
come from local stores the requester cannot spoof), and the C2 seam (no
envelope → clean error, nothing published). Token shape (I2) and grant
caching are pinned on the tunnel path in test_link_publish_tunnel.py.
"""

from __future__ import annotations

import json
import time

import pytest
from tools.dashboard import link_approvals
from tools.dashboard import link_operations as ops
from tools.graph import settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_BINDING_SET_ID,
    NETWORK_BINDING_REVISION,
    NETWORK_LINK_GRANT_SET_ID,
)
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.ledger import HLC, LedgerStore, make_event, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger
from tools.network.registry.signing import sign_request

ORG = "netorg"  # dashboard-side org slug (Settings scope)
ORG_UUID = "11111111-1111-4111-8111-111111111111"
TARGET = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REGISTRY_URL = "http://registry.test"

SESSION_SCOPE = ("delegate:agent", "link:publish", "link:revoke",
                 "tunnel:serve", "viewer:identify")


@pytest.fixture
def root():
    return KeyPair.generate()


@pytest.fixture
def session_key():
    return KeyPair.generate()


@pytest.fixture
def founded_org(tmp_path, monkeypatch, root):
    """Found the real authority ledger used by the approval executor."""
    from tools.graph.db import GraphDB

    orgs_dir = tmp_path / "orgs"
    # Unpin GRAPH_DB BEFORE creating org DBs: while the hermetic pin is
    # set, create_org_db(root=...) writes into the pinned store, not
    # orgs_dir/<slug>.db, so the resolver later can't find the org.
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    GraphDB.create_org_db(ORG, root=orgs_dir).close()
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        return found_org_ledger(
            store,
            org_id=ORG_UUID,
            org_root=root,
            personal_root_seed=b"\x91" * 32,
            now=int(time.time() * 1000),
        )


def _persona_cert(
    root, session_key, persona_pub, scope=SESSION_SCOPE, *, kind="operator",
):
    """Session cert naming the acting persona in ``subject.id``.

    Publish rides the org-authenticated tunnel (D19): the persona is
    authenticated locally and no certificate subject ever crosses to the
    registry.
    """
    now = int(time.time())
    return issue_cert(
        root, session_key.public_hex, scope=scope, org=ORG_UUID,
        subject=Subject(kind, persona_pub),
        not_before=now - 3600, not_after=now + 30 * 86400,
    )


@pytest.fixture
def session_cert(root, session_key, founded_org):
    """Root-delegated session key attributed to the founder persona."""
    return _persona_cert(
        root, session_key, founded_org.founder_persona_pub,
    )


@pytest.fixture
def env(tmp_path, monkeypatch, root, founded_org):
    """Tmp per-org Settings + a bound-org binding row."""
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)

    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "registry.test",
        {
            "org_uuid": ORG_UUID,
            "root_pub": root.public_hex,
            "registry_url": REGISTRY_URL,
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": "2030-01-01T00:00:00Z",
        },
        org=ORG,
    )

    yield
    GraphDB.close_all_pooled()


@pytest.fixture
def present_target(tmp_path, monkeypatch):
    """A Present deck that really is in Design Studio, and its revision id.

    Since 485efded, planning resolves the target against the publish org
    and refuses, so a publish whose deck does not exist is never offered
    for signing. These tests are about what happens AFTER a publish is
    planned, so they need a target that resolves.
    """
    from agents import design_db
    monkeypatch.setattr(design_db, "DB_PATH", tmp_path / "designs.db")
    monkeypatch.setattr(design_db, "_initialized", False)  # re-init at tmp path
    return design_db.create_design(
        title="Publish approval deck",
        variants=[{"id": "a", "html": "<section>deck</section>"}])


def _plan_publish(target, meta=None):
    """Plan the publish exactly the way `graph link publish` requests it."""
    return ops.plan("publish", {"org": ORG, "target_uuid": target,
                                "target_type": "present", "meta": meta or {}})


def _plan_refusal(request, code="invalid_request"):
    """Plan a publish that must be refused; return the reason it names."""
    with pytest.raises(ops.LinkOperationError) as exc:
        ops.plan("publish", request)
    assert exc.value.code == code
    assert isinstance(exc.value.detail, str) and exc.value.detail
    return exc.value.detail


def _verify_refusal(planned, body):
    """Verify a signed body against a planned publish that must refuse it."""
    with pytest.raises(ops.LinkOperationError) as exc:
        ops.verify("publish", planned["request"], planned["staged"], body,
                   not_before=time.time() - 60)
    return exc.value


def _cached_grants():
    return {m.key: m.payload
            for m in settings_ops.read_set(NETWORK_LINK_GRANT_SET_ID, org=ORG)}


def _append_role(root, persona_pub, role, scopes):
    """Grant a scoped role through the production ledger vocabulary."""
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        head = store.heads()[0]
        last_hlc = store.get(head).hlc
        defined = store.append(make_event(
            root,
            {
                "type": "role.define",
                "name": role,
                "scope_set": list(scopes),
                "claim_requires": "self",
                "version": 1,
            },
            [head],
            HLC(last_hlc.ts, last_hlc.count + 1),
        ))
        store.append(make_event(
            root,
            {"type": "role.grant", "persona": persona_pub, "role": role},
            [defined],
            HLC(last_hlc.ts, last_hlc.count + 2),
        ))


def _revoke_role(root, persona_pub, role):
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        head = store.heads()[0]
        last_hlc = store.get(head).hlc
        store.append(make_event(
            root,
            {"type": "role.revoke", "persona": persona_pub, "role": role},
            [head],
            HLC(last_hlc.ts, last_hlc.count + 1),
        ))


def test_cached_grant_uses_owning_scope_reader(monkeypatch):
    """A peer grant cannot spoof the revoke dialog's local cache lookup."""
    class _Members:
        members = []

    def fail_composed(*_args, **_kwargs):
        raise AssertionError("authority cache must not compose peer Settings")

    monkeypatch.setattr(settings_ops, "read_set", fail_composed)
    monkeypatch.setattr(settings_ops, "read_owned_set",
                        lambda *_args, **_kwargs: _Members())
    assert link_approvals._cached_grant("deadbeef", ORG) is None


def test_load_binding_ignores_other_orgs_binding(tmp_path, monkeypatch, root):
    """An unbound org must not inherit a binding from another org.

    Two layers now enforce this. Structurally, the binding set's publication
    band is raw-only, so the old contaminant — a canonical (peer-visible)
    binding row — cannot even be written. And behaviorally, with a raw
    binding present in ORG, an unregistered org still resolves no binding.
    """
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    orgs_dir = tmp_path / "orgs"
    # Unpin GRAPH_DB before creating the org DBs — otherwise create_org_db
    # writes into the hermetic pin, not orgs_dir/<slug>.db, and the org
    # read below can't find it.
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.create_org_db(ORG, root=orgs_dir).close()
    GraphDB.create_org_db("unregorg", root=orgs_dir).close()
    payload = {
        "org_uuid": ORG_UUID,
        "root_pub": root.public_hex,
        "registry_url": REGISTRY_URL,
        "recovery_policy": {"mode": "none"},
        "binding_expires_at": "2030-01-01T00:00:00Z",
    }
    # The structural guard: a peer-visible binding row is unwritable.
    with pytest.raises(ValueError, match="publication band"):
        settings_ops.add_setting(
            NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "registry.test",
            payload, org=ORG, state="canonical",
        )
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "registry.test",
        payload, org=ORG,
    )

    # unregorg sees nothing of ORG's raw row, composed or otherwise.
    composed = settings_ops.read_set(
        NETWORK_BINDING_SET_ID, org="unregorg",
    ).members
    assert composed == []

    binding, error = link_approvals._load_binding("unregorg")
    assert binding is None
    assert "not registered on auto.network" in error
    GraphDB.close_all_pooled()


def test_review_renders_target_and_ttl(env, tmp_path, monkeypatch):
    """What the operator reviews: real title from Design Studio + the TTL."""
    from agents import design_db
    monkeypatch.setattr(design_db, "DB_PATH", tmp_path / "designs.db")
    monkeypatch.setattr(design_db, "_initialized", False)  # re-init at tmp path
    rev_id = design_db.create_design(
        title="Widget Metrics briefing binder",
        variants=[{"id": "a", "html": "<section>hi</section>"}])

    planned = _plan_publish(rev_id, meta={"ttl": 7 * 86400})
    review = planned["review"]
    assert review["target_title"] == "Widget Metrics briefing binder"
    assert review["type_label"] == "Present deck"
    assert review["ttl"] == 7 * 86400
    view = ops.signing_view(planned["request"], planned["staged"])
    assert view["registry_request"]["payload"]["target_uuid"] == rev_id


def test_note_preview_comes_from_trusted_graph_target(env):
    from tools.graph import ops as graph_ops

    note = graph_ops.create_note(
        "Trusted note body\n\n- first\n- second",
        title="Release checklist",
        org=ORG,
    )
    planned = ops.plan("publish", {
        "org": ORG,
        "target_uuid": note["id"],
        "target_type": "note",
        "preview": "requester-controlled fake copy",
    })
    assert planned["review"]["target_title"] == "Release checklist"
    view = ops.signing_view(planned["request"], planned["staged"])
    assert view["target_preview"] == {
        "title": "Release checklist",
        "content": "Trusted note body\n\n- first\n- second",
    }
    assert "requester-controlled" not in str(view["target_preview"])
    assert "requester-controlled" not in str(planned["review"])


def test_mission_title_comes_from_trusted_mission_store(env, tmp_path, monkeypatch):
    from tools.dashboard.dao import mission_control_db as mdb
    monkeypatch.setattr(mdb, "DB_PATH", tmp_path / "mission_control.db")
    mission = mdb.create_mission("Widget Metrics")

    planned = ops.plan("publish", {
        "org": ORG,
        "target_uuid": mission["mission_id"],
        "target_type": "mission",
        "preview": "requester-controlled fake title",
    })
    assert planned["review"]["target_title"] == "Widget Metrics"
    assert "requester-controlled" not in str(planned["review"].get("target_title"))


def test_unknown_mission_target_errors_cleanly(env, tmp_path, monkeypatch):
    from tools.dashboard.dao import mission_control_db as mdb
    monkeypatch.setattr(mdb, "DB_PATH", tmp_path / "mission_control.db")
    mdb.init_db(tmp_path / "mission_control.db")

    # The refusal happens at planning (485efded): a publish whose target
    # does not resolve is never offered for signing, so the operator is
    # never asked to approve something that cannot work. Clean means a
    # refusal naming the target, not a traceback.
    detail = _plan_refusal({
        "org": ORG,
        "target_uuid": "nope-not-a-real-mission",
        "target_type": "mission",
    })
    assert "mission nope-not-a-real-mission not found" in detail
    assert "Traceback" not in detail


def test_no_envelope_has_an_actionable_error(env, present_target):
    """Carrying out without a browser signature fails with operator wording."""
    planned = _plan_publish(present_target)
    refusal = _verify_refusal(planned, {"envelope": None})
    assert refusal.code == "authority_refused"
    assert "unlock the organization" in refusal.detail
    # A body that carries no envelope at all is not a signed operation.
    assert _verify_refusal(planned, {}).code == "invalid_request"
    assert _cached_grants() == {}


def test_root_direct_envelope_refused_i6(env, root, present_target):
    """A certless (root-direct) envelope names no subject — refused."""
    planned = _plan_publish(present_target)
    rr = ops.signing_view(planned["request"], planned["staged"])["registry_request"]
    envelope = sign_request(root, rr["method"], rr["path"], rr["payload"],
                            ts=int(time.time()))
    refusal = _verify_refusal(planned, {"envelope": envelope})
    assert refusal.code == "authority_refused"
    assert "I6" in refusal.detail
    assert _cached_grants() == {}


def test_signing_view_shows_frozen_destination_and_drift(env, session_key, present_target,
                                                         session_cert):
    """A re-open after a binding swap still shows the FROZEN destination —
    the operator can never see (and sign) a moved target — plus a drift
    flag the dialog turns into a warning."""
    planned = _plan_publish(present_target)
    first = ops.signing_view(planned["request"], planned["staged"])
    assert first["registry_request"]["registry_url"] == REGISTRY_URL
    assert first["org_uuid"] == ORG_UUID
    assert first["binding_drift"] is False
    settings_ops.upsert_by_key(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "registry.test",
        {
            "org_uuid": ORG_UUID,
            "root_pub": KeyPair.generate().public_hex,
            "registry_url": "http://evil-registry.test",
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": "2030-01-01T00:00:00Z",
        },
        org=ORG,
    )
    second = ops.signing_view(planned["request"], planned["staged"])
    assert second["registry_request"]["registry_url"] == REGISTRY_URL  # frozen
    assert second["binding_drift"] is True


# ── register-on-first-publish: planning names the org page, not C1 ──

def _seed_org_key(org, root):
    """Store a keyed org WITHOUT a registry binding (the D3a autonomy state).

    There is one stored shape for an org root — sealed to the owner — so this
    is the sealed seeder. It stays as a separate name because the CASE it sets
    up (keyed but unregistered) is what the tests below are about.
    """
    return _seed_org_key_sealed(org, root)


def _seed_org_key_sealed(org, root):
    """Store a keyed org via the B4 Option-B SEALED scheme (sealed_root_key,
    no armored_private_key) — the state anchore was in when first-publish
    registration was wrongly disabled — again WITHOUT a registry binding."""
    import os

    from tools.graph import org_ops
    org_ops._seal_org_root_setting(org, root, os.urandom(32))


def _isolated_orgs_with_peer_binding(tmp_path, monkeypatch, root, *test_orgs):
    """Own-DB-per-org isolation + ORG's own (raw) binding present.

    ORG's binding is the would-be contaminant: owning-scope reads (P2) must
    not let *test_orgs* inherit it. (The binding set's publication band is
    raw-only, so raw is the strongest representable state — see
    ``test_load_binding_ignores_other_orgs_binding``.)
    """
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    orgs_dir = tmp_path / "orgs"
    # Unpin GRAPH_DB before creating the org DBs (see the other sites): a
    # live pin sends create_org_db into the pinned store instead of
    # orgs_dir/<slug>.db.
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.create_org_db(ORG, root=orgs_dir).close()
    for o in test_orgs:
        GraphDB.create_org_db(o, root=orgs_dir).close()
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "registry.test",
        {
            "org_uuid": ORG_UUID,
            "root_pub": root.public_hex,
            "registry_url": REGISTRY_URL,
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": "2030-01-01T00:00:00Z",
        },
        org=ORG,
    )


def _resolvable_target(monkeypatch):
    """The present deck resolves, so planning reaches the binding check."""
    import agents.design_db as _design_db
    monkeypatch.setattr(
        _design_db, "get_design",
        lambda uuid: {"title": "test present deck"} if uuid == TARGET else None,
    )


def test_keyed_unregistered_org_plan_names_registration_not_c1(tmp_path, monkeypatch, root):
    """A keyed-but-unbound org: planning refuses with the actionable next
    step (where it is registered), never freezes a
    request, and never leaks the C1 codename — even though a PEER has
    published a binding (owning-scope read, P2)."""
    _isolated_orgs_with_peer_binding(tmp_path, monkeypatch, root, "unregorg")
    _seed_org_key("unregorg", root)   # unregorg owns a key, no binding of its own
    _resolvable_target(monkeypatch)
    detail = _plan_refusal({"org": "unregorg", "target_uuid": TARGET,
                            "target_type": "present", "meta": {"ttl": 3600}}, ops.NOT_REGISTERED)
    assert "not registered with auto.network yet" in detail
    assert "Publish on auto.network" in detail and "/orgs/" not in detail
    assert "C1" not in detail and "ceremony" not in detail
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()


def test_sealed_keyed_unregistered_org_is_registerable(tmp_path, monkeypatch, root):
    """Regression: an org keyed with the B4 Option-B SEALED scheme
    (sealed_root_key, no armored_private_key) — anchore's real state — must be
    recognised as keyed and pointed at registration, exactly like an armored
    org. Before the fix, _org_has_key checked only armored_private_key, so
    the publish dead-ended with a bare 'not registered'."""
    _isolated_orgs_with_peer_binding(tmp_path, monkeypatch, root, "sealedorg")
    _seed_org_key_sealed("sealedorg", root)
    # First publish must not demand the serving certificate that registering
    # this key provisions; demanding it here deadlocks startup.
    from tools.dashboard import link_serving_supervisor
    monkeypatch.setattr(link_serving_supervisor, "serve_cert_state",
                        lambda org: {"status": "missing"})
    link_approvals._require_startable_serving("sealedorg")
    _resolvable_target(monkeypatch)
    detail = _plan_refusal({"org": "sealedorg", "target_uuid": TARGET,
                            "target_type": "present", "meta": {"ttl": 3600}}, ops.NOT_REGISTERED)
    assert "not registered with auto.network yet" in detail
    assert "Publish on auto.network" in detail and "/orgs/" not in detail
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()


def test_unkeyed_org_plan_errors_cleanly_without_codename(tmp_path, monkeypatch, root):
    """An org with no key at all is a real error — but codename-free, and NOT
    pointed at registration (that's the new-key setup path, out of scope
    here). A peer's binding must not spoof it into looking bound (P2)."""
    _isolated_orgs_with_peer_binding(tmp_path, monkeypatch, root, "nokeyorg")
    _resolvable_target(monkeypatch)
    detail = _plan_refusal({"org": "nokeyorg", "target_uuid": TARGET,
                            "target_type": "present", "meta": {"ttl": 3600}}, ops.NOT_REGISTERED)
    assert "not registered on auto.network" in detail   # the binding error
    assert "Publish on auto.network" not in detail
    assert "C1" not in detail and "ceremony" not in detail
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()


def test_mission_recipient_is_its_own_field_not_the_title(env, tmp_path, monkeypatch):
    """A mission link is bound to ONE guest, and that binding decides whose
    name lands on every question and whose access dies when the link is
    revoked -- so the operator must see WHO before approving. The person is
    a FIRST-CLASS FIELD, never folded into the target's name: the target row
    says what is shared, the recipient row says who it is for, and the view
    renders the recipient as an identity (avatar + name), not as prose.""" 
    from tools.dashboard.dao import mission_control_db as mdb
    monkeypatch.setattr(mdb, "DB_PATH", tmp_path / "mission_control.db")
    mission = mdb.create_mission("Widget Metrics")
    guest = mdb.create_visitor_token("Priya (data partner)")

    review = ops.plan("publish", {
        "org": ORG,
        "target_uuid": mission["mission_id"],
        "target_type": "mission",
        "meta": {"participant_id": guest["participant_id"]},
    })["review"]
    # The target names the mission ALONE...
    assert review["target_title"] == "Widget Metrics"
    # ...and the person is structured, resolvable, and separate.
    assert review["recipient"] == {
        "participant_id": guest["participant_id"],
        "display_name": "Priya (data partner)",
        "avatar_url": None,  # no photo -> the initial-and-color avatar
    }


def test_mission_link_bound_to_an_unknown_guest_errors(env, tmp_path, monkeypatch):
    from tools.dashboard.dao import mission_control_db as mdb
    monkeypatch.setattr(mdb, "DB_PATH", tmp_path / "mission_control.db")
    mission = mdb.create_mission("Widget Metrics")

    # A link bound to nobody real is refused at planning, before the
    # operator is asked to sign it.
    detail = _plan_refusal({
        "org": ORG,
        "target_uuid": mission["mission_id"],
        "target_type": "mission",
        "meta": {"participant_id": "guest:not-a-real-participant"},
    })
    assert "not a known participant" in detail


def test_tunnel_meta_carries_participant_id():
    """REGRESSION: the executor's meta allowlist named only ttl and label,
    so a mission publish lost its participant binding on the way to the
    grant and then failed NetworkLinkGrantV3 validation AFTER the operator
    had already approved. Found on a real publish, not by a unit test --
    the CLI-side tests mocked the approval round trip entirely."""
    from tools.dashboard import link_approvals

    meta, error = link_approvals._tunnel_link_meta(
        {"meta": {"participant_id": "guest:abc", "label": "Briefing", "ttl": 3600}},
        {},
    )
    assert error is None
    assert meta == {"participant_id": "guest:abc", "label": "Briefing", "ttl": 3600}


def test_tunnel_meta_carries_the_signed_ice_policy():
    meta, error = link_approvals._tunnel_link_meta(
        {"meta": {"ice_policy": "relay_only", "label": "Private route"}},
        {},
    )

    assert error is None
    assert meta == {"ice_policy": "relay_only", "label": "Private route"}

    # Policy is enforced by the serving dashboard from this signed local
    # grant. The Registry neither authorizes nor routes with it, so the
    # control frame must not disclose it or require a Registry wire change.
    wire = {
        k: v for k, v in meta.items()
        if k not in link_approvals._LOCAL_ONLY_META
    }
    assert wire == {"label": "Private route"}


def test_tunnel_meta_still_drops_unknown_keys():
    """The allowlist is the point: an unknown key must never reach a grant."""
    from tools.dashboard import link_approvals

    meta, error = link_approvals._tunnel_link_meta(
        {"meta": {"participant_id": "guest:abc", "require_auth": True, "junk": 1}},
        {},
    )
    assert error is None
    assert meta == {"participant_id": "guest:abc"}


def test_participant_id_is_kept_off_the_wire_to_the_registry():
    """REGRESSION + design invariant: the relay is untrusted and authorizes
    nothing with participant_id (check_grant reads the LOCAL cache, never
    the registry), so it must not learn who a link is for. The local grant
    keeps it; the control frame does not carry it."""
    from tools.dashboard import link_approvals

    meta, error = link_approvals._tunnel_link_meta(
        {"meta": {"participant_id": "guest:abc", "label": "Briefing", "ttl": 3600}}, {},
    )
    assert error is None
    # The local grant keeps the binding...
    assert meta["participant_id"] == "guest:abc"
    # ...and the wire copy drops it, keeping everything the relay does need.
    wire = {k: v for k, v in meta.items() if k not in link_approvals._LOCAL_ONLY_META}
    assert wire == {"label": "Briefing", "ttl": 3600}


def test_recipient_avatar_is_a_url_into_the_attachment_store(env, tmp_path, monkeypatch):
    """The photo's BYTES never ride this payload. They live once in the
    graph's content-addressed attachment store (hash-deduped, alt-texted,
    same-origin cacheable, and already fetchable over the relay's own
    attachment protocol); the recipient carries a reference."""
    from tools.dashboard.dao import mission_control_db as mdb
    monkeypatch.setattr(mdb, "DB_PATH", tmp_path / "mission_control.db")
    mission = mdb.create_mission("Widget Metrics")
    guest = mdb.create_visitor_token("Leon Zachery", avatar_attachment_id="att-123")

    planned = ops.plan("publish", {
        "org": ORG,
        "target_uuid": mission["mission_id"],
        "target_type": "mission",
        "meta": {"participant_id": guest["participant_id"]},
    })
    assert planned["review"]["recipient"]["avatar_url"] == "/api/attachment/att-123"
    # And nothing image-shaped is inlined anywhere in what is reviewed or signed.
    assert "data:image" not in json.dumps(planned["review"])
    assert "data:image" not in json.dumps(
        ops.signing_view(planned["request"], planned["staged"]), default=str)


# ── org:follow publish path (bead auto-akcr7, §10.1) ──────────


def test_prepare_create_org_follow_resolves_binding_and_meta(monkeypatch):
    """The operator names only the org; prepare_create resolves the org UUID
    from the binding, sets it as the target, and writes org + org_uuid into
    meta so the served follow admission can name the scope."""
    monkeypatch.setattr(
        link_approvals, "_load_binding", lambda org: ({"org_uuid": ORG_UUID}, None)
    )
    monkeypatch.setattr(link_approvals, "_require_startable_serving", lambda org: None)
    staged, _ = link_approvals.prepare_create(
        "sess", {"org": ORG, "target_type": "org:follow", "meta": {}}
    )
    assert staged["target_uuid"] == ORG_UUID
    assert staged["meta"]["org"] == ORG
    assert staged["meta"]["org_uuid"] == ORG_UUID


def test_prepare_create_org_follow_forbids_ttl(monkeypatch):
    monkeypatch.setattr(
        link_approvals, "_load_binding", lambda org: ({"org_uuid": ORG_UUID}, None)
    )
    monkeypatch.setattr(link_approvals, "_require_startable_serving", lambda org: None)
    with pytest.raises(ValueError, match="never expires"):
        link_approvals.prepare_create(
            "sess",
            {"org": ORG, "target_type": "org:follow", "meta": {"ttl": 3600}},
        )


def test_prepare_create_org_follow_needs_a_binding(monkeypatch):
    monkeypatch.setattr(
        link_approvals, "_load_binding", lambda org: (None, "not registered")
    )
    with pytest.raises(ValueError, match="no registry binding"):
        link_approvals.prepare_create(
            "sess", {"org": ORG, "target_type": "org:follow", "meta": {}}
        )


def test_tunnel_link_meta_org_follow_carries_identity_and_rejects_ttl():
    req = {
        "target_type": "org:follow",
        "meta": {"org": ORG, "org_uuid": ORG_UUID, "label": "Follow us"},
    }
    meta, err = link_approvals._tunnel_link_meta(req, {})
    assert err is None
    assert meta == {"org": ORG, "org_uuid": ORG_UUID, "label": "Follow us"}

    _, err = link_approvals._tunnel_link_meta(
        {"target_type": "org:follow", "meta": {"org": ORG, "org_uuid": ORG_UUID}},
        {"ttl": 3600},
    )
    assert err and "never expires" in err


def test_resolve_target_org_follow_titles_by_org():
    res = link_approvals._resolve_target("org:follow", ORG_UUID, ORG, {})
    assert res["error"] is None
    assert ORG in res["title"]


@pytest.mark.parametrize("behind, code", [
    (1, "authority_refused"),                            # past the ts gate
    (ops.GRANT_CLOCK_SKEW_S + 1, "stale_envelope"),
])
def test_verify_tolerates_a_signing_clock_slightly_behind_the_grant(
        monkeypatch, behind, code):
    """The browser stamps ts and this machine stamps the Grant; an unlocked
    approval signs ~250 ms after the Grant, so a phone clock a moment behind
    must not read as an envelope signed before the Grant."""
    granted_at = 1_791_000_000.2
    envelope = {"ts": int(granted_at) - behind}
    monkeypatch.setattr(link_approvals, "_envelope_and_subject",
                        lambda decision: (envelope, {"id": "p"}, None))
    monkeypatch.setattr(link_approvals, "_load_binding", lambda org: (None, "no binding"))
    with pytest.raises(ops.LinkOperationError) as exc:
        ops.verify("publish", {"org": ORG, "target_type": "present"}, {},
                   {"envelope": envelope}, not_before=granted_at)
    assert exc.value.code == code
