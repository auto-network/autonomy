"""graph software publish (auto-fz19l): the push to dev, the fan-out, --machine.

The push runs against a local bare repository standing in for GitHub; nothing
reaches the network."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from tools.dashboard import push_signed, remote_api, software_publish
from tools.dashboard.tests.test_push_signed import SESSION, World, commit, git
from tools.graph.commit_policy import AUTONOMY_PROFILE, expand_commit_policy_payload

SLUG = "auto-network/autonomy"
REVIEWER = "reviewer@fixture"


@pytest.fixture
def w(tmp_path, monkeypatch):
    """test_push_signed's World (a bare 'GitHub', a managed clone and the
    session's worktree), its origin auto-network/autonomy, under the
    autonomy.direct-master policy."""
    world = World(tmp_path, monkeypatch, slug=SLUG)
    world.policy = expand_commit_policy_payload({"profile": AUTONOMY_PROFILE})
    git(world.wt, "checkout", "-q", f"session/{SESSION}")
    from tools.disclosure import publish_marks

    world.marks = {"marks": {}, "reviewers": [REVIEWER]}
    monkeypatch.setattr(publish_marks, "local_reader", lambda: world.marks)
    return world


def _publish(w, sha, **kw):
    kw.setdefault("org_for", lambda s: "autonomy")
    kw.setdefault("token_for", w.token_for)
    kw.setdefault("deploy_token_for", w.deploy_token_for)
    kw.setdefault("policy_for", w.policy_for)
    return push_signed.publish(SESSION, "app", sha, worktrees_dir=w.worktrees, **kw)


def _ours(w, msg):
    return commit(w.wt, msg)


# ── The push ────────────────────────────────────────────────────────────────

def test_publish_pushes_the_commit_to_dev(w):
    sha = _ours(w, "a")
    result = _publish(w, sha)
    assert (result["pushed"], result["branch"], result["remote_sha_before"], result["remote_sha_after"]) == (
        True, "dev", None, sha)
    assert [c["sha"] for c in result["commits"]] == [sha]
    assert result["publication_marks_read"] == 0
    assert w.remote_sha("dev") == sha and w.remote_sha("main") == w.main0


def test_publish_pushes_with_the_dev_publish_token_not_the_owners(w):
    """The owner's mapped token is the read token; dev is pushed with the
    organization's github.dev-publish entry (deploy/GITHUB-BRANCH-PROTECTION.md)."""
    _publish(w, _ours(w, "a"))
    assert w.tokens_asked and all(t[0] == "deploy" for t in w.tokens_asked)
    assert ("deploy", "auto-network", "autonomy") in w.tokens_asked


def test_the_deploy_token_is_the_organizations_dev_publish_entry(monkeypatch):
    from agents.capabilities.github import service
    seen = []
    monkeypatch.setattr(service, "github_token_from_entry",
                        lambda credential, *, owner, org: seen.append((credential, owner, org)) or "t")
    assert push_signed._deploy_token("auto-network", org="autonomy") == "t"
    assert seen == [("autonomy:github.dev-publish", "auto-network", "autonomy")]


def test_two_publishes_of_unrelated_commits_both_apply(w):
    first = _ours(w, "a")
    _publish(w, first)
    git(w.wt, "reset", "-q", "--hard", w.main0)          # the session rebased
    second = _ours(w, "b")                               # does not descend from first
    result = _publish(w, second, replace=True, replace_by=REVIEWER)
    assert result["remote_sha_before"] == first and w.remote_sha("dev") == second


def test_a_commit_that_does_not_contain_dev_is_refused_unless_replacing(w):
    first = _ours(w, "a")
    _publish(w, first)
    git(w.wt, "reset", "-q", "--hard", w.main0)
    second = _ours(w, "b")
    with pytest.raises(push_signed.Refused, match="dev has moved on.*does not contain"):
        _publish(w, second)
    assert w.remote_sha("dev") == first


def test_an_older_commit_does_not_take_dev_back_unasked(w):
    first = _ours(w, "a")
    second = _ours(w, "b")
    _publish(w, second)
    with pytest.raises(push_signed.Refused, match="dev has moved on"):
        _publish(w, first)
    assert w.remote_sha("dev") == second


def test_a_dev_tip_this_copy_lacks_is_refused_and_says_to_fetch(w, tmp_path):
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(w.remote), str(other))
    elsewhere = commit(other, "elsewhere")
    git(other, "push", "-q", "origin", f"{elsewhere}:refs/heads/dev")
    with pytest.raises(push_signed.Refused, match="does not have yet.*fetch-origin"):
        _publish(w, _ours(w, "a"))
    assert w.remote_sha("dev") == elsewhere


def test_a_publish_seen_late_is_leased_against_github_not_the_clone(w, tmp_path):
    """Another machine published since this clone last saw dev: the lease is
    GitHub's tip, read just before the push, so this publish still applies."""
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(w.remote), str(other))
    elsewhere = commit(other, "elsewhere")
    git(other, "push", "-q", "origin", f"{elsewhere}:refs/heads/dev")
    sha = _ours(w, "a")
    assert _publish(w, sha, replace=True, replace_by=REVIEWER)["remote_sha_before"] == elsewhere
    assert w.remote_sha("dev") == sha


def test_a_policy_without_the_deploy_ref_refuses_and_pushes_nothing(w):
    w.policy = expand_commit_policy_payload({"profile": "local-review-branch"})
    sha = _ours(w, "a")
    with pytest.raises(push_signed.Refused, match="forbids pushing refs/heads/dev on auto-network/autonomy"):
        _publish(w, sha)
    assert w.remote_sha("dev") is None


def test_an_unknown_commit_is_refused(w):
    with pytest.raises(push_signed.Refused, match="no commit"):
        _publish(w, "0" * 40)
    with pytest.raises(push_signed.Refused):
        _publish(w, "--upload-pack=x")


def test_only_a_full_sha_on_the_sessions_own_branch_is_published(w):
    """Security review: rev-parse expressions and other sessions' work are refused."""
    git(w.wt, "checkout", "-q", "-b", "session/auto-other", w.main0)
    theirs = commit(w.wt, "theirs")
    git(w.wt, "checkout", "-q", f"session/{SESSION}")
    ours = _ours(w, "ours")
    for expression in ("refs/heads/session/auto-other", "session/auto-other", "HEAD", ours[:12]):
        with pytest.raises(push_signed.Refused, match="full 40-hex"):
            _publish(w, expression)
    with pytest.raises(push_signed.Refused, match=f"not on session/{SESSION}"):
        _publish(w, theirs)
    assert w.remote_sha("dev") is None
    assert _publish(w, ours)["remote_sha_after"] == ours


def test_only_auto_network_autonomy_is_published_to(tmp_path, monkeypatch):
    """Security review: the destination is pinned, whatever the clone's origin names."""
    w = World(tmp_path, monkeypatch)
    git(w.clone, "remote", "set-url", "origin", f"https://github.com/{SLUG}.git")
    sha = _ours(w, "a")
    with pytest.raises(push_signed.Refused, match="auto-network/autonomy only"):
        _publish(w, sha)
    with pytest.raises(push_signed.Refused, match="auto-network/autonomy only"):
        push_signed.publish_origin(SESSION, "app", clone=w.clone)
    assert w.remote_sha("dev") is None and w.network_calls() == []


# ── Every other push-signed outcome is unchanged under direct-master ───────

def test_direct_master_still_refuses_a_branch_push_before_any_credential(w):
    w.branch("feat", "one")
    with pytest.raises(push_signed.Refused, match="forbids pushing refs/heads/feat"):
        w.push("feat")
    assert w.network_calls() == [] and w.tokens_asked == [] and w.remote_sha("feat") is None


def test_direct_master_refuses_dev_by_push_signed_on_another_repository(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.policy = expand_commit_policy_payload({"profile": AUTONOMY_PROFILE})
    w.branch("dev", "one")
    with pytest.raises(push_signed.Refused, match="forbids pushing refs/heads/dev on acme/app"):
        w.push("dev")
    assert w.remote_sha("dev") is None


def test_push_signed_cannot_reach_a_deploy_ref(w):
    """Security re-review: push-signed {branch: dev} (even after `git branch -f
    dev <any sha>`) is refused before any credential or network call."""
    w.branch("dev", "anything")
    with pytest.raises(push_signed.Refused, match="publish to it with `graph software publish`"):
        w.push("dev")
    with pytest.raises(push_signed.Refused, match="graph software publish"):
        w.push(f"session/{SESSION}", target="dev", commit=git(w.wt, "rev-parse", f"session/{SESSION}"))
    assert w.remote_sha("dev") is None and w.network_calls() == [] and w.tokens_asked == []


def test_the_push_signed_route_refuses_dev_with_nothing_pushed(w, monkeypatch):
    import json as _json

    from tools.dashboard import server
    from tools.dashboard.server import api_auth

    w.branch("dev", "anything")
    monkeypatch.setattr(push_signed.wm, "WORKTREES_DIR", w.worktrees)
    monkeypatch.setattr(push_signed, "_workspace_policy", w.policy_for)
    real = push_signed.push_signed
    monkeypatch.setattr(push_signed, "push_signed", lambda *a, **kw: real(
        *a, org_for=lambda s: "autonomy", token_for=w.token_for,
        deploy_token_for=w.deploy_token_for, policy_for=w.policy_for,
        worktrees_dir=w.worktrees, **kw))
    monkeypatch.setattr(api_auth, "principal_from_request", lambda r: SimpleNamespace(kind=None))

    class Req:
        path_params = {"session": SESSION, "repo": "app"}

        async def body(self):
            return _json.dumps({"branch": "dev"}).encode()

    resp = asyncio.run(server.api_worktree_push_signed(Req()))
    assert resp.status_code == 409 and "graph software publish" in resp.body.decode()
    assert w.remote_sha("dev") is None and w.tokens_asked == []


def test_the_intent_validated_is_the_concrete_ref_update(w, monkeypatch):
    seen = []
    real = push_signed._intent_errors

    def spy(policy, slug, ref, operation):
        seen.append((slug, ref, operation))
        return real(policy, slug, ref, operation)

    monkeypatch.setattr(push_signed, "_intent_errors", spy)
    first = _ours(w, "a")
    _publish(w, first)
    second = _ours(w, "b")
    _publish(w, second)
    git(w.wt, "reset", "-q", "--hard", w.main0)
    _publish(w, _ours(w, "c"), replace=True, replace_by=REVIEWER)
    # each push first asks for all three whether any is allowed at all
    assert seen[3::4] == [(SLUG, "refs/heads/dev", "create_new_ref"),
                    (SLUG, "refs/heads/dev", "fast_forward_existing_ref"),
                    (SLUG, "refs/heads/dev", "force_update_existing_ref")]


# ── The fan-out and --machine ───────────────────────────────────────────────

HOME, SJC2 = "a" * 64, "b" * 64
HOST = {"org": "autonomy", "persona_pub": "p" * 64, "machine_pub": "c" * 64,
        "machine_id": "d" * 64, "invite_id": "inv-1"}


@pytest.fixture
def fleet(monkeypatch):
    from tools.dashboard import fleet_machines, session_presence

    monkeypatch.setattr(session_presence, "_active_roster", lambda: {HOME: "id-home", SJC2: "id-sjc2"})
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {"id-home": "Home", "id-sjc2": "SJC-2"})
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: SimpleNamespace(machine_pub=HOME, machine_id="id-home"))
    monkeypatch.setattr(fleet_machines, "host_labels", lambda org: {"inv-1": "SJC-3"})
    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs: [HOST] if orgs == ["autonomy"] else [])


def test_the_fan_out_is_every_roster_dashboard_and_every_org_host(fleet):
    chosen = software_publish.targets("autonomy", SLUG)
    assert [(t["machine"], t["kind"], t["target"]) for t in chosen] == [
        ("Home", "dashboard", None),
        ("SJC-2", "dashboard", (remote_api.FLEET, SJC2)),
        ("SJC-3", "host", (remote_api.ORG, {"org": "autonomy", "persona_pub": "p" * 64,
                                            "machine_pub": "c" * 64})),
    ]


def test_machine_selects_one_dashboard_or_host(fleet):
    assert [t["machine"] for t in software_publish.targets("autonomy", SLUG, "sjc-2")] == ["SJC-2"]
    assert [t["machine"] for t in software_publish.targets("autonomy", SLUG, SJC2[:12])] == ["SJC-2"]
    assert [t["machine"] for t in software_publish.targets("autonomy", SLUG, "SJC-3")] == ["SJC-3"]
    with pytest.raises(software_publish.UnknownMachine):
        software_publish.targets("autonomy", SLUG, "nowhere")


def test_no_machine_is_notified_for_another_repository(fleet):
    assert software_publish.targets("autonomy", "someone/fork") == []
    with pytest.raises(software_publish.UnknownMachine):
        software_publish.targets("autonomy", "someone/fork", "SJC-2")


def test_notify_calls_each_machines_update_route_and_returns_receipts(fleet, monkeypatch):
    from tools.dashboard import software_update

    calls = []

    async def call_json(target, method, path, body=None, **kw):
        calls.append((target, method, path, body))
        if target[0] == remote_api.ORG:
            return 202, {"queued": True}, {"ok": True}
        return None, None, {"ok": False, "refusal": "unreachable", "detail": "SJC-2 did not answer"}

    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(software_update, "perform_update",
                        lambda **kw: {"started": True, "id": "u1", "updated": False})
    receipts = asyncio.run(software_publish.notify(software_publish.targets("autonomy", SLUG)))

    assert {(c[0][0], c[1], c[2], json.dumps(c[3])) for c in calls} == {
        (remote_api.FLEET, "POST", "/api/software/update", "{}"),
        (remote_api.ORG, "POST", "/api/software/update", "{}"),
    }
    assert receipts == [
        {"machine": "Home", "kind": "dashboard", "ok": True,
         "reply": {"started": True, "id": "u1", "updated": False}},
        {"machine": "SJC-2", "kind": "dashboard", "ok": False, "detail": "SJC-2 did not answer"},
        {"machine": "SJC-3", "kind": "host", "ok": True, "reply": {"queued": True}},
    ]


def test_a_local_refusal_is_a_receipt(fleet, monkeypatch):
    from tools.dashboard import software_update

    def refuse(**kw):
        raise software_update.SoftwareUpdateError("this machine is 3 commit(s) ahead")

    monkeypatch.setattr(software_update, "perform_update", refuse)
    receipts = asyncio.run(software_publish.notify(software_publish.targets("autonomy", SLUG, "Home")))
    assert receipts == [{"machine": "Home", "kind": "dashboard", "ok": False,
                         "detail": "this machine is 3 commit(s) ahead"}]


# ── The route: resolve --machine first, push, then notify ─────────────────

def _route(monkeypatch, *, publish=None, targets=None, origin=None):
    from tools.dashboard import server, worktree_monitor

    pushed, notified = [], []
    monkeypatch.setattr(worktree_monitor, "org_for_session", lambda s: "autonomy")
    monkeypatch.setattr(push_signed, "publish_origin", origin or (lambda session, repo, clone=None: SLUG))
    monkeypatch.setattr(software_publish, "targets",
                        targets or (lambda org, slug, machine: [{"machine": "SJC-2"}]))

    def fake_publish(session, repo, commit, clone=None, head=None, replace=False, **_kwargs):
        pushed.append((session, repo, commit, replace))
        return {"pushed": True, "branch": "dev", "remote_sha_after": commit}

    async def fake_notify(chosen):
        notified.append(chosen)
        return [{"machine": "SJC-2", "kind": "dashboard", "ok": True, "reply": {}}]

    monkeypatch.setattr(push_signed, "publish", publish or fake_publish)
    monkeypatch.setattr(software_publish, "notify", fake_notify)
    return server, pushed, notified


def test_the_route_pushes_then_notifies(monkeypatch):
    server, pushed, notified = _route(monkeypatch)
    resp = asyncio.run(server._publish_and_notify("auto-x", "autonomy", {"commit": "abc", "machine": None}))
    body = json.loads(resp.body)
    assert resp.status_code == 200 and body["remote_sha_after"] == "abc"
    assert body["notified"][0]["machine"] == "SJC-2"
    assert pushed == [("auto-x", "autonomy", "abc", False)] and notified == [[{"machine": "SJC-2"}]]


def test_the_route_replaces_only_when_told(monkeypatch):
    server, pushed, _ = _route(monkeypatch)
    asyncio.run(server._publish_and_notify("auto-x", "autonomy", {"commit": "abc", "replace": True}))
    assert pushed == [("auto-x", "autonomy", "abc", True)]


@pytest.mark.parametrize("replace, status", [(True, None), (False, None), ("yes", 400), (None, 400)])
def test_replace_is_a_yes_or_no(replace, status, monkeypatch):
    from tools.dashboard import server
    from tools.landing import routes as landing

    monkeypatch.setattr(landing, "_local", lambda: ("machine", "fixture"))
    monkeypatch.setattr(landing, "_who", lambda request, machine: REVIEWER)

    class Request:
        async def body(self):
            return json.dumps({"commit": "abc", "replace": replace, "replace_by": "forged"}).encode()

    body, error = asyncio.run(server._publish_body(Request()))
    assert (error.status_code if error else None) == status
    assert status or body["replace"] is replace
    if not status:
        assert body.get("replace_by") == (REVIEWER if replace else None)


def test_an_unknown_machine_refuses_before_anything_is_pushed(monkeypatch):
    def unknown(org, slug, machine):
        raise software_publish.UnknownMachine("'nowhere' names no single dashboard")

    server, pushed, notified = _route(monkeypatch, targets=unknown)
    resp = asyncio.run(server._publish_and_notify("auto-x", "autonomy", {"commit": "abc", "machine": "nowhere"}))
    assert resp.status_code == 404 and pushed == [] and notified == []


def test_another_repository_refuses_before_anything_is_pushed(monkeypatch):
    def refuse(session, repo, clone=None):
        raise push_signed.Refused("development builds are published to auto-network/autonomy only")

    server, pushed, notified = _route(monkeypatch, origin=refuse)
    resp = asyncio.run(server._publish_and_notify("auto-x", "autonomy", {"commit": "abc", "machine": None}))
    assert resp.status_code == 409 and pushed == [] and notified == []


def test_a_refused_push_notifies_nobody(monkeypatch):
    def refuse(*a, **kw):
        raise push_signed.Refused("the workspace's commit policy does not permit publishing to 'dev'")

    server, _, notified = _route(monkeypatch, publish=refuse)
    resp = asyncio.run(server._publish_and_notify("auto-x", "autonomy", {"commit": "abc", "machine": None}))
    assert resp.status_code == 409 and notified == []


def test_the_route_is_reachable_for_a_vm_session_and_over_the_fleet():
    from tools.dashboard import server

    rule = server.api_worktree_publish.__remote__
    assert rule.kinds == (remote_api.FLEET,) and rule.runtime and rule.runtime_forward is server._vm_publish


# ── The CLI ────────────────────────────────────────────────────────────────

def test_the_cli_publishes_head_by_default_and_passes_machine(w, monkeypatch, capsys):
    from tools.graph import cli, software_cmd

    sha = _ours(w, "a")
    monkeypatch.chdir(w.wt)
    monkeypatch.setenv("AUTONOMY_SESSION", SESSION)
    sent = []

    def fake_json(method, path, payload=None, *, timeout=15):
        sent.append((method, path, payload))
        return {"pushed": True, "branch": "dev", "commits": [{"sha": sha}], "remote_sha_before": None,
                "publication_marks_read": 0, "notified": [{"machine": "SJC-2", "kind": "dashboard", "ok": True, "reply": {"started": True}},
                             {"machine": "SJC-3", "kind": "host", "ok": True, "reply": {"queued": True}}]}

    monkeypatch.setattr(cli, "_dashboard_json", fake_json)
    software_cmd.cmd_publish(SimpleNamespace(commit="HEAD", machine="SJC-2", replace=False))
    assert sent == [("POST", f"/api/worktrees/{SESSION}/autonomy/publish", {"commit": sha, "machine": "SJC-2", "replace": False})]
    out = capsys.readouterr().out
    assert f"published {sha[:12]} to dev (1 new commit(s)" in out
    assert "Read 0 publication mark(s)." in out
    assert "dashboard SJC-2: started" in out and "host SJC-3: queued" in out


def test_the_command_takes_replace():
    import argparse

    from tools.graph import software_cmd

    parser = argparse.ArgumentParser()
    software_cmd.register(parser.add_subparsers())
    assert parser.parse_args(["software", "publish"]).replace is False
    assert parser.parse_args(["software", "publish", "--replace"]).replace is True


# ── The check for private information before anything becomes public ─────────

@pytest.fixture
def gate(monkeypatch):
    """The switch, on, and what the check says and was asked."""
    from tools.dashboard import feature_flags
    from tools.disclosure import verdicts

    state = SimpleNamespace(on=True, says=[], asked=[])
    monkeypatch.setattr(feature_flags, "is_enabled",
                        lambda name, **_k: name == push_signed.DISCLOSURE_GATE_FLAG and state.on)
    monkeypatch.setattr(verdicts, "unclear", lambda clone, repo, shas, org, session: (
        state.asked.append((repo, shas, org, session)) or state.says))
    return state


def test_an_unclear_commit_is_not_published(w, gate):
    first, second = _ours(w, "a"), _ours(w, "b")
    gate.says = ["b: BLOCKER C7 at x:1: a real report"]
    with pytest.raises(push_signed.Refused, match="a real report"):
        _publish(w, second)
    assert gate.asked == [("app", [first, second], "autonomy", SESSION)]     # every commit it would add
    assert w.remote_sha("dev") is None
    assert not any("push" in argv for argv, _env in w.calls)


def test_clear_commits_are_published(w, gate):
    sha = _ours(w, "a")
    assert _publish(w, sha)["pushed"] and w.remote_sha("dev") == sha and gate.asked


def test_a_check_that_fails_publishes_nothing(w, gate, monkeypatch):
    from tools.disclosure import verdicts

    def broken(*_a):
        raise RuntimeError("the store cannot be read")

    monkeypatch.setattr(verdicts, "unclear", broken)
    with pytest.raises(RuntimeError):
        _publish(w, _ours(w, "a"))
    assert w.remote_sha("dev") is None


def test_with_the_switch_off_nothing_is_asked(w, gate):
    gate.on = False
    assert _publish(w, _ours(w, "a"))["pushed"] and gate.asked == []


def test_another_repository_uses_its_case_sensitive_policy_key(w, gate):
    slug = "Acme/Widgets"
    w.move_clone(f"github.com/{slug}.git")
    policy = {**w.policy, "push_requirement": "required", "ref_update_permissions": "direct_target_allowed"}
    policies = {f"repo:{slug}": policy}
    _ours(w, "a")
    assert push_signed.push_signed(
        SESSION, "app", f"session/{SESSION}", worktrees_dir=w.worktrees,
        org_for=lambda s: "acme-org", token_for=w.token_for,
        policy_for=lambda _session, name, _org: policies[f"repo:{name}"],
    )["pushed"]
    assert gate.asked == []


@pytest.mark.parametrize("form", ["original", "rebased", "squashed", "replace"])
def test_private_content_cannot_be_published_with_the_scanner_off(w, gate, form):
    from tools.disclosure.scan_key import scan_key

    gate.on = False
    before = None
    if form == "replace":
        before = _ours(w, "Publish an ordinary change first")
        _publish(w, before)
        git(w.wt, "reset", "-q", "--hard", w.main0)
    (w.wt / "fixture.txt").write_text("Invented content for a publication test.\n")
    git(w.wt, "add", "fixture.txt")
    marked = _ours(w, "Add a test fixture")
    key = scan_key(w.wt, marked)
    w.marks["marks"][key] = (
        [git(w.wt, "rev-parse", f"{marked}:fixture.txt")] if form == "squashed" else []
    )
    if form == "rebased":
        git(w.wt, "reset", "-q", "--hard", w.main0)
        _ours(w, "Different parent")
        git(w.wt, "cherry-pick", marked)
        assert git(w.wt, "rev-parse", "HEAD") != marked
    elif form == "squashed":
        git(w.wt, "reset", "-q", "--soft", w.main0)
        (w.wt / "extra.txt").write_text("Another invented file.\n")
        git(w.wt, "add", "extra.txt")
        _ours(w, "A different change with the test fixture")
        assert scan_key(w.wt, git(w.wt, "rev-parse", "HEAD")) != key

    sha = git(w.wt, "rev-parse", "HEAD")
    with pytest.raises(push_signed.Refused, match="marked .* private"):
        _publish(w, sha, replace=(form == "replace"), replace_by=REVIEWER)
    assert w.remote_sha("dev") == before
    assert gate.asked == []


def test_marked_patch_with_a_new_message_and_different_blob_is_refused(w, gate):
    from tools.disclosure.scan_key import scan_key

    gate.on = False
    path = w.wt / "fixture.txt"
    context = "".join(f"Fixture line {n}\n" for n in range(20))
    path.write_text("Original heading\n" + context)
    git(w.wt, "add", path.name)
    base = _ours(w, "Add a fixture")
    _publish(w, base)

    path.write_text("Changed heading\n" + context)
    git(w.wt, "add", path.name)
    marked = _ours(w, "Change the heading")
    key = scan_key(w.wt, marked)
    blob = git(w.wt, "rev-parse", f"{marked}:{path.name}")
    w.marks["marks"][key] = [blob]

    git(w.wt, "reset", "-q", "--hard", base)
    path.write_text("Original heading\n" + context + "Another ending\n")
    git(w.wt, "add", path.name)
    _ours(w, "Extend the fixture")
    git(w.wt, "cherry-pick", marked)
    git(w.wt, "commit", "--amend", "-m", "Reword the heading change")
    tip = git(w.wt, "rev-parse", "HEAD")
    new_key = scan_key(w.wt, tip)
    assert new_key != key and new_key.partition(".")[0] == key.partition(".")[0]
    assert git(w.wt, "rev-parse", f"{tip}:{path.name}") != blob
    with pytest.raises(push_signed.Refused, match="marked a change"):
        _publish(w, tip)
    assert w.remote_sha("dev") == base


def test_a_marked_empty_patch_does_not_block_other_empty_commits(w):
    from tools.disclosure.scan_key import scan_key

    marked = _ours(w, "Keep this commit message private")
    w.marks["marks"][scan_key(w.wt, marked)] = []
    git(w.wt, "reset", "-q", "--hard", w.main0)
    result = _publish(w, _ours(w, "Public empty commit"))
    assert result["pushed"] and result["publication_marks_read"] == 1


def test_unreadable_marks_stop_an_ordinary_publish(w, gate, monkeypatch):
    from tools.disclosure import publish_marks

    def unavailable():
        raise publish_marks.MarksUnavailable()

    gate.on = False
    monkeypatch.setattr(publish_marks, "local_reader", unavailable)
    with pytest.raises(push_signed.Refused, match="Publication marks could not be read"):
        _publish(w, _ours(w, "Ordinary change"))
    assert w.remote_sha("dev") is None


def test_a_publisher_cannot_replace_dev_without_being_a_reviewer(w):
    _publish(w, _ours(w, "Ordinary change"))
    before = w.remote_sha("dev")
    git(w.wt, "reset", "-q", "--hard", w.main0)
    with pytest.raises(push_signed.Refused, match="Only a reviewer"):
        _publish(w, _ours(w, "Other ordinary change"), replace=True, replace_by="author@fixture")
    assert w.remote_sha("dev") == before


@pytest.mark.parametrize("machine, notified, code", [
    ("SJC", [{"kind": "dashboard", "machine": "SJC", "ok": True, "reply": {}}], None),
    ("SJC", [{"kind": "dashboard", "machine": "SJC", "ok": False, "detail": "no serving slot"}], 1),
    ("SJC", [], 1),
    (None, [{"kind": "dashboard", "machine": "Home", "ok": False, "detail": "an author machine"}], None)])
def test_a_named_machine_that_was_not_told_is_a_failure(monkeypatch, capsys, machine, notified, code):
    from tools.graph import cli, software_cmd

    monkeypatch.setenv("AUTONOMY_SESSION", "auto-1")
    monkeypatch.setattr("agents.capabilities.github.bin.worktree_repo.repo_name", lambda: "autonomy")
    monkeypatch.setattr(software_cmd, "_git", lambda *_a: "a" * 40)
    monkeypatch.setattr(cli, "_dashboard_json", lambda *_a, **_k: {"pushed": True, "branch": "dev", "notified": notified})
    args = SimpleNamespace(commit="HEAD", machine=machine, replace=False)
    if code is None:
        software_cmd.cmd_publish(args)
    else:
        with pytest.raises(SystemExit) as stopped:
            software_cmd.cmd_publish(args)
        assert stopped.value.code == code and "run it again" in capsys.readouterr().err
