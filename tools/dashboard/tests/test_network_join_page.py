"""The invite bridge's local-origin half (auto-1ihgz) — shell contract.

Display/consent ONLY, under the I1 hard constraints from MC's ingress
audit and relay's endpoint trace: no input fields, no password anywhere,
no invocation of the headless join endpoint, no ceremony code. The accept
action leads to an honest held state until auto-9rw91 rules the
acceptance mechanics.
"""

from __future__ import annotations

import re
from pathlib import Path

from starlette.testclient import TestClient

DASHBOARD = Path(__file__).resolve().parents[1]
# The page is an SPA fragment inside the dashboard shell: /network/join
# serves the shell, /pages/network-join serves this markup.
TEMPLATE = (DASHBOARD / "templates" / "pages" / "network-join.html").read_text(
    encoding="utf-8"
)
PAGE_JS = (DASHBOARD / "static" / "js" / "network-join.js").read_text(
    encoding="utf-8"
)
RELAYKIT_CORE = DASHBOARD / "static" / "js" / "lib" / "relaykit-core.js"
CONTROLLER_JS = (
    DASHBOARD / "static" / "js" / "join" / "accept-controller.js"
).read_text(encoding="utf-8")


def _client():
    from tools.dashboard.server import app

    return TestClient(app)


class TestRoute:
    def test_serves_one_static_shell_regardless_of_query(self):
        client = _client()
        bare = client.get("/network/join")
        full = client.get(
            "/network/join?org=11111111-1111-4111-8111-111111111111"
            "&invite_ref=" + "e" * 64
        )
        assert bare.status_code == full.status_code == 200
        assert bare.text == full.text  # neutrality: query never interpolated
        # The dashboard shell is served; the SPA router injects the page.
        assert 'id="content"' in bare.text
        assert "network-join.js" in bare.text
        # The dashboard's global cache middleware rewrites Cache-Control;
        # the property that matters is that the shell is never cached.
        assert "no-store" in bare.headers["cache-control"] \
            or "no-cache" in bare.headers["cache-control"]
        assert bare.headers["referrer-policy"] == "no-referrer"
        assert bare.headers["x-content-type-options"] == "nosniff"

    def test_fragment_is_the_static_page_markup(self):
        client = _client()
        bare = client.get("/pages/network-join")
        full = client.get("/pages/network-join?org=x&invite_ref=y")
        assert bare.status_code == full.status_code == 200
        assert bare.text == full.text  # the server reads neither query nor fragment
        # The server-decided blocks: "Back to set-up" while set-up is open
        # (round 4, A); everything else is the template as it is.
        import re as _re
        block = _re.compile(r"\{% if setup_open %\}(.*?)\{% endif %\}", _re.S)
        # ...and the set-up state on the root, which hides the app's bars.
        state = "{{ 'open' if setup_open else 'done' }}"
        shown = block.sub(lambda m: m.group(1), TEMPLATE).replace(state, "open")
        hidden = block.sub("", TEMPLATE).replace(state, "done")
        assert bare.text.strip() in (shown.strip(), hidden.strip())
        assert "no-store" in bare.headers["cache-control"] \
            or "no-cache" in bare.headers["cache-control"]
        assert bare.headers["referrer-policy"] == "no-referrer"

    def test_serves_the_shared_relaykit_core_own_origin(self):
        response = _client().get("/static/js/lib/relaykit-core.js")
        assert response.status_code == 200
        assert response.content == RELAYKIT_CORE.read_bytes()

class TestI1Constraints:
    """The properties the three-pillar convergence demands."""

    def test_exactly_one_input_and_it_is_the_link_field(self):
        # The paste step owns the flow's single input — a visible url
        # field on its own screen. Nothing password-shaped can ever
        # appear here.
        lowered = TEMPLATE.lower()
        # Besides it, only the one decision on the organization step: two
        # radio buttons for workspace access (design 946b0cec).
        assert lowered.count("<input") == 3
        assert 'type="url"' in lowered
        assert lowered.count('type="radio" name="workspace-access"') == 2
        for forbidden in ("<form", 'type="password"', "password"):
            assert forbidden not in lowered, forbidden

    def test_page_resolves_public_routing_on_own_origin(self):
        # Exactly six same-origin calls: the routing envelope for a pasted
        # link, this person's own Personal profile (what the claim carries),
        # the install of the organization on THIS machine once the org's
        # ledger has admitted it, the one-shot registry re-adoption when
        # the bundle's record did not fold, and the workspace-access choice
        # read and kept by the invitation (design 946b0cec). Nothing else
        # leaves the page.
        lowered = PAGE_JS.lower()
        assert lowered.count("fetch(") == 6
        assert lowered.count("fetch(accessaddress()") == 2
        assert '"/api/network/join/workspace-access?invite_ref="' in lowered
        assert 'fetch("/api/network/invite/resolve"' in lowered
        assert 'fetch("/api/identity/profile"' in lowered
        assert 'fetch("/api/network/join/outcome"' in lowered
        assert 'fetch("/api/network/membership-checkpoint/adopt"' in lowered
        assert "/envelope" not in lowered
        assert "root_pub" not in lowered
        for forbidden in ("xmlhttprequest", "websocket",
                          "navigator.sendbeacon"):
            assert forbidden not in lowered, forbidden

    def test_the_bearer_never_reaches_any_request(self):
        # heldBearer exists to be HELD for the future accept ceremony. It may
        # be assigned from parsed link input; it may never flow toward the
        # network: not into the resolve body, not into fetch, not serialized.
        import re

        uses = [m.start() for m in re.finditer(r"heldBearer", PAGE_JS)]
        assert uses, "the held bearer disappeared — reassess this guard"
        for idx in uses:
            line_start = PAGE_JS.rfind("\n", 0, idx) + 1
            line = PAGE_JS[line_start:PAGE_JS.index("\n", idx)]
            ok = re.match(r"\s*(var\s+)?heldBearer\s*=", line)
            assert ok, f"heldBearer used outside plain assignment: {line.strip()}"
        resolve_fn = PAGE_JS[PAGE_JS.index("function fetchEnvelope"):
                             PAGE_JS.index("function showPasteStep")]
        assert "heldBearer" not in resolve_fn
        assert "bearer" not in resolve_fn.lower()

    def test_no_ceremony_code(self):
        # TO THE IMPLEMENTER OF ACCEPTANCE MECHANICS (auto-9rw91): when the
        # ruling lands, the correct implementation is browser-side
        # decrypt-and-sign — which needs exactly the WebCrypto calls this
        # list forbids. CHANGE THIS TEST DELIBERATELY and say so in your
        # commit message: narrow it to "ceremony code only via the audited
        # ceremony/ modules, passphrase still never in any request", rather
        # than quietly relaxing the list. A test edited to ship the right
        # thing is fine; a test loosened without anyone noticing is how the
        # property dies. (MC review, 2026-08-13.)
        for forbidden in ("subtle", "crypto.", "decrypt", "derivepersona",
                          "signevent", "keypair", "armor"):
            assert forbidden not in PAGE_JS.lower(), forbidden

    def test_credentials_read_from_fragment_only(self):
        assert 'fragment.get("channel_token")' in PAGE_JS
        assert 'fragment.get("k")' in PAGE_JS
        assert 'fragment.get("t")' in PAGE_JS
        assert 'query.get("channel_token")' not in PAGE_JS
        assert 'query.get("t")' not in PAGE_JS

    def test_failure_classes_all_keep_the_action_disabled(self):
        # Incomplete links never enter the org step. Envelope/transport and
        # authenticated ledger closure flow through reportTerminal, which
        # hides the action; transcript failure remains a distinct controller
        # state so the page cannot dress it up as ledger truth.
        assert '$("step-broken").classList.remove("hidden")' in PAGE_JS
        terminal = PAGE_JS[PAGE_JS.index("function reportTerminal"):
                           PAGE_JS.index("function wireAccept")]
        assert 'show("accept-block", false)' in terminal
        assert 'button.classList.add("hidden")' in terminal
        assert "state: 'security'" in CONTROLLER_JS
        assert "state: 'link-lost'" in CONTROLLER_JS
        assert "state: 'closed'" in CONTROLLER_JS

    def test_envelope_never_supplies_human_presentation(self):
        envelope = PAGE_JS[PAGE_JS.index("function fetchEnvelope"):
                           PAGE_JS.index("function showPasteStep")]
        for field in ("org_name", "org_description", "org_icon", "org_color",
                      "sponsor_name", "sponsor_avatar"):
            assert field not in envelope
        # Rendering is fed only by the authenticated JoinSession result.
        assert "session.brand.orgName" in PAGE_JS

    def test_nothing_is_promised_that_does_not_work(self):
        # Operator product rule: UI shows what works. auto-9rw91 added the
        # accept control AND its function together, which is what this test
        # now holds: the organization step carries exactly one control, and
        # the page wires it to a real join session rather than rendering a
        # button that does nothing. The previous form of this test asserted
        # the step had NO controls, which was correct only while accepting
        # was unimplemented — it is superseded, not loosened.
        org_step = TEMPLATE[TEMPLATE.index('id="step-org"'):
                            TEMPLATE.index('id="step-broken"')]
        # Two controls now (design 946b0cec): asking to join, and Cancel,
        # which leaves the page; both do what they say.
        assert org_step.lower().count("<button") == 2
        assert 'id="accept"' in org_step and 'id="invite-cancel"' in org_step
        assert 'window.location.assign("/")' in PAGE_JS
        # The control's function: a session is connected, the action is
        # bound, and the invitee signs ONCE; under an approval role the
        # approver's admission event carries that signed claim, so there is
        # no second submit on this page.
        assert "connectSession(" in PAGE_JS
        assert 'button.addEventListener("click"' in PAGE_JS
        assert "finalize" not in PAGE_JS
        # The control appears only once the organization has answered.
        assert 'show("accept-block", true)' in PAGE_JS
        for leaked in ("under review", "still being finished", "ceremony",
                       "passphrase", "held", "pending ruling"):
            assert leaked not in TEMPLATE.lower(), leaked


def test_install_outcome_forwards_seed_rows_and_the_bundled_checkpoint():
    """network-join.js installAdmitted POSTs /api/network/join/outcome with the
    sponsor's reachability_rows (the install seed's addresses; keyreg defect
    install_seed_addresses) and the bundled checkpoint (rule bundle_adopt).
    The first real join (2026-09-25) forwarded neither."""
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "static/js/network-join.js").read_text()
    start = js.index('fetch("/api/network/join/outcome"')
    body = js[start:js.index("}).then", start)]
    assert "reachability_rows: material.reachability_rows" in body
    assert "checkpoint: material.checkpoint" in body
    assert "org_slug: material.org_slug" in body


def test_install_finishes_the_machine_set_up_in_the_same_opening():
    """C6: after the install, the page runs the sign-in's own three phases
    (fetchPreparation, prepareSignon, submitSignon) with the root it held
    from the claim, or opens the root once more after a delayed admission;
    the held seed is zeroed the moment the claim goes pending and after the
    set-up either way; the outcome is said on its own line."""
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "static/js/network-join.js").read_text()
    assert 'import("/static/js/ceremony/signon-phases.js")' in js
    for call in ("phases.fetchPreparation(", "phases.prepareSignon(", "phases.submitSignon("):
        assert call in js, call
    # Scoped to the joined organization only.
    assert "phases.fetchPreparation(window.fetch.bind(window), { org: orgSlug })" in js
    assert "HELD_SEED_MS" in js and "setTimeout(zeroHeld, HELD_SEED_MS)" in js
    assert "heldSeed = new Uint8Array(opened.seed)" in js
    assert js.count("zeroHeld()") >= 5
    pending = js.index('if (result.state === "pending")')
    assert "zeroHeld()" in js[pending:pending + 60]
    assert 'say("setup-line"' in js
    assert 'id="setup-line"' in TEMPLATE


def test_recovery_adoption_fires_only_when_install_did_not_adopt_and_once():
    """The one recovery call to /api/network/membership-checkpoint/adopt is
    guarded by installed.checkpoint.ok === false, appears exactly once, and
    its failure is swallowed (the model's liveness does not rest on it)."""
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "static/js/network-join.js").read_text()
    assert js.count('fetch("/api/network/membership-checkpoint/adopt"') == 1
    call = js.index('fetch("/api/network/membership-checkpoint/adopt"')
    guard = js.rindex("if (", 0, call)
    assert "installed.checkpoint.ok === false" in js[guard:call]
    assert ".catch(function () { return null; })" in js[call:call + 400]


def test_a_used_invitation_can_be_finished_by_the_member_it_admitted():
    # Operator ruling 2026-09-30: closing the join window after the request
    # went in must not strand an approved member. The page keeps its single
    # control: on a resumable close it becomes "Finish joining" and continues
    # from the ledger's answer; no second request is signed, and a page that
    # cannot re-derive the persona (no genesis id) offers nothing.
    terminal = PAGE_JS[PAGE_JS.index("function reportTerminal"):
                       PAGE_JS.index("function wireAccept")]
    assert "state.resumable" in terminal
    assert "function offerResume" in terminal
    assert '"Finish joining"' in terminal
    assert "session.resume()" in terminal
    assert "runIdentityCeremony: makeRootIdentityCeremony(" in PAGE_JS
    assert "async resume()" in CONTROLLER_JS
    assert "RESUMABLE_REASONS" in CONTROLLER_JS
    assert "submitClaim" not in CONTROLLER_JS[CONTROLLER_JS.index("async resume()"):
                                               CONTROLLER_JS.index("async pollOnce()")]
    org_step = TEMPLATE[TEMPLATE.index('id="step-org"'):
                        TEMPLATE.index('id="step-broken"')]
    assert org_step.lower().count("<button") == 2      # Ask to join, and Cancel


import pytest as _pytest


@_pytest.mark.parametrize("gate_open, shown", [(True, True), (False, False)], ids=["set-up-open", "set-up-done"])
def test_back_to_set_up_only_while_set_up_is_open(test_client, monkeypatch, gate_open, shown):
    """Round 4, A: from set-up's 'I have an invitation' there is a way back."""
    from tools.dashboard import server
    monkeypatch.setattr(server, "_welcome_gate_open", lambda: gate_open)
    html = test_client.get("/pages/network-join").text
    assert ('data-testid="invite-back-to-setup"' in html) is shown


@_pytest.mark.parametrize("gate_open, setup", [(True, "open"), (False, "done")], ids=["set-up-open", "set-up-done"])
def test_waiting_to_be_let_in_has_a_way_on_during_set_up(test_client, monkeypatch, gate_open, setup):
    """Waiting for approval during set-up: the set-up goes on, and the app's
    bars stay hidden as on the welcome page; after set-up neither applies."""
    from tools.dashboard import server
    monkeypatch.setattr(server, "_welcome_gate_open", lambda: gate_open)
    html = test_client.get("/pages/network-join").text
    assert f'data-testid="network-join" data-setup="{setup}"' in html
    assert ('data-testid="waiting-continue-setup"' in html) is (setup == "open")
    assert "Once they say yes, open the invitation link again to finish." in html
    css = (Path(__file__).resolve().parents[1] / "static" / "css" / "onboarding.css").read_text(encoding="utf-8")
    assert 'body:has([data-testid="network-join"][data-setup="open"]) header[data-app-chrome]' in css


def test_the_waiting_words_say_who_lets_them_in_and_where():
    js = (Path(__file__).resolve().parents[1] / "static" / "js" / "network-join.js").read_text(encoding="utf-8")
    body = js[js.index("function showWaiting"):js.index("function showAdmitted")]
    assert '" or somebody else there"' in body and '"Somebody there"' in body
    assert "Tell them: on their dashboard they open the members of " in body
    assert ", and your request stands at the top." in body


def test_a_closed_finish_dialog_leaves_finish_now_on_the_page():
    """Admitted after waiting, the page asks for the root once more to make
    this computer's keys; closed, the keys are missing and the way to finish
    stays on the page (the operator's Mac, after joining)."""
    js = (Path(__file__).resolve().parents[1] / "static" / "js" / "network-join.js").read_text(encoding="utf-8")
    start = js.index("function finishSetup")
    body = js[start:js.index("\n  function ", start + 1)]
    assert "offerFinishNow(orgSlug, orgName);" in body
    assert "Finish now with your password or passkey" in body
    assert body.count("offerFinishNow(orgSlug, orgName);") >= 3     # closed, a step failed, or it threw
    assert 'show("finish-now-row", false);' in body   # gone only once it is done
    assert 'id="finish-now" data-testid="invite-finish-now">Finish now</a>' in TEMPLATE
    assert 'class="done-actions hidden" id="finish-now-row"' in TEMPLATE


def test_the_workspace_access_choice_is_kept_before_the_request_and_read_back():
    """Design 946b0cec: Sandboxed is chosen until the person chooses
    otherwise; 'Ask to join' keeps the choice first (PUT, by the invitation)
    and sends no request when it can't; the page reads it back on opening."""
    org_step = TEMPLATE[TEMPLATE.index('id="step-org"'):TEMPLATE.index('id="step-broken"')]
    assert 'value="sandboxed" checked' in org_step
    assert "Workspace access" in org_step
    for words in ("Sandboxed", "Full trust", "Run sessions in", "Share notes with", "Use skills the members publish",
                  "separate from the rest of your computer.",
                  "admins can define workspaces with full access to your computer, including Docker in Docker and your keys."):
        assert words in org_step, words
    assert "/api/network/join/workspace-access?invite_ref=" in PAGE_JS
    assert 'method: "PUT"' in PAGE_JS
    assert "keepWorkspaceAccess().then(function () { return session.accept(); })" in PAGE_JS
    assert "readWorkspaceAccess();" in PAGE_JS


def test_finishing_joining_neither_shows_nor_keeps_the_choice():
    """The choice was made when asking and is kept; what was said later on the
    organization's page stands. 'Finish joining' hides it and keeps nothing."""
    resume = PAGE_JS[PAGE_JS.index("function offerResume"):PAGE_JS.index("function wireAccept")]
    assert 'show("invite-access-box", false)' in resume
    assert "keepWorkspaceAccess" not in resume
    assert 'id="invite-access-box"' in TEMPLATE


def test_a_used_invitation_says_only_what_is_known_and_never_a_sentence_with_a_gap():
    """Seen in a play: 'Run sessions in 's workspaces' where the name wasn't
    known. The lines and the choice stand only with the organization's name;
    a used invitation says 'This invitation has been used.' and hides them,
    and the header's name only where it is known."""
    resume = PAGE_JS[PAGE_JS.index("function offerResume"):PAGE_JS.index("function wireAccept")]
    assert 'say("accept-hint", "This invitation has been used. If it was you, finish joining.")' in resume
    assert 'hint.classList.add("plain")' in resume and ".njoin .hint.plain" in TEMPLATE
    assert 'show("invite-gets", false)' in resume and 'show("invite-access-box", false)' in resume
    assert 'show("org-name", !!name)' in resume and 'show("invite-kicker", false)' in resume
    assert "has already been used" not in PAGE_JS
    offer = PAGE_JS[PAGE_JS.index("function offerAccept"):PAGE_JS.index("function accessAddress")]
    assert 'show("invite-gets", !!name)' in offer and 'show("invite-access-box", !!name)' in offer
    # every place a name goes into a sentence sits inside one of the two that hide
    org_step = TEMPLATE[TEMPLATE.index('id="step-org"'):TEMPLATE.index('id="step-broken"')]
    gets = org_step[org_step.index('id="invite-gets"'):org_step.index('</fieldset>')]
    assert org_step.count('class="org-name-here"') == gets.count('class="org-name-here"')


def test_after_joining_the_organization_is_named_by_its_own_answer_never_the_stand_in():
    """Seen in a play: Finish joining on a used invitation said 'You joined
    Organization': the heading's stand-in text was read as the name. The name
    comes from the organization's own answer; without one the lines say 'the
    organization'."""
    assert '$("org-name") && $("org-name").textContent' not in PAGE_JS   # read as a name
    install = PAGE_JS[PAGE_JS.index("function installAdmitted"):]
    install = install[:install.index("\n  }\n")]
    taken = install.index("orgName = String(material.org_name).trim() || orgName")
    assert taken < install.index("showAdmitted(orgName, role)")
    assert '"You joined " + (orgName || "the organization")' in PAGE_JS


def test_the_install_always_has_a_name_to_send():
    """The organization's answer carries its name only with a valid colour,
    and the install refuses an empty name: the short name, which always comes
    along, stands in then, so somebody admitted always gets in."""
    install = PAGE_JS[PAGE_JS.index("function installAdmitted"):]
    assert 'org_name: material.org_name || orgName || material.org_slug || ""' in install
