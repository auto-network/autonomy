"""Organization Settings → Capabilities: the read and the switch, against a
real Settings store (approved design acebc86a)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from tools.dashboard import api_auth, server
from tools.graph import settings_ops
from tools.graph.db import GraphDB


@pytest.fixture
def org(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.setenv("AUTONOMY_CONTAINER", "0")
    GraphDB.create_org_db("acme").close()
    for key, name, description in (("dev", "Developer", "Core platform with Claude"),
                                   ("ops", "Operator", None)):
        payload = {"name": name, "image": "img", "harness": "claude"}
        if description:
            payload["description"] = description
        settings_ops.add_setting("autonomy.workspace", 1, key, payload, org="acme", state="raw")
    settings_ops.add_setting("autonomy.org.capability.install", 1, "browser", {
        "contract": "browser", "contract_version": 1, "implementation": "autonomy/browser",
        "implementation_version": 1}, org="acme", state="raw")
    yield
    GraphDB.close_all_pooled()


class _Req:
    def __init__(self, path_params, body=None):
        self.path_params = path_params
        self.query_params = {}
        self.state = SimpleNamespace()
        self._body = body

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


def _call(handler, path_params, body=None):
    response = asyncio.run(handler(_Req(path_params, body)))
    return response.status_code, json.loads(response.body)


def test_the_view_lists_workspaces_with_descriptions_and_their_states(org):
    status, view = _call(server.api_org_capabilities, {"slug": "acme"})
    assert status == 200
    assert [c["contract"] for c in view["capabilities"]] == ["browser"]
    dev, ops = view["workspaces"]
    assert dev == {"id": "dev", "name": "Developer", "description": "Core platform with Claude",
                   "capabilities": [{"contract": "browser", "state": "off"}]}
    assert "description" not in ops


def test_a_switch_writes_the_enable_setting_and_answers_the_resolved_cell(org):
    status, cell = _call(server.api_org_workspace_capability,
                         {"slug": "acme", "workspace": "dev", "contract": "browser"}, {"enabled": True})
    assert status == 200 and cell["contract"] == "browser"
    assert cell["state"] in ("enabled", "broken")      # this store has no contract/impl rows: broken
    row = settings_ops.read_set_key("autonomy.workspace.capability.enable", "dev:browser", org="acme")
    assert (row["payload"]["contract"], row["payload"]["enabled"]) == ("browser", True)
    status, cell = _call(server.api_org_workspace_capability,
                         {"slug": "acme", "workspace": "dev", "contract": "browser"}, {"enabled": False})
    assert (status, cell["state"]) == (200, "off")
    row = settings_ops.read_set_key("autonomy.workspace.capability.enable", "dev:browser", org="acme")
    assert row["payload"]["enabled"] is False


def test_a_switch_refuses_an_unknown_workspace_an_unoffered_capability_and_a_bad_body(org):
    assert _call(server.api_org_workspace_capability,
                 {"slug": "acme", "workspace": "nope", "contract": "browser"}, {"enabled": True})[0] == 404
    assert _call(server.api_org_workspace_capability,
                 {"slug": "acme", "workspace": "dev", "contract": "mailbox"}, {"enabled": True})[0] == 409
    assert _call(server.api_org_workspace_capability,
                 {"slug": "acme", "workspace": "dev", "contract": "browser"}, {"enabled": "yes"})[0] == 400
    assert _call(server.api_org_workspace_capability,
                 {"slug": "nowhere", "workspace": "dev", "contract": "browser"}, {"enabled": True})[0] == 404


def test_another_organizations_view_answers_like_a_missing_one(org, monkeypatch):
    missing = _call(server.api_org_capabilities, {"slug": "nowhere"})
    monkeypatch.setattr(api_auth, "caller_org_scope_hides", lambda request, slug: slug == "acme")
    assert _call(server.api_org_capabilities, {"slug": "acme"}) == missing == (404, {"error": "not found"})


def test_only_the_operator_switches(org, monkeypatch):
    from starlette.responses import JSONResponse

    monkeypatch.setattr(api_auth, "require_global_api_authority",
                        lambda request: JSONResponse({"error": "operator authority required"}, status_code=403))
    assert _call(server.api_org_workspace_capability,
                 {"slug": "acme", "workspace": "dev", "contract": "browser"}, {"enabled": True})[0] == 403
