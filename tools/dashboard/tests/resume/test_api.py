"""
L2.A contract tests for POST /api/session/resume and enriched recent_sessions.

Tests:
- POST /api/session/resume with valid source_id → 200 + tmux_name
- POST /api/session/resume with missing JSONL → 404
- POST /api/session/resume with non-session source → 400
- POST /api/session/resume with already-active session → 409
- GET /api/dao/recent_sessions includes session_uuid and resumable fields
- Session identity preservation: dead session → reuse original tmux_name + label
- History backfill: resumed session passes JSONL path for full history
- Re-resume: a session that died after resume can be resumed again
- Workspace primer is rendered into the run_dir on resume
"""
import json
from pathlib import Path
import asyncio
import time
import pytest

from agents.workspace_settings import (
    CAPABILITIES_MOUNT_DIR,
    MaterializedCapability,
    RepoMount,
    WorkspaceV1,
)


def _host_row(test_client, resume_env, **kw):
    """This dashboard's own row of the ended host terminal."""
    test_client._dead_sessions["host-uuid-777"] = {
        "tmux_name": "host-0925-120000", "is_live": 0, "label": "", "type": "host", "project": "host",
        "state": "ENDED", "jsonl_path": resume_env["host_terminal_jsonl"], "session_uuid": "host-uuid-777", **kw}


class TestResumeWithSourceId:
    """POST /api/session/resume with source_id."""

    def test_valid_container_source_returns_200(self, test_client, resume_env):
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        data = resp.json()
        assert "tmux_name" in data
        assert data["type"] == "container"
        assert "label" in data

    def test_valid_host_terminal_source_returns_200(self, test_client, resume_env):
        _host_row(test_client, resume_env)
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["host_terminal_source_id"]},
        )
        assert resp.status_code == 202
        data = resp.json()
        assert data["type"] == "host"
        assert data["tmux_name"] == "host-0925-120000"

    def test_native_host_source_is_refused(self, test_client, resume_env):
        """A pre-cutover native host transcript lives in the operator's home,
        outside every node volume; the in-node host terminal cannot resume it."""
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["host_source_id"]},
        )
        assert resp.status_code == 409
        assert "outside the node" in resp.json()["error"]

    def test_replica_without_file_path_names_owning_machine(self, test_client, resume_env, monkeypatch):
        from tools.dashboard import session_address

        source_id = resume_env["container_source_id"]
        source = resume_env["sources_by_id"][source_id]
        monkeypatch.setitem(source, "file_path", None)
        monkeypatch.setitem(source["metadata"], "tmux_session", "auto-remote")

        async def locate(name):
            assert name == "auto-remote"
            return session_address.Found(name, [
                session_address.Place(name=name, project="fixture-org", live=False, machine="SJC"),
            ])

        monkeypatch.setattr(session_address, "locate", locate)
        response = test_client.post("/api/session/resume", json={"source_id": source_id})
        assert response.status_code == 409
        assert response.json()["error"] == "This session is on SJC. Open it there to resume."

    def test_missing_jsonl_returns_404(self, test_client, resume_env):
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["missing_source_id"]},
        )
        assert resp.status_code == 404
        assert "not found" in resp.json()["error"].lower()

    def test_non_session_source_returns_400(self, test_client, resume_env):
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["non_session_source_id"]},
        )
        assert resp.status_code == 400
        assert "not a session" in resp.json()["error"].lower()

    def test_unknown_source_returns_404(self, test_client):
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": "src-does-not-exist"},
        )
        assert resp.status_code == 404

    def test_resume_label_from_graph_title(self, test_client, resume_env):
        """Label should come from graph source title when no dead session exists."""
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        data = resp.json()
        assert data["label"] == "Container session alpha"


class TestResumeAuthorization:
    """Owner location and operator-vs-org-session authorization."""

    @pytest.fixture(autouse=True)
    def _its_organization_is_here(self, monkeypatch):
        """A session without a workspace goes by its organization's name."""
        from types import SimpleNamespace

        from tools.graph import org_ops
        real = org_ops.list_orgs
        monkeypatch.setattr(org_ops, "list_orgs", lambda *a, **k: [
            *real(*a, **k), *(SimpleNamespace(slug=s, type="shared") for s in ("fixture-org", "other-org"))])

    def test_dashboard_cookie_finds_session_in_another_org(
        self, cross_org_resume_client, resume_env,
    ):
        response = cross_org_resume_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
            headers={"Cookie": "autonomy_dashboard_session=valid-cookie"},
        )
        assert response.status_code == 409, response.text

    def test_dashboard_cookie_resumes_owner_org_despite_wrong_ambient_org(
        self, test_client, resume_env, monkeypatch,
    ):
        from tools.dashboard import server

        monkeypatch.setattr(
            server.unlock_routes,
            "_verified_session_payload",
            lambda token: ({
                "v": 1,
                "sid": "browser-operator",
                "method": "password",
                "iat": 1,
                "exp": 2,
            } if token == "valid-cookie" else None),
        )
        monkeypatch.setattr(
            server.unlock_routes.identity_sessions,
            "check_active",
            lambda **_kwargs: True,
        )

        response = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
            headers={
                "Cookie": (
                    f"{server.unlock_routes.SESSION_COOKIE}=valid-cookie"
                ),
                "X-Graph-Org": "wrong-ambient-org",
            },
        )

        assert response.status_code == 202, response.text

    def test_org_session_token_can_resume_a_source_in_its_org(
        self, test_client, resume_env, monkeypatch,
    ):
        from tools.dashboard import server

        monkeypatch.setattr(
            server.auth_db,
            "resolve_token",
            lambda _token_hash: ("agent-fixture", "fixture-org"),
        )
        # Authorization is by the bearer's org vs the source's server-side owner
        # org — the handler never reads X-Graph-Org, so none is sent. (A
        # conflicting one would now be refused by the middleware; that refusal
        # is proven in test_api_auth_middleware, not simulated here.)
        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0414-100000", "is_live": 0, "label": "", "type": "container", "project": "fixture-org",
            "state": "ENDED", "jsonl_path": resume_env["jsonl_file"], "session_uuid": "abc123-def456"}
        response = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
            headers={"Authorization": "Bearer valid-agent-token"},
        )
        assert response.status_code == 202, response.text

    @pytest.fixture
    def as_session(self, test_client, monkeypatch):
        """A call with the token of an organization's session."""
        from tools.dashboard import server

        def call(path, body=None, org="fixture-org"):
            monkeypatch.setattr(server.auth_db, "resolve_token", lambda _hash: ("agent-fixture", org))
            return test_client.post(path, json=body or {}, headers={"Authorization": "Bearer valid-agent-token"})
        return call

    def test_a_host_terminal_is_resumed_only_by_the_operator(self, test_client, resume_env, as_session):
        """Its source is in the caller's organization, its row is not."""
        _host_row(test_client, resume_env)
        response = as_session("/api/session/resume", {"source_id": resume_env["host_terminal_source_id"]})
        assert response.status_code == 404, response.text
        assert test_client._queued_jobs == [] and test_client._revived == []

    def test_without_a_record_of_it_a_source_is_resumed_by_the_operator_alone(self, test_client, resume_env, as_session, monkeypatch):
        """Nothing here says which organization's it was, so it would start in the operator's own space."""
        from tools.dashboard import server
        body = {"source_id": resume_env["container_source_id"]}
        response = as_session("/api/session/resume", body)
        assert [(j.config["org"], j.config["project_id"], j.config["output_dir"]) for j in test_client._queued_jobs] == []
        assert response.status_code == 404 and response.json() == {"error": f"Source '{body['source_id']}' not found"}
        # The operator, signed in to a dashboard that asks for it.
        monkeypatch.setattr(server.unlock_routes, "gate_enforced", lambda: True)
        assert test_client.post("/api/session/resume", json=body).status_code == 401 and test_client._queued_jobs == []
        monkeypatch.setattr(server.unlock_routes, "_verified_session_payload",
                            lambda token: {"v": 1, "sid": "operator", "method": "password", "iat": 1, "exp": 2} if token == "valid-cookie" else None)
        monkeypatch.setattr(server.unlock_routes.identity_sessions, "check_active", lambda **_kwargs: True)
        response = test_client.post("/api/session/resume", json=body, headers={
            "Cookie": f"{server.unlock_routes.SESSION_COOKIE}=valid-cookie", "Origin": "http://testserver"})
        assert response.status_code == 202, response.text
        assert len(test_client._queued_jobs) == 1

    @pytest.mark.parametrize("who", ["a session", "the operator"])
    def test_a_source_that_calls_itself_a_host_terminal_is_not_resumed(
        self, test_client, resume_env, as_session, who,
    ):
        """Its name comes from the source; no row of this dashboard says so."""
        body = {"source_id": resume_env["host_terminal_source_id"]}
        response = (as_session("/api/session/resume", body) if who == "a session"
                    else test_client.post("/api/session/resume", json=body))
        if who == "a session":
            assert response.status_code == 404
        else:
            assert response.status_code == 409 and "no record" in response.json()["error"]
        assert test_client._queued_jobs == [] and test_client._revived == []

    def test_a_row_that_is_no_host_terminal_stays_a_container_whatever_its_name(
        self, test_client, resume_env, as_session,
    ):
        _host_row(test_client, resume_env, type="container", project="fixture-org")
        response = as_session("/api/session/resume", {"source_id": resume_env["host_terminal_source_id"]})
        assert response.status_code == 202, response.text
        [job] = test_client._queued_jobs
        assert (job.config["kind"], job.config["session_type"]) == ("container", "container")

    @pytest.mark.parametrize("how, state", [
        ("restart", {"state": "ACTIVE", "is_live": 1}), ("resume", {}),
        ("retry", {"state": "FAILED", "activity_state": "failed"})])
    def test_by_name_too_it_is_started_again_only_by_the_operator(
        self, test_client, resume_env, as_session, monkeypatch, how, state,
    ):
        """Host terminals count as the personal organization's; its sessions
        are refused as every other's."""
        from tools.dashboard import server

        _host_row(test_client, resume_env, graph_source_id=resume_env["host_terminal_source_id"], **state)
        row = test_client._dead_sessions["host-uuid-777"]
        monkeypatch.setattr(server.dashboard_db, "get_session",
                            lambda name: row if name == "host-0925-120000" else None)
        # The source is in the personal organization, as a host terminal's is.
        monkeypatch.setattr(server.graph_ops, "locate_source_org",
                            lambda source, **_k: {"org": "personal", "id": source, "type": "session"})
        queued = []
        monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda job: queued.append(job) or True)
        path = f"/api/session/host-0925-120000/{how}"
        response = as_session(path, org="personal")
        assert response.status_code == 403, response.text
        assert queued == [] and test_client._revived == []
        assert as_session(path).status_code == 404                  # another organization's: not even that it exists
        response = test_client.post(path)                           # the operator
        assert response.status_code == 202, response.text
        assert [job.config["kind"] for job in queued] == ["host"]

    @pytest.mark.parametrize("ended", [True, False])
    @pytest.mark.parametrize("project, file, status", [
        ("other-org", None, 404),           # another organization's session of that id
        ("fixture-org", "another", 404),    # the organization's own, but another transcript
        ("fixture-org", None, 202)])
    def test_an_id_alone_leads_to_no_other_session(
        self, test_client, resume_env, as_session, ended, project, file, status,
    ):
        """The id is a file's name. The answer says nothing about the session
        it happens to name, running or ended."""
        row = {"tmux_name": "auto-secret", "is_live": 0 if ended else 1, "label": "", "type": "container",
               "project": project, "session_uuid": "abc123-def456",
               "jsonl_path": "/data/agent-runs/auto-secret/sessions/x/abc123-def456.jsonl" if file
               else resume_env["jsonl_file"]}
        (test_client._dead_sessions if ended else test_client._live_sessions)["abc123-def456"] = row
        source = resume_env["container_source_id"]
        response = as_session("/api/session/resume", {"source_id": source})
        if status == 404:
            assert response.status_code == 404 and response.json() == {"error": f"Source '{source}' not found"}
            assert test_client._queued_jobs == []
            # The operator is told and served as before.
            assert test_client.post("/api/session/resume", json={"source_id": source}).status_code == (
                202 if ended else 409)
        else:
            assert response.status_code == (202 if ended else 409), response.text

    @pytest.fixture
    def private_group(self, test_client, resume_env, monkeypatch):
        """Workspace grp is a private group's; the caller is a session of the
        organization, launched from the workspace it is given."""
        from tools.dashboard import api_auth, org_identity, server

        monkeypatch.setattr(org_identity, "session_org_slug", lambda _row: "fixture-org")
        monkeypatch.setattr(server.auth_db, "resolve_token",
                            lambda _token_hash: ("agent-fixture", "fixture-org"))
        monkeypatch.setattr(api_auth, "workspace_group",
                            lambda workspace: "group-7" if workspace == "grp" else None)
        monkeypatch.setattr(api_auth, "workspace_of", lambda row: WorkspaceV1(
            id="grp", name="Of the group", description="", image="x", graph_project="fixture-org",
            audience="group-7"))

        def resume(comes_from):
            monkeypatch.setattr(api_auth, "launching_workspace", lambda _request: comes_from)
            return test_client.post("/api/session/resume",
                                    json={"source_id": resume_env["container_source_id"]},
                                    headers={"Authorization": "Bearer valid-agent-token"})
        return resume

    @pytest.mark.parametrize("comes_from, status", [("other", 404), (None, 404), ("grp", 202)])
    def test_a_private_groups_session_is_resumed_only_from_its_group(
        self, test_client, resume_env, private_group, comes_from, status,
    ):
        """To every other session it is as unknown as a source that isn't there."""
        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0328-100000", "is_live": 0, "label": "Of the group",
            "jsonl_path": resume_env["jsonl_file"], "session_uuid": "abc123-def456",
            "type": "container", "project": "grp"}
        response = private_group(comes_from)
        assert response.status_code == status, response.text
        assert len(test_client._queued_jobs) == (status == 202)
        if status == 404:
            source = resume_env["container_source_id"]
            assert response.json() == {"error": f"Source '{source}' not found"}

    @pytest.mark.parametrize("comes_from, status", [("other", 404), ("grp", 409)])
    def test_a_running_session_of_the_group_is_named_only_to_the_group(
        self, test_client, resume_env, private_group, comes_from, status,
    ):
        test_client._live_sessions["abc123-def456"] = {
            "tmux_name": "auto-0328-100000", "is_live": 1, "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456", "type": "container", "project": "grp"}
        response = private_group(comes_from)
        assert response.status_code == status, response.text
        assert ("auto-0328-100000" in response.text) == (status == 409)

    def test_a_source_whose_session_has_no_row_resumes_in_no_workspace(
        self, test_client, resume_env, monkeypatch,
    ):
        """Nothing here says where it ran, so it gets the generic container:
        no workspace is looked up for it, so none has to be asked for."""
        from tools.dashboard import server

        asked = []

        def looked_up(wid, *_a, **_k):
            asked.append(wid)
            raise KeyError(wid)
        monkeypatch.setattr(server.workspace_settings, "get_workspace", looked_up)
        # The default model comes from the platform's own workspace; nothing starts there.
        monkeypatch.setattr(server, "_resolve_host_session_model", lambda: "mock-model")
        assert test_client.post("/api/session/resume", json={"source_id": resume_env["container_source_id"]}).status_code == 202
        [job] = test_client._queued_jobs
        assert (job.config["kind"], job.config["project_id"]) == ("container", None)
        launched = {}
        monkeypatch.setattr(server, "launch_session", lambda **kw: launched.update(kw) or "true")
        test_client.run_lifecycle_jobs()
        assert launched["image"] == "autonomy-session-platform"
        assert not {"mounts", "vault_links", "credential_group", "extra_env"} & set(launched)
        assert set(asked) <= {"personal"}                       # its card in the list asks whose it is, by the name it is filed under

    def test_cross_org_session_token_is_opaque_and_does_not_resolve_content(
        self, test_client, resume_env, monkeypatch, caplog,
    ):
        from tools.dashboard import server

        monkeypatch.setattr(
            server.auth_db,
            "resolve_token",
            lambda _token_hash: ("agent-foreign", "foreign-org"),
        )
        content_reads = []
        original_resolve = server.graph_ops.get_source

        def capture_resolve(*args, **kwargs):
            content_reads.append((args, kwargs))
            return original_resolve(*args, **kwargs)

        monkeypatch.setattr(
            server.graph_ops, "get_source", capture_resolve,
        )

        with caplog.at_level("WARNING"):
            # A foreign-org bearer requesting a fixture-org source: cross-org,
            # opaque 404. Authorization is by the bearer vs the source's owner
            # org; no X-Graph-Org is sent (the handler ignores it, and a
            # conflicting one is now refused upstream — see
            # test_api_auth_middleware).
            response = test_client.post(
                "/api/session/resume",
                json={"source_id": resume_env["container_source_id"]},
                headers={"Authorization": "Bearer foreign-agent-token"},
            )

        assert response.status_code == 404
        assert "not found" in response.json()["error"].lower()
        assert content_reads == []
        assert "api_authz_refused action=session.resume" in caplog.text

    def test_resume_resolves_content_only_in_server_located_owner_org(
        self, test_client, resume_env, monkeypatch,
    ):
        from tools.dashboard import server

        calls = []
        original_resolve = server.graph_ops.get_source

        def capture_resolve(*args, **kwargs):
            calls.append((args, kwargs))
            return original_resolve(*args, **kwargs)

        monkeypatch.setattr(
            server.graph_ops, "get_source", capture_resolve,
        )
        response = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
            headers={"X-Graph-Org": "wrong-ambient-org"},
        )

        assert response.status_code == 202, response.text
        assert len(calls) == 1
        assert calls[0][0] == (resume_env["container_source_id"],)
        assert calls[0][1] == {"org": "fixture-org", "peers": []}


class TestResumeWithDirectParams:
    """POST /api/session/resume with session_uuid + file_path."""

    def test_direct_params_returns_200(self, test_client, resume_env):
        resp = test_client.post(
            "/api/session/resume",
            json={
                "session_uuid": "abc123-def456",
                "file_path": resume_env["jsonl_file"],
            },
        )
        assert resp.status_code == 202
        data = resp.json()
        assert "tmux_name" in data

    def test_missing_session_uuid_returns_400(self, test_client, resume_env):
        resp = test_client.post(
            "/api/session/resume",
            json={"file_path": resume_env["jsonl_file"]},
        )
        assert resp.status_code == 400
        assert "session_uuid" in resp.json()["error"]

    def test_missing_file_path_returns_400(self, test_client):
        resp = test_client.post(
            "/api/session/resume",
            json={"session_uuid": "some-uuid"},
        )
        assert resp.status_code == 400
        assert "file_path" in resp.json()["error"]

    def test_invalid_json_returns_400(self, test_client):
        resp = test_client.post(
            "/api/session/resume",
            content=b"not json",
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 400


class TestSessionIdentityPreservation:
    """Resumed session reuses the ORIGINAL tmux_name + label from dashboard.db."""

    def test_reuses_original_tmux_name(self, test_client, resume_env):
        """When a dead session exists in dashboard.db, resume reuses its tmux_name."""
        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0326-142603",
            "is_live": 0,
            "label": "Passkey auth design",
            "role": "researcher",
            "topics": '["auth", "passkeys"]',
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        data = resp.json()
        assert data["tmux_name"] == "auto-0326-142603"

    def test_preserves_original_label(self, test_client, resume_env):
        """Resumed session returns the original label, not 'Resumed: ...'."""
        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0326-142603",
            "is_live": 0,
            "label": "Passkey auth design",
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        data = resp.json()
        assert data["label"] == "Passkey auth design"

    def test_calls_revive_session(self, test_client, resume_env):
        """When reusing a dead session, revive_session is called with file_offset=0."""
        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0326-142603",
            "is_live": 0,
            "label": "Test session",
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        assert len(test_client._revived) == 1
        assert test_client._revived[0]["tmux_name"] == "auto-0326-142603"
        assert test_client._revived[0]["file_offset"] == 0

    def test_no_dead_session_generates_new_name(self, test_client, resume_env):
        """Without a dead session, a new name is generated (not reused)."""
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        data = resp.json()
        # No dead session → should NOT be "auto-0326-..." but should be some generated name
        assert data["tmux_name"]  # just ensure it's non-empty
        assert len(test_client._revived) == 0  # revive_session NOT called

    def test_lookup_by_file_path(self, test_client, resume_env):
        """Dead session can be found by file_path when session_uuid doesn't match."""
        test_client._dead_sessions["other-uuid"] = {
            "tmux_name": "auto-0328-100000",
            "is_live": 0,
            "label": "Found by path",
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "other-uuid",
            "type": "container",
            "project": "autonomy",
        }
        # Use direct params with the matching file_path but different uuid
        resp = test_client.post(
            "/api/session/resume",
            json={
                "session_uuid": "abc123-def456",
                "file_path": resume_env["jsonl_file"],
            },
        )
        assert resp.status_code == 202
        # Should find by file_path fallback
        data = resp.json()
        assert data["tmux_name"] == "auto-0328-100000"


class TestHistoryBackfill:
    """Resumed session provides JSONL path for full conversation history."""

    def test_revived_session_uses_register_revived(self, test_client, resume_env):
        """When a dead session is revived, register_revived is called (not register)."""
        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0326-142603",
            "is_live": 0,
            "label": "Test",
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }
        test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        test_client.run_lifecycle_jobs()
        assert len(test_client._monitor_calls["register_revived"]) == 1
        assert len(test_client._monitor_calls["register"]) == 0
        call = test_client._monitor_calls["register_revived"][0]
        assert call["tmux_name"] == "auto-0326-142603"
        assert str(call["jsonl_path"]) == resume_env["jsonl_file"]

    def test_new_session_passes_jsonl_to_register(self, test_client, resume_env):
        """When no dead session exists, register is called WITH the JSONL path."""
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        test_client.run_lifecycle_jobs()
        assert len(test_client._monitor_calls["register"]) == 1
        call = test_client._monitor_calls["register"][0]
        assert str(call["jsonl_path"]) == resume_env["jsonl_file"]
        assert call["session_uuid"] == "abc123-def456"

    def test_host_terminal_passes_jsonl_to_register(self, test_client, resume_env, monkeypatch):
        """A host terminal resumes as a node container from its own run dir
        and passes its JSONL path for backfill."""
        from agents import primer_renderer
        from tools.dashboard import server

        launches = []

        def fake_launch_session(**kwargs):
            launches.append(kwargs)
            return "docker run host-terminal"

        monkeypatch.setattr(primer_renderer, "render_host_terminal_primer", lambda: "primer")
        monkeypatch.setattr(server, "launch_session", fake_launch_session)
        _host_row(test_client, resume_env)
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["host_terminal_source_id"]},
        )
        assert resp.status_code == 202
        test_client.run_lifecycle_jobs()
        assert len(test_client._monitor_calls["register_revived"]) == 1
        call = test_client._monitor_calls["register_revived"][0]
        assert str(call["jsonl_path"]) == resume_env["host_terminal_jsonl"]
        assert launches[0]["host_terminal"] is True
        assert launches[0]["resume_uuid"] == "host-uuid-777"
        assert launches[0]["output_dir"].endswith("host-0925-120000-20260925-120000")


class TestReResumeAfterDeath:
    """A session that was resumed and then died can be resumed again."""

    def test_can_resume_previously_resumed_session(self, test_client, resume_env):
        """Session with original name can be re-resumed after dying again."""
        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0326-142603",
            "is_live": 0,
            "label": "Already resumed once",
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        data = resp.json()
        assert data["tmux_name"] == "auto-0326-142603"
        assert data["label"] == "Already resumed once"
        # revive_session resets file_offset for full re-backfill
        assert test_client._revived[0]["file_offset"] == 0


class TestActiveSessionGuard:
    """POST /api/session/resume rejects already-active sessions with 409."""

    def test_active_session_by_uuid_returns_409(self, test_client, resume_env, monkeypatch):
        """Resuming a session whose session_uuid is live returns 409."""
        test_client._live_sessions["abc123-def456"] = {
            "tmux_name": "auto-t1",
            "is_live": 1,
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }
        from tools.dashboard import server

        ask = {"source_id": resume_env["container_source_id"]}
        for there, said in ((True, "Session is already active as 'auto-t1'"),
                            (None, "Session is already active as 'auto-t1'"),
                            (False, "It has just been cut off. Try again in a moment.")):
            monkeypatch.setattr(server.session_monitor, "_check_tmux", lambda name: there)
            resp = test_client.post("/api/session/resume", json=ask)
            assert (resp.status_code, resp.json()["error"]) == (409, said)

    def test_active_session_by_direct_params_returns_409(self, test_client, resume_env):
        """Resuming via session_uuid + file_path also triggers the guard."""
        test_client._live_sessions["abc123-def456"] = {
            "tmux_name": "auto-t1",
            "is_live": 1,
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }
        resp = test_client.post(
            "/api/session/resume",
            json={
                "session_uuid": "abc123-def456",
                "file_path": resume_env["jsonl_file"],
            },
        )
        assert resp.status_code == 409
        assert "auto-t1" in resp.json()["error"]

    def test_active_session_by_file_path_returns_409(self, test_client, resume_env):
        """Guard also matches by file_path when session_uuid differs."""
        test_client._live_sessions["other-live-uuid"] = {
            "tmux_name": "auto-running",
            "is_live": 1,
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "other-live-uuid",
            "type": "container",
            "project": "autonomy",
        }
        resp = test_client.post(
            "/api/session/resume",
            json={
                "session_uuid": "abc123-def456",
                "file_path": resume_env["jsonl_file"],
            },
        )
        assert resp.status_code == 409
        assert "auto-running" in resp.json()["error"]

    def test_dead_session_still_resumes_ok(self, test_client, resume_env):
        """A dead session (not in _live_sessions) still resumes normally."""
        # No live session set — should succeed
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202


class TestWorkspacePrimerRendering:
    """Resumed workspace sessions render the primer into the run_dir."""

    def test_workspace_resume_writes_primer_to_run_dir(self, test_client, resume_env):
        """Resume of a workspace session should regenerate .claude_md from the
        current workspace config, identical to the create path."""
        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0326-142603",
            "is_live": 0,
            "label": "Workspace session",
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }
        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        test_client.run_lifecycle_jobs()
        run_dir = Path(resume_env["jsonl_file"]).parent.parent.parent
        primer_path = run_dir / ".claude_md"
        assert primer_path.exists(), f"primer not rendered at {primer_path}"
        content = primer_path.read_text()
        assert "Workspace Environment" in content
        assert "autonomy-session-platform" in content


class TestWorkspaceHarnessPassthrough:
    """Workspace create/resume must honor the workspace harness setting."""

    def test_workspace_create_enqueues_codex_lifecycle_job(
        self, test_client, monkeypatch,
    ):
        from tools.dashboard import server

        enqueued = []
        workspace = WorkspaceV1(
            id="autonomy",
            name="Autonomy Codex",
            description="",
            image="autonomy-session-platform",
            graph_project="autonomy",
            harness="codex",
            repos=(RepoMount.from_url(url="git@example.com:autonomy.git", mount="/workspace/repo", writable=True),),
            working_dir="/workspace/repo",
        )

        monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _name: workspace)
        monkeypatch.setattr(
            server._SESSION_LIFECYCLE_WORKER,
            "try_enqueue",
            lambda job: not enqueued.append(job),
        )

        resp = test_client.post("/api/session/create", json={"project": "autonomy"})
        assert resp.status_code == 202
        assert resp.json()["pending"] is True
        assert len(enqueued) == 1
        job = enqueued[0]
        assert job.action == "start"
        assert job.config["project_id"] == "autonomy"
        assert job.config["primer_url"] is None
        assert job.config["attempt"] == 1
        assert isinstance(job.config["event_loop"], asyncio.AbstractEventLoop)

        row = server.dashboard_db.get_session(job.tmux_name)
        assert row["startup_state"] == "requesting"
        assert row["harness"] == "codex"

    def test_host_create_seeds_row_before_harness_phase_advance(
        self, test_client, monkeypatch,
    ):
        from tools.dashboard import server

        monkeypatch.setattr(server, "_resolve_host_session_model", lambda: "mock-model")

        resp = test_client.post("/api/session/create", json={"type": "host"})

        assert resp.status_code == 202
        tmux_name = resp.json()["tmux_name"]
        # Row is seeded + armed on the request path, before any worker step
        # runs — this is what keeps the card renderable from the first
        # registry broadcast.
        row = server.dashboard_db.get_session(tmux_name)
        assert row["type"] == "host"
        assert row["startup_state"] == "requesting"
        # Draining the worker runs launch -> register -> waiting -> running.
        test_client.run_lifecycle_jobs()
        row = server.dashboard_db.get_session(tmux_name)
        assert row["startup_state"] is None
        assert row["state"] == "ACTIVE"

    def test_workspace_create_returns_without_running_prepare_on_request_path(
        self, test_client, monkeypatch,
    ):
        """Workspace create must only enqueue lifecycle work on the request path."""
        from tools.dashboard import server

        workspace = WorkspaceV1(
            id="autonomy",
            name="Autonomy Codex",
            description="",
            image="autonomy-session-platform",
            graph_project="autonomy",
            harness="codex",
            repos=(RepoMount.from_url(url="git@example.com:autonomy.git", mount="/workspace/repo", writable=True),),
            working_dir="/workspace/repo",
        )

        monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _name: workspace)
        monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda _job: True)

        def slow_prepare(_proj, _tmux_name, **_kwargs):
            raise AssertionError("prepare_session_mounts must not run on the request path")

        monkeypatch.setattr(server, "prepare_session_mounts", slow_prepare)

        t0 = time.monotonic()
        resp = test_client.post("/api/session/create", json={"project": "autonomy"})
        elapsed = time.monotonic() - t0

        assert resp.status_code == 202
        assert resp.json()["pending"] is True
        assert elapsed < 0.5

    def test_workspace_create_returns_503_when_lifecycle_queue_full(
        self, test_client, monkeypatch,
    ):
        from tools.dashboard import server

        workspace = WorkspaceV1(
            id="autonomy",
            name="Autonomy Codex",
            description="",
            image="autonomy-session-platform",
            graph_project="autonomy",
            harness="codex",
            repos=(RepoMount.from_url(url="git@example.com:autonomy.git", mount="/workspace/repo", writable=True),),
            working_dir="/workspace/repo",
        )

        monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _name: workspace)

        monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda _job: False)

        resp = test_client.post("/api/session/create", json={"project": "autonomy"})

        assert resp.status_code == 503
        payload = resp.json()
        assert payload["retryable"] is True
        row = server.dashboard_db.get_session(payload["tmux_name"])
        assert row["startup_state"] == "setup_failed"
        assert row["state"] == "FAILED"
        assert "session lifecycle queue is full" in row["lifecycle_detail"]

    def test_workspace_resume_passes_codex_harness_without_refreshing_existing_worktree(
        self, test_client, resume_env, monkeypatch,
    ):
        from tools.dashboard import server

        launch_kwargs = {}
        prep_kwargs = {}
        workspace = WorkspaceV1(
            id="autonomy",
            name="Autonomy Codex",
            description="",
            image="autonomy-session-platform",
            graph_project="autonomy",
            harness="codex",
            repos=(RepoMount.from_url(url="git@example.com:autonomy.git", mount="/workspace/repo", writable=True),),
            working_dir="/workspace/repo",
        )

        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0326-142603",
            "is_live": 0,
            "label": "Workspace session",
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }

        monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _name: workspace)
        monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")

        def fake_prepare(_proj, _tmux_name, **kwargs):
            prep_kwargs.update(kwargs)
            return {}

        def fake_launch_session(**kwargs):
            launch_kwargs.update(kwargs)
            return "docker run codex"

        monkeypatch.setattr(server, "prepare_session_mounts", fake_prepare)
        monkeypatch.setattr(server, "launch_session", fake_launch_session)

        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        test_client.run_lifecycle_jobs()
        assert launch_kwargs["harness"] == "codex"
        assert prep_kwargs["resumed"] is True


class TestWorkspaceCapabilityPassthrough:
    """Workspace create/resume must preserve resolved capabilities.

    `auto-uqq0i` proved the substrate in isolation but never wired the
    real Dashboard route to forward `proj.capabilities`. Create now
    hands off by project id to the lifecycle worker, which re-reads the
    workspace and forwards capabilities to the launcher.
    """

    @staticmethod
    def _jira_capability() -> MaterializedCapability:
        return MaterializedCapability(
            contract="issue_tracker",
            contract_version=1,
            implementation="autonomy/jira",
            implementation_version=1,
            delivery_mode="mounted_tools",
            package_root="agents/capabilities/jira",
            mount_target=f"{CAPABILITIES_MOUNT_DIR}/autonomy-jira",
            required_env=("JIRA_EMAIL", "JIRA_BASE_URL"),
            required_secret_files=("/run/secrets/jira_token",),
            tool_paths=("agents/capabilities/jira/tools",),
            primer_path="agents/capabilities/jira/primer.md",
        )

    def _workspace_with_capabilities(self) -> WorkspaceV1:
        return WorkspaceV1(
            id="autonomy",
            name="Autonomy Jira",
            description="",
            image="autonomy-session-platform",
            graph_project="autonomy",
            harness="claude",
            repos=(RepoMount.from_url(url="git@example.com:autonomy.git", mount="/workspace/repo", writable=True),),
            working_dir="/workspace/repo",
            capabilities=(self._jira_capability(),),
        )

    def test_workspace_create_enqueues_capability_workspace_job(
        self, test_client, monkeypatch,
    ):
        from tools.dashboard import server

        enqueued = []
        workspace = self._workspace_with_capabilities()

        monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _name: workspace)
        monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "enqueue", enqueued.append)

        resp = test_client.post("/api/session/create", json={"project": "autonomy"})
        assert resp.status_code == 202
        assert enqueued[0].config["project_id"] == workspace.id

    def test_workspace_resume_passes_capabilities_to_launch_session(
        self, test_client, resume_env, monkeypatch,
    ):
        from tools.dashboard import server

        launch_kwargs: dict = {}
        workspace = self._workspace_with_capabilities()

        test_client._dead_sessions["abc123-def456"] = {
            "tmux_name": "auto-0326-142603",
            "is_live": 0,
            "label": "Workspace session",
            "jsonl_path": resume_env["jsonl_file"],
            "session_uuid": "abc123-def456",
            "type": "container",
            "project": "autonomy",
        }

        monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _name: workspace)
        monkeypatch.setattr(server, "_workspace_of_start", lambda _config: workspace)
        monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
        monkeypatch.setattr(server, "prepare_session_mounts", lambda *a, **kw: {})

        def fake_launch_session(**kwargs):
            launch_kwargs.update(kwargs)
            return "docker run cap"

        monkeypatch.setattr(server, "launch_session", fake_launch_session)

        resp = test_client.post(
            "/api/session/resume",
            json={"source_id": resume_env["container_source_id"]},
        )
        assert resp.status_code == 202
        test_client.run_lifecycle_jobs()
        assert "capabilities" in launch_kwargs, (
            "workspace resume must forward capabilities=... to launch_session"
        )
        assert launch_kwargs["capabilities"] == workspace.capabilities

    def test_default_terminal_create_path_does_not_forward_capabilities(
        self, test_client, monkeypatch,
    ):
        """Non-workspace create path must remain unchanged — no capabilities arg."""
        from tools.dashboard import server

        launch_kwargs: dict = {}

        def fake_launch_session(**kwargs):
            launch_kwargs.update(kwargs)
            return "docker run terminal"

        monkeypatch.setattr(server, "launch_session", fake_launch_session)
        monkeypatch.setattr(
            server.dashboard_db,
            "get_session",
            lambda tmux_name: {
                "tmux_name": tmux_name,
                "is_live": 1,
                "jsonl_path": "/tmp/fake/sessions",
                "type": "container",
                "label": "",
            },
        )

        resp = test_client.post("/api/session/create", json={})
        assert resp.status_code == 202
        test_client.run_lifecycle_jobs()
        # The default container-terminal path must not synthesize capabilities.
        assert launch_kwargs.get("capabilities", ()) == ()


class TestRecentSessionsEnriched:
    """GET /api/dao/recent_sessions includes session_uuid and resumable."""

    def test_has_session_uuid_field(self, test_client):
        resp = test_client.get("/api/dao/recent_sessions")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) >= 1
        for session in data:
            assert "session_uuid" in session

    def test_has_resumable_field(self, test_client):
        data = test_client.get("/api/dao/recent_sessions").json()
        for session in data:
            assert "resumable" in session
            assert isinstance(session["resumable"], bool)

    def test_has_file_path_field(self, test_client):
        data = test_client.get("/api/dao/recent_sessions").json()
        for session in data:
            assert "file_path" in session

    def test_resumable_reflects_file_existence(self, test_client):
        data = test_client.get("/api/dao/recent_sessions").json()
        by_id = {s["id"]: s for s in data}
        # The container session has a real JSONL file
        if "src-container-session" in by_id:
            assert by_id["src-container-session"]["resumable"] is True
        # The missing-jsonl session has no file
        if "src-missing-jsonl" in by_id:
            assert by_id["src-missing-jsonl"]["resumable"] is False


class TestWhichConversation:
    """Claude and Codex are asked for the id the source names, their file's
    name. Every Grok transcript is called ``updates.jsonl``: its folder is the id."""

    def _asked_for(self, test_client, resume_env, harness, uuid):
        test_client._dead_sessions[uuid] = {
            "tmux_name": "auto-0326-142603", "is_live": 0, "label": "x", "session_uuid": uuid,
            "jsonl_path": resume_env["jsonl_file"], "type": "container", "project": "", "harness": harness}
        resp = test_client.post("/api/session/resume", json={"source_id": resume_env["container_source_id"]})
        assert resp.status_code == 202, resp.text
        return test_client._queued_jobs[-1].config["resume_uuid"]

    @pytest.mark.parametrize("harness", ["claude", "codex"])
    def test_claude_and_codex_as_before(self, test_client, resume_env, harness):
        assert self._asked_for(test_client, resume_env, harness, "abc123-def456") == "abc123-def456"

    def test_one_that_ended_on_an_inner_run_goes_on_with_its_own(self, test_client, resume_env, monkeypatch):
        from tools.dashboard import server
        own = str(Path(resume_env["jsonl_file"]).with_name("own.jsonl"))
        monkeypatch.setattr(server.session_monitor_mod, "back_to_its_own",
                            lambda row: {**row, "session_uuid": "own", "jsonl_path": own})
        assert self._asked_for(test_client, resume_env, "claude", "abc123-def456") == "own"
        assert test_client._queued_jobs[-1].config["jsonl_path"] == own

    def test_grok_by_its_folder_also_when_the_source_says_updates(self, test_client, resume_env, monkeypatch):
        from tools.dashboard import server
        real = server.graph_ops.get_source
        there = Path(resume_env["jsonl_file"]).parent / "01a0c7a2-98ab-70d1-9905-1dcb9489fc45" / "updates.jsonl"
        there.parent.mkdir()
        there.write_text("{}\n")

        def says_updates(*args, **kw):
            source = dict(real(*args, **kw))
            return {**source, "file_path": str(there), "metadata": json.dumps({"session_uuid": "updates"})}
        monkeypatch.setattr(server.graph_ops, "get_source", says_updates)
        assert self._asked_for(test_client, resume_env, "grok", there.parent.name) == there.parent.name


@pytest.mark.parametrize("how", ["resume", "restart"])
def test_a_workspace_that_cant_be_read_just_now_is_not_called_gone(test_client, resume_env, monkeypatch, how):
    from tools.dashboard import api_auth, server

    def locked(row):
        raise api_auth.WorkspaceUnread
    monkeypatch.setattr(api_auth, "workspace_of", locked)
    monkeypatch.setattr(api_auth, "may_start_again", lambda request, row: True)
    row = {"tmux_name": "auto-1", "label": "", "session_uuid": "abc123-def456", "jsonl_path": resume_env["jsonl_file"],
           "type": "container", "project": "desk", "is_live": 0 if how == "resume" else 1,
           "state": "ENDED" if how == "resume" else "ACTIVE"}
    if how == "resume":
        test_client._dead_sessions["abc123-def456"] = row
        said = test_client.post("/api/session/resume", json={"source_id": resume_env["container_source_id"]})
    else:
        monkeypatch.setattr(server.dashboard_db, "get_session", lambda name: row)
        said = test_client.post("/api/session/auto-1/restart")
    assert (said.status_code, said.json()["error"]) == (
        503, "Its workspace can't be read just now. Try again in a moment.")
    assert test_client._queued_jobs == []
