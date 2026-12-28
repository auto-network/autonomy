"""The machine card's Remote access control (bead auto-fnj20), driven through
the real page.js in node: what it says per status, which routes it calls
and how it names another fleet machine, and where it goes read-only.

Loads the real module and calls the real component; nothing here inspects
source text.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not on PATH"
)

_PAGE_JS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "page.js",
)

ORIGIN = "https://dashboard.dana-0123456789abcdef0123.serve.auto.network"
LIVE = {"mode": "autonomy", "origin": ORIGIN, "recorded": True, "certificate": "ok",
        "advertised": True, "gate": "up", "gateway_state": "healthy", "enrollment": "closed",
        "enrolled": 1, "gate_passkeys": [{"credential_id": "Y3JlZC0x", "created_at": "2026-09-27T10:00:00.000Z",
                                          "transports": ["internal"], "sign_count": 3}]}

_JS = r"""
const fs = require('fs');
global.window = { location: { host: process.env.HOST || 'localhost:8080' }, dispatchEvent() {} };
global.navigator = {};
eval(fs.readFileSync(process.env.PAGE_JS, 'utf8'));
const scenario = JSON.parse(process.env.SCENARIO);
const calls = [];
global.fetch = async (url, init) => {
  calls.push({ url, method: (init && init.method) || 'GET', body: init && init.body ? JSON.parse(init.body) : null });
  const told = scenario.replies[url.split('?')[0]];
  const reply = Array.isArray(told) ? (told.length > 1 ? told.shift() : told[0]) : told || { ok: true, status: scenario.status };
  if (reply.throws) throw new TypeError(reply.throws);
  return { ok: reply.http !== false, status: reply.http === false ? 502 : 200, json: async () => reply };
};
(async () => {
  const c = remoteAccessControl(scenario.machine);
  const out = {};
  await c.refresh();
  out.after_refresh = {
    statusWord: c.statusWord(), tone: c.tone(), modeWord: c.modeWord(), live: c.live(),
    readOnly: c.readOnly, passkeys: c.passkeys.length, canEnrol: c.canEnrol(), canChooseMode: c.canChooseMode(),
    certWord: c.certWord(), routeWord: c.routeWord(), progress: c.showProgress() ? c.progress().map(r => r.mark + r.label) : null,
    label: c.passkeys.length ? c.passkeyLabel(c.passkeys[0]) : null, enrolment: c.enrolment, error: c.error,
  };
  for (const step of scenario.steps || []) {
    if (step === 'open') await c.openEnrolment();
    if (step === 'close') await c.closeEnrolment();
    if (step === 'revoke') { c.confirmRevoke = c.passkeys[0].credential_id; await c.revoke(c.passkeys[0]); }
    if (step === 'look') await c.refresh({ quiet: true });
    if (step === 'credentials') { window.AutonomyProfileSheet = { openCredentials() { out.credentials = (out.credentials || 0) + 1; } }; c.openCredentials(); }
    if (step.mode) {
      window.AutonomyRegistry = step.noRegistry ? undefined : { ensurePerson: async (o) => { calls.push({ asked: o.reason }); return step.yes !== false; } };
      c.nameAgainMs = [1, 1];
      c.startChoice(); if (scenario.machine.isLocalMachine) await new Promise((done) => setTimeout(done, 5)); c.draft = step.mode;
      if (step.ending) c.ending = step.ending;
      if (step.machine !== undefined) c.machineName = step.machine;
      if (step.domain !== undefined) c.domainName = step.domain;
      if (step.tailnet !== undefined) c.tailnetOrigin = step.tailnet;
      out.shown = c.addressShown(); out.names = c.firstAddress();
      await c.applyMode();
      if (scenario.machine.isLocalMachine) await c.refresh({ quiet: true });      // the next look, as every five seconds
    }
  }
  out.after_steps = { enrolment: c.enrolment, passkeys: c.passkeys.length, error: c.error, choosing: c.choosing, revokeError: c.revokeError, asked: c.confirmRevoke, choiceError: c.choiceError, busy: c.busy };
  out.calls = calls;
  console.log(JSON.stringify(out));
})();
"""


def _run(scenario: dict, host: str = "localhost:8080") -> dict:
    result = subprocess.run(
        ["node", "-e", _JS],
        env={**os.environ, "PAGE_JS": _PAGE_JS, "SCENARIO": json.dumps(scenario), "HOST": host},
        capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


LOCAL = {"isLocalMachine": True, "machinePublicKey": "aa" * 32, "entryId": "entry-local"}
PEER = {"isLocalMachine": False, "machinePublicKey": "bb" * 32, "entryId": "entry-sjc"}


def test_a_live_relay_address_with_a_passkey_reads_reachable():
    out = _run({"machine": LOCAL, "status": LIVE, "replies": {}})
    r = out["after_refresh"]
    assert r["statusWord"] == "Reachable" and r["tone"] == "good" and r["live"] is True
    assert r["modeWord"] == "Autonomy Network" and r["certWord"] == "Issued" and r["routeWord"] == "Live"
    assert r["passkeys"] == 1 and r["label"] == "Device passkey"
    assert r["canEnrol"] is True and r["canChooseMode"] is True and r["readOnly"] is False
    assert r["progress"] is None and r["enrolment"] is None


@pytest.mark.parametrize("status, word, tone, progress", [
    ({**LIVE, "gate_passkeys": [], "enrolled": 0}, "Reachable · no passkey", "warn", None),
    ({**LIVE, "certificate": "retrying", "advertised": False, "gate": "pending", "gateway_state": "loading",
      "gate_passkeys": [], "enrolled": 0, "enrollment": "open"},
     "Setting up", "warn", ["…Certificate (retrying)", "…Route on the relay", "…Passkey gate"]),
    ({**LIVE, "certificate": "failed", "certificate_detail": "rate limited", "advertised": False, "gate": "pending",
      "gateway_state": "stopped", "gate_passkeys": []}, "Certificate failed", "bad", None),
    ({"mode": "tailscale", "origin": "https://desktop.tail1234.ts.net:8080", "recorded": True,
      "origin_verified": True, "relay_publication": "paused", "relay_origin": ORIGIN}, "Tailscale", "", None),
    ({"mode": "local", "origin": "http://localhost:80", "recorded": True}, "Local only", "", None),
    ({"mode": None, "origin": None, "recorded": False}, "Not set", "", None),
])
def test_every_status_has_its_words(status, word, tone, progress):
    r = _run({"machine": LOCAL, "status": status, "replies": {}})["after_refresh"]
    assert (r["statusWord"], r["tone"], r["progress"]) == (word, tone, progress)


def test_an_open_enrollment_link_in_the_status_is_shown_and_survives_a_reload():
    status = {**LIVE, "enrollment": "open", "enrollment_url": ORIGIN + "/oauth2/enroll?token=abc",
              "enrollment_expires_at": 4_000_000_000}
    r = _run({"machine": LOCAL, "status": status, "replies": {}})["after_refresh"]
    assert r["enrolment"] == {"url": ORIGIN + "/oauth2/enroll?token=abc", "expires_at": 4_000_000_000}
    assert r["canEnrol"] is False   # the link is already there; Close enrolment is offered instead


def test_actions_call_the_routes_and_a_reopen_shows_the_new_link():
    out = _run({"machine": LOCAL, "status": LIVE, "replies": {
        "/api/network/remote-access/enrollment/open": {"ok": True, "enrollment_url": ORIGIN + "/oauth2/enroll?token=new", "expires_at": 4_000_000_000},
        "/api/network/remote-access/enrollment/close": {"ok": True},
        "/api/network/remote-access/gate/passkeys/Y3JlZC0x": {"ok": True, "enrolled": 0},
    }, "steps": ["open", "revoke", "close"]})
    methods = [(c["method"], c["url"]) for c in out["calls"] if "status" not in c["url"]]
    assert methods == [
        ("POST", "/api/network/remote-access/enrollment/open"),
        ("DELETE", "/api/network/remote-access/gate/passkeys/Y3JlZC0x"),
        ("POST", "/api/network/remote-access/enrollment/close"),
    ]
    assert out["after_steps"]["enrolment"] is None and out["after_steps"]["error"] is None
    # The open reply's link was shown before the close.
    opened = [c for c in out["calls"] if c["url"].endswith("/open")]
    assert opened and opened[0]["body"] == {}


def test_another_fleet_machine_is_named_on_every_call_and_cannot_switch_mode():
    out = _run({"machine": PEER, "status": {**LIVE, "gate_passkeys": []}, "replies": {
        "/api/network/remote-access/enrollment/open": {"ok": True, "enrollment_url": ORIGIN + "/oauth2/enroll?token=peer", "expires_at": None},
    }, "steps": ["open", {"mode": "local"}]})
    r = out["after_refresh"]
    assert r["canChooseMode"] is False and r["canEnrol"] is True
    status_call, open_call = out["calls"][0], out["calls"][1]
    assert status_call["url"] == "/api/network/remote-access/status?machine=" + "bb" * 32
    assert open_call["body"] == {"machine": "bb" * 32}
    assert out["after_steps"]["enrolment"]["url"].endswith("token=peer")
    # applyMode on a peer is a no-op: no publish call was made.
    assert not any(c["url"].endswith("/publish") for c in out["calls"])


PUBLISH, CHECK = "/api/network/remote-access/publish", "/api/network/remote-access/label/check"
NAME = "/api/network/remote-access/name"
PROPOSED = {"state": "not_asked", "domains": ["serve.example.net", "home.example.org"], "suggested": "maya-chen", "mine": None}
FREE = {"state": "free"}
READY = {**PROPOSED, "state": "ready", "suggested": ""}
FIRST = "name=maya-chen&domain=serve.example.net"
AT_HOME = {"mode": "local", "origin": "http://localhost", "recorded": True, "bound_label": None, "default_machine": "studio",
           "tailnet_origin": "https://studio.tail1234.ts.net",
           "address": {"app": "dashboard", "default_slug": "maya", "suffix": "4f1c", "zone": "serve.example.net"}}


def _change(status, *steps, **replies):
    out = _run({"machine": LOCAL, "status": {**AT_HOME, **status}, "replies": {NAME: [PROPOSED, {"state": "not_asked"}, READY, FREE], **replies}, "steps": list(steps)})
    return out, [c for c in out["calls"] if "asked" in c or "label/check" in c["url"] or "/name?" in c["url"] or c["url"].endswith("/publish")]


def test_from_this_computer_only_to_the_network_the_question_comes_before_the_address():
    out, calls = _change({}, {"mode": "autonomy"}, **{PUBLISH: {"ok": True}, CHECK: {"ok": True}})
    assert out["names"] is True and out["shown"] == "studio.maya-chen.serve.example.net", "no letters and digits"
    assert [c.get("asked") or c["url"].split("?")[-1] for c in calls] == ["for=maya", "app_label=studio", FIRST, "reach", "for=", FIRST, PUBLISH]
    assert calls[-1]["body"] == {"mode": "autonomy", "app_label": "studio", "name": "maya-chen", "domain": "serve.example.net"}
    assert out["after_steps"]["choosing"] is False and out["after_steps"]["choiceError"] == ""


def test_a_no_or_a_name_that_cannot_be_had_changes_nothing_and_can_be_tried_again():
    for step, replies, said, asked in (
            ({"mode": "autonomy", "yes": False}, {}, "", 1), ({"mode": "autonomy", "noRegistry": True}, {}, "Reload it", 0),
            ({"mode": "autonomy", "domain": ""}, {}, "Choose an account name first.", 0),
            ({"mode": "autonomy", "domain": "maya"}, {NAME: [PROPOSED, {"state": "refused", "reason": "short"}]}, "at least six", 0),
            ({"mode": "autonomy"}, {NAME: [PROPOSED, {"state": "not_asked"}, READY, {"state": "taken"}]}, "taken", 1),
            ({"mode": "autonomy"}, {NAME: [PROPOSED, {"state": "not_asked"}, READY, {"state": "unknown"}]}, "check names right now", 1),
            ({"mode": "autonomy", "machine": "my mac"}, {CHECK: {"ok": True, "app_label": {"ok": False}}}, "Use letters, digits", 0)):
        out, calls = _change({}, step, **replies)
        assert not any(c.get("url") == PUBLISH for c in calls) and sum("asked" in c for c in calls) == asked, step
        after = out["after_steps"]
        assert said in after["choiceError"] and after["choosing"] is True and after["busy"] is None, step
    out, calls = _change({}, {"mode": "autonomy"}, **{PUBLISH: {"http": False, "ok": False, "error": "name_taken"}})
    assert out["after_steps"]["choiceError"].startswith("Somebody took that account name") and out["after_steps"]["choosing"] is True
    # No code of ours and no words of the browser's are shown.
    for reply, says in (({"http": False, "ok": False, "error": "reservation_conflict"}, "That didn’t work. Try again."), ({"throws": "Failed to fetch"}, "didn’t answer just now")):
        out, _calls = _change({}, {"mode": "autonomy"}, **{PUBLISH: reply})
        assert says in out["after_steps"]["choiceError"] and out["after_steps"]["busy"] is None


def test_an_address_they_had_comes_back_without_names_to_choose():
    out, calls = _change({"relay_publication": "paused", "relay_origin": ORIGIN}, {"mode": "autonomy"}, **{PUBLISH: {"ok": True}})
    assert out["names"] is False and calls == [{"asked": "reach"}, {"url": PUBLISH, "method": "POST", "body": {"mode": "autonomy"}}]
    out, calls = _change({"bound_label": "maya"}, {"mode": "autonomy"}, **{PUBLISH: {"ok": True}, CHECK: {"ok": True}})
    assert out["shown"] == "studio.maya-4f1c.serve.example.net" and not any("/name?" in c.get("url", "") for c in calls)
    assert calls[-1]["body"] == {"mode": "autonomy", "app_label": "studio"}, "a domain is never chosen twice"


def test_another_ending_goes_along_and_a_name_they_have_is_theirs():
    out, calls = _change({}, {"mode": "autonomy", "ending": "home.example.org"}, **{PUBLISH: {"ok": True}, CHECK: {"ok": True}})
    assert out["shown"] == "studio.maya-chen.home.example.org" and calls[-2]["url"].endswith("name=maya-chen&domain=home.example.org")
    assert calls[-1]["body"] == {"mode": "autonomy", "app_label": "studio", "name": "maya-chen", "domain": "home.example.org"}
    out, calls = _change({}, {"mode": "autonomy"}, **{PUBLISH: {"ok": True}, NAME: [{**PROPOSED, "state": "ready", "mine": "boat-lore", "domains": ["home.example.org", "serve.example.net"]}, {"state": "yours"},
                                                                            {**READY, "mine": "boat-lore", "domains": ["home.example.org", "serve.example.net"]}, {"state": "yours"}]})
    assert (calls[-1]["body"]["name"], calls[-1]["body"]["domain"]) == ("boat-lore", "home.example.org"), "under the ending theirs has"
    fewer = {**READY, "domains": ["serve.example.net"]}
    out, calls = _change({}, {"mode": "autonomy", "ending": "home.example.org"}, **{PUBLISH: {"ok": True}, NAME: [PROPOSED, {"state": "not_asked"}, fewer]})
    assert out["after_steps"]["choiceError"] == "That ending can’t be had here. Choose another." and not any(c.get("url") == PUBLISH for c in calls)


def test_an_address_that_never_came_can_be_asked_for_again_and_a_live_one_is_left_alone():
    """Written down before anybody was registered: the question comes now, and the same address."""
    never = {"mode": "autonomy", "origin": ORIGIN, "advertised": False, "gate": "pending", "certificate": "pending"}
    out, calls = _change(never, {"mode": "autonomy"}, **{PUBLISH: {"ok": True}})
    assert out["names"] is False and calls == [{"asked": "reach"}, {"url": PUBLISH, "method": "POST", "body": {"mode": "autonomy"}}]
    out, calls = _change(LIVE, {"mode": "autonomy"})
    assert calls == [] and out["after_steps"]["choosing"] is False


def test_the_tailnet_gets_its_address_and_what_is_wrong_with_it_stays_said():
    out, calls = _change({}, {"mode": "tailscale"}, **{PUBLISH: {"ok": True}})
    assert calls[1:] == [{"url": PUBLISH, "method": "POST", "body": {"mode": "tailscale", "origin": "https://studio.tail1234.ts.net"}}]
    for code, says in (("origin_invalid", "ends in .ts.net"), ("origin_not_this_node", "isn’t this computer’s"), ("origin_required", "Type this computer’s")):
        out, _calls = _change({}, {"mode": "tailscale", "tailnet": "http://x"}, **{PUBLISH: {"http": False, "ok": False, "error": code}})
        assert says in out["after_steps"]["choiceError"] and out["after_steps"]["error"] is None


def test_viewed_at_the_relay_address_itself_the_control_is_read_only():
    r = _run({"machine": LOCAL, "status": LIVE, "replies": {}},
             host=ORIGIN.removeprefix("https://"))["after_refresh"]
    assert r["readOnly"] is True and r["canEnrol"] is False and r["canChooseMode"] is False
    assert r["statusWord"] == "Reachable" and r["passkeys"] == 1


def test_a_refused_action_is_reported_and_the_link_is_not_invented():
    out = _run({"machine": PEER, "status": LIVE, "replies": {
        "/api/network/remote-access/enrollment/open": {"ok": False, "error": "personal-connector-unavailable", "http": False},
    }, "steps": ["open"]})
    assert out["after_steps"]["error"] == "personal-connector-unavailable"
    assert out["after_steps"]["enrolment"] is None


def test_a_passkey_that_was_not_removed_says_so_beside_it_until_it_is():
    path = "/api/network/remote-access/gate/passkeys/Y3JlZC0x"
    failed = {"ok": False, "error": "passkey_not_removed", "http": False}
    out = _run({"machine": LOCAL, "status": LIVE, "replies": {path: failed}, "steps": ["revoke", "look"]})["after_steps"]
    assert out["revokeError"] == "That didn\u2019t work. The passkey is still on the list; try again."
    assert out["asked"] == "Y3JlZC0x" and out["passkeys"] == 1          # also after the next look
    done = _run({"machine": LOCAL, "status": LIVE, "replies": {path: {"ok": True, "enrolled": 0}}, "steps": ["revoke"]})["after_steps"]
    assert done["revokeError"] == "" and done["asked"] is None


def test_a_passkey_from_the_set_up_is_removed_in_credentials():
    # The identity's passkey opens the gate too, but has no Revoke here: its
    # row opens the profile's Credentials, where removing it ends the gate's
    # sessions as Revoke does. Nothing is called at the gate from this page.
    status = {**LIVE, "gate_passkeys": [{"credential_id": "aWQtMQ", "created_at": None, "transports": ["internal"],
                                         "sign_count": 1, "source": "identity"}]}
    out = _run({"machine": LOCAL, "status": status, "replies": {}, "steps": ["credentials"]})
    assert out["credentials"] == 1
    assert [c for c in out["calls"] if c["method"] == "DELETE"] == []
