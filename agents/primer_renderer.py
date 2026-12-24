"""Render the workspace runtime primer from a WorkspaceV1.

The primer is layer 1 of the workspace context stack: the shared Autonomy
runtime (graph, bd, agent-browser, CrossTalk, session identity) plus the
    per-workspace conditional sections (writable repos, nested Docker, background
startup, graph scoping) driven by the workspace config flags.

This replaces the static per-workspace CLAUDE.md stubs in
agents/projects/*/CLAUDE.md.

Design refs:
    graph://eabec73c-baa  Workspaces & Orgs signpost
    graph://9bb529d0-da0  Draft template discussion
"""

from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path

import jinja2

from agents import workspace_settings
from agents.workspace_settings import REPO_ROOT, WorkspaceV1
from tools.graph import ops as graph_ops
from tools.graph.schemas.turn_correction import (
    SCHEMA_REVISION as TURN_CORRECTION_REVISION,
    SET_ID as TURN_CORRECTION_SET_ID,
    resolve_payload as resolve_turn_correction_payload,
)
from tools.graph.schemas.org_primer import (
    SCHEMA_REVISION as ORG_PRIMER_REVISION,
    SET_ID as ORG_PRIMER_SET_ID,
    key_here as org_primer_key_here,
    resolve_markdown as resolve_primer_markdown,
    resolve_order as resolve_primer_order,
)
from tools.graph.schemas.workspace_primer import (
    SCHEMA_REVISION as WORKSPACE_PRIMER_REVISION,
    SET_ID as WORKSPACE_PRIMER_SET_ID,
)
from tools.graph.schemas.machine_primer import (
    SCHEMA_REVISION as MACHINE_PRIMER_REVISION,
    SET_ID as MACHINE_PRIMER_SET_ID,
)
from tools.graph.commit_policy import (
    WorkspaceCapabilityContext,
    describe_commit_policy,
    resolve_commit_policy,
)

TEMPLATE_DIR = Path(__file__).resolve().parent / "primers"

#: Long-form companion to the template's "Customizing This Primer"
#: section. Rendered for every org, so this note is kept ``published``
#: — a ``curated`` or ``raw`` note is invisible to peer orgs and the
#: pointer would be a dead link everywhere but ``autonomy``. Bare id,
#: not a ``graph://`` URI — the template renders it into a literal
#: ``graph read`` command, and that CLI does not accept the scheme.
PRIMER_CUSTOMIZATION_NOTE = "6acb146f-d16"

_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(TEMPLATE_DIR)),
    autoescape=False,
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
    undefined=jinja2.StrictUndefined,
)






def _operator_dashboard_url() -> str | None:
    """The dashboard's public origin for operator-facing links, as recorded by
    onboarding's remote-access step (autonomy.dashboard.remote-access); None on
    a node not yet onboarded, so the primer gives paths only (auto-w622e). No
    hostname is derived: the old hostname-plus-resolv.conf guess produced a
    Docker id as a Tailnet name on Compose nodes."""
    try:
        from tools.dashboard import remote_access

        return remote_access.dashboard_public_origin()
    except Exception:
        return None


def _workspace_queries_block(cap, workspace_id: str) -> str:
    """Render the workspace's named queries as an invocation block, or ``""``.

    Named queries are workspace data (``workspace_overrides.named_queries``
    on the enable Setting); this is the projection half of the mechanism —
    the workspace teaches the capability *and the agent's context* in one
    place. Rendered only when the implementation actually exposes a
    ``*-query`` command, so a capability version that predates named
    queries never advertises an invocation that would fail.
    """
    # Pure named-query helpers; shipped with the jira impl today but
    # provider-neutral (placeholder derivation over workspace data).
    from agents.capabilities.jira.backend import queries as named_queries

    rows = named_queries.list_queries(cap.workspace_overrides)
    if not rows:
        return ""
    command = next(
        (c for c in (cap.tool_target.expose_commands if cap.tool_target else ())
         if c.endswith("-query")),
        None,
    )
    if command is None:
        return ""
    invocations = [
        (
            f"{command} {row['name']}"
            + "".join(f" {p}=<value>" for p in row["params"]),
            row["summary"],
        )
        for row in rows
    ]
    width = max(len(inv) for inv, _ in invocations)
    lines = [
        f"{inv:<{width}}   # {summary}" if summary else inv
        for inv, summary in invocations
    ]
    return (
        f"**Workspace queries ({workspace_id})** — standardized views "
        f"taught to this workspace as data (`{command} --list` shows the "
        "live set):\n\n"
        "```bash\n" + "\n".join(lines) + "\n```"
    )


def _org_mount_rows(config: WorkspaceV1) -> list[dict]:
    """Rows for the primer's organizational-mounts section.

    A session is given these directories at container-create time and has
    no other way to learn they exist — a workspace's mount appears nowhere
    else in the primer, so an undeclared mount is invisible to the agent
    standing in it.

    Reads ``config.mounts``, which ``load_workspaces`` already resolved
    (``_mounts_by_workspace``), rather than re-reading the Set: the
    renderer runs on the launch path and a second read would buy nothing.
    Payloads arrive as ``WorkspaceMountV5`` through that loader's
    ``model=``; the ``dict`` branch is for any caller that composed a
    :class:`WorkspaceV1` by hand.

    ``description`` carries the operating rule for the directory — the
    live rows say "Files only, no databases" — so it renders as the
    mount's own words, never a phrase composed here.
    """
    rows: list[dict] = []
    for resolved in config.mounts.values():
        payload = getattr(resolved, "payload", resolved)

        def _get(name: str, default=""):
            if isinstance(payload, dict):
                value = payload.get(name, default)
            else:
                value = getattr(payload, name, default)
            return default if value is None else value

        rows.append({
            # Required by WorkspaceMountV5 (as V3), so a validated payload always
            # has it; no guard here for a row that cannot exist.
            "path": str(_get("container_path")),
            "description": str(_get("description")),
            "kind": str(_get("kind")),
            "mode": str(_get("mode", "ro")),
            "writable": str(_get("mode", "ro")) == "rw",
            "shared_folder": str(_get("shared_folder")),
        })
    rows.sort(key=lambda r: r["path"])
    return rows


def _capability_primer_blocks(config: WorkspaceV1) -> list[dict]:
    """Build the per-capability primer projection rows for the template.

    Each row carries:

    * ``implementation`` — display heading (e.g. ``autonomy/jira``).
    * ``contract`` / ``contract_version`` — the contract this row binds.
    * ``mount_target`` — the deterministic container path where the
      capability package is visible (so the agent can inspect
      ``SKILL.md`` / ``primer.md`` / bundled scripts directly).
    * ``primer_text`` — content read from ``MaterializedCapability
      .primer_path`` if the file exists, otherwise an empty string. The
      primer file is the implementation's short, action-oriented surface
      (``jira-read KEY``, ``gh`` is authenticated, etc.); the renderer
      simply embeds it under the per-capability heading, followed by the
      workspace's named-query block when the enable Setting defines one.

    Returns rows in stable contract order — :class:`MaterializedCapability`
    is already sorted by contract, so iterating the input is sufficient.
    """
    rows: list[dict] = []
    for cap in config.capabilities:
        primer_text = ""
        if cap.primer_path:
            primer_file = REPO_ROOT / cap.primer_path
            if primer_file.is_file():
                primer_text = primer_file.read_text().rstrip()
        queries_block = _workspace_queries_block(cap, config.id)
        if queries_block:
            primer_text = (
                f"{primer_text}\n\n{queries_block}" if primer_text
                else queries_block
            )
        org_primer = getattr(cap, "org_primer", "").strip()
        if org_primer:
            org_block = (
                f"#### Organization-specific guidance ({config.graph_project})"
                f"\n\n{org_primer}"
            )
            primer_text = (
                f"{primer_text}\n\n{org_block}" if primer_text else org_block
            )
        rows.append({
            "implementation": cap.implementation,
            "contract": cap.contract,
            "contract_version": cap.contract_version,
            "delivery_mode": cap.delivery_mode,
            "mount_target": cap.mount_target,
            "primer_text": primer_text,
        })
    return rows


def _enabled_plugins() -> list:
    """The discovered dashboard plugins that are enabled, from their
    manifests only: this never imports plugin Python, only reads
    ``plugin.yaml``, so a broken plugin entrypoint can't break primer
    rendering."""
    try:
        from tools.dashboard.plugin_api import loader as plugin_loader
    except Exception:
        return []
    try:
        discovered = plugin_loader.discover()
    except Exception:
        return []

    # The person's own switches, the ones the dashboard itself goes by. The
    # manifest's ``org`` says whose the plugin's declared Settings are.
    try:
        settings = plugin_loader._read_plugin_settings()
    except Exception:
        settings = {}
    enabled_plugins = []
    for d in discovered:
        try:
            enabled = plugin_loader.is_enabled(
                d.manifest.id, d.plugin_dir, settings, manifest=d.manifest)
        except Exception:
            enabled = False
        if enabled:
            enabled_plugins.append(d)
    return enabled_plugins


def _plugin_label(manifest) -> str:
    return manifest.nav.label if manifest.nav else manifest.id


def _skill_orgs(manifest, workspace: str = "") -> "list[str] | None":
    """The organizations whose sessions get the plugin's skill; None = all."""
    if not manifest.skill_orgs_from:
        return manifest.skill_orgs
    import importlib
    import logging
    module, _, name = manifest.skill_orgs_from.partition(":")
    try:
        return list(getattr(importlib.import_module(module), name)())
    except Exception:  # noqa: BLE001 — better untold than told to use what refuses them
        logging.getLogger(__name__).warning(
            "the skill of plugin %s is left out of the primer of a session in workspace %s: whose sessions get it can't be read",
            manifest.id, workspace or "?", exc_info=True)
        return []


def _plugin_skill_blocks(config: WorkspaceV1, org: str | None = None) -> list[dict]:
    """Agent-facing docs for enabled dashboard plugins that declare ``skill``.

    Mirrors :func:`_capability_primer_blocks` for the plugin framework: a
    plugin whose ``plugin.yaml`` sets ``skill: <path relative to the plugin
    dir>`` gets that file's contents embedded under a "Dashboard Apps"
    heading, so a session sees how to work with a loaded app (its routes,
    its publish flow) without reverse-engineering them from source or
    rediscovering an undocumented second call by trial and error.
    """
    blocks: list[dict] = []
    for d in _enabled_plugins():
        manifest = d.manifest
        if not manifest.skill:
            continue
        only = _skill_orgs(manifest, str(getattr(config, "id", "") or ""))
        if only is not None and (org if org is not None else getattr(config, "graph_project", None)) not in only:
            continue
        skill_file = d.plugin_dir / manifest.skill
        if not skill_file.is_file():
            continue
        skill_text = skill_file.read_text().rstrip()
        if not skill_text:
            continue
        blocks.append({
            "id": manifest.id,
            "label": _plugin_label(manifest),
            "skill_text": skill_text,
        })
    blocks.sort(key=lambda b: b["id"])
    return blocks


def _agent_page_blocks(config: WorkspaceV1) -> list[dict]:
    """Enabled plugins whose manifest declares ``agent_pages``: the human
    gate opens their pages for a session's own bearer
    (``unlock_routes.register_agent_pages``), so the primer tells every
    session how to open them in a browser, once, from the manifests. A
    plugin opting in needs no hand-written recipe in its own skill."""
    blocks = [
        {"id": d.manifest.id, "label": _plugin_label(d.manifest),
         "paths": list(d.manifest.paths),
         "paths_md": ", ".join(f"`{path}`" for path in d.manifest.paths)}
        for d in _enabled_plugins() if d.manifest.agent_pages
    ]
    blocks.sort(key=lambda b: b["id"])
    return blocks


# ── Turn-correction settings projection ──────────────────────


# Mode → opening sentence the primer renders in front of the canonical
# command. Centralized here so tests can assert each mode produces
# distinct, mode-appropriate guidance and operators can override per
# workspace via ``instruction_template`` on the Setting payload.
_TURN_CORRECTION_INSTRUCTIONS: dict[str, str] = {
    "off": (
        "Turn-correction guidance is disabled for this workspace, but "
        "the command is documented here for reference. Do not volunteer "
        "corrections — only emit one if the operator explicitly asks."
    ),
    "conservative": (
        "When a user message is clearly garbled or ambiguous enough that "
        "your interpretation would materially affect the reply, emit a "
        "turn-correction suggestion. Skip low-value style edits that do "
        "not change meaning."
    ),
    "balanced": (
        "When you suspect a perception gap on the most recent user "
        "message — wording that obscures intent, transcription errors, "
        "missing words, or ambiguity that forces you to guess — emit a "
        "turn-correction suggestion immediately, then continue if the "
        "path forward is still clear."
    ),
    "aggressive": (
        "Assume every user message is a candidate. If a correction would "
        "make the shared transcript or your understanding even slightly "
        "better, emit it silently and keep working. Favor dictation, "
        "terminology, and ambiguity fixes; skip pure style nits. Only "
        "acknowledge it explicitly if you are too unsure to proceed and "
        "need to ask, 'Is this what you meant?'"
    ),
}


_TURN_CORRECTION_COMMAND = (
    "graph turn-correction suggest [corrected_text | --stdin] "
    "[--mode <off|conservative|balanced|aggressive>] "
    "[--reason <text>] [--confidence <0..1>]"
)


def _read_turn_correction_setting(config: WorkspaceV1) -> dict | None:
    """Return the resolved Setting payload for ``config``, or ``None``.

    Turn-correction policy is workspace-scoped by both owning org and
    workspace id: the row lives in the workspace's org DB under
    ``autonomy.workspace.turn_correction#1`` keyed by ``config.id``.

    A missing Setting is not an error — the renderer falls back to the
    schema defaults so primer output remains useful before any
    workspace-specific row has been authored.
    """
    try:
        members = graph_ops.read_set(
            TURN_CORRECTION_SET_ID,
            org=config.graph_project,
            peers=[],
            target_revision=TURN_CORRECTION_REVISION,
        )
    except Exception:
        return None
    for member in members.members:
        if member.key == config.id:
            return dict(member.payload) if isinstance(member.payload, dict) \
                else None
    return None


def _turn_correction_block(config: WorkspaceV1) -> dict:
    """Compose the turn-correction primer projection for ``config``.

    Resolves the ``autonomy.workspace.turn_correction#1`` Setting for
    ``(config.graph_project, config.id)``, layers it over the schema
    defaults, and returns a fully-populated dict the template can
    render without further conditionals beyond the ``enabled`` switch.
    """
    raw = _read_turn_correction_setting(config)
    resolved = resolve_turn_correction_payload(raw)
    aggressiveness = resolved["aggressiveness"]
    instruction = (
        resolved.get("instruction_template")
        or _TURN_CORRECTION_INSTRUCTIONS.get(
            aggressiveness, _TURN_CORRECTION_INSTRUCTIONS["balanced"]
        )
    )
    return {
        "enabled": bool(resolved["enabled"]),
        "aggressiveness": aggressiveness,
        "persist_accepts_to_graph": bool(
            resolved["persist_accepts_to_graph"]
        ),
        "instruction": instruction,
        "command": _TURN_CORRECTION_COMMAND,
    }


def _commit_policy_block(config: WorkspaceV1) -> dict:
    """Render the commit workflow policy primer block for *config*."""
    context = WorkspaceCapabilityContext(
        issue_tracker_enabled=any(
            cap.contract == "issue_tracker" for cap in config.capabilities
        ),
    )
    try:
        resolved = resolve_commit_policy(
            workspace_id=config.id,
            org=config.graph_project,
            context=context,
        )
    except Exception:
        return {"enabled": False, "text": ""}
    return {
        "enabled": True,
        "profile": resolved.profile,
        "errors": list(resolved.errors),
        "text": describe_commit_policy(resolved).rstrip(),
    }


def _overlay_markdown(
    config: WorkspaceV1,
    set_id: str,
    revision: int,
    key: str,
    *,
    org: str | None = None,
    exclude_prefix: str | None = None,
    without: str = "",
) -> str:
    """Resolve one primer overlay layer from its Setting rows.

    The Setting rows live in the workspace's own org DB and are read with
    ``peers=[]``, so overlay content never crosses an org boundary. That
    is the point of storing it here rather than in the platform repo,
    which is open source and has no per-org boundary at all.

    A layer is assembled from every row whose key is either ``key``
    itself or ``key:<block-name>``, concatenated in ``(order, key)``
    sequence. Splitting a layer into named blocks is what makes a single
    section independently switchable: each row carries its own
    ``enabled`` flag, so parking one block leaves the others rendering
    and leaves the parked text in place.

    Rows that are disabled or blank contribute nothing and, importantly,
    leave no blank gap — a layer whose every block is off resolves to
    ``""``, which the template treats the same as no rows at all.

    Settings are the sole source: there is no file fallback. A layer
    with no matching row renders nothing. The pre-migration
    ``agents/orgs/<org>/primer.md`` /
    ``agents/projects/<workspace>/primer.md`` files are no longer read.
    """
    try:
        members = graph_ops.read_set(
            set_id,
            org=org if org is not None else config.graph_project,
            peers=[],
            target_revision=revision,
        )
    except Exception:
        return ""

    if members is None:
        return ""

    prefix = f"{key}:"
    blocks: list[tuple[int, str, str]] = []
    for member in members.members:
        row_key = member.key
        if set_id == ORG_PRIMER_SET_ID:
            row_key = org_primer_key_here(row_key, org if org is not None else config.graph_project)
        if row_key != key and not row_key.startswith(prefix) or row_key == without:
            continue
        if exclude_prefix and (row_key == exclude_prefix
                               or row_key.startswith(exclude_prefix + ":")):
            continue
        payload = member.payload if isinstance(member.payload, dict) else None
        body = resolve_primer_markdown(payload).rstrip()
        if not body.strip():
            continue
        blocks.append((resolve_primer_order(payload), member.key, body))

    blocks.sort(key=lambda block: (block[0], block[1]))
    return "\n\n".join(body for _, _, body in blocks)


GETTING_STARTED_WORKSPACE_ID = "getting-started"


def _ledger_genesis_id(slug: str) -> str | None:
    """The genesis id of the local organization *slug*'s ledger, or None."""
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    try:
        with LedgerStore(org_ledger_db_path(slug)) as store:
            return store.ledger.genesis_id
    except Exception:
        return None


def onboarding_branch() -> dict:
    """Which branch the operator took through onboarding, from this node's
    organization inventory and the ledger (graph://5f2f5a49-00d v11 §10.6).

    ``{"branch": "founded" | "joined" | "none", "org": <slug> | None}``.
    The persona row this node wrote at the founding ceremony or the join
    claim records ``source`` as ``found`` or ``join``; it is keyed by the
    ledger's genesis id. A shared organization with no such row is reported
    as ``"held"``: the node holds it, and how is not recorded.
    """
    from tools.graph import org_ops

    try:
        shared = [ref for ref in org_ops.list_orgs() if ref.type == "shared"]
    except Exception:
        shared = []
    if not shared:
        return {"branch": "none", "org": None}
    slug = shared[0].slug
    source = None
    genesis_id = _ledger_genesis_id(slug)
    if genesis_id:
        try:
            member = org_ops._persona_member(genesis_id)
        except Exception:
            member = None
        if member is not None:
            source = member.payload.get("source")
    branch = {"found": "founded", "join": "joined"}.get(source, "held")
    return {"branch": branch, "org": slug}


#: The named block an organization writes in its own autonomy.org.primer#1
#: rows for a new member's Getting Started session: ``<slug>:getting-started``
#: (and ``<slug>:getting-started:<part>``). Operator, 2026-12-03: Getting
#: Started runs in the personal org and can see every organization the person
#: belongs to, so it gets Autonomy's guidance and each organization's own.
GETTING_STARTED_BLOCK = "getting-started"


def getting_started_sections(config: WorkspaceV1) -> list[dict]:
    """``[{org, markdown}]``: every organization this node holds that wrote a
    ``getting-started`` block, read from that organization's own database (a
    member receives those rows through member-gated org sync), sorted by slug."""
    from tools.graph import org_ops

    try:
        shared = sorted(ref.slug for ref in org_ops.list_orgs() if ref.type == "shared")
    except Exception:
        return []
    sections = []
    for slug in shared:
        markdown = _overlay_markdown(
            config, ORG_PRIMER_SET_ID, ORG_PRIMER_REVISION,
            f"{slug}:{GETTING_STARTED_BLOCK}", org=slug,
        )
        if markdown.strip():
            sections.append({"org": slug, "markdown": markdown})
    return sections


#: The host terminal's synthetic workspace id: the key its
#: ``autonomy.workspace.primer#1`` overlay rows use in the personal org.
HOST_TERMINAL_WORKSPACE_ID = "host"


def host_terminal_workspace() -> WorkspaceV1:
    """The synthetic workspace the host terminal renders through.

    The host terminal is a built-in session kind, never a workspace row
    (graph://89d3c8df-544 §4, decision D1); this shape exists only so the
    primer pipeline and its personal-org overlays apply to it.
    """
    return WorkspaceV1(
        id=HOST_TERMINAL_WORKSPACE_ID,
        name="Host Terminal",
        description="the operator's host terminal on this node",
        image="autonomy-host-terminal",
        graph_project="personal",
        working_dir="/workspace/repo",
    )


def render_host_terminal_primer() -> str:
    """Render the host terminal's ``~/.claude/CLAUDE.md``."""
    return render_workspace_primer(host_terminal_workspace(), host_terminal=True)


def _vm_unavailable(capability_blocks: list[dict], org_mounts: list) -> tuple[list, list]:
    """``(kept capability blocks, not-yet-available rows)`` for a microvm
    launch (auto-2uxol.8): each capability whose host_install output
    (Mermaid's node_modules) the launch bundle does not carry is listed as
    not available instead of described. Of the organization's mounts, a VM
    launch mounts the shared folders (microvm_launch._folder_mounts, E5) and
    no plain directory, so only directory mounts are listed here."""
    from tools.graph.capability_host_install import discover_impls

    host_installed = {impl["name"] for impl in discover_impls(REPO_ROOT)}
    kept, missing = [], []
    for block in capability_blocks:
        if block["implementation"] in host_installed:
            missing.append({"what": f"{block['implementation']} — its host-installed "
                                    "runtime is not in a VM session", "milestone": None})
        else:
            kept.append(block)
    dirs = [m for m in org_mounts if not m.get("shared_folder")]
    rows = []
    if dirs:
        rows.append({"what": "Organization directory mounts ("
                             + ", ".join(f"`{m['path']}`" for m in dirs) + ")",
                     "milestone": None})
    rows.extend(missing)
    return kept, rows


def render_workspace_primer(config: WorkspaceV1, *, host_terminal: bool = False,
                            where: dict | None = None, microvm: bool = False,
                            first_session: bool = True) -> str:
    """Render the workspace runtime primer for a given project config.

    Args:
        config: The workspace's launch shape, resolved entirely from
            graph Settings by ``agents.workspace_settings``. There is no
            ``agents/projects.yaml``; it was removed.
        host_terminal: Render the host terminal's block
            (``primers/host-terminal.md.j2``) in place of the repo and
            editing sections. Only ``render_host_terminal_primer`` sets it.
        where: The launching session's machine context
            (``{machine, machine_pub, home_machine, launched_by, remote}``,
            graph://7eb29bc8-31a §9.7), rendered as "Where this session
            runs". None omits the section.
        microvm: Render for a session VM (auto-2uxol.8): the sections on
            shared folders, bd and the GitHub tools,
            and each host-installed capability, become one "Not available
            in a VM session yet" section. A container primer is unchanged.
        first_session: False leaves out of Getting Started what is said to
            somebody's first session only (plugins/getting_started/first.py):
            its shipped block, the sentence on what the workspace is for,
            how they finished the set-up, and what each organization wrote
            for new members. No other workspace has any of it.

    Returns:
        The rendered markdown primer as a string.
    """
    template = _env.get_template("workspace.md.j2")
    writable_repos = [r for r in config.repos if r.writable]
    readonly_repos = [r for r in config.repos if not r.writable]
    # Always in the context, empty list included: the Jinja env uses
    # StrictUndefined, so a mountless workspace must get an empty
    # collection to skip the section rather than an omitted key to raise on.
    org_mounts = _org_mount_rows(config)
    workspace_primer = _overlay_markdown(
        config,
        WORKSPACE_PRIMER_SET_ID,
        WORKSPACE_PRIMER_REVISION,
        config.id,
        without="" if first_session or config.id != GETTING_STARTED_WORKSPACE_ID else config.id,
    )
    org_primer = _overlay_markdown(
        config,
        ORG_PRIMER_SET_ID,
        ORG_PRIMER_REVISION,
        config.graph_project,
    )
    org = config.graph_project
    onboarding = None
    getting_started: list[dict] = []
    if config.id == GETTING_STARTED_WORKSPACE_ID:
        # The Getting Started primer states the branch the operator took,
        # and the organization they founded or joined contributes its
        # guidance through its own existing autonomy.org.primer#1 rows,
        # read from that organization's database (v11 §10.6, FR8).
        onboarding = onboarding_branch()
        getting_started = getting_started_sections(config) if first_session else []
        if onboarding["org"] and not org_primer:
            org_primer = _overlay_markdown(
                config,
                ORG_PRIMER_SET_ID,
                ORG_PRIMER_REVISION,
                onboarding["org"],
                org=onboarding["org"],
                # Its getting-started block renders in its own section.
                exclude_prefix=f"{onboarding['org']}:{GETTING_STARTED_BLOCK}",
            )
            if org_primer:
                org = onboarding["org"]
        if not first_session:
            onboarding = None
            config = replace(config, description="")
    # This machine's own blocks for the org (autonomy.machine.primer#1):
    # machine-homed, so read from the machine store, never replicated.
    machine_primer = _overlay_markdown(
        config,
        MACHINE_PRIMER_SET_ID,
        MACHINE_PRIMER_REVISION,
        org,
        org="machine",
    )
    capability_blocks = _capability_primer_blocks(config)
    vm_unavailable: list = []
    if microvm:
        capability_blocks, vm_unavailable = _vm_unavailable(capability_blocks, org_mounts)
        org_mounts = [m for m in org_mounts if m.get("shared_folder")]
    plugin_blocks = _plugin_skill_blocks(config)
    agent_page_blocks = _agent_page_blocks(config)
    turn_correction = _turn_correction_block(config)
    commit_policy = _commit_policy_block(config)
    try:
        has_startup = bool(workspace_settings.resolve_provision(
            config.id, org=config.graph_project,
        ).get("startup_script"))
    except Exception:
        # The Background Setup section is guidance, not launch input; a
        # settings hiccup here must not take the primer (and launch) down.
        has_startup = False
    # What each linked secret is comes from the org's registry definition
    # of the entry (auto-2eqpb), never from the link.
    from tools.graph.schemas.vault_definition import read_definition

    vault_titles = {
        link.vault: str((read_definition(config.graph_project, link.vault) or {})
                        .get("title") or link.vault)
        for link in config.vault_links
    }
    return template.render(
        config=config,
        vault_titles=vault_titles,
        host_terminal=host_terminal,
        where=where,
        has_startup=has_startup,
        writable_repos=writable_repos,
        readonly_repos=readonly_repos,
        org_mounts=org_mounts,
        workspace_primer=workspace_primer,
        org_primer=org_primer,
        machine_primer=machine_primer,
        org=org,
        onboarding=onboarding,
        getting_started=getting_started,
        capability_blocks=capability_blocks,
        microvm=microvm,
        vm_unavailable=vm_unavailable,
        plugin_blocks=plugin_blocks,
        agent_page_blocks=agent_page_blocks,
        turn_correction=turn_correction,
        commit_policy=commit_policy,
        operator_dashboard_url=_operator_dashboard_url(),
        primer_customization_note=PRIMER_CUSTOMIZATION_NOTE,
    )
