"""Organization Settings → Shared mounts: the screen's read, against a real
Settings store (approved design a2357a71)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import tools.graph.schemas  # noqa: F401 — registers every set
from tools.dashboard import shared_folder_view
from tools.graph import settings_ops
from tools.graph.db import GraphDB

NOW = 1_793_900_000
PERSONA = "b" * 64
HEAD = {
    "generation": 12, "manifest_sha256": "a" * 64, "committed_at": NOW - 600,
    "delta_sha256": "d" * 64, "delta_bytes": 4_100_000, "folder_bytes": 812_000_000,
}


def _mount(folder, path):
    return {"container_path": path, "kind": "dir", "mode": "ro",
            "visibility": "organization", "shared_folder": folder}


@pytest.fixture
def org(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.setenv("AUTONOMY_CONTAINER", "0")
    GraphDB.create_org_db("acme").close()
    add = lambda set_id, rev, key, payload: settings_ops.add_setting(  # noqa: E731
        set_id, rev, key, payload, org="acme", state="raw")
    add("autonomy.org.shared-folder", 1, "release-data",
        {"name": "Release workflow data", "description": "Files passed between release steps."})
    add("autonomy.org.shared-folder", 1, "notes", {"name": "Release notes"})
    add("autonomy.org.shared-folder", 1, "new-folder", {"name": "A new folder"})
    add("autonomy.org.shared-folder-head", 1, "release-data", HEAD)
    add("autonomy.org.shared-folder-head", 1, "notes", {**HEAD, "generation": 3, "folder_bytes": 18_400_000})
    add("autonomy.org.shared-folder-lease", 1, "notes",
        {"session": "auto-1105-185501", "machine": "c" * 64, "persona": PERSONA, "expires": NOW + 200})
    add("autonomy.org.shared-folder-lease", 1, "release-data",
        {"session": "auto-1105-000000", "machine": "c" * 64, "persona": PERSONA, "expires": NOW - 1})
    add("autonomy.org.member-profile", 1, PERSONA, {"display_name": "Dana Okafor"})
    add("autonomy.workspace.mount", 3, "release:data", _mount("release-data", "/workspace/release-data"))
    add("autonomy.workspace.mount", 3, "release:notes", _mount("notes", "/workspace/notes"))
    add("autonomy.workspace.mount", 3, "docs:notes", _mount("notes", "/docs/notes"))
    add("autonomy.workspace.mount", 3, "docs:plain",
        {"container_path": "/docs/plain", "kind": "dir", "mode": "ro"})
    yield
    GraphDB.close_all_pooled()


LOCAL = {
    "release-data": {"state": "behind", "generation": 9, "head_generation": 12},
    "notes": {"state": "current", "generation": 3, "head_generation": 3},
}


def _view(local=LOCAL):
    return shared_folder_view.folder_view("acme", local_status=lambda slug: local, now=NOW)


def test_each_folder_carries_exactly_the_view_state(org):
    view = _view()
    assert view["service_running"] is True
    by_id = {f["id"]: f for f in view["folders"]}
    assert [f["name"] for f in view["folders"]] == [
        "A new folder", "Release notes", "Release workflow data"]
    assert by_id["release-data"] == {
        "id": "release-data", "name": "Release workflow data",
        "description": "Files passed between release steps.",
        "workspaces": ["release"],
        "head": {"generation": 12, "committed_at": NOW - 600,
                 "delta_bytes": 4_100_000, "folder_bytes": 812_000_000},
        "lease": None,                               # its lease expired
        "local": LOCAL["release-data"],
    }


def test_a_held_lease_shows_the_session_and_the_holders_display_name_never_the_key(org):
    notes = {f["id"]: f for f in _view()["folders"]}["notes"]
    assert notes["lease"] == {"session": "auto-1105-185501", "persona_name": "Dana Okafor"}
    assert notes["workspaces"] == ["docs", "release"]
    assert PERSONA not in json.dumps(_view())


def test_a_folder_without_a_head_or_local_status_still_lists(org):
    new = {f["id"]: f for f in _view()["folders"]}["new-folder"]
    assert new["head"] is None and new["workspaces"] == [] and "local" not in new


def test_no_folder_service_on_this_machine(org):
    view = _view(local=None)
    assert view["service_running"] is False
    assert all("local" not in f for f in view["folders"])


class _Req:
    def __init__(self, slug):
        self.path_params = {"slug": slug}
        self.query_params = {}
        self.state = SimpleNamespace()


def _get(slug):
    response = asyncio.run(shared_folder_view.api_org_shared_folders(_Req(slug)))
    return response.status_code, json.loads(response.body)


def test_the_route_answers_the_view_and_hides_an_unknown_org(org, monkeypatch):
    from tools.network.shared_folders import service
    monkeypatch.setattr(service, "machine_local_status", lambda slug: LOCAL)
    status, view = _get("acme")
    assert status == 200 and len(view["folders"]) == 3
    assert _get("nobody")[0] == 404


def test_an_organization_session_does_not_see_another_organization(org, monkeypatch):
    from tools.dashboard import api_auth
    monkeypatch.setattr(api_auth, "caller_org_scope_hides", lambda request, slug: True)
    assert _get("acme")[0] == 404


def test_a_git_mirror_mount_row_reads_and_names_its_workspace(org):
    """A stored mount#4 row carrying git_mirror (auto-7hn16) reads at
    revision 5, without the field (a mirror is the folder's fact), like any
    other shared-folder row."""
    settings_ops.add_setting("autonomy.workspace.mount", 4, "mirror:new",
                             {**_mount("new-folder", "/workspace/mirror"),
                              "git_mirror": {"repo": "enterprise"}},
                             org="acme", state="raw")
    new = {f["id"]: f for f in _view()["folders"]}["new-folder"]
    assert new["workspaces"] == ["mirror"]


def test_a_mount_saved_at_the_current_revision_declares_its_folder_for_a_lease(org):
    """The lease check reads mounts at revision 5 (890ab1fbf had left it at 4,
    so a mount saved at 5 declared nothing: SJC-4 2026-11-30, 'this session's
    workspace does not declare own2-workbench'). A stored rev-4 row still
    declares its folder."""
    from tools.dashboard import shared_folder_host
    from tools.graph.schemas.mount import MOUNT_SCHEMA_REVISION_5

    settings_ops.add_setting("autonomy.workspace.mount", MOUNT_SCHEMA_REVISION_5, "ws5:bench",
                             _mount("bench-5", "/opt/bench"), org="acme", state="raw")
    settings_ops.add_setting("autonomy.workspace.mount", 4, "ws4:bench",
                             {**_mount("bench-4", "/opt/bench"), "git_mirror": {"repo": "widgets"}},
                             org="acme", state="raw")
    assert shared_folder_host._declared_mount("acme", "bench-5", "ws5")["container_path"] == "/opt/bench"
    assert shared_folder_host._declared_mount("acme", "bench-4", "ws4")["shared_folder"] == "bench-4"
    assert shared_folder_host._declared_mount("acme", "bench-5", "ws4") is None
