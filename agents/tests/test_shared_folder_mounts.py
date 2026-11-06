"""A shared-folder mount puts the machine's copy into a Docker session
read-only, plus an empty working directory for a later lease
(graph://0fba493b-78d v12, "Into sessions" and component 4)."""
from __future__ import annotations

import pytest

from agents import mount_plan
from agents import workspace_manager as wm
from agents.workspace_settings import WorkspaceV1
from tools.graph.schemas.mount import SET_ID as MOUNT_SET_ID, WorkspaceMountV3
from tools.graph.settings_ops import ResolvedSetting

ORG = "autonomy"


@pytest.fixture
def store(tmp_path, monkeypatch):
    root = tmp_path / "shared-folders"
    monkeypatch.setenv("AUTONOMY_SHARED_FOLDERS_DIR", str(root))
    return root


def _rs(key, **payload) -> ResolvedSetting:
    return ResolvedSetting(
        id=f"mock-{key}", set_id=MOUNT_SET_ID, stored_revision=3, key=key,
        payload=WorkspaceMountV3(**payload), state="raw", supersedes=None,
        excludes=None, deprecated=False, successor_id=None,
        created_at="2026-11-05T00:00:00Z", updated_at="2026-11-05T00:00:00Z",
        target_revision=None, org=ORG, upconverted=False,
    )


def _shared(required=True):
    return _rs("librarian:db", container_path="/shared/librarian", kind="dir",
               mode="ro", visibility="organization", shared_folder="librarian-db",
               required=required)


def _prepare(tmp_path, mounts, session="auto-1105-1"):
    ws = WorkspaceV1(id="librarian", name="Librarian", description="", image="img",
                     graph_project=ORG, repos=(), mounts=mounts)
    return wm.prepare_session_mounts(ws, session, repos_dir=tmp_path / "repos",
                                     worktrees_dir=tmp_path / "wt")


def test_the_read_path_is_the_machine_copy_read_only_and_never_waits(tmp_path, store):
    result = _prepare(tmp_path, {"librarian:db": _shared()})
    copy = store / ORG / "librarian-db" / "current"
    # Not joined yet: an empty directory now, filled in place later.
    assert copy.is_dir() and not any(copy.iterdir())
    assert result[str(copy)] == "/shared/librarian:ro"


def test_every_declaring_session_gets_an_empty_working_directory(tmp_path, store):
    result = _prepare(tmp_path, {"librarian:db": _shared()})
    work = store / ORG / "librarian-db" / "work" / "auto-1105-1"
    assert work.is_dir() and not any(work.iterdir())
    spec = result[str(work)]
    # Strict bind, so its receive-only propagation survives emission.
    assert isinstance(spec, mount_plan.BindRefuseMissing)
    assert str(spec) == "/shared/librarian-work:rw"
    assert spec.bind_propagation == "rslave"


def test_every_declaring_session_gets_a_commit_directory_beside_its_working_path(tmp_path, store):
    result = _prepare(tmp_path, {"librarian:db": _shared()})
    commit = store / ORG / "librarian-db" / "commit" / "auto-1105-1"
    assert commit.is_dir() and not any(commit.iterdir())
    # Read-write, and a plain bind: the host only writes files into it.
    assert result[str(commit)] == "/shared/librarian-commit:rw"


def test_a_commit_directory_that_cannot_be_created_launches_without_it(tmp_path, store):
    folder = store / ORG / "librarian-db"
    folder.mkdir(parents=True)
    (folder / "commit").write_text("a file where the commit directory should be")
    result = _prepare(tmp_path, {"librarian:db": _shared()})
    # The session still launches with its read path; no commit or working bind.
    assert result[str(folder / "current")] == "/shared/librarian:ro"
    assert not any("-commit" in str(v) or "-work" in str(v) for v in result.values())


def test_two_sessions_share_the_copy_but_not_the_working_directory(tmp_path, store):
    one = _prepare(tmp_path, {"librarian:db": _shared()}, session="s1")
    two = _prepare(tmp_path, {"librarian:db": _shared()}, session="s2")
    copy = str(store / ORG / "librarian-db" / "current")
    assert copy in one and copy in two
    assert (str(store / ORG / "librarian-db" / "work" / "s1") in one
            and str(store / ORG / "librarian-db" / "work" / "s2") not in one)


def test_on_a_containerized_node_the_working_directory_binds_from_the_daemon_frame(
        tmp_path, store, monkeypatch):
    topo = mount_plan.NodeTopology(is_host_process=False, volumes=(mount_plan.NodeVolume(
        name="autonomy-data", mount_point=str(tmp_path),
        host_source="/var/lib/docker/volumes/autonomy-data/_data"),))
    monkeypatch.setattr(mount_plan, "discover_topology", lambda: topo)
    monkeypatch.setattr(mount_plan, "_DATA_ROOT", tmp_path)
    result = _prepare(tmp_path, {"librarian:db": _shared()})
    daemon = ("/var/lib/docker/volumes/autonomy-data/_data/shared-folders/"
              f"{ORG}/librarian-db/work/auto-1105-1")
    assert str(result[daemon]) == "/shared/librarian-work:rw"
    # The read path stays a node path; the mount plan maps it like any other.
    assert result[str(store / ORG / "librarian-db" / "current")] == "/shared/librarian:ro"
    # So does the commit directory: a plain bind nothing is mounted onto.
    commit = store / ORG / "librarian-db" / "commit" / "auto-1105-1"
    assert result[str(commit)] == "/shared/librarian-commit:rw"
    mapped = mount_plan.resolve(mount_plan.mount_spec(str(commit), "/shared/librarian-commit"), topo)
    # Through the node's data volume, as the read path is.
    assert (mapped.volume, mapped.subpath) == (
        "autonomy-data", f"shared-folders/{ORG}/librarian-db/commit/auto-1105-1")


# ── propagation: the host must make the store a shared mount ────────────────

def _readiness():
    return wm.check_org_mount_readiness(
        key="librarian:db",
        payload={"container_path": "/shared/librarian", "kind": "dir", "mode": "ro",
                 "visibility": "organization", "shared_folder": "librarian-db"},
        org=ORG,
    )


def test_readiness_names_the_host_fix_when_the_store_does_not_propagate(store, monkeypatch):
    import agents.session_launcher as sl
    monkeypatch.setattr(sl, "daemon_propagating_cached", lambda sources: set())
    (finding,) = _readiness()
    assert finding.kind == "shared_folder_not_propagating"
    assert finding.severity == "advisory"
    assert f"mount --make-rshared {store}" in finding.detail


def test_readiness_is_silent_when_it_propagates_or_cannot_be_probed(store, monkeypatch):
    import agents.session_launcher as sl
    monkeypatch.setattr(sl, "daemon_propagating_cached", lambda sources: set(sources))
    assert _readiness() == ()
    monkeypatch.setattr(sl, "daemon_propagating_cached", lambda sources: None)
    assert _readiness() == ()


def test_the_launch_says_so_when_the_working_path_would_bind_private(
        tmp_path, store, capsys):
    import agents.session_launcher as sl
    mounts = _prepare(tmp_path, {"librarian:db": _shared()})
    plan = mount_plan.MountPlan()
    for source, spec in mounts.items():
        plan.set(mount_plan.mount_spec(source, spec))
    topo = mount_plan.NodeTopology(is_host_process=True)
    work = str(store / ORG / "librarian-db" / "work" / "auto-1105-1")

    sl._warn_shared_folder_work_private(plan, topo, {work})
    assert "WARNING" not in capsys.readouterr().err

    sl._warn_shared_folder_work_private(plan, topo, set())
    err = capsys.readouterr().err
    assert "/shared/librarian-work binds private" in err
    assert f"mount --make-rshared {store}" in err
    # The binds a private mount yields are still emitted: the launch proceeds.
    argv = mount_plan.mount_args(plan, topo, set())
    assert any(f"src={work}" in a and "bind-propagation" not in a for a in argv)


# ── launch never refuses or waits for a shared folder (v13) ─────────────────

def test_a_disabled_folder_launches_with_an_empty_placeholder_and_no_copy_directory(
        tmp_path, store, monkeypatch):
    from tools.network.shared_folders import keep
    monkeypatch.setattr(keep.MachineDisabledFolders, "is_disabled",
                        lambda self, org, folder: (org, folder) == (ORG, "librarian-db"))
    result = _prepare(tmp_path, {"librarian:db": _shared()})
    placeholder = store / ".empty"
    assert result[str(placeholder)] == "/shared/librarian:ro"
    assert placeholder.is_dir() and not any(placeholder.iterdir())
    # Nothing is created for the folder itself, the copy directory least of all.
    assert not (store / ORG / "librarian-db").exists()
    assert not any("-work" in str(v) for v in result.values())
    assert not any("-commit" in str(v) for v in result.values())


def test_a_folder_that_cannot_be_created_here_launches_without_the_mount(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the store directory should be")
    monkeypatch.setenv("AUTONOMY_SHARED_FOLDERS_DIR", str(blocked))
    result = _prepare(tmp_path, {"librarian:db": _shared(required=True)})
    assert not any(str(v).startswith("/shared/librarian") for v in result.values())
