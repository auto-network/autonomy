"""Every copy of a repository lies in a folder of its own under data/repos."""
from pathlib import Path

import pytest

from agents.workspace_manager import WorkspaceError, local_workspace_repo_path, managed_clone_path
from agents.workspace_settings import resolve_local_repo_path

ROOT = Path("/D/repos")


@pytest.mark.parametrize("url, place", [
    ("git@github.com:o/r.git", "github.com/o/r.git"),
    ("ssh://git@git.example.org/srv/r.git", "git.example.org/srv/r.git"),
    ("https://github.com/o/r", "github.com/o/r.git"),
    ("/x/data/workspace-repos/alpha/ws", "local/alpha/ws.git"),
    ("/srv/mirror", "local/srv/mirror.git"),
])
def test_where_it_lies(url, place):
    assert managed_clone_path(url, repos_dir=ROOT) == ROOT / place


@pytest.mark.parametrize("url", [
    "git@..:agent-runs/s/x.git", "git@github.com:../../agent-runs/s/x.git", "ssh://git@github.com/../../x.git",
    "git@github.com:o/./r.git", "git@github.com:o/...git", "/x/workspace-repos/../../orgs", "/srv/../etc",
    "git@local:beta/ws.git", "https://LOCAL/beta/ws", "git@github.com:o/r.git/inside.git",
    "-u@h:o/r.git", "git@-oX:o/r.git", "git@h:-o/r.git", "git@h:..",
])
def test_no_other_place(url):
    with pytest.raises(WorkspaceError):
        managed_clone_path(url, repos_dir=ROOT)


def test_nor_behind_a_link(tmp_path):
    (tmp_path / "repos").mkdir()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "repos" / "github.com").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(WorkspaceError, match="code address isn't one we can use"):
        managed_clone_path("git@github.com:o/r.git", repos_dir=tmp_path / "repos")


@pytest.mark.parametrize("make", [local_workspace_repo_path, resolve_local_repo_path])
def test_a_local_repository_is_named_by_plain_names(make):
    assert make("alpha", "my-ws").parts[-3:] == ("workspace-repos", "alpha", "my-ws")
    assert managed_clone_path(str(make("alpha", "my-ws")), repos_dir=ROOT) == ROOT / "local/alpha/my-ws.git"
    for org, workspace in (("..", "ws"), ("alpha", ".."), ("alpha", "../beta/ws"), ("alpha/..", "ws"), ("", "ws")):
        with pytest.raises((WorkspaceError, ValueError)):
            make(org, workspace)


def test_one_rows_address_doesnt_stop_the_look_for_a_commit_in_the_others(monkeypatch):
    """The lookup goes through every workspace's copies."""
    from types import SimpleNamespace

    from tools.dashboard import server

    def spaces(*urls):
        return {str(n): SimpleNamespace(repos=[SimpleNamespace(url=url)]) for n, url in enumerate(urls)}
    monkeypatch.setattr(server.workspace_settings, "load_workspaces", lambda: spaces("git@..:x.git", "git@h:o/r.git"))
    assert [p.name for p in server._copies_of(None)] == ["r.git"]
