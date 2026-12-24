"""The workspace doctor reports a repository the launch cannot fetch for lack
of a credential (auto-s7gzj), end to end over a test Settings store: the
readiness walk, the health route's things, and the doctor's rendered text.

The incident: blindhash-operations reported "ready" on SJC-2 while every
launch failed cloning operator-gh's repositories, because no
autonomy.github.credential row mapped owner operator-gh."""
from __future__ import annotations

import pytest

from agents import public_repos
from agents.workspace_readiness import org_readiness
from tools.dashboard.server import _things_missing, _workspace_unresolved
from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas import workspace as ws_schema
from tools.graph.workspace_doctor_cmd import render

ORG = "blindhash"
ENTRY = "blindhash:github-pat"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.setenv("AUTONOMY_CONTAINER", "0")
    GraphDB.create_org_db(ORG).close()
    sealed: set = set()
    # The audited vault is the operator's personal store; which entries are
    # sealed is the one fact stood in, probed by key exactly as the hook does.
    monkeypatch.setattr(ws_schema, "audited_entry_exists", lambda key: key in sealed)
    # GitHub wants a sign-in for every repository here, unless a test says else.
    monkeypatch.setattr(public_repos, "ask", lambda slugs, within: {s: False for s in slugs})
    yield sealed
    GraphDB.close_all_pooled()


def _workspace(key, repos):
    settings_ops.add_setting(
        "autonomy.workspace", 1, key,
        {"name": key, "image": "img", "harness": "claude", "repos": repos},
        org=ORG, state="raw")


def _map_owner(owner="operator-gh"):
    settings_ops.add_setting(
        "autonomy.github.credential", 1, owner, {"credential": ENTRY},
        org=ORG, state="raw")


OPERATOR_GH_REPOS = [
    {"host": "github.com", "repo": "operator-gh/blindhash", "mount": "/workspace/blindhash",
     "writable": True},
    {"host": "github.com", "repo": "operator-gh/infra", "mount": "/workspace/infra"},
]


def _report():
    rows = org_readiness(ORG)
    return {
        "org": ORG, "asked_in": "the platform host",
        "things": _things_missing(rows),
        "workspaces": [{"id": w.workspace_id, "name": w.name, "ready": w.ready,
                        "unresolved": _workspace_unresolved(w)} for w in rows],
    }, {w.workspace_id: w for w in rows}


def test_an_unmapped_owner_makes_the_workspace_not_ready_once_per_repo(store):
    store.add(ENTRY)
    _workspace("blindhash-operations", OPERATOR_GH_REPOS)

    report, rows = _report()
    row = rows["blindhash-operations"]
    assert not row.ready
    assert [(f.kind, f.field) for f in row.blocking] == [
        ("missing_repository_credential", "repos[0]"),
        ("missing_repository_credential", "repos[1]"),
    ]
    # One mapping row fixes both, so the report shows it as ONE thing (the
    # route's one-fact-once rule), with each repository's finding a reason.
    (thing,) = [t for t in report["things"]
                if t["kind"] == "missing_repository_credential"]
    assert thing["subject"] == "operator-gh"
    assert len(thing["reasons"]) == 2
    text = " ".join(render(report).split())
    assert "No credential to fetch it" in text
    assert "operator-gh/blindhash: no autonomy.github.credential row" in text
    assert "operator-gh/infra: no autonomy.github.credential row" in text
    assert "graph set add autonomy.github.credential#1 --key operator-gh" in text
    assert "✗ blindhash-operations — not ready" in text


def test_a_mapped_owner_with_an_unsealed_entry_is_not_ready(store):
    _map_owner()
    _workspace("blindhash-operations", OPERATOR_GH_REPOS[:1])

    _report_, rows = _report()
    (finding,) = rows["blindhash-operations"].blocking
    assert finding.kind == "missing_repository_credential"
    assert finding.subject == ENTRY


def test_a_mapped_owner_with_a_sealed_entry_is_ready(store):
    store.add(ENTRY)
    _map_owner()
    _workspace("blindhash-operations", OPERATOR_GH_REPOS)

    report, rows = _report()
    assert rows["blindhash-operations"].ready
    assert not [t for t in report["things"]
                if t["kind"].endswith("repository_credential")]
    assert "✓ blindhash-operations — ready" in render(report)


def test_a_non_github_remote_is_advisory_and_stays_ready(store):
    _workspace("ops", [{"host": "git.example.com", "repo": "ops/infra",
                        "mount": "/workspace/infra"}])

    report, rows = _report()
    row = rows["ops"]
    assert row.ready
    assert [f.kind for f in row.advisory] == ["machine_repository_credential"]
    assert "Fetched with this machine's SSH setup" in render(report)


def test_a_local_repository_yields_nothing(store):
    _workspace("notes", [{"local": True, "mount": "/workspace/notes"}])

    _report_, rows = _report()
    row = rows["notes"]
    assert row.ready
    assert not [f for f in (*row.blocking, *row.advisory)
                if f.kind.endswith("repository_credential")]


def test_an_entry_named_by_another_computers_name_for_the_organization_is_this_ones(store):
    """The mapping row is everybody's; its writer may call the organization
    otherwise. Looked for, and named, is the entry a member here can add."""
    settings_ops.add_setting(
        "autonomy.github.credential", 1, "operator-gh", {"credential": "harbor:github-pat"},
        org=ORG, state="raw")
    _workspace("ops", OPERATOR_GH_REPOS)
    [thing] = _things_missing(org_readiness(ORG))
    assert thing["subject"] == ENTRY and "harbor" not in str(thing)
    store.add("harbor:github-pat")
    assert not org_readiness(ORG)[0].ready
    store.add(ENTRY)
    assert org_readiness(ORG)[0].ready


def test_a_secret_the_member_adds_themselves_carries_its_step(store):
    from tools.dashboard.server import _with_what_they_can_add

    _workspace("ops", OPERATOR_GH_REPOS)
    add = lambda: [t.get("add") for t in _with_what_they_can_add(_things_missing(org_readiness(ORG)), ORG)]
    assert set(map(str, add())) == {"None"}  # no entry named for the owner: not the member's to fix
    _map_owner()
    assert add() == [None]  # the organization doesn't say how to get it
    said = {"title": "GitHub token", "description": "d", "kind": "github-token", "scope": "member",
            "tier": "audited", "access": "dashboard"}
    settings_ops.add_setting("autonomy.vault.definition", 1, "github-pat", said, org=ORG, state="raw")
    assert add() == [{"entry": ENTRY, "title": "GitHub token"}]
    store.add(ENTRY)
    assert add() == []


def test_only_what_github_wants_a_sign_in_for_needs_a_token(store, monkeypatch):
    asked = []

    def ask(slugs, within):
        asked.append((sorted(slugs), within))
        return {s: {"operator-gh/blindhash": True}.get(s) for s in slugs}
    monkeypatch.setattr(public_repos, "ask", ask)
    _workspace("ops", OPERATOR_GH_REPOS)
    _workspace("open", OPERATOR_GH_REPOS[:1])
    _workspace("elsewhere", [{"host": "gitlab.example.com", "repo": "x/y", "mount": "/x"}])
    report, rows = _report()
    # public: nothing is missing, with or without a token named for its owner
    assert rows["open"].ready and not rows["open"].blocking
    # no answer: neither asked for a token nor called ready, and it says so
    [thing] = [t for t in report["things"] if t["kind"] == "repository_unchecked"]
    assert (thing["subject"], thing["needed_by"], thing["severity"]) == ("operator-gh/infra", ["ops"], "advisory")
    assert not rows["ops"].ready and not rows["ops"].blocking
    assert "missing_repository_credential" not in str(report["things"])
    text = render(report)
    assert "Couldn't be checked" in text and "graph vault" not in text and "Not answered" in text
    # asked once for all of them, two seconds at most, and only for GitHub's
    assert asked == [(["operator-gh/blindhash", "operator-gh/infra"], 2.0)]


def test_github_is_not_asked_where_no_token_is_missing(store, monkeypatch):
    monkeypatch.setattr(public_repos, "ask", lambda *a, **kw: 1 / 0)
    _workspace("ops", OPERATOR_GH_REPOS)
    _map_owner()
    store.add(ENTRY)
    assert org_readiness(ORG)[0].ready
