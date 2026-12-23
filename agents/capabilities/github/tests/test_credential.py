"""The dashboard's GitHub credential: audited vault entry chosen by owner.

auto-0zlbj (decision D1, graph://96a69f45-524). The organization's
``autonomy.github.credential`` Setting maps a repository owner to an
audited vault entry; the token comes only from the vault, a missing
mapping or a cold vault is an error naming owner and entry, and there is
no environment or file fallback.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agents.capabilities.github import probe as gp
from agents.capabilities.github import service as wg
from agents.workspace_manager import WorktreeState
from tools.dashboard import gh_broker
from tools.graph import settings_ops
from tools.graph.schemas.github_credential import SET_ID
from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID

TOKEN = "github_pat_SEKRIT0123456789"


class FakeStore:
    """``read_set_key`` over a dict of ``(set_id, key, org) -> row``.

    Records every read so a test can assert nothing else was consulted.
    """

    def __init__(self, rows: dict):
        self.rows = rows
        self.reads: list[tuple] = []

    def read_set_key(self, set_id, key, *, org, peers=None):
        self.reads.append((set_id, key, org, peers))
        return self.rows.get((set_id, key, org))


def _map(owner, credential, org):
    return {(SET_ID, owner, org): {"payload": {"credential": credential}}}


def _vault(entry, org, value=TOKEN):
    return {(VAULT_AUDITED_SET_ID, entry, org): {"payload": {"value": value}}}


def _cold(entry, org, reason="no_key_holder"):
    return {(VAULT_AUDITED_SET_ID, entry, org): {
        "payload": None,
        "vault_error": {"reason": reason, "message": "delegate not warm"},
    }}


@pytest.fixture
def store(monkeypatch):
    def install(*parts):
        rows = {}
        for part in parts:
            rows.update(part)
        fake = FakeStore(rows)
        monkeypatch.setattr(settings_ops, "read_set_key", fake.read_set_key)
        return fake
    return install


# ── the mapping ───────────────────────────────────────────────────────


def test_owner_resolves_to_its_mapped_vault_entry(store):
    fake = store(
        _map("anchore", "anchore:github.token", "anchore"),
        _map("operator-gh", "anchore:github.token.scanner-db-fork", "anchore"),
        _vault("anchore:github.token", "anchore", "org-token\n"),
        _vault("anchore:github.token.scanner-db-fork", "anchore", "fork-token"),
    )

    assert wg.github_token_for_owner("anchore", org="anchore") == "org-token"
    assert wg.github_token_for_owner("operator-gh", org="anchore") == "fork-token"
    # Every read is scoped to the acting organization, with no peers.
    assert fake.reads == [
        (SET_ID, "anchore", "anchore", []),
        (VAULT_AUDITED_SET_ID, "anchore:github.token", "anchore", []),
        (SET_ID, "operator-gh", "anchore", []),
        (VAULT_AUDITED_SET_ID, "anchore:github.token.scanner-db-fork", "anchore", []),
    ]


def test_another_organizations_mapping_is_not_used(store):
    store(
        _map("anchore", "anchore:github.token", "anchore"),
        _vault("anchore:github.token", "anchore"),
    )
    with pytest.raises(wg.GithubCredentialError) as err:
        wg.github_token_for_owner("anchore", org="autonomy")
    assert not err.value.mapped


def test_missing_mapping_names_the_owner_and_the_setting(store):
    store()
    with pytest.raises(wg.GithubCredentialError) as err:
        wg.github_token_for_owner("autonomy-sandbox", org="autonomy")
    msg = str(err.value)
    assert "'autonomy-sandbox'" in msg and SET_ID in msg and "'autonomy'" in msg
    assert err.value.owner == "autonomy-sandbox"
    assert not err.value.mapped


def test_no_organization_named_resolves_nothing(store):
    fake = store(_map("anchore", "anchore:github.token", "anchore"),
                 _vault("anchore:github.token", "anchore"))
    with pytest.raises(wg.GithubCredentialError):
        wg.github_token_for_owner("anchore", org=None)
    assert fake.reads == []


# ── the vault ─────────────────────────────────────────────────────────


def test_cold_vault_names_owner_and_entry_and_fails_closed(store):
    store(
        _map("autonomy-sandbox", "autonomy:github.token.autonomy-sandbox", "autonomy"),
        _cold("autonomy:github.token.autonomy-sandbox", "autonomy"),
    )
    with pytest.raises(wg.GithubCredentialError) as err:
        wg.github_token_for_owner("autonomy-sandbox", org="autonomy")
    msg = str(err.value)
    assert "'autonomy-sandbox'" in msg
    assert "'autonomy:github.token.autonomy-sandbox'" in msg
    assert "no_key_holder" in msg
    assert err.value.mapped
    assert err.value.credential == "autonomy:github.token.autonomy-sandbox"


def test_mapped_entry_absent_from_the_vault_names_owner_and_entry(store):
    store(_map("anchore", "anchore:github.token", "anchore"))
    with pytest.raises(wg.GithubCredentialError) as err:
        wg.github_token_for_owner("anchore", org="anchore")
    assert "'anchore'" in str(err.value)
    assert "'anchore:github.token'" in str(err.value)
    assert err.value.mapped


@pytest.mark.parametrize("parts, problem", [
    ([], "unmapped"),
    ([_map("library", "library:github.token", "library")], "absent"),
    ([_map("library", "library:github.token", "library"), _cold("library:github.token", "library")], "locked"),
    # a damaged entry is neither: nobody is told to unlock or to add it
    ([_map("library", "library:github.token", "library"),
      _cold("library:github.token", "library", "decryption_failed")], None),
])
def test_the_error_says_what_is_the_matter(store, parts, problem):
    store(*parts)
    with pytest.raises(wg.GithubCredentialError) as err:
        wg.github_token_for_owner("library", org="library")
    assert err.value.problem == problem


def test_the_organization_may_have_another_name_on_this_computer(store):
    """The row is everybody's and names the entry by its writer's name for the
    organization; here it is this computer's own name (seen 2026-12-23)."""
    fake = store(_map("library", "library:github.token", "harbor-library"),
                 _vault("harbor-library:github.token", "harbor-library", "here"),
                 _vault("library:github.token", "harbor-library", "another's"))
    assert wg.github_token_for_owner("library", org="harbor-library") == "here"
    assert (VAULT_AUDITED_SET_ID, "library:github.token", "harbor-library", []) not in fake.reads
    with pytest.raises(wg.GithubCredentialError) as err:
        store(_map("library", "library:github.token", "harbor-library"))
        wg.github_token_for_owner("library", org="harbor-library")
    assert (err.value.problem, err.value.credential) == ("absent", "harbor-library:github.token")


def test_no_environment_fallback(store, monkeypatch):
    """A token in the environment never stands in for the vault, and no set
    but the mapping and the vault is consulted."""
    monkeypatch.setenv("GH_TOKEN", "env-token")
    monkeypatch.setenv("GITHUB_TOKEN", "env-token")
    fake = store(
        _map("anchore", "anchore:github.token", "anchore"),
        _cold("anchore:github.token", "anchore"),
    )
    with pytest.raises(wg.GithubCredentialError):
        wg.github_token_for_owner("anchore", org="anchore")
    assert {r[0] for r in fake.reads} == {SET_ID, VAULT_AUDITED_SET_ID}
    assert not hasattr(wg, "github_host_token")


# ── host-mode execution ───────────────────────────────────────────────


def _row(live: bool) -> WorktreeState:
    return WorktreeState(
        session_name="auto-x",
        repo_name="sandbox-app",
        worktree_path=Path("/tmp/worktrees/auto-x/sandbox-app"),
        managed_clone=Path("/tmp/repos/sandbox-app.git"),
        branch="session/auto-x",
        commits_ahead=1,
        is_dirty=False,
        ff_eligible=True,
        clone_stale=False,
        rebase_required=False,
        session_live=live,
    )


class Recorder:
    """Stands in for gh: the container path (``service.run_cli``) and the
    host path (the gh broker's runner, ``gh_broker._run_gh``)."""

    def __init__(self, result=("{}", "", 0, False)):
        self.calls, self.envs, self.homes, self.result = [], [], [], result

    async def run_cli(self, cmd, *, timeout=30, env=None):
        self.calls.append(list(cmd))
        self.envs.append(env)
        return self.result

    def run_gh(self, args, env, cwd, timeout, secrets=()):
        self.calls.append(["gh", *args])
        self.envs.append(env)
        self.homes.append(Path(env["HOME"]).is_dir())
        out, err, code, timed_out = self.result
        return code, out.encode(), err, timed_out

    def install(self, monkeypatch):
        monkeypatch.setattr(wg, "run_cli", self.run_cli)
        monkeypatch.setattr(gh_broker, "_run_gh", self.run_gh)
        return self


def _sandbox_slug(monkeypatch):
    monkeypatch.setattr(
        wg, "derive_repo_host_and_slug",
        lambda _p: ("github.com", "autonomy-sandbox/sandbox-app"),
    )


def test_host_mode_runs_gh_with_the_owners_vault_token(store, monkeypatch):
    _sandbox_slug(monkeypatch)
    store(
        _map("autonomy-sandbox", "autonomy:github.token.autonomy-sandbox", "autonomy"),
        _vault("autonomy:github.token.autonomy-sandbox", "autonomy"),
    )
    rec = Recorder().install(monkeypatch)

    result = asyncio.run(wg.source_control_review_read_by_id_v1(
        "auto-x", "sandbox-app", org="autonomy", review_id="1", rows=[_row(False)],
    ))

    assert result.ok, result.error_message
    assert rec.calls == [["gh", "api", "-i", "/repos/autonomy-sandbox/sandbox-app/pulls/1"]]
    assert rec.envs[0]["GH_TOKEN"] == TOKEN
    assert TOKEN not in repr(result.to_dict())


def test_host_mode_gh_gets_the_brokers_environment_only(store, monkeypatch):
    """Host-mode gh runs as the broker runs it: nothing of the dashboard's
    environment but PATH, and a temporary HOME removed afterwards."""
    _sandbox_slug(monkeypatch)
    store(
        _map("autonomy-sandbox", "autonomy:github.token.autonomy-sandbox", "autonomy"),
        _vault("autonomy:github.token.autonomy-sandbox", "autonomy"),
    )
    monkeypatch.setenv("DASHBOARD_ONLY_SECRET", "must-not-reach-gh")
    rec = Recorder().install(monkeypatch)

    asyncio.run(wg.source_control_review_read_by_id_v1(
        "auto-x", "sandbox-app", org="autonomy", review_id="1", rows=[_row(False)],
    ))

    [env] = rec.envs
    assert "DASHBOARD_ONLY_SECRET" not in env
    assert env["GH_REPO"] == "autonomy-sandbox/sandbox-app"
    assert rec.homes == [True] and not Path(env["HOME"]).exists()


def test_mapped_owner_with_cold_vault_fails_without_container_fallback(store, monkeypatch):
    """A live container holding its own token is not used in place of the
    owner's mapped credential: that would act as an identity nobody chose."""
    _sandbox_slug(monkeypatch)
    store(
        _map("autonomy-sandbox", "autonomy:github.token.autonomy-sandbox", "autonomy"),
        _cold("autonomy:github.token.autonomy-sandbox", "autonomy"),
    )
    rec = Recorder().install(monkeypatch)

    result = asyncio.run(wg.source_control_review_read_by_id_v1(
        "auto-x", "sandbox-app", org="autonomy", review_id="1", rows=[_row(True)],
    ))

    assert result.failure == wg.FAILURE_NO_HOST_TOKEN
    assert "'autonomy-sandbox'" in result.error_message
    assert "'autonomy:github.token.autonomy-sandbox'" in result.error_message
    assert rec.calls == []


def test_unmapped_owner_dead_row_reports_the_missing_mapping(store, monkeypatch):
    _sandbox_slug(monkeypatch)
    store()
    result = asyncio.run(wg.source_control_review_read_by_id_v1(
        "auto-x", "sandbox-app", org="autonomy", review_id="1", rows=[_row(False)],
    ))
    assert result.failure == wg.FAILURE_NO_LIVE_ROW
    assert "'autonomy-sandbox'" in result.error_message
    assert SET_ID in result.error_message


def test_discovery_uses_the_owner_credential(store, monkeypatch):
    store(
        _map("anchore", "anchore:github.token", "anchore"),
        _vault("anchore:github.token", "anchore"),
    )
    rec = Recorder(("[]", "", 0, False)).install(monkeypatch)
    stdout, failure = asyncio.run(wg.source_control_repo_reviews_v1(
        "github.com", "anchore/widgets", org="anchore"))
    assert (stdout, failure) == ("[]", None)
    assert rec.envs[0]["GH_TOKEN"] == TOKEN

    stdout, failure = asyncio.run(wg.source_control_repo_reviews_v1(
        "github.com", "operator-gh/scanner", org="anchore"))
    assert (stdout, failure) == (None, wg.FAILURE_NO_HOST_TOKEN)


# ── the probe ─────────────────────────────────────────────────────────


def test_probe_reports_missing_mapping(store):
    store()
    res = asyncio.run(gp.probe_host_v1("autonomy-sandbox", org="autonomy"))
    assert res.state == gp.STATE_UNAVAILABLE
    assert res.missing_env == (f"{SET_ID} autonomy-sandbox",)
    assert "'autonomy-sandbox'" in res.details["error"]


def test_probe_reports_cold_vault_naming_the_entry(store):
    store(
        _map("autonomy-sandbox", "autonomy:github.token.autonomy-sandbox", "autonomy"),
        _cold("autonomy:github.token.autonomy-sandbox", "autonomy"),
    )
    res = asyncio.run(gp.probe_host_v1("autonomy-sandbox", org="autonomy"))
    assert res.state == gp.STATE_UNAVAILABLE
    assert res.missing_env == (
        f"{VAULT_AUDITED_SET_ID} autonomy:github.token.autonomy-sandbox",)
    assert res.details["credential"] == "autonomy:github.token.autonomy-sandbox"


def test_probe_ready_and_rejected(store, monkeypatch):
    store(
        _map("anchore", "anchore:github.token", "anchore"),
        _vault("anchore:github.token", "anchore"),
    )
    rec = Recorder(("Logged in", "", 0, False)).install(monkeypatch)
    res = asyncio.run(gp.probe_host_v1("anchore", org="anchore"))
    assert res.state == gp.STATE_READY
    assert rec.calls == [["gh", "auth", "status"]]
    assert rec.envs[0]["GH_TOKEN"] == TOKEN
    assert "GH_REPO" not in rec.envs[0]   # a command about no repository names none
    assert TOKEN not in repr(res.to_dict())

    rec.result = ("", "HTTP 401 Unauthorized", 1, False)
    res = asyncio.run(gp.probe_host_v1("anchore", org="anchore"))
    assert res.state == gp.STATE_DEGRADED
    assert res.missing_env == (f"{VAULT_AUDITED_SET_ID} anchore:github.token",)
    assert TOKEN not in repr(res.to_dict())


# ── the Setting, through the real store ──────────────────────────────


@pytest.fixture
def org_dbs(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    for slug in ("anchore", "autonomy"):
        GraphDB.create_org_db(slug).close()
    yield
    GraphDB.close_all_pooled()


def test_mapping_rows_live_in_the_organizations_own_store(org_dbs):
    settings_ops.write_by_key(
        SET_ID, 1, "operator-gh",
        {"credential": "anchore:github.token.scanner-db-fork"}, org="anchore",
    )
    assert (wg.github_credential_entry("operator-gh", org="anchore")
            == "anchore:github.token.scanner-db-fork")
    with pytest.raises(wg.GithubCredentialError):
        wg.github_credential_entry("operator-gh", org="autonomy")


def test_schema_requires_the_credential_and_stays_raw():
    from tools.graph import schemas
    from tools.graph.schemas.registry import SchemaValidationError, validate_payload

    validate_payload(SET_ID, 1, {"credential": "anchore:github.token"})
    with pytest.raises(SchemaValidationError):
        validate_payload(SET_ID, 1, {})
    assert schemas.declared_home(SET_ID) == "organization"
    assert schemas.states_allowed(SET_ID, 1) == ("raw",)
