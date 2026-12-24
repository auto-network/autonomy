"""What a dispatched bead's container is handed from the vault, decided in the
dashboard's process (auto-sp5wy; auto-1222-231329 and auto-1222-192551,
2026-12-23). The dispatcher cannot open the vault. It names the bead and the
workspace it chose, and gets back that all is there, that it must wait, or why
the bead can't run. It never names a secret.

The organization is the one whose tracker the bead was read from, never the
bead's own label: a session writes labels. A bead in the shared database is
vouched for by nobody, so it is handed nothing. That it is approved and open
is a check against mistakes only, since a session can set that too.

A tracker proves the organization and no more. Any session of the organization
can write a task for a private group's workspace, so such a workspace is handed
nothing through a task: its secrets are the group's, not the organization's.
"""

from __future__ import annotations

import json
import re

from agents.env_sources import parse_workspace_env_source


class Refused(Exception):
    """This bead can't be handed its secrets, and trying again won't help."""


class Waits(Exception):
    """The vault can't be opened at the moment. Nothing is wrong with the bead."""


def named_by(workspace) -> tuple[tuple, dict[str, str]]:
    """``(vault links, {environment variable: credential key})``: every secret
    *workspace* names."""
    keys = {}
    for name, value in (workspace.env or {}).items():
        source = parse_workspace_env_source(value) if isinstance(value, str) else None
        if source is not None and source.kind == "credential":
            keys[name] = source.locator
    return tuple(workspace.vault_links or ()), keys


def _machine() -> str:
    from tools.dashboard import session_presence

    local = session_presence.local_machine()
    if local is None:
        return "this machine"
    return session_presence._machine_names().get(local.machine_id) or local.machine_pub[:12]


def _workspace_of(bead_id: str, workspace_id: str):
    """The workspace that *bead_id* runs in, worked out here from its tracker."""
    from agents import dispatcher

    if not re.fullmatch(r"[a-z][a-z0-9]*-[a-z0-9.]+", bead_id or ""):
        raise Refused("that is not a task's id")
    home = dispatcher._beads_dir_for_args(["show", bead_id])
    org = next((org for org, place in dispatcher._exclusive_bead_trackers().items() if place == home), None)
    if org is None and not dispatcher.holds_a_tracker():
        raise Waits("this machine keeps no task list, so the task can't be read here")
    if org is None:
        raise Refused(f"{bead_id} is in the task database that organizations share. Its organization can't be "
                      "proven there, so it gets no secret")
    try:
        found = json.loads(dispatcher.run_bd(["show", bead_id, "--json"], beads_dir=home) or "null")
    except ValueError:
        found = None
    bead = next(iter(found), None) if isinstance(found, list) else found
    if not isinstance(bead, dict) or bead.get("id") != bead_id:
        raise Waits(f"{bead_id} can't be read from its tracker at the moment")
    status = bead.get("status")
    if status != "in_progress" and not (status == "open" and "readiness:approved" in (bead.get("labels") or ())):
        raise Refused(f"{bead_id} is not approved to run")
    bead["_tracker_org"] = org
    workspace = dispatcher.project_for_bead(bead) or dispatcher._workspace_for_graph_project(org)
    if workspace is not None and workspace.audience is not None:
        # Said without the group or the workspace: the organization's sessions
        # read this, and they are told nothing of a private group.
        raise Refused("its workspace gets no secret through a task, because who wrote the task can't be proven")
    if workspace is None or workspace.id != workspace_id:
        raise Refused(f"{bead_id} belongs in {f'the workspace {workspace.id}' if workspace else 'no workspace'}, "
                      f"not in {workspace_id}")
    return workspace


def for_bead(bead_id: str, workspace_id: str) -> dict[str, bytes]:
    """``{filename: content}`` for the container of *bead_id*, read freshly.
    Raises :class:`Refused` or :class:`Waits`; their text names a secret,
    never its content."""
    from agents import organization_trust
    from agents import session_launcher as sl
    from tools.graph import harness_credentials, settings_ops

    workspace = _workspace_of(bead_id, workspace_id)
    # The container runs already: no last look at a start comes after this.
    try:
        if not organization_trust.is_full(workspace.graph_project):
            workspace = organization_trust.boxed(workspace)
    except organization_trust.CantTell as exc:
        raise Waits(str(exc)) from exc
    links, keys = named_by(workspace)
    if not links and not keys:
        return {}
    if getattr(settings_ops, "_vault_key_holder", None) is None or not harness_credentials._vault_open_here():
        raise Waits("the vault is not open")
    payloads, _dests, _accounts = sl._vault_link_payloads(links)
    absent = [link.key for link in links if f"{sl.VAULT_LINK_FILE_PREFIX}{link.vault}" not in payloads]
    values = {name: sl._resolve_credential(key) for name, key in keys.items()}
    absent += [keys[name] for name, value in values.items() if not value]
    if absent:
        raise Refused(f"the workspace {workspace.id} needs {', '.join(sorted(set(absent)))}, and the vault on "
                      f"{_machine()} has no such secret that a session may get without the operator. Add it there, "
                      "or take it out of the workspace, then approve the task again")
    return {**payloads, **sl._carried_env_files(values)}


def check(bead_id: str, workspace_id: str) -> dict:
    """Before anything is started: ``{"files": [...]}``, ``{"waits": why}`` or
    ``{"refused": why}``."""
    try:
        return {"files": sorted(for_bead(bead_id, workspace_id))}
    except Waits as exc:
        return {"waits": str(exc)}
    except Refused as exc:
        return {"refused": str(exc)}


def for_container(bead_id: str, workspace_id: str, container_id: str) -> dict[str, bytes]:
    """:func:`for_bead`, for the container that carries this bead's name."""
    from agents import session_launcher as sl

    if not sl._is_container(container_id, re.compile(rf"agent-{re.escape(bead_id)}-[0-9]+")):
        raise Refused(f"the container is not that of {bead_id}")
    return for_bead(bead_id, workspace_id)
