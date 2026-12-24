"""Settings-native ``workspace_reach``: the operator's yes to workspaces that
get something of the machine beyond their own container (agents/machine_reach.py).

One request names one workspace that somebody wants to start, or, once, all
that have such rights on this machine when it learns to ask. What it says is
made here, from what would be handed to Docker, never by whoever asks. There
is one open request for a workspace as it is; after a no only a person's own
start asks again.

The answer is written into the machine's own store (``autonomy.machine.workspace-reach``)
by each of the operator's machines for itself, when the tap reaches it, and
only for a workspace that is the same there, and for the rights it has there. An organization's mail servers,
which its password goes to, are one more such entry (:func:`ask_for_mailbox`). A machine that is away does so
when it is back; until then a start there waits.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any

from agents import machine_reach
from tools.dashboard.approval_kind_registry import (
    ApprovalKindRuntime,
    ApprovalPlanningContext,
    ApprovalRequestPlan,
    RegisteredApprovalProducer,
)
from tools.dashboard.approval_service import ApprovalServiceError, ApprovalStatus
from tools.dashboard.dashboard_access_central import DashboardAccessCoordinator, _bounded_approval_id

logger = logging.getLogger(__name__)

KIND = "workspace_reach"
APPLICATION_SCOPE = "sessions"
RENDERER_ID = "approval.workspace_reach.review"
CONSUMER_ID = "workspace_reach.machine_store.v1"
PRODUCER = RegisteredApprovalProducer("session_launcher.workspace_reach", "Session launcher", frozenset({KIND}))

MAX_WORKSPACES = 60
_ITEM = {"org", "org_name", "workspace", "name", "has", "runs"}
_asking = threading.Lock()
#: Whether this process has looked once through the answers there are.
_taken_in = False


def key_of(item: dict) -> str:
    return f"{item['org']}:{item['workspace']}"


def item_for(workspace, asked, runs: str) -> dict:
    from tools.dashboard import org_identity

    try:
        org_name = org_identity.resolve_org_identity(workspace.graph_project).get("name")
    except Exception:  # noqa: BLE001 - its short name says it too
        org_name = None
    return {"org": workspace.graph_project, "org_name": str(org_name or workspace.graph_project)[:80], "workspace": workspace.id,
            "name": str(getattr(workspace, "name", None) or workspace.id)[:80], "has": sorted(asked), "runs": runs}


def _servers_here(org: str) -> frozenset[str]:
    """What *org*'s mail password would be sent to on this machine now."""
    from agents.capabilities.mailbox.backend import api

    return frozenset(getattr(api, "servers_here", lambda _org: ())(org))


def _mailbox_item(org: str) -> dict | None:
    """The entry for *org*'s mail servers, None when it has none here."""
    from types import SimpleNamespace

    servers = _servers_here(org)
    if not servers or not all(map(machine_reach.is_reach, servers)):
        return None                                     # what can't be named can't be asked for, and isn't sent to
    return item_for(SimpleNamespace(graph_project=org, id=machine_reach.MAILBOX, name="Mail"), servers, machine_reach.mark("", "", ""))


def _machines() -> tuple[str, list[str]]:
    """What tells this machine from another, and the names of the operator's
    others."""
    from tools.dashboard import session_presence
    from tools.dashboard.vault_open_central import this_machine_itself

    here = this_machine_itself()
    try:
        local = session_presence.local_machine()
        roster, names = session_presence._active_roster() or {}, session_presence._machine_names()
        others = [names.get(machine) for pub, machine in roster.items() if local is None or pub != local.machine_pub]
    except Exception:  # noqa: BLE001 - it still counts there; only its name isn't said
        others = []
    return here, sorted({name for name in others if name and name != here})


def _can_be_asked(item: Any) -> bool:
    return (isinstance(item, dict) and set(item) == _ITEM and all(isinstance(item[k], str) and item[k] for k in _ITEM - {"has"})
            and isinstance(item["has"], list) and bool(item["has"]) and all(map(machine_reach.is_reach, item["has"])))


def _plan(context: ApprovalPlanningContext, body: Any) -> ApprovalRequestPlan:
    from tools.dashboard.vault_open_central import as_shown

    if context.producer_id != PRODUCER.producer_id:
        raise ValueError("what a workspace gets of the machine is asked by the launcher alone")
    if not isinstance(body, dict) or set(body) != {"workspaces", "first", "machine", "machines"}:
        raise ValueError("workspace_reach carries workspaces, first, machine, machines")
    items = body["workspaces"]
    if not isinstance(items, list) or not 0 < len(items) <= MAX_WORKSPACES or not isinstance(body["first"], bool):
        raise ValueError("workspace_reach names the workspaces it is about")
    if not all(map(_can_be_asked, items)):
        raise ValueError("a workspace is named by its organization, its name and what it gets")
    if len({key_of(item) for item in items}) != len(items):
        raise ValueError("a workspace is named once")
    review = {
        "title": "Rights on this computer",
        "workspaces": [{k: item[k] for k in ("org", "org_name", "workspace", "name", "has")} for item in items],
        "first": body["first"], "machine": as_shown(body["machine"]), "machines": list(body["machines"]),
    }
    return ApprovalRequestPlan(subject_ref=f"workspace-reach:{context.approval_id}", safe_review=review, request=dict(body))


def _validate_decision(_context, request, decision, is_grant) -> dict[str, Any]:
    if not is_grant:
        if decision:
            raise ValueError("a no carries nothing")
        return {}
    allowed = decision.get("allowed") if isinstance(decision, dict) and set(decision) == {"allowed"} else None
    known = {key_of(item) for item in request["request"]["workspaces"]}
    if not isinstance(allowed, list) or not allowed or len(set(allowed)) != len(allowed) or not set(allowed) <= known:
        raise ValueError("a yes names the workspaces it is for, out of those asked about")
    return {"allowed": sorted(allowed)}


def build_approval_runtime() -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=_plan,
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"workspace-reach:{approval_id}",
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    review = status.request.payload.get("safe_review") or {}
    items = review.get("workspaces") or []
    if len(items) == 1:
        if items[0].get("workspace") == machine_reach.MAILBOX:
            return "Mail servers", str(items[0].get("org_name") or "?")
        return "Rights on this computer", f"{items[0].get('name') or '?'} ({items[0].get('org_name') or '?'})"
    return "Rights on this computer", f"{len(items)} workspaces"


# ── asking ─────────────────────────────────────────────────────────────


def _approvals():
    from tools.dashboard import attention_routes

    return attention_routes.approval_runtime().approvals


def _answered_no(item: dict) -> bool:
    return machine_reach.answered(machine_reach.said(item["org"], item["workspace"]), item["has"], item["runs"]) is False


def take_in_the_answers(statuses=None) -> None:
    """Write here what the operator has answered already: on another machine
    while this one was away or didn't know such requests yet, or just before
    it stopped. Before anything is asked."""
    approvals = _approvals()
    desk = WorkspaceReachDesk(approvals=approvals)
    for status in sorted((s for s in (approvals.list_statuses() if statuses is None else statuses)
                          if s.request.payload.get("kind") == KIND and s.resolution is not None),
                         key=lambda s: s.resolution.payload["resolved_at"]):
        desk.materialize(status)


def ask(items: list[dict], *, by_person: bool = False, first: bool = False) -> str | None:
    """The open request for *items*, made if there is none: its id. None when
    the operator has said no to all of them as they are, and no person is
    asking now. For one answered with yes in the meantime, that request's."""
    with _asking:
        statuses = _approvals().list_statuses()
        take_in_the_answers(statuses)
        answers = [(item, machine_reach.said(item["org"], item["workspace"])) for item in items]
        items = [item for item, answer in answers if machine_reach.answered(answer, item["has"], item["runs"]) is not True]
        if not items:
            return next((answer["approval_id"] for _item, answer in answers), None)
        items = [item for item in items if by_person or not _answered_no(item)]
        if not items:
            return None
        approvals = _approvals()
        open_for: dict[tuple, str] = {}
        for status in statuses:
            payload = status.request.payload
            if payload.get("kind") == KIND and status.state == "open":
                for item in (payload.get("request") or {}).get("workspaces") or ():
                    open_for[key_of(item), item["runs"], tuple(item["has"])] = status.request.approval_id
        waiting = [open_for.get((key_of(item), item["runs"], tuple(item["has"]))) for item in items]
        if all(waiting):
            return waiting[0]
        here, others = _machines()
        record = approvals.create_from_producer(KIND, PRODUCER, {
            "workspaces": [item for item, asked in zip(items, waiting) if not asked][:MAX_WORKSPACES],
            "first": first, "machine": here, "machines": others})
        logger.info("workspace reach: %s asks for %s", record.approval_id, [key_of(i) for i in items])
        _take_back_the_outdated(statuses, items, here)
        return record.approval_id


def _take_back_the_outdated(statuses, items: list[dict], here: str) -> None:
    """The open requests of this machine that one for *items* leaves nothing
    of. Another machine's stay: it has its own folders, and maybe the
    workspace as it was."""
    new = {key_of(item): item for item in items}

    def outdated(old: dict) -> bool:
        now = new.get(key_of(old))
        return now is not None and (old["runs"] != now["runs"] or old["workspace"] == machine_reach.MAILBOX
                                    or set(old["has"]) <= set(now["has"]))
    for status in statuses:
        payload = status.request.payload
        request = payload.get("request") or {}
        if payload.get("kind") != KIND or status.state != "open" or request.get("machine") != here:
            continue
        if all(map(outdated, request["workspaces"])):
            try:
                _approvals().cancel_from_producer(status.request.approval_id, PRODUCER)
            except ApprovalServiceError as exc:         # answered or expired by now
                logger.info("workspace reach: %s isn't taken back: %s", status.request.approval_id, exc)


def ask_for(needs: machine_reach.NeedsTheOperator, *, by_person: bool) -> str | None:
    """The request a start that was held back waits for."""
    workspace = needs.workspace
    if workspace is None:
        return None
    # Asked for the workspace whole, though this start may lack its start script.
    _, whole = machine_reach.foreseen(workspace)
    runs = whole if machine_reach.covers(whole, needs.runs) else needs.runs
    return ask([item_for(workspace, needs.asked, runs)], by_person=by_person)


def ask_for_workspace(workspace, *, by_person: bool = False) -> str | None:
    """The request for *workspace*, before anything starts; None when it needs none."""
    if machine_reach.stands(workspace):
        return None
    asked, runs = machine_reach.foreseen(workspace)
    return ask([item_for(workspace, asked, runs)], by_person=by_person)


def ask_for_mailbox(org: str, *, by_person: bool = False) -> str | None:
    """The request for *org*'s mail servers as they are now: the one that is
    open, or a new one. None after a no, and when it has none."""
    item = _mailbox_item(org)
    return ask([item], by_person=by_person) if item else None


#: Workspaces the dispatcher waits for (agents/dispatcher.py), by "org:workspace".
WAITS_FILE = "workspace-reach-waits.json"
_FIRST = "autonomy.machine.workspace-reach-asked"


def ask_for_the_waiting() -> None:
    """One look: for all workspaces that have such rights here, once in the
    life of this installation, and for those a task waits for. Nothing yet
    while nobody has set the installation up."""
    try:
        _ask_for_the_waiting()
    except ApprovalServiceError as exc:
        if exc.code != "not_configured":
            raise


def _ask_for_the_waiting() -> None:
    global _taken_in
    import json

    from agents import workspace_settings
    from tools.data_paths import DATA_ROOT
    from tools.graph import settings_ops
    from tools.graph.cross_org import list_org_slugs

    if not _taken_in:
        take_in_the_answers()
        _taken_in = True
    if settings_ops.read_set_member(_FIRST, "default", org="machine") is None:
        items = []
        for workspace in workspace_settings.load_workspaces().values():
            try:
                asked, runs = machine_reach.foreseen(workspace)
            except machine_reach.NotGiven as exc:       # no question for the operator: a start says it
                logger.warning("workspace %s of %s: %s", workspace.id, workspace.graph_project, exc)
                continue
            if asked and not machine_reach.stands(workspace):
                items.append(item_for(workspace, asked, runs))
        for org in list_org_slugs():
            item = _mailbox_item(org)
            if item and not machine_reach.mailbox_may(org, item["has"]):
                items.append(item)
        for item in [item for item in items if not _can_be_asked(item)]:    # one doesn't keep the others from being asked
            logger.warning("workspace reach: %r can't be asked about as it is", item)
            items.remove(item)
        approval = ask(sorted(items, key=key_of), first=True) if items else None
        settings_ops.upsert_by_key(_FIRST, 1, "default", {"asked": len(items), "approval_id": approval or ""}, org="machine")
    try:
        waits = json.loads((DATA_ROOT / WAITS_FILE).read_text())
    except (OSError, ValueError):
        return
    for key in waits if isinstance(waits, list) else ():
        org, _, name = str(key).partition(":")
        try:
            ask_for_workspace(workspace_settings.get_workspace(name, org=org))
        except KeyError:
            continue


# ── the answer ─────────────────────────────────────────────────────────


def _what_it_is_here(item: dict, asked_here: bool) -> list[str]:
    """What of *item*'s rights the answer counts for on this machine: those the
    same workspace gets here too, and a folder only where it was asked about,
    for a path names another folder on every computer. Nothing for a workspace
    that isn't here or isn't the same."""
    from agents import workspace_settings

    try:
        if item["workspace"] == machine_reach.MAILBOX:
            return item["has"] if _servers_here(item["org"]) == set(item["has"]) else []
        workspace = workspace_settings.get_workspace(item["workspace"], org=item["org"])
        gets, runs = machine_reach.foreseen(workspace)
        if runs != item["runs"]:
            return []
        return [has for has in item["has"] if has in gets and (asked_here or not has.startswith(machine_reach.FOLDER))]
    except Exception:  # noqa: BLE001 - it isn't here, or can't be read: a start will ask
        return []


class WorkspaceReachDesk:
    def __init__(self, *, approvals: Any = None) -> None:
        self.approvals = approvals

    def materialize(self, status: ApprovalStatus) -> None:
        from tools.graph import settings_ops
        from tools.graph.schemas.workspace_reach import SCHEMA_REVISION, SET_ID, row_key

        resolution = status.resolution
        outcome = resolution.payload.get("outcome") if resolution is not None else None
        if outcome not in ("granted", "declined"):
            return
        allowed = set((resolution.payload.get("decision") or {}).get("allowed") or ()) if outcome == "granted" else set()
        said_at = datetime.fromtimestamp(resolution.payload["resolved_at"], timezone.utc).isoformat()
        request = status.request.payload["request"]
        asked_here = request["machine"] == _machines()[0]
        for item in request["workspaces"]:
            before = machine_reach.said(item["org"], item["workspace"])
            if before is not None and before["said_at"] >= said_at:
                continue
            here = _what_it_is_here(item, asked_here)
            if not here:
                continue
            settings_ops.upsert_by_key(SET_ID, SCHEMA_REVISION, row_key(item["org"], item["workspace"]), {
                "may": here if key_of(item) in allowed else [], "asked": here, "runs": item["runs"], "said_at": said_at,
                "approval_id": status.request.approval_id}, org="machine")

    def operator_result(self, status: ApprovalStatus) -> dict:
        items = status.request.payload["request"]["workspaces"]
        rows = {key_of(i): machine_reach.said(i["org"], i["workspace"]) for i in items}
        return {"state": "said" if status.resolution is not None else "open",
                "allowed_here": sorted(k for k, row in rows.items() if row and row.get("may")
                                       and row.get("approval_id") == status.request.approval_id)}


class WorkspaceReachCoordinator(DashboardAccessCoordinator):
    """Writes the operator's answer when it arrives, by a tap here or from another of their machines."""

    def __init__(self, *, desk: WorkspaceReachDesk, **kwargs) -> None:
        super().__init__(consumer=None, **kwargs)
        self.desk = desk

    def reconcile_exact(self, approval_id: str) -> ApprovalStatus | None:
        try:
            status = self.approvals.status(_bounded_approval_id(approval_id))
        except ApprovalServiceError as exc:
            if exc.code == "not_found":
                return None
            raise
        if status.request.payload.get("kind") != KIND:
            return None
        if status.resolution is not None:
            self.desk.materialize(status)
        return status
