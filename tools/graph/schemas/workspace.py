"""``autonomy.workspace#1`` — workspace declaration Setting.

A workspace is a containerized project environment. Each workspace lives
as a Setting in its owning org's DB, keyed by the workspace id (e.g.
``widgets-ng``). Consumers — the dispatcher, session launcher, and
workspace manager — read these Settings to decide how to build and launch
the container.

Spec: graph://0d3f750f-f9c (Setting Primitive), graph://e2c81892-0fb
(Workspace Container Lifecycle), graph://eabec73c-baa (Workspaces & Orgs).

Notes on shape:

* No ``org`` field — the owning org is implicit from which DB the Setting
  lives in. Writing an ``org`` field would also trip the cross-DB
  reference scanner in ``org_ops.find_references``.
* No ``graph_project`` field — renamed to ``graph_org`` and then dropped
  entirely in auto-0wj9 (the setting *is* the org).
"""

from __future__ import annotations

import re
from typing import Any

from .session_memory import validate_limit_mib
from .registry import (
    publication_band,
    RemediationRef,
    SettingSchema,
    SchemaValidationError,
    field,
    home,
    keyed_per_entity,
)


WORKSPACE_SET_ID = "autonomy.workspace"
WORKSPACE_REVISION = 1


SYNOPSIS = {
    "summary": (
        "Workspace declarations: container image, harness, repos, "
        "mounts, env, dispatch labels"
    ),
    "nouns": [
        "workspace", "session container", "rename workspace",
        "image", "harness", "dispatch labels", "repos",
    ],
    "related_set_ids": [
        "autonomy.workspace.mount#1",
        "autonomy.workspace.capability.enable#1",
    ],
}


# ── Repo mount entry ────────────────────────────────────────

_VALID_HARNESSES = {"claude", "codex", "grok"}

# ── vault links (auto-2eqpb) ────────────────────────────────────────────────
#
# A vault link names an entry in the operator's AUDITED vault tier and the
# container path the program reads it from. The launcher opens it (no prompt:
# audited), delivers it into the session's private ramfs (/run/secrets) and
# links it into place with the same step that places the harness sign-ins --
# one carrier, not a second one. The value never touches a disk or a row.
#
# `vault` is the entry name WITHOUT an org prefix: the launcher opens exactly
# `<the workspace's org>:<vault>`, so a row can never reach another org's
# entry. Added in place (optional, default empty), as `visibility` was added
# to mounts: old readers refuse a row that carries it (unknown field), so a
# row gains vault_links only after every machine reading the org runs this.

# Capped so `vault.<entry>` stays a valid ramfs file name (128 chars).
_VAULT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")

#: Stores whose vault entries carry no org prefix: the write side
#: (settings_ops._apply_org_writeback, vault_seal_central.routed_key) leaves
#: the operator's own entries bare.
_UNPREFIXED_VAULT_STORES = ("personal", "machine")


def vault_link_key(org: str, vault: str) -> str:
    """The audited-tier key a vault link of a workspace owned by *org* opens:
    bare for the operator's own stores, ``<org>:<vault>`` otherwise -- the
    same derivation the write side uses, so a sealed entry is found."""
    if org in _UNPREFIXED_VAULT_STORES:
        return vault
    from .registry import derive_org_writeback_key
    from .vault_credential import VAULT_AUDITED_SET_ID

    return derive_org_writeback_key(VAULT_AUDITED_SET_ID, org, vault)
_VAULT_LINK_FIELDS = {"vault", "path"}


def _validate_vault_links(links: list, owner: str) -> None:
    for i, link in enumerate(links):
        where = f"{owner}: vault_links[{i}]"
        if not isinstance(link, dict):
            raise SchemaValidationError(f"{where} must be an object")
        extra = set(link) - _VAULT_LINK_FIELDS
        if extra:
            raise SchemaValidationError(f"{where} has unknown field(s): {sorted(extra)}")
        vault = link.get("vault")
        if not isinstance(vault, str) or not _VAULT_NAME_RE.fullmatch(vault):
            raise SchemaValidationError(
                f"{where}.vault must be a vault entry name without an org "
                f"prefix (letters, digits, '.', '_', '-'), got {vault!r}")
        path = link.get("path")
        if not (isinstance(path, str) and path.startswith("/")):
            raise SchemaValidationError(
                f"{where}.path must be an absolute container file path, "
                f"got {path!r}")


class _VaultLinkIssue:
    """A readiness finding for one declared vault link, in the shape the
    schema-declared readiness hook reads (settings_ops.inspect_setting)."""

    __slots__ = ("kind", "detail", "field", "subject", "looked_in", "severity",
                 "frame", "remediation_id", "remediation_params",
                 "name", "description", "starts_without")

    def __init__(self, *, detail, field, subject, name, description,
                 kind="missing_vault_credential", starts_without=False):
        self.kind = kind
        # Needed, but a session starts without it (a key of its environment
        # goes unset); a missing FILE refuses the start.
        self.starts_without = starts_without
        self.detail = detail
        # The secret's display text as separate fields, so a reader never
        # parses ``detail``.
        self.name = name
        self.description = description
        self.field = field
        self.subject = subject
        self.looked_in = "the operator's audited vault (autonomy.vault.audited)"
        self.severity = "blocking"
        self.frame = "settings-store"
        # Sealing fixes an absent entry; when the store could not be read the
        # entry may already be sealed, so that finding offers no action.
        self.remediation_id = ("workspace.env.credential.v1"
                               if kind == "missing_vault_credential" else "")
        self.remediation_params = {}


def audited_entry_exists(key: str) -> bool:
    """Whether audited vault entry *key* has a live base row. Both tiers live
    in the personal store (org None). An existence probe only -- nothing is
    decrypted, so it answers the same while the vault is cold."""
    from tools.graph import settings_ops
    from .vault_credential import VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION

    return settings_ops._existing_base_id(
        VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, key, None) is not None


def probe_audited_entry(key: str, exists, *, field: str, name: str):
    """``(present, unreadable)`` for audited vault entry *key*: ``unreadable``
    is an ``unreadable_vault`` finding when the store could not be read --
    that is not "no such entry", and telling the operator to seal what may
    already be sealed would be wrong -- else None."""
    try:
        return bool(exists(key)), None
    except Exception as exc:
        return False, _VaultLinkIssue(
            kind="unreadable_vault",
            detail=(f"could not read the vault store to look for {key!r} "
                    f"({type(exc).__name__}: {exc})"[:300]),
            field=field, subject=key, name=name, description="")


def vault_link_findings(links, org: str, *, exists=None) -> list:
    """``missing_vault_credential`` for each declared link whose entry is not
    in the audited vault, named and described by the org's registry
    definition of the entry (``autonomy.vault.definition``: title,
    description) -- or by the entry name alone when it has none. An
    existence probe only (nothing decrypted), so it answers the same while
    the vault is cold."""
    if exists is None:
        exists = audited_entry_exists
    from .vault_definition import read_definition
    findings = []
    for i, link in enumerate(links or ()):
        key = vault_link_key(org, link["vault"])
        present, unreadable = probe_audited_entry(
            key, exists, field=f"vault_links[{i}]", name=link["vault"])
        if unreadable is not None:
            findings.append(unreadable)
            continue
        if present:
            continue
        defined = read_definition(org, link["vault"]) or {}
        name = str(defined.get("title") or link["vault"])
        description = str(defined.get("description") or "")
        detail = (f"vault entry {key!r} for {link['path']} is not in the vault"
                  f" ({' — '.join(t for t in (name, description) if t)})")
        findings.append(_VaultLinkIssue(
            detail=detail, field=f"vault_links[{i}]", subject=key,
            name=name, description=description))
    return findings


def org_audited_entry_exists(org: str, name: str) -> bool:
    """Whether *org*'s own audited vault holds *name* (bare). The launcher
    opens an ``<org>:<name>`` key there first. An existence probe only; an
    organization this computer has no copy of holds nothing here."""
    from tools.graph import settings_ops
    from tools.graph.db import GraphDBMissing
    from .vault_credential import ORG_VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION

    try:
        return settings_ops._existing_base_id(
            ORG_VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, name, org) is not None
    except GraphDBMissing:
        return False


def env_credential_findings(env, org: str, *, links=(), exists=None, org_exists=None) -> list:
    """``missing_vault_credential`` for each ``credential:<key>`` value of the
    workspace's ``env`` whose entry is in neither vault the launcher opens it
    from: the organization's own (for an ``<org>:<name>`` key), then the
    personal audited vault. Without this a workspace that names a secret only
    in its environment counted as ready and its session then went without it.
    A key a vault link already names is that link's finding, counted once.
    Existence probes only, nothing decrypted."""
    from agents.env_sources import parse_workspace_env_source

    if exists is None:
        exists = audited_entry_exists
    if org_exists is None:
        org_exists = org_audited_entry_exists
    from .vault_definition import read_definition
    linked = {vault_link_key(org, link["vault"]) for link in (links or ())
              if isinstance(link, dict) and isinstance(link.get("vault"), str)}
    findings, seen = [], set()
    for variable, source in sorted((env or {}).items()):
        if not isinstance(source, str):
            continue
        parsed = parse_workspace_env_source(source)
        if parsed.kind != "credential" or not parsed.valid:
            continue
        # As the launch reads it: the part before the colon is the row's
        # writer's name for the organization (workspace_settings, entry_here).
        from .github_credential import entry_here
        key = entry_here(parsed.locator, org)
        if key in linked or key in seen:
            continue
        seen.add(key)
        owner, sep, bare = key.partition(":")
        field = f"env.{variable}"
        if sep and owner and bare:
            try:
                if org_exists(owner, bare):
                    continue
            except Exception as exc:
                findings.append(_VaultLinkIssue(
                    kind="unreadable_vault",
                    detail=(f"could not read {owner}'s vault to look for {bare!r} "
                            f"({type(exc).__name__}: {exc})"[:300]),
                    field=field, subject=key, name=bare, description="",
                    starts_without=True))
                continue
        present, unreadable = probe_audited_entry(key, exists, field=field, name=bare or key)
        if unreadable is not None:
            unreadable.starts_without = True
            findings.append(unreadable)
            continue
        if present:
            continue
        defined = (read_definition(owner, bare) if sep and owner == org else None) or {}
        name = str(defined.get("title") or bare or key)
        description = str(defined.get("description") or "")
        detail = (f"vault entry {key!r} for ${variable} is not in the vault"
                  f" ({' — '.join(t for t in (name, description) if t)})")
        findings.append(_VaultLinkIssue(
            detail=detail, field=field, subject=key, name=name, description=description,
            starts_without=True))
    return findings


class _RepoCredentialIssue:
    """A readiness finding for one declared repository's credential, in the
    shape the schema-declared readiness hook reads. Its *How to get* travels
    as ``help``: no registered remediation adds a mapping row."""

    __slots__ = ("kind", "detail", "field", "subject", "looked_in", "severity",
                 "frame", "remediation_id", "remediation_params",
                 "name", "description", "help")

    def __init__(self, *, kind, detail, field, subject, name, description,
                 looked_in, severity, help=""):
        self.kind = kind
        self.detail = detail
        self.field = field
        self.subject = subject
        self.name = name
        self.description = description
        self.looked_in = looked_in
        self.severity = severity
        self.frame = "settings-store"
        self.remediation_id = ""
        self.remediation_params = {}
        self.help = help


def repository_credential_findings(repos, org: str, *, read, exists=None) -> list:
    """Each declared repository the launch cannot fetch for lack of a
    credential (auto-s7gzj).

    A GitHub-host repository fetches with ``org``'s token for its owner
    (``agents.workspace_manager._owner_git_auth``): an owner with no
    ``autonomy.github.credential`` row, or whose mapped entry is not sealed
    in the audited vault, is a blocking ``missing_repository_credential``. A
    repository on any other host clones with this machine's own SSH setup,
    which is not checked: an advisory ``machine_repository_credential``. A
    local repository needs no credential. Settings reads and an existence
    probe only -- no network, nothing decrypted.
    """
    from .github_credential import SET_ID as GITHUB_CREDENTIAL_SET_ID, entry_here
    from .vault_credential import VAULT_AUDITED_SET_ID

    from tools.graph.git_hosts import github_host

    if exists is None:
        exists = audited_entry_exists
    findings = []
    for i, repo in enumerate(repos or ()):
        if not isinstance(repo, dict) or not repo.get("host") or not repo.get("repo"):
            continue  # local (``local: true`` or a deprecated local_path)
        host, slug = str(repo["host"]), str(repo["repo"])
        where = f"repos[{i}]"
        if not github_host(host):
            findings.append(_RepoCredentialIssue(
                kind="machine_repository_credential",
                detail=(f"{host}:{slug} is not on GitHub: it clones with this "
                        "machine's own SSH configuration, which the doctor "
                        "does not check, and fetches only where that setup "
                        "exists"),
                field=where, subject=f"{host}:{slug}", name=slug,
                description=f"Repository on {host}",
                looked_in="nothing: this machine's SSH setup is not checked",
                severity="advisory",
                help=(f"Make sure this machine's SSH configuration reaches "
                      f"{host} for {slug}, or move the repository to GitHub "
                      "so the organization's token fetches it"),
            ))
            continue
        owner = slug.split("/", 1)[0]
        description = f"GitHub repository {slug}"
        scope = ("--personal" if org in _UNPREFIXED_VAULT_STORES
                 else f"--org {org}")
        map_cmd = (f"graph set add {GITHUB_CREDENTIAL_SET_ID}#1 --key {owner} "
                   f"--org {org} --inline '{{\"credential\": \"{org}:<entry>\"}}'")
        # An unreadable store propagates: inspect_setting reports the hook
        # as ``unreadable``.
        row = read(GITHUB_CREDENTIAL_SET_ID, owner, org=org, peers=[])
        entry = str(((row or {}).get("payload") or {}).get("credential") or "")
        if not entry:
            findings.append(_RepoCredentialIssue(
                kind="missing_repository_credential",
                detail=(f"{slug}: no {GITHUB_CREDENTIAL_SET_ID} row for owner "
                        f"{owner!r} in organization {org!r}, so the launch "
                        "fetches it with no token"),
                field=where, subject=owner, name=slug, description=description,
                looked_in=f"{GITHUB_CREDENTIAL_SET_ID} in organization {org!r}",
                severity="blocking",
                help=(f"Add the mapping row: {map_cmd}; and seal <entry> at "
                      f"the audited tier (graph vault request <entry> {scope} "
                      f"--tier audited)"),
            ))
            continue
        entry = entry_here(entry, org)
        present, unreadable = probe_audited_entry(
            entry, exists, field=where, name=slug)
        if unreadable is not None:
            findings.append(unreadable)
            continue
        if present:
            continue
        name = entry.split(":", 1)[1] if ":" in entry else entry
        findings.append(_RepoCredentialIssue(
            kind="missing_repository_credential",
            detail=(f"{slug}: owner {owner!r} maps to audited vault entry "
                    f"{entry!r}, which is not in the vault"),
            field=where, subject=entry, name=slug, description=description,
            looked_in=f"the operator's audited vault ({VAULT_AUDITED_SET_ID})",
            severity="blocking",
            help=(f"Seal {entry!r} at the audited tier: graph vault request "
                  f"{name} {scope} --tier audited"),
        ))
    return findings


#: Components of a derived local-repository path (org slug, workspace id).
#: Must mirror ``_LOCAL_WORKSPACE_COMPONENT_RE`` in
#: ``agents.workspace_manager`` — the launch-side store refuses anything
#: else (this layer cannot import agents; a test asserts the two patterns
#: stay identical).
LOCAL_REPO_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class WorkspaceRepoV1(SettingSchema):
    """One repository mounted into a workspace.

    A repository is identified one of three ways, and exactly one: by
    ``host`` and ``repo`` on a git host; by ``local: true`` for THE
    workspace's dashboard-managed local repository (no remote — location
    derived on the consuming node, never stored); or by the DEPRECATED
    absolute ``local_path``. The clone URL is composed from whichever form
    is present.

    The host is stored rather than parsed back out of a clone URL because it
    is part of the remote's address and may be an SSH config alias.
    Repository preparation uses the dashboard host's SSH configuration/agent.

    Declared rather than checked imperatively, so the entry's shape is
    metadata. A shape that lives only in a validate() body is invisible to
    generic tooling.
    """

    internal = True

    host: str = field(
        required=False,
        description=(
            "Git host this repository is on, e.g. github.com or an ssh "
            "config alias. Credentials are per host, so this is what "
            "selects one"
        ),
    )
    repo: str = field(
        required=False,
        description="Owner and name on that host, e.g. octocat/hello-world",
    )
    user: str = field(
        required=False,
        description=(
            "Login user on that host. Defaults to git, which is right for "
            "every hosted forge; a private server may use another"
        ),
    )
    local: bool = field(
        required=False,
        description=(
            "True marks this entry as the workspace's dashboard-managed "
            "local repository (no remote). It stores no location: the "
            "consuming node derives data/workspace-repos/<owning-org>/"
            "<workspace-id> and creates the bare repository at first "
            "launch when missing. The worktree/commit/merge machinery "
            "applies exactly as to a remote repo. Exactly one of "
            "host+repo, local, or the deprecated local_path names a "
            "repository."
        ),
    )
    local_path: str = field(
        required=False,
        exists="dir",
        exists_frame="platform-host",
        remediation=RemediationRef("workspace.declared-path.v1"),
        description=(
            "DEPRECATED absolute host path of a local-first repository — "
            "an org row must not carry a machine path (true on one "
            "computer, false on the next); declare 'local: true' instead. "
            "Kept only until existing rows are rewritten, then deleted. "
            "On the machine where the path is real, semantics are "
            "unchanged: a missing path is created at first launch."
        ),
    )
    mount: str = field(
        required=True,
        description="Absolute path the repository is mounted at in the workspace",
    )
    writable: bool = field(
        required=False,
        description="Whether the agent may commit to it",
    )
    base_source: str = field(
        required=False,
        exists="dir",
        exists_frame="platform-host",
        severity="advisory",
        remediation=RemediationRef("workspace.declared-path.v1"),
        description=(
            "DEPRECATED absolute host path to clone from instead of the "
            "remote. Advisory-only (absent means track the remote) and "
            "machine-local by nature; slated for deletion once unused."
        ),
    )


def _validate_repo(repo: Any, idx: int) -> None:
    """The rules no declaration expresses: absolute paths, and one form.

    Field names, types and unknown-field rejection are declared on
    :class:`WorkspaceRepoV1` and enforced from its metadata. What is left
    is a cross-field rule -- a repository is on a git host, the managed
    local one, or a deprecated pathful local one; exactly one form -- and
    the requirement that host paths be absolute.

    ``local: true`` is a compatible in-place addition (optional field,
    safe default) per the rule documented on the mount schema's rev-2
    ``visibility`` field: an old payload validates unchanged, and a new
    payload only reaches code that knows the field. Deleting the
    deprecated fields later is the real revision-worthy change.
    """
    if not isinstance(repo, dict):
        return
    remote = bool(repo.get("host")) or bool(repo.get("repo"))
    pathful = bool(repo.get("local_path"))
    managed = repo.get("local") is True
    if remote + pathful + managed > 1:
        raise SchemaValidationError(
            f"repos[{idx}] mixes repository forms; give 'host'+'repo', "
            f"'local: true', or the deprecated 'local_path' — exactly one"
        )
    if remote and not (repo.get("host") and repo.get("repo")):
        raise SchemaValidationError(
            f"repos[{idx}] needs both 'host' and 'repo' to name a "
            f"repository on a git host"
        )
    if not (remote or pathful or managed):
        raise SchemaValidationError(
            f"repos[{idx}] names no repository: give 'host' and 'repo', "
            f"'local: true', or the deprecated 'local_path'"
        )
    if pathful and not str(repo["local_path"]).startswith("/"):
        raise SchemaValidationError(
            f"repos[{idx}].local_path must be an absolute path, "
            f"got {repo['local_path']!r}"
        )
    bs = repo.get("base_source")
    if bs is not None and not str(bs).startswith("/"):
        raise SchemaValidationError(
            f"repos[{idx}].base_source must be an absolute path, got {bs!r}"
        )


# ── WorkspaceV1 ─────────────────────────────────────────────


@publication_band(min="raw", max="raw")
@keyed_per_entity(key_strategy="workspace_id")
#: A workspace is one value correct for every member of the org that owns it —
#: its image, harness, repos, tags and container paths do not differ per
#: reader or per machine. Undeclared until now, which asserted nothing: the
#: rubric (graph://4d88c2ad-625) says a schema that predates the decorator is
#: outstanding rather than silently defaulted, and this one was never worked.
#:
#: Declaring it does NOT make the row safe to hold secrets. `env` currently
#: carries the operator's own credentials in several orgs (auto-ehyoh), and
#: those are `personal` by the one-line rule: what is one person's on every
#: machine they own (identity, credentials, preferences) is personal. They
#: leave for the vault rather than being re-homed with the row; the row itself is genuinely
#: the organization's and stays here.
@home("organization")
class WorkspaceV1(SettingSchema):
    """Shape of an ``autonomy.workspace#1`` Setting payload.

    Required: ``name``, ``image``.
    All other fields optional with defaults applied at the consumer layer.
    """

    set_id = WORKSPACE_SET_ID
    schema_revision = WORKSPACE_REVISION

    # Revision-dispatch hook for the per-entry repo rules; ``validate``
    # calls through the class so :class:`WorkspaceV2` swaps in the rev-2
    # rules without re-stating the rest of the payload checks.
    _validate_repo_entry = staticmethod(_validate_repo)

    _required = ("name", "image")
    _optional_types: dict[str, type | tuple[type, ...]] = {
        "description": str,
        "harness": str,
        "model": str,
        "working_dir": str,
        "dind": bool,
        "needs_nested_docker": bool,
        "session_runtime": str,
        "network_host": bool,
        "memory_limit_mib": int,
        "repos": list,
        "host_root_mount": dict,
        "env": dict,
        "env_from_host": list,
        "tags": list,
        "dispatch_labels": list,
        "vault_links": list,
    }

    _field_metadata: dict[str, dict] = {
        "name": {
            "type": "string",
            "required": True,
            "description": "Workspace identifier (matches the Setting key)",
        },
        "image": {
            "type": "string",
            "required": True,
            "description": "Container image to launch (e.g. autonomy-base:latest)",
        },
        "description": {
            "type": "string",
            "description": "Human-readable description of the workspace",
        },
        "harness": {
            "type": "string",
            "description": "Agent CLI to launch inside the container",
            "enum": sorted(_VALID_HARNESSES),
            "default": "claude",
        },
        "model": {
            "type": "string",
            "description": (
                "Harness model id (e.g. 'claude-opus-4-8[1m]'). When unset, "
                "the launcher falls back to its hardcoded default."
            ),
        },
        "working_dir": {
            "type": "string",
            "description": "Working directory inside the container at agent start",
        },
        "dind": {
            "type": "boolean",
            "description": (
                "Deprecated alias for needs_nested_docker. This selects the "
                "nested-Docker launch mode but does not install or start "
                "dockerd. The workspace image must include Docker, and an "
                "autonomy.workspace.provision startup_script must start "
                "dockerd and wait until it is ready. The host Docker socket "
                "is never mounted."
            ),
            "default": False,
            "deprecated_alias_of": "needs_nested_docker",
        },
        "needs_nested_docker": {
            "type": "boolean",
            "description": (
                "Select nested-Docker isolation and preserve the workspace "
                "image entrypoint. This flag does not install Docker, start "
                "dockerd, or create /startup.sh: use a Docker-capable image "
                "and define autonomy.workspace.provision startup_script to "
                "start dockerd and wait for docker info to succeed. "
                "Independent of session_runtime."
            ),
            "default": False,
        },
        "session_runtime": {
            "type": "string",
            "description": (
                "Docker isolation selector: standard, privileged, sysbox, "
                "or an installed OCI runtime name. Nested-Docker workspaces "
                "default to privileged when this is omitted."
            ),
        },
        "network_host": {
            "type": "boolean",
            "description": "Use --network=host so the container can reach localhost services",
            "default": False,
        },
        "memory_limit_mib": {
            "type": "integer",
            "description": (
                "Memory each session container of this workspace may use, in "
                "MiB, swap included. Omitted: the default of the machine it "
                "runs on (autonomy.session.memory-default), which is also "
                "the most a workspace gets: only the operator gives a "
                "session more."
            ),
        },
        "repos": {
            "type": "array",
            "description": "Repos to mount as worktrees inside the container",
            "element": WorkspaceRepoV1,
        },
        "host_root_mount": {
            "type": "object",
            "description": (
                "Explicit opt-in to mount the LIVE host platform checkout "
                "(including data/ — org DBs, keys, secrets) read-only at "
                "/workspace/repo instead of the default git snapshot. "
                "Requires a stated reason; never inferred from workspace "
                "name or org. Almost no workspace should set this."
            ),
            "element": {
                "reason": {"type": "string", "required": True,
                           "description": "Why this workspace needs live host state"},
            },
        },
        "env": {
            "type": "object",
            "description": "Environment variables (string -> string) passed into the container",
        },
        "env_from_host": {
            "type": "array",
            "names_host_env": True,
            # Launch starts with ``env`` and then overlays host values that
            # exist. A fixed value therefore satisfies the requirement even
            # when the optional host override is absent.
            "env_fallback_field": "env",
            "remediation": {
                "id": "workspace.env-from-host.legacy.v1",
                "params": {},
            },
            "description": "Names of host env vars to forward into the container",
            "element": {"type": "string"},
        },
        "tags": {
            "type": "array",
            "description": "Free-form tags (e.g. dashboard filters)",
            "element": {"type": "string"},
        },
        "dispatch_labels": {
            "type": "array",
            "description": "Dispatch routing labels — beads matching any label dispatch here",
            "element": {"type": "string"},
        },
        "vault_links": {
            "type": "array",
            "description": (
                "Secret files this workspace reads, from the operator's audited "
                "vault: each is delivered into the session's private ramfs "
                "(/run/secrets) and linked at `path` before setup starts. "
                "`vault` names the entry without an org prefix; the launcher "
                "opens <this workspace's org>:<vault>. What the secret is "
                "comes from the org's registry definition of that name "
                "(autonomy.vault.definition), never from the link."
            ),
            "element": {
                "vault": {"type": "string", "required": True,
                          "description": "Vault entry name, no org prefix (e.g. docker-config)"},
                "path": {"type": "string", "required": True,
                         "description": "Absolute container path the program reads"},
            },
        },
    }

    @classmethod
    def readiness_findings(cls, *, key, payload, org, read):
        """Each declared vault link whose entry the audited vault lacks, each
        ``credential:`` of its environment the vault lacks, and each declared
        repository the launch has no credential to fetch."""
        if not isinstance(payload, dict) or not org:
            return ()
        findings = vault_link_findings(payload.get("vault_links") or (), org)
        findings += env_credential_findings(
            payload.get("env") or {}, org, links=payload.get("vault_links") or ())
        findings += repository_credential_findings(
            payload.get("repos") or (), org, read=read)
        return tuple(findings)

    @classmethod
    def validate(cls, payload: Any) -> None:  # noqa: C901 — flat checks
        if not isinstance(payload, dict):
            raise SchemaValidationError(
                f"{cls.__name__}: payload must be a dict, "
                f"got {type(payload).__name__}"
            )
        for key in cls._required:
            if key not in payload:
                raise SchemaValidationError(
                    f"{cls.__name__}: missing required field {key!r}"
                )
            val = payload[key]
            if not isinstance(val, str) or not val:
                raise SchemaValidationError(
                    f"{cls.__name__}: {key!r} must be a non-empty string"
                )
        allowed = set(cls._required) | set(cls._optional_types)
        extra = set(payload) - allowed
        if extra:
            raise SchemaValidationError(
                f"{cls.__name__}: unknown field(s): {sorted(extra)}"
            )
        for key, want in cls._optional_types.items():
            if key not in payload:
                continue
            val = payload[key]
            if not isinstance(val, want):
                raise SchemaValidationError(
                    f"{cls.__name__}: {key!r} must be "
                    f"{want.__name__ if isinstance(want, type) else want}, "
                    f"got {type(val).__name__}"
                )
        if "memory_limit_mib" in payload:
            validate_limit_mib(cls.__name__, payload["memory_limit_mib"])
        # List element types.
        for key in ("env_from_host", "tags", "dispatch_labels"):
            if key in payload:
                for i, v in enumerate(payload[key]):
                    if not isinstance(v, str):
                        raise SchemaValidationError(
                            f"{cls.__name__}: {key}[{i}] must be str"
                        )
        if "env" in payload:
            for k, v in payload["env"].items():
                if not isinstance(k, str) or not isinstance(v, str):
                    raise SchemaValidationError(
                        f"{cls.__name__}: env must map str -> str; "
                        f"bad entry {k!r}={v!r}"
                    )
        if "repos" in payload:
            for i, repo in enumerate(payload["repos"]):
                cls._validate_repo_entry(repo, i)
        if "vault_links" in payload:
            _validate_vault_links(payload["vault_links"], cls.__name__)
        if "host_root_mount" in payload:
            hrm = payload["host_root_mount"]
            reason = hrm.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise SchemaValidationError(
                    f"{cls.__name__}: host_root_mount requires a non-empty "
                    "'reason' string stating why live host state is needed"
                )
            extra_hrm = set(hrm) - {"reason"}
            if extra_hrm:
                raise SchemaValidationError(
                    f"{cls.__name__}: host_root_mount has unknown field(s): "
                    f"{sorted(extra_hrm)}"
                )
        if "harness" in payload:
            harness = payload["harness"]
            if harness not in _VALID_HARNESSES:
                raise SchemaValidationError(
                    f"{cls.__name__}: 'harness' must be one of "
                    f"{sorted(_VALID_HARNESSES)}, got {harness!r}"
                )
        if "dind" in payload and "needs_nested_docker" in payload:
            if payload["dind"] != payload["needs_nested_docker"]:
                raise SchemaValidationError(
                    f"{cls.__name__}: 'dind' and 'needs_nested_docker' conflict"
                )
        if "session_runtime" in payload:
            runtime = payload["session_runtime"]
            if not runtime or re.fullmatch(r"[A-Za-z0-9_.-]+", runtime) is None:
                raise SchemaValidationError(
                    f"{cls.__name__}: 'session_runtime' must be a non-empty "
                    "OCI runtime selector"
                )


# ── Revision 2 — the machine-path fields are GONE ──────────────────────────
#
# ``local_path`` and ``base_source`` are deleted. A repository is on a git
# host ({host, repo}) or it is the workspace's managed local repository
# ({local: true}); there is no third form, and a replicating org row can no
# longer express a filesystem location at all — which is the point: not a
# lint that flags the mistake, a shape that cannot hold it.
#
# Every live row was rewritten to a portable form before this revision
# shipped, so the 1->2 upconverter is the IDENTITY: a clean rev-1 payload is
# a valid rev-2 payload unchanged. A straggler row still carrying a deleted
# field fails rev-2 validation LOUDLY when a consumer requests rev 2 —
# deliberately, because silently serving it would resolve a machine path
# that is wrong everywhere but one computer.

WORKSPACE_REVISION_2 = 2


class WorkspaceRepoV2(SettingSchema):
    """One repository mounted into a workspace — revision 2 entry shape.

    Exactly one of two forms names the repository: ``host`` + ``repo`` on a
    git host, or ``local: true`` — the workspace's dashboard-managed local
    bare repository (no remote; the consuming node derives
    ``data/workspace-repos/<org>/<workspace-id>`` and creates it at first
    launch when missing; the full worktree/commit/merge machinery applies).
    No field of this shape can hold a filesystem path.
    """

    internal = True

    host: str = field(
        required=False,
        description=(
            "Git host this repository is on, e.g. github.com or an ssh "
            "config alias. Credentials are per host, so this is what "
            "selects one"
        ),
    )
    repo: str = field(
        required=False,
        description="Owner and name on that host, e.g. octocat/hello-world",
    )
    user: str = field(
        required=False,
        description=(
            "Login user on that host. Defaults to git, which is right for "
            "every hosted forge; a private server may use another"
        ),
    )
    local: bool = field(
        required=False,
        description=(
            "True marks this entry as the workspace's dashboard-managed "
            "local repository (no remote). It stores no location: the "
            "consuming node derives data/workspace-repos/<org>/"
            "<workspace-id> and creates the bare repository at first "
            "launch when missing. Exactly one of host+repo or local "
            "names a repository."
        ),
    )
    mount: str = field(
        required=True,
        description="Absolute path the repository is mounted at in the workspace",
    )
    writable: bool = field(
        required=False,
        description="Whether the agent may commit to it",
    )


def _validate_repo_v2(repo: Any, idx: int) -> None:
    """Rev-2 cross-field rules: exactly one of two repository forms, and the
    deleted machine-path fields are refused BY NAME so a straggler row gets
    a message that says what to do, not a generic unknown-field error."""
    if not isinstance(repo, dict):
        return
    for dead, fix in (
        ("local_path", "declare 'local: true' (the node derives the store "
                       "path) or give the repository a remote"),
        ("base_source", "delete it — absent means the managed clone tracks "
                        "the remote, which is always correct"),
    ):
        if dead in repo:
            raise SchemaValidationError(
                f"repos[{idx}].{dead} was deleted from this schema: an org "
                f"row replicates and must not carry a machine path; {fix}"
            )
    remote = bool(repo.get("host")) or bool(repo.get("repo"))
    managed = repo.get("local") is True
    if remote and managed:
        raise SchemaValidationError(
            f"repos[{idx}] mixes repository forms; give 'host'+'repo' or "
            f"'local: true' — exactly one"
        )
    if remote and not (repo.get("host") and repo.get("repo")):
        raise SchemaValidationError(
            f"repos[{idx}] needs both 'host' and 'repo' to name a "
            f"repository on a git host"
        )
    if not (remote or managed):
        raise SchemaValidationError(
            f"repos[{idx}] names no repository: give 'host' and 'repo', "
            f"or 'local: true'"
        )


class WorkspaceV2(WorkspaceV1):
    """Revision 2 of ``autonomy.workspace``: ``repos`` entries can no longer
    carry a filesystem path (``local_path`` and ``base_source`` deleted).
    Everything outside ``repos`` is revision 1 unchanged."""

    set_id = WORKSPACE_SET_ID
    schema_revision = WORKSPACE_REVISION_2

    _validate_repo_entry = staticmethod(_validate_repo_v2)

    _field_metadata: dict[str, dict] = {
        "repos": {
            "type": "array",
            "description": "Repos to mount as worktrees inside the container",
            "element": WorkspaceRepoV2,
        },
    }

    @classmethod
    def upconvert_from_prev(cls, payload: dict) -> dict:
        # Identity: every live row was rewritten portable before this
        # revision shipped. A straggler carrying a deleted field fails
        # rev-2 validation loudly rather than resolving a machine path.
        return dict(payload)
