"""What an organization's workspaces still need on THIS machine.

Joining an organization brings its workspace declarations with it. None of
them say anything about the machine that just joined: a workspace names a
repository, the directories it mounts, the credentials it uses and the host
variables it forwards, and every one of those is answered locally or not at
all. Until somebody answers them the workspace is a description of something
that does not run here.

This reports what is still unanswered, per workspace, so that setting one up
is a list of things to do rather than a sequence of failures to interpret.
It is the same walk :func:`settings_ops.check_setting` performs, gathered
across every workspace an organization declares -- so a set that starts
declaring a dependency is covered here without anything being added.

Read-only. Nothing here provisions, writes, or launches.

**Run it where the answers live.** A workspace's paths belong to the machine
running the platform; a container asking about them is looking at a different
filesystem and gets told so rather than guessed at. The frame travels on every
finding for that reason.
"""

from __future__ import annotations

from dataclasses import dataclass, field as _dc_field, replace

from tools.graph import settings_ops
from tools.graph.schemas.workspace import WORKSPACE_SET_ID


@dataclass
class WorkspaceReadiness:
    """One workspace, and what stands between it and running here."""

    workspace_id: str
    org: str
    name: str
    #: Unsatisfied requirements that stop it running.
    blocking: list = _dc_field(default_factory=list)
    #: Declared and absent, but it runs anyway — a local clone source whose
    #: absence costs a network fetch, an optional mount.
    advisory: list = _dc_field(default_factory=list)
    #: Questions this process is in the wrong place to answer. Not the same
    #: as satisfied, and reported separately so a check run somewhere
    #: unhelpful cannot read as a clean result.
    unanswerable: list = _dc_field(default_factory=list)
    #: Predicates answered and satisfied during the same traversal. Values
    #: never travel; environment evidence contains names and source only.
    satisfied: list = _dc_field(default_factory=list)

    @property
    def ready(self) -> bool:
        """Nothing blocks it, and nothing was left unasked.

        An unanswerable finding counts against ready. Treating it as
        satisfied is how a check run in a container reports a workspace as
        set up when nobody has looked at the filesystem it actually uses.
        """
        return not self.blocking and not self.unanswerable


def _classify(findings) -> tuple[list, list, list]:
    blocking, advisory, unanswerable = [], [], []
    for finding in findings:
        if finding.kind == "unanswerable_here":
            unanswerable.append(finding)
        elif getattr(finding, "severity", "blocking") == "advisory":
            advisory.append(finding)
        else:
            blocking.append(finding)
    return blocking, advisory, unanswerable


#: How long the check waits for GitHub; a page stands behind it.
_GITHUB_S = 2.0


def _with_githubs_answer(rows: list[WorkspaceReadiness]) -> list[WorkspaceReadiness]:
    """*rows*, where a repository's token is missing only if GitHub wants one.

    A public repository is fetched without (workspace_manager). Which one is,
    only GitHub knows; while it doesn't say, the finding becomes "couldn't be
    checked": no token is asked for on a guess, and the workspace doesn't
    count as ready either."""
    from agents import public_repos

    token = "missing_repository_credential"
    named = {f.name for row in rows for f in row.blocking if f.kind == token}
    public = public_repos.ask(named, within=_GITHUB_S) if named else {}
    for row in rows:
        kept = []
        for finding in row.blocking:
            said = public.get(finding.name) if finding.kind == token else False
            if said is None:
                row.unanswerable.append(replace(
                    finding, kind="repository_unchecked", severity="advisory", subject=finding.name,
                    detail=f"GitHub didn't say in time whether {finding.name} needs a sign-in",
                    looked_in="GitHub, without a sign-in", help="Open this again in a moment"))
            elif said is False:
                kept.append(finding)
        row.blocking = kept
    return rows


def workspace_readiness(workspace_id: str, *, org: str) -> WorkspaceReadiness:
    """What one workspace still needs here."""
    return _with_githubs_answer([_walk(workspace_id, org=org)])[0]


def _walk(workspace_id: str, *, org: str) -> WorkspaceReadiness:
    row = settings_ops.read_set_key(WORKSPACE_SET_ID, workspace_id, org=org)
    payload = (row or {}).get("payload") or {}
    findings, satisfied = settings_ops.inspect_setting(
        WORKSPACE_SET_ID, workspace_id, org=org,
    )
    blocking, advisory, unanswerable = _classify(findings)
    return WorkspaceReadiness(
        workspace_id=workspace_id,
        org=org,
        name=str(payload.get("name") or workspace_id),
        blocking=blocking,
        advisory=advisory,
        unanswerable=unanswerable,
        satisfied=satisfied,
    )


def org_readiness(org: str) -> list[WorkspaceReadiness]:
    """Every workspace this organization declares, in key order.

    Reads the organization's OWN rows. A workspace visible only because a
    peer publishes it is that peer's to set up, and listing it here would
    ask the operator to provision something they do not own.
    """
    members = settings_ops.read_owned_set(WORKSPACE_SET_ID, org=org).members
    return _with_githubs_answer([
        _walk(str(member.key), org=org)
        for member in sorted(members, key=lambda m: str(m.key))
    ])


# ── capabilities ─────────────────────────────────────────────────────────


@dataclass
class CapabilityState:
    """One capability on one workspace, as the launcher would resolve it."""

    contract: str
    #: ``enabled``: an enable row with a complete chain, materialized at
    #: launch. ``broken``: an enable row whose chain fails. ``off``: offered
    #: by the organization (or enabled-and-broken elsewhere) but not enabled
    #: here.
    state: str
    implementation: str | None = None
    reason: str | None = None


def capability_report(
    workspace_ids: list[str], *, org: str,
) -> tuple[list[dict], dict[str, list[CapabilityState]]]:
    """The capabilities an organization's workspaces can use, per workspace.

    Derived from the launcher's own resolver (``_capabilities_by_workspace``)
    so this view and a launch cannot disagree. Rows are the organization's
    own (no peers), as the capability layer reads them. Returns the catalog
    (``[{contract, name, summary}]`` for every contract the organization
    installs or a workspace enables) and the states per workspace id.
    Read-only.
    """
    from agents import workspace_settings as ws
    from tools.graph.schemas.registry import get_schema

    materialized, issues = ws._capabilities_by_workspace(set(workspace_ids), org=org)
    installed: set[str] = set()
    if get_schema(ws.ORG_CAPABILITY_INSTALL_SET_ID, ws.ORG_CAPABILITY_INSTALL_REVISION):
        installed = {str(m.key) for m in ws.ops.read_set(
            ws.ORG_CAPABILITY_INSTALL_SET_ID, org=org, peers=[]).members}
    broken: dict[str, dict[str, str]] = {}
    for workspace_id, found in issues.items():
        for issue in found:
            contract = issue.thing.split(":", 1)[1] if issue.thing.startswith("capability:") else ""
            if contract:
                broken.setdefault(workspace_id, {}).setdefault(contract, issue.detail)
    columns = sorted(installed
                     | {c.contract for caps in materialized.values() for c in caps}
                     | {c for found in broken.values() for c in found})
    contracts = ws._read_capability_contracts(org=org)
    catalog = [{"contract": c, "installed": c in installed,
                "name": str((contracts.get(c) or {}).get("name") or c),
                "summary": str((contracts.get(c) or {}).get("summary") or "")}
               for c in columns]
    states: dict[str, list[CapabilityState]] = {}
    for workspace_id in workspace_ids:
        enabled = {c.contract: c for c in materialized.get(workspace_id, ())}
        row = []
        for contract in columns:
            if contract in enabled:
                row.append(CapabilityState(contract, "enabled",
                                           implementation=enabled[contract].implementation))
            elif contract in broken.get(workspace_id, {}):
                row.append(CapabilityState(contract, "broken",
                                           reason=broken[workspace_id][contract]))
            else:
                row.append(CapabilityState(contract, "off"))
        states[workspace_id] = row
    return catalog, states


def capability_view(org: str) -> dict:
    """What Organization Settings → Capabilities shows (approved Design Studio
    design acebc86a, "Organization settings — Capabilities screen"): the
    organization's capabilities with their names and summaries, and each of
    its own workspaces with its description and a state per capability, as
    the launcher resolves them. Read-only."""
    members = sorted(settings_ops.read_owned_set(WORKSPACE_SET_ID, org=org).members,
                     key=lambda m: str(m.key))
    ids = [str(m.key) for m in members]
    catalog, states = capability_report(ids, org=org)
    workspaces = []
    for member in members:
        payload = member.payload or {}
        row = {"id": str(member.key), "name": str(payload.get("name") or member.key),
               "capabilities": [{k: v for k, v in vars(c).items() if v is not None}
                                for c in states.get(str(member.key), [])]}
        if payload.get("description"):
            row["description"] = str(payload["description"])
        workspaces.append(row)
    return {"capabilities": [{k: c[k] for k in ("contract", "name", "summary")} for c in catalog],
            "workspaces": workspaces}
