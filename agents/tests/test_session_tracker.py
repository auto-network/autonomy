"""A session gets a folder with its own organization's tracker, never the original."""
from __future__ import annotations

import json

import pytest

from agents import session_launcher, session_tracker
from tools import beads_provision, data_paths


@pytest.fixture
def trackers(tmp_path, monkeypatch):
    """The shared tracker and shed's own; no other can be made here."""
    monkeypatch.setattr(session_launcher, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(data_paths, "DATA_ROOT", tmp_path)
    monkeypatch.setenv("BEADS_DIR", str(tmp_path / ".beads"))
    monkeypatch.delenv("AUTONOMY_DEFAULT_ORG", raising=False)
    for place, database in ((".beads", "auto"), (".beads/orgs/shed", "shed")):
        folder = tmp_path / place
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "metadata.json").write_text(json.dumps({"dolt_database": database}))
        (folder / "credentials.env").write_text(f"BEADS_DOLT_SERVER_USER={database}\nBEADS_DOLT_PASSWORD=pw-{database}\n")

    monkeypatch.setattr(session_launcher, "_ensure_platform_snapshot", lambda: None)

    def cannot(*_a, **_k):
        raise beads_provision.BeadsProvisionError("no tracker service")
    monkeypatch.setattr(beads_provision, "ensure_org_beads_dir", cannot)
    return tmp_path


def _given(root, org, **more):
    plan, _env = session_launcher.build_mount_plan(
        run_dir=root / "run", sessions_dir=root / "sess", harness="claude", working_dir="/workspace/repo", org=org, **more)
    from pathlib import Path
    return Path(next(s.source for s in plan.specs() if s.dest == "/data/.beads"))


def _database(folder):
    return json.loads((folder / "metadata.json").read_text())["dolt_database"]


def test_a_session_has_its_own_organizations_tracker_in_a_folder_of_its_own(trackers):
    given = _given(trackers, "shed")
    assert _database(given) == "shed" and "pw-shed" in (given / "credentials.env").read_text()
    assert trackers / ".beads" not in (given, *given.parents)
    assert not (given / "orgs").exists()
    modes = {p.name: p.stat().st_mode & 0o777 for p in (given, given / "metadata.json", given / "credentials.env")}
    assert modes == {given.name: 0o700, "metadata.json": 0o644, "credentials.env": 0o600}
    assert (given / ".beads-credential-key").read_bytes() == b""


@pytest.mark.parametrize("org", [None, "autonomy"])
def test_the_shared_tracker_comes_without_the_other_organizations(trackers, org):
    given = _given(trackers, org)
    assert _database(given) == "auto" and not (given / "orgs").exists()
    assert sorted(p.name for p in given.iterdir()) == [".beads-credential-key", "credentials.env", "metadata.json"]


def test_without_a_tracker_a_session_starts_with_an_empty_one_and_nobodys_password(trackers):
    given = _given(trackers, "garden")
    assert [p.name for p in given.iterdir()] == [".beads-credential-key"]
    assert session_launcher._beads_credential_env_args("garden") == []
    assert session_launcher._beads_credential_secret_env("garden") == {}
    assert given != _given(trackers, "orchard")                 # nor a folder with somebody else in it


def test_what_a_session_writes_there_changes_no_tracker(trackers):
    before = {p: p.read_bytes() for p in (trackers / ".beads").rglob("*") if p.is_file()}
    given = _given(trackers, "shed")
    (given / "metadata.json").write_text('{"dolt_database": "garden"}')
    (given / "credentials.env").unlink()
    (given / "credentials.env").symlink_to(trackers / ".beads" / "credentials.env")
    assert {p: p.read_bytes() for p in (trackers / ".beads").rglob("*") if p.is_file()} == before
    again = _given(trackers, "shed")                            # and the next start has it right
    assert again == given and _database(again) == "shed" and not (again / "credentials.env").is_symlink()
    assert {p: p.read_bytes() for p in (trackers / ".beads").rglob("*") if p.is_file()} == before


def test_a_link_among_a_trackers_files_is_not_followed(trackers):
    file = trackers / ".beads" / "orgs" / "shed" / "credentials.env"
    file.unlink()
    file.symlink_to(trackers / ".beads" / "credentials.env")
    given = _given(trackers, "shed")
    assert not (given / "credentials.env").exists() and _database(given) == "shed"


@pytest.mark.parametrize("org", ["../shed", "a/b", ".."])
def test_a_name_that_is_no_organization_gets_no_folder(trackers, org):
    with pytest.raises(ValueError):
        session_tracker.folder(org, beads_root=trackers / ".beads", data_root=trackers)


def test_the_host_terminal_keeps_the_originals(trackers):
    assert _given(trackers, None, allow_docker_socket=True) == trackers / ".beads"


def test_a_trackers_file_says_only_how_its_database_is_reached(trackers):
    (trackers / ".beads" / "credentials.env").write_text(
        "# the tracker\nBEADS_DOLT_SERVER_USER=u\nBEADS_DOLT_PASSWORD=p=1\nPATH=/elsewhere\nHOME=/elsewhere\nno line\n")
    assert data_paths.beads_client_env() == {"BEADS_DOLT_SERVER_USER": "u", "BEADS_DOLT_PASSWORD": "p=1"}


@pytest.mark.parametrize("here,place", [
    ({}, ("dolt", "3306")), ({"BEADS_DOLT_SERVER_HOST": "db.example", "BEADS_DOLT_SERVER_PORT": "3307"}, ("db.example", "3307")),
    ({"BEADS_DOLT_SERVER_HOST": "", "BEADS_DOLT_SERVER_PORT": ""}, ("dolt", "3306"))])
def test_the_port_of_the_tracker_goes_where_its_host_goes(monkeypatch, here, place):
    for name in ("BEADS_DOLT_SERVER_HOST", "BEADS_DOLT_SERVER_PORT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in here.items():
        monkeypatch.setenv(name, value)
    host, port = place
    assert session_tracker.server_env() == ["-e", f"BEADS_DOLT_SERVER_HOST={host}", "-e", f"BEADS_DOLT_SERVER_PORT={port}"]
