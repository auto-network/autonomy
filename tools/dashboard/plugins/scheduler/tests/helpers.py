"""Shared fixtures for the scheduler tests and the simulator: a recording
launcher, two machines, principals, and the real routes on a tiny app."""
from __future__ import annotations

from dataclasses import dataclass, field

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind
from tools.dashboard.plugins.scheduler.engine import Started

HOME = "a" * 64
SJC = "b" * 64
FLEET = [{"pub": HOME, "label": "Home", "local": True},
         {"pub": SJC, "label": "SJC", "local": False}]

RELEASE_MANAGER = {
    "title": "Weekly release manager",
    "summary": "Prepares the next signed release; the operator approves the signing key.",
    "category": "release",
    "trigger": {"kind": "schedule", "days": ["mon"], "at": ["16:00"], "tz": "UTC"},
    "target": {"type": "job", "job": "autonomy-developer:release-run"},
}

EXPERIENCE_REVIEW = {
    "title": "Experience review of finished bead runs",
    "summary": "The experience reviewer librarian, as a pipeline.",
    "category": "librarian",
    "trigger": {"kind": "event", "event": "run_finished",
                "filter": {"action_prefix": "bead", "status": "DONE"}},
    "target": {"type": "agent_action", "action": "run.experience-review",
               "input": "Review the finished run named below."},
    "account": "pool",
}


@dataclass
class RecordingLauncher:
    """Starts nothing; records every start and answers outcomes from a
    dict the test fills in."""
    machine: str = HOME
    starts: list = field(default_factory=list)
    outcomes: dict = field(default_factory=dict)
    refuse: str = ""

    def start(self, org, task, pinned, run_id, context):
        self.starts.append({"org": org, "task": task, "run_id": run_id, "pinned": pinned,
                            "context": context, "machine": self.machine})
        if self.refuse:
            return Started(ok=False, reason=self.refuse)
        target = pinned["target"]
        if target["type"] == "job":
            return Started(ok=True, job_run=f"{target['job']}:{run_id}")
        account = pinned.get("account") or "pool"
        selection = ({"method": "headroom", "account_id": "acct-fresh",
                      "candidates": ["acct-spent", "acct-fresh"]} if account == "pool"
                     else {"method": "explicit", "account_id": account})
        return Started(ok=True, dispatch_run_id=f"agentic-{run_id}", account=selection)

    def outcome(self, org, run):
        ref = run.get("dispatch_run_id") or run.get("job_run")
        return self.outcomes.get(ref)


def principal_app(routes, principal: ApiPrincipal, org: str | None = None) -> TestClient:
    class _Auth(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            request.state.api_principal = principal
            request.state.api_organization = org
            return await call_next(request)

    app = Starlette(routes=routes)
    app.add_middleware(_Auth)
    return TestClient(app)


OPERATOR = ApiPrincipal(ApiPrincipalKind.OPERATOR_COOKIE)
HOST_AGENT = ApiPrincipal(ApiPrincipalKind.LOCAL_SESSION, subject="host-1016-223939")


def org_session(org: str, name: str = "auto-1128-000556") -> ApiPrincipal:
    return ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject=name, org=org)


def wire_api(monkeypatch, store, *, problems=None):
    """Point the real routes at *store*, the two-machine fleet, and a
    target check that finds every action and job."""
    from tools.dashboard.plugins.scheduler import machines
    from tools.dashboard.plugins.scheduler.entrypoints import api

    monkeypatch.setattr(api, "_store", store)
    monkeypatch.setattr(machines, "fleet", lambda: [dict(m) for m in FLEET])
    monkeypatch.setattr(machines, "local_pub", lambda: HOME)
    monkeypatch.setattr(api, "problems", problems or (lambda org, payload: []))
    monkeypatch.setattr(api, "identity", _identity)
    monkeypatch.setattr(api, "action_pin", lambda org, key: dict(ACTION_PIN, label=key))
    return api


#: What enabling pins for an agent action in the tests: the action's
#: prompt and model as they were at that moment.
ACTION_PIN = {"prompt_template": "Review this run: {custom_input}", "model": "claude-opus-5-5",
              "workspace": "autonomy-developer"}


def _identity(request, org):
    principal = request.state.api_principal
    if principal.kind is ApiPrincipalKind.OPERATOR_COOKIE:
        return "persona:operator"
    return principal.subject or "unknown"


def signed_post(client, url: str, body: dict | None = None):
    """An operator act in the browser: POST, and when the dashboard answers
    with a record to sign (202 ``{sign}``), sign it as the operator's
    persona would (MemoryStore's stand-in signature) and POST that."""
    from tools.dashboard.plugins.scheduler.store import memory_signature
    res = client.post(url, json=body or {})
    if res.status_code == 202 and "sign" in res.json():
        res = client.post(url, json={"signature": memory_signature(res.json()["sign"])})
    return res


def enable_body(client, task: str, host: str, org: str | None = None) -> dict:
    """What the page sends with Enable: the hashes of what it showed."""
    q = f"?org={org}" if org else ""
    view = client.get(f"/api/scheduler/tasks/{task}{q}").json()
    body = {"host": host, "task_sha256": view["task_sha256"]}
    if view.get("action_sha256"):
        body["action_sha256"] = view["action_sha256"]
    return body
