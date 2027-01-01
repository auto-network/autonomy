"""Tests for agents.workspace_manager — clones, worktrees, mount specs."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import pytest

from agents import workspace_manager as wm
from agents.workspace_settings import WorkspaceV1 as ProjectConfig, RepoMount


# ── URL parsing ────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "url, expected_host, expected_path",
    [
        ("git@github.com:anchore/widgets.git", "github.com", "anchore/widgets"),
        ("git@github.com:anchore/widgets", "github.com", "anchore/widgets"),
        ("https://github.com/foo/bar.git", "github.com", "foo/bar"),
        ("https://example.com/deep/path/repo.git", "example.com", "deep/path/repo"),
        ("ssh://git@gitlab.example.com:22/group/project.git", "gitlab.example.com", "group/project"),
    ],
)
def test_parse_repo_url(url, expected_host, expected_path):
    host, path = wm.parse_repo_url(url)
    assert host == expected_host
    assert path == expected_path


def test_parse_repo_url_rejects_garbage():
    with pytest.raises(wm.WorkspaceError, match="unrecognized git URL"):
        wm.parse_repo_url("not a url at all")


def test_managed_clone_path_layout(tmp_path):
    p = wm.managed_clone_path(
        "git@github.com:anchore/widgets.git",
        repos_dir=tmp_path,
    )
    assert p == tmp_path / "github.com" / "anchore" / "widgets.git"


# ── Local-first repos (no git remote, e.g. a git-svn mirror) ───────

def test_ensure_local_workspace_repository_is_safe_and_idempotent(tmp_path):
    root = tmp_path / "workspace-repos"

    repo, created = wm.ensure_local_workspace_repository(
        "personal", "idea-board", name="Idea Board", root=root,
    )
    again, created_again = wm.ensure_local_workspace_repository(
        "personal", "idea-board", name="Idea Board", root=root,
    )

    assert repo == root / "personal" / "idea-board"
    assert again == repo
    assert created is True
    assert created_again is False
    assert subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--is-bare-repository"],
        capture_output=True, text=True, check=True,
    ).stdout.strip() == "true"
    assert subprocess.run(
        ["git", "-C", str(repo), "show", "main:README.md"],
        capture_output=True, text=True, check=True,
    ).stdout.startswith("# Idea Board\n")

    with pytest.raises(wm.WorkspaceError, match="invalid"):
        wm.ensure_local_workspace_repository(
            "personal", "../escape", root=root,
        )


def test_api_managed_local_repo_round_trips_through_session_merge(tmp_path, monkeypatch):
    """A committed idea becomes the base of the next isolated session."""
    local_root = tmp_path / "workspace-repos"
    repo, _ = wm.ensure_local_workspace_repository(
        "personal", "idea-board", name="Idea Board", root=local_root,
    )
    monkeypatch.setattr(wm, "LOCAL_WORKSPACE_REPOS_DIR", local_root)
    monkeypatch.setattr(wm, "REPOS_DIR", tmp_path / "repos")
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"
    project = ProjectConfig(
        id="idea-board",
        name="Idea Board",
        description="",
        image="img",
        graph_project="personal",
        repos=(RepoMount.from_url(url=str(repo), mount="/workspace/repo", writable=True),),
    )

    wm.prepare_session_mounts(
        project,
        "sess-one",
        repos_dir=repos_dir,
        worktrees_dir=worktrees_dir,
    )
    first = wm._session_worktree_dir(worktrees_dir, "sess-one", "idea-board")
    assert subprocess.run(
        ["git", "-C", str(first), "config", "--get", "user.email"],
        capture_output=True, text=True, check=True,
    ).stdout.strip() == "workspace@local"
    assert wm.worktree_target_branch_name(
        "sess-one", "idea-board", "session/sess-one",
        worktrees_dir=worktrees_dir,
    ) == "main"
    # The sweep resolves the same label once per row and carries it on the
    # WorktreeState so the request-path serializer never spawns git for it
    # (auto-yq27f). It must be byte-identical to the standalone helper, even
    # for a non-autonomy managed-local repo (the git-heavy branch).
    scan_rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir)
    scan_row = next(
        r for r in scan_rows
        if r.session_name == "sess-one" and r.repo_name == "idea-board"
    )
    assert scan_row.target_branch == "main"
    assert scan_row.target_branch == wm.worktree_target_branch_name(
        "sess-one", "idea-board", scan_row.branch, worktrees_dir=worktrees_dir,
    )
    (first / "IDEAS.md").write_text("# Ideas\n\n- Durable local workspaces\n")
    subprocess.run(["git", "-C", str(first), "add", "IDEAS.md"], check=True)
    subprocess.run(
        [
            "git", "-C", str(first),
            "-c", "commit.gpgsign=false", "commit", "-q", "-m", "Save idea",
        ],
        check=True,
    )

    merged = wm.merge_session_worktree(
        "sess-one", "idea-board", worktrees_dir=worktrees_dir,
    )
    assert merged["target_repo"] == str(repo)
    assert subprocess.run(
        ["git", "-C", str(repo), "show", "main:IDEAS.md"],
        capture_output=True, text=True, check=True,
    ).stdout == "# Ideas\n\n- Durable local workspaces\n"

    wm.prepare_session_mounts(
        project,
        "sess-two",
        repos_dir=repos_dir,
        worktrees_dir=worktrees_dir,
    )
    second = wm._session_worktree_dir(worktrees_dir, "sess-two", "idea-board")
    assert (second / "IDEAS.md").read_text() == "# Ideas\n\n- Durable local workspaces\n"

@pytest.mark.parametrize(
    "url, expected",
    [
        ("/srv/checkouts/dynbench", True),
        ("/abs/path", True),
        ("git@github.com:anchore/widgets.git", False),
        ("https://github.com/foo/bar.git", False),
        ("ssh://git@gitlab.example.com:22/group/project.git", False),
        ("admin@5.161.244.118:/opt/git/infra.git", False),
    ],
)
def test_is_local_url(url, expected):
    assert wm._is_local_url(url) is expected


def test_managed_clone_path_local(tmp_path):
    p = wm.managed_clone_path("/srv/checkouts/dynbench", repos_dir=tmp_path)
    assert p == tmp_path / "local" / "srv/checkouts/dynbench.git"


def test_worktree_basename_local():
    assert wm._worktree_basename("/srv/checkouts/dynbench") == "dynbench"
    # parse_repo_url stays strict for non-URLs — only the local helpers accept paths.
    with pytest.raises(wm.WorkspaceError):
        wm.parse_repo_url("/srv/checkouts/dynbench")


def _make_local_checkout(tmp_path: Path) -> Path:
    """A non-bare git checkout with a commit and NO remote (git-svn-mirror shape)."""
    src = tmp_path / "local-checkout"
    src.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master"], cwd=src, check=True)
    subprocess.run(["git", "-C", str(src), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(src), "config", "user.name", "t"], check=True)
    (src / "Solution.sln").write_text("solution\n")
    subprocess.run(["git", "-C", str(src), "add", "Solution.sln"], check=True)
    subprocess.run([
        "git", "-C", str(src), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init",
    ], check=True)
    # Deliberately NO `git remote add origin` — this is the crux of the case.
    return src


def test_prepare_session_mounts_local_repo_no_remote(tmp_path):
    """A local checkout with no git remote provisions cleanly (option C).

    No monkeypatching of managed_clone_path/_worktree_basename: the local-path
    handling must work natively, and origin reconciliation (which would
    fail on a remote-less checkout) must be skipped.
    """
    checkout = _make_local_checkout(tmp_path)
    url = str(checkout)
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"

    proj = ProjectConfig(
        id="db", name="db", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/db", writable=True),),
    )
    mounts = wm.prepare_session_mounts(
        proj, "sess-db", repos_dir=repos_dir, worktrees_dir=worktrees_dir,
    )

    worktree = wm._session_worktree_dir(worktrees_dir, "sess-db", "local-checkout")
    clone = repos_dir / "local" / f"{url.strip('/')}.git"
    # Managed clone is self-contained under repos_dir/local/… and mounted rw.
    # (Non-bare clone, so its git dir is under .git/.)
    assert clone.exists() and (clone / ".git").exists()
    assert mounts[str(worktree)] == "/workspace/db"
    assert mounts[str(clone)] == str(clone)
    # Real worktree (not a hollow shell), on a fresh session branch, tree present.
    assert (worktree / ".git").exists()
    assert (worktree / "Solution.sln").exists()
    branch = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert branch == "session/sess-db"


# ── Clone + worktree round-trip against a local bare repo ──────────

def _empty_copy(place: Path) -> None:
    subprocess.run(["git", "init", "-q", str(place)], check=True)


def _make_upstream(tmp_path: Path) -> Path:
    """Build a bare repo with one commit so ``clone`` and ``worktree add`` work."""
    src = tmp_path / "upstream-src"
    src.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=src, check=True)
    subprocess.run(["git", "-C", str(src), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(src), "config", "user.name", "t"], check=True)
    (src / "README.md").write_text("hi\n")
    subprocess.run(["git", "-C", str(src), "add", "README.md"], check=True)
    subprocess.run([
        "git", "-C", str(src), "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", "init",
    ], check=True)

    bare = tmp_path / "upstream.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(bare)], check=True)
    return bare


def test_ensure_managed_clone_clones_then_fetches(tmp_path, monkeypatch):
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"

    # Rewrite URL → on-disk clone location mapping for test isolation.
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )

    first = wm.ensure_managed_clone(url, repos_dir=repos_dir)
    assert first.exists()
    assert (first / ".git").exists()

    # Second call should fetch, not re-clone. Easy signal: no error + same path.
    second = wm.ensure_managed_clone(url, repos_dir=repos_dir)
    assert second == first


def _git_out(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def test_ensure_managed_clone_keeps_reflog_for_synced_source_marker(tmp_path, monkeypatch):
    """auto-y30fi step 1: the synced-source marker's history is on record,
    in new clones and in clones that existed before this change."""
    upstream = _make_upstream(tmp_path)
    repos_dir = tmp_path / "repos"
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    marker = wm._managed_clone_synced_source_ref("main")

    clone = wm.ensure_managed_clone(str(upstream), repos_dir=repos_dir)
    assert _git_out(clone, "config", "core.logAllRefUpdates") == "always"
    head = _git_out(clone, "rev-parse", "HEAD")
    subprocess.run(["git", "-C", str(clone), "update-ref", marker, head], check=True)
    assert _git_out(clone, "reflog", "show", "--format=%H", marker) == head

    # An existing clone without the setting gains it on the next ensure.
    subprocess.run(["git", "-C", str(clone), "config", "--unset", "core.logAllRefUpdates"],
                   check=True)
    wm.ensure_managed_clone(str(upstream), repos_dir=repos_dir)
    assert _git_out(clone, "config", "core.logAllRefUpdates") == "always"


def test_reset_to_origin_logs_local_remote_and_marker_to_dashboard_log(tmp_path, caplog):
    """auto-y30fi step 1: the reset message carries local, remote and marker
    values, on a logger the log channels leave in the catch-all dashboard.log."""
    from tools.dashboard import log_channels

    upstream = _make_upstream(tmp_path)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(upstream), str(clone)], check=True)
    for key, value in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", str(clone), "config", key, value], check=True)
    base = _git_out(clone, "rev-parse", "HEAD")

    def commit(name: str) -> str:
        (clone / name).write_text(name)
        subprocess.run(["git", "-C", str(clone), "add", name], check=True)
        subprocess.run(["git", "-C", str(clone), "-c", "commit.gpgsign=false",
                        "commit", "-q", "-m", name], check=True)
        return _git_out(clone, "rev-parse", "HEAD")

    subprocess.run(["git", "-C", str(clone), "config", "core.logAllRefUpdates", "always"],
                   check=True)  # as ensure_managed_clone sets it
    marker = wm._managed_clone_synced_source_ref("main")
    subprocess.run(["git", "-C", str(clone), "update-ref", "-m", "first sync", marker, base],
                   check=True)
    marked = commit("marked.txt")
    subprocess.run(["git", "-C", str(clone), "update-ref", "-m", "second sync", marker, marked],
                   check=True)
    local = commit("unmarked.txt")  # local moves past the marker: not preserved

    with caplog.at_level(logging.INFO, logger="agents.managed_clone"):
        wm._refresh_local_branch_from_remote(clone, "main")

    assert _git_out(clone, "rev-parse", "refs/heads/main") == base
    [record] = [r for r in caplog.records if "back to origin" in r.getMessage()]
    message = record.getMessage()
    assert f"local={local}" in message
    assert f"remote={base}" in message
    assert f"marker={marked}" in message
    # The marker's history, newest first, read before the clear deleted it.
    history = message.split("marker_reflog=[", 1)[1]
    assert history.index(f"{marked[:7]}") < history.index(f"{base[:7]}")
    assert "second sync" in history and "first sync" in history
    assert _git_out(clone, "reflog", "show", "--all").count("sync") == 0
    assert log_channels.channel_for(record.name) == log_channels.CATCH_ALL


def test_ensure_managed_clone_fetches_one_clone_at_a_time(tmp_path, monkeypatch):
    """Parallel launches of one workspace must not fetch into one clone at
    once (git ref-lock races); different clones still fetch together."""
    import threading
    import time

    repos_dir = tmp_path / "repos"
    for name in ("a", "b"):
        _empty_copy(repos_dir / name)
    monkeypatch.setattr(wm, "managed_clone_path", lambda u, *, repos_dir: repos_dir / u)
    monkeypatch.setattr(wm, "_repo_default_branch", lambda _p: None)
    active: dict[str, int] = {"a": 0, "b": 0}
    peak: dict[str, int] = {"a": 0, "b": 0}
    guard = threading.Lock()

    def fake_git(args, *, cwd=None, timeout=600, **_more):
        with guard:
            active[cwd.name] += 1
            peak[cwd.name] = max(peak[cwd.name], active[cwd.name])
        time.sleep(0.05)
        with guard:
            active[cwd.name] -= 1
        return ""

    monkeypatch.setattr(wm, "_run_git", fake_git)
    threads = [threading.Thread(target=wm.ensure_managed_clone, args=(u,),
                                kwargs={"repos_dir": repos_dir})
               for u in ("a", "a", "a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert peak == {"a": 1, "b": 1}


# ── Launch fetch credential: owner-mapped vault token (auto-4kn86) ──

def _fake_owner_credentials(monkeypatch, *, mapped, token="tok-sekrit", opened=True):
    """Map ``(owner, org)`` pairs in ``mapped`` to a vault entry; the token
    opens unless ``opened`` is False."""
    from agents.capabilities.github import service

    def entry(owner, *, org):
        if (owner, org) in mapped:
            return f"{org}:github.token"
        raise service.GithubCredentialError(f"no mapping for {owner!r}", owner=owner)

    def token_for(owner, *, org):
        credential = entry(owner, org=org)
        if not opened:
            raise service.GithubCredentialError(
                f"{credential!r} did not open; unlock the vault",
                owner=owner, credential=credential)
        return token

    monkeypatch.setattr(service, "github_credential_entry", entry)
    monkeypatch.setattr(service, "github_token_for_owner", token_for)


def _a_clone_of(url, repos_dir):
    """A managed clone as a first launch leaves it: it knows where it is from."""
    clone = wm.managed_clone_path(url, repos_dir=repos_dir)
    clone.mkdir(parents=True)
    for args in (["init", "-q"], ["remote", "add", "origin", url]):
        subprocess.run(["git", *args], cwd=clone, check=True)


def _record_git(monkeypatch):
    calls = []

    def fake_git(args, *, cwd=None, timeout=600, **kw):
        if args[0] == "config":  # local clone config, not a fetch
            return ""
        calls.append((args, kw))
        if args[0] == "clone":
            _empty_copy(Path(args[-1]))
        return ""

    monkeypatch.setattr(wm, "_run_git", fake_git)
    monkeypatch.setattr(wm, "_repo_default_branch", lambda _p: None)
    return calls


@pytest.mark.parametrize("existing", [False, True], ids=["clone", "fetch"])
def test_ensure_managed_clone_mapped_owner_fetches_with_vault_token(
        tmp_path, monkeypatch, existing):
    """An owner the workspace's org maps in autonomy.github.credential is
    fetched over https with that owner's vault token."""
    _fake_owner_credentials(monkeypatch, mapped={("anchore", "anchore")})
    calls = _record_git(monkeypatch)
    url = "git@github.com:anchore/widgets.git"
    if existing:
        _a_clone_of(url, tmp_path)

    wm.ensure_managed_clone(url, repos_dir=tmp_path, org="anchore")

    [(args, kw)] = calls
    assert args[0] == ("fetch" if existing else "clone")
    if not existing:
        assert url in args  # origin stays as configured
    env = kw["env"]
    assert "tok-sekrit" in kw["secrets"]
    assert "tok-sekrit" not in " ".join(args)
    pairs = {(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
             for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert ("url.https://github.com/.insteadOf", "git@github.com:") in pairs
    assert ("url.https://github.com/.insteadOf", "ssh://git@github.com/") in pairs
    assert any(k == "http.https://github.com/.extraHeader" for k, _ in pairs)
    # the real git resolves the configured SSH origin to https under that env
    out = subprocess.run(["git", "ls-remote", "--get-url", url], env=env, cwd="/",
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "https://github.com/anchore/widgets.git"


def test_owner_git_auth_alias_host_fetches_github_with_vault_token(monkeypatch):
    """An origin on a github-* ssh-config alias (coordinator ruling P2 = A,
    2026-11-01) is GitHub: the mapped owner's token reaches
    https://github.com/, and the real git resolves the alias origin there."""
    _fake_owner_credentials(monkeypatch, mapped={("auto-network", "autonomy")})
    url = "git@github-autonomy:auto-network/autonomy.git"

    auth = wm._owner_git_auth(url, "autonomy")

    env = auth["env"]
    assert "tok-sekrit" in auth["secrets"]
    pairs = {(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
             for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert any(k == "http.https://github.com/.extraHeader" for k, _ in pairs)
    for alias in (url, "ssh://git@github-autonomy/auto-network/autonomy.git"):
        out = subprocess.run(["git", "ls-remote", "--get-url", alias], env=env, cwd="/",
                             capture_output=True, text=True, check=True).stdout.strip()
        assert out == "https://github.com/auto-network/autonomy.git"


@pytest.mark.parametrize("org, url", [
    ("anchore", "git@github.com:auto-network/autonomy.git"),   # owner not mapped
    (None, "git@github.com:anchore/widgets.git"),           # no org named
    ("autonomy", "git@github.com:anchore/widgets.git"),     # another org's mapping
    ("anchore", "git@gitlab.example.com:anchore/widgets.git"),  # not GitHub
])
def test_ensure_managed_clone_unmapped_owner_fetches_with_no_credential(
        tmp_path, monkeypatch, org, url):
    """No mapping: the fetch runs as configured, with no token read and no
    environment of its own."""
    _fake_owner_credentials(monkeypatch, mapped={("anchore", "anchore")}, opened=False)
    calls = _record_git(monkeypatch)
    _a_clone_of(url, tmp_path)

    wm.ensure_managed_clone(url, repos_dir=tmp_path, org=org)

    (args, given), = calls
    assert args == ["fetch", "origin", "--prune"] and not {"env", "secrets"} & set(given)


def test_ensure_managed_clone_mapped_owner_unopened_vault_fails_naming_entry(
        tmp_path, monkeypatch):
    """A mapped owner whose entry does not open fails the launch; it does not
    fetch without the token."""
    _fake_owner_credentials(monkeypatch, mapped={("anchore", "anchore")}, opened=False)
    calls = _record_git(monkeypatch)
    with pytest.raises(wm.WorkspaceError, match="anchore:github.token.*unlock the vault"):
        wm.ensure_managed_clone("git@github.com:anchore/widgets.git",
                                repos_dir=tmp_path, org="anchore")
    assert calls == []


# ── what a person is told when the code can't be fetched (seen 2026-12-23) ──

DEFINED = {"title": "GitHub token", "scope": "member", "tier": "audited", "onboard": False}


PRIVATE = "fatal: could not read Username for 'https://github.com': terminal prompts disabled"


def _library(monkeypatch, *, rows, definition=DEFINED, git_says=None):
    """An organization over a store of *rows*, and a git that says *git_says*."""
    from tools.graph import org_ops, settings_ops
    from tools.graph.schemas import vault_definition

    monkeypatch.setattr(settings_ops, "read_set_key", lambda set_id, key, **kw: rows.get(set_id))
    monkeypatch.setattr(vault_definition, "read_definition", lambda org, name, **kw: (
        definition if (org, name) == ("library", "github.token") else None))
    monkeypatch.setattr(org_ops, "show_org", lambda slug: {"identity": {"payload": {"name": "Lending Library"}}})

    def git(args, **kw):
        if git_says is None or args[0] == "config":
            return ""
        raise wm.WorkspaceError(f"git {' '.join(args)} failed (rc=128): {git_says}")
    monkeypatch.setattr(wm, "_run_git", git)


def _needs(monkeypatch, tmp_path, **kw):
    """The real fetch for library/widgets; the failure."""
    _library(monkeypatch, **kw)
    with pytest.raises(wm.WorkspaceError) as err:
        wm.ensure_managed_clone("git@github.com:library/widgets.git", repos_dir=tmp_path, org="library")
    return err.value


MAPPED = {"autonomy.github.credential": {"payload": {"credential": "library:github.token"}}}
NAMES = {"org": "Lending Library", "secret": "GitHub token", "entry": "library:github.token"}


def test_a_missing_token_is_named_with_its_organization(monkeypatch, tmp_path):
    failed = _needs(monkeypatch, tmp_path, rows=MAPPED, git_says=PRIVATE)
    assert (failed.kind, failed.about) == ("secret-missing", NAMES)
    assert "library:github.token" in str(failed)  # the log keeps the detail


def test_it_is_named_as_this_computer_calls_the_organization(monkeypatch, tmp_path):
    """So its button opens the step of an organization that is here."""
    elsewhere = {"autonomy.github.credential": {"payload": {"credential": "harbor:github.token"}}}
    failed = _needs(monkeypatch, tmp_path, rows=elsewhere, git_says=PRIVATE)
    assert (failed.kind, failed.about) == ("secret-missing", NAMES)


@pytest.mark.parametrize("definition", [None, {**DEFINED, "scope": "organization"}])
def test_a_token_no_member_can_add_offers_no_step(monkeypatch, tmp_path, definition):
    assert _needs(monkeypatch, tmp_path, rows=MAPPED, definition=definition, git_says=PRIVATE).kind == "secret-not-described"


def test_a_locked_vault_is_not_a_missing_token(monkeypatch, tmp_path):
    locked = {"autonomy.vault.audited": {"payload": None, "vault_error": {"reason": "no_key_holder"}}}
    failed = _needs(monkeypatch, tmp_path, rows={**MAPPED, **locked}, git_says=PRIVATE)
    assert (failed.kind, failed.about) == ("secret-locked", NAMES)


LOCKED = {"autonomy.vault.audited": {"payload": None, "vault_error": {"reason": "no_key_holder"}}}


@pytest.mark.parametrize("rows", [MAPPED, {**MAPPED, **LOCKED}], ids=["missing", "locked"])
def test_a_public_repository_is_fetched_without_its_token(monkeypatch, tmp_path, rows):
    """Seen 2026-12-24: a new computer's first session stopped for a token,
    though the organization's repository is public."""
    _library(monkeypatch, rows=rows)
    calls = _record_git(monkeypatch)
    url = "git@github-library:library/widgets.git"

    wm.ensure_managed_clone(url, repos_dir=tmp_path, org="library")

    args, kw = calls[0]
    assert args[:2] == ["clone", url] and not kw["secrets"]
    env = kw["env"]
    pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert not any(v for k, v in pairs.items() if k.endswith("extraHeader"))
    out = subprocess.run(["git", "ls-remote", "--get-url", url], env=env, cwd="/",
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "https://github.com/library/widgets.git"


def test_no_other_sign_in_of_the_computer_slips_in(monkeypatch, tmp_path):
    """The real git against a server that wants a sign-in: a ~/.netrc and an
    askpass program are there, and neither is used."""
    import http.server
    import threading

    sent = []

    class Wants(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            sent.append(self.headers.get("Authorization"))
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Wants)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / ".netrc").write_text("machine 127.0.0.1 login somebody password else\n")
    (tmp_path / ".netrc").chmod(0o600)
    ask = tmp_path / "ask"
    ask.write_text("#!/bin/sh\necho somebody\n")
    ask.chmod(0o755)
    (tmp_path / ".gitconfig").write_text(f'[url "http://127.0.0.1:{server.server_port}/"]\n'
                                         "\tinsteadOf = https://github.com/library/\n"
                                         f"[core]\n\taskPass = {ask}\n[credential]\n\thelper = store\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    for name in ("GIT_ASKPASS", "SSH_ASKPASS"):
        monkeypatch.setenv(name, str(ask))
    try:
        with pytest.raises(wm.WorkspaceError, match="could not read Username"):
            wm._run_git(["ls-remote", "https://github.com/library/widgets.git"], timeout=30,
                        **wm._token_git_auth("github.com", None))
    finally:
        server.shutdown()
    assert sent and set(sent) == {None}


def test_a_fetch_that_fails_otherwise_does_not_ask_for_the_token(monkeypatch, tmp_path):
    failed = _needs(monkeypatch, tmp_path, rows=MAPPED,
                    git_says="fatal: unable to access 'https://github.com/': Could not resolve host: github.com")
    assert failed.kind == "code-not-fetched" and "Could not resolve host" in str(failed)
    assert failed.about == {"said": "unable to access 'https://github.com/': Could not resolve host: github.com"}


def test_a_damaged_token_keeps_the_general_sentence(monkeypatch, tmp_path):
    damaged = {"autonomy.vault.audited": {"payload": None, "vault_error": {"reason": "decryption_failed"}}}
    assert getattr(_needs(monkeypatch, tmp_path, rows={**MAPPED, **damaged}), "kind", None) is None


@pytest.mark.parametrize("git_says, kind", [
    # git's own words, from a private repository without a sign-in
    ("fatal: could not read Username for 'https://github.com': No such device or address", "github-no-token-named"),
    ("git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.",
     "github-no-token-named"),
    ("Host key verification failed.\nfatal: Could not read from remote repository.", "github-no-token-named"),
    ("fatal: unable to access 'https://github.com/': Could not resolve host: github.com", "code-not-fetched"),
])
def test_no_token_named_is_said_only_when_github_asks_for_one(monkeypatch, tmp_path, git_says, kind):
    assert getattr(_needs(monkeypatch, tmp_path, rows={}, git_says=git_says), "kind", None) == kind


NO_KEY = "Host key verification failed.\nfatal: Could not read from remote repository."
WANTS_ONE = "fatal: could not read Username for 'https://github.com': terminal prompts disabled"
NO_ALIAS = ("ssh: Could not resolve hostname github-library: Name or service not known\n"
            "fatal: Could not read from remote repository.")
OFFLINE = "fatal: unable to access 'https://github.com/': Could not resolve host: github.com"


@pytest.mark.parametrize("url, over_ssh, over_https, kind, tries", [
    # a new computer has no SSH key, and a public repository needs none
    ("git@github.com:library/widgets.git", NO_KEY, None, "fetched", 2),
    ("git@github.com:library/widgets.git", None, None, "fetched", 1),
    ("git@github.com:library/widgets.git", NO_KEY, WANTS_ONE, "github-no-token-named", 2),
    ("git@github.com:library/widgets.git", NO_KEY, OFFLINE, "code-not-fetched", 2),
    # an alias of ours in the address exists on nobody else's computer: https first
    ("git@github-library:library/widgets.git", NO_ALIAS, None, "fetched", 1),
    ("ssh://git@github-library/library/widgets.git", NO_ALIAS, WANTS_ONE, "github-no-token-named", 2),
    ("git@github-library:library/widgets.git", NO_ALIAS, OFFLINE, "code-not-fetched", 1),
    # where it does exist, its key still opens a private one
    ("git@github-library:library/widgets.git", None, WANTS_ONE, "fetched", 2),
    # github.com itself can't be found: there is no network
    ("git@github.com:library/widgets.git", NO_ALIAS.replace("github-library", "github.com"), None, "code-not-fetched", 1),
    # asked without a sign-in already, or not GitHub's to answer
    ("https://github.com/library/widgets.git", WANTS_ONE, None, "github-no-token-named", 1),
    ("git@gitlab.example.com:library/widgets.git", NO_KEY, None, "code-not-fetched", 1),
    ("git@github.com:library/widgets.git", OFFLINE, None, "code-not-fetched", 1),
])
def test_an_owner_without_a_token_is_tried_once_without_a_sign_in(
        monkeypatch, tmp_path, url, over_ssh, over_https, kind, tries):
    from tools.graph import org_ops, settings_ops

    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **kw: None)
    monkeypatch.setattr(org_ops, "show_org", lambda slug: None)
    seen = []

    def git(args, **kw):
        if args[0] == "config":
            return ""
        seen.append(kw.get("env"))
        said = over_https if kw.get("env") else over_ssh
        if said:
            raise wm.WorkspaceError(f"git {args[0]} failed (rc=128): {said}")
        _empty_copy(Path(args[-1]))  # the clone
        return ""
    monkeypatch.setattr(wm, "_run_git", git)
    try:
        wm.ensure_managed_clone(url, repos_dir=tmp_path, org="library")
        got = "fetched"
    except wm.WorkspaceError as failed:
        got = getattr(failed, "kind", None)
    assert (got, len(seen)) == (kind, tries)
    for env in filter(None, seen):
        given = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        assert given["credential.helper"] == "" and not any(v for k, v in given.items() if "extraHeader" in k)


def test_run_git_scrubs_secrets_from_errors(tmp_path):
    _empty_copy(tmp_path / "copy")
    with pytest.raises(wm.WorkspaceError) as exc:
        wm._run_git(["fetch", "https://x-access-token:tok-sekrit@127.0.0.1:1/r.git"],
                    cwd=tmp_path / "copy", timeout=30, secrets=("tok-sekrit",))
    assert "tok-sekrit" not in str(exc.value).split("failed", 1)[1]


def test_prepare_session_mounts_passes_workspace_org_to_fetch(tmp_path, monkeypatch):
    seen = []

    def fake_clone(url, **kw):
        seen.append((url, kw.get("org")))
        raise wm.WorkspaceError("stop")

    monkeypatch.setattr(wm, "ensure_managed_clone", fake_clone)
    proj = ProjectConfig(
        id="w", name="w", description="", image="i", graph_project="anchore",
        repos=(RepoMount.from_url(url="git@github.com:anchore/widgets.git",
                                  mount="/workspace/e"),),
    )
    with pytest.raises(wm.WorkspaceError, match="stop"):
        wm.prepare_session_mounts(proj, "s", repos_dir=tmp_path / "r",
                                  worktrees_dir=tmp_path / "w")
    assert seen == [("git@github.com:anchore/widgets.git", "anchore")]


def test_prepare_session_mounts_writable_and_readonly(tmp_path, monkeypatch):
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"

    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    # _worktree_basename uses parse_repo_url which only handles real URLs;
    # stub it to the upstream name.
    monkeypatch.setattr(wm, "_worktree_basename", lambda u: "upstream")

    proj_w = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    mounts_w = wm.prepare_session_mounts(
        proj_w, "sess-w", repos_dir=repos_dir, worktrees_dir=worktrees_dir,
    )
    # Fresh sessions get a session-unique basename so git never derives a
    # colliding registration name (bead auto-jbz67).
    worktree = worktrees_dir / "sess-w" / "upstream-sess-w"
    assert worktree == wm._session_worktree_dir(worktrees_dir, "sess-w", "upstream")
    clone = repos_dir / "local" / "upstream.git"
    assert mounts_w[str(worktree)] == "/workspace/upstream"
    # Clone must be mounted rw (no ``:ro`` suffix) so ``git add``/``commit``
    # in the worktree can write to ``<clone>/.git/worktrees/<name>/``.
    assert mounts_w[str(clone)] == str(clone)
    assert ":ro" not in mounts_w[str(clone)]
    # The copy, its git folder and the protected folder in it are each a mount,
    # from the outside in: a mount can't be moved, so neither can what is below it.
    inside = [m for m in mounts_w if m.startswith(str(clone))]
    assert inside[:3] == [str(clone), f"{clone}/.git", f"{clone}/.git/worktrees"] and len(inside) == 4
    assert [mounts_w[m] for m in inside[:3]] == [str(clone), f"{clone}/.git", f"{clone}/.git/worktrees:ro"]
    assert worktree.exists()
    # Worktree should be on a fresh session branch.
    branch = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert branch == "session/sess-w"

    proj_ro = ProjectConfig(
        id="ro", name="ro", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/ro", writable=False),),
    )
    mounts_ro = wm.prepare_session_mounts(
        proj_ro, "sess-ro", repos_dir=repos_dir, worktrees_dir=worktrees_dir,
    )
    # Read-only path: only the clone itself is mounted, at the container path, ro.
    assert mounts_ro[str(clone)] == "/workspace/ro:ro"
    assert len(mounts_ro) == 1


def test_git_add_and_commit_succeed_in_session_worktree(tmp_path, monkeypatch):
    """Regression: ``git add``/``commit`` must succeed in a session worktree.

    The worktree's ``.git`` file points inside the managed clone, so every
    ``git`` write (index, refs, objects) hits the clone directory. If the
    clone is ever made read-only — as it once was via a ``:ro`` mount spec —
    ``git add`` fails with EROFS on ``.git/worktrees/<name>/index.lock``.
    This test exercises the full flow end-to-end and asserts the session
    branch advances past ``origin/HEAD``.
    """
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"
    session = "sess-commit"

    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    monkeypatch.setattr(wm, "_worktree_basename", lambda u: "upstream")

    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj, session, repos_dir=repos_dir, worktrees_dir=worktrees_dir,
    )
    worktree = wm._session_worktree_dir(worktrees_dir, session, "upstream")
    clone = repos_dir / "local" / "upstream.git"
    branch = f"session/{session}"

    # Record origin/HEAD before the commit so we can prove HEAD advanced.
    head_before = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    # Configure identity and run the exact sequence that failed in NG sessions.
    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "hello.txt").write_text("hello\n")
    add = subprocess.run(
        ["git", "-C", str(worktree), "add", "hello.txt"],
        capture_output=True, text=True,
    )
    assert add.returncode == 0, (
        f"git add failed in session worktree: {add.stderr!r}. "
        "Check that the managed clone mount is not read-only."
    )
    commit = subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "smoke",
        ],
        capture_output=True, text=True,
    )
    assert commit.returncode == 0, f"git commit failed: {commit.stderr!r}"

    head_after = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert head_after != head_before, "HEAD should advance after commit"

    # The session branch ref in the managed clone must point at the new HEAD.
    clone_branch_sha = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", branch],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert clone_branch_sha == head_after


def test_worktree_dirty_files_collapses_untracked_dirs_and_flags_is_dir(tmp_path):
    """``_worktree_dirty_files`` reports an untracked directory as ONE is_dir
    entry (git's default), not every file beneath it, while tracked
    modifications stay per-file. This is the core of the -uall payload fix:
    dropping the flag must not descend into untracked dirs, and must not hide
    any tracked change.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "tracked.txt").write_text("original\n")
    subprocess.run(["git", "-C", str(repo), "add", "tracked.txt"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init"],
        check=True,
    )

    # A tracked modification (must be reported per-file) ...
    (repo / "tracked.txt").write_text("changed\n")
    # ... and an untracked directory full of files (must collapse to one entry).
    node_modules = repo / "node_modules" / "pkg" / "deep"
    node_modules.mkdir(parents=True)
    for i in range(20):
        (node_modules / f"f{i}.js").write_text("x\n")
    (repo / "loose.txt").write_text("new\n")  # untracked plain file

    files = wm._worktree_dirty_files(repo)
    assert files is not None
    by_path = {f.path: f for f in files}

    # The 20-file directory collapsed to a single is_dir entry.
    assert "node_modules/" in by_path
    assert by_path["node_modules/"].is_dir is True
    assert by_path["node_modules/"].status == "??"
    assert not any(p.startswith("node_modules/") and p != "node_modules/" for p in by_path)

    # Tracked modification survives, per-file, not flagged as a directory.
    assert "tracked.txt" in by_path
    assert by_path["tracked.txt"].status == "M"
    assert by_path["tracked.txt"].is_dir is False

    # Untracked plain file: reported, not a directory.
    assert "loose.txt" in by_path
    assert by_path["loose.txt"].is_dir is False

    # Three entries total, not 22.
    assert len(files) == 3


def test_prepare_session_mounts_empty_for_repoless_project(tmp_path):
    proj = ProjectConfig(
        id="autonomy", name="autonomy", description="",
        image="img", graph_project="autonomy",
    )
    mounts = wm.prepare_session_mounts(
        proj, "sess", repos_dir=tmp_path / "r", worktrees_dir=tmp_path / "w",
    )
    assert mounts == {}


def _make_host_checkout(tmp_path: Path, upstream: Path, name: str) -> Path:
    """Clone ``upstream`` into ``tmp_path/name`` and return the checkout path."""
    dest = tmp_path / name
    subprocess.run(
        ["git", "clone", "-q", str(upstream), str(dest)], check=True,
    )
    subprocess.run(["git", "-C", str(dest), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(dest), "config", "user.name", "t"], check=True)
    return dest


def test_create_worktree_prefers_explicitly_synced_local_base_when_ahead_of_origin(tmp_path, monkeypatch):
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"

    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )

    clone = wm.ensure_managed_clone(url, repos_dir=repos_dir)
    host = _make_host_checkout(tmp_path, upstream, "host-local-base")
    (host / "local-base.txt").write_text("local base\n")
    subprocess.run(["git", "-C", str(host), "add", "local-base.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(host), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "local base ahead",
        ],
        check=True,
    )
    wm._sync_managed_clone_branch_ref(clone, host, "main")
    local_head = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", "main"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    origin_head = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", "origin/HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert local_head != origin_head

    worktree = tmp_path / "worktrees" / "sess-local-base" / "upstream"
    wm.create_worktree(clone, worktree, "session/sess-local-base")

    worktree_head = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert worktree_head == local_head
    assert (worktree / "local-base.txt").exists()


def test_prepare_session_mounts_refreshes_existing_clean_worktree_on_fresh_launch(tmp_path, monkeypatch):
    session = "sess-refresh"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    upstream = next(tmp_path.glob("upstream.git"))
    url = str(upstream)

    dev = tmp_path / "dev-refresh"
    subprocess.run(["git", "clone", "-q", str(upstream), str(dev)], check=True)
    subprocess.run(["git", "-C", str(dev), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(dev), "config", "user.name", "t"], check=True)
    (dev / "latest.txt").write_text("latest\n")
    subprocess.run(["git", "-C", str(dev), "add", "latest.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(dev), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "latest upstream",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", str(dev), "push", "-q", "origin", "main"], check=True)

    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj,
        session,
        repos_dir=tmp_path / "repos",
        worktrees_dir=worktrees_dir,
        refresh_existing_worktree=True,
    )

    assert (worktree / "latest.txt").exists(), "fresh launch should advance reused clean worktree"


def test_prepare_session_mounts_refreshes_existing_clean_worktree_to_local_base_when_ahead_of_origin(tmp_path, monkeypatch):
    session = "sess-refresh-local-base"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    upstream = next(tmp_path.glob("upstream.git"))
    url = str(upstream)

    host = _make_host_checkout(tmp_path, upstream, "host-refresh-local-base")
    (host / "local-base.txt").write_text("local base\n")
    subprocess.run(["git", "-C", str(host), "add", "local-base.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(host), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "local base ahead",
        ],
        check=True,
    )
    wm._sync_managed_clone_branch_ref(clone, host, "main")

    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj,
        session,
        repos_dir=tmp_path / "repos",
        worktrees_dir=worktrees_dir,
        refresh_existing_worktree=True,
    )

    assert (worktree / "local-base.txt").exists(), "fresh launch should sync reused worktree to local base branch"


def test_prepare_session_mounts_refreshes_existing_clean_worktree_to_origin_when_clone_main_diverges(tmp_path, monkeypatch):
    session = "sess-refresh-diverged-clone"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    upstream = next(tmp_path.glob("upstream.git"))
    url = str(upstream)

    subprocess.run(["git", "-C", str(clone), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.name", "t"], check=True)
    (clone / "local-base.txt").write_text("local base\n")
    subprocess.run(["git", "-C", str(clone), "add", "local-base.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(clone), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "local base ahead",
        ],
        check=True,
    )

    dev = tmp_path / "dev-refresh-diverged"
    subprocess.run(["git", "clone", "-q", str(upstream), str(dev)], check=True)
    subprocess.run(["git", "-C", str(dev), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(dev), "config", "user.name", "t"], check=True)
    (dev / "latest.txt").write_text("latest\n")
    subprocess.run(["git", "-C", str(dev), "add", "latest.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(dev), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "latest upstream",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", str(dev), "push", "-q", "origin", "main"], check=True)

    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj,
        session,
        repos_dir=tmp_path / "repos",
        worktrees_dir=worktrees_dir,
        refresh_existing_worktree=True,
    )

    assert (worktree / "latest.txt").exists(), (
        "fresh launch should self-heal a divergent clone main back to origin"
    )
    assert not (worktree / "local-base.txt").exists(), (
        "unprovenanced clone-local commits must not pin future launches"
    )


def test_prepare_session_mounts_preserves_existing_worktree_with_local_commits(tmp_path, monkeypatch):
    session = "sess-preserve"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    upstream = next(tmp_path.glob("upstream.git"))
    url = str(upstream)

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "mine.txt").write_text("keep me\n")
    subprocess.run(["git", "-C", str(worktree), "add", "mine.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "local work",
        ],
        check=True,
    )
    local_head = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    dev = tmp_path / "dev-preserve"
    subprocess.run(["git", "clone", "-q", str(upstream), str(dev)], check=True)
    subprocess.run(["git", "-C", str(dev), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(dev), "config", "user.name", "t"], check=True)
    (dev / "latest.txt").write_text("latest\n")
    subprocess.run(["git", "-C", str(dev), "add", "latest.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(dev), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "latest upstream",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", str(dev), "push", "-q", "origin", "main"], check=True)

    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj,
        session,
        repos_dir=tmp_path / "repos",
        worktrees_dir=worktrees_dir,
        refresh_existing_worktree=True,
    )

    head_after = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert head_after == local_head, "refresh path must preserve existing local commits"
    assert (worktree / "mine.txt").exists()


def test_prepare_session_mounts_readonly_prefers_explicitly_synced_local_default_branch_when_ahead_of_origin(tmp_path, monkeypatch):
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"

    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )

    clone = wm.ensure_managed_clone(url, repos_dir=repos_dir)
    host = _make_host_checkout(tmp_path, upstream, "host-ro-local-base")
    (host / "readonly-local.txt").write_text("readonly local\n")
    subprocess.run(["git", "-C", str(host), "add", "readonly-local.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(host), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "readonly local base ahead",
        ],
        check=True,
    )
    wm._sync_managed_clone_branch_ref(clone, host, "main")
    local_head = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", "main"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    proj = ProjectConfig(
        id="ro", name="ro", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/ro", writable=False),),
    )
    mounts = wm.prepare_session_mounts(
        proj, "sess-ro-local", repos_dir=repos_dir, worktrees_dir=tmp_path / "worktrees",
    )

    clone_head = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert clone_head == local_head
    assert mounts[str(clone)] == "/workspace/ro:ro"





# ── Session cleanup ───────────────────────────────────────────────


def _make_writable_session_worktree(
    tmp_path: Path,
    session: str,
    monkeypatch,
    *,
    repo_name: str = "upstream",
):
    """Build an upstream + managed clone + session worktree for cleanup tests."""
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"

    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    monkeypatch.setattr(wm, "recorded_address", lambda copy: url)
    monkeypatch.setattr(wm, "_worktree_basename", lambda u: repo_name)

    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj, session, repos_dir=repos_dir, worktrees_dir=worktrees_dir,
    )
    clone = repos_dir / "local" / "upstream.git"
    worktree = wm._session_worktree_dir(worktrees_dir, session, repo_name)
    return worktrees_dir, clone, worktree


def test_cleanup_session_worktrees_removes_clean_worktree(tmp_path, monkeypatch):
    session = "sess-clean"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    assert worktree.exists()

    # Branch exists on the managed clone.
    branches_before = subprocess.run(
        ["git", "-C", str(clone), "branch", "--list", f"session/{session}"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert f"session/{session}" in branches_before

    result = wm.cleanup_session_worktrees(session, worktrees_dir=worktrees_dir)
    assert str(worktree) in result.removed
    assert not result.preserved
    assert not result.errors

    assert not worktree.exists()
    assert not (worktrees_dir / session).exists(), "empty session dir should be removed"
    branches_after = subprocess.run(
        ["git", "-C", str(clone), "branch", "--list", f"session/{session}"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert branches_after.strip() == "", "session branch should be deleted"


def test_cleanup_preserves_worktree_with_uncommitted_changes(tmp_path, monkeypatch):
    session = "sess-dirty"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    # Leave an uncommitted modification.
    (worktree / "README.md").write_text("edited but not committed\n")

    result = wm.cleanup_session_worktrees(session, worktrees_dir=worktrees_dir)
    assert not result.removed
    assert len(result.preserved) == 1
    path, reason = result.preserved[0]
    assert path == str(worktree)
    assert "uncommitted" in reason
    assert worktree.exists()


def test_cleanup_preserves_worktree_with_local_commits(tmp_path, monkeypatch):
    session = "sess-local-commits"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    # Commit a new change — ahead of the current integration base.
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.name", "t"], check=True,
    )
    (worktree / "new.txt").write_text("new file\n")
    subprocess.run(["git", "-C", str(worktree), "add", "new.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "ahead",
        ],
        check=True,
    )

    result = wm.cleanup_session_worktrees(session, worktrees_dir=worktrees_dir)
    assert not result.removed
    assert len(result.preserved) == 1
    _path, reason = result.preserved[0]
    assert "local commits" == reason


def _session_with_unlanded_commit(tmp_path, monkeypatch, session):
    worktrees_dir, clone, worktree = _make_writable_session_worktree(tmp_path, session, monkeypatch)
    (worktree / "work.txt").write_text("unlanded\n")
    _run(["add", "work.txt"], worktree)
    _run(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "unlanded work"], worktree)
    return worktrees_dir, clone, worktree, _rev_parse(worktree)


def _cleanup(kind, session, worktrees_dir, worktree):
    if kind == "session":
        return wm.cleanup_session_worktrees(session, worktrees_dir=worktrees_dir)
    monkey = wm._live_session_names
    wm._live_session_names = lambda: set()
    try:
        repo = wm._logical_repo_name(worktree.name, session)
        return wm.cleanup_session_worktree(session, repo, worktrees_dir=worktrees_dir)
    finally:
        wm._live_session_names = monkey


@pytest.mark.parametrize("kind", ["session", "one repo"])
@pytest.mark.parametrize("elsewhere", [["--detach", "HEAD~1"], ["-b", "another", "HEAD~1"]])
def test_cleanup_keeps_unlanded_commits_on_a_branch_not_checked_out(
        tmp_path, monkeypatch, kind, elsewhere):
    """A session that ended with something else checked out: its branch was
    deleted by name, with the commits on it."""
    session = "sess-elsewhere"
    worktrees_dir, clone, worktree, sha = _session_with_unlanded_commit(tmp_path, monkeypatch, session)
    _run(["checkout", "-q", *elsewhere], worktree)
    result = _cleanup(kind, session, worktrees_dir, worktree)
    assert result.removed == [] and worktree.exists()
    assert f"local commits on session/{session}" in result.preserved[0][1]
    assert _rev_parse(clone, f"session/{session}") == sha


def test_cleanup_keeps_a_session_that_ended_in_a_stopped_rebase(tmp_path, monkeypatch):
    session = "sess-rebase"
    worktrees_dir, clone, worktree, sha = _session_with_unlanded_commit(tmp_path, monkeypatch, session)
    # Stopped before its first commit: HEAD is on the base, the tree is clean.
    monkeypatch.setenv("GIT_SEQUENCE_EDITOR", "sed -i 1ibreak")
    _run(["-c", "user.name=t", "-c", "user.email=t@t", "rebase", "-q", "-i", "HEAD~1"], worktree)
    assert _rev_parse(worktree) != sha
    result = _cleanup("session", session, worktrees_dir, worktree)
    assert result.removed == [] and _rev_parse(clone, f"session/{session}") == sha


@pytest.mark.parametrize("kind", ["session", "one repo"])
@pytest.mark.parametrize("silent", ["show-ref", "rev-parse", "cherry"])
def test_cleanup_keeps_what_git_cannot_answer_for(tmp_path, monkeypatch, kind, silent):
    session = "sess-unread"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(tmp_path, session, monkeypatch)
    real = wm._git_output

    def git(args, cwd, **kw):
        # rev-parse is asked of many refs: only the session branch's fails.
        if args[0] == silent and (silent != "rev-parse" or args[-1].endswith(session)):
            return 124, "", "timeout after 15s"
        return real(args, cwd, **kw)

    monkeypatch.setattr(wm, "_git_output", git)
    result = _cleanup(kind, session, worktrees_dir, worktree)
    assert result.removed == [] and len(result.preserved) == 1 and worktree.exists()
    assert _rev_parse(clone, f"session/{session}")


@pytest.mark.parametrize("kind", ["session", "one repo"])
def test_cleanup_deletes_the_branch_only_at_the_commit_it_checked(tmp_path, monkeypatch, kind):
    session = "sess-race"
    worktrees_dir, clone, worktree, sha = _session_with_unlanded_commit(tmp_path, monkeypatch, session)
    _run(["checkout", "-q", "--detach"], worktree)
    _run(["update-ref", f"refs/heads/session/{session}", "HEAD~1"], worktree)
    _run(["checkout", "-q", "--detach", "HEAD~1"], worktree)
    real = wm._worktree_remove

    def remove_while_a_commit_comes_in(*args):
        _run(["update-ref", f"refs/heads/session/{session}", sha], clone)
        return real(*args)

    monkeypatch.setattr(wm, "_worktree_remove", remove_while_a_commit_comes_in)
    result = _cleanup(kind, session, worktrees_dir, worktree)
    assert result.removed == [str(worktree)]
    assert _rev_parse(clone, f"session/{session}") == sha


def test_cleanup_removes_worktree_after_cherry_pick(tmp_path, monkeypatch):
    """Cherry-picked commits must not keep a worktree alive forever.

    Regression for the cleanup-vs-dashboard ahead-counter divergence:
    the dashboard's ``_worktree_commits_ahead`` does patch-id matching
    via ``git cherry``, but the cleanup preserve-check used to do raw
    ``rev-list --count base..HEAD``. After a session's commit got
    cherry-picked onto master with a new SHA, raw rev-list still saw
    "1 ahead" and the worktree was preserved indefinitely, even though
    the dashboard reported ``commits_ahead=0``. This test pins the
    fixed behaviour: same patch-id on base ⇒ worktree is removable.
    """
    session = "sess-cherry"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True,
    )
    subprocess.run(
        ["git", "-C", str(worktree), "config", "user.name", "t"], check=True,
    )

    # Commit a change on the session branch.
    (worktree / "feature.txt").write_text("feature work\n")
    subprocess.run(["git", "-C", str(worktree), "add", "feature.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "feature",
        ],
        check=True,
    )
    session_sha = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    # Synthesize a cherry-pick onto main: same tree, different parent ⇒
    # different SHA, identical patch-id. ``git cherry`` then sees the
    # session commit's patch as already present on main.
    main_parent = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "main"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    feature_tree = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", f"{session_sha}^{{tree}}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    new_main_sha = subprocess.run(
        [
            "git", "-C", str(worktree),
            "-c", "commit.gpgsign=false",
            "-c", "user.email=t@t", "-c", "user.name=t",
            "commit-tree", feature_tree, "-p", main_parent,
            "-m", "cherry-pick of feature",
        ],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    subprocess.run(
        ["git", "-C", str(worktree), "update-ref",
         "refs/heads/main", new_main_sha],
        check=True,
    )
    # A real landing reaches origin too (push, or the host sync that also
    # stamps the synced-source marker). Keep the remote-tracking ref in
    # step: the preserve-check's base (``_repo_integration_base_ref``)
    # prefers ``origin/main`` when local and remote diverge without a
    # synced-source marker.
    subprocess.run(
        ["git", "-C", str(worktree), "update-ref",
         "refs/remotes/origin/main", new_main_sha],
        check=True,
    )

    # Sanity: SHAs differ, but ``git cherry`` reports zero "+ " lines.
    assert session_sha != new_main_sha
    cherry_out = subprocess.run(
        ["git", "-C", str(worktree), "cherry", "main", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout
    plus_lines = [ln for ln in cherry_out.splitlines() if ln.startswith("+ ")]
    assert plus_lines == [], (
        f"expected no '+ ' lines from `git cherry main HEAD`, got: {cherry_out!r}"
    )

    # The fixed preserve-check sees patch-id-on-base ⇒ remove.
    result = wm.cleanup_session_worktrees(
        session, worktrees_dir=worktrees_dir,
    )
    assert str(worktree) in result.removed, (
        f"expected worktree removed; "
        f"preserved={result.preserved} errors={result.errors}"
    )
    assert not result.preserved
    assert not worktree.exists()


def test_cleanup_force_removes_dirty_worktree(tmp_path, monkeypatch):
    session = "sess-force"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    (worktree / "README.md").write_text("edited\n")

    result = wm.cleanup_session_worktrees(
        session, force=True, worktrees_dir=worktrees_dir,
    )
    assert str(worktree) in result.removed
    assert not result.preserved
    assert not worktree.exists()
    # Session branch should still be deleted with force.
    branches = subprocess.run(
        ["git", "-C", str(clone), "branch", "--list", f"session/{session}"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert branches.strip() == ""


def test_cleanup_missing_session_is_noop(tmp_path):
    result = wm.cleanup_session_worktrees(
        "no-such-session", worktrees_dir=tmp_path / "worktrees",
    )
    assert not result.removed
    assert not result.preserved
    assert not result.errors


def test_prune_orphan_worktrees_skips_live_sessions(tmp_path, monkeypatch):
    # Two sessions: one "live", one "dead". Only the dead one should be cleaned.
    # We need both worktrees to target the SAME managed clone so the monkeypatched
    # managed_clone_path still works.
    session_live = "sess-live"
    session_dead = "sess-dead"
    worktrees_dir, _clone, wt_live = _make_writable_session_worktree(
        tmp_path, session_live, monkeypatch,
    )
    # Reuse the same upstream/clone for the second session.
    # _make_writable_session_worktree already set the monkeypatched path.
    url = str(next((tmp_path).glob("upstream.git")))
    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj, session_dead,
        repos_dir=tmp_path / "repos", worktrees_dir=worktrees_dir,
    )
    wt_dead = wm._session_worktree_dir(worktrees_dir, session_dead, "upstream")
    assert wt_dead.exists()
    assert wt_live.exists()

    results = wm.prune_orphan_worktrees(
        [session_live], worktrees_dir=worktrees_dir,
    )
    assert session_live not in results, "live sessions must be skipped"
    assert session_dead in results
    assert str(wt_dead) in results[session_dead].removed
    assert wt_live.exists()
    assert not wt_dead.exists()


def test_prune_orphan_worktrees_empty_dir(tmp_path):
    results = wm.prune_orphan_worktrees(
        [], worktrees_dir=tmp_path / "missing",
    )
    assert results == {}


def test_scan_all_worktrees_reports_state_per_session(tmp_path, monkeypatch):
    session_live = "sess-live"
    session_dirty = "sess-dirty"
    session_clean = "sess-clean"
    worktrees_dir, clone, wt_live = _make_writable_session_worktree(
        tmp_path, session_live, monkeypatch,
    )

    url = str(next(tmp_path.glob("upstream.git")))
    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj, session_dirty,
        repos_dir=tmp_path / "repos", worktrees_dir=worktrees_dir,
    )
    wm.prepare_session_mounts(
        proj, session_clean,
        repos_dir=tmp_path / "repos", worktrees_dir=worktrees_dir,
    )
    wt_dirty = wm._session_worktree_dir(worktrees_dir, session_dirty, "upstream")
    wt_clean = wm._session_worktree_dir(worktrees_dir, session_clean, "upstream")

    subprocess.run(["git", "-C", str(wt_live), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(wt_live), "config", "user.name", "t"], check=True)
    (wt_live / "merged.txt").write_text("ready to merge\n")
    subprocess.run(["git", "-C", str(wt_live), "add", "merged.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(wt_live), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "ready",
        ],
        check=True,
    )

    (wt_dirty / "README.md").write_text("still editing\n")

    rows = wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir,
        live_session_names={session_live},
    )
    by_session = {row.session_name: row for row in rows}

    live_row = by_session[session_live]
    assert live_row.repo_name == "upstream"
    assert live_row.worktree_path == wt_live
    assert live_row.managed_clone == clone
    assert live_row.branch == f"session/{session_live}"
    assert live_row.commits_ahead == 1
    assert live_row.is_dirty is False
    assert live_row.ff_eligible is True
    assert live_row.clone_stale is False
    assert live_row.session_live is True
    assert len(live_row.commits) == 1
    assert live_row.commits[0].subject == "ready"
    assert live_row.commits[0].files[0].path == "merged.txt"
    assert live_row.commits[0].files[0].additions == 1

    dirty_row = by_session[session_dirty]
    assert dirty_row.branch == f"session/{session_dirty}"
    assert dirty_row.commits_ahead == 0
    assert dirty_row.is_dirty is True
    assert dirty_row.ff_eligible is False
    assert dirty_row.clone_stale is False
    assert dirty_row.session_live is False
    assert dirty_row.dirty_files[0].status == "M"
    assert dirty_row.dirty_files[0].path == "README.md"

    clean_row = by_session[session_clean]
    assert clean_row.branch == f"session/{session_clean}"
    assert clean_row.commits_ahead == 0
    assert clean_row.is_dirty is False
    assert clean_row.ff_eligible is False
    assert clean_row.clone_stale is False
    assert clean_row.session_live is False


def test_scan_all_worktrees_suppresses_cross_worktree_duplicates(tmp_path, monkeypatch):
    """A commit checked out in a second worktree (review checkout) is listed
    once, on the session that owns the branch; the mirror row reports it in
    ``duplicate_commits`` and drops to zero pending."""
    session_author = "sess-author"
    session_review = "sess-review"
    worktrees_dir, _clone, wt_author = _make_writable_session_worktree(
        tmp_path, session_author, monkeypatch,
    )
    url = str(next(tmp_path.glob("upstream.git")))
    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj, session_review,
        repos_dir=tmp_path / "repos", worktrees_dir=worktrees_dir,
    )
    wt_review = wm._session_worktree_dir(worktrees_dir, session_review, "upstream")

    subprocess.run(["git", "-C", str(wt_author), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(wt_author), "config", "user.name", "t"], check=True)
    (wt_author / "feature.txt").write_text("feature\n")
    subprocess.run(["git", "-C", str(wt_author), "add", "feature.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(wt_author), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "shared feature commit",
        ],
        check=True,
    )
    # Review checkout: same commit, different branch name, second worktree.
    subprocess.run(
        [
            "git", "-C", str(wt_review), "checkout", "-q", "-b",
            "review/1", f"session/{session_author}",
        ],
        check=True,
    )

    rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
    by_session = {row.session_name: row for row in rows}

    author_row = by_session[session_author]
    assert author_row.commits_ahead == 1
    assert author_row.commits[0].subject == "shared feature commit"
    assert author_row.duplicate_commits == []

    review_row = by_session[session_review]
    assert review_row.commits_ahead == 0
    assert review_row.commits == []
    assert review_row.ff_eligible is False
    assert len(review_row.duplicate_commits) == 1
    dup = review_row.duplicate_commits[0]
    assert dup.subject == "shared feature commit"
    assert dup.of_session == session_author
    assert dup.of_repo == "upstream"


def test_scan_all_worktrees_session_filter_skips_sessions(tmp_path, monkeypatch):
    """``session_filter`` scopes the sweep: filtered-out sessions produce
    no rows (and, upstream, keep their cached rows instead)."""
    session_a = "sess-in-scope"
    session_b = "sess-out-of-scope"
    worktrees_dir, _clone, _wt = _make_writable_session_worktree(
        tmp_path, session_a, monkeypatch,
    )
    url = str(next(tmp_path.glob("upstream.git")))
    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj, session_b,
        repos_dir=tmp_path / "repos", worktrees_dir=worktrees_dir,
    )

    rows = wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir,
        live_session_names=set(),
        session_filter=lambda name: name == session_a,
    )

    assert [row.session_name for row in rows] == [session_a]

    assert wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir,
        live_session_names=set(),
        session_filter=lambda name: name == session_a,
        repo_filter=lambda name: name == "not-upstream",
    ) == []

    # The filter matches the logical repo name, not the session-unique
    # on-disk directory (``upstream-<session>``): a targeted rescan by repo
    # name must find the row, or the monitor keeps a stale one.
    assert [row.repo_name for row in wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir,
        live_session_names=set(),
        session_filter=lambda name: name == session_a,
        repo_filter=lambda name: name == "upstream",
    )] == ["upstream"]


def test_scan_all_worktrees_suppresses_rebased_copy_duplicates(tmp_path, monkeypatch):
    """A commit copied to another session branch under a different SHA
    (cherry-pick/rebase) is still recognized as the same pending change
    via its patch-id and listed on exactly one row. Both rows own their
    session branch here, so the canonical-rank tiebreak applies: the most
    recent session (``sess-copy`` > ``sess-author``) keeps the listing —
    the newer branch is the more likely home of the work's current form."""
    session_author = "sess-author"
    session_copy = "sess-copy"
    worktrees_dir, _clone, wt_author = _make_writable_session_worktree(
        tmp_path, session_author, monkeypatch,
    )
    url = str(next(tmp_path.glob("upstream.git")))
    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    wm.prepare_session_mounts(
        proj, session_copy,
        repos_dir=tmp_path / "repos", worktrees_dir=worktrees_dir,
    )
    wt_copy = wm._session_worktree_dir(worktrees_dir, session_copy, "upstream")

    for wt in (wt_author, wt_copy):
        subprocess.run(["git", "-C", str(wt), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(wt), "config", "user.name", "t"], check=True)

    (wt_author / "feature.txt").write_text("feature\n")
    subprocess.run(["git", "-C", str(wt_author), "add", "feature.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(wt_author), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "shared feature commit",
        ],
        check=True,
    )
    author_sha = subprocess.run(
        ["git", "-C", str(wt_author), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    # Copy onto the other session branch: different SHA, same patch-id.
    # Pin a distinct committer date so the copy can't SHA-collide with the
    # original (same tree, same parent, same message, same-second commit).
    subprocess.run(
        ["git", "-C", str(wt_copy), "-c", "commit.gpgsign=false",
         "cherry-pick", author_sha],
        check=True,
        env={**os.environ, "GIT_COMMITTER_DATE": "2036-01-01T00:00:00 +0000"},
    )
    copy_sha = subprocess.run(
        ["git", "-C", str(wt_copy), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert copy_sha != author_sha

    rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
    by_session = {row.session_name: row for row in rows}

    copy_row = by_session[session_copy]
    assert copy_row.commits_ahead == 1
    assert copy_row.duplicate_commits == []

    author_row = by_session[session_author]
    assert author_row.commits_ahead == 0
    assert author_row.commits == []
    assert len(author_row.duplicate_commits) == 1
    assert author_row.duplicate_commits[0].sha == author_sha
    assert author_row.duplicate_commits[0].of_session == session_copy


def test_scan_all_worktrees_suppresses_net_empty_branches(tmp_path, monkeypatch):
    """A branch whose commits cancel out (commit + revert) has nothing to
    land: the row reports ``net_empty`` and zero pending commits."""
    session = "sess-net-empty"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "spec.txt").write_text("draft spec\n")
    subprocess.run(["git", "-C", str(worktree), "add", "spec.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "add spec",
        ],
        check=True,
    )
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "revert", "--no-edit", "HEAD",
        ],
        check=True,
    )

    rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
    row = next(item for item in rows if item.session_name == session)

    assert row.net_empty is True
    assert row.commits == []
    assert row.commits_ahead == 0
    assert row.ff_eligible is False


def test_scan_all_worktrees_keeps_dirty_worktree_ff_eligible_when_commit_is_linear(tmp_path, monkeypatch):
    session = "sess-dirty-mergeable"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )
    upstream = next(tmp_path.glob("upstream.git"))
    target_repo = tmp_path / "autonomy"
    subprocess.run(["git", "clone", "-q", str(upstream), str(target_repo)], check=True)
    monkeypatch.setattr(wm, "REPO_ROOT", target_repo)

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "mergeable.txt").write_text("ready\n")
    subprocess.run(["git", "-C", str(worktree), "add", "mergeable.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "mergeable commit",
        ],
        check=True,
    )
    (worktree / "runtime.log").write_text("local byproduct\n")

    rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names={session})
    row = next(item for item in rows if item.session_name == session and item.repo_name == "autonomy")

    assert row.commits_ahead == 1
    assert row.is_dirty is False
    assert row.ff_eligible is True
    assert row.rebase_required is False


def test_scan_all_worktrees_collapses_untracked_directories(tmp_path, monkeypatch):
    # The scan uses git's `--untracked-files=normal`, which collapses an
    # untracked directory to a single entry rather than exploding it into
    # every file beneath (one node_modules/ row, not tens of thousands —
    # see _worktree_dirty_files). In this minimal worktree nothing under
    # tools/ is tracked, so git collapses the whole new tree to "tools/".
    session = "sess-untracked"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )

    vendor_dir = worktree / "tools" / "dashboard" / "static" / "vendor" / "highlightjs"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "highlight-11.11.1.min.js").write_text("hljs\n")
    (vendor_dir / "github-dark-11.11.1.min.css").write_text("css\n")
    (vendor_dir / "LICENSE").write_text("license\n")

    rows = wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir,
        live_session_names=set(),
    )

    row = next(item for item in rows if item.session_name == session)
    assert row.is_dirty is False
    collapsed = [f for f in row.dirty_files if f.path == "tools/"]
    assert len(collapsed) == 1 and collapsed[0].is_dir is True, (
        f"expected one collapsed untracked 'tools/' entry, got "
        f"{[f.path for f in row.dirty_files]}")


def test_merge_session_worktree_fast_forwards_matching_checkout(tmp_path, monkeypatch):
    session = "sess-merge"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )
    upstream = next(tmp_path.glob("upstream.git"))
    target_repo = tmp_path / "autonomy"
    subprocess.run(
        ["git", "clone", "-q", str(upstream), str(target_repo)],
        check=True,
    )
    monkeypatch.setattr(wm, "REPO_ROOT", target_repo)

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "ff.txt").write_text("ff-only\n")
    subprocess.run(["git", "-C", str(worktree), "add", "ff.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "ff-only merge",
        ],
        check=True,
    )
    worktree_head = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    result = wm.merge_session_worktree(
        session, "autonomy", worktrees_dir=worktrees_dir,
    )

    target_head = subprocess.run(
        ["git", "-C", str(target_repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert target_head == worktree_head
    assert result["commit"] == worktree_head
    assert result["message"] == "ff-only merge"
    assert result["target_repo"] == str(target_repo)
    clone_head = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", f"refs/heads/{result['target_branch']}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert clone_head == worktree_head


def test_merge_session_worktree_ignores_dirty_files_when_commit_is_ff_eligible(tmp_path, monkeypatch):
    session = "sess-merge-dirty"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )
    upstream = next(tmp_path.glob("upstream.git"))
    target_repo = tmp_path / "autonomy"
    subprocess.run(["git", "clone", "-q", str(upstream), str(target_repo)], check=True)
    monkeypatch.setattr(wm, "REPO_ROOT", target_repo)

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "ff.txt").write_text("ff-only\n")
    subprocess.run(["git", "-C", str(worktree), "add", "ff.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "ff-only merge",
        ],
        check=True,
    )
    worktree_head = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    (worktree / "dashboard.log").write_text("runtime byproduct\n")

    result = wm.merge_session_worktree(
        session, "autonomy", worktrees_dir=worktrees_dir,
    )

    target_head = subprocess.run(
        ["git", "-C", str(target_repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert target_head == worktree_head
    assert result["commit"] == worktree_head
    clone_head = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", f"refs/heads/{result['target_branch']}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert clone_head == worktree_head


def test_merge_session_worktree_commit_fast_forwards_to_selected_commit(tmp_path, monkeypatch):
    session = "sess-merge-commit"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )
    upstream = next(tmp_path.glob("upstream.git"))
    target_repo = tmp_path / "autonomy"
    subprocess.run(
        ["git", "clone", "-q", str(upstream), str(target_repo)],
        check=True,
    )
    monkeypatch.setattr(wm, "REPO_ROOT", target_repo)

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)

    (worktree / "first.txt").write_text("first\n")
    subprocess.run(["git", "-C", str(worktree), "add", "first.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "first commit",
        ],
        check=True,
    )
    first_sha = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    (worktree / "second.txt").write_text("second\n")
    subprocess.run(["git", "-C", str(worktree), "add", "second.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "second commit",
        ],
        check=True,
    )

    # Dirty files should be visible to the scanner but not part of the
    # selected commit merge operation.
    (worktree / "scratch.txt").write_text("uncommitted\n")

    detail = wm.get_session_worktree_commit_detail(
        session, "autonomy", first_sha[:7], worktrees_dir=worktrees_dir,
    )
    assert detail.subject == "first commit"
    assert "first.txt" in (detail.patch or "")

    result = wm.merge_session_worktree_commit(
        session, "autonomy", first_sha[:7], worktrees_dir=worktrees_dir,
    )

    target_head = subprocess.run(
        ["git", "-C", str(target_repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert target_head == first_sha
    assert result["commit"] == first_sha
    assert result["message"] == "first commit"
    assert (target_repo / "first.txt").exists()
    assert not (target_repo / "second.txt").exists()
    clone_head = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", f"refs/heads/{result['target_branch']}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert clone_head == first_sha


def test_get_session_worktree_commit_detail_accepts_commit_ahead_of_divergent_master(tmp_path, monkeypatch):
    session = "sess-divergent-master"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "first.txt").write_text("first\n")
    subprocess.run(["git", "-C", str(worktree), "add", "first.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "first commit",
        ],
        check=True,
    )
    first_sha = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    subprocess.run(["git", "-C", str(clone), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(clone), "checkout", "-q", "-B", "master", "origin/HEAD"], check=True)
    (clone / "README.md").write_text("divergent master\n")
    subprocess.run(["git", "-C", str(clone), "add", "README.md"], check=True)
    subprocess.run(
        [
            "git", "-C", str(clone), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "master diverged",
        ],
        check=True,
    )

    monkeypatch.setattr(wm, "_worktree_dashboard_base_ref", lambda _worktree, _repo_name: "master")

    detail = wm.get_session_worktree_commit_detail(
        session, "autonomy", first_sha[:7], worktrees_dir=worktrees_dir,
    )

    assert detail.sha == first_sha
    assert detail.subject == "first commit"

def test_scan_all_worktrees_hides_commits_already_in_target_branch(tmp_path, monkeypatch):
    """A commit merged into the target repo disappears once the clone syncs.

    The pending filter runs entirely in the worktree against the managed
    clone's integration ref. While the clone lags the target repo (the
    ``clone_stale`` window — the dashboard merge flow closes it by syncing
    the clone as part of the merge), the commit is conservatively still
    listed; after the sync it is gone from both the commit list and the
    ahead count.
    """
    session = "sess-already-merged"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )
    upstream = next(tmp_path.glob("upstream.git"))
    target_repo = tmp_path / "autonomy"
    subprocess.run(["git", "clone", "-q", str(upstream), str(target_repo)], check=True)
    monkeypatch.setattr(wm, "REPO_ROOT", target_repo)

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "merged.txt").write_text("already merged\n")
    subprocess.run(["git", "-C", str(worktree), "add", "merged.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "already merged",
        ],
        check=True,
    )
    merged_sha = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    session_branch = f"session/{session}"
    subprocess.run(["git", "-C", str(target_repo), "fetch", str(clone), session_branch], check=True)
    subprocess.run(["git", "-C", str(target_repo), "merge", "--ff-only", "FETCH_HEAD"], check=True)

    subprocess.run(["git", "-C", str(target_repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(target_repo), "config", "user.name", "t"], check=True)
    (target_repo / "README.md").write_text("target moved again\n")
    subprocess.run(["git", "-C", str(target_repo), "add", "README.md"], check=True)
    subprocess.run(
        [
            "git", "-C", str(target_repo), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "target moved again",
        ],
        check=True,
    )

    # Clone not yet synced from the target repo: conservatively still pending.
    rows = wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir,
        live_session_names={session},
    )
    row = next(item for item in rows if item.session_name == session and item.repo_name == "autonomy")
    assert row.commits_ahead == 1
    assert [commit.sha for commit in row.commits] == [merged_sha]

    # Publish the merge to the repo's origin and refresh the managed clone
    # — the same fetch every session launch performs — closing the window.
    subprocess.run(["git", "-C", str(target_repo), "push", "-q", "origin", "main"], check=True)
    wm.ensure_managed_clone(str(upstream), repos_dir=tmp_path / "repos")

    rows = wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir,
        live_session_names={session},
    )
    row = next(item for item in rows if item.session_name == session and item.repo_name == "autonomy")

    assert row.commits_ahead == 0
    assert row.commits == []
    assert row.ff_eligible is False

    with pytest.raises(wm.WorkspaceError, match="commit is not in worktree ahead range"):
        wm.get_session_worktree_commit_detail(
            session, "autonomy", merged_sha[:7], worktrees_dir=worktrees_dir,
        )

    with pytest.raises(wm.WorkspaceError, match="commit is not in worktree ahead range"):
        wm.merge_session_worktree_commit(
            session, "autonomy", merged_sha[:7], worktrees_dir=worktrees_dir,
        )

    # auto-24a60: get_repo_commit_detail bypasses the ahead-range
    # gate so the activity-feed Diff overlay can read commits that
    # have already been merged into master (and therefore aren't
    # "ahead" of any session worktree). Same SHA the gated reader
    # rejected above.
    detail = wm.get_repo_commit_detail(target_repo, merged_sha[:7])
    assert detail.sha == merged_sha
    assert detail.subject == "already merged"
    assert "merged.txt" in (detail.patch or "")


def test_scan_all_worktrees_marks_clone_stale_until_base_synced(tmp_path, monkeypatch):
    session = "sess-clone-stale"
    worktrees_dir, clone, _worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )
    upstream = next(tmp_path.glob("upstream.git"))
    target_repo = tmp_path / "autonomy"
    subprocess.run(["git", "clone", "-q", str(upstream), str(target_repo)], check=True)
    monkeypatch.setattr(wm, "REPO_ROOT", target_repo)

    subprocess.run(["git", "-C", str(target_repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(target_repo), "config", "user.name", "t"], check=True)
    (target_repo / "README.md").write_text("target advanced\n")
    subprocess.run(["git", "-C", str(target_repo), "add", "README.md"], check=True)
    subprocess.run(
        [
            "git", "-C", str(target_repo), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "target advanced",
        ],
        check=True,
    )
    target_head = subprocess.run(
        ["git", "-C", str(target_repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names={session})
    row = next(item for item in rows if item.session_name == session and item.repo_name == "autonomy")
    assert row.clone_stale is True
    assert row.ff_eligible is False

    sync_result = wm.sync_session_worktree_base(session, "autonomy", worktrees_dir=worktrees_dir)
    assert sync_result["target_branch"] in {"main", "master"}
    clone_head = subprocess.run(
        ["git", "-C", str(clone), "rev-parse", f"refs/heads/{sync_result['target_branch']}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert clone_head == target_head

    rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names={session})
    row = next(item for item in rows if item.session_name == session and item.repo_name == "autonomy")
    assert row.clone_stale is False


def test_merge_session_worktree_commit_reports_rebase_required_details(tmp_path, monkeypatch):
    session = "sess-rebase-required"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )
    upstream = next(tmp_path.glob("upstream.git"))
    target_repo = tmp_path / "autonomy"
    subprocess.run(["git", "clone", "-q", str(upstream), str(target_repo)], check=True)
    monkeypatch.setattr(wm, "REPO_ROOT", target_repo)
    monkeypatch.setattr(wm, "_live_session_names", lambda: {session})

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "feature.txt").write_text("feature\n")
    subprocess.run(["git", "-C", str(worktree), "add", "feature.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "feature work",
        ],
        check=True,
    )
    feature_sha = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    (worktree / "scratch.txt").write_text("dirty\n")

    subprocess.run(["git", "-C", str(target_repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(target_repo), "config", "user.name", "t"], check=True)
    (target_repo / "README.md").write_text("target advanced\n")
    subprocess.run(["git", "-C", str(target_repo), "add", "README.md"], check=True)
    subprocess.run(
        [
            "git", "-C", str(target_repo), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "target advanced",
        ],
        check=True,
    )

    wm.sync_session_worktree_base(session, "autonomy", worktrees_dir=worktrees_dir)
    rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names={session})
    row = next(item for item in rows if item.session_name == session and item.repo_name == "autonomy")
    assert row.rebase_required is True
    assert row.ff_eligible is False
    assert row.is_dirty is False
    info = wm.get_session_worktree_rebase_info(session, "autonomy", worktrees_dir=worktrees_dir)
    assert info["target_branch"] in {"main", "master"}
    assert info["commits_behind"] == 1
    assert info["session_live"] is True
    assert info["commit"] == feature_sha
    assert info["is_dirty"] is False

    with pytest.raises(wm.RebaseRequiredError) as excinfo:
        wm.merge_session_worktree_commit(
            session, "autonomy", feature_sha[:7], worktrees_dir=worktrees_dir,
        )

    assert excinfo.value.commits_behind == 1
    assert excinfo.value.session_live is True
    assert excinfo.value.target_branch in {"main", "master"}
def test_cleanup_session_worktree_rejects_live_session(tmp_path, monkeypatch):
    session = "sess-live"
    worktrees_dir, _clone, _worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    monkeypatch.setattr(wm, "_live_session_names", lambda: {session})

    with pytest.raises(wm.WorkspaceError, match="cannot discard live worktree"):
        wm.cleanup_session_worktree(
            session, "upstream", worktrees_dir=worktrees_dir, force=True,
        )


def test_merge_session_worktree_rejects_non_autonomy_repo(tmp_path, monkeypatch):
    session = "sess-merge-unsupported"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )

    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
    (worktree / "ff.txt").write_text("ff-only\n")
    subprocess.run(["git", "-C", str(worktree), "add", "ff.txt"], check=True)
    subprocess.run(
        [
            "git", "-C", str(worktree), "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "ff-only unsupported",
        ],
        check=True,
    )

    with pytest.raises(wm.WorkspaceError, match="API-managed local workspace"):
        wm.merge_session_worktree(
            session, "upstream", worktrees_dir=worktrees_dir,
        )


# ── Phase 0 perf redesign (auto-0peos): batched git calls ──────────


def _run(args, cwd):
    # Neutralize GPG signing for every fixture git op, not just `commit`:
    # `cherry-pick` also creates commits, and a host with global
    # commit.gpgsign=true fails the fixture before the code under test runs.
    subprocess.run(
        [
            "git", "-C", str(cwd),
            "-c", "commit.gpgsign=false",
            "-c", "gpg.program=/bin/true",
            *args,
        ],
        check=True,
    )


def _rev_parse(cwd, ref="HEAD"):
    return subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", ref],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _make_cherry_pick_fixture(tmp_path):
    """One repo, ``master`` + ``feature``, with all three merge dispositions.

    Returns ``(repo, merged_sha, cherry_sha, pending_sha)`` where, relative
    to ``master``:
      - ``merged_sha`` was fast-forward merged (SHA-identical ancestor).
      - ``cherry_sha`` was cherry-picked onto master with a *different* SHA
        but the same patch-id.
      - ``pending_sha`` never landed on master at all.
    """
    repo = tmp_path / "cherry-fixture"
    repo.mkdir()
    _run(["init", "-q", "-b", "master"], repo)
    _run(["config", "user.email", "t@t"], repo)
    _run(["config", "user.name", "t"], repo)
    (repo / "base.txt").write_text("base\n")
    _run(["add", "base.txt"], repo)
    _run(["commit", "-q", "-m", "base"], repo)

    _run(["checkout", "-q", "-b", "feature"], repo)
    (repo / "merged.txt").write_text("merged\n")
    _run(["add", "merged.txt"], repo)
    _run(["commit", "-q", "-m", "merged commit"], repo)
    merged_sha = _rev_parse(repo)

    (repo / "cherry.txt").write_text("cherry\n")
    _run(["add", "cherry.txt"], repo)
    _run(["commit", "-q", "-m", "cherry commit"], repo)
    cherry_sha = _rev_parse(repo)

    (repo / "pending.txt").write_text("pending\n")
    _run(["add", "pending.txt"], repo)
    _run(["commit", "-q", "-m", "pending commit"], repo)
    pending_sha = _rev_parse(repo)

    _run(["checkout", "-q", "master"], repo)
    _run(["merge", "-q", "--ff-only", merged_sha], repo)
    _run(["cherry-pick", cherry_sha], repo)
    (repo / "mastermove.txt").write_text("mastermove\n")
    _run(["add", "mastermove.txt"], repo)
    _run(["commit", "-q", "-m", "mastermove"], repo)

    _run(["checkout", "-q", "feature"], repo)
    return repo, merged_sha, cherry_sha, pending_sha


def test_cherry_unmerged_shas_classifies_all_dispositions(tmp_path):
    """``_cherry_unmerged_shas`` covers all three merge dispositions:
    SHA-identical ancestor (fast-forwarded) and patch-id equivalent under
    a different SHA (cherry-picked) are both absent from the ``+`` set;
    the genuinely pending commit is present."""
    repo, merged_sha, cherry_sha, pending_sha = _make_cherry_pick_fixture(tmp_path)

    unmerged = wm._cherry_unmerged_shas(repo, "master")

    assert unmerged == {pending_sha}


def test_dashboard_pending_commit_shas_filters_in_the_worktree(tmp_path):
    """The merged filter must work with ``REPO_ROOT`` pointing anywhere.

    Regression: this filter used to run ``git cherry`` in the host
    checkout (``REPO_ROOT``), which does not contain session-branch
    objects — the command failed on unknown SHAs and the filter silently
    kept already-merged commits listed forever. Note: NO monkeypatch of
    ``REPO_ROOT`` here; the real one has no relation to the fixture repo,
    exactly like production.
    """
    repo, merged_sha, cherry_sha, pending_sha = _make_cherry_pick_fixture(tmp_path)

    pending = wm._dashboard_pending_commit_shas(repo, "autonomy", base_ref="master")
    assert pending == [pending_sha]


def test_dashboard_pending_commit_shas_filters_non_autonomy_repos(tmp_path):
    """The patch-id merged filter applies to every repo, not just autonomy."""
    repo, merged_sha, cherry_sha, pending_sha = _make_cherry_pick_fixture(tmp_path)

    pending = wm._dashboard_pending_commit_shas(repo, "widgets_ng", base_ref="master")
    assert pending == [pending_sha]


def test_cherry_pick_dry_run_accepts_binary_blob_output(tmp_path):
    """A binary asset in merge-tree output must not be decoded as UTF-8."""
    repo = tmp_path / "binary-merge-tree"
    repo.mkdir()
    _run(["init", "-q", "-b", "master"], repo)
    _run(["config", "user.email", "t@t"], repo)
    _run(["config", "user.name", "t"], repo)
    (repo / "base.txt").write_text("base\n")
    _run(["add", "base.txt"], repo)
    _run(["commit", "-q", "-m", "base"], repo)

    _run(["checkout", "-q", "-b", "feature"], repo)
    (repo / "provider.png").write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe\xfd"
    )
    _run(["add", "provider.png"], repo)
    _run(["commit", "-q", "-m", "add binary provider icon"], repo)

    assert wm._cherry_pick_dry_run(repo, _rev_parse(repo), "master") == (
        True,
        "clean",
    )


def _make_commit_detail_fixture(tmp_path):
    """A repo with an add, a modify, a rename, and a binary-file commit."""
    repo = tmp_path / "detail-fixture"
    repo.mkdir()
    _run(["init", "-q", "-b", "master"], repo)
    _run(["config", "user.email", "t@t"], repo)
    _run(["config", "user.name", "t"], repo)
    (repo / "base.txt").write_text("base\n")
    _run(["add", "base.txt"], repo)
    _run(["commit", "-q", "-m", "base"], repo)

    shas = []

    (repo / "add.txt").write_text("hello\n")
    _run(["add", "add.txt"], repo)
    _run(
        ["-c", "commit.gpgsign=false", "commit", "-q", "-m",
         "add file\n\nwith a multi-line body\nsecond line"],
        repo,
    )
    shas.append(_rev_parse(repo))

    (repo / "add.txt").write_text("hello world\n")
    _run(["add", "add.txt"], repo)
    _run(["commit", "-q", "-m", "modify file"], repo)
    shas.append(_rev_parse(repo))

    _run(["mv", "add.txt", "renamed.txt"], repo)
    _run(["commit", "-q", "-m", "rename file"], repo)
    shas.append(_rev_parse(repo))

    (repo / "blob.bin").write_bytes(bytes(range(256)))
    _run(["add", "blob.bin"], repo)
    _run(["commit", "-q", "-m", "add binary"], repo)
    shas.append(_rev_parse(repo))

    return repo, shas


def test_read_worktree_commits_batch_matches_per_commit_reads(tmp_path):
    """The batched ``git log`` parser must match the old per-commit reads
    exactly, quirks (rename numstat mismatch) included — this is a
    data-source change only, not a parsing-behavior change."""
    repo, shas = _make_commit_detail_fixture(tmp_path)

    expected = [wm._read_worktree_commit(repo, sha) for sha in shas]
    batch = wm._read_worktree_commits_batch(repo, shas)
    actual = [batch[sha] for sha in shas]

    assert actual == expected
    assert any(f.status == "R" for commit in actual for f in commit.files)
    assert any(f.path == "blob.bin" for commit in actual for f in commit.files)


def test_cleanup_preserve_verdict_demotes_repeat_warning_to_debug(tmp_path, monkeypatch, caplog):
    """First preserve verdict for a worktree logs WARNING; an unchanged
    repeat (same path, same reason) logs DEBUG instead — the fix for the
    45-line WARNING burst every prune tick on a stable set of old
    worktrees."""
    session = "sess-preserve-repeat"
    worktrees_dir, _clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch,
    )
    (worktree / "README.md").write_text("edited but not committed\n")

    caplog.set_level(logging.DEBUG, logger="agents.workspace_manager")

    wm.cleanup_session_worktrees(session, worktrees_dir=worktrees_dir)
    first_preserve = [
        r for r in caplog.records
        if "preserving" in r.getMessage()
    ]
    assert len(first_preserve) == 1
    assert first_preserve[0].levelno == logging.WARNING

    caplog.clear()

    wm.cleanup_session_worktrees(session, worktrees_dir=worktrees_dir)
    second_preserve = [
        r for r in caplog.records
        if "preserving" in r.getMessage()
    ]
    assert len(second_preserve) == 1
    assert second_preserve[0].levelno == logging.DEBUG


def test_create_worktree_recreates_empty_husk(tmp_path):
    """A dir left behind by a partial/raced removal (exists, no .git, empty)
    is recreated instead of being blindly reused — reuse would crash the
    launch at the .git read."""
    upstream = _make_upstream(tmp_path)
    clone = wm.ensure_managed_clone(str(upstream), repos_dir=tmp_path / "repos")
    worktree = tmp_path / "worktrees" / "sess-husk" / "upstream"
    worktree.mkdir(parents=True)

    wm.create_worktree(clone, worktree, "session/sess-husk")

    assert (worktree / ".git").exists()


def test_create_worktree_quarantines_nonempty_husk(tmp_path):
    """A gutted dir that still has content is moved aside, not refused
    (764df645): refusing blocked every future launch of the session, and
    renaming buries nothing -- the content stays beside its replacement."""
    upstream = _make_upstream(tmp_path)
    clone = wm.ensure_managed_clone(str(upstream), repos_dir=tmp_path / "repos")
    worktree = tmp_path / "worktrees" / "sess-husk2" / "upstream"
    worktree.mkdir(parents=True)
    (worktree / "leftover.txt").write_text("data\n")

    wm.create_worktree(clone, worktree, "session/sess-husk2")

    assert (worktree / ".git").exists()
    assert not (worktree / "leftover.txt").exists()
    [husk] = list(worktree.parent.glob("upstream.husk-*"))
    assert (husk / "leftover.txt").read_text() == "data\n"


# ── Session-unique worktree basenames (bead auto-jbz67) ────────────────


def _prepare_sessions(tmp_path, monkeypatch, sessions, *, repo_name="upstream"):
    """Prepare mounts for several sessions against one shared managed clone."""
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    monkeypatch.setattr(wm, "_worktree_basename", lambda u: repo_name)
    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    for session in sessions:
        wm.prepare_session_mounts(
            proj, session, repos_dir=repos_dir, worktrees_dir=worktrees_dir,
        )
    clone = repos_dir / "local" / "upstream.git"
    return worktrees_dir, clone


def test_worktrees_get_session_unique_registration_names(tmp_path, monkeypatch):
    """N sessions in the same repo → N distinct git registration names,
    none of which was allocated by git's suffix disambiguator."""
    sessions = ["auto-a", "auto-b", "auto-c", "auto-d"]
    worktrees_dir, _clone = _prepare_sessions(tmp_path, monkeypatch, sessions)

    names = []
    for session in sessions:
        worktree = wm._session_worktree_dir(worktrees_dir, session, "upstream")
        assert worktree.name == f"upstream-{session}"
        name = wm._worktree_metadata_name(worktree)
        # git took the basename verbatim — no ``upstream1``/``upstream2`` suffix.
        assert name == f"upstream-{session}"
        names.append(name)

    assert len(set(names)) == len(sessions), "registration names must be unique"


def test_metadata_rw_mount_resolves_to_own_registration(tmp_path, monkeypatch):
    """The read-write metadata mount must target THIS session's registration
    subdir, so ``prune``/``add``/``remove`` against siblings still hits EACCES."""
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    monkeypatch.setattr(wm, "_worktree_basename", lambda u: "upstream")
    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    mounts_a = wm.prepare_session_mounts(
        proj, "sess-a", repos_dir=repos_dir, worktrees_dir=worktrees_dir,
    )
    mounts_b = wm.prepare_session_mounts(
        proj, "sess-b", repos_dir=repos_dir, worktrees_dir=worktrees_dir,
    )
    clone = repos_dir / "local" / "upstream.git"
    wt_meta = clone / ".git" / "worktrees"

    # The rw metadata mount (host==container, no ``:ro``) points at exactly
    # this session's registration, and the two sessions never share it.
    rw_a = wt_meta / "upstream-sess-a"
    rw_b = wt_meta / "upstream-sess-b"
    assert mounts_a[str(rw_a)] == str(rw_a)
    assert mounts_b[str(rw_b)] == str(rw_b)
    # Session A never gets a read-write mount over session B's registration.
    assert str(rw_b) not in mounts_a
    # The parent worktrees dir is mounted read-only in both.
    assert mounts_a[str(wt_meta)] == f"{wt_meta}:ro"


def test_legacy_bare_basename_worktree_still_resolves(tmp_path, monkeypatch):
    """A worktree created under the old bare-``<repo>`` scheme keeps resolving
    and launching — resume must never rename or recreate a live worktree."""
    upstream = _make_upstream(tmp_path)
    url = str(upstream)
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    monkeypatch.setattr(wm, "_worktree_basename", lambda u: "upstream")
    session = "auto-legacy"

    # Simulate a pre-existing legacy worktree at the bare basename.
    clone = wm.ensure_managed_clone(url, repos_dir=repos_dir)
    legacy = worktrees_dir / session / "upstream"
    legacy.parent.mkdir(parents=True)
    wm.create_worktree(clone, legacy, f"session/{session}")
    assert (legacy / ".git").exists()

    # The resolver keeps pointing at the legacy dir, not a new unique one.
    assert wm._session_worktree_dir(worktrees_dir, session, "upstream") == legacy

    # A resume launch reuses the legacy worktree in place.
    proj = ProjectConfig(
        id="w", name="w", description="", image="img", graph_project="gp",
        repos=(RepoMount.from_url(url=url, mount="/workspace/upstream", writable=True),),
    )
    mounts = wm.prepare_session_mounts(
        proj, session, repos_dir=repos_dir, worktrees_dir=worktrees_dir,
    )
    assert mounts[str(legacy)] == "/workspace/upstream"
    assert not (worktrees_dir / session / f"upstream-{session}").exists()
    # The scan reports the bare logical repo name, not the directory basename.
    rows = wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir, live_session_names=[session],
    )
    legacy_rows = [r for r in rows if r.session_name == session]
    assert legacy_rows and all(r.repo_name == "upstream" for r in legacy_rows)


def test_scan_reports_logical_repo_name_for_unique_basename(tmp_path, monkeypatch):
    """A new-scheme ``upstream-<session>`` directory reports repo_name
    ``upstream`` so ``repo_name == 'autonomy'``-style logic keeps working."""
    session = "auto-scan"
    worktrees_dir, _clone = _prepare_sessions(tmp_path, monkeypatch, [session])
    rows = wm.scan_all_worktrees(
        worktrees_dir=worktrees_dir, live_session_names=[session],
    )
    scan_rows = [r for r in rows if r.session_name == session]
    assert scan_rows, "expected a scan row for the prepared session"
    assert all(r.repo_name == "upstream" for r in scan_rows)


def test_detect_worktree_registration_collisions(tmp_path, monkeypatch):
    """Two ``.git`` files pointing at one registration are surfaced, and a
    healthy estate reports none."""
    session = "auto-coll"
    worktrees_dir, clone = _prepare_sessions(tmp_path, monkeypatch, [session])

    # Healthy: no collisions.
    assert wm.detect_worktree_registration_collisions(
        worktrees_dir=worktrees_dir,
    ) == {}

    # Forge a second worktree dir whose ``.git`` points at the SAME
    # registration as the real one — the exact failure this guards against.
    real = wm._session_worktree_dir(worktrees_dir, session, "upstream")
    reg_name = wm._worktree_metadata_name(real)
    forged = worktrees_dir / "auto-forged" / "upstream-auto-forged"
    forged.mkdir(parents=True)
    (forged / ".git").write_text(
        (real / ".git").read_text()
    )

    collisions = wm.detect_worktree_registration_collisions(
        worktrees_dir=worktrees_dir,
    )
    key = (str(clone), reg_name)
    assert key in collisions
    assert {real.resolve(), forged.resolve()} == {
        p.resolve() for p in collisions[key]
    }


def test_prepare_session_mounts_warns_on_metadata_collision(
    tmp_path, monkeypatch, caplog,
):
    """When a sibling worktree already references the registration name this
    session would mount read-write, setup logs loudly instead of proceeding
    silently toward the eventual ``exit 128``."""
    session = "auto-warn"
    worktrees_dir, clone = _prepare_sessions(tmp_path, monkeypatch, [session])
    real = wm._session_worktree_dir(worktrees_dir, session, "upstream")

    # A stale sibling whose .git points at THIS session's registration.
    forged = worktrees_dir / "auto-sib" / "upstream-auto-sib"
    forged.mkdir(parents=True)
    (forged / ".git").write_text((real / ".git").read_text())

    others = wm._warn_on_metadata_collision(
        clone, wm._worktree_metadata_name(real), real,
        worktrees_dir=worktrees_dir,
    )
    assert forged.resolve() in {p.resolve() for p in others}

    with caplog.at_level(logging.ERROR):
        wm._warn_on_metadata_collision(
            clone, wm._worktree_metadata_name(real), real,
            worktrees_dir=worktrees_dir,
        )
    assert any(
        "WORKTREE REGISTRATION COLLISION" in rec.message for rec in caplog.records
    )


# ── Sweep memoization (auto-0peos Phase 1) ─────────────────────────────


class TestScanFingerprintCache:
    """Fingerprint-gated row memo: unchanged rows cost file reads, not
    git subprocesses; worktree HEAD/index and clone master invalidate;
    host target-head movement only rechecks autonomy rows that might be
    caught up; orphaned worktrees fall back to the full scan."""

    def _fresh(self, tmp_path, monkeypatch, session="sess-memo", repo_name="upstream"):
        wm.invalidate_row_cache()
        worktrees_dir, clone, worktree = _make_writable_session_worktree(
            tmp_path, session, monkeypatch, repo_name=repo_name,
        )
        subprocess.run(["git", "-C", str(worktree), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(worktree), "config", "user.name", "t"], check=True)
        (worktree / "w.txt").write_text("work\n")
        subprocess.run(["git", "-C", str(worktree), "add", "w.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(worktree), "-c", "commit.gpgsign=false",
             "commit", "-q", "-m", "memo work"],
            check=True,
        )
        return worktrees_dir, clone, worktree

    def test_warm_scan_reuses_rows_with_near_zero_git_calls(self, tmp_path, monkeypatch):
        worktrees_dir, _clone, _wt = self._fresh(tmp_path, monkeypatch)

        cold = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        calls_before = wm.git_call_count()
        hits_before, _ = wm.scan_cache_stats()
        warm = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        warm_calls = wm.git_call_count() - calls_before
        hits_after, _ = wm.scan_cache_stats()

        assert warm == cold
        assert hits_after - hits_before == 1
        # Dead row on a warm pass costs zero per-row git work. The only
        # spawns are the per-sweep constants (host target-branch
        # resolution: default-branch probe + rev-parse), independent of
        # row count.
        assert warm_calls <= 4, f"warm dead-row scan spawned {warm_calls} git calls"

    def test_no_target_row_reuses_across_sweeps(self, tmp_path, monkeypatch):
        """A clone with no host-side target (plain remote origin) has no
        moving head to key on — warm sweeps reuse it with zero git."""
        worktrees_dir, _clone, _wt = self._fresh(tmp_path, monkeypatch)
        first = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        calls_before = wm.git_call_count()
        hits_before, _ = wm.scan_cache_stats()

        second = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())

        hits_after, _ = wm.scan_cache_stats()
        assert second == first
        assert hits_after - hits_before == 1
        assert wm.git_call_count() == calls_before

    def _fresh_with_target(self, tmp_path, monkeypatch, session="sess-memo"):
        """Session worktree of a repo whose live host checkout (REPO_ROOT)
        tracks the same upstream — the generic moving-target case."""
        worktrees_dir, clone, worktree = self._fresh(
            tmp_path, monkeypatch, session=session, repo_name="autonomy",
        )
        upstream = next(tmp_path.glob("upstream.git"))
        target_repo = tmp_path / "target-checkout"
        subprocess.run(["git", "clone", "-q", str(upstream), str(target_repo)], check=True)
        subprocess.run(["git", "-C", str(target_repo), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(target_repo), "config", "user.name", "t"], check=True)
        monkeypatch.setattr(wm, "REPO_ROOT", target_repo)
        wm.invalidate_row_cache()   # clears the clone->target memo too
        return worktrees_dir, clone, worktree, target_repo

    def _advance(self, target_repo, name):
        (target_repo / name).write_text(name + "\n")
        subprocess.run(["git", "-C", str(target_repo), "add", name], check=True)
        subprocess.run(
            ["git", "-C", str(target_repo), "-c", "commit.gpgsign=false",
             "commit", "-q", "-m", name],
            check=True,
        )

    def test_rebase_required_row_survives_target_head_change(self, tmp_path, monkeypatch):
        """Forward target movement cannot un-require a rebase; those rows
        stay reusable even as the target head moves (56651f9c)."""
        worktrees_dir, clone, _wt, target_repo = self._fresh_with_target(
            tmp_path, monkeypatch,
        )
        self._advance(target_repo, "host-ahead.txt")
        # The clone must carry the advanced target so the row computes
        # rebase-required rather than clone-stale. A fetch into the
        # clone's checked-out branch is refused by git, so move the ref
        # directly after fetching the objects.
        branch = wm._repo_default_branch(target_repo) or "master"
        target_head = subprocess.run(
            ["git", "-C", str(target_repo), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        subprocess.run(
            ["git", "-C", str(clone), "fetch", "-q", str(target_repo), "HEAD"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(clone), "update-ref",
             "refs/heads/" + branch, target_head],
            check=True,
        )
        first = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        assert first[0].rebase_required is True
        hits_before, _ = wm.scan_cache_stats()

        self._advance(target_repo, "host-ahead-2.txt")
        second = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())

        hits_after, _ = wm.scan_cache_stats()
        assert hits_after - hits_before == 1
        assert second[0].rebase_required is True

    def test_caught_up_row_reuses_until_target_moves_then_recomputes(self, tmp_path, monkeypatch):
        """The target head is part of the reuse key: a caught-up row
        reuses while its target is still, and recomputes exactly on the
        sweep after the target advances — never every sweep."""
        worktrees_dir, _clone, _wt, target_repo = self._fresh_with_target(
            tmp_path, monkeypatch,
        )
        first = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        assert first[0].rebase_required is False
        hits_before, _ = wm.scan_cache_stats()

        # Target still: reuse (this was 72 guaranteed misses per sweep
        # before the target head joined the key).
        second = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        hits_mid, _ = wm.scan_cache_stats()
        assert hits_mid - hits_before == 1
        assert second == first

        # Target moves: exactly then, recompute.
        self._advance(target_repo, "advance.txt")
        calls_before = wm.git_call_count()
        third = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        hits_after, _ = wm.scan_cache_stats()
        assert hits_after == hits_mid
        assert wm.git_call_count() > calls_before
        assert third[0].clone_stale is True

    def test_row_cache_snapshot_round_trips_real_scanned_rows(self, tmp_path, monkeypatch):
        worktrees_dir, _clone, _wt = self._fresh(tmp_path, monkeypatch)
        wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        with wm._row_cache_lock:
            original = dict(wm._row_cache)
        state_path = tmp_path / "worktree-row-cache.state"

        wm.save_row_cache(state_path)
        wm.invalidate_row_cache()
        assert wm._row_cache == {}
        assert wm.load_row_cache(state_path) is True
        assert wm._row_cache == original

    def test_empty_cache_does_not_replace_a_prior_snapshot(self, tmp_path, monkeypatch):
        worktrees_dir, _clone, _wt = self._fresh(tmp_path, monkeypatch)
        wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        state_path = tmp_path / "worktree-row-cache.state"
        wm.save_row_cache(state_path)
        snapshot = state_path.read_bytes()

        wm.invalidate_row_cache()
        wm.save_row_cache(state_path)
        assert state_path.read_bytes() == snapshot

    def test_correctness_gate_cold_equals_warm(self, tmp_path, monkeypatch):
        worktrees_dir, _clone, _wt = self._fresh(tmp_path, monkeypatch)
        wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        warm = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        forced = wm.scan_all_worktrees(
            worktrees_dir=worktrees_dir, live_session_names=set(), use_cache=False,
        )
        assert warm == forced

    def test_new_commit_invalidates(self, tmp_path, monkeypatch):
        worktrees_dir, _clone, worktree = self._fresh(tmp_path, monkeypatch)
        first = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        assert first[0].commits_ahead == 1

        (worktree / "w2.txt").write_text("more\n")
        subprocess.run(["git", "-C", str(worktree), "add", "w2.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(worktree), "-c", "commit.gpgsign=false",
             "commit", "-q", "-m", "second"],
            check=True,
        )
        second = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        assert second[0].commits_ahead == 2

    def test_live_row_dirt_refreshes_on_cache_hit(self, tmp_path, monkeypatch):
        session = "sess-memo-live"
        worktrees_dir, _clone, worktree = self._fresh(tmp_path, monkeypatch, session=session)
        wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names={session})
        # Unstaged edit: touches neither HEAD nor index → fingerprint hit,
        # but the live row must still show the dirt.
        (worktree / "unstaged.txt").write_text("edit\n")
        rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names={session})
        assert any(f.path == "unstaged.txt" for f in rows[0].dirty_files)

    def test_liveness_restamped_on_cache_hit(self, tmp_path, monkeypatch):
        session = "sess-memo-flip"
        worktrees_dir, _clone, _wt = self._fresh(tmp_path, monkeypatch, session=session)
        dead = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        assert dead[0].session_live is False
        live = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names={session})
        assert live[0].session_live is True

    def test_orphaned_worktree_flagged_and_survives(self, tmp_path, monkeypatch):
        import shutil
        worktrees_dir, clone, worktree = self._fresh(tmp_path, monkeypatch, session="sess-orphan")
        # Simulate the prune-in-container accident: delete the gitdir the
        # worktree's .git pointer references.
        gitdir = Path((worktree / ".git").read_text().split(":", 1)[1].strip())
        shutil.rmtree(gitdir)

        rows = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        assert len(rows) == 1
        assert rows[0].orphaned is True
        assert rows[0].branch is None
        # Second pass: still no crash, still flagged.
        rows2 = wm.scan_all_worktrees(worktrees_dir=worktrees_dir, live_session_names=set())
        assert rows2[0].orphaned is True


# ── explicit live-host-root opt-in (auto-j3oj3) ──────────────────────

def test_host_root_opt_in_mounts_live_root_read_only(tmp_path):
    project = ProjectConfig(
        id="ops", name="ops", description="", image="img",
        graph_project="autonomy",
        host_root_mount_reason="reads live dashboard state",
    )
    mounts = wm.prepare_session_mounts(
        project, "sess-ops",
        repos_dir=tmp_path / "repos", worktrees_dir=tmp_path / "worktrees",
    )
    assert mounts == {str(wm.REPO_ROOT): "/workspace/repo:ro"}


def test_no_opt_in_yields_no_platform_mount_here(tmp_path):
    """Without the opt-in, prepare_session_mounts adds nothing at
    /workspace/repo — the launcher's snapshot default owns that path."""
    project = ProjectConfig(
        id="ops", name="ops", description="", image="img",
        graph_project="autonomy",
    )
    mounts = wm.prepare_session_mounts(
        project, "sess-ops",
        repos_dir=tmp_path / "repos", worktrees_dir=tmp_path / "worktrees",
    )
    assert mounts == {}


def test_host_root_opt_in_conflicts_with_repo_at_platform_path(tmp_path, monkeypatch):
    checkout = _make_local_checkout(tmp_path)
    project = ProjectConfig(
        id="ops", name="ops", description="", image="img",
        graph_project="autonomy",
        repos=(RepoMount.from_url(url=str(checkout),
                         mount="/workspace/repo", writable=False),),
        host_root_mount_reason="contradiction",
    )
    with pytest.raises(wm.WorkspaceError, match="host_root_mount conflicts"):
        wm.prepare_session_mounts(
            project, "sess-ops",
            repos_dir=tmp_path / "repos", worktrees_dir=tmp_path / "worktrees",
        )


def test_declared_local_repo_created_at_first_launch(tmp_path):
    # the declaration is the authority: a missing local_path is created
    # (bare, main, initial commit) wherever it was declared
    path = tmp_path / "org-mounts" / "metrics-data"
    repo = RepoMount(host=None, repo=None, local_path=str(path),
                     mount="/workspace/data", writable=True)
    wm._ensure_declared_local_repo(repo)
    assert path.exists()
    out = subprocess.run(
        ["git", "rev-parse", "--is-bare-repository"], cwd=path,
        capture_output=True, text=True)
    assert out.stdout.strip() == "true"
    branches = subprocess.run(
        ["git", "branch", "--list", "main"], cwd=path,
        capture_output=True, text=True).stdout
    assert "main" in branches
    # idempotent: second call is a no-op on the now-existing repo
    wm._ensure_declared_local_repo(repo)


def test_declared_local_repo_existing_non_repo_is_an_error(tmp_path):
    path = tmp_path / "plain-dir"
    path.mkdir()
    (path / "file.txt").write_text("not a repo")
    repo = RepoMount(host=None, repo=None, local_path=str(path),
                     mount="/workspace/data", writable=True)
    # existing path is left alone by the hook (only MISSING paths create) —
    # but create_local_repository on it reports the real problem
    wm._ensure_declared_local_repo(repo)  # no-op, no exception
    with pytest.raises(wm.WorkspaceError, match="not a bare Git repository"):
        wm.create_local_repository(path)


def test_remote_repo_entries_are_untouched(tmp_path):
    repo = RepoMount(host="github.com", repo="o/r",
                     mount="/workspace/r", writable=False)
    wm._ensure_declared_local_repo(repo)   # nothing to do, no exception


def test_target_branch_comes_from_the_managed_clone_when_the_host_checkout_names_none(
    tmp_path, monkeypatch,
):
    """SJC-2's code checkout is a detached reset with no main/master branch:
    the target label must come from the worktree's managed clone (master),
    not a guessed "main" that fails every git call on the worktree."""
    clone = tmp_path / "autonomy.git"
    subprocess.run(["git", "init", "-q", "-b", "master", str(clone)], check=True)
    subprocess.run(
        ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "base"],
        check=True,
    )
    monkeypatch.setattr(wm, "_autonomy_target_branch_and_head", lambda: (None, None))
    assert wm.worktree_target_branch_name(
        "sess", "autonomy", "session/sess", clone=clone,
    ) == "master"
    # A host checkout that does name its branch still wins, with no clone git.
    assert wm.worktree_target_branch_name(
        "sess", "autonomy", "session/sess",
        target_branch_and_head=("master", "abc"), clone=None,
    ) == "master"


def test_new_session_branch_starts_from_a_ready_spare(tmp_path, monkeypatch):
    """A complete spare worktree is moved into place and switched to the
    session branch; with no spare left, the next launch checks out normally."""
    upstream = _make_upstream(tmp_path)
    repos_dir = tmp_path / "repos"
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    monkeypatch.setattr(wm.time, "sleep", lambda _s: None)
    clone = wm.ensure_managed_clone(str(upstream), repos_dir=repos_dir)
    spares = tmp_path / "worktree-spares"

    assert wm.refill_worktree_spares(clone, spares, count=1) == 1
    ready = wm._spare_root(spares, clone) / "ready"
    (spare,) = list(ready.iterdir())

    first = tmp_path / "worktrees" / "s1" / "upstream-s1"
    first.parent.mkdir(parents=True)
    wm.create_worktree(clone, first, "session/s1", spares_dir=spares)

    assert not any(ready.iterdir())
    assert (first / "README.md").read_text() == "hi\n"
    head = subprocess.run(["git", "-C", str(first), "rev-parse", "--abbrev-ref", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert head == "session/s1"
    base = subprocess.run(["git", "-C", str(clone), "rev-parse", wm._repo_integration_base_ref(clone)],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert subprocess.run(["git", "-C", str(first), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip() == base
    # The registration keeps the spare's unique name; nothing else claims it.
    assert wm._worktree_metadata_name(first) == spare.name

    second = tmp_path / "worktrees" / "s2" / "upstream-s2"
    second.parent.mkdir(parents=True)
    wm.create_worktree(clone, second, "session/s2", spares_dir=spares)
    assert (second / "README.md").exists()
    assert wm._worktree_metadata_name(second) == "upstream-s2"


def test_spare_that_cannot_switch_falls_back_to_the_branch_it_created(tmp_path, monkeypatch):
    """checkout -B can create the session branch and then fail; the normal
    path must attach to that branch instead of failing on 'already exists'."""
    upstream = _make_upstream(tmp_path)
    repos_dir = tmp_path / "repos"
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    monkeypatch.setattr(wm.time, "sleep", lambda _s: None)
    clone = wm.ensure_managed_clone(str(upstream), repos_dir=repos_dir)
    spares = tmp_path / "worktree-spares"
    wm.refill_worktree_spares(clone, spares, count=1)

    real_run_git = wm._run_git

    def checkout_creates_branch_then_fails(args, *, cwd=None, timeout=600):
        if "checkout" in args and "-B" in args:
            branch = args[args.index("-B") + 1]
            real_run_git(["branch", branch], cwd=clone)
            raise wm.WorkspaceError("simulated checkout failure")
        return real_run_git(args, cwd=cwd, timeout=timeout)

    monkeypatch.setattr(wm, "_run_git", checkout_creates_branch_then_fails)
    target = tmp_path / "worktrees" / "s1" / "upstream-s1"
    target.parent.mkdir(parents=True)
    wm.create_worktree(clone, target, "session/s1", spares_dir=spares)

    head = subprocess.run(["git", "-C", str(target), "rev-parse", "--abbrev-ref", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert head == "session/s1"
    assert (target / "README.md").exists()


def test_get_session_worktree_bundle_carries_exactly_the_ahead_commits(tmp_path, monkeypatch):
    session = "sess-bundle"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(
        tmp_path, session, monkeypatch, repo_name="autonomy",
    )
    subprocess.run(["git", "-C", str(worktree), "config", "user.email", "a@b"], check=True)
    subprocess.run(["git", "-C", str(worktree), "config", "user.name", "Author"], check=True)
    for name in ("one.txt", "two.txt"):
        (worktree / name).write_text(name + "\n")
        subprocess.run(["git", "-C", str(worktree), "add", name], check=True)
        subprocess.run(
            ["git", "-C", str(worktree), "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"add {name}"],
            check=True,
        )
    head = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
    ).stdout.strip()

    data = wm.get_session_worktree_bundle(session, "autonomy", worktrees_dir=worktrees_dir)

    bundle = tmp_path / "x.bundle"
    bundle.write_bytes(data)
    heads = subprocess.run(
        ["git", "-C", str(clone), "bundle", "list-heads", str(bundle)],
        capture_output=True, text=True, check=True,
    ).stdout
    assert head in heads
    ref = heads.split()[1]
    subprocess.run(["git", "-C", str(clone), "fetch", "-q", str(bundle), ref], check=True)
    log = subprocess.run(
        ["git", "-C", str(clone), "log", "--format=%an|%s", "FETCH_HEAD", "-2"],
        capture_output=True, text=True, check=True,
    ).stdout.split("\n")
    assert log[:2] == ["Author|add two.txt", "Author|add one.txt"]


def _rev(repo: Path, ref: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "rev-parse", ref],
                          capture_output=True, text=True, check=True).stdout.strip()


def test_a_landing_on_the_live_checkout_is_the_next_launch_base(tmp_path, monkeypatch, caplog):
    """auto-kdipb (2026-11-20): SJC-3's VM session was bundled at e748411c
    (Nov 19) while Home's master was 72802bd69. Landings made on the live
    checkout by hand never reached the managed clone — only the dashboard's
    own merge paths sync it — so every later launch started on its old base.
    A platform clone follows the live checkout at launch; a clone of another
    repository is untouched."""
    upstream = _make_upstream(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    other_upstream = _make_upstream(other)
    repos_dir = tmp_path / "repos"
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / (Path(u).parent.name + ".git"),
    )
    addresses = {f"{u.parent.name}.git": str(u) for u in (upstream, other_upstream)}
    monkeypatch.setattr(wm, "recorded_address", lambda copy: addresses[copy.name])
    live = _make_host_checkout(tmp_path, upstream, "live")
    monkeypatch.setattr(wm, "REPO_ROOT", live)

    clone = wm.ensure_managed_clone(str(upstream), repos_dir=repos_dir)
    other_clone = wm.ensure_managed_clone(str(other_upstream), repos_dir=repos_dir)
    landed_before = _rev(live, "main")
    assert _rev(clone, wm._repo_integration_base_ref(clone)) == landed_before

    # A landing by plain git on the live checkout: no dashboard path runs.
    subprocess.run(["git", "-C", str(live), "checkout", "-q", "-b", "review/x"], check=True)
    (live / "landed.txt").write_text("landed\n")
    subprocess.run(["git", "-C", str(live), "add", "landed.txt"], check=True)
    subprocess.run(["git", "-C", str(live), "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "landed"], check=True)
    subprocess.run(["git", "-C", str(live), "checkout", "-q", "main"], check=True)
    subprocess.run(["git", "-C", str(live), "merge", "-q", "--ff-only", "review/x"], check=True)
    landed = _rev(live, "main")
    other_base = _rev(other_clone, wm._repo_integration_base_ref(other_clone))

    with caplog.at_level("INFO", logger=wm.logger.name):
        wm.ensure_managed_clone(str(upstream), repos_dir=repos_dir)
        wm.ensure_managed_clone(str(other_upstream), repos_dir=repos_dir)

    assert _rev(clone, wm._repo_integration_base_ref(clone)) == landed
    assert f"{landed_before} -> {landed}" in caplog.text
    # Not the platform: its base stays its origin's.
    assert _rev(other_clone, wm._repo_integration_base_ref(other_clone)) == other_base
    assert _rev(other_clone, "main") == _rev(other_upstream, "main")


def test_a_detached_live_checkout_gives_a_launch_nothing_to_sync(tmp_path, monkeypatch, caplog):
    """auto-kdipb: SJC-2 deploys its live checkout as a detached reset, with
    no local main/master (peer-update.sh moves that clone itself). Its
    origin/HEAD still names a default branch, but there is no local head to
    sync from: a launch there neither syncs nor fails."""
    upstream = _make_upstream(tmp_path)
    repos_dir = tmp_path / "repos"
    monkeypatch.setattr(
        wm, "managed_clone_path",
        lambda u, *, repos_dir=repos_dir: repos_dir / "local" / "upstream.git",
    )
    live = _make_host_checkout(tmp_path, upstream, "live-detached")
    subprocess.run(["git", "-C", str(live), "checkout", "-q", "--detach"], check=True)
    subprocess.run(["git", "-C", str(live), "branch", "-q", "-D", "main"], check=True)
    assert wm._repo_default_branch(live) == "main"          # named by origin/HEAD only
    monkeypatch.setattr(wm, "REPO_ROOT", live)

    clone = wm.ensure_managed_clone(str(upstream), repos_dir=repos_dir)
    before = _rev(clone, "main")
    with caplog.at_level("INFO", logger=wm.logger.name):
        wm.ensure_managed_clone(str(upstream), repos_dir=repos_dir)

    assert _rev(clone, "main") == before == _rev(upstream, "main")
    assert wm._managed_clone_synced_source_head(clone, "main") is None
    assert "moved to the live checkout's" not in caplog.text


# ── A session that goes on after the computer restarted ─────────────


@pytest.fixture
def cut_off(tmp_path, monkeypatch):
    """A session with committed and uncommitted work, and nothing outside to
    be reached: ``resume(**kw)`` prepares it, ``git(*args)`` runs in its folder."""
    from types import SimpleNamespace

    session = "sess-cut-off"
    worktrees_dir, clone, worktree = _make_writable_session_worktree(tmp_path, session, monkeypatch)
    upstream = next(tmp_path.glob("upstream.git"))

    def git(*args, cwd=worktree):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout
    (worktree / "done.txt").write_text("done")
    git("add", "done.txt")
    git("commit", "-q", "--no-verify", "-m", "work")
    (worktree / "half.txt").write_text("half")
    (worktree / "README.md").write_text("changed")
    # Outside nothing can be read any more.
    (upstream / "packed-refs").write_text("not a list of refs\n")

    def resume(writable=True, **kw):
        proj = ProjectConfig(id="w", name="w", description="", image="img", graph_project="gp", repos=(
            RepoMount.from_url(url=str(upstream), mount="/workspace/upstream", writable=writable),))
        return wm.prepare_session_mounts(
            proj, session if writable else "sess-readonly", repos_dir=tmp_path / "repos",
            worktrees_dir=worktrees_dir, **{"resumed": True, **kw},
        )
    return SimpleNamespace(resume=resume, git=git, clone=clone, worktree=worktree,
                           state=lambda: (git("rev-parse", "HEAD"), git("status", "--porcelain"), git("branch", "-vv")))


def test_a_session_whose_folder_is_here_resumes_without_what_is_outside(cut_off, monkeypatch):
    before = cut_off.state()
    with pytest.raises(wm.WorkspaceError):
        cut_off.resume(resumed=False)
    asked = []
    monkeypatch.setattr(wm, "_owner_git_auth", lambda *a: asked.append(a) or {})
    mounts = cut_off.resume()
    assert mounts[str(cut_off.worktree)] == "/workspace/upstream"
    assert cut_off.state() == before and "half.txt" in before[1]
    assert not asked  # no secret either
    assert cut_off.resume(writable=False)[str(cut_off.clone)] == "/workspace/upstream:ro"


def test_resume_uses_the_worktree_when_the_workspace_source_changes(tmp_path):
    original_dir = tmp_path / "original"
    original_dir.mkdir()
    original = _make_upstream(original_dir)
    secondary_dir = tmp_path / "secondary"
    secondary_dir.mkdir()
    secondary = _make_upstream(secondary_dir).rename(secondary_dir / "second.git")
    replacement = tmp_path / "unavailable" / original.name
    new = tmp_path / "unavailable" / "new.git"
    replacement.mkdir(parents=True)
    new.mkdir()
    repos_dir = tmp_path / "repos"
    worktrees_dir = tmp_path / "worktrees"
    session = "sess-source-changed"

    def prepare(source, *, added=False, removed=False, **kwargs):
        sources = [(source, "/workspace/primary")]
        if not removed:
            sources.append((secondary, "/workspace/second"))
        if added:
            sources.append((new, "/workspace/new"))
        project = ProjectConfig(id="w", name="w", description="", image="img", graph_project="gp",
                                repos=tuple(RepoMount.from_url(url=str(url), mount=mount, writable=True)
                                            for url, mount in sources))
        return wm.prepare_session_mounts(project, session, repos_dir=repos_dir,
                                         worktrees_dir=worktrees_dir, **kwargs)

    first = prepare(original)
    primary = next(Path(path) for path, mount in first.items() if mount == "/workspace/primary")
    second = next(Path(path) for path, mount in first.items() if mount == "/workspace/second")
    (primary / "README.md").write_text("changed")
    (second / "draft.txt").write_text("draft")

    notices = []
    assert prepare(replacement, resumed=True, resume_notices=notices) == first
    assert len(notices) == 1 and "The workspace now names" in notices[0]
    assert (primary / "README.md").read_text() == "changed"
    assert (second / "draft.txt").read_text() == "draft"

    notices.clear()
    mounts = prepare(replacement, resumed=True, removed=True, resume_notices=notices)
    assert mounts[str(primary)] == "/workspace/primary"
    assert str(second) not in mounts
    assert (second / "draft.txt").read_text() == "draft"
    assert any("no longer lists" in notice and "second.git" in notice for notice in notices)
    with pytest.raises(wm.WorkspaceError, match="cannot match"):
        prepare(replacement, resumed=True, removed=True, added=True)

    (second / "draft.txt").unlink()
    second_clone = wm.managed_clone_path(str(secondary), repos_dir=repos_dir)
    wm.git_at(["worktree", "remove", str(second)], cwd=second_clone, check=True)
    notices.clear()
    assert prepare(replacement, resumed=True, added=True, resume_notices=notices,
                   previous_repo_mounts=["/workspace/primary", "/workspace/second"]) == first
    assert (second / "README.md").read_text() == "hi\n"
    assert any("without new.git" in notice for notice in notices)


@pytest.mark.parametrize("broken", ["gone", "its list of files", "its commit"])
def test_a_folder_that_isnt_whole_is_prepared_as_at_first_and_says_what_fails(cut_off, broken):
    import shutil

    metadata = cut_off.clone / ".git" / "worktrees" / wm._worktree_metadata_name(cut_off.worktree)
    if broken == "gone":
        shutil.rmtree(cut_off.worktree)
    elif broken == "its list of files":
        (metadata / "index").write_bytes(b"\0" * 40)
    else:
        (metadata / "HEAD").write_bytes(b"\0" * 41)
    reason = "fetch origin" if broken == "gone" else "Git cannot read the existing worktree"
    with pytest.raises(wm.WorkspaceError, match=reason):
        cut_off.resume()


def test_a_lock_left_behind_by_a_restart_is_taken_away_and_no_other(cut_off, monkeypatch):
    monkeypatch.setattr(wm.time, "sleep", lambda s: None)
    git_dir = cut_off.clone / ".git"
    own = git_dir / "worktrees" / wm._worktree_metadata_name(cut_off.worktree)
    other = git_dir / "worktrees" / "somebody-else"
    other.mkdir()
    started = wm._computer_started()
    old = [git_dir / "config.lock", git_dir / "refs" / "heads" / "x.lock", own / "index.lock"]
    theirs, new = other / "index.lock", git_dir / "packed-refs.lock"
    for lock in (*old, theirs, new):
        lock.write_text("")
    for lock in (*old, theirs):
        os.utime(lock, (started - 60, started - 60))
    cut_off.resume()
    assert not any(lock.exists() for lock in old)
    assert theirs.exists() and new.exists()
    cut_off.git("add", "half.txt")  # the session can go on


def test_a_lock_that_somebody_writes_to_stays(cut_off, monkeypatch):
    lock = cut_off.clone / ".git" / "config.lock"
    lock.write_text("")
    long_ago = wm._computer_started() - 60
    os.utime(lock, (long_ago, long_ago))
    monkeypatch.setattr(wm.time, "sleep", lambda s: os.utime(lock, (long_ago + 1, long_ago + 1)))
    assert wm._drop_locks_from_before(cut_off.clone / ".git") == [] and lock.exists()
    monkeypatch.setattr(wm, "_computer_started", lambda: None)  # not known: nothing is touched
    assert wm._drop_locks_from_before(cut_off.clone / ".git") == []
