"""The profile tray's sync flag + certificate quiet-note, from the server side
(bead auto-sdrsa). Drives the real GET /api/identity/unlock-state through a
TestClient, with the serving-scope probes stubbed — so the flag logic (armed,
current, never-set-up) is exercised, not mocked away."""

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import identity_routes


@pytest.fixture(autouse=True)
def registered(monkeypatch):
    """These describe a person registered with auto.network, whose personal
    tunnel not serving is a fault (auto-m2op1); a person who did not opt in
    is the tunnel test below."""
    from tools.dashboard import registration_choice

    state = {"registry": True}
    monkeypatch.setattr(registration_choice, "registry_enabled", lambda: state["registry"])
    return state


@pytest.fixture
def client():
    with TestClient(Starlette(routes=identity_routes.ROUTES),
                    base_url="https://localhost:8080") as c:
        yield c


@pytest.mark.parametrize("warm,exists,days,value,needs", [
    (True, False, 90, "Missing", True),
    (True, True, 0, "Expired", True),
    (True, True, 29, "Renew", True),
    (True, True, 30, "Running", False),
    (True, True, 90, "Running", False),
    (False, True, 90, "Locked", True),
])
def test_delegate_flag_uses_organization_key_metadata(client, monkeypatch, warm, exists, days, value, needs):
    from tools.dashboard import org_storage_delegate as delegates, signon_preparation, unlock_routes

    now = 1_800_000_000
    monkeypatch.setattr(identity_routes, "_now", lambda: now)
    monkeypatch.setattr(unlock_routes, "session_from_request", lambda _: {"exp": now + 7200})
    monkeypatch.setattr(unlock_routes, "_VAULT_CACHE", {"audited_delegate": "warm"} if warm else {})
    monkeypatch.setattr(signon_preparation, "organization_plans", lambda: [
        ({"slug": "healthy"}, "persona"), ({"slug": "anchore"}, "persona"),
    ])
    monkeypatch.setattr(delegates, "prepare", lambda org: {"delegate_metadata": {
        "key_exists": True if org == "healthy" else exists,
        "expires_at": now * 1000 + (90 if org == "healthy" else days) * 86400000,
    }})
    monkeypatch.setattr(delegates, "signing_key", lambda _: pytest.fail("status must not open private keys"))
    _stub_serving(monkeypatch, scopes=[], cert_status={}, replies={})
    flag = client.get("/api/identity/unlock-state").json()["agent"]
    assert flag["value"] == value
    assert flag["needs"] is needs
    assert len(flag["organizations"]) == 2
    assert "healthy: 90 days remaining" in flag["detail"]
    if value in ("Missing", "Expired", "Renew"):
        assert "anchore" in flag["detail"]


def test_delegate_flag_does_not_disclose_organizations_before_signin(client, monkeypatch):
    from tools.dashboard import signon_preparation, unlock_routes

    monkeypatch.setattr(unlock_routes, "session_from_request", lambda _: None)
    monkeypatch.setattr(signon_preparation, "organization_plans",
                        lambda: pytest.fail("pre-auth status must not enumerate organizations"))
    _stub_serving(monkeypatch, scopes=[], cert_status={}, replies={})
    flag = client.get("/api/identity/unlock-state").json()["agent"]
    assert flag["value"] == "Sign in"
    assert "organizations" not in flag


def test_delegate_flag_is_not_green_when_metadata_cannot_be_read(client, monkeypatch):
    from tools.dashboard import signon_preparation, unlock_routes

    monkeypatch.setattr(unlock_routes, "session_from_request", lambda _: {"exp": 9_999_999_999})
    monkeypatch.setattr(unlock_routes, "_VAULT_CACHE", {"audited_delegate": "warm"})
    def unavailable():
        raise ValueError("unreadable org data")
    monkeypatch.setattr(signon_preparation, "organization_plans", unavailable)
    _stub_serving(monkeypatch, scopes=[], cert_status={}, replies={})
    flag = client.get("/api/identity/unlock-state").json()["agent"]
    assert flag["needs"] is True
    assert flag["value"] == "Unknown"


def _stub_serving(monkeypatch, *, scopes, cert_status, replies, disk="c0ffee",
                  may_serve=True, tunnel_serving=True):
    """Stub the serving-scope reads get_unlock_state makes.

    scopes: list of org scopes ("personal" is the personal store, 8bd2fa2a); cert_status: {scope: status};
    replies: {scope: connector-status dict} — a scope absent from replies has no
    reachable connector. may_serve: whether this machine is permitted to serve
    at all. Since auto-clune.7 every authorized machine is, so False means the
    machine is mid-join, holds no personal root, or is absent from the active
    roster — the only cases where holding no serving credential is expected."""
    import types
    from tools.dashboard import link_serving_supervisor as sup
    from tools.dashboard import service_certificate_manager
    from tools.network import build_version
    from tools.network import fleet_tunnel_server

    # The serving predicate, not the singular-ownership election: reading
    # state().allowed as "may this machine serve" is the defect that made a
    # dead connector render as expected.
    monkeypatch.setattr(
        fleet_tunnel_server, "tunnel_serving_permitted",
        lambda: (bool(may_serve), "stubbed"),
    )
    monkeypatch.setattr(sup, "_discover_startup_orgs", lambda: list(scopes))
    monkeypatch.setattr(
        sup, "serve_cert_state",
        lambda org, **k: {"status": cert_status.get(org, "missing")},
    )

    def control(org, op, args, **k):
        if org in replies:
            return replies[org]
        raise sup.TunnelUnavailable("no connector")

    monkeypatch.setattr(sup, "control", control)
    monkeypatch.setattr(build_version, "disk_head", lambda: disk)
    monkeypatch.setattr(service_certificate_manager, "certificate_states", lambda: [])
    # Keep the tunnel probe from touching a real supervisor singleton. The
    # serving() value is a test parameter: hardcoding True here is what let the
    # missing-serving()-method bug (permanent false-green) slip past every test.
    # serving(scope) is per-scope: since auto-clune.7 a machine runs a
    # connector per org it is provisioned for, and each can fail alone. A bool
    # keeps the old all-or-nothing cases; a dict expresses "personal up, org
    # down", which is the state that used to render green.
    def _serving(self, scope=None):
        if isinstance(tunnel_serving, dict):
            return tunnel_serving.get(scope, True)
        return tunnel_serving

    monkeypatch.setattr(
        sup, "get_supervisor",
        lambda: type("S", (), {"serving": _serving})())


def test_tunnel_degrades_when_only_an_org_connector_is_down(client, monkeypatch):
    """The state that rendered fully green on sjc-2 for 30+ minutes.

    Personal serves (its credential survives a restart via the ramfs warm
    cache and the "a personal fleet with members always serves" rule), while
    every collaborative org connector exits at launch and is relaunched each
    watchdog interval. The tile asked serving() with no argument, which
    means personal, so it reported Up while two thirds of serving was down.
    """
    _stub_serving(
        monkeypatch,
        scopes=["personal", "autonomy", "dynbench"],
        cert_status={"personal": "ok", "autonomy": "ok", "dynbench": "ok"},
        replies={"personal": {"fleet_runtime_configured": True,
                        "process_commit": "c0ffee"}},
        may_serve=True,
        tunnel_serving={"personal": True, "autonomy": False, "dynbench": False},
    )
    tunnel = client.get("/api/identity/unlock-state").json()["tunnel"]
    assert tunnel["needs"] is True, "an org connector is down and nothing lit"
    assert tunnel["value"] == "Degraded"
    assert sorted(tunnel["scopes"]) == ["autonomy", "dynbench"]
    assert "autonomy" in tunnel["detail"] and "dynbench" in tunnel["detail"]
    # This probe knows the connector did not answer as serving. It does not
    # know why, and it must not guess: the first version blamed a cold vault
    # and told the operator to unlock, which on sjc-2 2026-09-10 was false and
    # wasted their time (the vault was warm; the org runtime cache is simply
    # never armed). Asserting on the operator-visible string, not on source.
    lowered = tunnel["detail"].lower()
    assert "vault" not in lowered, "the tile is guessing at a cause again"
    assert "unlock" not in lowered, "the tile is prescribing a remedy again"


def test_tunnel_ignores_a_scope_never_provisioned_to_serve(client, monkeypatch):
    """A scope with no cert row is a quiet fact, not a fault (auto-sdrsa).
    It must not light the tile just because it has no connector."""
    _stub_serving(
        monkeypatch,
        scopes=["personal", "blindhash"],
        cert_status={"personal": "ok"},          # blindhash: no cert row at all
        replies={"personal": {"fleet_runtime_configured": True,
                        "process_commit": "c0ffee"}},
        may_serve=True,
        tunnel_serving={"personal": True, "blindhash": False},
    )
    tunnel = client.get("/api/identity/unlock-state").json()["tunnel"]
    assert tunnel["needs"] is False
    assert tunnel["value"] == "Up"
    assert tunnel["scopes"] == []


def test_sync_dim_when_every_connector_armed_and_current(client, monkeypatch):
    _stub_serving(
        monkeypatch,
        scopes=["anchore", "autonomy"],
        cert_status={"anchore": "ok", "autonomy": "ok"},
        replies={
            "anchore": {"fleet_runtime_configured": True, "process_commit": "c0ffee"},
            "autonomy": {"fleet_runtime_configured": True, "process_commit": "c0ffee"},
        },
    )
    sync = client.get("/api/identity/unlock-state").json()["sync"]
    assert sync["needs"] is False
    assert sync["value"] == "Serving"
    assert sync["scopes"] == []


def test_sync_lights_when_the_personal_connector_is_unarmed(client, monkeypatch):
    # Only the PERSONAL tunnel serves Fleet sync. When ITS connector is unarmed
    # (fleet_runtime_configured=False) sync pulls refuse, so the tray lights.
    # Org connectors alongside it (armed or not) never contribute.
    _stub_serving(
        monkeypatch,
        scopes=["personal", "anchore"],
        cert_status={"personal": "ok", "anchore": "ok"},
        replies={
            "personal": {"fleet_runtime_configured": False, "process_commit": "c0ffee",
                   "locked_refusals": 764, "locked_refusal_since": 1_700_000_000},
            "anchore": {"fleet_runtime_configured": True, "process_commit": "c0ffee"},
        },
    )
    sync = client.get("/api/identity/unlock-state").json()["sync"]
    assert sync["needs"] is True
    assert sync["value"] == "Locked"
    assert sync["unarmed"] == ["personal"]
    assert sync["count"] == 764
    assert "can't sync" in sync["detail"]
    assert "764 requests" in sync["detail"]


def test_org_connectors_never_light_sync(client, monkeypatch):
    # The operator-reported false alarm: anchore/autonomy/dynbench databases do
    # not sync over the personal engine, so their connectors report
    # fleet_runtime_configured=False BY DESIGN — they never serve Fleet sync and
    # were never provisioned to. The tray must not read that as a fault ("hold
    # no serving credential"). With the personal tunnel absent from the serving
    # set, sync stays quiet no matter what the org connectors report.
    _stub_serving(
        monkeypatch,
        scopes=["anchore", "autonomy", "dynbench"],
        cert_status={"anchore": "ok", "autonomy": "ok", "dynbench": "ok"},
        replies={
            "anchore": {"fleet_runtime_configured": False, "process_commit": "c0ffee"},
            "autonomy": {"fleet_runtime_configured": False, "process_commit": "c0ffee"},
            "dynbench": {"fleet_runtime_configured": False, "process_commit": "c0ffee"},
        },
    )
    sync = client.get("/api/identity/unlock-state").json()["sync"]
    assert sync["needs"] is False
    assert sync["unarmed"] == []
    assert sync["scopes"] == []
    assert "hold no serving credential" not in sync["detail"]
    assert "unlock with your root" not in sync["detail"].lower()


def test_stale_connector_code_does_NOT_light_the_user_sync_flag(client, monkeypatch):
    # Operator-directed 2026-09-05: "connector git commit != disk" is a
    # developer deploy-hygiene probe (fleet_doctor's STALE-CODE), not a user
    # sync fault — it fires on ANY code change, including a frontend edit that
    # cannot affect sync. An ARMED connector running an older commit is serving
    # fine; the user Sync flag must NOT light on it (real schema/version
    # incompatibility is the compatibility digest's job, not a commit compare).
    _stub_serving(
        monkeypatch,
        scopes=["personal"],
        cert_status={"personal": "ok"},
        replies={
            # armed (has its credential), but running an older commit than disk
            "personal": {"fleet_runtime_configured": True, "process_commit": "0ld"},
        },
        disk="c0ffee",
    )
    sync = client.get("/api/identity/unlock-state").json()["sync"]
    assert sync["needs"] is False
    assert sync["value"] != "Stale"
    assert sync["stale"] == []
    assert "older code" not in sync["detail"]


def test_unreachable_personal_connector_counts_as_unarmed(client, monkeypatch):
    _stub_serving(
        monkeypatch,
        scopes=["personal"],
        cert_status={"personal": "ok"},
        replies={},   # cert provisioned, but no connector answers
    )
    sync = client.get("/api/identity/unlock-state").json()["sync"]
    assert sync["needs"] is True
    assert "personal" in sync["unarmed"]


def test_never_set_up_scope_is_a_quiet_note_not_a_lit_flag(client, monkeypatch):
    _stub_serving(
        monkeypatch,
        scopes=["anchore", "blindhash"],
        cert_status={"anchore": "ok", "blindhash": "missing"},
        replies={
            "anchore": {"fleet_runtime_configured": True, "process_commit": "c0ffee"},
        },
    )
    flags = client.get("/api/identity/unlock-state").json()
    # blindhash never lights either the sync or the certificate flag
    assert flags["sync"]["needs"] is False
    assert flags["certificates"]["needs"] is False
    assert "blindhash" not in flags["sync"]["scopes"]
    # ...but it is surfaced as a quiet note on the certificate balloon
    assert "blindhash" in flags["certificates"].get("note", "")


def test_a_machine_not_permitted_to_serve_does_not_light_sync(client, monkeypatch):
    # A machine that may not serve — mid-join, no personal root, or absent from
    # the active roster — holds no serving credential by design. Its unarmed
    # connector must NOT be reported as a fault, and no root-unlock remedy is
    # offered, because unlocking cannot make it eligible.
    _stub_serving(
        monkeypatch,
        scopes=["personal"],
        cert_status={"personal": "ok"},
        replies={"personal": {"fleet_runtime_configured": False, "process_commit": "c0ffee"}},
        may_serve=False,
    )
    sync = client.get("/api/identity/unlock-state").json()["sync"]
    assert sync["needs"] is False
    assert sync["unarmed"] == []
    assert sync["scopes"] == []
    assert "serving credential" not in sync["detail"] or "expected" in sync["detail"]
    assert "unlock with your root" not in sync["detail"].lower()
    assert "expected" in sync["detail"]


def test_scopeless_and_personal_scope_reported_once(client, monkeypatch):
    # The scopeless (org=None) and "personal" scopes resolve to the SAME database,
    # so an unarmed credential must not read "personal and personal ...".
    _stub_serving(
        monkeypatch,
        scopes=[None, "personal"],
        cert_status={None: "ok", "personal": "ok"},
        replies={
            None: {"fleet_runtime_configured": False, "process_commit": "c0ffee"},
            "personal": {"fleet_runtime_configured": False, "process_commit": "c0ffee"},
        },
    )
    sync = client.get("/api/identity/unlock-state").json()["sync"]
    assert sync["needs"] is True
    # The dedup guard lives on the FIELDS (a single 'personal', not two).
    assert sync["unarmed"] == ["personal"]
    assert sync["scopes"] == ["personal"]
    # The user message names no scope at all now (2026-09-05: the 'personal'
    # label is jargon), so it trivially cannot read "personal and personal".
    assert "personal" not in sync["detail"]
    assert "fleet connection has no serving credential" in sync["detail"]


def test_certificate_lights_for_a_lapsed_serving_scope(client, monkeypatch):
    _stub_serving(
        monkeypatch,
        scopes=["anchore"],
        cert_status={"anchore": "expired"},
        replies={
            "anchore": {"fleet_runtime_configured": True, "process_commit": "c0ffee"},
        },
    )
    cert = client.get("/api/identity/unlock-state").json()["certificates"]
    assert cert["needs"] is True
    assert cert["scopes"] == ["anchore"]
    assert "expired" in cert["detail"]


def test_existing_certificate_flag_includes_missing_service_tls(client, monkeypatch):
    _stub_serving(
        monkeypatch,
        scopes=["autonomy"],
        cert_status={"autonomy": "ok"},
        replies={"autonomy": {"process_commit": "c0ffee"}},
    )
    from tools.dashboard import service_certificate_manager
    monkeypatch.setattr(
        service_certificate_manager,
        "certificate_states",
        lambda: [{
            "org": "autonomy",
            "persona_label": "persona-missing",
            "state": "missing",
            "reason": "No persona Service TLS certificate has been issued yet.",
        }],
    )
    cert = client.get("/api/identity/unlock-state").json()["certificates"]
    assert cert["needs"] is True
    assert cert["value"] == "Missing"
    assert cert["scopes"] == ["autonomy / persona-missing"]
    assert "has been issued" in cert["detail"]


@pytest.mark.parametrize(
    ("state", "value", "code"),
    [
        ("issuing", "Issuing", "certificates.service.issuing"),
        ("current", "Current", "certificates.service.current"),
        ("renewal_due", "Renewal due", "certificates.service.renewal_due"),
        ("expired", "Expired", "certificates.service.expired"),
        ("issuance_failed", "Issuance failed", "certificates.service.failed"),
    ],
)
def test_certificate_flag_projects_each_manager_state(
    client, monkeypatch, state, value, code
):
    """Each manager state is one catalog entry. The manager's own reason
    text, certbot's error included, never reaches the tile."""
    _stub_serving(monkeypatch, scopes=[], cert_status={}, replies={})
    from tools.dashboard import service_certificate_manager
    monkeypatch.setattr(
        service_certificate_manager,
        "certificate_states",
        lambda: [{
            "org": "anchore",
            "persona_label": "persona-state",
            "state": state,
            "reason": "certbot: ACME authorization was refused.",
            "next_attempt_at": None,
        }],
    )

    cert = client.get("/api/identity/unlock-state").json()["certificates"]

    assert cert["value"] == value
    assert cert["state"] == state
    assert cert["messages"] == [{"code": code,
                                 "params": {"scope": "anchore / persona-state"}}]
    assert "certbot" not in cert["detail"]
    assert cert["needs"] is (state != "current")


def test_certificate_flag_names_the_next_issuance_attempt(client, monkeypatch):
    _stub_serving(monkeypatch, scopes=[], cert_status={}, replies={})
    from tools.dashboard import service_certificate_manager
    monkeypatch.setattr(
        service_certificate_manager,
        "certificate_states",
        lambda: [{"org": "anchore", "persona_label": "p", "state": "issuance_failed",
                  "reason": "x", "next_attempt_at": 1_800_000_000}],
    )
    cert = client.get("/api/identity/unlock-state").json()["certificates"]
    assert cert["messages"][0]["code"] == "certificates.service.failed_retrying"
    assert "next attempt at 08:00:00 UTC" in cert["detail"]


def test_tunnel_lights_down_when_a_serving_machine_is_not_serving(
    client, monkeypatch
):
    """The false-green regression: a serving machine whose connector
    is dead must show the tunnel tile RED ('Down', needs=True) — not the old
    swallowed 'Tunnel state is unavailable' dim tile. This is the exact state
    the operator hit: home serving nothing, UI must say so."""
    _stub_serving(
        monkeypatch,
        scopes=["personal"],
        cert_status={"personal": "ok"},
        replies={},          # personal connector unreachable
        may_serve=True,
        tunnel_serving=False,  # ServingSupervisor.serving() -> False (dead)
    )
    tunnel = client.get("/api/identity/unlock-state").json()["tunnel"]
    assert tunnel["needs"] is True
    assert tunnel["value"] == "Down"
    assert "unavailable" not in tunnel["detail"].lower()


def test_tunnel_quiet_for_a_person_who_did_not_register(client, monkeypatch, registered):
    """A person who declined registering runs no personal tunnel by their own
    choice: the tile says so calmly, never Down and never 'needs your root
    key' (auto-m2op1). An organization connector that is down still shows."""
    registered["registry"] = False
    _stub_serving(monkeypatch, scopes=["personal"], cert_status={}, replies={},
                  may_serve=True, tunnel_serving=False)
    tunnel = client.get("/api/identity/unlock-state").json()["tunnel"]
    assert tunnel["needs"] is False and tunnel["value"] == ""
    assert [m["code"] for m in tunnel["messages"]] == ["tunnel.not_registered"]
    _stub_serving(monkeypatch, scopes=["personal", "acme"],
                  cert_status={"personal": "ok", "acme": "ok"}, replies={},
                  may_serve=True, tunnel_serving={"personal": False, "acme": False})
    tunnel = client.get("/api/identity/unlock-state").json()["tunnel"]
    assert tunnel["needs"] is True and tunnel["scopes"] == ["acme"]
    assert [m["code"] for m in tunnel["messages"]] == ["tunnel.orgs_down.one"]


def test_tunnel_up_when_a_serving_machine_is_serving(client, monkeypatch):
    _stub_serving(
        monkeypatch,
        scopes=["personal"],
        cert_status={"personal": "ok"},
        replies={"personal": {"fleet_runtime_configured": True, "process_commit": "c0ffee"}},
        may_serve=True,
        tunnel_serving=True,
    )
    tunnel = client.get("/api/identity/unlock-state").json()["tunnel"]
    assert tunnel["needs"] is False
    assert tunnel["value"] == "Up"


def test_tunnel_quiet_on_a_machine_not_permitted_to_serve(client, monkeypatch):
    """No false RED either: a machine that may not serve runs no tunnel of its
    own, so a missing one is expected — quiet, never lit (the operator's
    no-false-alarm rule, applied to the tunnel tile too).

    The inverse is the point: on a machine that MAY serve, a missing tunnel is
    a fault. Every authorized machine may, since auto-clune.7."""
    _stub_serving(
        monkeypatch,
        scopes=["personal"],
        cert_status={"personal": "ok"},
        replies={},
        may_serve=False,
        tunnel_serving=False,
    )
    tunnel = client.get("/api/identity/unlock-state").json()["tunnel"]
    assert tunnel["needs"] is False
    assert tunnel["value"] == ""
    assert "not permitted to serve" in tunnel["detail"]


def test_every_tile_detail_is_its_catalog_messages(client, monkeypatch):
    """Each tile sends {code, params} messages and a detail rendered from
    them alone (operator_messages): with a connector down, sync locked and a
    serving certificate expired, no tile carries a sentence the catalog does
    not hold."""
    from tools.dashboard import operator_messages

    _stub_serving(
        monkeypatch,
        scopes=["personal", "anchore", "autonomy"],
        cert_status={"personal": "ok", "anchore": "expired", "autonomy": "ok"},
        replies={"personal": {"fleet_runtime_configured": False, "process_commit": "c0ffee",
                              "locked_refusals": 2}},
        tunnel_serving={"personal": True, "anchore": False, "autonomy": True},
    )
    flags = client.get("/api/identity/unlock-state").json()
    assert set(flags) >= {"domain", "ttl", "agent", "certificates", "tunnel", "sync", "approvals"}
    for name, flag in flags.items():
        assert flag["messages"], name
        assert flag["detail"] == operator_messages.render_all(flag["messages"]), name
    assert [m["code"] for m in flags["tunnel"]["messages"]] == ["tunnel.orgs_down.one"]
    assert [m["code"] for m in flags["sync"]["messages"]] == [
        "sync.cannot_sync", "sync.refused.many", "sync.no_credential"]
    assert [m["code"] for m in flags["certificates"]["messages"]] == [
        "certificates.serving.expired"]
