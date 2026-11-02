"""github_write as a Central approval: a session's gated gh command waits for
the member, then runs once (tools/dashboard/github_write_central.py,
auto-kwb7h).

Against the real broker (gh_broker.run/prepare over test_gh_broker's git
worktrees and stand-in gh), the real ApprovalService (in-memory store) and the
real requester bridge:

- a gated write opens an approval that freezes the effective argv, the
  repository, the token's owner, the session and the org, stages the files
  it names with their sha256, and runs nothing;
- the review shows the command line and the repository;
- a Grant runs the frozen command exactly once, on the accepting machine;
  replays converge; an interrupted claim is unknown and never re-run;
- a decline never runs gh, and a pending approval does not expire;
- reads and routine writes are refused as needing no approval.
"""

from __future__ import annotations

import functools
import hashlib
import json
from types import SimpleNamespace

import pytest

from tools.dashboard import api_auth
from tools.dashboard import gh_broker as gb
from tools.dashboard import github_write_central as central
from tools.dashboard.approval_http_bridge import ApprovalHttpBridge, ApprovalHttpRegistry
from tools.dashboard.approval_kind_registry import ExpiryMode, build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService,
    HumanApprovalActor,
    InMemoryApprovalStore,
)
from tools.dashboard.jira_central import Staging
from tools.dashboard.tests.test_gh_broker import SESSION, TOKEN, World
from tools.graph.schemas.central_attention import ApprovalRequestV1
from tools.network.idkit.keys import KeyPair

ROOT = KeyPair.generate()
HERE = "h" * 43
ELSEWHERE = "e" * 43
ORG = "acme-org"


@pytest.fixture
def env(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    machine = SimpleNamespace(destination=HERE)
    clock = SimpleNamespace(t=1000.0)
    staging = Staging(lambda: tmp_path / "staging")
    prepare = functools.partial(gb.prepare, org_for=lambda s: ORG, worktrees_dir=world.worktrees)
    # A pull request's title as GitHub would return it; a missing one is a failed read.
    titles: dict = {}
    registry = build_production_registry(runtimes={central.KIND: central.build_approval_runtime(
        destination_resolver=lambda: machine.destination, machine_label=lambda: "Home",
        staging=staging, prepare=prepare,
        fetch_title=lambda pp, number: titles[(pp.slug, number)])})
    approvals = ApprovalService(
        registry=registry, store=InMemoryApprovalStore(),
        personal_root_resolver=lambda: ROOT.public_hex,
        session_label_resolver=lambda s: f"{s} · Sandbox app", clock=lambda: clock.t)
    journal: dict = {}
    desk = central.GithubWriteDesk(
        approvals=approvals, destination_resolver=lambda: machine.destination, staging=staging,
        token_for=world.token_for, journal=journal.get, record=journal.__setitem__,
        owner=lambda: (1, "start"), owner_alive=lambda row: False, clock=lambda: clock.t)
    coordinator = central.GithubWriteCoordinator(desk=desk, approvals=approvals)
    bridge = ApprovalHttpBridge(approvals=approvals, registry=ApprovalHttpRegistry(
        approvals=registry, adapters={central.KIND: central.build_http_adapter(
            desk, reconcile=coordinator.reconcile_exact)}))
    principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=SESSION, org=ORG)

    def ask(*argv, files=None):
        return world.run(*argv, files=files, org_for=lambda s: ORG,
                         open_gated=lambda body: desk.open(principal, body))

    return SimpleNamespace(world=world, approvals=approvals, desk=desk, journal=journal,
                           coordinator=coordinator, bridge=bridge, principal=principal,
                           machine=machine, clock=clock, staging=staging, ask=ask,
                           titles=titles)


def _decide(env, approval_id, outcome="granted"):
    env.approvals.decide(approval_id, HumanApprovalActor._verified(ROOT.public_hex),
                         outcome=outcome, decision={})


def _poll(env, approval_id):
    return env.bridge.envelope(approval_id, env.principal)


def test_registered_as_a_never_expiring_operator_session_kind():
    item = build_production_registry().kinds[central.KIND]
    assert next(iter(item.application_scope_policy.applications)) == "github"
    assert item.request_expiry_policy.mode is ExpiryMode.NEVER
    assert item.authority_requirement.value == "operator_session"


def test_a_gated_write_freezes_exactly_what_will_run_and_runs_nothing(env):
    r = env.ask("pr", "merge", "--merge", "--body-file", "m.md", files={"m.md": b"Merging.\n"})
    assert r.tier == "gated_write" and not r.refused
    approval_id = r.approval["id"]
    assert "expires_in_s" not in r.approval
    assert r.approval["command"] == "gh pr merge --merge --body-file m.md feature"
    assert env.world.calls() == [] and env.world.asked == []
    payload = env.approvals.status(approval_id).request.payload
    ApprovalRequestV1.validate(payload)
    request = payload["request"]
    # The current branch is named: what runs is what was reviewed.
    assert request["argv"] == ["pr", "merge", "--merge", "--body-file", "m.md", "feature"]
    assert (request["session"], request["repo"], request["org"], request["slug"], request["owner"]) \
        == (SESSION, "app", ORG, "acme/app", "acme")
    assert request["files"] == [{"name": "m.md", "size": 9,
                                 "sha256": hashlib.sha256(b"Merging.\n").hexdigest()}]
    staged = json.loads(env.staging.get(approval_id, request["files_sha256"]))
    assert staged == {"m.md": "TWVyZ2luZy4K"}
    review = payload["safe_review"]
    assert review["command_line"] == "gh pr merge --merge --body-file m.md feature"
    assert review["repository"] == "acme/app" and review["session"] == SESSION
    assert review["files"][0]["lines"] == ["Merging."] and review["files"][0]["complete"]
    assert payload.get("expires_at") is None
    _title, summary = central.inbox_text(env.approvals.status(approval_id))
    assert "gh pr merge" in summary and "acme/app" in summary
    assert _poll(env, approval_id)["result"] is None


def test_a_grant_runs_the_frozen_command_once_with_the_owners_token(env):
    approval_id = env.ask("pr", "merge", "5", "--merge", "--body-file", "m.md",
                          files={"m.md": b"Merging."}).approval["id"]
    _decide(env, approval_id)
    assert env.desk.operator_result(env.approvals.status(approval_id))["state"] == central.AWAITING
    env.coordinator.reconcile_exact(approval_id)
    (call,) = env.world.calls()
    assert call["argv"][:3] == ["pr", "merge", "5"] and call["token"] == TOKEN
    assert call["repo"] == "acme/app" and list(call["files"].values()) == ["Merging."]
    assert env.world.asked == [("acme", ORG)]
    # Replays: the event again, a direct materialize, the requester's polls.
    for _ in range(3):
        env.coordinator.reconcile_exact(approval_id)
        env.desk.materialize(env.approvals.status(approval_id))
        result = _poll(env, approval_id)["result"]
    assert len(env.world.calls()) == 1
    ex = result["execution"]
    assert result["approved"] and ex["ok"] and ex["exit_code"] == 0
    import base64
    assert base64.b64decode(ex["stdout_b64"]).decode().startswith("gh-out pr merge 5")
    assert TOKEN not in ex["stderr"]
    assert env.desk.operator_result(env.approvals.status(approval_id))["state"] == central.DONE
    # The staged files are gone once it ran.
    assert env.staging.approval_ids() == []


def test_a_failing_command_reports_its_exit_code(env):
    approval_id = env.ask("pr", "close", "5").approval["id"]
    (env.world.log.parent / (env.world.log.name + ".rc")).write_text("4")
    _decide(env, approval_id)
    ex = _poll(env, approval_id)["result"]["execution"]
    assert (ex["ok"], ex["exit_code"]) == (False, 4)
    assert env.desk.operator_result(env.approvals.status(approval_id))["exit_code"] == 4


def test_a_decline_never_runs_gh(env):
    approval_id = env.ask("pr", "merge", "5", "--merge").approval["id"]
    _decide(env, approval_id, outcome="declined")
    env.coordinator.reconcile_exact(approval_id)
    env.desk.materialize(env.approvals.status(approval_id))
    assert _poll(env, approval_id)["result"] == {"approved": False, "outcome": "declined"}
    assert env.world.calls() == [] and env.journal == {}


def test_a_pending_approval_does_not_expire(env):
    approval_id = env.ask("pr", "merge", "5", "--merge").approval["id"]
    env.clock.t += 30 * 86400
    env.coordinator.reconcile_exact(approval_id)
    assert _poll(env, approval_id)["result"] is None
    _decide(env, approval_id)
    assert _poll(env, approval_id)["result"]["execution"]["exit_code"] == 0


def test_another_machine_runs_nothing(env):
    approval_id = env.ask("pr", "merge", "5", "--merge").approval["id"]
    _decide(env, approval_id)
    env.machine.destination = ELSEWHERE
    env.coordinator.reconcile_exact(approval_id)
    assert env.world.calls() == [] and env.journal == {}
    assert env.desk.operator_result(env.approvals.status(approval_id))["state"] == central.ELSEWHERE


def test_an_interrupted_run_is_unknown_and_never_re_run(env):
    approval_id = env.ask("pr", "merge", "5", "--merge").approval["id"]
    _decide(env, approval_id)
    env.journal[approval_id] = {"state": "claimed", "claimed_at": 1.0, "owner_pid": 9, "owner_start": "x"}
    env.coordinator.reconcile_exact(approval_id)
    assert env.journal[approval_id]["state"] == central.UNKNOWN and env.world.calls() == []
    ex = _poll(env, approval_id)["result"]["execution"]
    assert ex["ok"] is False and "interrupted" in ex["error"]


@pytest.mark.parametrize("argv,needle", [
    (["pr", "view", "5"], "needs no approval"),
    (["pr", "comment", "5", "--body", "x"], "needs no approval"),
    (["auth", "token"], "push-signed"),
    (["pr", "merge", "5", "-R", "cli/cli"], "not a repository"),
])
def test_the_planner_refuses_what_is_not_a_gated_write_of_the_session(env, argv, needle):
    with pytest.raises(gb.Refused, match=needle):
        env.desk.open(env.principal, {"repo": "app", "argv": argv})
    assert env.approvals.list_statuses() == []


def test_a_session_of_another_org_cannot_ask_for_this_one(env):
    other = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=SESSION, org="else")
    with pytest.raises(gb.Refused, match="its own organization"):
        env.desk.open(other, {"repo": "app", "argv": ["pr", "merge", "5", "--merge"]})


# ── what the dialog's fields show ────────────────────────────────────


def test_a_pull_request_command_carries_the_pull_requests_fetched_title(env):
    env.titles[("acme/app", 412)] = "Rebuild every approval dialog"
    r = env.ask("pr", "merge", "412", "--squash")
    review = env.approvals.status(r.approval["id"]).request.payload["safe_review"]
    assert review["pr"] == {"number": 412, "title": "Rebuild every approval dialog"}


def test_a_failed_title_read_names_the_pull_request_by_number_only(env):
    r = env.ask("pr", "merge", "https://github.com/acme/app/pull/7")
    review = env.approvals.status(r.approval["id"]).request.payload["safe_review"]
    assert review["pr"] == {"number": 7, "title": None}


def test_a_pull_request_title_comes_from_the_review_state_cache_without_a_read(monkeypatch):
    """The title is read through the GitHub capability's seam: a cached
    review-state row answers without any read."""
    from tools.dashboard import worktree_monitor as wm

    monkeypatch.setattr(wm, "_read_review_state_cache",
                        lambda slug, org: {"acme/app:412": {"title": "Cached title"}})
    monkeypatch.setattr(wm, "source_control_review_read_by_id_v1",
                        lambda *a, **k: pytest.fail("no read when the cache has the title"))
    assert wm.review_title("auto-1", "app", "acme/app", 412) == "Cached title"


def test_a_pull_request_title_not_cached_is_read_once_through_the_capability(monkeypatch):
    from tools.dashboard import worktree_monitor as wm

    calls = []

    async def read(session, repo, **kw):
        calls.append((session, repo, kw["review_id"], kw["repo_slug"]))
        return SimpleNamespace(ok=True, stdout='HTTP/2 200\r\netag: "e"\r\n\r\n{"title": "Read title", "state": "open"}')

    monkeypatch.setattr(wm, "_read_review_state_cache", lambda slug, org: {})
    monkeypatch.setattr(wm, "scan_all_worktrees", lambda: [])
    monkeypatch.setattr(wm, "source_control_review_read_by_id_v1", read)
    assert wm.review_title("auto-1", "app", "acme/app", 412) == "Read title"
    assert calls == [("auto-1", "app", "412", "acme/app")]


def test_a_failed_capability_read_leaves_no_title(monkeypatch):
    from tools.dashboard import worktree_monitor as wm

    async def read(*a, **k):
        return SimpleNamespace(ok=False, stdout="")

    monkeypatch.setattr(wm, "_read_review_state_cache", lambda slug, org: {})
    monkeypatch.setattr(wm, "scan_all_worktrees", lambda: [])
    monkeypatch.setattr(wm, "source_control_review_read_by_id_v1", read)
    assert wm.review_title("auto-1", "app", "acme/app", 412) is None
