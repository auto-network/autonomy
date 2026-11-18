"""autonomy.workspace repositories (auto-s7gzj): readiness reports a GitHub
repository the launch has no token for as a blocking
missing_repository_credential, a repository on another host as an advisory
machine_repository_credential, and a local repository not at all. Settings
reads and an existence probe only -- no network, nothing decrypted."""

from __future__ import annotations

import pytest

from tools.graph.schemas import workspace as ws
from tools.graph.schemas.workspace import (
    WorkspaceV1, WorkspaceV2, repository_credential_findings,
)

OWNER_ROW = {"payload": {"credential": "blindhash:github-pat"}}


def _repo(slug, host="github.com", **extra):
    return {"host": host, "repo": slug, "mount": f"/workspace/{slug}", **extra}


def _reader(rows):
    """A ``read_set_key`` stand-in: ``rows`` maps (set_id, key, org) -> row."""
    calls = []

    def read(set_id, key, *, org, peers=None):
        calls.append((set_id, key, org, peers))
        return rows.get((set_id, key, org))

    read.calls = calls
    return read


MAPPED = {("autonomy.github.credential", "operator-gh", "blindhash"): OWNER_ROW}


def test_an_unmapped_owner_is_one_blocking_finding_per_repository():
    repos = [_repo("operator-gh/blindhash"), _repo("operator-gh/infra")]
    findings = repository_credential_findings(
        repos, "blindhash", read=_reader({}), exists=lambda key: True)
    assert [f.kind for f in findings] == ["missing_repository_credential"] * 2
    assert [f.severity for f in findings] == ["blocking"] * 2
    assert [f.field for f in findings] == ["repos[0]", "repos[1]"]
    assert [f.name for f in findings] == ["operator-gh/blindhash", "operator-gh/infra"]
    first = findings[0]
    assert first.subject == "operator-gh"
    assert "'operator-gh'" in first.detail and "autonomy.github.credential" in first.detail
    # How to get names the mapping row to add and sealing the entry.
    assert ("graph set add autonomy.github.credential#1 --key operator-gh "
            "--org blindhash --inline '{\"credential\": \"blindhash:<entry>\"}'"
            ) in first.help
    assert "--tier audited" in first.help


def test_a_mapped_owner_whose_entry_is_unsealed_names_the_entry():
    probed = []
    (finding,) = repository_credential_findings(
        [_repo("operator-gh/blindhash")], "blindhash", read=_reader(MAPPED),
        exists=lambda key: probed.append(key) or False)
    assert probed == ["blindhash:github-pat"]
    assert finding.kind == "missing_repository_credential"
    assert finding.severity == "blocking"
    assert finding.subject == "blindhash:github-pat"
    assert "'blindhash:github-pat'" in finding.detail
    assert "graph vault request github-pat --org blindhash --tier audited" in finding.help


def test_a_mapped_owner_with_a_sealed_entry_is_ready():
    read = _reader(MAPPED)
    assert repository_credential_findings(
        [_repo("operator-gh/blindhash")], "blindhash", read=read,
        exists=lambda key: key == "blindhash:github-pat") == []
    # The mapping is read in the workspace's own org, no peers.
    assert read.calls == [("autonomy.github.credential", "operator-gh", "blindhash", [])]


def test_an_ssh_alias_of_github_is_github():
    """``github-autonomy`` reaches GitHub with the owner's token at launch,
    so it needs the mapping too."""
    (finding,) = repository_credential_findings(
        [_repo("operator-gh/blindhash", host="github-autonomy")], "blindhash",
        read=_reader({}), exists=lambda key: True)
    assert finding.kind == "missing_repository_credential"


def test_a_non_github_remote_is_one_advisory_finding():
    (finding,) = repository_credential_findings(
        [_repo("ops/infra", host="git.example.com")], "blindhash",
        read=_reader({}), exists=lambda key: pytest.fail("no vault probe"))
    assert finding.kind == "machine_repository_credential"
    assert finding.severity == "advisory"
    assert finding.subject == "git.example.com:ops/infra"
    assert finding.help


@pytest.mark.parametrize("repo", [
    {"local": True, "mount": "/workspace/notes"},
    {"local_path": "/srv/repos/notes", "mount": "/workspace/notes"},   # rev-1 deprecated form
])
def test_a_local_repository_needs_no_credential(repo):
    read = _reader({})
    assert repository_credential_findings(
        [repo], "blindhash", read=read,
        exists=lambda key: pytest.fail("no vault probe")) == []
    assert read.calls == []


@pytest.mark.parametrize("schema", [WorkspaceV1, WorkspaceV2])
def test_the_readiness_hook_walks_repos_beside_vault_links(schema, monkeypatch):
    monkeypatch.setattr(ws, "audited_entry_exists", lambda key: False)
    payload = {"name": "w", "image": "i", "repos": [
        _repo("operator-gh/blindhash"), {"local": True, "mount": "/workspace/n"},
        _repo("ops/infra", host="git.example.com")]}
    findings = schema.readiness_findings(
        key="blindhash-operations", payload=payload, org="blindhash",
        read=_reader({}))
    assert [(f.kind, f.field) for f in findings] == [
        ("missing_repository_credential", "repos[0]"),
        ("machine_repository_credential", "repos[2]"),
    ]


def test_the_doctor_and_the_health_screen_label_both_kinds():
    from pathlib import Path

    from tools.graph.workspace_doctor_cmd import KIND_LABELS

    js = (Path(__file__).resolve().parents[2]
          / "dashboard/static/js/org-settings.js").read_text()
    skill = (Path(__file__).resolve().parents[3]
             / ".agents/skills/workspace-setup/SKILL.md").read_text()
    for kind in ("missing_repository_credential", "machine_repository_credential"):
        assert kind in KIND_LABELS
        assert f"{kind}: " in js
        assert f"(`{kind}`)" in skill
