"""graph software publish (auto-fz19l): the push to dev, the fan-out, --machine.

The push runs against a local bare repository standing in for GitHub; nothing
reaches the network."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard import push_signed, remote_api, software_publish
from tools.graph.commit_policy import AUTONOMY_PROFILE, expand_commit_policy_payload

SLUG = "auto-network/autonomy"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def _commit(cwd: Path, name: str) -> str:
    (cwd / name).write_text(name)
    _git(cwd, "add", name)
    _git(cwd, "commit", "-q", "-m", name)
    return _git(cwd, "rev-parse", "HEAD")


@pytest.fixture
def github(tmp_path, monkeypatch):
    """A bare 'GitHub' with master, and a managed clone of it whose origin
    reads as github.com (push_signed.remote_url points at the bare repo)."""
    bare = tmp_path / "github.git"
    seed = tmp_path / "seed"
    _git(tmp_path, "init", "-q", "-b", "master", str(seed))
    for cwd in (seed,):
        _git(cwd, "config", "user.email", "t@t")
        _git(cwd, "config", "user.name", "t")
        _git(cwd, "config", "commit.gpgsign", "false")
    _commit(seed, "base.txt")
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(bare))
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(bare), str(clone))
    for key, value in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false"),
                       ("remote.origin.url", f"https://github.com/{SLUG}.git")):
        _git(clone, "config", key, value)
    _git(clone, "checkout", "-q", "-b", "session/auto-x")   # the session's own branch
    monkeypatch.setattr(push_signed, "remote_url", lambda slug: str(bare))
    return SimpleNamespace(bare=bare, clone=clone)


def _publish(github, commit, *, profile=AUTONOMY_PROFILE):
    policy = expand_commit_policy_payload({"profile": profile})
    return push_signed.publish(
        "auto-x", "autonomy", commit, clone=github.clone,
        org_for=lambda s: "autonomy", token_for=lambda owner, org: "tok",
        policy_for=lambda s, slug, org: policy)


def _dev(github):
    return _git(github.bare, "rev-parse", "--verify", "--quiet", "refs/heads/dev")


# ── The push ────────────────────────────────────────────────────────────────

def test_publish_pushes_the_commit_to_dev(github):
    sha = _commit(github.clone, "a.txt")
    result = _publish(github, sha)
    assert result == {"pushed": True, "branch": "dev", "remote_sha_before": None,
                      "remote_sha_after": sha, "new_commits": 1}
    assert _dev(github) == sha
    assert _git(github.bare, "rev-parse", "refs/heads/master") != sha  # master untouched


def test_two_publishes_of_unrelated_commits_both_apply(github):
    first = _commit(github.clone, "a.txt")
    _publish(github, first)
    _git(github.clone, "checkout", "-q", "-B", "session/auto-x", "origin/master")  # rebased
    second = _commit(github.clone, "b.txt")       # does not descend from first
    result = _publish(github, second)
    assert result["remote_sha_before"] == first and _dev(github) == second


def test_a_publish_seen_late_is_leased_against_github_not_the_clone(github, tmp_path):
    """Another machine published since this clone last saw dev: the lease is
    GitHub's tip, read just before the push, so this publish still applies."""
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(github.bare), str(other))
    _git(other, "config", "user.email", "t@t")
    _git(other, "config", "user.name", "t")
    _git(other, "config", "commit.gpgsign", "false")
    elsewhere = _commit(other, "elsewhere.txt")
    _git(other, "push", "-q", "origin", f"{elsewhere}:refs/heads/dev")

    sha = _commit(github.clone, "a.txt")
    assert _publish(github, sha)["remote_sha_before"] == elsewhere
    assert _dev(github) == sha


def test_a_policy_without_dev_refuses_and_pushes_nothing(github):
    sha = _commit(github.clone, "a.txt")
    with pytest.raises(push_signed.Refused, match="does not permit publishing to 'dev'"):
        _publish(github, sha, profile="local-review-branch")
    assert _git(github.bare, "branch", "--list", "dev") == ""


def test_an_unknown_commit_is_refused(github):
    with pytest.raises(push_signed.Refused, match="no commit"):
        _publish(github, "0" * 40)
    with pytest.raises(push_signed.Refused):
        _publish(github, "--upload-pack=x")


def test_only_a_full_sha_on_the_sessions_own_branch_is_published(github):
    """Security review: rev-parse expressions and other sessions' work are refused."""
    _git(github.clone, "checkout", "-q", "-b", "session/auto-other", "origin/master")
    theirs = _commit(github.clone, "theirs.txt")
    _git(github.clone, "checkout", "-q", "session/auto-x")
    ours = _commit(github.clone, "ours.txt")
    for expression in ("refs/heads/session/auto-other", "session/auto-other", "HEAD", ours[:12]):
        with pytest.raises(push_signed.Refused, match="full 40-hex"):
            _publish(github, expression)
    with pytest.raises(push_signed.Refused, match="not on this session's branch"):
        _publish(github, theirs)
    assert _git(github.bare, "branch", "--list", "dev") == ""
    assert _publish(github, ours)["remote_sha_after"] == ours


def test_only_auto_network_autonomy_is_published_to(github):
    """Security review: the destination is pinned, whatever the clone's origin names."""
    _git(github.clone, "config", "remote.origin.url", "https://github.com/someone/fork.git")
    sha = _commit(github.clone, "a.txt")
    with pytest.raises(push_signed.Refused, match="auto-network/autonomy only"):
        _publish(github, sha)
    with pytest.raises(push_signed.Refused, match="auto-network/autonomy only"):
        push_signed.publish_origin("auto-x", "autonomy", clone=github.clone)
    assert _git(github.bare, "branch", "--list", "dev") == ""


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

    def fake_publish(session, repo, commit, clone=None):
        pushed.append((session, repo, commit))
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
    assert pushed == [("auto-x", "autonomy", "abc")] and notified == [[{"machine": "SJC-2"}]]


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

def test_the_cli_publishes_head_by_default_and_passes_machine(github, monkeypatch, capsys):
    from tools.graph import cli, software_cmd

    sha = _commit(github.clone, "a.txt")
    monkeypatch.chdir(github.clone)
    monkeypatch.setenv("AUTONOMY_SESSION", "auto-x")
    monkeypatch.delenv("AUTONOMY_SESSION_BACKEND", raising=False)
    sent = []

    def fake_json(method, path, payload=None, *, timeout=15):
        sent.append((method, path, payload))
        return {"pushed": True, "branch": "dev", "new_commits": 1, "remote_sha_before": None,
                "notified": [{"machine": "SJC-2", "kind": "dashboard", "ok": True, "reply": {"started": True}},
                             {"machine": "SJC-3", "kind": "host", "ok": True, "reply": {"queued": True}}]}

    monkeypatch.setattr(cli, "_dashboard_json", fake_json)
    software_cmd.cmd_publish(SimpleNamespace(commit="HEAD", machine="SJC-2"))
    assert sent == [("POST", "/api/worktrees/auto-x/autonomy/publish", {"commit": sha, "machine": "SJC-2"})]
    out = capsys.readouterr().out
    assert f"published {sha[:12]} to dev" in out
    assert "dashboard SJC-2: started" in out and "host SJC-3: queued" in out
