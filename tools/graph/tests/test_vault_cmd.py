"""The `graph vault` verb layer dispatches correctly across the two tiers."""

from __future__ import annotations

import argparse

import pytest

from tools.graph.client import _translate_http_error
from tools.graph import vault_cmd
from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID as ORG_AUDITED,
    VAULT_AUDITED_SET_ID as AUDITED,
    VAULT_SECURED_SET_ID as SECURED,
)


class FakeMember:
    def __init__(self, key, payload=None, vault_error=None, sealed=None, vault_access=None):
        self.key = key
        self.vault_access = vault_access
        self.id = "id-" + key
        self.payload = payload
        self.vault_error = vault_error
        self.sealed_content_key = sealed


class FakeMembers:
    def __init__(self, members):
        self.members = members


class FakeClient:
    def __init__(self, sets=None):
        self.sets = sets or {}
        self.sealed = []
        self.added = []
        self.org_sealed = []
        self.removed = []

    def read_set(self, set_id, *, org=None, peers=None, key_equals=None):
        return FakeMembers([m for m in self.sets.get(set_id, [])
                            if key_equals is None or m.key == key_equals])

    def seal_personal_setting(self, key, value, *, policy_class_id, org=None):
        self.sealed.append((key, value, policy_class_id, org))
        return "sid-secured-0"

    def add_setting(self, set_id, rev, key, payload, *, org=None, **kw):
        self.added.append((set_id, key, payload, org))
        return "sid-audited-0"

    def seal_org_setting(self, name, value, *, tier, to=None, org):
        self.org_sealed.append((name, value, tier, to, org))
        return "sid-org-0"

    def remove_vault_credential(self, set_id, name, *, org):
        self.removed.append((set_id, name, org))


def _args(**kw):
    d = dict(
        name="k", org=None, tier="secured", audience=None, retier=False,
        secret_file=None, secret_fd=None, secret_prompt=False, wait=0,
    )
    d.update(kw)
    return argparse.Namespace(**d)


def _use(monkeypatch, client, secret=b"S"):
    monkeypatch.setattr(vault_cmd, "get_client", lambda: client)
    monkeypatch.setattr(vault_cmd, "_read_secret_bytes", lambda a: bytearray(secret))


def test_seal_secured_uses_the_personal_seal_seam(monkeypatch):
    c = FakeClient()
    _use(monkeypatch, c, b"ghp_x")
    vault_cmd.cmd_vault_seal(_args(name="gh.token", tier="secured"))
    assert c.sealed == [("gh.token", "ghp_x", "personal-root", None)]
    assert not c.added


def test_seal_secured_with_an_org_seals_into_the_organization_set(monkeypatch):
    """auto-r2lpw.10: `--org SLUG --tier secured [--to GROUP]` reaches the
    org-seal route, which seals into the organization's own secured set."""
    c = FakeClient()
    _use(monkeypatch, c, b"ghp_x")
    vault_cmd.cmd_vault_seal(_args(name="scale.ssh", tier="secured", org="anchore",
                                   audience="ScaleHarness"))
    vault_cmd.cmd_vault_seal(_args(name="b", tier="secured", org=vault_cmd._ORG_SENTINEL))
    assert c.org_sealed == [("scale.ssh", "ghp_x", "secured", "ScaleHarness", "anchore"),
                            ("b", "ghp_x", "secured", None, vault_cmd.CALLER_ORG)]
    assert c.sealed == []


def test_seal_audited_with_an_org_may_name_a_group(monkeypatch):
    c = FakeClient()
    _use(monkeypatch, c, b"tok")
    vault_cmd.cmd_vault_seal(_args(name="ghcr", tier="audited", org="autonomy", audience="release"))
    assert c.org_sealed == [("ghcr", "tok", "audited", "release", "autonomy")]


def test_seal_surfaces_a_server_refusal_as_a_clean_error(monkeypatch, capsys):
    # A server that refuses a mis-scoped seal (non-2xx) must fail LOUDLY at the
    # CLI: a clean stderr message and a non-zero exit, never an uncaught
    # traceback nor a reported success.
    class Refusing(FakeClient):
        def seal_org_setting(self, name, value, *, tier, to=None, org):
            raise RuntimeError(
                "cannot seal into organization 'anchore' from an unscoped or "
                "host session"
            )

    c = Refusing()
    _use(monkeypatch, c, b"S")
    with pytest.raises(SystemExit) as exc:
        vault_cmd.cmd_vault_seal(_args(name="k", tier="secured", org="anchore"))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "cannot seal into organization 'anchore'" in err
    assert "✓" not in err


def test_seal_audited_uses_add_setting_to_the_audited_set(monkeypatch):
    c = FakeClient()
    _use(monkeypatch, c, b"ghp_x")
    vault_cmd.cmd_vault_seal(_args(name="gh.token", tier="audited"))
    assert c.added and c.added[0][0] == AUDITED
    assert c.added[0][2] == {"value": "ghp_x"}
    assert not c.sealed


def test_to_on_audited_is_an_error(monkeypatch):
    c = FakeClient()
    _use(monkeypatch, c)
    with pytest.raises(SystemExit):
        vault_cmd.cmd_vault_seal(_args(name="k", tier="audited", audience="cls"))
    assert not c.added and not c.sealed


def test_an_explicit_org_prefix_in_the_name_is_an_error(monkeypatch):
    c = FakeClient()
    _use(monkeypatch, c)
    with pytest.raises(SystemExit):
        vault_cmd.cmd_vault_seal(_args(name="anchore:k"))


def test_tier_is_immutable_per_name_without_retier(monkeypatch):
    c = FakeClient({AUDITED: [FakeMember("k")]})
    _use(monkeypatch, c)
    with pytest.raises(SystemExit):
        vault_cmd.cmd_vault_seal(_args(name="k", tier="secured"))
    assert not c.sealed and not c.removed


def test_retier_removes_from_the_other_tier_then_seals(monkeypatch):
    c = FakeClient({AUDITED: [FakeMember("k")]})
    _use(monkeypatch, c, b"S")
    vault_cmd.cmd_vault_seal(_args(name="k", tier="secured", retier=True))
    assert c.removed == [(AUDITED, "k", "personal")]
    assert c.sealed and c.sealed[0][0] == "k"


def test_remove_locates_the_tier_and_removes(monkeypatch):
    c = FakeClient({AUDITED: [FakeMember("k")]})
    _use(monkeypatch, c)
    vault_cmd.cmd_vault_remove(_args(name="k"))
    assert c.removed == [(AUDITED, "k", "personal")]


def test_secured_read_returns_a_pending_receipt_without_hanging(monkeypatch, capsys):
    c = FakeClient({SECURED: [FakeMember("gh.token", sealed={"x": 1})]})
    seen = {}

    def request_vault_open(set_id, name, *, org, wait_seconds, ttl_seconds=0):
        seen.update(set_id=set_id, name=name, org=org, wait_seconds=wait_seconds)
        return {"pending": True, "approval_id": "open-7", "name": name,
                "path": f"/run/secrets/{name}"}

    c.request_vault_open = request_vault_open
    monkeypatch.setattr(vault_cmd, "get_client", lambda: c)
    vault_cmd.cmd_vault_read(_args(name="gh.token", tier="secured", wait=0))
    out = capsys.readouterr().out
    # Default read is non-blocking: wait_seconds 0 → pending, and it announces
    # the approval id + the eventual path, never the value.
    assert seen["wait_seconds"] == 0
    assert seen["set_id"] == SECURED
    assert "pending" in out.lower()
    assert "open-7" in out
    assert "/run/secrets/gh.token" in out


def test_list_shows_names_and_tiers_never_values(monkeypatch, capsys):
    c = FakeClient({
        SECURED: [FakeMember("a")],
        AUDITED: [FakeMember("b", payload={"value": "SECRET"})],
    })
    _use(monkeypatch, c)
    vault_cmd.cmd_vault_list(_args())
    out = capsys.readouterr().out
    assert "a" in out and "b" in out
    assert "secured" in out and "audited" in out
    assert "SECRET" not in out


def test_list_shows_each_entrys_access(monkeypatch, capsys):
    _use(monkeypatch, FakeClient({AUDITED: [FakeMember("b", vault_access="dashboard")]}))
    vault_cmd.cmd_vault_list(_args())
    assert "dashboard" in capsys.readouterr().out


def test_access_parses_name_value_and_scope():
    parser = argparse.ArgumentParser()
    vault_cmd.attach_vault_subparser(parser.add_subparsers())
    args = parser.parse_args(["vault", "access", "gh.token", "session", "--org", "acme"])
    assert (args.name, args.access, args.org) == ("gh.token", "session", "acme")
    with pytest.raises(SystemExit):
        parser.parse_args(["vault", "access", "gh.token", "everyone"])


# ---- 2026-09-07: half-wired verbs found by the BlindHash hand-off ----------

def test_access_sends_name_access_and_org_to_the_dashboard(monkeypatch, capsys):
    """cmd_vault_access goes through the real HttpClient: the request it builds
    names the secret in the route, carries {access}, and scopes it to the org."""
    from tools.graph.client import HttpClient

    client = HttpClient("https://dashboard.test")
    sent = []

    def transport(method, path, *, body=None, headers=None, **kw):
        sent.append((method, path, body, dict(headers or {})))
        return {"pending": True, "approval_id": "ap-1"}

    monkeypatch.setattr(client, "_request", transport)
    monkeypatch.setattr(vault_cmd, "get_client", lambda: client)
    parser = argparse.ArgumentParser()
    vault_cmd.attach_vault_subparser(parser.add_subparsers())
    args = parser.parse_args(["vault", "access", "github.token", "dashboard", "--org", "anchore"])
    args.func(args)
    [(method, path, body, headers)] = sent
    assert (method, path, body) == ("POST", "/api/vault/access/github.token", {"access": "dashboard"})
    assert "anchore" in headers.values()
    out = capsys.readouterr().out
    assert "ap-1" in out
    assert "Changing who can read github.token to dashboard" in out
    assert "is sealed" not in out and "to store it" not in out


def test_find_member_matches_the_bearer_prefixed_key():
    """`graph vault list` shows `<org>:name`; read/remove/seal must address it
    by the bare name (the server already scoped the listing)."""
    c = FakeClient({AUDITED: [FakeMember("blindhash:dnsmadeeasy.api-key")]})
    set_id, member = vault_cmd._find_member(c, "dnsmadeeasy.api-key", "personal")
    assert set_id == AUDITED and member.key == "blindhash:dnsmadeeasy.api-key"
    assert vault_cmd._find_member(c, "api-key", "personal") == (None, None)  # no suffix matching


def test_audited_read_over_http_delivers_a_path_never_the_value(monkeypatch, capsys):
    member = FakeMember("autonomy:openrouter.api-key")
    member.payload = {"value": "sk-secret"}
    c = FakeClient({AUDITED: [member]})
    calls = []
    c.deliver_vault_credential = lambda set_id, name, *, org, ttl_seconds=0, **_k: (
        calls.append((set_id, name, org)) or {"delivery": "session-ramfs", "path": f"/run/secrets/{name}"}
    )
    _use(monkeypatch, c)
    vault_cmd.cmd_vault_read(_args(name="openrouter.api-key", org=vault_cmd._ORG_SENTINEL))
    out = capsys.readouterr()
    assert out.out.strip() == "/run/secrets/openrouter.api-key"
    assert "sk-secret" not in out.out + out.err
    assert calls == [(AUDITED, "openrouter.api-key", vault_cmd.CALLER_ORG)]


def test_audited_read_in_process_prints_inline_only_when_no_client_delivery_exists(monkeypatch, capsys):
    member = FakeMember("openrouter.api-key")
    member.payload = {"value": "sk-secret"}
    c = FakeClient({AUDITED: [member]})  # no deliver/open: direct-host mode
    _use(monkeypatch, c)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    vault_cmd.cmd_vault_read(_args(name="openrouter.api-key"))
    assert capsys.readouterr().out.strip() == "sk-secret"


def test_an_in_process_read_prints_nothing_when_stdout_is_not_a_terminal(monkeypatch, capsys):
    """Operator decision B: the in-process value goes to the operator's own
    terminal only, never into a pipe or a transcript."""
    member = FakeMember("openrouter.api-key")
    member.payload = {"value": "sk-secret"}
    _use(monkeypatch, FakeClient({AUDITED: [member]}))
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    with pytest.raises(SystemExit):
        vault_cmd.cmd_vault_read(_args(name="openrouter.api-key"))
    out = capsys.readouterr()
    assert "sk-secret" not in out.out + out.err


def test_share_sends_no_org_header_by_default_and_the_slug_when_named(monkeypatch, capsys):
    calls = []
    c = FakeClient()
    c.share_vault_credential = lambda set_id, name, *, to_org, org, replace=False: (
        calls.append((set_id, name, to_org, org, replace)) or
        {"from_key": "blindhash:" + name, "to_key": to_org + ":" + name, "setting_id": "s1"}
    )
    _use(monkeypatch, c)
    vault_cmd.cmd_vault_share(_args(name="dnsmadeeasy.api-key", to_org="autonomy", replace=False, org=None))
    vault_cmd.cmd_vault_share(_args(name="dnsmadeeasy.api-key", to_org="autonomy", replace=True, org="blindhash"))
    assert calls[0] == (AUDITED, "dnsmadeeasy.api-key", "autonomy", None, False)
    assert calls[1][3] == "blindhash" and calls[1][4] is True
    out = capsys.readouterr().out
    assert "blindhash:dnsmadeeasy.api-key → autonomy:dnsmadeeasy.api-key" in out


# ---- 2026-10-23: an unscoped read searches the org vault, then personal ------

class ScopedClient(FakeClient):
    """Serves a different store per org, as the server does."""

    def __init__(self, stores):
        super().__init__()
        self.stores = stores
        self.opened = []

    def read_set(self, set_id, *, org=None, peers=None):
        return FakeMembers(self.stores.get(org, {}).get(set_id, []))

    def request_vault_open(self, set_id, name, *, org, wait_seconds=0, ttl_seconds=0):
        self.opened.append((set_id, name, org))
        return {"path": f"/run/secrets/{name}"}


def test_unscoped_read_prefers_the_org_vault(monkeypatch, capsys):
    c = ScopedClient({
        vault_cmd.CALLER_ORG: {SECURED: [FakeMember("blindhash:k", sealed={})]},
        "personal": {SECURED: [FakeMember("k", sealed={})]},
    })
    _use(monkeypatch, c)
    vault_cmd.cmd_vault_read(_args(name="k", org=vault_cmd._UNSCOPED))
    assert c.opened == [(SECURED, "k", vault_cmd.CALLER_ORG)]
    assert capsys.readouterr().out.strip() == "/run/secrets/k"


def test_unscoped_read_falls_back_to_the_personal_vault(monkeypatch):
    c = ScopedClient({"personal": {SECURED: [FakeMember("k", sealed={})]}})
    _use(monkeypatch, c)
    vault_cmd.cmd_vault_read(_args(name="k", org=vault_cmd._UNSCOPED))
    assert c.opened == [(SECURED, "k", "personal")]


def test_explicit_personal_read_does_not_search_the_org_vault(monkeypatch, capsys):
    c = ScopedClient({
        vault_cmd.CALLER_ORG: {SECURED: [FakeMember("blindhash:k", sealed={})]},
    })
    _use(monkeypatch, c)
    with pytest.raises(SystemExit):
        vault_cmd.cmd_vault_read(_args(name="k", org=None))
    assert c.opened == []
    assert "in your personal vault" in capsys.readouterr().err


def test_unscoped_miss_names_both_vaults(monkeypatch, capsys):
    client = ScopedClient({})

    def refused(*_a, **_kw):
        raise _translate_http_error(400, {"error": "invalid_request"})
    monkeypatch.setattr(client, "request_vault_open", refused, raising=False)
    _use(monkeypatch, client)
    with pytest.raises(SystemExit):
        vault_cmd.cmd_vault_read(_args(name="k", org=vault_cmd._UNSCOPED))
    assert "this organization's vault or your personal vault" in capsys.readouterr().err


def test_read_parser_defaults_to_unscoped_and_flags_narrow_it():
    parser = argparse.ArgumentParser()
    vault_cmd.attach_vault_subparser(parser.add_subparsers())
    assert parser.parse_args(["vault", "read", "k"]).org is vault_cmd._UNSCOPED
    assert parser.parse_args(["vault", "read", "k", "--personal"]).org is None
    assert parser.parse_args(["vault", "read", "k", "--org"]).org is vault_cmd._ORG_SENTINEL
    # Every other verb keeps the personal default.
    assert parser.parse_args(["vault", "list"]).org is None


def test_request_without_a_description_names_a_registry_definition(monkeypatch, capsys):
    """auto-9ynrc.1: a defined name needs no --description or --tier; the
    dashboard supplies both from the organization's definition."""
    c = FakeClient()
    seen = {}

    def request_vault_seal(name, *, tier, description, org, replace, wait_seconds):
        seen.update(name=name, tier=tier, description=description, org=org)
        return {"pending": True, "approval_id": "seal-1", "name": name, "tier": tier}

    c.request_vault_seal = request_vault_seal
    monkeypatch.setattr(vault_cmd, "get_client", lambda: c)
    vault_cmd.cmd_vault_request(_args(
        name="github.token.fork", tier=None, description=None, replace=False,
    ))
    assert seen["description"] is None and seen["tier"] is None
    out = capsys.readouterr().out
    assert "seal-1" in out and "(None)" not in out


def test_client_request_body_names_the_definition_or_the_description(monkeypatch):
    from tools.graph import client as client_module

    bodies = []

    def fake_request(self, method, path, *, body=None, **kw):
        bodies.append(body)
        return {"id": "central-seal-1"}

    monkeypatch.setattr(client_module.HttpClient, "_request", fake_request, raising=False)
    gc = client_module.HttpClient.__new__(client_module.HttpClient)
    gc.request_vault_seal("github.token.fork", tier=None, description=None, org="personal")
    gc.request_vault_seal("x.token", tier="audited", description="why", org="personal")
    assert bodies[0]["request"] == {"definition": "github.token.fork", "replace": False}
    assert bodies[1]["request"] == {
        "name": "x.token", "description": "why", "tier": "audited", "replace": False,
    }


# ---- auto-u0q28: every @vaulted set the registry declares ------------------

def test_read_and_list_cover_every_vaulted_set_in_the_registry(monkeypatch, capsys):
    """Rule 4: a name is located across every vaulted set, not just the two
    tier sets, and its read is a delivery of that set's row."""
    sets = vault_cmd._vaulted_sets()
    assert "autonomy.network.service-auth-secret" in sets
    assert "autonomy.vault.harness-credential" in sets
    assert "autonomy.org.harness.account" not in sets      # public, not vaulted
    c = FakeClient({"autonomy.network.service-auth-secret": [FakeMember("oidc.client")]})
    calls = []
    c.deliver_vault_credential = lambda set_id, name, *, org, ttl_seconds=0, **_k: (
        calls.append((set_id, name)) or {"path": f"/run/secrets/{name}"})
    _use(monkeypatch, c)
    vault_cmd.cmd_vault_list(_args())
    assert "oidc.client" in capsys.readouterr().out
    vault_cmd.cmd_vault_read(_args(name="oidc.client"))
    assert calls == [("autonomy.network.service-auth-secret", "oidc.client")]


def test_a_suffix_never_matches_a_key_in_a_set_without_the_org_namespace():
    c = FakeClient({"autonomy.vault.harness-credential": [FakeMember("claude:org-A")]})
    assert vault_cmd._find_member(c, "org-A", "personal") == (None, None)
    assert vault_cmd._find_member(c, "claude:org-A", "personal")[0] == \
        "autonomy.vault.harness-credential"


# ── auto-r2lpw.7: the organization's own audited set ─────────────────


def test_seal_audited_with_a_named_org_writes_the_organization_set(monkeypatch):
    c = FakeClient()
    _use(monkeypatch, c, b"tok")
    vault_cmd.cmd_vault_seal(_args(name="jira.token", tier="audited", org="anchore"))
    assert c.org_sealed == [("jira.token", "tok", "audited", None, "anchore")]


def test_seal_audited_with_a_bare_org_writes_the_organization_set(monkeypatch):
    c = FakeClient()
    _use(monkeypatch, c, b"tok")
    vault_cmd.cmd_vault_seal(_args(name="jira.token", tier="audited",
                                   org=vault_cmd._ORG_SENTINEL))
    assert c.org_sealed == [("jira.token", "tok", "audited", None, vault_cmd.CALLER_ORG)]


def test_find_member_searches_the_organization_set_first_whatever_the_set_order(monkeypatch):
    """Operator 2026-10-23: "Arguably it should search the org vault first!".
    The order is explicit, not an accident of how the set names sort."""
    org_row = FakeMember("jira.token")
    personal_row = FakeMember("anchore:jira.token")
    c = FakeClient({ORG_AUDITED: [org_row], AUDITED: [personal_row]})
    for order in ([AUDITED, ORG_AUDITED], [ORG_AUDITED, AUDITED]):
        monkeypatch.setattr(vault_cmd, "_vaulted_sets", lambda order=order: list(order))
        assert vault_cmd._find_member(c, "jira.token", "anchore") == (ORG_AUDITED, org_row)


def test_a_refused_request_over_http_is_a_name_nobody_holds(monkeypatch, capsys):
    """The real client against a dashboard that shows no secret and takes no
    request: the plain sentence, no traceback."""
    import http.server
    import threading

    from tools.graph.client import HttpClient

    asked = []

    class Dashboard(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            asked.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            body = b'{"error": "invalid_request"}'
            self.send_response(400)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Dashboard)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = HttpClient(f"http://127.0.0.1:{server.server_port}")
    client.read_set = lambda *a, **kw: FakeMembers([])
    client.org_audiences = lambda org: []
    _use(monkeypatch, client)
    try:
        with pytest.raises(SystemExit):
            vault_cmd.cmd_vault_read(_args(name="k", org="library"))
    finally:
        server.shutdown()
    assert asked == ["/api/approvals"]
    assert capsys.readouterr().err == "Error: no vault secret named 'k' in the --org vault\n"
