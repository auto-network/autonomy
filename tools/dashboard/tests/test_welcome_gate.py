"""Tests for the Layer-1 onboarding empty-state gate (bead auto-inpkd).

The Welcome shell renders instead of the session UI while the machine lacks
a personal identity or a collaborative organization, and passes through
silently once both hold — the same server-side-decision pattern as the
Layer-0 harness bootstrap gate, one layer up.

Covers:
- the two detectors (identity, collaborative org) and their seed exclusion,
- the gate predicate, incl. fail-open on read error,
- the behavioral gate on GET / (open serves the shell; complete → home),
- the /welcome route always serving the shell,
- copy speaks interface not engineering (same guard as bootstrap/join),
- the shell is chrome only: no ceremony/crypto, no second implementation of
  create-org / join / launch — it composes the delivered flows.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard import harness_bootstrap as hb


# The rail is an SPA fragment inside the dashboard shell (/welcome serves the
# shell, /pages/welcome serves the markup) and its Alpine component lives in
# static/js/pages/welcome.js. SHELL is the two together, for guards that used
# to read one standalone document.
TEMPLATE = (
    Path(__file__).resolve().parents[1] / "templates" / "pages" / "welcome.html"
).read_text(encoding="utf-8")
SCRIPT = (
    Path(__file__).resolve().parents[1] / "static" / "js" / "pages" / "welcome.js"
).read_text(encoding="utf-8")
SHELL = TEMPLATE + SCRIPT


def _orgs(*slugs):
    return [SimpleNamespace(slug=s, type="shared") for s in slugs]


# ── Detectors ─────────────────────────────────────────────────────────

def test_collaborative_org_excludes_personal_seed(monkeypatch):
    from tools.dashboard import server
    from tools.graph import org_ops

    monkeypatch.setattr(org_ops, "list_orgs", lambda *a, **k: _orgs("personal"))
    assert server._has_collaborative_org() is False

    monkeypatch.setattr(org_ops, "list_orgs",
                        lambda *a, **k: _orgs("personal", "acme"))
    assert server._has_collaborative_org() is True


def test_collaborative_org_false_when_empty(monkeypatch):
    from tools.dashboard import server
    from tools.graph import org_ops
    monkeypatch.setattr(org_ops, "list_orgs", lambda *a, **k: [])
    assert server._has_collaborative_org() is False


def test_personal_identity_signal(monkeypatch):
    from tools.dashboard import server
    from tools.dashboard import identity_routes

    monkeypatch.setattr(identity_routes, "_personal_member", lambda: None)
    assert server._has_personal_identity() is False

    monkeypatch.setattr(identity_routes, "_personal_member",
                        lambda: SimpleNamespace(payload={}))
    assert server._has_personal_identity() is False

    monkeypatch.setattr(
        identity_routes, "_personal_member",
        lambda: SimpleNamespace(payload={"armored_private_key": "armor"}),
    )
    assert server._has_personal_identity() is True


# ── Gate predicate ────────────────────────────────────────────────────

@pytest.mark.parametrize("ident,org,open_", [
    (False, False, True),    # fresh
    (False, True, True),     # no identity yet
    (True, False, True),     # identity but no org (invite-join or solo)
    (True, True, False),     # complete → gate closed
])
def test_gate_predicate(monkeypatch, ident, org, open_):
    from tools.dashboard import server
    monkeypatch.setattr(server, "_has_personal_identity", lambda: ident)
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: org)
    assert server._welcome_gate_open() is open_


def test_gate_fails_open_on_error(monkeypatch):
    """A substrate hiccup must never trap the dashboard behind onboarding."""
    from tools.dashboard import server

    def boom():
        raise RuntimeError("orgs dir unreadable")

    monkeypatch.setattr(server, "_has_personal_identity", boom)
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: True)
    assert server._welcome_gate_open() is False


# ── Behavioral gate on GET / ──────────────────────────────────────────

def test_empty_state_serves_welcome(test_client, monkeypatch):
    """No identity → GET / serves the Welcome shell, not the session UI."""
    from tools.dashboard import server
    monkeypatch.setattr(hb, "has_verified_harness", lambda: True)
    monkeypatch.setattr(server, "_has_personal_identity", lambda: False)
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: True)
    r = test_client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/welcome"
    assert ">Let’s find your dashboard a home</h1>" in test_client.get("/pages/welcome").text


def test_identity_without_org_serves_welcome(test_client, monkeypatch):
    from tools.dashboard import server
    monkeypatch.setattr(hb, "has_verified_harness", lambda: True)
    monkeypatch.setattr(server, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: False)
    r = test_client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/welcome"
    assert 'data-testid="welcome-splash"' in test_client.get("/pages/welcome").text


def test_fleet_member_materialises_synced_orgs_and_skips_onboarding(test_client, monkeypatch):
    """A joined fleet member must NOT be shown 'create/join an org' for orgs it
    already belongs to via the synced roster. page_index materialises the org DB
    stubs from the roster first, so the empty-state gate then sees a
    collaborative org and is home."""
    from tools.dashboard import server
    import tools.network.fleet_sync_scheduler as sched
    monkeypatch.setattr(hb, "has_verified_harness", lambda: True)
    monkeypatch.setattr(server, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(server, "_fleet_enrollment_first_render", lambda: None)
    # No org DB yet...
    state = {"has_org": False}
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: state["has_org"])

    # ...until materialising the synced roster creates it.
    def fake_materialize():
        state["has_org"] = True
        return ["autonomy"]
    monkeypatch.setattr(sched, "materialize_org_scopes_from_roster", fake_materialize)

    r = test_client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/summary?home=1"


def test_fresh_machine_with_empty_roster_still_onboards(test_client, monkeypatch):
    """Materialisation is a no-op on a genuine fresh machine (empty roster), so
    the create/join-org step still shows correctly."""
    from tools.dashboard import server
    import tools.network.fleet_sync_scheduler as sched
    monkeypatch.setattr(hb, "has_verified_harness", lambda: True)
    monkeypatch.setattr(server, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: False)
    monkeypatch.setattr(server, "_fleet_enrollment_first_render", lambda: None)
    monkeypatch.setattr(sched, "materialize_org_scopes_from_roster", lambda: [])
    r = test_client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/welcome"
    assert 'data-testid="welcome-splash"' in test_client.get("/pages/welcome").text


def test_complete_state_falls_through(test_client, monkeypatch):
    """Identity + a collaborative org → GET / leads home."""
    from tools.dashboard import server
    monkeypatch.setattr(hb, "has_verified_harness", lambda: True)
    monkeypatch.setattr(server, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: True)
    r = test_client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/summary?home=1"


def test_pending_fleet_enrollment_owns_first_render(test_client, monkeypatch):
    """The install's live request is shown before generic setup gates."""
    from tools.dashboard import server

    monkeypatch.setattr(hb, "has_verified_harness", lambda: False)
    monkeypatch.setattr(
        server,
        "_fleet_enrollment_first_render",
        lambda: {
            "status": "pending",
            "code": "A1B2 C3D4 E5F6 0718 192A 3B4C",
            "request_id_prefix": "123456789abc",
        },
    )
    r = test_client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/welcome"
    rail = test_client.get("/pages/welcome")
    assert rail.status_code == 200
    assert "Confirm this machine" in rail.text
    assert "Waiting for approval" in rail.text
    assert "A1B2 C3D4 E5F6 0718 192A 3B4C" in rail.text
    assert "Set up your assistant" not in rail.text


def test_saved_fleet_delivery_renders_approved_after_restart(monkeypatch):
    """Root-delivery recovery does not require another anonymous API poll."""
    from tools.dashboard import server

    recovery = SimpleNamespace(
        request_id="12" * 32,
        verification_code="A1B2 C3D4 E5F6 0718 192A 3B4C",
    )

    class State:
        def latest_any(self):
            return recovery

        def load_delivery(self, request_id):
            assert request_id == recovery.request_id
            return object()

    from tools.network import fleet_enrollment_client
    monkeypatch.setattr(fleet_enrollment_client, "FleetJoinStateStore", State)

    assert server._fleet_enrollment_first_render() == {
        "status": "approved",
        "code": recovery.verification_code,
        "request_id_prefix": recovery.request_id[:12],
    }


def test_bootstrap_no_longer_intercepts_the_front_page(test_client, monkeypatch):
    """An unverified harness does not gate `/` (72305dc4: the node never
    runs a harness, so that probe could never be true here). The walkthrough
    stays reachable at /bootstrap; the front page goes on to the Welcome
    rail when the empty state holds."""
    from tools.dashboard import server
    monkeypatch.setattr(hb, "has_verified_harness", lambda: False)
    monkeypatch.setattr(server, "_has_personal_identity", lambda: False)
    monkeypatch.setattr(server, "_fleet_enrollment_first_render", lambda: None)
    r = test_client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/welcome"
    walkthrough = test_client.get("/bootstrap")
    assert walkthrough.status_code == 200
    assert "Set up your assistant" in walkthrough.text


def test_welcome_route_always_served(test_client):
    r = test_client.get("/welcome")
    assert r.status_code == 200
    assert 'id="content"' in r.text  # the dashboard shell, not a separate document
    assert "welcome.js" in r.text
    rail = test_client.get("/pages/welcome")
    assert rail.status_code == 200
    assert ">Let’s find your dashboard a home</h1>" in rail.text


# ── Copy: interface, not engineering ──────────────────────────────────

def test_screens_speak_interface_not_engineering():
    """User-facing copy states what to do, never how the system works.

    Same guard the bootstrap and invitation pages carry, extended to the
    onboarding shell (UI copy rule, ruled repeatedly).
    """
    visible = TEMPLATE[TEMPLATE.index('<div class="welcome'):].lower()
    for leaked in ("this page", "own tool", "notices", "no-op", "oauth",
                   "run its command", "probe", "verif", "endpoint", "gate"):
        assert leaked not in visible, leaked
    # "record" as engineering vocabulary ("the recorded row"); the vault
    # step's own text, as the operator wrote it, says "records all requests".
    import re
    assert not re.search(r"\brecord(ed)?\b", visible), "record"


# ── Chrome only: no ceremony, no second implementation ────────────────

def test_shell_carries_no_ceremony_code():
    """The shell sequences; it never re-implements a ceremony.

    Grep-level acceptance (bead auto-inpkd): no key generation, no armor, no
    WebAuthn, no org/session creation body — those live in the one delivered
    path for each action.
    """
    lowered = SHELL.lower()
    for banned in ("generateed25519", "armorseed", "navigator.credentials",
                   "publickeycredential", "/api/identity/personal",
                   "/api/identity/passkey", "deriveorgslug"):
        assert banned not in lowered, banned
    # Fourteen POSTs: one advances an already-persisted Fleet request, one runs
    # the harness sign-in scan (graph://5f2f5a49-00d v12 FR7a), one starts
    # the first session through the ordinary session-create path (v11
    # §10.6), and one records the reach choice through the remote-access
    # publish API (auto-1zjk8: a Settings write, no key or ceremony), and
    # one asks for the one-time sign-in link to the new address (the
    # remote-access handoff, auto-ft7nt: minted server-side, no key here).
    # Identity, organization and signing ceremonies remain composed flows.
    # Three more drive the in-dashboard sign-in (the getting_started runner:
    # start, paste, cancel); the harness login runs server-side.
    # Three record the onboarding state on the dashboard: "Just me for now",
    # Getting started finishing it (auto-3my4s), and the Your vault answer.
    # That an organization was made in the set-up is recorded by the server
    # where it makes or joins it (onboarding_state.note_org_made).
    # One records the address waited for when the person goes on without it
    # ('Go on here', address_waiting): a Settings write, no key.
    # One asks the session images to be built again ("Try now", auto-g5pi0).
    # Nothing is asked or stored about Autonomy's guides: they come with it.
    # One puts an unused install code aside ("Start new"): no key here either.
    assert lowered.count("method: 'post'") == 14
    assert "/api/network/guides" not in lowered
    assert "/api/session-images/try" in lowered
    assert "/api/onboarding/state" in lowered
    assert "/api/network/remote-access/handoff" in lowered
    assert "/api/plugins/getting_started/signin" in lowered
    assert "/api/network/remote-access/publish" in lowered
    assert "/api/plugins/getting_started/harnesses/import" in lowered
    assert "/api/session/create" in lowered
    assert "/api/fleet/enrollment/local-resume" in lowered
    assert '"post"' not in lowered


def test_shell_composes_the_delivered_flows():
    """Each step links into the single delivered path, never a duplicate."""
    # identity → the delivered ceremony
    assert "AutonomyOnboarding" in SHELL
    # create → the delivered create-org screen
    assert "AutonomyCreateOrg" in SHELL
    # join → the delivered stepped accept flow (same target the profile menu uses)
    assert "/network/join" in SHELL
    # workspace → the first session, started in Getting Started and landed
    # on; never a bare list page
    assert "project: 'getting-started'" in SHELL
    assert "'/session/'" in SHELL
    assert "/beads" not in SHELL
    # and it reads the same status the profile menu reads (one source of truth)
    assert "/api/identity/status" in SHELL
    assert "/api/orgs" in SHELL
    assert "/unlock?fleet=1&amp;next=%2Fwelcome%3Ffleet_sync%3D1" in SHELL


def test_post_enrollment_sync_state_is_one_compact_binary_row(test_client):
    r = test_client.get("/pages/welcome?fleet_sync=1")
    assert r.status_code == 200
    assert "data-fleet-sync='true'" in r.text
    assert "Getting everything from your other computer" in r.text
    assert "Everything is here" in r.text
    assert "/api/fleet/enrollment/local-sync-status" in SCRIPT
    assert 'ready && !comeBack && !fleetEnrollment && !fleetSync && step === 1' in r.text
    for screen in ("reach", "ways", "org", "agents"):
        assert f"ready && !comeBack && !fleetEnrollment && !fleetSync && walkScreen() === '{screen}'" in r.text


def test_unlock_presents_fleet_ceremony_even_with_a_session(test_client, monkeypatch):
    """A fleet completion is a ROOT ceremony, not a login. ?fleet=1 must render
    the unlock screen even when a session already exists -- otherwise a signed-in
    operator is bounced to /welcome, which routes back to /unlock: an endless
    loop between 'log in' and 'do the ceremony' that never finishes the join."""
    from tools.dashboard import unlock_routes
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: True)
    monkeypatch.setattr(
        unlock_routes, "session_from_request", lambda request: object()
    )
    r = test_client.get(
        "/unlock?fleet=1&next=%2Fwelcome%3Ffleet_sync%3D1",
        follow_redirects=False,
    )
    assert r.status_code == 200

    # A plain login (no ceremony asked for) with a live session still
    # short-circuits to next -- we do not re-prompt an already-signed-in user.
    r2 = test_client.get("/unlock?next=%2F", follow_redirects=False)
    assert r2.status_code in (302, 307)
    assert r2.headers["location"] == "/"


def test_unlock_redirects_when_nothing_is_enrolled(test_client, monkeypatch):
    """No human auth at all -> nothing to unlock, even for a fleet ceremony."""
    from tools.dashboard import unlock_routes
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: False)
    monkeypatch.setattr(
        unlock_routes, "session_from_request", lambda request: None
    )
    r = test_client.get("/unlock?fleet=1&next=%2F", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/"


def test_invitation_context_detected_and_carried():
    """Arrived-via-invitation: detect URL context, carry it to /network/join."""
    # detection mirrors network-join.js (search or hash present)
    assert "location.search" in SCRIPT and "location.hash" in SCRIPT
    # the bearer-bearing fragment rides along untouched to the accept flow
    assert "'/network/join' + location.search + location.hash" in SCRIPT


def test_design_variants_present():
    """The three committed design states render (fresh / mid / ready)."""
    walk = (Path(hb.__file__).parent / "templates" / "partials" / "welcome-walk.html").read_text()
    for screen in ("you", "org", "auto"):
        assert f"walkScreen() === '{screen}'" in walk
    assert "step === 1" in TEMPLATE and "Get started" in TEMPLATE   # the old order, behind its switch


def test_collaborative_org_excludes_followed_mirror(monkeypatch):
    """A fresh node follows Autonomy from first run; the mirror is another
    organization's public surface, not one the operator belongs to, so it
    must not close the gate (compose simulation, 2026-09-27)."""
    from tools.dashboard import server
    from tools.graph import org_ops

    mirror = SimpleNamespace(slug="autonomy", type="followed")
    monkeypatch.setattr(org_ops, "list_orgs",
                        lambda *a, **k: _orgs("personal") + [mirror])
    assert server._has_collaborative_org() is False

    monkeypatch.setattr(org_ops, "list_orgs",
                        lambda *a, **k: _orgs("personal", "acme") + [mirror])
    assert server._has_collaborative_org() is True


# ── Before setup the shell hides what leads nowhere (review, 2026-12-23) ──

@pytest.mark.parametrize("gate_open, setup", [(True, "open"), (False, "done")],
                         ids=["fresh-machine", "finished-machine"])
def test_the_fragment_says_whether_setup_is_open(test_client, monkeypatch, gate_open, setup):
    from tools.dashboard import server
    monkeypatch.setattr(server, "_welcome_gate_open", lambda: gate_open)
    html = test_client.get("/pages/welcome").text
    assert f'data-setup="{setup}"' in html


@pytest.mark.parametrize("gate, state, open_", [
    (True, {}, True),                                                    # before an organization
    (False, {"org_step": "created"}, True),                              # made in this set-up, not finished
    (False, {"org_step": "created", "finished_at": "2026-12-24T07:00:00Z"}, False),
    (False, {}, False),                                                  # set up before this record: as before
    (False, {"org_step": "skipped"}, False),                             # Just me: the gate decides by the finish
], ids=["gate-open", "org-made-unfinished", "finished", "no-record", "skipped"])
def test_the_set_up_shows_as_under_way_until_its_finish(monkeypatch, gate, state, open_):
    # The gate for "/" closes with an organization; the Welcome page's bars
    # and step count follow the set-up until it is finished.
    from tools.dashboard import onboarding_state, server
    monkeypatch.setattr(server, "_welcome_gate_open", lambda: gate)
    monkeypatch.setattr(server, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(onboarding_state, "read_state", lambda: dict(state))
    assert server._welcome_setup_open() is open_


def test_the_app_bars_are_hidden_while_setup_is_open():
    # The operator, 2026-12-23, on the Mac: the empty side bar and the
    # 'Welcome' bar above it should be hidden. Hidden only while the server's
    # gate is open (data-setup).
    css = (Path(__file__).resolve().parents[1] / "static" / "css" / "onboarding.css").read_text(encoding="utf-8")
    start = css.index("Before setup is finished")
    block = css[start:css.index("}", start) + 1]
    for hidden in ("#sidebar,", "#sidebar-overlay", "header[data-app-chrome]"):
        assert f'body:has([data-testid="welcome"][data-setup="open"]) {hidden}' in block, hidden
    assert "display: none !important" in block
    # Until the fragment says which, the bars don't flash (base.html marks
    # /welcome as html.welcome-shell before anything paints).
    rest = css[css.index("}", start) + 1:]
    assert 'html.welcome-shell body:not(:has([data-testid="welcome"])) #sidebar' in rest
    base = (Path(__file__).resolve().parents[1] / "templates" / "base.html").read_text(encoding="utf-8")
    assert "document.documentElement.classList.add('welcome-shell')" in base


def test_every_page_a_newcomer_sees_has_the_icon():
    # Without one Safari's tab shows the address's first letter.
    templates = Path(__file__).resolve().parents[1] / "templates"
    for name in ("base.html", "unlock.html", "bootstrap.html", "first-setup.html"):
        assert 'rel="icon"' in (templates / name).read_text(encoding="utf-8"), name
    # Before set-up nothing under /static is served, so that page carries it inline.
    first = (templates / "first-setup.html").read_text(encoding="utf-8")
    assert 'rel="icon" type="image/svg+xml" href="data:image/svg+xml,' in first


def test_favicon_ico_leads_to_the_icon_without_signing_in(test_client):
    # Safari asks /favicon.ico whatever the page says (operator, on the Mac).
    response = test_client.get("/favicon.ico", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/static/brand/favicon-96.png"
    from tools.dashboard import unlock_routes
    assert unlock_routes._path_is_gated("/favicon.ico") is False


def test_a_computer_with_an_unused_install_code_offers_no_beginning(test_client, monkeypatch):
    """It would make a second person of somebody who only added a computer."""
    from tools.network import fleet_enrollment_client, install_code

    monkeypatch.setattr(hb, "has_verified_harness", lambda: False)
    monkeypatch.setattr(fleet_enrollment_client, "FleetJoinStateStore", lambda: SimpleNamespace(latest_any=lambda: None))
    monkeypatch.setattr(install_code, "waiting", lambda store=None: "a code")
    rail = test_client.get("/pages/welcome")
    assert "data-fleet-enrollment='{\"status\": \"asking\"}'" in rail.text
    # Every step of the ordinary set-up stands behind this one word.
    steps = [line for line in rail.text.splitlines() if "x-if=\"ready" in line and ("step ===" in line or "walkScreen() ===" in line)]
    assert len(steps) >= 6 and all("!fleetEnrollment" in line for line in steps)
    monkeypatch.setattr(install_code, "waiting", lambda store=None: None)
    assert "\"asking\"" not in test_client.get("/pages/welcome").text


def test_the_install_codes_page_in_node():
    import subprocess
    from pathlib import Path

    r = subprocess.run(["node", "--test", str(Path(__file__).with_name("test_welcome_install_code.js"))],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_the_new_order_is_one_switch_and_the_page_gets_it_both_ways(test_client, monkeypatch):
    from tools.dashboard import feature_flags
    asked = []
    for on in (False, True):
        monkeypatch.setattr(feature_flags, "is_enabled",
                            lambda name, default=False, _on=on: asked.append(name) or (_on if name == "onboarding.new_order" else default))
        page = test_client.get("/pages/welcome").text
        assert f"data-new-order='{str(on).lower()}'" in page
    assert "onboarding.new_order" in asked


def test_a_new_computer_gets_the_new_order_and_a_row_can_switch_it_off(test_client, monkeypatch):
    from tools.dashboard import feature_flags
    for rows, on in (({}, True), ({"onboarding.new_order": {"enabled": False}}, False), ({"onboarding.new_order": {"enabled": True}}, True)):
        monkeypatch.setattr(feature_flags, "_flags_snapshot", lambda org, _rows=rows: _rows)
        assert f"data-new-order='{str(on).lower()}'" in test_client.get("/pages/welcome").text


def test_an_unreadable_new_order_switch_changes_nothing(test_client, monkeypatch):
    from tools.dashboard import feature_flags

    def boom(name, default=False):
        if name == "onboarding.new_order":
            raise RuntimeError("no settings")
        return default
    monkeypatch.setattr(feature_flags, "is_enabled", boom)
    assert "data-new-order='true'" in test_client.get("/pages/welcome").text


def test_auto_is_on_the_name_page_only_when_somebody_switched_it_on(test_client, monkeypatch):
    from tools.dashboard import feature_flags
    for rows, on in (({}, False), ({"onboarding.auto": {"enabled": True}}, True)):
        monkeypatch.setattr(feature_flags, "_flags_snapshot", lambda org, _rows=rows: _rows)
        assert f"data-your-auto='{str(on).lower()}'" in test_client.get("/pages/welcome").text
